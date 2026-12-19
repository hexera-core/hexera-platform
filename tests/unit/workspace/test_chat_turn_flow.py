# Responsibility: Verify the chat's path end to end on the server: a message's context goes into the reply owed and
#   into the worker's turn; the turn's status lines are kept as its steps; the reply route hands back steps, cards and
#   answered with the reply; the next message answers the question the last turn ended on; the history route serves
#   them; POST /chat/engineer/{sid}/stop is the owner's only.
# Boundaries: the worker's model turn, the queue and the session store are stood in for; the object store is in memory.
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from tests.unit.engineer.test_engineer_chat_feel import _Store, _talking
from tests.unit.engineer.test_engineer_review_3 import SID


@pytest.fixture(autouse=True)
def _clean():
    from meshpipeline.application import chat_extras
    yield
    chat_extras._turns.clear()


def test_the_worker_keeps_the_turns_steps_and_the_reply_route_hands_them_back(tmp_path, monkeypatch):
    from meshpipeline.application import chat_extras as CX
    store = _Store()
    EC, _ = _talking(monkeypatch, tmp_path, store, ["Looking at the part…", "Reading the plan…",
                                                    "Checking the answer…"])
    EC._write_owed(SID, {"key": "k1", "status": "thinking", "since": 0, "context": {"build": 14}})
    seen = {}
    real = EC._talk

    async def talk(here, **k):
        seen["context"] = CX.current(SID).context            # what the turn_context hook reads
        CX.keep_card(SID, {"kind": "build", "ref": 14, "title": "Build #14 · Passed", "rows": [["Cells", "3.4 M"]]})
        return await real(here, **k)
    monkeypatch.setattr(EC, "_talk", talk)
    EC.run_talk(session_id=SID, owner_id="u1", key="k1", text="why is 14 slow?")
    assert seen["context"] == {"build": 14}
    assert CX.current(SID) is None                               # the turn ended
    kept = []

    async def keep(*a, **k):
        kept.append(a)
    monkeypatch.setattr("meshpipeline.agents.intake.message.keep_reply_once", keep)
    got = asyncio.run(EC.collect(SID, "k1", session_repo=None, db_factory=None))
    assert got["status"] == "done"
    assert got["steps"] == ["Looked at the part", "Read the plan"]
    assert got["cards"] == [{"kind": "build", "ref": 14, "title": "Build #14 · Passed", "rows": [["Cells", "3.4 M"]],
                             "buttons": [], "more": 0}]
    assert got["answered"] is None


def _asking(monkeypatch, store):
    from meshpipeline.application import engineer_chat as EC
    monkeypatch.setattr("meshpipeline.contracts.object_storage.get_object_store", lambda: store)
    queued = []
    monkeypatch.setattr("meshpipeline.contracts.geometry_check.enqueue_engineer_talk",
                        lambda **k: queued.append(k) or True)
    monkeypatch.setattr(EC, "purpose_of", lambda s: "fea")
    return EC, queued, SimpleNamespace(id=SID, geometry_source=None)


def test_a_message_carries_its_context_into_the_reply_owed(monkeypatch):
    store = _Store()
    EC, queued, session = _asking(monkeypatch, store)
    key = EC.ask(session, owner_id="u1", text="why so many cells?",
                 context={"build": 14, "step": "Volume & layers", "input": "growth", "version": None})
    assert key and queued
    assert EC.owed(SID)["context"] == {"build": 14, "step": "Volume & layers", "input": "growth"}
    key2 = EC.ask(session, owner_id="u1", text="and now?")
    assert key2 != key and "context" not in EC.owed(SID)


def test_the_next_message_answers_the_question_the_last_turn_ended_on(monkeypatch):
    from meshpipeline.application import chat_extras as CX
    store = _Store()
    EC, _, session = _asking(monkeypatch, store)
    CX.begin_turn(SID, "k1")
    CX.set_asked(SID, "Fewest cells or best shape?", ["Fewest cells", "Best shape"])
    CX.end_turn(SID, "k1")
    EC._write_owed(SID, {"key": "k1", "status": "done", "since": 0, "reply": "Fewest cells or best shape?"})
    EC.ask(session, owner_id="u1", text="Best shape")
    assert CX.for_reply(SID, "k1")["answered"]["answer"] == "Best shape"


class _Repo:
    def __init__(self, messages, owner="u1"):
        self.row = SimpleNamespace(id=uuid.UUID(SID), messages=messages, owner_id=owner, job_id=None,
                                   request_txt=None, intake_gate=None, geometry_source=None)
        self.owner = owner

    async def get_for_owner(self, db, sid, owner_id, organization_id=None):
        return self.row if owner_id == self.owner else None


class _Db:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _route(monkeypatch, repo):
    from meshpipeline.api.v1 import chat as C
    monkeypatch.setattr(C, "get_db", lambda: _Db())
    monkeypatch.setattr("meshpipeline.persistence.repositories.session_repository.SessionRepository", lambda: repo)

    async def no_brief(session, owner_id, card=None):
        return None
    monkeypatch.setattr(C, "_history_brief", no_brief)
    return C


