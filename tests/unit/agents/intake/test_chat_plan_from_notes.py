# Responsibility: Verify CHAT-N5 (dev, 12 Dec, ae9cdf882, exercise_jion, "FEA please, static stress, 2 mm on the whole
# part"; Face 13 picked, "what will the size be here?"): the answer was the check's sizing made BEFORE the typed 2 mm
# (0.4418 mm "set by the curved blend zone", and four more zones) because the plan with the notes had not landed yet.
# Every plan-step lookup by place now reads the plan as the next run will mesh it - with the notes - waited for while
# it is worked out and said plainly as not held after that; one size at a face, what sets it, the rest only if asked.
# Boundaries: the object store is the unit tier's in-memory double; no model call, no planning.
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from meshpipeline.application import fea_check as FC
from meshpipeline.application import mesh_lookup as ML
from meshpipeline.application import part_matches as PM
from meshpipeline.application import plan_cost as PC
from meshpipeline.contracts import user_notes as UN

CHECK_PLAN = {"base_size_m": 0.004, "zones": [
    {"id": "W1", "kind": "wall", "faces": ["Face_13", "Face_14"], "size_m": 0.003217, "thickness_m": 0.006434},
    {"id": "S1", "kind": "section", "faces": ["Face_13"], "size_m": 0.001072},
    {"id": "H13", "kind": "hole", "faces": ["Face_13"], "size_m": 0.000589, "radius_m": 0.00225},
    {"id": "B2", "kind": "blend", "faces": ["Face_13", "Face_12"], "size_m": 0.000442},
    {"id": "J3", "kind": "junction", "faces": ["Face_13"], "size_m": 0.000916}]}
NOTES_PLAN = {"base_size_m": 0.002, "user_sizes": {"Part_1": {"min_m": 0.002, "max_m": 0.002, "whole": True}},
              "zones": [{"id": "W1", "kind": "wall", "faces": ["Face_13", "Face_14"], "size_m": 0.002,
                         "thickness_m": 0.006434},
                        {"id": "H13", "kind": "hole", "faces": ["Face_13"], "size_m": 0.00118, "radius_m": 0.00225,
                         "valid_held": True},
                        {"id": "B2", "kind": "blend", "faces": ["Face_13", "Face_12"], "size_m": 0.002}]}
PICK = [{"id": "Face_13", "label": "Face 13"}]
WORDS = "FEA please, static stress, 2 mm on the whole part"


def _session(sid, words=WORDS):
    notes = UN.clean([UN.make(words, source=UN.SOURCE_CHAT, turn=1)]) if words else []
    return SimpleNamespace(id=sid, user_notes=notes, request_txt=words, messages=[], job_id=None)


def _key(session):
    return PM.key_of(PM.notes_of(session.user_notes, session.request_txt), PM.NOTES_ONLY["table"])


@pytest.fixture(autouse=True)
def _check_plan(monkeypatch):
    monkeypatch.setattr(FC, "_kept_plans", lambda sid: {FC.PLAN_FULL: CHECK_PLAN})
    monkeypatch.setattr(FC, "confirmed_plan_choice", lambda sid: FC.PLAN_FULL)
    monkeypatch.setattr(ML, "PLAN_POLL_S", 0.02)
    monkeypatch.setattr(ML, "PLAN_WAIT_S", 1.0)                 # the wait is real: kept short here


def _costed(sid, key):
    PM._write(sid, PM.MATCHES, {"key": key, "status": "done", "at": time.time() - 5, "cost_pending": True})
    PC.keep_notes_plan(sid, PC.zones_kept(NOTES_PLAN))
    PM._write(sid, PM.MATCHES, {"key": key, "status": "done", "at": time.time() - 5, "cost": {"after": {}}})


def test_while_the_notes_are_costed_the_checks_sizes_are_never_said_as_the_plan():
    s = _session("n5-pending")
    PM._write(s.id, PM.MATCHES, {"key": _key(s), "status": "done", "at": time.time(), "cost_pending": True})
    plan = asyncio.run(ML.next_run_plan(s.id, session=s, wait_s=0))
    assert plan == {"pending": ML.NOTES_PENDING}
    got = asyncio.run(ML.at_plan_step(s.id, PICK, session=s, plan=plan))
    said = str(got)
    assert got["planned_for_the_next_run"]["not_held"] == ML.PLAN_PENDING
    assert "0.442" not in said and "blend" not in said, said
    looked = asyncio.run(ML.plan_step_look(s.id, {"faces": ["Face_13"]}, session=s))
    assert looked == {"not_held": ML.PLAN_PENDING}


