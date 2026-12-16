# Responsibility: The chat-feel request (Areen, 15 Dec) on the server side, one test each: the engineer's status line
# is the plain words of the tool that runs (never a number it has not measured, never for a refused tool); the worker
# says it live over the chat push and keeps it beside the reply slot (never in it); the reply route hands it to a
# polling page; "reply ready" is pushed once the checked reply is written; the push never carries reply text; the
# page's socket takes only a ticket made for that conversation.
# Boundaries: an in-memory object store, a recorded push, stand-in sessions; no model, no Redis, no gmsh.
# Collaborates with: meshpipeline.engineer.session, meshpipeline.application.engineer_chat,
# meshpipeline.contracts.chat_push, meshpipeline.api.v1.ws.
from __future__ import annotations

import asyncio
import json
import re
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from tests.unit.engineer.test_engineer_review_3 import SID, _a_record
from tests.unit.engineer.test_engineer_review_3 import _Store as _Kept


class _Store(_Kept):
    """The in-memory store, with the real store's whole-object read."""

    def get_bytes(self, *, object_key):
        with self._lock:
            return self.objects[object_key]


@pytest.fixture
def pushed(monkeypatch):
    from meshpipeline.contracts import chat_push
    got = []
    monkeypatch.setattr(chat_push, "_publish", lambda sid, body: got.append((sid, json.loads(body))))
    return got


def _engineer(tmp_path):
    from meshpipeline.engineer import session as S
    return S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)


# ------------------------------------------------------------------------------------- the status line's words
def test_a_status_line_is_the_tools_own_plain_words_and_names_no_unmeasured_number(tmp_path):
    from meshpipeline.engineer import session as S
    s = _engineer(tmp_path)
    assert s.doing_words("look_parts") == "Looking at the part…"
    assert s.doing_words("look_bad_elements") == "Looking at the worst elements…"
    assert s.doing_words("set_size") == s.doing_words("set_layers") == "Setting up the mesh…"
    s.s["next_build"] = 7
    s.s["turns"] = [{"delivered": "b3"}]
    assert s.doing_words("build") == "Building mesh 2…"            # the user's number: the next mesh they get
    assert s.doing_words("no_such_tool") == ""
    for words in S.DOING.values():
        assert not re.search(r"\d", words) and words.endswith("…")


def test_the_status_line_is_said_only_for_a_tool_that_runs(tmp_path):
    from meshpipeline.engineer import session as S
    s = _engineer(tmp_path)
    said = []
    s.on_tool = said.append
    s.t = {"phase": "", "mode": "talk", "running": False}
    out = S.TurnOutcome()
    got, _, _ = asyncio.run(s._call("build", {}, out))
    assert "refused" in got and said == []                         # before Proceed a build is refused: not said
    s._t_look_plan = lambda a, o: {"plan": "as it stands"}
    got, _, _ = asyncio.run(s._call("look_plan", {}, out))
    assert got == {"plan": "as it stands"} and said == ["Reading the plan…"]


def test_a_failing_status_hook_never_stops_the_tool(tmp_path):
    from meshpipeline.engineer import session as S
    s = _engineer(tmp_path)
    s.on_tool = lambda w: 1 / 0
    s.t = {"phase": "", "mode": "talk", "running": False}
    s._t_look_plan = lambda a, o: {"plan": "ok"}
    got, _, _ = asyncio.run(s._call("look_plan", {}, S.TurnOutcome()))
    assert got == {"plan": "ok"}


# ------------------------------------------------------------------------------------------ the worker's side
def _talking(monkeypatch, tmp_path, store, steps, reply="The holes are at 0.60 mm, as you asked."):
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.engineer import record as REC
    _a_record(tmp_path, store)
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(REC, "_store", lambda s=None: store)
    monkeypatch.setattr("meshpipeline.contracts.object_storage.get_object_store", lambda: store)
    seen = {}

    async def talk(here, *, on_tool=None, **k):
        for w in steps:
            on_tool(w)
            seen.setdefault("during", []).append(EC.doing_now(SID, "k1"))
        return reply, "", None, False
    monkeypatch.setattr(EC, "_talk", talk)
    return EC, seen


