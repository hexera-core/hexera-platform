# Responsibility: Verify CHAT-N11 (dev, 12 Dec, session d0c8d8ae, Motor_Yacht_probe.3dm, "external CFD"): the plan card
#       read "Engine: hex core", "Input: Loose surfaces (20,437 of 20,641 faces are in no solid)" and "Hex core wraps the
#       loose surfaces into one closed wall first, then meshes the flow around that wall", and "which mesher will you
#       use, and why?" was answered "a snapped cube mesh ... the part check is still being drawn". The message was taken
#       while the part was drawn (it stands before the confirm's declaration in the stored conversation), the writer was
#       told no engine and offered both meshers' ways with loose surfaces, and its reply was kept after the confirm and
#       the plan card. Every writer at the plan step is told the card as it is on screen, from the card's own builder,
#       and the check's true state; a reply the check moved on from is written again as things stand.
# Boundaries: the stores are the in-memory doubles; nothing calls a model.
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import geometry_check as GC
from meshpipeline.application import loose_surface as LS
from meshpipeline.application.geometry_confirmation import CONFIRMED_MARK
from meshpipeline.application.geometry_hold import DRAWING_MARK, WAIT_REPLY
from meshpipeline.engines.fitness import RULE_WORDS

ASKED = "which mesher will you use, and why?"
DECLARED = (f"{CONFIRMED_MARK} the file is a solid body (motor yacht hull and superstructure), input_kind solid-body; "
            "the fluid flows around it.")
PLAN_LINE = "Here's the plan. Tell me any mesh requirements here, then say go or press Proceed."
YPLUS = ("For the flow around it, I've assumed air at 20 °C at 10 m/s, with wall functions (y⁺ 30–300) - OK, or tell me "
         "what to change.")
COUNT = {"faces": 20641, "loose": 20437, "solids": 28}
FIT = {"engine": "bodyfit", "rule": "ENG-13", "reason": "the first pick its declaration sets for this case",
       "heads_up": ""}


def _check(sid: str, status: str = "ready", confirmed: bool = True) -> None:
    GC._store_json(GC.check_object_key(sid, "scout.json"),
                   {"status": status, "session_id": sid, "facts": {LS.COUNT_KEY: COUNT},
                    "progress": {"current": "Checked in 5 min 48 s"}})
    if confirmed:
        GC._store_json(GC.check_object_key(sid, "confirmed.json"), {"confirmed_at": 1.0})


def _session(sid: str, *, planned: bool = True) -> SimpleNamespace:
    msgs = [{"role": "user", "content": "external CFD"}, {"role": "user", "content": ASKED},
            {"role": "assistant", "content": DECLARED}, {"role": "assistant", "content": PLAN_LINE},
            {"role": "assistant", "content": YPLUS}]
    return SimpleNamespace(
        id=sid, request_txt="External flow around motor yacht hull and superstructure." if planned else None,
        purpose="external_cfd" if planned else None, mesh_engine="bodyfit" if planned else None,
        input_kind="solid-body", dimensionality="3D", domain="motor yacht hull and superstructure external flow",
        intake_gate={"selection": {"engine": "bodyfit", "recommendation": {"engine": "bodyfit", "fits": [FIT]}}},
        intake_patches=[{"name": "wall", "role": "wall"}, {"name": "farfield", "role": "farfield"}],
        messages=msgs, user_notes=[], job_id=None, intake_submitted=True)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    from meshpipeline.application import fea_check, mesh_lookup
    monkeypatch.setattr(fea_check, "planned_sizes", lambda _sid, facts=None: {})
    monkeypatch.setattr(RW, "reader_question", lambda _sid: "")
    monkeypatch.setattr(RW, "card_view", lambda _s: {"status": "ready", "rows": []})

    async def no_plan(_sid, *, session=None, wait_s=None):
        return {}
    monkeypatch.setattr(mesh_lookup, "next_run_plan", no_plan)


def _note(session) -> dict:
    sent = []

    async def ask(messages, *, job_id="", user_id=""):
        sent.append(messages)
        return "Hex core."
    asyncio.run(PR.say(session, words=ASKED, did=[RW.item(ASKED, RW.NOTHING)], plain="x", owner_id="u",
                       where="plan_question", view={"status": "done", "rows": []}, ask_fn=ask))
    return json.loads(sent[0][-1]["content"].split("\n", 1)[1])


