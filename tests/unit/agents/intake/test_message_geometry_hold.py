# Responsibility: Verify the message authority holds a turn for the geometry check - under its lock,
# once, with the user's words handed on and the holding line stored - and lets every other turn
# through.
# Boundaries: the authority's settle step with a fake repository; the store and the queue are stood
# in for at the application seam.
from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import meshpipeline.agents.intake.message as msg
from meshpipeline.application import geometry_hold as gh

SID = uuid.UUID("dddd1111-2222-4222-b222-dddddddddddd")


def _locked(**over):
    base = {"id": SID, "owner_id": "alice", "job_id": None, "geometry_source_id": None,
            "geometry_interpretation_id": None, "intake_gate": {}, "messages": []}
    base.update(over)
    return SimpleNamespace(**base)


async def _settle(monkeypatch, *, applies, queued: bool = True, messages=None):
    monkeypatch.setattr(gh, "hold_applies", lambda sid: applies)
    handed: dict = {}

    def _queue(session_id, owner_id, purpose, interpretation):
        handed.update(session_id=session_id, owner_id=owner_id, purpose=purpose, interpretation=interpretation)
        return queued
    monkeypatch.setattr(gh, "queue_naming", _queue)
    repo = MagicMock(); repo.append_message = AsyncMock(); repo.set_intake_gate = AsyncMock()
    inbound = msg.InboundMessage(session_id=SID, owner_id="alice", content="water through this elbow",
                                 organization_id="org-1")
    msgs = messages or [{"role": "assistant", "content": "What are you meshing this for?"},
                        {"role": "user", "content": "water through this elbow"}]
    outcome = await msg._settle(inbound, AsyncMock(), gate={}, locked=_locked(), messages=msgs,
                                revision="r1", session_repo=repo, logger=MagicMock())
    return outcome, repo, handed


@pytest.mark.asyncio
async def test_the_first_answer_is_held_with_the_users_words_handed_to_the_naming(monkeypatch):
    outcome, repo, handed = await _settle(monkeypatch, applies="queue")
    assert outcome.status is msg.MessageStatus.geometry_hold and outcome.answered
    # CFDREQ-37: the typed answer is said back first (the code's sentence: no model in the unit tier), then the line
    said = gh.DRAWING_MARK + " Okay, a CFD mesh with the flow through the part. Checking your part. It goes on by itself once the check is done; "         "if anything needs your OK, it will show on the right."
    assert outcome.reply == said
    assert handed["session_id"] == str(SID) and handed["owner_id"] == "alice"
    assert handed["purpose"] == "water through this elbow" and handed["interpretation"] is None
    repo.append_message.assert_awaited_once()
    assert repo.append_message.await_args.args[2:] == ("assistant", said)


@pytest.mark.asyncio
async def test_a_turn_the_check_is_not_waiting_for_proceeds_to_the_intake(monkeypatch):
    outcome, repo, handed = await _settle(monkeypatch, applies=None)
    assert outcome.status is msg.MessageStatus.proceed and outcome.continues_to_intake
    assert handed == {} and repo.append_message.await_count == 0


@pytest.mark.asyncio
async def test_when_nothing_can_run_the_naming_the_intake_carries_on(monkeypatch):
    outcome, repo, _ = await _settle(monkeypatch, applies="queue", queued=False)
    assert outcome.status is msg.MessageStatus.proceed
    assert repo.append_message.await_count == 0


def test_the_hold_is_an_answered_turn_the_route_relays_without_a_model():
    outcome = msg.MessageOutcome(status=msg.MessageStatus.geometry_hold, reply=gh.HOLD_REPLY)
    assert outcome.answered and not outcome.continues_to_intake


@pytest.mark.asyncio
async def test_a_hold_whose_message_cannot_be_stored_withdraws_its_naming_request(monkeypatch):
    monkeypatch.setattr(gh, "hold_applies", lambda sid: "queue")
    monkeypatch.setattr(gh, "queue_naming", lambda *a: True)
    withdrawn: list = []
    monkeypatch.setattr(gh, "withdraw_naming", lambda sid: withdrawn.append(sid))
    repo = MagicMock(); repo.append_message = AsyncMock(side_effect=RuntimeError("db down"))
    inbound = msg.InboundMessage(session_id=SID, owner_id="alice", content="water through a pipe",
                                 organization_id="")
    with pytest.raises(RuntimeError):
        await msg._settle(inbound, AsyncMock(), gate={}, locked=_locked(),
                          messages=[{"role": "user", "content": "water through a pipe"}],
                          revision="r1", session_repo=repo, logger=MagicMock())
    assert withdrawn == [str(SID)]


