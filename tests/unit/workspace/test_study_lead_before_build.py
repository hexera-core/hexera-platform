# Responsibility: Verify how Opus's replies and Proceed behave before a build (dev, 18 Dec), with the recorded words:
#   "Proceed" typed while Opus is on its first answer starts nothing and reaches Opus after that answer (518ad6c4); the
#   reply to "why do u take so long to reply" is given only true facts about the app (f6682737); a file the FEA route
#   takes is never turned away before a route (12a82b63 and f6682737, one IGES); the file's unit is asked for when it is
#   what the part check waits for (f7da0adf, a BREP).
# Boundaries: the REAL chat route, message authority, card record and history; Opus's turn and the writer's model are
#   scripted (tests/unit/agents/intake/test_standard_questionnaire, test_unit_left_to_the_stage). No network, no model.
from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from tests.unit.agents.intake.test_standard_questionnaire import FEA_DECL, SID, OpusChat, _run

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.agents.intake import message as msg  # noqa: E402
from meshpipeline.agents.intake import reply_writer as RW  # noqa: E402
from meshpipeline.agents.intake import unit_clarification as uc  # noqa: E402
from meshpipeline.api.v1 import chat  # noqa: E402
from meshpipeline.application import card_rule as CR  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402
from meshpipeline.application import fea_check  # noqa: E402
from meshpipeline.application import geometry_hold as gh  # noqa: E402
from meshpipeline.application import surface_check as SC  # noqa: E402
from meshpipeline.contracts.geometry_units import LengthUnit  # noqa: E402
from meshpipeline.engineer.ws_tools import study_lead as T  # noqa: E402

FAMILY = "FEA. Give me a mesh family of this bracket: coarse, medium and fine."
WHY_SLOW = "why do u take so long to reply, what r u doing"


async def _thinking(monkeypatch, turn=None, reply="Here is the family card.", proceed=False):
    """The recorded chat up to the part check's confirm, Opus still on its first answer."""
    world = await _run(monkeypatch, [("say", FAMILY)])
    opus = OpusChat(world, monkeypatch, turn, reply=reply)
    opus.at_once, opus.proceed = False, proceed
    out = await world.proceed_on_stage(FEA_DECL)
    assert EC.applies(world.session) and EC.owed(str(SID))["status"] == "thinking"
    return world, opus, out


async def _history():
    return await chat.get_chat_history(SID, owner_id="alice", organization_id="")


def _said(world):
    return [(m["role"], m["content"]) for m in world.session.messages]


# --------------------------------------------------------------------------------- 1. Proceed before a card is up
async def test_no_proceed_is_shown_until_a_card_is_up(monkeypatch):
    world, opus, out = await _thinking(monkeypatch, reply="Plan: 2 mm tets.", proceed=True)
    assert out.reply_later and out.awaiting_confirmation is False and not (out.brief or {}).get("proceed_ask")
    h = await _history()
    assert h["awaiting_confirmation"] is False and not h["brief"].get("proceed_ask") and h["engineer_reply"] == opus.key
    opus.finish()
    got = await opus.poll()
    assert got["awaiting_confirmation"] is True and got["brief"]["proceed_ask"]
    await world.say("Proceed")                                            # seen: the button starts it
    assert world.dispatched is True


