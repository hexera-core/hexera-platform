# Responsibility: Verify the card's Proceed renders every outcome of the approval authority and holds no transaction of
#   its own: what started answers 200 with its job, what did not answers 409 in plain words with the card still waiting.
from __future__ import annotations

import inspect
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from meshpipeline.agents.intake import approval as ap
from meshpipeline.agents.intake import message as msg
from meshpipeline.api.v1 import chat, chat_card
from meshpipeline.application import card_press as CP
from meshpipeline.application import card_rule as CR
from meshpipeline.contracts import object_storage

SID = uuid.UUID("bbbbcccc-3333-4333-b333-bbbbbbbbbbbb")
ORG = "0e6a2a2a-1111-4111-a111-0e6a2a2a1111"


class _Store:
    def __init__(self):
        self.kept: dict[str, bytes] = {}

    def get_bytes(self, *, object_key):
        if object_key not in self.kept:
            raise object_storage.ObjectNotFound(object_key)
        return self.kept[object_key]

    def exists(self, *, object_key):
        return object_key in self.kept

    def upload_file(self, *, local_path, object_key, content_type=None, metadata=None):
        self.kept[object_key] = local_path.read_bytes()


@pytest.fixture
def press(monkeypatch):
    """A part whose plan waits on the card; the approval authority is the one thing stood in for."""
    store, seen = _Store(), {}
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    session = SimpleNamespace(id=SID, owner_id="alice", job_id=None, messages=[], user_notes=[], intake_gate={
        "approval": {"payload": {"mesh_engine": "gmsh"}, "status": ap.AWAITING}})
    repo = SimpleNamespace(get_for_owner=AsyncMock(return_value=session), get_for_update=AsyncMock(return_value=session))
    monkeypatch.setattr("meshpipeline.persistence.repositories.session_repository.SessionRepository", lambda: repo)

    @asynccontextmanager
    async def _db():
        yield AsyncMock()
    monkeypatch.setattr(chat_card, "get_db", _db)
    monkeypatch.setattr(CP, "_engineer", lambda s: False)
    monkeypatch.setattr(msg, "arm_for_press", AsyncMock(return_value=("", session)))
    monkeypatch.setattr(msg, "keep_change_request", AsyncMock())
    monkeypatch.setattr(msg, "offer_again_after_failed_start",
                        AsyncMock(return_value="The mesh did not start. Press Proceed to try again."))
    monkeypatch.setattr(CP, "_read_notes_first", AsyncMock())
    from meshpipeline.agents.intake import unit_clarification as uc
    monkeypatch.setattr(uc, "needs_confirmation", lambda s: False)

    async def go(outcome=None, raises=None):
        async def confirm(*a, **k):
            seen["organization_id"] = k.get("organization_id")
            if raises is not None:
                raise ap.ApprovalTransactionError(raises)
            return outcome
        monkeypatch.setattr(ap, "confirm_pending_approval", confirm)
        card = (await chat_card.read_card(SID, owner_id="alice", organization_id=ORG)).card
        assert card.kind == "plan" and card.can_approve
        return await chat_card.approve_card(SID, chat_card.PressIn(id=card.id, revision=card.revision),
                                            owner_id="alice", organization_id=ORG, plan="")
    go.seen = seen
    return go


# what started

async def test_a_dispatched_run_answers_with_its_job_and_the_approved_card(press):
    jid = uuid.uuid4()
    got = await press(ap.ConfirmOutcome(ap.ConfirmStatus.dispatched, "Mesh generation accepted.", job_id=jid,
                                        dispatched=True))
    assert got.job_id == jid and got.reply == "Mesh generation accepted."
    assert got.card.state == "approved" and got.card.can_approve is False
    assert press.seen["organization_id"] == ORG, "the run was not stamped with the caller's organisation"


async def test_the_same_press_again_answers_the_same_job_and_asks_the_authority_once(press, monkeypatch):
    jid = uuid.uuid4()
    first = await press(ap.ConfirmOutcome(ap.ConfirmStatus.dispatched, "ok", job_id=jid, dispatched=True))

    async def boom(*a, **k):
        raise AssertionError("a second run was asked for")
    monkeypatch.setattr(ap, "confirm_pending_approval", boom)
    again = await chat_card.approve_card(SID, chat_card.PressIn(id=first.card.id, revision=first.card.revision),
                                         owner_id="alice", organization_id=ORG, plan="")
    assert again.job_id == jid


# what did not

@pytest.mark.parametrize("status", [s for s in ap.ConfirmStatus if not ap.ConfirmOutcome(s).ok])
async def test_every_refusal_is_said_in_plain_words_and_the_card_waits_again(press, status):
    with pytest.raises(HTTPException) as ei:
        await press(raises=ap.ConfirmOutcome(status, "This geometry was removed. Upload the file again.",
                                             job_id=uuid.uuid4()))
    assert ei.value.status_code == 409
    want = "The mesh did not start" if status is ap.ConfirmStatus.dispatch_failed else "Upload the file again."
    assert want in ei.value.detail["message"]
    assert ei.value.detail["card"]["can_approve"] is True and CR.front(str(SID))["state"] == CR.WAITING


# ownership

def test_the_card_route_and_the_chat_route_keep_no_transaction():
    for mod in (chat_card, chat):
        src = inspect.getsource(mod)
        for owned_elsewhere in ("get_for_update", "job_repo.create", "link_job", "set_intake_gate", "dispatch_contract",
                                "check_quotas", "purged_at", "builder_payload", "GeometrySourceRepository",
                                "confirm_pending_approval"):
            assert owned_elsewhere not in src, f"{mod.__name__} performs approval work itself: {owned_elsewhere}"