@pytest.mark.asyncio
async def test_a_hold_whose_commit_fails_withdraws_its_naming_request(monkeypatch):
    from contextlib import asynccontextmanager

    withdrawn: list = []
    monkeypatch.setattr(gh, "withdraw_naming", lambda sid: withdrawn.append(sid))

    async def _held(*a, **k):
        return msg.MessageOutcome(status=msg.MessageStatus.geometry_hold, reply=gh.HOLD_REPLY, queued_naming=True)
    monkeypatch.setattr(msg, "_settle", _held)
    db = AsyncMock(); db.commit = AsyncMock(side_effect=RuntimeError("commit failed"))

    @asynccontextmanager
    async def _db():
        yield db
    repo = MagicMock()
    repo.get_for_update = AsyncMock(return_value=_locked(messages=[]))
    repo.append_message = AsyncMock()
    inbound = msg.InboundMessage(session_id=SID, owner_id="alice", content="a pipe", organization_id="")
    with pytest.raises(RuntimeError):
        await msg.accept(inbound, session_repo=repo, db_factory=_db, logger=MagicMock())
    assert withdrawn == [str(SID)]


@pytest.mark.asyncio
async def test_a_message_while_the_part_is_drawn_gets_the_wait_line_and_queues_nothing(monkeypatch):
    # CHAT-llm5: words of their own while the part is drawn are owed a real answer - written by the route after the
    # lock is let go, with the wait line as its fallback; nothing is stored under the lock and no naming is queued
    outcome, repo, handed = await _settle(monkeypatch, applies="wait")
    assert outcome.status is msg.MessageStatus.geometry_hold and outcome.answered
    assert outcome.reply == gh.WAIT_REPLY and outcome.write_reply == msg.STAGE_CHECKING
    assert handed == {}                                   # no second naming
    assert repo.append_message.await_count == 0


@pytest.mark.asyncio
async def test_a_bare_ok_while_the_part_is_drawn_gets_the_wait_line_stored(monkeypatch):
    monkeypatch.setattr(gh, "hold_applies", lambda sid: "wait")
    repo = MagicMock(); repo.append_message = AsyncMock(); repo.set_intake_gate = AsyncMock()
    inbound = msg.InboundMessage(session_id=SID, owner_id="alice", content="ok", organization_id="org-1")
    outcome = await msg._settle(inbound, AsyncMock(), gate={}, locked=_locked(),
                                messages=[{"role": "user", "content": "ok"}], revision="r1", session_repo=repo,
                                logger=MagicMock())
    assert outcome.reply == gh.WAIT_REPLY and not outcome.write_reply
    repo.append_message.assert_awaited_once()
    assert repo.append_message.await_args.args[2:] == ("assistant", gh.WAIT_REPLY)


@pytest.mark.asyncio
async def test_a_wait_only_turn_whose_commit_fails_withdraws_nothing(monkeypatch):
    from contextlib import asynccontextmanager

    withdrawn: list = []
    monkeypatch.setattr(gh, "withdraw_naming", lambda sid: withdrawn.append(sid))

    async def _waiting(*a, **k):
        return msg.MessageOutcome(status=msg.MessageStatus.geometry_hold, reply=gh.WAIT_REPLY)
    monkeypatch.setattr(msg, "_settle", _waiting)
    db = AsyncMock(); db.commit = AsyncMock(side_effect=RuntimeError("commit failed"))

    @asynccontextmanager
    async def _db():
        yield db
    repo = MagicMock(); repo.get_for_update = AsyncMock(return_value=_locked(messages=[])); repo.append_message = AsyncMock()
    inbound = msg.InboundMessage(session_id=SID, owner_id="alice", content="ok", organization_id="")
    with pytest.raises(RuntimeError):
        await msg.accept(inbound, session_repo=repo, db_factory=_db, logger=MagicMock())
    assert withdrawn == []                     # the earlier turn's request stays


@pytest.mark.asyncio
async def test_the_queueing_turn_says_so_on_its_outcome(monkeypatch):
    outcome, _, _ = await _settle(monkeypatch, applies="queue")
    assert outcome.queued_naming is True
    waited, _, _ = await _settle(monkeypatch, applies="wait")
    assert waited.queued_naming is False
