# Responsibility: Verify Areen's one-card rule (18 Dec) through the REAL chat route and message authority
#   (api/v1/chat -> agents/intake/message.accept) and the real card record (application/card_rule): each kind's card
#   and its title; a clear yes in words starts the card in front; a change puts up a new card and the old one shows
#   Replaced and can never start; only one card waits, across kinds, both ways (a study replaces the plan, Opus's new
#   plan replaces the study); a question starts nothing and puts up no card; an unclear "hmm ok" asks; a turn nobody
#   typed never approves; and the lead's real prompt text says the rule. Opus's turns are scripted (what it would
#   judge); everything after them is the real code. The plan-step words are read by the real plan_go with its one
#   model answer scripted. The study engine is package 04's on its memory store; versions and families are 06's.
from __future__ import annotations

import time

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.agents.intake import approval as ap  # noqa: E402
from meshpipeline.agents.intake import plan_go as PG  # noqa: E402
from meshpipeline.api.v1 import chat  # noqa: E402
from meshpipeline.application import card_rule as CR  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402
from meshpipeline.application import study_service as SS  # noqa: E402
from meshpipeline.engineer import ws_registry as WR  # noqa: E402
from meshpipeline.engineer.ws_tools import study_lead as T  # noqa: E402

from .test_study_lead_fakes import says  # noqa: E402
from .test_study_lead_proceed_route import JOB, SID, _row, _study, route  # noqa: E402,F401


@pytest.fixture
def one(route):  # noqa: F811 - the imported fixture, taken by name
    """The proceed-route harness (test_study_lead_proceed_route.route), under its own name here."""
    return route


#: the plan step's real reader (the one fixture stands in a plain go for it)
REAL_READ = PG.read
#: the intake model's one-word answer, scripted: a clear yes, and a hedge
MODEL = {"looks good": "go", "hmm ok": "other"}


def _real_words(monkeypatch):
    async def ask(messages, *, job_id, user_id):
        said = str(messages[-1].get("content") or "").lower()
        return next((v for k, v in MODEL.items() if k in said), "other")
    monkeypatch.setattr(PG, "read", REAL_READ)
    monkeypatch.setattr(PG, "_ask", ask)


def _round(s, said=None, study=None):
    args = {"why": "A map of 2.", "points": [{"commands": [{"op": "size", "where": ["all"], "size_mm": m}]}
                                              for m in (3, 6)]}
    if said is not None:
        args["said"] = said
    if study is not None:
        args["study"] = study
    return T.study_round(s, args)


def _replaced(one):
    return [c for c in one.lead.cards if c.get("state") == "replaced"]


# ------------------------------------------------------------------------------------------------- titles
async def test_each_kinds_card_title_starts_with_its_kind(one):
    st = _study(one)
    card = next(c for c in one.lead.cards if c.get("ref") == st and not c.get("state"))
    assert card["title"] == "Study · Bracket base size vs worst shape" and card["buttons"] == ["proceed"]
    from meshpipeline.application import version_service as VS
    v = VS.version_card("vp_1", {"name": "Wing", "major": 1, "minor": 2, "build": 14, "labels": []}, None)
    assert v["title"] == "Version · Wing v1.2"
    assert CR.title("family", "Wing") == "Mesh family · Wing" and CR.title("plan") == "Single mesh"
    # the plan card (the engineer's plan): its title, and Replaced once the study card took its place
    got = await one.send("Proceed")
    plan = (got.brief or {}).get("mesh_plan") or {}
    assert plan.get("state") == "replaced"
    assert got.brief.get("title") == "Single mesh"


# --------------------------------------------------------------------------------------- approval in words
async def test_a_clear_yes_in_words_starts_the_study_card_and_never_a_job(one):
    st = _study(one)
    one.opus = lambda s, kw: one.rounds.append(_round(s, said=kw["text"]))     # Opus judged it a clear yes
    got = await one.send("looks good")
    assert one.jobs == [] and one.rounds[-1].get("round") == 1, one.rounds
    assert SS.get_study(st).status == "running" and CR.front(str(SID))["state"] == CR.APPROVED
    assert got.awaiting_confirmation is False