def test_the_history_route_serves_steps_cards_answers_and_contexts(monkeypatch):
    from meshpipeline.application import chat_extras as CX
    CX.begin_turn(SID, "k1")
    CX.add_step(SID, "k1", "Looking at the part…")
    CX.keep_card(SID, {"kind": "build", "ref": 6, "title": "Build #6 · Notes", "rows": [["Cells", "8.1 M"]]})
    CX.end_turn(SID, "k1")
    CX.keep_context(SID, 1, {"build": 6})
    repo = _Repo([{"role": "user", "content": "show me the worst build"},
                  {"role": "assistant", "content": "#6 is the worst.", "reply_key": "k1", "by": "mesh_engineer"}])
    C = _route(monkeypatch, repo)
    got = asyncio.run(C.get_chat_history(uuid.UUID(SID), owner_id="u1", organization_id=None))
    user, opus = got["messages"]
    assert user["context"] == {"build": 6}
    assert opus["steps"] == ["Looked at the part"] and opus["cards"][0]["ref"] == 6 and opus["answered"] is None


def test_stop_is_the_owners_and_says_whether_a_turn_was_stopping(monkeypatch):
    from fastapi import HTTPException

    from meshpipeline.application import engineer_chat as EC
    C = _route(monkeypatch, _Repo([]))
    with pytest.raises(HTTPException) as e:
        asyncio.run(C.engineer_stop(uuid.UUID(SID), owner_id="someone-else", organization_id=None))
    assert e.value.status_code == 404
    assert asyncio.run(C.engineer_stop(uuid.UUID(SID), owner_id="u1", organization_id=None)) == {
        "ok": True, "stopping": False}
    EC._write_owed(SID, {"key": "k1", "status": "thinking", "since": 0})
    assert asyncio.run(C.engineer_stop(uuid.UUID(SID), owner_id="u1", organization_id=None)) == {
        "ok": True, "stopping": True}


def test_the_message_body_takes_a_context(monkeypatch):
    from meshpipeline.api.v1.chat import ChatMessageWithContext
    body = ChatMessageWithContext(session_id=uuid.UUID(SID), content="hi", context={"build": 14})
    assert body.context == {"build": 14}
    assert ChatMessageWithContext(session_id=uuid.UUID(SID), content="hi").context is None


# ------------------------------------------------------------------------------------- turns nobody typed (pkg 05)
def test_a_turn_nobody_typed_keeps_its_own_slot_and_its_reply_goes_into_the_history(tmp_path, monkeypatch):
    from meshpipeline.application import chat_extras as CX
    store = _Store()
    EC, queued, session = _asking(monkeypatch, store)
    EC._write_owed(SID, {"key": "u1", "status": "thinking", "since": 0, "plan": "4 mm"})   # the user's own turn
    key = EC.ask(session, owner_id="u1", text="[Round 2 ended.]", kind="study round")
    assert key and queued[-1]["key"] == key
    assert EC.owed(SID)["key"] == "u1"                       # the user's reply slot is untouched
    assert CX.unasked(SID, key)["kind"] == "study round"
    assert asyncio.run(EC.collect(SID, key, session_repo=None, db_factory=None))["status"] == "thinking"
    # the worker runs it: its reply lands in its own slot, its steps and cards beside it, done is pushed
    EC2, _ = _talking(monkeypatch, tmp_path, store, ["Looking at the part…"], reply="Round 2: #9 is the best so far.")
    pushed = []
    from meshpipeline.contracts import chat_push
    monkeypatch.setattr(chat_push, "_publish", lambda sid, body: pushed.append(body))
    EC2.run_talk(session_id=SID, owner_id="u1", key=key, text="[Round 2 ended.]")
    assert EC.owed(SID)["key"] == "u1" and EC.owed(SID)["status"] == "thinking"
    assert CX.unasked(SID, key)["reply"] == "Round 2: #9 is the best so far."
    assert any(f'"key": "{key}"' in b and '"done"' in b for b in pushed)
    # no page polled: the history read keeps it, once, with its steps
    kept = []

    async def keep(sid, reply, *, key, by, session_repo, db_factory):
        kept.append((reply, key, by))
        return True
    monkeypatch.setattr("meshpipeline.agents.intake.message.keep_reply_once", keep)
    assert asyncio.run(EC.keep_unasked(SID, session_repo=None, db_factory=None, messages=[])) == 1
    assert kept == [("Round 2: #9 is the best so far.", key, "mesh_engineer")]
    assert asyncio.run(EC.keep_unasked(SID, session_repo=None, db_factory=None,
                                       messages=[{"role": "assistant", "reply_key": key}])) == 0
    assert CX.for_reply(SID, key)["steps"] == ["Looked at the part"]
    # a page that heard the push fetches it the usual way
    got = asyncio.run(EC.collect(SID, key, session_repo=None, db_factory=None))
    assert got["status"] == "done" and got["reply"] == "Round 2: #9 is the best so far."


