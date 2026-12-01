"""CRS v5 blocker fixes (quality group): a low_quality mesher defect with NOTHING SMALL at its worst elements is aimed
at the CURVED STRIPS there (a fillet turning ~90 deg across less than an element) and split_angle is its rule seed.
Synthetic facts, no kernel."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from meshpipeline.cad.repair_v4 import seq
from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v5 import loop
from meshpipeline.cad.repair_v5 import quality as QL

H = 8.0
REV = {("F", 56): "F56", ("F", 57): "F57", ("F", 19): "F19", ("F", 26): "F26", ("F", 44): "F44"}


def _row(face: int, dist: float, turn: float | None, width: float) -> dict:
    return {"face": face, "dist_mm": dist, "turn_deg": turn, "width_mm": width, "area_mm2": 75.0, "surface": "x"}


# 84148b671b4f in the lab: three worst gmsh_prod tets, each on its own R1/R2 quarter-cylinder fillet
FACTS = {"points": [
    {"xyz": [47.2, -24.2, 7.2], "faces": [_row(57, 0.16, 86.0, 3.0), _row(26, 0.78, 0.0, 24.0)]},
    {"xyz": [47.2, 24.2, 7.4], "faces": [_row(56, 0.15, 86.0, 3.0), _row(26, 0.76, 0.0, 24.0)]},
    {"xyz": [21.5, -8.7, 15.4], "faces": [_row(19, 0.07, 86.0, 1.5), _row(57, 2.0, 86.0, 3.0)]},
]}


def _nothing_small() -> Defect:
    return Defect("S@F57", "mesher", "low_quality", ("F57",), member="gmsh_prod", cls="low_quality",
                  rule="low_quality; nothing small or narrow within 3 e of the worst elements",
                  cause={"worst_points": [[47.2, -24.2, 7.2]], "clash_mm": 2.2})


def test_one_strip_per_worst_element_first_then_the_split_is_the_rule_seed() -> None:
    cause = QL.strip_of(FACTS, REV, h_mm=H)
    assert cause is not None and cause["kind"] == QL.CURVED_STRIP
    # the nearest strip of EACH point before any second one (a split of one alone moves the worst element on)
    assert cause["aim"] == ["F57", "F56", "F19"]
    # max_deg cuts every aimed turn at least in two, inside split_angle's schema range
    assert cause["op_params"]["split_angle"]["max_deg"] == pytest.approx(60.0)
    d = _nothing_small()
    assert QL.wants_strips(d)
    [got] = QL.attach_strips([d], {d.id: cause})
    assert got.cause["kind"] == QL.CURVED_STRIP and got.cause["clash_mm"] == 2.2 and "curved strip" in got.rule
    assert not QL.wants_strips(got)
    # an earlier site fault's sizes leave with its aim: remove_small is sized from the site's narrowest face instead
    stale = Defect(d.id, "mesher", "low_quality", ("F57",), member="gmsh_prod", cls="low_quality",
                   measurement={"narrowest_face": {"id": "F57", "width_mm": 3.0, "length_mm": 25.0}},
                   cause={**d.cause, "kind": "small_edge", "aim": ["E135"], "max_width_mm": 0.525,
                          "max_length_mm": 0.525, "ends": ["E135"]})
    [restrip] = QL.attach_strips([stale], {d.id: cause})
    assert "max_width_mm" not in restrip.cause and "ends" not in restrip.cause
    assert seq.params_for("remove_small", restrip)[0] == ["F57"]
    assert loop.table_key(got) == "low_quality:curved_strip"
    assert loop.CLASS_REPAIRS["low_quality:curved_strip"][0] == ("split_angle",)
    assert seq.params_for("split_angle", got) == (["F57", "F56", "F19"], {"max_deg": pytest.approx(60.0)})


def test_flat_wide_or_unplaceable_faces_are_no_strip_and_the_defect_keeps_its_cause() -> None:
    flat = {"points": [{"faces": [_row(26, 0.1, 0.0, 2.0), _row(44, 0.2, 30.0, 2.0), _row(56, 0.3, 86.0, 9.0),
                                  _row(99, 0.05, 86.0, 1.0), _row(57, 0.4, None, 1.0)]}]}
    assert QL.strip_of(flat, REV, h_mm=H) is None
    assert QL.strip_of(None, REV, h_mm=H) is None
    d = _nothing_small()
    assert QL.attach_strips([d], {d.id: None}) == [d]
    # a gentler turn is cut finer, never under the op's 30 deg floor
    gentle = {"points": [{"faces": [_row(44, 0.2, 50.0, 2.0)]}]}
    assert QL.strip_of(gentle, REV, h_mm=H)["op_params"]["split_angle"]["max_deg"] == pytest.approx(37.5)


def test_only_a_measured_nothing_small_mesher_defect_wants_strips() -> None:
    d = _nothing_small()
    assert not QL.wants_strips(Defect("Q@x", "validity", "small_face", ("F1",), cls="low_quality",
                                      cause={"worst_points": [[0, 0, 0]]}))
    assert not QL.wants_strips(Defect(d.id, "mesher", "low_quality", ("F1",), cls="low_quality", cause={}))
    # re-aimed at what IS at the worst elements: not a strip's
    assert not QL.wants_strips(Defect(d.id, "mesher", "low_quality", ("F1",), cls="low_quality",
                                      cause={"worst_points": [[0, 0, 0]], "kind": "sliver",
                                             "located_by": "worst_elements"}))
    # a fault the site carries away from the worst elements does not stop the strip detector
    assert QL.wants_strips(Defect(d.id, "mesher", "low_quality", ("F1",), cls="low_quality",
                                  cause={"worst_points": [[0, 0, 0]], "kind": "small_edge", "aim": ["E1"]}))


def test_the_member_worst_points_of_every_site_join_the_defects_own() -> None:
    def site(points: list) -> SimpleNamespace:
        return SimpleNamespace(graph={"points": points})

    mine = [(1.0, 2.0, 3.0)]
    sites = [site([{"xyz": [1.0, 2.0, 3.0], "tag": "nodes 1,2", "mesher": "gmsh_prod"},
                   {"xyz": [5.0, 5.0, 5.0], "tag": "nodes 3,4", "mesher": "gmsh_prod"}]),
             site([{"xyz": [9.0, 9.0, 9.0], "tag": "nodes 5,6", "mesher": "gmsh_alt"},
                   {"xyz": [7.0, 7.0, 7.0], "tag": "surface 3", "mesher": "gmsh_prod"}])]
    assert QL.strip_points(sites, "gmsh_prod", mine) == [(1.0, 2.0, 3.0), (5.0, 5.0, 5.0)]
    # ... and the full check's own located worst elements of that member (a region site carries only its region's)
    loc = SimpleNamespace
    panel = [SimpleNamespace(name="gmsh_prod", located=[loc(xyz=(5.0, 5.0, 5.0), mesher_tag="nodes 1"),
                                                         loc(xyz=(8.0, 8.0, 8.0), mesher_tag="nodes 2"),
                                                         loc(xyz=None, mesher_tag="surface 3")]),
             SimpleNamespace(name="gmsh_alt", located=[loc(xyz=(6.0, 6.0, 6.0), mesher_tag="nodes 9")])]
    assert QL.strip_points(sites, "gmsh_prod", mine, panel) == [(1.0, 2.0, 3.0), (5.0, 5.0, 5.0), (8.0, 8.0, 8.0)]
