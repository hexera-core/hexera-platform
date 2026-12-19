# Responsibility: Verify clean-out rule 3 (18 Dec): NO WORD RULE OVERRIDES OPUS WHILE IT IS REACHABLE, through the REAL
#   chat route and message authority (api/v1/chat -> agents/intake/message.accept) on an engineer session. One case per
#   rule of the clean-out's rows: a "yes" with no plan live (C2), a unit (C3), the other analysis named (C4), "go ahead"
#   to the plan (C6-C8), "ok" to the conditions (C10), conditions typed at the plan (C11) - each reaches Opus, and no
#   word rule runs; a typed Proceed is a message like any other; while Opus is not reachable "go ahead" still starts
#   nothing; and on a session that is not the engineer's the older route reads the message.
#   Opus's turns are scripted; the word rules are made to fail loudly if any runs.
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.agents.intake import approval as ap  # noqa: E402
from meshpipeline.agents.intake import message as msg  # noqa: E402
from meshpipeline.application import card_rule as CR  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402

from .test_study_lead_proceed_route import SID, plan_up, route  # noqa: E402,F401

START_GATE = True        # (the real gate: tests/unit/conftest)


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


async def test_a_typed_proceed_is_a_message_for_opus_like_any_other(eng):
    card = plan_up()
    await eng.send("Proceed")
    assert eng.jobs == [] and eng.asked[-1]["text"] == "Proceed" and CR.front(str(SID))["revision"] == card["revision"]


async def test_a_turn_that_leaves_no_plan_takes_its_card_back(eng):
    # F18: an old plan is never left armed after Opus took it back
    plan_up()
    EC._plan_card(str(SID), SimpleNamespace(s={"plan_to_build": False}, t={}), time.time())
    assert await eng.card() is None and eng.jobs == []


async def test_while_opus_is_not_reachable_a_go_in_words_still_starts_nothing(route, monkeypatch):  # noqa: F811
    # the last turn failed a minute ago: "go ahead" is read by the plan step's rules, which point at the card
    plan_up()
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k0", "status": "failed", "since": time.time() - 60})
    got = await route.send("go ahead")
    assert route.jobs == [] and got.job_id is None and (await route.card())["can_approve"] is True


async def test_on_a_session_that_is_not_the_engineers_nothing_changes(route, monkeypatch):  # noqa: F811
    monkeypatch.setattr(EC, "applies", lambda s: False)
    assert await msg.opus_reads(msg.InboundMessage(session_id=SID, owner_id="alice", content="go ahead"),
                                route.repo.row, gate=route.repo.row.intake_gate,
                                messages=route.repo.row.messages) == ""


def test_the_lead_prompt_says_every_message_comes_to_opus():
    from meshpipeline.engineer import ws_registry as WR
    WR.load_all()
    assert "Every typed message comes to you" in WR.prompt_text("lead")