@pytest.mark.parametrize("status, plan", [("done", "2 mm"), ("thinking", "4 mm")])
def test_the_plan_made_once_the_part_was_read_is_the_chats_plan(tmp_path, monkeypatch, status, plan):
    """The card comes by itself: the turn the landed reading woke leaves its plan, with Proceed, where the last
    message's was - unless a newer message is still being answered, whose turn gives its own."""
    store = _Store()
    EC, _queued, session = _asking(monkeypatch, store)
    EC._write_owed(SID, {"key": "u1", "status": status, "reply": "Still reading it.", "since": 0, "plan": "4 mm"})
    key = EC.ask(session, owner_id="u1", text=EC.PART_READ_TEXT, kind=EC.PART_READ_KIND)
    EC2, _ = _talking(monkeypatch, tmp_path, store, [])

    async def talk(here, **k):
        return "I've read it: 2 mm fits.", "2 mm", None, True
    monkeypatch.setattr(EC2, "_talk", talk)
    EC2.run_talk(session_id=SID, owner_id="u1", key=key, text=EC.PART_READ_TEXT)
    now = EC.owed(SID)
    assert now["key"] == "u1" and now["status"] == status and now["reply"] == "Still reading it."
    # (the card itself is put up by the turn's own end, engineer_chat._plan_card; the slot keeps the plan beside it)
    assert now["plan"] == plan and bool(now.get("proceed")) is (status == "done")


def test_the_walls_of_a_part_are_measured_on_the_geometry_worker_not_in_the_chat(tmp_path, monkeypatch):
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.contracts import geometry_check as CGK
    EC, _ = _talking(monkeypatch, tmp_path, _Store(), [])
    sent = []
    monkeypatch.setattr(CGK, "_wall_measure_enqueuer", lambda **k: sent.append(k))
    monkeypatch.setattr(GC, "measure_if_missing", lambda *a: (_ for _ in ()).throw(AssertionError("in the chat")))
    for missing in (True, False):
        monkeypatch.setattr(GC, "walls_missing", lambda sid, missing=missing: missing)
        assert EC.run_talk(session_id=SID, owner_id="u1", key="k1", text="hello")["status"] == "done"
    assert sent == [{"session_id": SID, "owner_id": "u1"}]


def test_its_words_never_answer_the_users_question(monkeypatch):
    from meshpipeline.application import chat_extras as CX
    store = _Store()
    EC, _, session = _asking(monkeypatch, store)
    CX.begin_turn(SID, "k1")
    CX.set_asked(SID, "Fewest cells or best shape?", ["Fewest cells", "Best shape"])
    CX.end_turn(SID, "k1")
    EC._write_owed(SID, {"key": "k1", "status": "done", "since": 0})
    EC.ask(session, owner_id="u1", text="[Round 1 ended.]", kind="study round")
    assert CX.for_reply(SID, "k1")["answered"]["answer"] is None


def test_stop_reaches_a_turn_nobody_typed(monkeypatch):
    from meshpipeline.application import chat_extras as CX
    store = _Store()
    EC, _, session = _asking(monkeypatch, store)
    key = EC.ask(session, owner_id="u1", text="[Round 3 ended.]", kind="study round")
    CX.begin_turn(SID, key)
    assert CX.request_stop(SID) and CX.stop_asked(SID)


# --------------------------------------------------------------------------------- whose chat the tools see
def test_a_registry_tool_called_from_the_chat_sees_the_real_session_id(tmp_path, monkeypatch):
    from tests.unit.workspace.test_chat_fakes import install

    from meshpipeline.application import engineer_chat as EC
    reg, _, _ = install(monkeypatch)
    seen = {}

    class Engineer:
        def __init__(self, here, *, session_id="", **k):
            self.session_id, self.role, self.t, self.brief, self.s = session_id, "lead", {}, None, {"scene_from": 1}
            self.part_reading = {"state": "done"}

        async def talk(self, words, *, context=None, **k):
            self.t["context"] = context
            seen["result"] = reg.tools["show"]["fn"](self, {"window": "builds"})
            seen["hook"] = reg.run_hooks("turn_context", self)
            return SimpleNamespace(messages=["Opened the builds."])

        def save(self):
            pass

    monkeypatch.setattr("meshpipeline.engineer.session.EngineerSession", Engineer)
    monkeypatch.setattr("meshpipeline.application.engineer_part.chat_part",
                        lambda *a: SimpleNamespace(route=None, name="part", check=None, upload=None,
                                                   reading={"state": "done"}))
    monkeypatch.setattr("meshpipeline.engineer.ports.router_engineer", lambda *a: None)
    monkeypatch.setattr("meshpipeline.engineer.ports.router_checker", lambda *a: None)
    reply, *_ = asyncio.run(EC._talk(tmp_path, session_id=SID, owner_id="u1", text="show the builds", faces=[],
                                     source=None, context={"build": 14}))
    assert reply == "Opened the builds."
    assert reg.views == [(SID, {"window": "builds", "builds": [], "colour_by": None, "range": None, "parts": None,
                                "camera": None, "step": None})]
    assert "build #14" in seen["hook"][0]