def test_the_worker_pushes_each_status_line_and_keeps_it_beside_the_slot(tmp_path, monkeypatch, pushed):
    store = _Store()
    EC, seen = _talking(monkeypatch, tmp_path, store, ["Looking at the part…", "Building mesh 1…"])
    EC._write_owed(SID, {"key": "k1", "status": "thinking", "since": 0})
    EC.run_talk(session_id=SID, owner_id="u1", key="k1", text="finer holes please")
    lines = [p for _, p in pushed if p["status"] == "thinking"]
    # (a first line the moment the worker takes the message - live run 4 - then each tool's own)
    assert [p["doing"] for p in lines] == ["Reading your message…", "Looking at the part…", "Building mesh 1…"]
    assert seen["during"][0] == "Looking at the part…"              # kept for a page that polls
    slot = EC.owed(SID)
    assert slot["key"] == "k1" and "doing" not in slot               # never written into the reply slot
    assert pushed[-1] == (SID, {"key": "k1", "status": "done"})      # then: ready, with no reply text


def test_a_newer_messages_slot_is_never_touched_by_a_status_line(tmp_path, monkeypatch, pushed):
    store = _Store()
    EC, _ = _talking(monkeypatch, tmp_path, store, ["Looking at the part…"])
    EC._write_owed(SID, {"key": "k2", "status": "thinking", "since": 0})   # the user has sent again
    EC.run_talk(session_id=SID, owner_id="u1", key="k1", text="finer holes please")
    assert EC.owed(SID) == {"key": "k2", "status": "thinking", "since": 0}
    assert EC.doing_now(SID, "k2") == ""                            # k1's line is not k2's
    assert not [p for _, p in pushed if p["status"] == "done"]       # the dropped answer is not announced


def test_the_push_never_carries_reply_text(tmp_path, monkeypatch, pushed):
    store = _Store()
    EC, _ = _talking(monkeypatch, tmp_path, store, ["Looking at the part…"], reply="SECRET-UNCHECKED-REPLY")
    EC._write_owed(SID, {"key": "k1", "status": "thinking", "since": 0})
    EC.run_talk(session_id=SID, owner_id="u1", key="k1", text="hi")
    assert pushed and all("SECRET" not in json.dumps(p) for _, p in pushed)
    assert all(set(p) <= {"key", "status", "doing"} for _, p in pushed)


def test_the_reply_route_hands_a_polling_page_the_status_line(tmp_path, monkeypatch):
    import time

    from meshpipeline.application import engineer_chat as EC
    store = _Store()
    monkeypatch.setattr("meshpipeline.contracts.object_storage.get_object_store", lambda: store)
    EC._write_owed(SID, {"key": "k1", "status": "thinking", "since": time.time()})
    got = asyncio.run(EC.collect(SID, "k1", session_repo=None, db_factory=None))
    assert got == {"status": "thinking"}
    EC._write_doing(SID, "k1", "Measuring the element sizes…")
    got = asyncio.run(EC.collect(SID, "k1", session_repo=None, db_factory=None))
    assert got == {"status": "thinking", "doing": "Measuring the element sizes…"}


def test_no_push_bound_publishes_nothing_and_a_failing_push_never_raises(monkeypatch):
    from meshpipeline.contracts import chat_push
    monkeypatch.setattr(chat_push, "_publish", None)
    chat_push.publish(SID, "k1", chat_push.THINKING, "Looking at the part…")       # nothing bound: nothing
    monkeypatch.setattr(chat_push, "_publish", lambda *a: (_ for _ in ()).throw(RuntimeError("redis down")))
    chat_push.publish(SID, "k1", chat_push.DONE)                                    # caught: the poll catches up
    assert chat_push.payload("k", "thinking", "x" * 500)["doing"] == "x" * 120


# ---------------------------------------------------------------------------------------- the page's socket
_SESSION = str(uuid.UUID("aaaabbbb-1111-4111-b111-aaaaaaaaaaaa"))


@asynccontextmanager
async def _fake_db():
    yield AsyncMock()


class _Listener:
    def __init__(self, items):
        self.items = list(items)
        self.closed = False

    async def open(self):
        pass

    async def next(self, timeout):
        if self.items:
            return self.items.pop(0)
        raise RuntimeError("the test is over")

    async def close(self):
        self.closed = True


