"""close_faces AIM for a crossing failure that names no face (edge_through_face, `coarse`): the pairs the members' own
2D meshes show crossing lead the close pairs, so the predictor and the class's aim are where the facets cross, not the
closest of many equal gaps (0061_00619937: a 0.05 mm wall everywhere). No kernel and no gmsh: the calls are faked."""

from __future__ import annotations

from typing import Any

import pytest

from meshpipeline.cad.repair_v4 import sites as sites_mod
from meshpipeline.cad.repair_v4.types import Site
from meshpipeline.cad.repair_v5 import diagnose as D
from meshpipeline.cad.repair_v5 import facet_local as FL


class _WS:
    brep_path, original, part_diag_mm = "/fake/meshed.brep", "/fake/o.brep", 60.0

    def __init__(self) -> None:
        self.indices = {"F1": 1, "F2": 2, "F3": 3, "F4": 4, "F5": 5, "B1": 1}
        self.ids = dict.fromkeys(self.indices, "fp")


def _pair(a: int, b: int, gap: float) -> dict:
    return {"a": a, "b": b, "solid_a": 1, "solid_b": 1, "gap_mm": gap, "surface_a": "bspline",
            "surface_b": "bspline", "between": "material"}


@pytest.fixture
def kernel(monkeypatch: pytest.MonkeyPatch) -> list:
    calls: list = []

    def call(pool: Any, fn: str, payload: dict) -> dict | None:
        calls.append((fn, payload))
        if fn == "v5_local_cross":
            return {"members": ["gmsh_default", "gmsh_prod"], "scope": "whole", "faces": {}, "pairs": [
                {"a": 1, "b": 2, "relation": "adjacent", "by_member": {"gmsh_default": 9, "gmsh_prod": 0}},
                {"a": 4, "b": 5, "relation": "apart", "gap_mm": 0.05, "by_member": {"gmsh_default": 8, "gmsh_prod": 0}},
                {"a": 3, "b": 1, "relation": "apart", "gap_mm": 0.0498,
                 "by_member": {"gmsh_default": 0, "gmsh_prod": 2}},
                {"a": 2, "b": 4, "relation": "apart", "gap_mm": 0.04, "by_member": {"gmsh_default": 0, "gmsh_prod": 0}},
            ]}
        if fn == "v5_pair_facts":
            return {"pairs": [_pair(4, 5, 0.05), _pair(4, 2, 0.04), _pair(3, 1, 0.0498)]}
        if fn == "v5_facet_cross":
            return {"pairs": [{"by_member": {"gmsh_default": 3, "gmsh_prod": 0}} for _ in payload["pairs"]]}
        return None
    monkeypatch.setattr(sites_mod, "_call", call)
    FL._CACHE.clear()
    D._PREDICT_CACHE.clear()
    return calls


def test_the_pairs_whose_facets_cross_apart_are_measured_most_crossings_first(kernel: list) -> None:
    got = D.meshed_crossing_pairs(None, _WS(), h_mm=6.3)
    assert [(p["a"], p["b"]) for p in got] == [("F4", "F5"), ("F3", "F1")]     # adjacent and uncrossed pairs left out
    assert got[0]["meshed_cross"] == {"gmsh_default": 8, "gmsh_prod": 0} and got[0]["body_a"] == "B1"
    local = next(p for fn, p in kernel if fn == "v5_local_cross")
    assert local["faces"] == []                                              # the whole part
    facts = next(p for fn, p in kernel if fn == "v5_pair_facts")
    assert facts["faces"] == [4, 1] and facts["max_gap_mm"] == pytest.approx(0.05 * 1.05 + D.CONTACT_MM)


def test_nothing_crossing_apart_gives_no_pairs_and_no_pair_facts_call(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list = []

    def call(pool: Any, fn: str, payload: dict) -> dict | None:
        calls.append(fn)
        return {"members": ["gmsh_default"], "pairs": [{"a": 1, "b": 2, "relation": "adjacent",
                                                        "by_member": {"gmsh_default": 4}}]}
    monkeypatch.setattr(sites_mod, "_call", call)
    FL._CACHE.clear()
    assert D.meshed_crossing_pairs(None, _WS(), h_mm=6.3) == [] and calls == ["v5_local_cross"]


def test_the_measured_crossing_pairs_lead_the_predictor_and_the_aim_over_closer_pairs(kernel: list) -> None:
    ws = _WS()
    meshed = D.meshed_crossing_pairs(None, ws, h_mm=6.3)
    closer = [{**_pair(1, 2, 0.01), "a": f"F{i}", "b": f"F{j}", "body_a": "B1", "body_b": "B1"}
              for i, j in ((1, 2), (2, 3), (3, 4), (2, 5), (1, 4), (1, 5), (2, 4), (3, 5), (5, 2))]
    pairs = D.lead_with(sorted(meshed, key=lambda p: D._meshed_rank(p, "gmsh_default")), closer)
    got = D.predicted(None, ws, pairs, h_mm=6.3, member="gmsh_default")
    asked = next(p for fn, p in kernel if fn == "v5_facet_cross")["pairs"]
    assert asked[0] == [[4], [5]] and [[3], [1]] in asked                   # measured crossings predicted, first
    assert len(asked) == D.MAX_PREDICTED
    site = Site("S@coarse-intersection", "intersection", [], [], ["gmsh_default"], None,
                {"failures": [{"mesher": "gmsh_default", "error_kind": "edge_through_face"}]}, None)
    cls, _rule, cause = D.classify_site(site, pairs=got, h_mm=6.3, hard=[], min_sicn={})
    assert cls == "close_faces" and cause["face_pairs"][:2] == [["F4", "F5"], ["F3", "F1"]]


def test_lead_with_drops_the_same_pair_in_either_order() -> None:
    first = [{"a": "F1", "b": "F2"}]
    rest = [{"a": "F2", "b": "F1"}, {"a": "F3", "b": "F4"}]
    assert D.lead_with(first, rest) == [{"a": "F1", "b": "F2"}, {"a": "F3", "b": "F4"}]
