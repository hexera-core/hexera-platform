# Responsibility: Prove the workspace seam (package 00): a registered tool runs in a real talk turn and sits at the end of
#   the one tool list; every hook point runs and a failing hook is skipped; load_all finds a module dropped into
#   ws_tools/; a route module dropped into api/v1/workspace/ answers; publish_event sends {"status", **body}; the
#   fakes behave as the ledger's rules say.
from __future__ import annotations

import asyncio
import json

import pytest

from meshpipeline.engineer.ports import reply


def _session(tmp_path, eng, **kw):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    s = session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _tool(name):
    from meshpipeline.engineer.tools import _tool
    return _tool(name, f"A dummy tool ({name}).", {"what": {"type": "string"}}, [])


@pytest.fixture(autouse=True)
def talk_effort(monkeypatch):
    import meshpipeline.settings.providers as provcfg
    monkeypatch.setattr(provcfg, "ENGINEER_TALK_EFFORT", "medium")


# ------------------------------------------------------------------------------------------------- tools and hooks
def test_a_registered_tool_and_every_talk_hook_run_in_a_real_turn(tmp_path, registry_snapshot):
    from meshpipeline.engineer.ports import Recorded
    R = registry_snapshot
    seen: list = []

    @R.tool(_tool("zz_dummy_look"), lists=("talk",))
    def dummy(session, args):
        seen.append(("tool", session.session_id, session.role, session.t["mode"], args["what"]))
        return {"echo": args["what"], "of": session.session_id}

    @R.hook("turn_context")
    def ctx(session):
        seen.append(("turn_context", session.session_id))
        return "The user is looking at build #3."

    @R.hook("between_calls")
    def between(session):
        seen.append(("between_calls",))
        return None

    @R.hook("between_calls")
    def broken(session):
        raise RuntimeError("a bad hook")

    @R.hook("turn_end")
    async def ended(session, outcome):
        seen.append(("turn_end", outcome.messages[-1]))

    eng = Recorded([reply(("zz_dummy_look", {"what": "hello"})),
                    reply(("reply", {"message": "Build 3 is fine."}))])
    s = _session(tmp_path, eng, session_id="sid-1")
    out = asyncio.run(s.talk("how is it?"))

    assert ("tool", "sid-1", "lead", "talk", "hello") in seen
    assert ("turn_context", "sid-1") in seen
    assert seen.count(("between_calls",)) == 2          # once before each Opus call; the broken hook was skipped
    assert seen[-1] == ("turn_end", "Build 3 is fine.")
    assert out.messages[-1] == "Build 3 is fine."
    # the tool's result went back to Opus, and the turn input carried the hook's text
    msgs = eng.requests[-1][0]
    results = [json.loads(m["content"]) for m in msgs if m.get("role") == "tool"]
    assert {"echo": "hello", "of": "sid-1"} in results
    assert "The user is looking at build #3." in json.dumps(msgs)
    # the registered tool sits at the end of the one list, after the engineer's own
    from meshpipeline.engineer import tools as TL
    names = TL.names(TL.every("lead"))
    assert names[:len(TL.EVERY)] == TL.names(TL.EVERY) and names[-1] == "zz_dummy_look"


def test_registered_tools_are_sorted_by_name_and_kept_per_role(registry_snapshot):
    R = registry_snapshot
    from meshpipeline.engineer import tools as TL
    R.tool(_tool("zz_b"))(lambda s, a: {})
    R.tool(_tool("zz_a"), roles=("lead", "worker"))(lambda s, a: {})
    R.tool(_tool("zz_w"), roles=("worker",))(lambda s, a: {})
    lead = [n for n in TL.names(TL.every("lead")) if n.startswith("zz_")]
    worker = [n for n in TL.names(TL.every("worker")) if n.startswith("zz_")]
    assert lead == ["zz_a", "zz_b"] and worker == ["zz_a", "zz_w"]
    # the same list on every call (the cached prompt's order never changes)
    assert TL.every("lead") == TL.every("lead")


def test_a_tool_name_is_refused_twice_and_an_own_tool_name_never(registry_snapshot):
    R = registry_snapshot

    def h(s, a):
        return {}
    h.__module__ = "meshpipeline.engineer.ws_tools.one"
    R.tool(_tool("zz_twice"))(h)

    def g(s, a):
        return {}
    g.__module__ = "meshpipeline.engineer.ws_tools.other"
    with pytest.raises(ValueError):
        R.tool(_tool("zz_twice"))(g)
    with pytest.raises(ValueError):
        R.tool(_tool("look_parts"))(g)
    with pytest.raises(ValueError):
        R.tool(_tool("zz_x"), lists=("sometimes",))
    with pytest.raises(ValueError):
        R.hook("not_a_hook_point")


