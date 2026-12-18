# Responsibility: Verify the Proceed on a study's or a version's card through the REAL chat route and the real message
#   authority (api/v1/chat.chat_message -> agents/intake/message.accept), with the mesh plan from build #1 still
#   offered: the study card's Proceed goes to Opus as a turn (who starts round 1) and never starts a mesh job; a bare
#   typed "Proceed" while the study card waits starts no job and the plan's Proceed is withdrawn; a version card's
#   Proceed goes to Opus too; with no plan live the study's Proceed still reaches Opus (never "nothing is waiting");
#   and with no study open the plan's Proceed still starts its run (dev, 18 Dec: the study's Proceed started a job).
#   Fakes: the database (a session row in memory), Opus's turn (EC.ask: it starts the round as the lead would), the
#   job start (_confirm_pending_approval records it). The study engine is package 04's on its memory store.
from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.agents.intake import approval as ap  # noqa: E402
from meshpipeline.agents.intake import message as msg  # noqa: E402
from meshpipeline.api.v1 import chat  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402
from meshpipeline.application import study_service as SS  # noqa: E402
from meshpipeline.engineer.ws_tools import study_lead as T  # noqa: E402

from .test_study_lead_fakes import Lead, says  # noqa: E402

SID = uuid.UUID("cccc0000-1111-4222-8333-444455556666")
#: the run a dispatch starts (the approval authority, faked)
JOB = uuid.UUID("dddd0000-1111-4222-8333-444455556666")


def _plan() -> dict:
    # (offered for the user's next message - the 3rd: the plan card's Proceed answers exactly that one)
    now = time.time()
    return {"id": "a1", "status": ap.AWAITING, "payload": {"mesh_engine": "gmsh"}, "summary": ap.PROCEED_ASK,
            "expires_at": now + 600, "created_at": now, "expected_confirmation_msg_count": 3}


def _row(live_plan: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        id=SID, owner_id="alice", job_id=None, request_txt="the engineer's plan" if live_plan else "",
        messages=[{"role": "user", "content": "Mesh this for FEA."},
                  {"role": "assistant", "content": ap.PROCEED_ASK},
                  {"role": "user", "content": "Find the best base size under 30,000 cells."}],
        intake_gate={"approval": _plan()} if live_plan else {}, purpose="", geometry_source_id=None,
        geometry_interpretation_id=None, geometry_source=None, review_brief_txt="", intake_patches=[],
        dimensionality="", input_kind="", mesh_engine="", domain="", engine_params={},
        requested_mesh_fidelity=None, llm_metadata=[])


class Repo:
    """The session row in memory, with the calls the route and the message authority make."""

    def __init__(self, row):
        self.row = row

    async def get_for_update(self, db, sid):
        return self.row

    async def get_for_owner(self, db, sid, owner, organization_id=None):
        return self.row

    async def append_message(self, db, sid, role, text, extra=None):
        self.row.messages.append({"role": role, "content": text, **dict(extra or {})})

    async def set_intake_gate(self, db, sid, gate):
        self.row.intake_gate = gate

    async def release_job(self, db, sid):
        self.row.job_id = None


@asynccontextmanager
async def _db():
    class _D:
        async def commit(self):
            return None
    yield _D()


@pytest.fixture
def route(fake_ledger, fake_session, monkeypatch):
    """The chat route over one engineer session, a study engine on memory, Opus's turn faked as the lead's move."""
    from meshpipeline.agents.intake import agent as intake_agent
    from meshpipeline.agents.intake import plan_go as PG
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application import chat_extras as CX
    from meshpipeline.application import part_matches as PM
    from meshpipeline.persistence.repositories import session_repository

    SS.reset()
    SS.use_memory()
    SS.configure(ledger=fake_ledger, starter=lambda study_id, build: None, owner=lambda sid: ("alice", None),
                 history=lambda engine, purpose: None, pool=8)
    lead = Lead(fake_ledger, fake_session(session_id=str(SID)), monkeypatch)
    lead.LEAD.set_ports(engine=SS)
    got = SimpleNamespace(lead=lead, jobs=[], asked=[], offered=[], rounds=[], repo=Repo(_row()), opus=None)

    async def _confirm(session, session_repo, owner_id, session_id, organization_id=""):
        got.jobs.append(session_id)
        return chat.ChatResponse(session_id=session_id, reply="Mesh generation accepted and queued.",
                                 awaiting_confirmation=False, done=True, job_id=JOB)

    def _ask(session, **kw):
        """Opus's turn: the words and context reach it; on a study's Proceed it starts round 1 (the lead's move)."""
        got.asked.append(kw)
        if got.opus is not None:            # (a test's own script of what Opus does with this turn)
            got.opus(says(lead.s, kw.get("text") or "", kw.get("context") or {}), kw)
            return "key1"
        ctx = kw.get("context") or {}
        if ctx.get("study"):
            got.rounds.append(T.study_round(says(lead.s, kw.get("text") or "", ctx), {
                "why": "A map of 2.", "points": [{"commands": [{"op": "size", "where": ["all"], "size_mm": s}]}
                                                 for s in (3, 6)]}))
        return "key1"

    async def _offer(session_id, **kw):
        got.offered.append(session_id)
        return True

    async def _nothing(*a, **k):
        return None

    async def _never(*a, **k):
        raise AssertionError("the old intake answered a message of the engineer's session")
    monkeypatch.setattr(session_repository, "SessionRepository", lambda: got.repo)
    monkeypatch.setattr(chat, "get_db", _db)
    monkeypatch.setattr(chat, "_keep_unasked_before", _nothing)
    monkeypatch.setattr(chat, "_confirm_pending_approval", _confirm)
    monkeypatch.setattr(chat, "build_brief", lambda *a, **k: {"card": "the engineer's plan"})
    monkeypatch.setattr(PM, "view", lambda *a, **k: {})
    monkeypatch.setattr(EC, "applies", lambda s: True)
    monkeypatch.setattr(EC, "ask", _ask)
    monkeypatch.setattr(EC, "offer_plan_again", _offer)
    monkeypatch.setattr(msg, "offer_plan_again", _offer)
    monkeypatch.setattr(EC, "owed", lambda sid: None)
    monkeypatch.setattr(EC, "card_state", lambda sid: EC.UP)       # (Opus's plan has been shown)
    monkeypatch.setattr(EC, "plan_of", lambda sid: {"lines": []})
    monkeypatch.setattr(EC, "proceed_offered", lambda sid: True)
    monkeypatch.setattr(CX, "keep_context", lambda *a, **k: None)
    monkeypatch.setattr(msg, "keep_asks_since_run", _nothing)
    monkeypatch.setattr(PG, "read", _go_by_code(PG, PT))
    monkeypatch.setattr(intake_agent, "node_intake", _never)

    async def send(content: str, context: dict | None = None):
        body = chat.ChatMessageWithContext(session_id=SID, content=content, context=context)
        return await chat.chat_message(body, owner_id="alice", organization_id="", plan="free")
    got.send = send
    yield got
    SS.reset()
    lead.close()