async def test_the_recorded_proceed_waits_for_opus_and_starts_nothing(monkeypatch):
    world, opus, _ = await _thinking(monkeypatch)
    first = opus.key
    out = await world.say("Proceed")
    assert world.dispatched is False and len(opus.asked) == 1             # (the old code started one plain mesh here)
    assert out.reply_later and out.engineer_reply not in ("", None, first) and not out.brief.get("proceed_ask")
    assert (await opus.poll(out.engineer_reply)) == {"status": "thinking", "doing": EC.WAITING_WORDS}

    refused = []

    def family(s, text):
        CR.put_up(str(SID), "family", "st_1", "Mesh family \u00b7 3 sizes")
    opus.turn = family
    opus.finish()                                                         # its first answer, with the family card
    opus.turn = lambda s, text: refused.append(CR.approved(s, "family", "st_1", text))
    opus.reply = "The family card is ready. Press Proceed on it to build the three meshes."
    got = await opus.poll(first)
    assert got["reply"] == "Here is the family card." and got["next_reply"] == out.engineer_reply
    assert [a["text"] for a in opus.asked[1:]] == ["Proceed"] and opus.asked[1]["key"] == out.engineer_reply
    opus.finish()
    assert refused == [CR.BEFORE_CARD]                                    # sent before the card: it approves nothing
    after = await opus.poll(out.engineer_reply)
    assert after["reply"].startswith("The family card is ready") and world.dispatched is False
    assert [w for r, w in _said(world) if r == "assistant"][-2:] == ["Here is the family card.", after["reply"]]
    # the same word now that the card has been seen is Opus's to take
    opus.turn = lambda s, text: refused.append(CR.approved(s, "family", "st_1", text))
    await world.say("Proceed")
    opus.finish()
    assert refused[-1] == "" and world.dispatched is False


async def test_whichever_message_the_page_polls_both_answers_come_and_it_is_sent_on_once(monkeypatch):
    world, opus, _ = await _thinking(monkeypatch, reply="First.", proceed=True)
    first = opus.key
    second = (await world.say("go")).engineer_reply
    opus.finish()
    assert (await opus.poll(second))["status"] == "thinking" and len(opus.asked) == 2
    opus.reply = "Second."
    opus.finish()
    assert (await opus.poll(second))["reply"] == "Second."
    assert (await opus.poll(first))["reply"] == "First."                  # the first answer is never dropped
    await _history()
    assert len(opus.asked) == 2 and [w for r, w in _said(world) if r == "assistant"][-2:] == ["First.", "Second."]
    assert world.dispatched is False


async def test_a_reload_sends_the_waiting_message_on(monkeypatch):
    world, opus, _ = await _thinking(monkeypatch, reply="First.", proceed=True)
    second = (await world.say("Proceed")).engineer_reply
    assert (await _history())["engineer_reply"] == opus.key               # still the first answer
    opus.finish()
    h = await _history()
    assert h["engineer_reply"] == second and h["messages"][-1]["content"] == "First."


async def test_two_messages_that_wait_go_together_in_order(monkeypatch):
    world, opus, _ = await _thinking(monkeypatch, reply="First.", proceed=True)
    await world.say("make the fine one 1 mm")
    key = (await world.say("Proceed")).engineer_reply
    opus.finish()
    await opus.poll(key)
    assert opus.asked[-1]["text"] == "make the fine one 1 mm\nProceed" and opus.asked[-1]["key"] == key


async def test_a_failed_first_answer_is_said_so_and_the_next_words_are_the_first_turn_again(monkeypatch):
    world, opus, _ = await _thinking(monkeypatch)
    row = EC.owed(str(SID))
    EC._write_owed(str(SID), {**row, "status": "failed", "reply": EC.NO_ANSWER})
    got = await opus.poll()
    assert got["reply"] == EC.NO_PLAN_YET and "press Proceed" not in got["reply"] and not got["brief"].get("proceed_ask")
    await world.say("Proceed")
    assert world.dispatched is False and len(opus.asked) == 2
    assert FAMILY in opus.asked[1]["text"] and opus.asked[1]["text"].endswith("Proceed")
    assert gh.CONTINUE_TEXT not in opus.asked[1]["text"] and EC.sent_before_card(str(SID))


async def test_an_answer_with_no_plan_leaves_nothing_to_start(monkeypatch):
    world, opus, _ = await _thinking(monkeypatch, reply="Which load matters most?", proceed=False)
    opus.finish()
    got = await opus.poll()
    assert got["awaiting_confirmation"] is False and not got["brief"].get("proceed_ask")
    await world.say("Proceed")
    assert world.dispatched is False and opus.asked[-1]["text"] == "Proceed"