async def test_a_clear_yes_in_words_starts_the_single_mesh_plan_through_opus(one, monkeypatch):
    # RULE 3 (clean-out, 18 Dec): the words go to Opus, never to plan_go; Opus judges them a yes and starts the plan
    _real_words(monkeypatch)
    _opus_starts(one, monkeypatch)
    got = await one.send("looks good")
    assert one.jobs == [] and one.asked[-1]["text"] == "looks good"          # nothing started by a word rule
    assert got.reply_later and got.engineer_reply == "key1"
    polled = await chat.engineer_reply(SID, "key1", owner_id="alice", organization_id="")
    assert one.started == [{"starting": True, "says": one.started[0]["says"]}]
    assert one.jobs == [SID] and polled["job_id"] == str(JOB) and polled["done"] is True
    # a second poll of the same reply starts nothing more (the start is taken once)
    await chat.engineer_reply(SID, "key1", owner_id="alice", organization_id="")
    assert one.jobs == [SID]


def _opus_starts(one, monkeypatch, said=None):
    """Opus's turn, scripted: it judged the message a clear yes and called start_plan with the words; then the reply's
    poll finds the turn done (engineer_chat.collect, faked to the reply alone)."""
    from meshpipeline.application import chat_extras as CX
    one.lead.s.s = {"plan_to_build": True}
    one.started = []

    def opus(s, kw):
        CX.begin_turn(str(SID), "key1")
        try:
            one.started.append(T.start_plan(s, {"said": kw["text"] if said is None else said}))
        finally:
            with CX._lock:
                CX._turns.pop(str(SID), None)
    one.opus = opus

    async def collect(session_id, key, **kw):
        return {"status": "done", "reply": "Starting the build now.", "plan": ""}
    monkeypatch.setattr(EC, "collect", collect)
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "key1", "status": "done", "since": time.time() - 5})
    monkeypatch.setattr(EC, "followup", _no_followup)


async def _no_followup(*a, **k):
    return None


async def test_an_unclear_hmm_ok_asks_and_starts_nothing(one, monkeypatch):
    _real_words(monkeypatch)
    await one.send("hmm ok")                  # the plan in front: not a go, so Opus reads it (and asks)
    assert one.jobs == [] and one.asked[-1]["text"] == "hmm ok"
    # a study card in front: Opus asks (scripted), nothing starts
    st = _study(one)
    one.opus = lambda s, kw: None
    await one.send("hmm ok")
    assert one.jobs == [] and SS.get_study(st).status == "waiting_proceed"


def test_code_refuses_an_approval_that_is_not_the_users_words(one):
    st = _study(one)
    s = one.lead.s
    assert "refused" in _round(says(s, "looks good"))                       # no Proceed, and no `said`
    assert "own words" in _round(says(s, "looks good"), said="go ahead")["refused"]
    wake = "Study round 1 of “x” has finished. (Started by Hexera, not typed by the user.)"
    assert "not typed by the user" in _round(says(s, wake), said="has finished")["refused"]
    assert "another card" in _round(says(s, "Proceed", {"version": "vp_1"}))["refused"]
    assert SS.get_study(st).status == "waiting_proceed"
    assert _round(says(s, "Proceed"))["round"] == 1                         # the typed word stands


# ------------------------------------------------------------------------------------------ one card waits
async def test_a_change_puts_up_a_new_card_and_the_old_one_is_replaced_for_good(one):
    a = _study(one)

    def change(s, kw):           # Opus answers the change with a new card
        T.propose_study(s, {"name": "Bracket, 4 builds", "aim": {"field": "worst_shape", "better": "high"},
                            "limits": [{"field": "cells", "op": "<=", "value": 30_000}],
                            "vary": [{"field": "base_size_mm", "from": 2, "to": 9}], "worker_mode": "as_set",
                            "plan": "a map of 4", "budget": 4, "card_numbers": ["cells"]})
    one.opus = change
    await one.send("make it 4 builds")
    b = CR.front(str(SID))["ref"]
    assert b != a and CR.front(str(SID))["state"] == CR.WAITING
    assert SS.get_study(a).status == "stopped"
    assert [(c["kind"], c["ref"], c["buttons"]) for c in _replaced(one) if c["ref"] == a] == [("study", a, [])]
    # the old card's Proceed never starts it
    one.opus = lambda s, kw: one.rounds.append(_round(s, study=a))
    await one.send("Proceed", {"study": a})
    assert "refused" in one.rounds[-1] and one.jobs == []
    # the new one's does
    one.opus = lambda s, kw: one.rounds.append(_round(s, study=b))
    await one.send("Proceed", {"study": b})
    assert one.rounds[-1].get("round") == 1 and SS.get_study(b).status == "running"