def test_a_tool_is_refused_where_its_lists_do_not_allow_it(registry_snapshot, fake_session):
    R = registry_snapshot
    R.tool(_tool("zz_chat_only"), lists=("talk",))(lambda s, a: {})
    R.tool(_tool("zz_while_running"), lists=("talk", "running"))(lambda s, a: {})
    chat, running = R.registered("zz_chat_only"), R.registered("zz_while_running")
    assert R.allowed(chat, role="lead", mode="talk", running=False) == ""
    assert R.allowed(chat, role="lead", mode="talk", running=True)
    assert R.allowed(chat, role="lead", mode="build", running=False)
    assert R.allowed(chat, role="worker", mode="talk", running=False)
    assert R.allowed(running, role="lead", mode="talk", running=True) == ""


def test_after_build_gets_the_builds_record_with_its_job(tmp_path, registry_snapshot):
    """after_build runs with the build's session.json entry, its id and job_id (driven straight, no mesher)."""
    R = registry_snapshot
    got = []

    @R.hook("after_build")
    def kept(session, build):
        got.append((session.session_id, build["id"], build["job_id"], build["ok"]))

    from meshpipeline.engineer.ports import Recorded
    s = _session(tmp_path, Recorded([]), session_id="sid-2", job_id="job-9")
    s.s["builds"]["b1"] = {"ok": True, "elements": 12}
    asyncio.run(s._after_build("b1"))
    assert got == [("sid-2", "b1", "job-9", True)]


def test_between_calls_true_ends_the_turn_cleanly(tmp_path, registry_snapshot):
    from meshpipeline.engineer.ports import Recorded
    R = registry_snapshot
    R.hook("between_calls")(lambda session: True)
    eng = Recorded([reply(("reply", {"message": "never sent"}))])
    s = _session(tmp_path, eng, session_id="sid-3")
    out = asyncio.run(s.talk("stop now"))
    assert out.messages == ["Stopped."] and eng.requests == []


def test_job_end_runs_its_hooks_and_never_raises(registry_snapshot):
    R = registry_snapshot
    got = []
    R.hook("job_end")(lambda job_id, sid: got.append((job_id, sid)))

    @R.hook("job_end")
    async def broken(job_id, sid):
        raise RuntimeError("bad")

    asyncio.run(R.job_ended("j1", "s1"))
    asyncio.run(R.job_ended("j2", ""))          # not a part's job: nothing runs
    assert got == [("j1", "s1")]


def test_prompt_fragments_join_the_system_prompt_in_module_order(tmp_path, registry_snapshot):
    from meshpipeline.engineer.ports import Recorded
    from meshpipeline.engineer.session import WS_PROMPT_MARK
    R = registry_snapshot
    R.prompt("Say build numbers as #N.")
    R.prompt("Worker only.", roles=("worker",))
    eng = Recorded([reply(("reply", {"message": "Hello."})), reply(("reply", {"message": "Again."}))])
    s = _session(tmp_path, eng, session_id="sid-4")
    asyncio.run(s.talk("hi"))
    system = s.live[0]["content"]
    # other packages' fragments may sit between the marker and this one; this module's name sorts after theirs
    assert f"\n\n{WS_PROMPT_MARK}\n" in system and "Worker only." not in system
    assert system.split(f"\n\n{WS_PROMPT_MARK}\n", 1)[1].endswith("Say build numbers as #N.")
    # read back from disk next turn: the same text, the marker once
    asyncio.run(s.talk("hi again"))
    assert s.live[0]["content"] == system and system.count(WS_PROMPT_MARK) == 1


# ------------------------------------------------------------------------------------------------------- loading
def test_load_all_finds_a_module_dropped_into_ws_tools(tmp_path, registry_snapshot, monkeypatch):
    import meshpipeline.engineer.ws_tools as pkg
    R = registry_snapshot
    (tmp_path / "zz_dropped.py").write_text(
        "from meshpipeline.engineer import ws_registry as R\n"
        "from meshpipeline.engineer.tools import _tool\n"
        "@R.tool(_tool('zz_dropped_tool', 'dropped', {}, []))\n"
        "def h(session, args):\n    return {'ok': True}\n", encoding="utf-8")
    (tmp_path / "zz_broken.py").write_text("raise ImportError('a package with a bug')\n", encoding="utf-8")
    monkeypatch.setattr(pkg, "__path__", [*pkg.__path__, str(tmp_path)])
    R.load_all()
    assert R.registered("zz_dropped_tool") is not None


