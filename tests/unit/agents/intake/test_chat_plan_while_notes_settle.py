# Responsibility: Verify CHAT-N8 (dev, 12 Dec, build 9d9fffe1f, exercise_jion, "FEA please, static stress, 2 mm on the
# whole part"): asked 80 s after the size was typed, "how many elements through the thinnest wall?" got "2 elements ...
# planned local element size 0.7603 mm" - the check's plan from before the typed 2 mm - and, with Face 13 picked, "what
# will the size be here?" got "the global 2 mm ... no separate local size", where the plan holds 1.18 mm there because
# the 4.5 mm hole needs it to mesh validly. The notes had been read while the stage was still sizing the part, so their
# cost could not be worked out and the reading was kept as "not costed" - said as the plan - until the user's next
# message. Now: a reading made before the sizing is PENDING and read again when the sizing lands; words typed before
# the plan is made are not in any plan's sizes; a question while the plan is worked out is given no pre-note figure;
# once settled, the chat's size at a face is the size map's, with the same reason; Proceed's hold says what this route
# still measures and for how long at most.
# Boundaries: the object store is the unit tier's in-memory double; no model call (the writer is replaced by a recorder),
# no planning, no CAD.
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import fea_check as FC
from meshpipeline.application import geometry_check as GC
from meshpipeline.application import mesh_lookup as ML
from meshpipeline.application import part_matches as PM
from meshpipeline.application import plan_cost as PC
from meshpipeline.application import plan_sizes as PS
from meshpipeline.application.geometry_confirmation import STILL_MEASURING_FEA, preview_hold
from meshpipeline.contracts import user_notes as UN

WORDS = "FEA please, static stress, 2 mm on the whole part"
# the check's own sizing (before the typed 2 mm): the thin spot on Face_7 at 0.76 mm, the hole wall at 0.44 mm
CHECK_PLAN = {"base_size_m": 0.0115, "zones": [
    {"id": "T7", "kind": "wall_spot", "faces": ["Face_7"], "size_m": 0.0007603, "thickness_m": 0.0015206},
    {"id": "B2", "kind": "blend", "faces": ["Face_13", "Face_12"], "size_m": 0.000442},
    {"id": "H13", "kind": "hole", "faces": ["Face_13"], "size_m": 0.000589, "radius_m": 0.00225}]}
# the plan with the notes as dev kept it: every size held at 2 mm, the hole wall finer only to build valid
NOTES_PLAN = {"base_size_m": 0.002, "with_your_notes": True, "zones": [
    {"id": "T7", "kind": "wall_spot", "faces": ["Face_7"], "size_m": 0.002, "rule_size_m": 0.0007603, "user": "Part_1",
     "thickness_m": 0.0015206},
    {"id": "H13", "kind": "hole", "faces": ["Face_13"], "size_m": 0.0011781, "rule_size_m": 0.000589, "user": "Part_1",
     "radius_m": 0.00225, "valid_held": "curve"},
    {"id": "B2", "kind": "blend", "faces": ["Face_13", "Face_12"], "size_m": 0.002, "rule_size_m": 0.000442,
     "user": "Part_1"}]}
PICK = [{"id": "Face_13", "label": "Face 13"}]
PRE_NOTE = ("0.7603", "0.76", "0.442", "0.589", "11.5", "360")


def _session(sid, words=WORDS, *, made=True):
    notes = UN.clean([UN.make(words, source=UN.SOURCE_CHAT, turn=1)]) if words and made else []
    return SimpleNamespace(id=sid, user_notes=notes, request_txt=words if made else None, job_id=None,
                           messages=[{"role": "user", "content": words}] if words else [])


def _key(session):
    return PM.key_of(PM.notes_of(session.user_notes, session.request_txt), PM.NOTES_ONLY["table"])


def _check(sid, mark):
    """The stored check: a confirmed FEA part whose stage sizing is `mark` (PLAN-fea-22's fact)."""
    GC._store_json(GC.check_object_key(sid, "scout.json"),
                   {"status": GC.STATUS_READY, "session_id": sid, "written_at": time.time(), "source": {"sha256": "x"},
                    "facts": {FC.PLAN_FACT_KEY: mark}})


