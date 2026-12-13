"""ENG-tmp1: an ask that cannot be located on the part never moves the engine; ENG-tmp2: "fine at the leading and
trailing edges" is the part's sharp edges and tight curves, set finer on the hex core and located on its wall."""
from __future__ import annotations

import numpy as np
import pytest
from tests.unit.engines.test_cfd_requirements import _read

from meshpipeline.engines import cfd_requirements as CR
from meshpipeline.engines import edge_words as EW
from meshpipeline.engines import mesh_requirements as MR

LADDER = ["bodyfit", "snappy", "cfmesh"]


def _sec(where: str, quote: str, what: str = "finer", value: float = 0, unit: str = "none"):
    req, _d, _na = _read(quote, local=[{"where": where, "what": what, "value": value, "unit": unit, "quote": quote}])
    return MR.section("used", requirements=req)


@pytest.mark.parametrize("words,kinds", [
    ("the leading and trailing edges", {"leading", "trailing"}),
    ("leading edge", {"leading"}),
    ("trailing edge", {"trailing"}),
    ("at the edges", {"edges"}),
    ("the nose", {"leading"}),
    ("the tips", {"tips"}),
    ("sharp edges", {"edges"}),
])
def test_edge_words_are_read(words, kinds):
    assert EW.edge_kinds(words) == kinds


@pytest.mark.parametrize("words", ["the inlet", "the wing", "the bend", "the left face", "the edge of the inlet",
                                   "wake", ""])
def test_other_places_are_not_edges(words):
    assert not EW.is_edge_place(words)


def test_an_edge_ask_never_moves_the_hex_core_to_another_engine():
    # the 4 Dec run: "fine at the leading and trailing edges" moved hex core to the cube mesher, which then said the
    # place was not found
    sec = _sec("the leading and trailing edges", "fine at the leading and trailing edges")
    got = CR.steer(sec, "bodyfit", LADDER, regions=[])
    assert got["engine"] == "bodyfit" and got["words"] == ""
    assert got["unlocated"] == ["fine at the leading and trailing edges"] or got["unlocated"]
    assert CR.engine_that_can(sec, "bodyfit", LADDER, regions=[]) == ("bodyfit", "")


def test_a_place_not_on_a_one_body_model_never_moves_the_engine_but_a_named_part_does():
    sec = _sec("the bend", "finer around the bend")
    assert CR.steer(sec, "bodyfit", LADDER, regions=[])["engine"] == "bodyfit"
    sec = _sec("the flap", "finer on the flap")
    assert CR.steer(sec, "bodyfit", LADDER, regions=["main", "flap"])["engine"] == "snappy"
    # not known (no confirmation): as before
    assert CR.steer(sec, "bodyfit", LADDER, regions=None)["engine"] == "snappy"


def test_a_size_on_picked_faces_keeps_hex_core_which_sizes_them_itself():
    # a size on faces the user picked: located - and since VER-mark7 hex core sizes picked faces itself
    # (cfd_requirements.PICKED_SIZE_ENGINES, engines/bodyfit/mark_sizing), so it is no reason to move. (This test said
    # "only the cube mesher sets a size there": it passed only after other tests in its shard, and failed alone.)
    quote = "0.5 mm cells on this face"
    sec = _sec("this face", quote, what="size", value=0.5, unit="mm")
    notes = [{"text": quote, "faces": [{"id": 3, "label": "Face 3"}]}]
    assert "bodyfit" in CR.PICKED_SIZE_ENGINES
    got = CR.steer(sec, "bodyfit", LADDER, regions=[], notes=notes)
    assert got["engine"] == "bodyfit" and got["words"] == "" and not got["missing"], got
    assert CR.steer(sec, "bodyfit", LADDER, regions=[])["engine"] == "bodyfit"


def _wing_tris(chord=0.3, span=0.9):
    from tests import air_region_shapes as S

    from meshpipeline.cad.air_region import _face_points, _faces  # noqa: F401
    shape = S.naca_wing(chord * 1000, span * 1000, s=1e-3, y0=0.0, along=-1.0)
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopLoc import TopLoc_Location
    BRepMesh_IncrementalMesh(shape, 0.0005, False, 0.2, True)
    out = []
    for f in _faces(shape):
        loc = TopLoc_Location()
        t = BRep_Tool.Triangulation_s(f, loc)
        if t is None:
            continue
        tr = loc.Transformation()
        P = [t.Node(i).Transformed(tr) for i in range(1, t.NbNodes() + 1)]
        for k in range(1, t.NbTriangles() + 1):
            a, b, c = t.Triangle(k).Get()
            out.append([[P[j - 1].X(), P[j - 1].Y(), P[j - 1].Z()] for j in (a, b, c)])
    return np.asarray(out)