def _app():
    from fastapi import FastAPI

    from meshpipeline.api.v1.ws import router
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/ws")
    return app


@pytest.fixture
def tickets(monkeypatch):
    import meshpipeline.contracts.ws_ticket as WT
    from meshpipeline.adapters.ws_ticket.memory import MemoryWsTicketStore
    prev = WT._store
    WT.set_ws_ticket_store(MemoryWsTicketStore())
    yield WT
    WT.set_ws_ticket_store(prev)


def _owned_by(owner):
    repo = SimpleNamespace()

    async def get_for_owner(db, sid, owner_id, organization_id=""):
        return SimpleNamespace(id=sid, owner_id=owner) if owner_id == owner else None
    repo.get_for_owner = get_for_owner
    return repo


def test_a_chat_ticket_is_for_the_conversations_owner_only(tickets, monkeypatch):
    from fastapi.testclient import TestClient

    from meshpipeline.contracts import chat_push
    monkeypatch.setattr(chat_push, "_listen", lambda sid: _Listener([]))
    with (
        patch("meshpipeline.api.security.verify_identity", lambda k, u, s: "user-1"),
        patch("meshpipeline.persistence.session.get_db", _fake_db),
        patch("meshpipeline.persistence.repositories.session_repository.SessionRepository",
              return_value=_owned_by("user-1")),
    ):
        ok = TestClient(_app()).post("/api/v1/ws/chat-ticket", json={"session_id": _SESSION})
    assert ok.status_code == 200 and ok.json()["ticket"]
    with (
        patch("meshpipeline.api.security.verify_identity", lambda k, u, s: "user-1"),
        patch("meshpipeline.persistence.session.get_db", _fake_db),
        patch("meshpipeline.persistence.repositories.session_repository.SessionRepository",
              return_value=_owned_by("somebody-else")),
    ):
        refused = TestClient(_app()).post("/api/v1/ws/chat-ticket", json={"session_id": _SESSION})
    assert refused.status_code == 404


def test_no_push_offered_means_no_ticket_and_the_page_polls(tickets, monkeypatch):
    from fastapi.testclient import TestClient

    from meshpipeline.contracts import chat_push
    monkeypatch.setattr(chat_push, "_listen", None)
    with (
        patch("meshpipeline.api.security.verify_identity", lambda k, u, s: "user-1"),
        patch("meshpipeline.persistence.session.get_db", _fake_db),
        patch("meshpipeline.persistence.repositories.session_repository.SessionRepository",
              return_value=_owned_by("user-1")),
    ):
        r = TestClient(_app()).post("/api/v1/ws/chat-ticket", json={"session_id": _SESSION})
    assert r.status_code == 503


def test_the_socket_takes_only_its_own_conversations_ticket_and_passes_only_the_three_fields(tickets, monkeypatch):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from meshpipeline.contracts import chat_push
    listener = _Listener([json.dumps({"key": "k1", "status": "thinking", "doing": "Looking at the part…"}),
                          json.dumps({"key": "k1", "status": "done", "reply": "never forwarded"}),
                          json.dumps({"key": "k1", "status": "done"})])
    monkeypatch.setattr(chat_push, "_listen", lambda sid: listener)
    client = TestClient(_app())
    job_ticket = asyncio.run(tickets.issue_ticket("user-1", _SESSION))            # a JOB ticket of the same id
    with pytest.raises(WebSocketDisconnect), \
            client.websocket_connect(f"/api/v1/ws/chat/{_SESSION}/stream?ticket={job_ticket}") as ws:
        ws.receive_text()
    ticket = asyncio.run(tickets.issue_ticket("user-1", f"chat:{_SESSION}"))
    with client.websocket_connect(f"/api/v1/ws/chat/{_SESSION}/stream?ticket={ticket}") as ws:
        first = json.loads(ws.receive_text())
        second = json.loads(ws.receive_text())
    assert first == {"key": "k1", "status": "thinking", "doing": "Looking at the part…"}
    assert second == {"key": "k1", "status": "done"}                # the one carrying text was never passed on
    assert listener.closed