def _sizing() -> dict:
    """The stage's sizing marker as it is written: its own clock (TIME-11) ten minutes from NOW - never from when this
    module was imported (CHAT-N12: in a long shard the tests ran more than 600 s after import, the marker had run out,
    and the sizing was no longer under way)."""
    return {"sizing": True, "token": "t1", "until": time.time() + 600}


SIZED = {"sized": True, "token": "t1"}


def _read_before_sizing(s):
    """What dev kept: the reading of the typed 2 mm made while the stage was still sizing - no cost."""
    PM._write(s.id, PM.MATCHES, {"key": _key(s), "status": "done", "at": time.time(),
                                 PM.COST_AFTER_SIZING: {"user_notes": s.user_notes, "request_txt": s.request_txt,
                                                        "owner_id": "u1"}})


@pytest.fixture(autouse=True)
def _check_plan(monkeypatch):
    monkeypatch.setattr(FC, "_kept_plans", lambda sid: {FC.PLAN_FULL: CHECK_PLAN})
    monkeypatch.setattr(FC, "confirmed_plan_choice", lambda sid: FC.PLAN_FULL)
    monkeypatch.setattr(ML, "PLAN_POLL_S", 0.02)
    monkeypatch.setattr(ML, "PLAN_WAIT_S", 0.1)                 # the wait is real: kept short here


# 1. while the plan is worked out, nothing said is the plan before the notes

def test_notes_read_while_the_part_was_still_sized_are_pending_never_the_checks_plan():
    s = _session("n8-sizing")
    _check(s.id, _sizing())
    _read_before_sizing(s)
    assert ML.notes_state(s.id, s) == ML.NOTES_PENDING           # was "not_costed": the check's plan said as the plan
    assert ML.notes_state(s.id) == ML.NOTES_PENDING              # (read from the stored reading alone too)
    assert asyncio.run(ML.next_run_plan(s.id, session=s, wait_s=0)) == {"pending": ML.NOTES_PENDING}
    # the card's checklist keeps saying it is being worked out (the console keeps asking), never "our default"
    assert PM.waits_for_sizing(PM._read(s.id, PM.MATCHES), s.id) == "sizing"
    assert PR.cost_state(s, None) == PR.COST_PENDING


def test_a_sizing_that_ended_unsized_leaves_the_reading_not_costed_as_before():
    s = _session("n8-unsized")
    _check(s.id, {"sized": False, "why": "out of time", "stopped": "clock"})
    _read_before_sizing(s)
    assert ML.notes_state(s.id, s) == ML.NOTES_NOT_COSTED


def test_the_reading_is_read_again_the_moment_the_sizing_lands(monkeypatch):
    s = _session("n8-landed")
    queued = []
    monkeypatch.setattr(PM, "enqueue_reading", lambda sid, key, notes, req, **kw: queued.append((sid, key, kw)) or True)
    # the worker's step: no cost while the stage sizes the part - kept as waiting for it, with what reads it again
    _check(s.id, _sizing())
    PM._write(s.id, PM.MATCHES, {"key": _key(s), "status": "done", "at": time.time(), "cost_pending": True})
    assert PM.keep_cost(s.id, _key(s), None, after_sizing={"user_notes": [], "request_txt": WORDS, "owner_id": "u1"})
    assert PM._read(s.id, PM.MATCHES)[PM.COST_AFTER_SIZING]["owner_id"] == "u1"
    assert not PM.cost_when_sized(s.id) and not queued          # not sized yet: nothing to read it again against
    # the sizing lands on the check: the notes are read again at once, not at the user's next message
    GC._store_json(GC.check_object_key(s.id, "scout.json"),
                   {"status": GC.STATUS_READY, "session_id": s.id, "written_at": time.time(),
                    "source": {"sha256": "x"}, "facts": {FC.PLAN_FACT_KEY: _sizing()}})
    assert GC.store_plan_fact(s.id, "t1", lambda mark: {"sized": True, "full": {}})
    assert queued and queued[0][:2] == (s.id, _key(s)) and queued[0][2]["owner_id"] == "u1", queued
    # a reading costed after its sizing is the plan as before
    PM._write(s.id, PM.MATCHES, {"key": _key(s), "status": "done", "at": time.time(), "cost": {"after": {}}})
    assert PM.waits_for_sizing(PM._read(s.id, PM.MATCHES), s.id) == ""


