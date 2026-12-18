# Responsibility: The engineer's speed (Areen, 15 Dec: replies took 1-3 min), one test each: what the provider is sent
# only grows - the cached prefix (tools, system, the conversation so far, pictures and the model's own replies
# included) is byte-identical from round to round and from turn to turn, as the Anthropic request is built; a turn
# starts at the talk effort and runs at the route's own effort only once the engineer itself calls a planning,
# building or judging tool that runs; a message during a run stays at the talk effort; the effort reaches the
# request; every model call says its tokens, cache reads and writes, and seconds in one log line with no prompt text.
# Boundaries: recorded model replies on a synthetic plate (gmsh reads it); the router with a stand-in protocol.
# Collaborates with: meshpipeline.engineer.session, meshpipeline.engineer.ports,
# meshpipeline.adapters.model_inference.router, ...protocols.anthropic_request.
from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import replace
from types import SimpleNamespace

import pytest

from meshpipeline.engineer.ports import Recorded, reply

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


@pytest.fixture(autouse=True)
def talk_effort(monkeypatch):
    import meshpipeline.settings.providers as provcfg
    monkeypatch.setattr(provcfg, "ENGINEER_TALK_EFFORT", "medium")


def _session(tmp_path, eng):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    return session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())


def _claude(r, n):
    """A recorded round as Claude's protocol returns it: with its own replay (a signed thinking block)."""
    blocks = [{"type": "thinking", "thinking": "", "signature": f"sig-{n}"}]
    blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": json.loads(c.arguments)} for c in r.tool_calls]
    return replace(r, provider_replay={"protocol": "anthropic", "model": "claude-opus-5-5", "content": blocks},
                   input_tokens=12000 + n, cached_input_tokens=11000, cache_write_tokens=900 + n, output_tokens=300)


def _anthropic(request):
    """(tools, system, messages) as the Anthropic request is built from one recorded request, serialized."""
    from meshpipeline.adapters.model_inference.protocols.anthropic_request import build_messages
    messages, tools = request
    system, msgs = build_messages(messages)
    return json.dumps(tools), json.dumps(system, sort_keys=True), [json.dumps(m, sort_keys=True) for m in msgs]


def _grows(before, after):
    """`after` starts with `before`, byte for byte: every earlier message whole, and the last one's blocks first."""
    t0, s0, m0 = before
    t1, s1, m1 = after
    assert t0 == t1 and s0 == s1
    assert m1[:len(m0) - 1] == m0[:-1]
    last0, same = json.loads(m0[-1]), json.loads(m1[len(m0) - 1])
    assert same["role"] == last0["role"]
    b0 = last0["content"] if isinstance(last0["content"], list) else [{"type": "text", "text": last0["content"]}]
    b1 = same["content"] if isinstance(same["content"], list) else [{"type": "text", "text": same["content"]}]
    assert b1[:len(b0)] == b0


class _Sent(Recorded):
    """Recorded, keeping each request's whole conversation as it stood (deep copy) with its tool list."""

    def __init__(self, replies):
        super().__init__(replies)
        self.whole = []

    async def __call__(self, messages, tools, effort=""):
        self.whole.append((json.loads(json.dumps(messages, default=str)), tools))
        return await super().__call__(messages, tools, effort=effort)


def test_the_cached_prefix_only_grows_across_rounds_and_turns_pictures_and_replies_included(tmp_path):
    eng = _Sent([_claude(reply(("look_parts", {})), 1),
                 _claude(reply(("look_plan", {})), 2),
                 _claude(reply(("reply", {"message": "I would keep the size you have."})), 3),
                 _claude(reply(("look_parts", {})), 4),
                 _claude(reply(("reply", {"message": "Yes, the holes can be finer."})), 5)])
    s = _session(tmp_path, eng)
    asyncio.run(s.talk("what size would you use?", images=[{"name": "shot.png", "mime": "image/png", "data": PNG}]))
    # the next turn starts from the conversation as it was kept (session.json and the pictures beside it)
    asyncio.run(s.talk("can the holes be finer?"))
    sent = [_anthropic(r) for r in eng.whole]
    assert len(sent) == 5
    for a, b in zip(sent, sent[1:], strict=False):
        _grows(a, b)
    # the picture and Claude's own signed replies reach the second turn unchanged
    second = "".join(sent[3][2])
    assert base64.b64encode(PNG).decode() in second and "sig-1" in second and "sig-3" in second
    # the pictures live beside the record as files, not in session.json
    kept = json.loads(s.path.read_text(encoding="utf-8"))
    assert "base64" not in json.dumps(kept["messages"]) and list((s.dir / "said_pictures").glob("*.url"))


