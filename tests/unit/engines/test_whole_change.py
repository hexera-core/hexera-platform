# Responsibility: Verify VER-mark16: a note asked on a delivered mesh with no mark ("make the mesh a bit finer overall") is a requirement like any other - read in code as a step of the whole mesh's size, taken off the not-applied list, and on the solid every size of the plan stepped by it (the holes and fillets as much finer than the rest as before).
# Boundaries: notes, requirement dicts and plan rows built here; no model, no mesher.
from __future__ import annotations

import pytest

from meshpipeline.application import mark_asks as MA
from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import fea_requirements as FR
from meshpipeline.engines import mesh_requirements as MR


def test_the_words_give_the_step_or_nothing():
    assert MA.whole_scale("make the mesh a bit finer overall") == pytest.approx(MA.STEP_BIT)
    assert MA.whole_scale("finer everywhere") == pytest.approx(MA.STEP)
    assert MA.whole_scale("much coarser overall please") == pytest.approx(1.0 / MA.STEP_MUCH)
    for w in ("3 mm elements overall", "a thinner first layer", "finer or coarser?", "looks good", ""):
        assert MA.whole_scale(w) is None, w


def test_a_change_note_with_no_mark_is_applied_and_not_told_not_applied():
    req = {"sizes": {"global_mm": None}}
    notes = [{"text": "make the mesh a bit finer overall", "change_of": "run1", "faces": []}]
    left = MR.whole_change(req, ["make the mesh a bit finer overall", "something else"], notes)
    assert left == ["something else"]
    assert req[MR.WHOLE_CHANGE] == {"scale": pytest.approx(MA.STEP_BIT), "change_of": "run1",
                                    "quote": "make the mesh a bit finer overall"}


def test_a_first_run_a_marked_note_or_a_size_typed_is_left_as_read():
    for notes in ([{"text": "finer overall", "faces": []}],                                   # not on a delivered mesh
                  [{"text": "finer overall", "change_of": "r", "faces": [{"id": "Face_1"}]}],  # picked faces
                  [{"text": "finer overall", "change_of": "r", "faces": [],
                    "mark": {"ordinal": 1, "center_m": [0, 0, 0], "radius_m": 0.01}}]):
        req = {"sizes": {"global_mm": None}}
        assert MR.whole_change(req, ["finer overall"], notes) == ["finer overall"] and MR.WHOLE_CHANGE not in req
    req = {"sizes": {"global_mm": 3.0}}
    MR.whole_change(req, [], [{"text": "finer overall", "change_of": "r", "faces": []}])
    assert MR.WHOLE_CHANGE not in req


def test_the_solid_plan_steps_every_size_by_it():
    req = {"sizes": {}, MR.WHOLE_CHANGE: {"scale": 0.75, "change_of": "run1", "quote": "a bit finer overall"}}
    sizes = FR.whole_sizes({}, req, ["Part_1"], base_m=0.004)
    e = sizes["Part_1"]
    assert e["rel_scale"] == 0.75 and e["set_m"] == pytest.approx(0.003) and "finer overall" in e["asked"]
    zones = [{"id": "P", "kind": "part", "part": "Part_1", "faces": [], "size_m": 0.004},
             {"id": "W1", "kind": "wall", "faces": ["Face_1"], "size_m": 0.002, "reach_m": 0.002},
             {"id": "H1", "kind": "hole", "faces": ["Face_2"], "size_m": 0.0008, "radius_m": 0.002}]
    out = {z["id"]: z for z in P.user_sized(zones, sizes)}
    assert out["P"]["size_m"] == pytest.approx(0.003)
    assert out["W1"]["size_m"] == pytest.approx(0.0015) and out["H1"]["size_m"] == pytest.approx(0.0006)
    coarser = FR.whole_sizes({}, {MR.WHOLE_CHANGE: {"scale": 2.0}}, ["Part_1"], base_m=0.004)
    assert {z["id"]: z for z in P.user_sized(zones, coarser)}["W1"]["size_m"] == pytest.approx(0.004)


def test_a_reading_with_only_the_step_is_kept_and_only_the_solid_route_takes_it():
    assert not MR.is_empty({MR.WHOLE_CHANGE: {"scale": 0.75}})          # kept in the workspace for the planner
    assert MR.WHOLE_CHANGE_ROUTES == ("fea",)                          # elsewhere it stays told as not applied