def test_words_typed_before_the_plan_is_made_are_not_in_any_plans_sizes():
    """The Sizes view and the chat before the check is confirmed: the typed 2 mm is in the conversation only (it is
    taken as a note when the check is confirmed), so the check's own 0.44-11.5 mm plan is not served as the plan."""
    s = _session("n8-typed", made=False)
    _check(s.id, SIZED)                                             # drawn and sized, not confirmed yet
    assert ML.notes_state(s.id, s) == ML.NOTES_TYPED
    assert asyncio.run(ML.next_run_plan(s.id, session=s, wait_s=5)) == {"pending": ML.NOTES_TYPED}
    got = asyncio.run(PS.next_payload(s.id, s))
    assert got["pending"] is True and got["pending_why"] == ML.NOTES_TYPED and got["words"], got
    assert PS.PENDING_WORKING.endswith("…") and "..." not in PS.PENDING_WORKING
    assert "faces" not in got
    # words that ask nothing of the mesh leave the check's plan the plan
    plain = _session("n8-plain", words="FEA please, static stress", made=False)
    _check(plain.id, SIZED)
    assert ML.notes_state(plain.id, plain) == ML.NOTES_NONE


def test_between_the_confirm_and_the_intake_keeping_the_notes_the_words_are_still_only_typed():
    """CHAT-N10: confirming the check writes no notes (application/geometry_confirmation) - until the intake's turn
    after it keeps them, the words are still only typed: no window where the check's plan is served unmarked."""
    s = _session("n10-window", made=False)
    _check(s.id, SIZED)
    GC._store_json(GC.check_object_key(s.id, "scout.json"),
                   {**GC.read_check(s.id), "confirmed": {"confirmed_at": time.time()}})
    assert ML.notes_state(s.id, s) == ML.NOTES_TYPED
    assert asyncio.run(ML.next_run_plan(s.id, session=s, wait_s=0)) == {"pending": ML.NOTES_TYPED}
    assert asyncio.run(PS.next_payload(s.id, s))["pending"] is True
    # the intake submits with the words kept as notes: from then on the notes' own reading and cost say the state
    kept = SimpleNamespace(id=s.id, user_notes=UN.clean([UN.make(WORDS, source=UN.SOURCE_CHAT, turn=1)]),
                           request_txt=WORDS, job_id=None, messages=s.messages)
    assert ML.notes_state(s.id, kept) == ML.NOTES_UNREAD
    assert asyncio.run(ML.next_run_plan(s.id, session=kept, wait_s=0)).get("pending")
    # and a run dispatched (its request cleared) never reads its first words as typed again
    assert ML.notes_state(s.id, SimpleNamespace(**{**vars(s), "job_id": "j1"})) == ML.NOTES_NONE


def test_a_question_while_the_plan_is_worked_out_is_given_no_figure_of_the_plan_before_the_notes(monkeypatch):
    s = _session("n8-question")
    _check(s.id, _sizing())
    _read_before_sizing(s)
    told = {}

    async def write(b, **kw):
        told["brief"] = b
        return {"text": "Still working out the sizes with your 2 mm.", "source": "model", "why": ""}

    monkeypatch.setattr(RW, "write", write)
    monkeypatch.setattr(RW, "part_facts", lambda sid: {"thinnest_wall": {
        "mm": 1.5206, "where": "a thin spot on Face_7", "face": "Face_7", "planned_size_mm": 0.7603,
        "planned_through_wall": 2.0, "needed": 2.0, "what_this_is": ML.PLAN_WALL_NOTE}})
    monkeypatch.setattr(RW, "model_plan", lambda session, view=None: {})
    monkeypatch.setattr(RW, "reader_question", lambda sid: "")
    check_numbers = {"known": True, "coarsest_mm": 11.5, "finest_mm": 0.442, "elements": 360324,
                     "element_order": 2}
    asyncio.run(PR.say(s, words="how many elements through the thinnest wall?",
                       did=[RW.item("how many elements through the thinnest wall?", RW.NOTHING, why="a question")],
                       plain="", owner_id="u1", where="plan_question", plan=check_numbers, card={"status": "none"},
                       view={"status": "done", "rows": []}))
    said = json.dumps(told["brief"], default=str)
    for figure in PRE_NOTE:
        assert figure not in said, (figure, said)
    assert ML.PLAN_PENDING in said                                # said as being worked out with their words
    assert "1.5206" in said and "Face_7" in said                  # the part's own wall: where and how thick