def test_notes_not_read_yet_are_waited_for_too():
    s = _session("n5-unread")
    PM._write(s.id, PM.MATCHES, {"key": "an older reading", "status": "done", "at": time.time(), "cost": {"after": {}}})
    assert ML.notes_state(s.id, s) == ML.NOTES_UNREAD
    assert asyncio.run(ML.next_run_plan(s.id, session=s, wait_s=0)).get("pending")


def test_a_question_waits_for_the_plan_with_the_notes_then_says_one_size():
    """The case on dev: the question came straight after the check; the plan with the typed 2 mm landed a moment later.
    The face's size is the one the mesh will have (1.18 mm, the hole held finer only to build valid) - one size."""
    s = _session("n5-wait")
    PM._write(s.id, PM.MATCHES, {"key": _key(s), "status": "reading", "at": time.time()})

    async def go():
        async def land():
            await asyncio.sleep(0.1)
            _costed(s.id, _key(s))
        lander = asyncio.create_task(land())
        got = await ML.at_plan_step(s.id, PICK, session=s)
        await lander
        return got
    got = asyncio.run(go())["planned_for_the_next_run"]
    face = got["faces"]["Face_13"]
    assert face["planned_size_mm"] == 1.18 and face["set_by"]["kind"] == "hole", face
    assert "plan_zones" not in face and face["other_zones_here"] == 2, face
    assert got["plan_made"] == ML.WITH_NOTES and got["your_whole_part_size_mm"] == [2.0, 2.0]


def test_with_no_notes_the_checks_plan_is_the_plan_and_said_so():
    s = _session("n5-none", words="")
    plan = asyncio.run(ML.next_run_plan(s.id, session=s, wait_s=0))
    assert plan.get("no_notes") and not plan.get("pending")
    got = ML.planned_at(plan, PICK)
    assert got["faces"]["Face_13"]["planned_size_mm"] == 0.442 and got["plan_made"] == ML.NO_NOTES


def test_the_lookup_tool_answers_from_the_plan_with_the_notes_and_lists_zones_only_when_asked():
    s = _session("n5-look")
    _costed(s.id, _key(s))
    one = asyncio.run(ML.plan_step_look(s.id, {"faces": ["Face_13"]}, session=s))
    face = one["at_faces"]["Face_13"]
    assert face["planned_size_mm"] == 1.18 and "plan_zones" not in face and "counts_there" not in one, one
    every = asyncio.run(ML.plan_step_look(s.id, {"faces": ["Face_13"], "all_zones": True}, session=s))
    assert len(every["at_faces"]["Face_13"]["plan_zones"]) == 3 and every["counts_there"], every


def test_the_thinnest_wall_drops_the_plans_numbers_while_the_plan_is_worked_out():
    wall = {"mm": 1.5206, "where": "a thin spot on Face_7", "face": "Face_7", "planned_size_mm": 0.7603,
            "planned_through_wall": 2.0, "needed": 2.0, "what_this_is": ML.PLAN_WALL_NOTE}
    got = ML.wall_while_pending(wall)
    assert got == {"mm": 1.5206, "where": "a thin spot on Face_7", "face": "Face_7", "planned": ML.PLAN_PENDING}
    rays = {"mm": 2.0, "where": "Face 3", "measured": "the part check's wall measurement"}
    assert ML.wall_while_pending(rays) == rays


def test_a_costed_reading_with_no_plan_kept_is_not_waited_for(monkeypatch):
    """A shell's count keeps no solid plan with the notes: nothing to come - the kept plan, never a wait."""
    s = _session("n5-shell")
    PM._write(s.id, PM.MATCHES, {"key": _key(s), "status": "done", "at": time.time(), "cost": {"after": {}}})
    t0 = time.monotonic()
    plan = asyncio.run(ML.next_run_plan(s.id, session=s, wait_s=5))
    assert time.monotonic() - t0 < 1 and not plan.get("pending") and plan.get("zones")


def test_notes_no_reading_is_under_way_for_are_waited_for_briefly_only(monkeypatch):
    monkeypatch.setattr(ML, "UNREAD_GRACE_S", 0.1)
    s = _session("n5-grace")
    t0 = time.monotonic()
    assert asyncio.run(ML.next_run_plan(s.id, session=s, wait_s=5)) == {"pending": ML.NOTES_UNREAD}
    assert time.monotonic() - t0 < 1