def test_a_route_module_dropped_into_the_workspace_api_answers(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import meshpipeline.api.v1.workspace as W
    (tmp_path / "zz_dummy_routes.py").write_text(
        "from fastapi import APIRouter\nrouter = APIRouter()\n"
        "@router.get('/parts/{sid}/zz-dummy')\nasync def dummy(sid: str):\n    return {'part': sid}\n",
        encoding="utf-8")
    (tmp_path / "zz_broken_routes.py").write_text("raise ImportError('a package with a bug')\n", encoding="utf-8")
    monkeypatch.setattr(W, "__path__", [*W.__path__, str(tmp_path)])
    app = FastAPI()
    app.include_router(W.collect(), prefix="/api/v1")
    got = TestClient(app).get("/api/v1/parts/abc/zz-dummy")
    assert got.status_code == 200 and got.json() == {"part": "abc"}


def test_the_workspace_router_is_mounted_with_no_prefix(monkeypatch):
    """api/v1/router.py includes api/v1/workspace's router once, under /api/v1 only (the modules write full paths)."""
    import inspect

    from meshpipeline.api.v1 import router as RT
    src = inspect.getsource(RT)
    assert src.count("include_router(workspace.router") == 1
    assert "include_router(workspace.router, tags=" in src


def test_part_session_is_a_404_in_plain_words_for_a_part_not_the_callers(monkeypatch):
    import uuid

    from fastapi import HTTPException

    from meshpipeline.api.v1.workspace import deps

    class _Repo:
        async def get_for_owner(self, db, sid, owner_id, organization_id=None):
            return None

    class _Db:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *a):
            return False

    import meshpipeline.persistence.repositories.session_repository as SR
    monkeypatch.setattr(SR, "SessionRepository", _Repo)
    monkeypatch.setattr(deps, "get_db", lambda: _Db())
    with pytest.raises(HTTPException) as e:
        asyncio.run(deps.part_session(uuid.uuid4(), owner_id="u", organization_id="o"))
    assert e.value.status_code == 404 and e.value.detail == "This part was not found."


# ------------------------------------------------------------------------------------------------------- pushes
def test_publish_event_sends_status_and_body(monkeypatch):
    from meshpipeline.contracts import chat_push
    sent = []
    monkeypatch.setattr(chat_push, "_publish", lambda sid, data: sent.append((sid, json.loads(data))))
    chat_push.publish_event("s1", "worker", {"study_id": "st_1", "worker": {"build": 3, "state": "working"}})
    chat_push.publish_event("s1", "card", {"colour": "red"})          # not a field the socket forwards: not sent
    assert sent == [("s1", {"status": "worker", "study_id": "st_1", "worker": {"build": 3, "state": "working"}})]


def test_emit_card_and_view_push_the_contract_shape_then_run_their_hooks(monkeypatch, registry_snapshot,
                                                                         fixtures_dir):
    from meshpipeline.contracts import chat_push
    R = registry_snapshot
    sent, after = [], []
    monkeypatch.setattr(chat_push, "_publish", lambda sid, data: sent.append(json.loads(data)))
    R.hook("card_emitted")(lambda sid, card: after.append(("card", sid, card["ref"])))
    R.hook("view_emitted")(lambda sid, show: after.append(("view", sid, show["builds"])))
    card = json.loads((fixtures_dir / "push_card.json").read_text(encoding="utf-8"))
    view = json.loads((fixtures_dir / "push_view.json").read_text(encoding="utf-8"))
    R.emit_card("s1", card["card"])
    R.emit_view("s1", view["show"])
    R.emit_card("s1", {"kind": "not-a-kind", "title": "x"})          # not the contract's shape: not sent
    assert sent == [card, view]
    assert after == [("card", "s1", 14), ("view", "s1", [14])]


# ------------------------------------------------------------------------------------------------------- the fakes
def test_the_fake_ledger_numbers_per_part_and_never_reuses(fake_ledger):
    from meshpipeline.application import build_ledger as BL
    a = BL.reserve_build("p1", parent=None, study_id=None, round=None, started_by="user", worker_mode=None,
                         engine="gmsh")
    b = BL.reserve_build("p1", parent=a, study_id=None, round=None, started_by="opus", worker_mode="fix",
                         engine="gmsh")
    c = BL.reserve_build("p2", parent=None, study_id=None, round=None, started_by="user", worker_mode=None,
                         engine=None)
    assert (a, b, c) == (1, 2, 1)
    BL.finish_build("p1", b, status="passed", facts={"cells": 3400, "worst_shape": None}, summary="Passed.")
    got = BL.get_build("p1", b)
    assert got.parent == 1 and got.status_words == "Passed" and got.facts == {"cells": 3400}
    del fake_ledger.rows["p1"][2]
    assert BL.reserve_build("p1", parent=None, study_id=None, round=None, started_by="user", worker_mode=None,
                            engine=None) == 3
    assert [x.number for x in BL.list_builds("p1")] == [1, 3] and BL.get_build("p1", 2) is None
    assert BL.list_builds("nobody") == []


def test_the_seam_ledger_refuses_until_a1_lands():
    from meshpipeline.application import build_ledger as BL
    old = BL.use(BL._NotYet())
    try:
        with pytest.raises(NotImplementedError):
            BL.list_builds("p1")
    finally:
        BL.use(old)


def test_fake_session_has_only_what_a_handler_may_read(fake_session):
    s = fake_session(role="worker", brief={"vary": "growth"})
    assert (s.session_id, s.role, s.brief) == ("s_test", "worker", {"vary": "growth"}) and s.t["mode"] == "talk"