def test_the_plan_step_writer_is_told_the_cards_engine_its_reasons_and_the_checks_true_state():
    s = _session("n11-card")
    _check(s.id)
    note = _note(s)
    card = note["facts"]["the_plan_card_on_screen"]
    assert card["engine"] == "hex core", card
    assert card["input"] == LS.input_words(COUNT)
    assert card["checked_line"].startswith("Hex core wraps the loose surfaces into one closed wall first"), card
    assert RULE_WORDS["ENG-13"] in card["why_this_engine"], card
    check = note["facts"]["the_part_check"]
    assert check["state"] == RW.CHECK_PLANNED and check["took"] == "Checked in 5 min 48 s"
    assert check["the_app_asked"] == YPLUS
    # the loose surfaces are told the card's engine's way only - never snappyHexMesh's beside it
    how = note["part"]["mostly_loose_surfaces"]["how_it_is_meshed_for_flow_around_it"]
    assert list(how) == ["with hex core (the plan card's engine)"] and "snappy" not in json.dumps(how).lower()


def test_no_engine_on_the_card_is_said_as_not_chosen_yet_never_guessed():
    s = _session("n11-none", planned=False)
    _check(s.id)
    assert RW.plan_card_said(s) == {"rule": RW.RULE_CARD_SAID, "engine": RW.ENGINE_NOT_CHOSEN}
    assert RW.check_state(s.id, s.messages, planned=False)["state"] == RW.CHECK_PLANNING
    # the loose surfaces keep both ways while no engine is named (neither said as the plan's)
    part = {"mostly_loose_surfaces": LS.chat_count_fact({LS.COUNT_KEY: COUNT})}
    assert RW.with_card_engine(part, RW.plan_card_said(s)) == part


def test_words_while_the_part_is_drawn_are_told_no_engine_is_chosen():
    stub = []

    async def ask(messages, *, job_id="", user_id=""):
        stub.append(messages)
        return "Nothing is chosen yet."
    got = asyncio.run(RW.while_checking([{"role": "user", "content": ASKED}], ASKED, fallback=WAIT_REPLY,
                                        ask_fn=ask))
    assert got.startswith(DRAWING_MARK)
    facts = json.loads(stub[0][-1]["content"].split("\n", 1)[1])["facts"]
    assert facts["the_plan_card_on_screen"]["engine"] == RW.ENGINE_NOT_CHOSEN
    assert facts["the_part_check"]["state"] == RW.CHECK_DRAWN


def test_a_reply_the_check_moved_on_from_is_written_again_as_things_stand(monkeypatch):
    from contextlib import asynccontextmanager

    from meshpipeline.api.v1 import chat as CHAT
    s = _session("n11-moved")
    _check(s.id)
    monkeypatch.setattr(RW, "check_moved_on", lambda _sid: True)

    @asynccontextmanager
    async def db():
        yield None

    class Repo:
        async def get_for_owner(self, _db, _sid, _owner, organization_id=None):
            return s
    told = {}

    async def say(session, *, words, did, plain, owner_id, where, stage, **_kw):
        told.update(words=words, plain=plain, where=where, stage=stage)
        return {"text": "Hex core - it wraps the loose surfaces first.", "source": "model", "why": ""}
    monkeypatch.setattr(CHAT, "get_db", db)
    monkeypatch.setattr(PR, "say", say)
    got = asyncio.run(CHAT._after_the_check(Repo(), "u", s.id, "o", text=ASKED))
    assert got == "Hex core - it wraps the loose surfaces first." and not got.startswith(DRAWING_MARK)
    assert told["stage"] == RW.MOVED_ON_STAGE and told["words"] == ASKED
    # the fallback is the true line: the card's engine, never "being drawn"
    assert told["plain"].startswith("The part check is done and confirmed. The plan on the card uses hex core: hex "
                                    "core wraps the loose surfaces"), told["plain"]
    # still being drawn: the first reply stands
    monkeypatch.setattr(RW, "check_moved_on", lambda _sid: False)
    assert asyncio.run(CHAT._after_the_check(Repo(), "u", s.id, "o", text=ASKED)) == ""


def test_the_intake_turn_at_the_plan_step_is_told_the_same_card():
    # "which mesher will you use, and why?" reads as the intake's at the plan step (a plan word, plan_talk.INTAKE)
    from meshpipeline.agents.intake import plan_talk as PT
    assert PT.reading(ASKED) == PT.INTAKE
    s = _session("n11-intake")
    _check(s.id)
    state = {"session_id": s.id, "request_txt": s.request_txt, "purpose": s.purpose, "engine": s.mesh_engine,
             "input_kind": s.input_kind, "dimensionality": "3D", "domain": s.domain, "intake_gate": s.intake_gate,
             "intake_patches": s.intake_patches, "messages": s.messages, "user_notes": []}
    card_s = RW.card_session_of(state)
    block = RW.plan_card_block(RW.plan_card_said(card_s), RW.check_state(card_s.id, card_s.messages, planned=True))
    assert '"engine": "hex core"' in block and RULE_WORDS["ENG-13"] in block and RW.CHECK_PLANNED in block, block
    assert RW.plan_card_block({"rule": RW.RULE_CARD_SAID}, {}) == ""