async def test_start_plan_is_refused_on_words_sent_before_the_plan_was_up(monkeypatch):
    world, opus, _ = await _thinking(monkeypatch, reply="Plan: 2 mm tets.", proceed=True)
    key = (await world.say("go")).engineer_reply
    opus.finish()
    opus.turn = lambda s, text: T.start_plan(s, {"said": text})
    await opus.poll(key)
    opus.finish()
    await opus.poll(key)
    assert CR.BEFORE_CARD in opus.said["refused"] and world.dispatched is False


async def test_a_turn_no_worker_took_is_failed_at_once(monkeypatch):
    from meshpipeline.contracts import geometry_check as seam
    world, opus, _ = await _thinking(monkeypatch, reply="Plan.", proceed=True)
    opus.finish()
    await opus.poll()

    def gone(**kw):
        raise RuntimeError("no queue")
    monkeypatch.setattr(seam, "_engineer_talk_enqueuer", gone)
    out = await world.say("why 2 mm?")
    assert out.reply == EC.NO_ANSWER and EC.owed(str(SID))["status"] == "failed"


# --------------------------------------------------------------------------------- 2. true facts about itself
def _writer(answers):
    sent: list = []

    async def ask(messages, **kw):
        sent.append(messages)
        return answers[min(len(sent), len(answers)) - 1]
    ask.sent = sent
    return ask


def _sent(seconds_ago) -> None:
    clock = getattr(RW, "MESSAGE_AT", None)          # (source from before 18 Dec has none: it fails on what it says)
    if clock is not None:
        clock.set(None if seconds_ago is None else time.time() - seconds_ago)


def _note(ask, n=0) -> dict:
    text = ask.sent[n][-1]["content"]
    return json.loads(text.split("\n", 1)[1]) if isinstance(text, str) else {}


def _check(monkeypatch, check):
    from meshpipeline.application import geometry_check, model_spec
    monkeypatch.setattr(geometry_check, "read_check", lambda sid: check)
    monkeypatch.setattr(model_spec, "_facts", lambda sid: {"bodies": []})
    monkeypatch.setattr(RW, "part_seen_of", lambda sid: None)


async def test_the_recorded_question_is_answered_from_true_facts(monkeypatch):
    _check(monkeypatch, {"status": "ready", "facts": {}, "proposal": {}})
    _sent(41)
    ask = _writer(["I don't know why that one took long."])
    await RW.before_route([{"role": "user", "content": WHY_SLOW}], WHY_SLOW, session_id=str(SID), ask_fn=ask)
    assert "about_this_app" in _note(ask)                                 # (the old note held no fact about the app)
    me = _note(ask)["about_this_app"]
    assert me["the_part"] == RW.PART_READ_ONCE and "does not read, measure or check the part again" in me["the_part"]
    assert me["seconds_this_message_has_waited"] in (41, 42) and me["why_an_earlier_reply_took_long"] == RW.NOT_KNOWN
    system = ask.sent[0][0]["content"]
    assert "answer from about_this_app" in system and "say plainly that you don't know" in system


async def test_while_the_part_is_read_the_step_is_the_fact_and_no_clock_is_made_up(monkeypatch):
    _check(monkeypatch, {"status": "scouted", "facts": {}, "progress": {"current": "Measuring the walls"}})
    _sent(None)
    me = RW.about_this_app(str(SID))
    assert me["the_part"] == RW.PART_BEING_READ and me["happening_now"] == "Measuring the walls"
    assert me["seconds_this_message_has_waited"] == RW.NOT_KNOWN