def test_the_part_facts_drop_the_earlier_plans_wall_numbers_while_the_notes_are_costed(monkeypatch):
    s = _session("n8-wall")
    _check(s.id, _sizing())
    _read_before_sizing(s)
    monkeypatch.setattr(ML, "kept_plan", lambda sid: dict(CHECK_PLAN))
    monkeypatch.setattr(ML, "costed_held_walls", lambda sid: {})
    wall = RW._check_facts(s.id).get("thinnest_wall") or {}
    assert wall.get("face") == "Face_7" and "planned_size_mm" not in wall and wall.get("planned") == ML.PLAN_PENDING


# 2. once settled, the chat, the card and the size map say one size at a face, with one reason

def test_the_size_at_face_13_is_the_size_maps_with_its_reason():
    got = ML.planned_at(NOTES_PLAN, PICK)["faces"]["Face_13"]
    assert got["planned_size_mm"] == 1.1781 and got["set_by"]["kind"] == "hole", got
    assert got["size_and_why"] == "1.18 mm - the 4.5 mm hole needs it to mesh validly", got
    # the Sizes view's line for the same face, from the same plan, is the same words
    zone = PS.face_sizes(NOTES_PLAN, ["Face_13"])["Face_13"]
    assert PS.line(zone["size_mm"], zone["zone"], NOTES_PLAN) == got["size_and_why"]
    # a face no zone reaches is the plan's overall size, said so
    other = ML.planned_at(NOTES_PLAN, [{"id": "Face_40"}])["faces"]["Face_40"]
    assert other["planned_size_mm"] == 2.0 and other["size_and_why"].startswith("2 mm - "), other


def test_a_settled_plan_answers_the_pick_with_the_size_and_why_the_map_shows():
    s = _session("n8-settled")
    _check(s.id, SIZED)
    PM._write(s.id, PM.MATCHES, {"key": _key(s), "status": "done", "at": time.time() - 5, "cost_pending": True})
    PC.keep_notes_plan(s.id, PC.zones_kept(NOTES_PLAN))
    PM._write(s.id, PM.MATCHES, {"key": _key(s), "status": "done", "at": time.time() - 5, "cost": {"after": {}}})
    plan = asyncio.run(ML.next_run_plan(s.id, session=s, wait_s=0))
    assert plan.get("with_your_notes") and not plan.get("pending"), plan
    face = asyncio.run(ML.at_plan_step(s.id, PICK, session=s, plan=plan))["planned_for_the_next_run"]["faces"]["Face_13"]
    assert face["planned_size_mm"] == 1.1781, face
    assert face["size_and_why"].startswith("1.18 mm - ") and "4.5 mm hole needs it to mesh validly" in \
        face["size_and_why"], face


# 3. Proceed's hold: the route's words, counted from the preview, a minute at most

def test_proceed_held_on_the_preview_names_what_this_route_measures_and_for_how_long():
    preview = {"status": "scouted", "preview": "running", "preview_at": 1000.0, "written_at": 1000.0,
               "facts": {"preview": True}}
    fea = preview_hold(preview, 1015.0, fea=True)
    assert fea == STILL_MEASURING_FEA.format(s=45) and "opening" not in fea and "few seconds" not in fea, fea
    assert "opening" in preview_hold(preview, 1015.0)            # a flow part's words still name its openings
    # rewrites after the preview (a naming landed on it, the size choice stored) never restart the minute
    rewritten = dict(preview, written_at=1290.0)
    assert preview_hold(rewritten, 1295.0, fea=True) == ""
