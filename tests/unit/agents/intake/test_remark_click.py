"""INT-tmp46: the one click back to the openings ("mark the openings again", INT-tmp45's way forward) opens the stage
again on the same part, exactly as a change of analysis reopens it; with no part check to show it from, the reply says
what to do instead; any other message is not touched. Synthetic sessions; the stage's store is stood in for."""
from __future__ import annotations

import asyncio
import logging
import uuid
from types import SimpleNamespace

import pytest

import meshpipeline.agents.intake.approval as ap
from meshpipeline.agents.intake import message as msg
from meshpipeline.application import geometry_hold as gh
from meshpipeline.application.geometry_confirmation import CONFIRMED_MARK

SID = uuid.UUID("5eed0000-1111-4222-8333-444455556677")
DECL = (f"{CONFIRMED_MARK} the file is the fluid volume itself (Elbow), input_kind fluid-domain; the fluid flows "
        "through it. Openings: inlet (inlet), 40 mm across at (0, 0, 0) mm; outlet (outlet), 40 mm across at "
        "(100, 60, 0) mm. Part size: 100 x 60 x 40 mm. The file is in millimetres.")
LOG = logging.getLogger("test_remark_click")


class _Repo:
    def __init__(self):
        self.calls: list[tuple] = []

    async def append_message(self, db, sid, role, content, **kw):
        self.calls.append(("append", role, content))

    async def set_messages(self, db, sid, messages):
        self.calls.append(("set_messages", [m.get("content") for m in messages]))

    async def set_intake_patches(self, db, sid, patches):
        self.calls.append(("set_intake_patches", patches))

    async def set_intake_gate(self, db, sid, gate):
        self.calls.append(("set_intake_gate", gate))


@pytest.fixture
def stage(monkeypatch):
    seen = {"reopened": 0, "queued": 0, "can": True, "queue_ok": True}

    def _reopen(sid):
        seen["reopened"] += 1

    def _queue(sid, owner, purpose, interp):
        seen["queued"] += 1
        return seen["queue_ok"]

    async def _interp(*a, **k):
        return None
    monkeypatch.setattr(gh, "reopen_stage", _reopen)
    monkeypatch.setattr(gh, "queue_naming", _queue)
    monkeypatch.setattr(gh, "stage_can_reopen", lambda sid: seen["can"])
    monkeypatch.setattr(gh, "interpretation_payload", _interp)
    monkeypatch.setattr(gh, "hold_reply", lambda *a, **k: "Checking your part - mark its openings on the right.")
    return seen


def _turn(text: str, *, declared: bool = True, gate: dict | None = None):
    messages = [{"role": "user", "content": "internal flow through this elbow"}]
    if declared:
        messages.append({"role": "assistant", "content": DECL})
    messages.append({"role": "assistant", "content": "No mesh was built."})
    messages.append({"role": "user", "content": text})
    locked = SimpleNamespace(messages=list(messages))
    repo = _Repo()
    inbound = msg.InboundMessage(session_id=SID, owner_id="alice", content=text)
    out = asyncio.run(msg._settle_remark(inbound, None, locked=locked, messages=messages, revision="r1",
                                         session_repo=repo, logger=LOG, gate=dict(gate or {})))
    return out, repo


def test_the_click_opens_the_stage_again_on_the_same_part(stage) -> None:
    out, repo = _turn("mark the openings again")
    assert out is not None and out.status is msg.MessageStatus.geometry_hold
    assert out.restage is True and out.queued_naming is True
    assert out.reply == "Checking your part - mark its openings on the right."
    assert stage["reopened"] == 1 and stage["queued"] == 1
    kept = next(c[1] for c in repo.calls if c[0] == "set_messages")
    assert DECL not in kept and "mark the openings again" in kept          # the confirmation withdrawn, the click kept
    assert ("set_intake_patches", []) in repo.calls                         # its openings are marked again
    assert repo.calls[-1] == ("append", "assistant", out.reply)


def test_the_same_words_typed_are_the_same_click(stage) -> None:
    out, _repo = _turn("Mark the openings again.")
    assert out is not None and out.restage is True


def test_a_plan_standing_is_withdrawn(stage, monkeypatch) -> None:
    monkeypatch.setattr(ap, "is_live", lambda a: bool(a))
    monkeypatch.setattr(ap, "invalidate", lambda a, why: {"invalidated": why})
    out, repo = _turn("mark the openings again", gate={"approval": {"payload": {}}})
    assert out is not None and out.restage is True
    gates = [c[1] for c in repo.calls if c[0] == "set_intake_gate"]
    assert gates == [{"approval": {"invalidated": "the openings are being marked again"}}]


@pytest.mark.parametrize("why", ["no_check", "not_declared", "naming_not_queued"])
def test_with_no_part_check_the_reply_says_what_to_do_instead(stage, why) -> None:
    if why == "no_check":
        stage["can"] = False
    if why == "naming_not_queued":
        stage["queue_ok"] = False
    out, repo = _turn("mark the openings again", declared=why != "not_declared")
    assert out is not None and out.status is msg.MessageStatus.geometry_hold and out.restage is False
    assert out.reply == msg.REMARK_NO_STAGE and "upload" in out.reply.lower()
    assert repo.calls[-1] == ("append", "assistant", msg.REMARK_NO_STAGE)


@pytest.mark.parametrize("text", ["make the mesh finer", "mark the openings", "close it", "use it as an opening",
                                  "yes", ""])
def test_any_other_message_is_not_touched(stage, text) -> None:
    out, repo = _turn(text)
    assert out is None and repo.calls == [] and stage["reopened"] == 0