async def test_opus_is_given_the_same_facts(monkeypatch):
    from meshpipeline.engineer import ws_registry as WR
    WR.load_all()
    prompt = " ".join(WR.prompt_text("lead").split())
    assert "the part is read once in a chat" in prompt and "say plainly that you don't know" in prompt
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k", "status": "thinking", "since": time.time() - 12})
    monkeypatch.setattr(EC, "waiting", lambda sid: None)
    s = SimpleNamespace(session_id=str(SID), role="lead", s={}, t={"words": WHY_SLOW, "context": {}})
    assert any("reached you 12 s after" in x for x in T.LEAD._this_message(str(SID), s))
    # one that waited behind the first answer was sent 90 s ago, though it was handed over only now
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k", "status": "thinking", "since": time.time(), "early": True})
    monkeypatch.setattr(EC, "waiting", lambda sid: {"key": "k", "sent": time.time(), "at": time.time() - 90})
    told = " ".join(T.LEAD._this_message(str(SID), s))
    assert "reached you 90 s after" in told and "it approves nothing" in told


# ----------------------------------------------------------------- 3. one file, one answer before and after the route
#: A SOLIDWORKS IGES AS THE SCOUT READS IT: loose faces, no solid entity, the clean check's complaint not an open shell -
#: the FEA panel says "Not clean - we'll still try" and plans a solid mesh (session 12a82b63)
IGES = {"source_format": "iges", "solids": 0, "scale_to_m": 0.001, "size_mm": [120.0, 80.0, 40.0],
        "validity": {"clean": False, "kind": "brep", "summary": "x",
                     "reasons": [{"code": "bad_orientation", "severity": "error", "message": "a face is turned over"}]}}
OPEN = {**IGES, "validity": {"clean": False, "kind": "brep", "reasons": [
    {"code": "open_shell", "severity": "error", "message": "hole or open surface"}]}}
ASKED = "can you mesh this file?"


def test_the_file_the_fea_route_plans_is_never_said_to_have_no_solid():
    assert fea_check.blocker(IGES, [], live=False)[0] == ""              # what the route does with it
    assert SC.chat_fact(IGES, live=True) is None                         # (the old code: "can only be a shell mesh ...")
    fea = SC.routes_for_chat(IGES)["FEA"]
    assert fea["goes_ahead"] and fea["meshed_as"] == "solid" and "sewn into a solid" in fea["how"]
    assert fea["the_part_panel_will_say"] == "Not clean - we'll still try"


def test_a_file_the_route_does_stop_is_said_with_the_routes_own_words():
    gap = {**OPEN, "fea_measure": None}
    from meshpipeline.cad.fea_measure import FACT_KEY
    gap = {**OPEN, FACT_KEY: {"measured": True, SC.KEY: {"kind": "gap", "faces": 9, "sheets": 1}}}
    stop, _kind, way = fea_check.blocker(gap, [], live=False)
    fea = SC.routes_for_chat(gap, live=False)["FEA"]
    assert stop and fea == {"goes_ahead": False, "why": stop, "way_on": way}
    assert SC.routes_for_chat(gap, live=False)["CFD, flow around the part"]["goes_ahead"]
    sheet = {**OPEN, FACT_KEY: {"measured": True, SC.KEY: {"kind": "surface", "faces": 9, "sheets": 1}}}
    assert SC.routes_for_chat(sheet)["FEA"]["meshed_as"] == "shell" and SC.routes_for_chat({}) == {}


async def test_before_a_route_the_reply_never_sends_the_user_for_another_file(monkeypatch):
    _check(monkeypatch, {"status": "ready", "facts": IGES, "proposal": {}})
    ask = _writer(["The file isn't one closed solid, so please re-export it as a STEP for a solid mesh.",
                   "Yes. FEA sews its faces into a solid first, so there's no need to re-export it."])
    got = await RW.before_route([{"role": "user", "content": ASKED}], ASKED, session_id=str(SID), ask_fn=ask)
    note = _note(ask)
    assert "the_file" not in note.get("part", {}) and note["facts"][RW.ROUTES_KEY]["FEA"]["goes_ahead"] is True
    assert len(ask.sent) == 2 and "takes this one as it is" in ask.sent[1][-1]["content"]
    assert got.startswith("Yes. FEA sews")


