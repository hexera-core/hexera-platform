# Responsibility: Verify clean-out rule 3 (18 Dec): NO WORD RULE OVERRIDES OPUS WHILE IT IS REACHABLE, through the REAL
#   chat route and message authority (api/v1/chat -> agents/intake/message.accept) on an engineer session. One case per
#   rule of the clean-out's rows: a "yes" with no plan live (C2), a unit (C3), the other analysis named (C4), "go ahead"
#   to the plan (C6-C8), "ok" to the conditions (C10), conditions typed at the plan (C11) - each reaches Opus, and no
#   word rule runs; the plan card's Proceed stays our button (a rail); a sent message never re-arms the old plan, and a
#   reply with no plan leaves Proceed unarmed (F18); Opus starts the plan on a clear yes only through start_plan,
#   whose words code finds in the message, and only for that message's turn; while Opus is not reachable the word
#   rules answer as before; and on a session that is not the engineer's nothing changes.
#   Opus's turns are scripted; the word rules are made to fail loudly if any runs.
from __future__ import annotations

import time

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.agents.intake import approval as ap  # noqa: E402
from meshpipeline.agents.intake import message as msg  # noqa: E402
from meshpipeline.api.v1 import chat  # noqa: E402
from meshpipeline.application import card_rule as CR  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402
from meshpipeline.engineer.ws_tools import study_lead as T  # noqa: E402

from .test_study_lead_fakes import says  # noqa: E402
from .test_study_lead_one_card_route import _opus_starts  # noqa: E402
from .test_study_lead_proceed_route import JOB, SID, _study, route  # noqa: E402,F401


def _boom(name):
    def fail(*a, **k):
        raise AssertionError(f"the word rule {name} ran on the engineer's session while Opus was reachable")
    return fail


@pytest.fixture
def eng(route, monkeypatch):  # noqa: F811 - the imported fixture, taken by name
    """The engineer session, with every word rule the clean-out names made to fail if it runs."""
    from meshpipeline.agents.intake import flow as FL
    from meshpipeline.agents.intake import plan_go as PG

    async def _aboom(*a, **k):
        raise AssertionError("a word rule ran on the engineer's session while Opus was reachable")
    monkeypatch.setattr(msg, "_settle_unit_change", _aboom)                    # C3
    monkeypatch.setattr(msg, "_settle_route_change", _aboom)                   # C4
    monkeypatch.setattr(PG, "read", _aboom)                                    # C7, C8
    monkeypatch.setattr(ap, "classify", _boom("ap.classify"))                  # C6
    monkeypatch.setattr(FL, "conditions_kept_at_plan", _boom("conditions_kept_at_plan"))        # C10
    monkeypatch.setattr(FL, "conditions_changed_at_plan", _boom("conditions_changed_at_plan"))  # C11
    route.opus = lambda s, kw: None                    # Opus answers in words (scripted per test where it acts)
    return route


@pytest.mark.parametrize("words", [
    "it's in inches",                                       # C3: a stated unit
    "could we also do a structural check later?",           # C4: the other analysis named, as a question
    "go ahead",                                             # C6-C8: a go in words
    "looks good",
    "ok",                                                   # C10: "ok" to the conditions the plan assumed
    "make it 50 m/s",                                       # C11: conditions typed at the plan
])
async def test_every_typed_message_reaches_opus_and_no_word_rule_runs(eng, words):
    before = dict(eng.repo.row.intake_gate["approval"])
    got = await eng.send(words)
    assert eng.asked[-1]["text"] == words and eng.jobs == []
    assert got.reply_later and got.engineer_reply == "key1"
    assert eng.repo.row.intake_gate["approval"] == before, "the plan was touched by a word rule"
    assert eng.repo.row.messages[-1] == {"role": "user", "content": words}        # no fixed reply of ours


