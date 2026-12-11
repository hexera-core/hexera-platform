# Responsibility: Pin VER-mark33 (11 Dec): a mark asked finer ALONG AN EDGE on a delivered solid FEA mesh is made as a band along the whole edge through the mark (never a round patch on it) - the reader's "along": "edge" or the words, the edge followed to the part's corners, the spot kept when no edge runs through the mark, and the row's plain words.
# Boundaries: the wedge plate of test_fea_edge_band, meshed in-process by gmsh; the mark reader's model is not called (its checked answer is).
from __future__ import annotations

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from tests.unit.engines.test_fea_edge_band import loaded  # noqa: E402, F401 - the wedge plate

from meshpipeline.application import mark_intent as MI  # noqa: E402
from meshpipeline.engines import fea_local_rework as FLR  # noqa: E402
from meshpipeline.engines.gmsh import fea_region_tools as RT  # noqa: E402


def _ask(**kw) -> dict:
    """A spot 3 mm in radius on the thin end of the wedge (x = 0), half way along it."""
    return {"ordinal": 1, "kind": "finer", "factor": 0.5, "size_mm": None, "center_m": [0.0, 0.001, 0.016],
            "radius_m": 0.003, "faces": [], "picked": False, "words": "", **kw}


def test_the_reader_says_along_an_edge_and_the_words_stand_when_no_model_read_them():
    assert MI._one({"kind": "finer", "factor": 0.5, "along": "edge"}, "solid") == {"kind": "finer", "factor": 0.5,
                                                                                   "along": "edge"}
    assert "along" not in MI._one({"kind": "coarser", "factor": 2.0, "along": "edge"}, "solid")
    assert "along" not in MI._one({"kind": "finer", "factor": 0.5, "along": "edge"}, "flow")
    assert "along" not in MI._one({"kind": "finer", "factor": 0.5}, "solid")
    items = [{"mark": 1, "words": "finer along this edge", "where": "a spot", "rules": "finer"}]
    assert '"along": "edge"' in MI.messages(items, route="solid")[0]["content"]
    assert '"along"' not in MI.messages(items, route="shell")[0]["content"]
    assert FLR.along_edge(_ask(along="edge"))
    assert not FLR.along_edge(_ask()) and not FLR.along_edge(_ask(words="finer here"))
    assert FLR.along_edge(_ask(words="make it finer along the trailing edge"))
    assert FLR.along_edge(_ask(words="2 mm on the whole rim", kind="size", size_mm=2.0))
    # the model read the mark and did not say along: its reading stands over the words
    assert not FLR.along_edge(_ask(words="finer, not along the edge", understood="Finer at this spot."))
    assert not FLR.along_edge(_ask(kind="coarser", factor=2.0, along="edge"))


def test_a_mark_asked_finer_along_the_edge_is_planned_as_a_band_along_the_whole_edge(loaded):  # noqa: F811
    mesh, _cad = loaded
    p = FLR._plan(RT, mesh, _ask(along="edge"))
    assert p["tool"] == "edge_band" and p["band"]["reach_mm"] == pytest.approx(3.0)
    assert p["band"]["length_mm"] == pytest.approx(32.0, rel=0.05)          # the whole thin end, corner to corner
    assert 0 < p["share"] < FLR.WHOLE_SHARE and p["target_m"] < p["h0_m"]
    spot = FLR._plan(RT, mesh, _ask())
    assert "tool" not in spot and "band_why" not in spot
    assert len(p["core"].elements) > 2 * len(spot["core"].elements)
    # a mark in the middle of the broad face: no edge runs through it - the spot, and why
    mid = FLR._plan(RT, mesh, _ask(along="edge", center_m=[0.011, 0.0, 0.016]))
    assert "tool" not in mid and mid["band_why"] == FLR.BAND_NO_EDGE
    # coarser is never banded
    assert "tool" not in FLR._plan(RT, mesh, _ask(kind="coarser", factor=2.0, along="edge"))


def test_the_band_is_made_along_the_edge_and_the_spot_stays_a_spot(loaded):  # noqa: F811
    mesh, cad = loaded

    def new_mid(res):
        ix = RT._Ix(res.mesh)
        return ix.X[ix.C[len(res.mesh.elements) - len(res.touched):]].mean(axis=1)

    def near_edge_sizes(res) -> tuple[list[float], float]:
        """(the surface size beside the thin end, by thirds of its length; the size far from it)."""
        ix = RT._Ix(res.mesh)
        tri = ix.X[ix.T]
        size = np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2).mean(axis=1)
        c = tri.mean(axis=1)
        near = c[:, 0] < 0.002
        return ([float(np.median(size[near & (c[:, 2] >= lo) & (c[:, 2] < hi)]))
                 for lo, hi in ((0.0, 0.008), (0.012, 0.020), (0.024, 0.032))], float(np.median(size[c[:, 0] > 0.012])))

    band = FLR._one(RT, mesh, cad, _ask(along="edge"))
    assert band.ok and band.frozen_ok and "bands_mm" in band.measured, band.note
    assert band.limits_after["inverted"] == 0
    assert np.ptp(new_mid(band)[:, 2]) > 0.028                               # from one end of the edge to the other
    thirds, far = near_edge_sizes(band)
    assert all(s < 0.75 * far for s in thirds), (thirds, far)                # finer all the way along it
    spot = FLR._one(RT, mesh, cad, _ask())
    assert spot.ok and "bands_mm" not in spot.measured, spot.note
    thirds, far = near_edge_sizes(spot)
    assert thirds[1] < 0.75 * far and min(thirds[0], thirds[2]) > 0.85 * far, (thirds, far)   # finer at the mark only


def test_the_row_says_a_band_along_the_edge_or_why_it_was_the_spot():
    row = {"kind": "finer", "band": {"length_mm": 32.0, "reach_mm": 3.0, "size_mm": 0.8},
           "measured": [{"what": "size_mm", "before": 1.6, "after": 0.8}]}
    said = FLR._made_words(row)
    assert "band along the edge" in said and "32 mm of edge" in said and "1.6 mm -> 0.8 mm" in said
    said = FLR._made_words({"kind": "finer", "band_why": FLR.BAND_NO_EDGE,
                            "measured": [{"what": "size_mm", "before": 1.6, "after": 0.8}]})
    assert said.startswith("Re-meshed there") and "No edge of the part runs through the mark" in said