def test_flow_through_a_broken_surface_is_said_as_the_stage_says_it():
    from meshpipeline.application import geometry_confirmation as GC
    assert SC.routes_for_chat(IGES)["CFD, flow through the part"]["goes_ahead"] is True
    inside, surface = {"mapped": True, "has_inside": False}, {"open_edges_not_openings": 3, "pieces": 1}
    through = SC.routes_for_chat({**IGES, "inside": inside, "surface": surface})["CFD, flow through the part"]
    assert through["goes_ahead"] is False and "3 open edges" in through["why"]
    assert through["why"] == GC.flow_question(inside, [], surface)                # the 409 the stage's confirm gives
    open_inside = SC.routes_for_chat({**IGES, "inside": {"mapped": True, "has_inside": True}, "surface": surface})
    assert open_inside["CFD, flow through the part"]["goes_ahead"] is True


@pytest.mark.parametrize("said, flagged", [
    ("The file isn't one closed solid, so a solid mesh needs a STEP re-export, or use shells.", True),
    ("Upload the part as one closed solid.", True),
    ("Please save it as a STEP and send it again.", True),
    ("There's no need to re-export it.", False),
    ("You don't have to upload it again as a STEP.", False),
    ("You don\u2019t need to re-export anything.", False),
    ("FEA sews the faces into a solid, then meshes that.", False),
])
def test_the_guard_reads_an_ask_for_another_file(said, flagged):
    b = {"facts": {RW.ROUTES_KEY: SC.routes_for_chat(IGES)}}
    assert bool(RW.check(said, b)) is flagged


async def test_a_file_fea_cannot_take_may_still_be_asked_for_again(monkeypatch):
    from meshpipeline.cad.fea_measure import FACT_KEY
    gap = {**OPEN, FACT_KEY: {"measured": True, SC.KEY: {"kind": "gap", "faces": 9, "sheets": 1}}}
    _check(monkeypatch, {"status": "ready", "facts": gap, "proposal": {}})
    said = "Close the gaps in your CAD and export it again as a STEP."
    ask = _writer([said])
    assert await RW.before_route([{"role": "user", "content": ASKED}], ASKED, session_id=str(SID), ask_fn=ask) == said


# --------------------------------------------------------------------------------- 4. the unit, asked for when it holds
MISSILE = [1200.0, 150.0, 150.0]