def _go_by_code(PG, PT):
    async def read(text, **kw):
        return SimpleNamespace(reading=PT.GO, by="code", why="a bare yes (test)", raw=None)
    return read


def _study(route) -> str:
    return T.propose_study(route.lead.s, {
        "name": "Bracket base size vs worst shape", "aim": {"field": "worst_shape", "better": "high"},
        "limits": [{"field": "cells", "op": "<=", "value": 30_000}],
        "vary": [{"field": "base_size_mm", "from": 2, "to": 9}], "worker_mode": "as_set", "plan": "a map of 2",
        "budget": 6, "card_numbers": ["cells", "worst_shape"]})["study"]


async def test_the_study_cards_proceed_goes_to_opus_and_starts_round_1_never_a_mesh_job(route):
    st = _study(route)
    assert SS.get_study(st).status == "waiting_proceed"
    got = await route.send("Proceed", {"study": st})
    assert route.jobs == [], "the study's Proceed started a mesh job"
    assert route.asked[-1]["text"] == "Proceed" and route.asked[-1]["context"] == {"study": st}
    assert route.rounds[-1]["round"] == 1 and len(route.rounds[-1]["builds"]) == 2
    assert SS.get_study(st).status == "running"
    assert got.awaiting_confirmation is False and route.offered == []
    assert "proceed_ask" not in (got.brief or {})
    # a second Proceed with the same context starts no job either (the round's own guards answer Opus)
    await route.send("Proceed", {"study": st})
    assert route.jobs == []


async def test_a_bare_proceed_while_the_study_card_waits_starts_no_job_and_the_plans_proceed_is_withdrawn(route):
    st = _study(route)
    got = await route.send("Proceed")
    assert route.jobs == [], "a bare Proceed started the old plan's mesh job while the study card waited"
    assert route.asked[-1]["text"] == "Proceed" and not route.asked[-1].get("context")
    assert got.awaiting_confirmation is False and route.offered == []
    assert "proceed_ask" not in (got.brief or {})
    assert SS.get_study(st).status == "waiting_proceed"          # (Opus decides what a bare go means)
    # the plan itself stands untouched for after the study
    assert ap.is_live(route.repo.row.intake_gate.get("approval"))


async def test_a_version_cards_proceed_goes_to_opus_and_starts_no_job(route):
    got = await route.send("Proceed", {"version": "p_123"})
    assert route.jobs == []
    assert route.asked[-1]["context"] == {"version": "p_123"}
    assert got.awaiting_confirmation is False and route.offered == []


async def test_with_no_plan_live_the_studys_proceed_still_reaches_opus(route):
    route.repo.row = _row(live_plan=False)
    st = _study(route)
    await route.send("Proceed", {"study": st})
    assert route.jobs == []
    assert route.asked and route.asked[-1]["context"] == {"study": st}
    assert not any("There is no plan to start yet" in str(m.get("content")) for m in route.repo.row.messages)
    assert SS.get_study(st).status == "running"


async def test_with_no_study_open_the_plans_proceed_still_starts_its_run(route):
    got = await route.send("Proceed")
    assert route.jobs == [SID] and route.asked == []
    assert got.reply == "Mesh generation accepted and queued."


async def test_once_a_study_card_replaced_the_plan_the_old_plan_never_starts_even_after_the_study_ended(route):
    st = _study(route)
    SS.end_study(st, best=None)
    await route.send("Proceed")
    assert route.jobs == [], "the replaced plan started after the study ended"
    assert route.asked[-1]["text"] == "Proceed"          # (Opus reads it: a new card, or a question)