def test_a_conversation_read_back_from_disk_sends_the_same_bytes(tmp_path):
    from meshpipeline.engineer import session as S
    eng = _Sent([_claude(reply(("reply", {"message": "Hello."})), 1)])
    s = _session(tmp_path, eng)
    asyncio.run(s.talk("hi", images=[{"name": "shot.png", "mime": "image/png", "data": PNG}]))
    live = json.dumps(s.live, sort_keys=True, default=str)
    again = S.EngineerSession(s.dir, purpose="fea", routes=s.routes, engineer=eng, checker=None)
    back = json.dumps([again._loaded(m) for m in again.s["messages"]], sort_keys=True, default=str)
    assert back == live


def test_pictures_are_put_away_only_when_they_pile_up(tmp_path):
    from meshpipeline.engineer import session as S
    s = _session(tmp_path, Recorded([]))
    pic = {"role": "user", "content": [{"type": "text", "text": "Pictures: L1"},
                                       {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}
    s.live = [{"role": "system", "content": "x"}] + [json.loads(json.dumps(pic)) for _ in range(S.PICTURE_REBASE)]
    before = json.dumps(s.live)
    s._trim_pictures()
    assert json.dumps(s.live) == before                       # append-only while under the pile
    s.live.append(json.loads(json.dumps(pic)))
    s._trim_pictures()
    held = sum(1 for m in s.live if isinstance(m["content"], list)
               and any(p.get("type") == "image_url" for p in m["content"]))
    assert held == S.LIVE_PICTURES                            # then put away at once, down to the newest


def test_effort_rises_only_after_the_engineer_calls_a_planning_tool_that_runs(tmp_path):
    from tests.unit.engineer.recorded import derived
    eng = Recorded([reply(("look_parts", {})),
                    reply(("state_plan", {"plan": "x"})),        # refused before Proceed: it does not count
                    reply(("set_size", {"where": ["all"], "size_mm": 3.0, "sources": {"size_mm": derived("3 mm")}})),
                    reply(("reply", {"message": "I'd use 3 mm everywhere."})),
                    reply(("reply", {"message": "It is a flat plate."}))])
    s = _session(tmp_path, eng)
    asyncio.run(s.talk("use 3 mm"))
    assert eng.efforts == ["medium", "medium", "medium", ""], eng.efforts
    assert s.s["turns"][-1]["effort_raised_by"] == "set_size"
    asyncio.run(s.talk("how wide is it?"))                   # ...and stays raised: a flip empties the prompt cache
    assert eng.efforts[-1] == ""


def test_a_message_during_a_run_stays_at_the_talk_effort(tmp_path):
    s = _session(tmp_path, Recorded([]))
    s.t = {"effort": "medium", "running": True, "mode": "talk"}
    s._raise_effort("look_bad_elements")
    assert s.t["effort"] == "medium"
    s.t["running"] = False
    s._raise_effort("look_parts")
    assert s.t["effort"] == "medium"                          # a read-only look keeps it
    s._raise_effort("look_bad_elements")
    assert s.t["effort"] == "" and s.t["effort_raised_by"] == "look_bad_elements"


def test_every_model_call_logs_its_tokens_and_seconds_without_prompt_text(tmp_path, caplog):
    eng = Recorded([_claude(reply(("look_parts", {})), 1),
                    _claude(reply(("reply", {"message": "Fine."})), 2)])
    s = _session(tmp_path, eng)
    with caplog.at_level(logging.INFO, logger="meshpipeline.engineer.ports"):
        asyncio.run(s.talk("SECRET-WORDS-OF-THE-USER"))
    rows = [json.loads(r.getMessage().split(" ", 1)[1]) for r in caplog.records
            if r.getMessage().startswith("engineer_model_call ")]
    assert [r["round"] for r in rows] == [1, 2] and all(r["role"] == "engineer" for r in rows)
    assert rows[0]["effort"] == "medium" and rows[0]["input_tokens"] == 12001
    assert rows[0]["cache_read_tokens"] == 11000 and rows[0]["cache_write_tokens"] == 901
    assert rows[0]["output_tokens"] == 300 and rows[0]["seconds"] >= 0 and rows[0]["ok"] is True
    assert set(rows[0]) == {"role", "effort", "round", "seconds", "input_tokens", "cache_read_tokens",
                            "cache_write_tokens", "output_tokens", "attempts", "ok", "job_id"}
    assert "SECRET" not in caplog.text
    # live run 2: the worker's log never reaches Cloud Logging - the same lines are kept in the engineer's folder
    kept = [json.loads(ln) for ln in (s.dir / "timings.jsonl").read_text().splitlines()]
    assert [r["round"] for r in kept] == [1, 2] and kept[0]["input_tokens"] == 12001 and kept[0]["at"] > 0
    assert "SECRET" not in (s.dir / "timings.jsonl").read_text()


def test_the_timing_lines_are_stored_beside_the_record(tmp_path):
    from tests.unit.engineer.test_engineer_review_2 import _Store

    from meshpipeline.artifact_keys import engineer_timings_key
    from meshpipeline.engineer import record as REC
    from meshpipeline.engineer.ports import keep_row
    folder = tmp_path / "eng"
    folder.mkdir()
    (folder / "session.json").write_text("{}")
    keep_row({"role": "build", "build": "b1", "seconds": 4.2, "ok": False, "error": "the mesher stopped"},
             folder / "timings.jsonl")
    store = _Store()
    assert REC.save(folder, "sess-1", store=store)
    row = json.loads(store.objects[engineer_timings_key("sess-1")].decode().splitlines()[0])
    assert row["role"] == "build" and row["error"] == "the mesher stopped"


def test_the_checker_logs_each_call_at_its_routes_own_effort(caplog):
    from meshpipeline.engineer.ports import timed_checker
    port = timed_checker(Recorded([_claude(reply(("verdict", {"lines": []})), 7)]), effort="route")
    with caplog.at_level(logging.INFO, logger="meshpipeline.engineer.ports"):
        asyncio.run(port([{"role": "user", "content": "x"}], []))
    row = json.loads(caplog.records[-1].getMessage().split(" ", 1)[1])
    assert row["role"] == "checker" and row["effort"] == "route" and row["round"] == 1


def test_the_effort_reaches_the_request_and_no_effort_keeps_the_routes(monkeypatch):
    import meshpipeline.settings.providers as provcfg
    from meshpipeline.adapters.model_inference import router as R
    from meshpipeline.contracts.model_inference import ModelRoundResult
    seen = []

    class _Protocol:
        async def invoke(self, target, messages, *, spec, **k):
            seen.append(spec.effort)
            return ModelRoundResult(assistant_text="ok")

    async def run(route, invoke, *, job_id):
        return await invoke(SimpleNamespace(provider="anthropic", model="m", label="t"))
    monkeypatch.setattr(R, "protocol_for", lambda provider=None: _Protocol())
    monkeypatch.setattr(R, "_run", run)
    asyncio.run(R.call_planner_model([{"role": "user", "content": "x"}], effort="medium"))
    asyncio.run(R.call_planner_model([{"role": "user", "content": "x"}]))
    assert seen == ["medium", provcfg.PLANNER_EFFORT]


def test_a_router_that_takes_no_effort_is_asked_as_before(monkeypatch):
    from meshpipeline.contracts import model_inference as llm
    from meshpipeline.contracts.model_inference import ModelRoundResult
    got = {}

    class _Old:
        async def call_planner_model(self, messages, tools=None, tool_choice="auto", job_id="", user_id="",
                                     parallel_tool_calls=None, on_reasoning=None):
            got["asked"] = True
            return ModelRoundResult(assistant_text="ok")
    monkeypatch.setattr(llm, "_r", lambda: _Old())
    asyncio.run(llm.call_planner_model([{"role": "user", "content": "x"}], effort="medium"))
    assert got == {"asked": True}