class _Settled:
    """The message authority over a part check that is ready, on a file that states no unit (ext_missile.brep)."""

    def __init__(self, monkeypatch, gate=None, ready=True, size=None):
        self.gate, self.said, self.recorded = dict(gate or {}), [], []
        monkeypatch.setattr(gh, "measured_size_mm", lambda sid: MISSILE if size is None else size)
        monkeypatch.setattr(gh, "measured_unit_inference", lambda sid, words="": None)
        monkeypatch.setattr(gh, "check_ready", lambda sid: ready, raising=False)
        monkeypatch.setattr(gh, "stage_settles_unit", lambda sid: True)
        monkeypatch.setattr(gh, "hold_applies", lambda sid: None if ready else "wait")
        monkeypatch.setattr(gh, "stored_thermal", lambda sid: (False, ""))
        monkeypatch.setattr(gh, "upload_check_mode", AsyncMock(return_value=""))
        monkeypatch.setattr(gh, "ensure_fixed_unit", AsyncMock(return_value=None))

        async def record(db, *, owner_id, geometry_source_id, unit, organization_id=""):
            self.recorded.append(unit)
            return SimpleNamespace(interpretation_id=str(uuid.uuid4()))
        monkeypatch.setattr(uc, "record", record)

        async def set_gate(db, sid, gate):
            self.gate = dict(gate)

        async def append(db, sid, role, content, extra=None):
            self.said.append((role, content))
        self.messages = [{"role": "user", "content": "CFD, air at 200 m/s around this missile"}]
        self.locked = SimpleNamespace(id=SID, owner_id="alice", job_id=None, geometry_source_id=uuid.uuid4(),
                                      geometry_interpretation_id=None, intake_gate=self.gate, messages=self.messages)
        self.repo = MagicMock(append_message=AsyncMock(side_effect=append), set_intake_gate=AsyncMock(side_effect=set_gate),
                              bind_geometry_interpretation=AsyncMock(), get_for_update=AsyncMock(return_value=self.locked))

    async def say(self, words):
        self.locked.intake_gate = self.gate
        messages = [*self.messages, {"role": "user", "content": words}]
        inbound = msg.InboundMessage(session_id=SID, owner_id="alice", content=words, organization_id="org-1")
        return await msg._settle(inbound, AsyncMock(), gate=dict(self.gate), locked=self.locked, messages=messages,
                                 revision="r1", session_repo=self.repo, logger=MagicMock())

    async def refused(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def db():
            yield AsyncMock()
        self.locked.intake_gate = self.gate
        return await msg.ask_unit_that_holds(SID, "alice", session_repo=self.repo, db_factory=db, logger=MagicMock())


async def test_the_recorded_proceed_gets_the_unit_question(monkeypatch):
    part = _Settled(monkeypatch)
    got = await part.say("Proceed")
    assert got is not None and got.status is msg.MessageStatus.unit_question and got.answered
    assert "what unit the file is in" in got.reply and "1.2 m if millimetres" in got.reply
    assert "drawing" not in got.reply and part.said == [("assistant", got.reply)] and uc.holds_check(part.gate)
    again = await part.say("Proceed")                                     # never taken as a unit in silence
    assert again.reply == got.reply and part.recorded == []
    settled = await part.say("ok")
    assert part.recorded == [LengthUnit.millimetre] and settled.reply.startswith("The file is in millimetres.")
    assert not uc.holds_check(part.gate)


async def test_a_confirm_refused_for_the_unit_asks_in_the_chat_once(monkeypatch):
    part = _Settled(monkeypatch)
    question = await part.refused()
    assert await part.refused() == question and part.said == [("assistant", question)]
    settled = await part.say("it's in metres")
    assert part.recorded == [LengthUnit.metre] and "only thing I was waiting for" in settled.reply


async def test_other_words_are_answered_and_the_question_follows(monkeypatch):
    part = _Settled(monkeypatch)
    question = await part.refused()
    got = await part.say("why does that matter?")
    assert got.write_reply == msg.STAGE_UNIT and got.reply == question and part.recorded == []
    _check(monkeypatch, {"status": "ready", "facts": {}, "proposal": {}})
    ask = _writer(["The file only holds numbers, so 1200 could be 1.2 m or 1.2 km."])
    said = await RW.unit_holds([], "why does that matter?", question=question, session_id=str(SID), ask_fn=ask)
    assert said.startswith("The file only holds numbers") and said.endswith(question)
    assert "nothing is being drawn" in _note(ask)["stage"]


async def test_a_unit_question_asked_earlier_and_not_answered_is_asked_again(monkeypatch):
    part = _Settled(monkeypatch, gate=uc.asked({}, LengthUnit.metre))
    got = await part.say("Proceed")
    assert got.status is msg.MessageStatus.unit_question and "what unit the file is in" in got.reply
    assert part.recorded == []


async def test_while_the_part_is_still_being_checked_nothing_is_asked(monkeypatch):
    part = _Settled(monkeypatch, ready=False)
    got = await part.say("Proceed")
    assert got.status is msg.MessageStatus.geometry_hold and not uc.already_asked(part.gate)


async def test_no_size_is_the_plain_question(monkeypatch):
    part = _Settled(monkeypatch, size=[])
    got = await part.say("Proceed")
    assert got.reply.endswith("millimetres, centimetres, metres, or inches?") and "ok" not in got.reply.split()