async def test_one_card_waits_across_kinds_the_study_replaces_the_plan(one):
    st = _study(one)
    plans = [c for c in _replaced(one) if c["kind"] == "plan"]
    assert len(plans) == 1 and plans[0]["title"] == "Single mesh" and plans[0]["buttons"] == []
    assert CR.front(str(SID))["ref"] == st
    got = await one.send("Proceed")
    assert one.jobs == [] and got.awaiting_confirmation is False and "proceed_ask" not in (got.brief or {})
    assert ap.is_live(one.repo.row.intake_gate["approval"])        # (kept, never shown: Opus decides)


async def test_opus_s_new_plan_replaces_an_older_study_card_and_its_yes_builds_it(one, monkeypatch):
    st = _study(one)
    later = time.time() + 1                                     # the turn began after the study card went up
    monkeypatch.setattr(EC, "owed", lambda sid: {"since": later, "status": "done", "proceed": True})
    await chat._plan_put_up(SID, one.repo)
    assert CR.front(str(SID))["kind"] == "plan" and SS.get_study(st).status == "stopped"
    assert [c["ref"] for c in _replaced(one) if c["kind"] == "study"] == [st]
    assert one.offered == [SID]
    await one.send("Proceed")
    assert one.jobs == [SID]


async def test_a_card_put_up_during_the_turn_stays_in_front_over_the_plans_flag(one, monkeypatch):
    earlier = time.time() - 1                                   # the turn began before the study card went up
    st = _study(one)
    monkeypatch.setattr(EC, "owed", lambda sid: {"since": earlier, "status": "done", "proceed": True})
    await chat._plan_put_up(SID, one.repo)
    assert CR.front(str(SID))["ref"] == st and SS.get_study(st).status == "waiting_proceed"
    assert one.offered == []


async def test_a_version_card_replaces_a_waiting_study_and_only_the_version_can_start(one):
    st = _study(one)
    CR.put_up(str(SID), "version", "vp_9", CR.title("version", "Wing v1.2"))
    assert SS.get_study(st).status == "stopped"
    assert [c["ref"] for c in _replaced(one) if c["kind"] == "study"] == [st]
    s = one.lead.s
    assert "replaced" in _round(says(s, "Proceed", {"study": st}), study=st)["refused"]
    assert CR.approved(says(s, "Proceed", {"version": "vp_9"}), "version", "vp_9") == ""
    assert CR.approved(says(s, "yep do it"), "version", "vp_9", said="yep do it") == ""
    # a replaced study's end wakes nobody and sends no notice
    assert one.lead.woken == [] and one.lead.notices == []


# ----------------------------------------------------------------------------------------- talk, no card
async def test_a_question_gets_an_answer_and_no_card(one):
    st = _study(one)
    before = list(one.lead.cards)
    one.opus = lambda s, kw: None                             # Opus answers in words only
    got = await one.send("how long will the study take?")
    assert one.jobs == [] and one.lead.cards == before and CR.front(str(SID))["ref"] == st
    assert SS.get_study(st).status == "waiting_proceed" and got.awaiting_confirmation is False


def test_the_lead_prompt_says_the_rule():
    WR.load_all()
    text = WR.prompt_text("lead")
    for line in ("ONE CARD, THEN WAIT", "Single mesh", "Mesh family", "Study (propose_study)", "Version (propose_version)",
                 "ONE card for all of them", "Never \"first the medium, then I'll put up the rest\"",
                 "offer both as two choices", "For FEA stress, lead with (a)", "pass their words as `said`",
                 "gets one short question. Never guess", "Code marks the older card Replaced",
                 "Questions and general talk get a plain answer and no card", "FEA, shell, external and internal CFD"):
        assert line in text, line
