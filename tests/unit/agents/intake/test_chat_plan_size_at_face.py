# Responsibility: Verify CHAT-F4 (dev, 11 Dec, exercise_jion, "2 mm on the whole part"; Face_13 picked, "what will the
# size be here?"): the reply listed five zone sizes (Blend 0.442 ... Wall 3.217 mm) and never said which applies at the
# face, and its plan was the check's own sizing, made before the typed 2 mm (the delivered hole wall came out 1.06 mm).
# The lookup now says THE size at the face (the finest zone reaching it, the zones finest first), says whether the plan
# holds the user's notes, and reads the plan the run would make with the notes - kept by the worker's costing - while
# the latest reading of the notes is the one it was costed for.
# Boundaries: the object store is the unit tier's in-memory double; the planning itself is engines/fea_plan's tests.
from __future__ import annotations

import time

from meshpipeline.application import mesh_lookup as ML
from meshpipeline.application import part_matches as PM
from meshpipeline.application import plan_cost as PC

CHECK_PLAN = {"base_size_m": 0.004, "zones": [
    {"id": "W1", "kind": "wall", "faces": ["Face_13", "Face_14"], "size_m": 0.003217, "thickness_m": 0.006434},
    {"id": "S1", "kind": "section", "faces": ["Face_13"], "size_m": 0.001072},
    {"id": "H13", "kind": "hole", "faces": ["Face_13"], "size_m": 0.000589, "radius_m": 0.00225},
    {"id": "B2", "kind": "blend", "faces": ["Face_13", "Face_12"], "size_m": 0.000442},
    {"id": "J3", "kind": "junction", "faces": ["Face_13"], "size_m": 0.000916}]}
# the run's plan with "2 mm on the whole part": every size held at 2 mm, the hole finer only to build valid
NOTES_PLAN = {"base_size_m": 0.002, "user_sizes": {"Part_1": {"min_m": 0.002, "max_m": 0.002, "whole": True}},
              "zones": [{"id": "W1", "kind": "wall", "faces": ["Face_13", "Face_14"], "size_m": 0.002,
                         "thickness_m": 0.006434},
                        {"id": "H13", "kind": "hole", "faces": ["Face_13"], "size_m": 0.00118, "radius_m": 0.00225,
                         "valid_held": True},
                        {"id": "B2", "kind": "blend", "faces": ["Face_13", "Face_12"], "size_m": 0.002}]}


def test_the_size_at_the_picked_face_is_the_finest_zone_and_said_as_that():
    got = ML.planned_at(CHECK_PLAN, [{"id": "Face_13", "label": "Face 13"}])
    face = got["faces"]["Face_13"]
    assert face["planned_size_mm"] == 0.442 and "blend" in face["planned_size_is"], face
    # CHAT-N5: one size and what sets it; the other zones are counted, listed only when asked (all_zones)
    assert face["set_by"]["kind"] == "blend" and face["other_zones_here"] == 4 and "plan_zones" not in face, face
    every = ML.planned_at(CHECK_PLAN, [{"id": "Face_13"}], all_zones=True)["faces"]["Face_13"]
    assert [z["kind"] for z in every["plan_zones"]][:2] == ["blend", "hole"], every
    # the check's plan is said as made before the notes
    assert got["plan_made"] == ML.BEFORE_NOTES


def test_the_plan_with_the_notes_is_kept_and_read_while_its_reading_is_the_latest():
    sid = "sess-f4"
    kept = PC.zones_kept(NOTES_PLAN)
    assert kept["whole_mm"] == [2.0, 2.0] and kept["zones"][0]["kind"] == "hole", kept
    PM._write(sid, PM.MATCHES, {"key": "k1", "status": "done", "at": time.time() - 5, "cost": {"after": {}}})
    PC.keep_notes_plan(sid, kept)
    plan = ML.kept_plan(sid)
    assert plan.get("with_your_notes") is True, plan
    got = ML.planned_at(plan, [{"id": "Face_13"}])
    assert got["faces"]["Face_13"]["planned_size_mm"] == 1.18 and got["plan_made"] == ML.WITH_NOTES, got
    assert got["your_whole_part_size_mm"] == [2.0, 2.0], got
    looked = ML.planned_look(plan, {"faces": ["Face_13"]})
    assert looked["at_faces"]["Face_13"]["planned_size_mm"] == 1.18 and looked["plan_made"] == ML.WITH_NOTES
    # a newer reading of the notes, not costed yet: the plan kept for the older one is not read
    PM._write(sid, PM.MATCHES, {"key": "k2", "status": "done", "at": time.time() + 5, "cost_pending": True})
    assert ML.notes_plan(sid) == {}