async def test_a_yes_with_no_plan_live_reaches_opus_never_our_fixed_line(eng):
    # C2: the plan offered last has expired (or a run delivered): "yes" answers Opus's own question
    eng.repo.row.intake_gate["approval"]["expires_at"] = time.time() - 5
    before = dict(eng.repo.row.intake_gate["approval"])
    await eng.send("yes")
    assert eng.asked[-1]["text"] == "yes" and eng.jobs == []
    assert eng.repo.row.intake_gate["approval"] == before, "the old plan was offered again by a word rule"
    assert eng.repo.row.messages[-1]["role"] == "user"


async def test_the_plan_cards_proceed_is_our_button_and_starts_the_plan_offered_for_it(route):  # noqa: F811
    got = await route.send("Proceed")
    assert route.jobs == [SID] and route.asked == [] and got.job_id == JOB


async def test_a_sent_message_never_rearms_the_plan_and_a_reply_with_no_plan_leaves_proceed_unarmed(eng, monkeypatch):
    # F18: the message goes to Opus; nothing re-arms the plan on the send
    await eng.send("why that size?")
    assert eng.offered == []
    # Opus's reply left no plan to build: nothing is offered, so the old plan's Proceed is not armed for the next one
    monkeypatch.setattr(EC, "proceed_offered", lambda sid: False)
    await chat._plan_put_up(SID, eng.repo)
    assert eng.offered == []
    await eng.send("Proceed")
    assert eng.jobs == [] and eng.asked[-1]["text"] == "Proceed"          # Opus reads it


async def test_a_reply_that_leaves_a_plan_offers_it_for_the_next_message(eng, monkeypatch):
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "key1", "status": "done", "since": time.time(),
                                                 "proceed": True})
    await chat._plan_put_up(SID, eng.repo)
    assert eng.offered == [SID]


async def test_opus_starts_the_plan_only_on_the_users_own_words(eng, monkeypatch):
    s = eng.lead.s
    s.s = {"plan_to_build": True}
    # not the user's words
    assert "own words" in T.start_plan(says(s, "hmm, fine I guess"), {"said": "go ahead"})["refused"]
    # a turn nobody typed
    wake = "Study round 1 of “x” has finished. (Started by Hexera, not typed by the user.)"
    assert "not typed by the user" in T.start_plan(says(s, wake), {"said": "has finished"})["refused"]
    # no plan of Opus's waits to be built
    s.s = {"plan_to_build": False}
    assert "no plan" in T.start_plan(says(s, "go"), {"said": "go"})["refused"]
    # another card is in front: only it can start
    s.s = {"plan_to_build": True}
    _study(eng)
    assert "card in front" in T.start_plan(says(s, "go"), {"said": "go"})["refused"]
    assert CR.take_plan_go(str(SID), "key1") == ""


async def test_opus_s_start_is_dropped_once_the_user_has_sent_another_message(eng, monkeypatch):
    _opus_starts(eng, monkeypatch)
    await eng.send("looks good")
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "key2", "status": "thinking", "since": time.time()})
    assert await chat._plan_go(SID, "key1", eng.repo, "alice") is None
    assert eng.jobs == []


async def test_while_opus_is_not_reachable_the_word_rules_answer(route, monkeypatch):  # noqa: F811
    # the last turn failed a minute ago: "go ahead" is read by the plan step's rules, and the plan starts
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k0", "status": "failed", "since": time.time() - 60})
    await route.send("go ahead")
    assert route.jobs == [SID] and route.asked == []


async def test_on_a_session_that_is_not_the_engineers_nothing_changes(route, monkeypatch):  # noqa: F811
    monkeypatch.setattr(EC, "applies", lambda s: False)
    assert await msg.opus_reads(msg.InboundMessage(session_id=SID, owner_id="alice", content="go ahead"),
                                route.repo.row, gate=route.repo.row.intake_gate,
                                messages=route.repo.row.messages) == ""


def test_the_lead_prompt_says_every_message_comes_to_opus():
    from meshpipeline.engineer import ws_registry as WR
    WR.load_all()
    text = WR.prompt_text("lead")
    assert "pass their words as `said` to start_plan" in text
    assert "Every typed message comes to you" in text
    assert "start_plan" in {t["function"]["name"] for t in WR.tools("lead")}