def test_the_leading_and_trailing_edges_are_found_on_a_wing_and_not_on_a_ball():
    pytest.importorskip("OCP")
    tris = _wing_tris()
    got = EW.resolve("the leading and trailing edges", tris, flow_axis=0, flow_sign=1)
    assert got["resolved"] and got["sharp_m"] > 0.5 and got["strip_m2"] > 0, got
    assert "leading edge" in got["words"] and "trailing edge" in got["words"]
    # a ball has no sharp edge and no tight curve against its size: nothing to refine there
    import math
    u, v = np.meshgrid(np.linspace(0, math.pi, 20), np.linspace(0, 2 * math.pi, 40))
    pts = np.stack([np.sin(u) * np.cos(v), np.sin(u) * np.sin(v), np.cos(u)], axis=-1)
    tris = []
    for i in range(19):
        for j in range(39):
            a, b, c, d = pts[j, i], pts[j, i + 1], pts[j + 1, i + 1], pts[j + 1, i]
            tris += [[a, b, c], [a, c, d]]
    assert not EW.resolve("the trailing edge", np.asarray(tris))["resolved"]


def test_the_hex_core_plan_applies_a_found_edge_ask_and_tells_a_missing_one():
    pytest.importorskip("OCP")
    from meshpipeline.engines.bodyfit import driver as D
    from meshpipeline.engines.bodyfit import plan as P
    plan: dict = {}
    got = D._edge_ask({"id": "l1", "where": "the leading and trailing edges", "what": "finer"}, _wing_tris(),
                      0, 1, 0.02, plan)
    assert got["resolved"] and plan["edge_scale"] == 0.5 and plan["curvature_points"] == 2 * P.CURVATURE_POINTS
    assert "finer cells at the leading edge" in got["said"] and "snappy" not in got["said"].lower()
    plan2: dict = {}
    miss = D._edge_ask({"id": "l2", "where": "the trailing edge", "what": "finer"}, np.zeros((0, 3, 3)), 0, 1, 0.02,
                       plan2)
    assert not miss["resolved"] and "was not found on this part" in miss["said"] and plan2 == {}
    assert D._edge_ask({"id": "l3", "where": "the inlet", "what": "finer"}, _wing_tris(), 0, 1, 0.02, {}) is None


def test_the_edge_ask_is_measured_on_the_built_wall_met_or_not():
    pytest.importorskip("OCP")
    tris = _wing_tris()
    big = EW.built("the leading and trailing edges", tris, 1e3, flow_axis=0, flow_sign=1, scale=1e3)
    assert set(big["kinds"]) == {"leading", "trailing"} and big["met"] is True and big["panel_m"] > 0
    assert "Finer at the leading and trailing edges: met" in big["words"]
    small = EW.built("the leading and trailing edges", tris, 1e-6, flow_axis=0, flow_sign=1, scale=1e-6)
    assert small["met"] is False and "not met" in small["words"]
    assert EW.built("the inlet", tris, 1.0)["met"] is None


def test_the_wrapped_wall_takes_the_edge_setting_too():
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap.mesh_ops import weld
    # a 100 mm cube of 5 mm triangles: twelve sharp edges
    g = np.linspace(0.0, 100.0, 21)
    tris = []
    for ax in range(3):
        for side in (0.0, 100.0):
            for i in range(20):
                for j in range(20):
                    q = [(g[i], g[j]), (g[i + 1], g[j]), (g[i + 1], g[j + 1]), (g[i], g[j + 1])]
                    p = [np.insert(np.array(uv), ax, side) for uv in q]
                    tris += [[p[0], p[1], p[2]], [p[0], p[2], p[3]]]
    V, F = weld(np.asarray(tris), tol=1e-6)
    a, _l, ra = RM.size_field(V, F, hmax=40.0, hmin=0.5, thin_floor=0.5)
    b, _l, rb = RM.size_field(V, F, hmax=40.0, hmin=0.5, thin_floor=0.5, edge_scale=0.5)
    assert rb.get("edge_scale") == 0.5 and "edge_scale" not in ra
    assert float(np.mean(b)) < float(np.mean(a)) and (b <= a + 1e-9).all()


def test_the_edge_setting_halves_the_edge_cell_and_its_stops():
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    h = 0.016
    assert ES.edge_size(h, None, 0.0, 0.5) == pytest.approx(0.5 * ES.edge_size(h, None, 0.0))
    assert ES.curve_floor(h, 0.0, 0.5) == pytest.approx(0.5 * ES.curve_floor(h, 0.0))
    assert ES.edge_size(h, None, 0.0) == ES.edge_size(h, None, 0.0, 1.0)      # no ask: as before
    assert EW.edge_cell_scale(None, 0.004) == EW.EDGE_ASK_SCALE
    assert EW.edge_cell_scale(0.001, 0.004) == pytest.approx(0.25)
    assert EW.edge_cell_scale(0.01, 0.004) == 1.0
