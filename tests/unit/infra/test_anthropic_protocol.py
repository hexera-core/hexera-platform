# Responsibility: Verify the anthropic (Claude Messages API) protocol end to end against a FAKE client.
# Boundaries: no network, no key: providers.client_for is patched to a recording fake whose stream
# replays scripted events and a scripted final message (real SDK types where shape matters).
# Collaborates with: protocols/anthropic*.py, providers.classify, router._classify, pricing.py.
from __future__ import annotations

import asyncio
import inspect
import json
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from anthropic.types.beta import BetaMessage

import meshpipeline.settings.providers as provcfg
from meshpipeline.adapters.inference_telemetry.pricing import estimate_cost
from meshpipeline.adapters.model_inference import call_kwargs as ck
from meshpipeline.adapters.model_inference import protocols, providers
from meshpipeline.adapters.model_inference.messages import to_provider_messages
from meshpipeline.adapters.model_inference.protocols import _EmptyResponse, _PolicyRefusal
from meshpipeline.adapters.model_inference.protocols import anthropic_request as areq
from meshpipeline.adapters.model_inference.protocols.anthropic import AnthropicMessages
from meshpipeline.adapters.model_inference.protocols.anthropic_normalize import (
    INVALID_ARGS_PREFIX,
    usage_from,
)
from meshpipeline.adapters.model_inference.router import _classify
from meshpipeline.agents.loop.provider_round import assistant_turn as loop_assistant_turn
from meshpipeline.agents.loop.tool_execution import parse_arguments
from meshpipeline.contracts.decision_cache import _to_record
from meshpipeline.contracts.model_inference import assistant_turn, tool_result_turn
from meshpipeline.contracts.model_routing import FailureCategory, RouteTarget

TARGET = RouteTarget(provider="anthropic", model="claude-opus-5-5", account="default",
                     circuit_group="builder")
ROLES = ["builder", "planner", "visual_reviewer", "intake", "summarizer"]
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="

STRICT_TOOL = {"type": "function", "function": {
    "name": "run_mesh", "description": "Run the mesher.",
    "parameters": {"type": "object", "properties": {"cells": {"type": "integer"}},
                   "required": ["cells"], "additionalProperties": False}}}
LOOSE_TOOL = {"type": "function", "function": {
    "name": "note", "description": "Write a note.",
    "parameters": {"type": "object", "properties": {"text": {"type": "string", "maxLength": 50}},
                   "required": ["text"]}}}


# ------------------------------------------------------------------------------ fake client -----
class FakeStream:
    def __init__(self, events, message, raise_in_iter=None):
        self._events, self._message, self._raise = events, message, raise_in_iter

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        async def gen():
            for e in self._events:
                yield e
            if self._raise is not None:
                raise self._raise
        return gen()

    async def get_final_message(self):
        return self._message


class FakeClient:
    def __init__(self, message=None, events=(), raise_on_call=None, raise_in_iter=None):
        self.calls: list[dict] = []
        self._message, self._events = message, list(events)
        self._raise_on_call, self._raise_in_iter = raise_on_call, raise_in_iter
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        if self._raise_on_call is not None:
            raise self._raise_on_call
        return FakeStream(self._events, self._message, self._raise_in_iter)


def _message(content, stop="end_turn", usage=None, **extra) -> BetaMessage:
    return BetaMessage.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": content, "stop_reason": stop, "stop_sequence": None,
        "usage": usage or {"input_tokens": 10, "output_tokens": 5}, **extra})


def _invoke(client, monkeypatch, conversation=None, *, tools=None, tool_choice="auto",
            role="builder", on_reasoning=None, parallel=None):
    monkeypatch.setattr(providers, "client_for", lambda target: client)
    conversation = conversation or [{"role": "system", "content": "You mesh."},
                                    {"role": "user", "content": "Mesh the part."}]
    return asyncio.run(AnthropicMessages().invoke(
        TARGET, conversation, tools=tools, tool_choice=tool_choice, spec=ck.spec_for(role),
        parallel_tool_calls=parallel, on_reasoning=on_reasoning, label="t", trace={"session_id": "x"}))


def _build(conversation, *, tools=None, tool_choice="auto", role="builder", parallel=None):
    return areq.build_request(TARGET, conversation, tools=tools, tool_choice=tool_choice,
                              spec=ck.spec_for(role), parallel_tool_calls=parallel)


# ---------------------------------------------------------------------------- registry/seam -----
def test_anthropic_resolves_to_the_messages_protocol():
    assert isinstance(protocols.protocol_for("anthropic"), AnthropicMessages)
    assert "anthropic" in provcfg.LLM_PROVIDER_KEY_ENV


def test_client_for_refuses_without_a_key(monkeypatch):
    from meshpipeline.settings.env import ConfigurationError
    monkeypatch.setattr(provcfg, "ANTHROPIC_API_KEY", "")
    with pytest.raises(ConfigurationError, match="ANTHROPIC_API_KEY"):
        providers.client_for(TARGET)


def test_the_client_has_the_sdk_retry_loop_off(monkeypatch):
    from meshpipeline.adapters.model_inference import anthropic_api
    monkeypatch.setattr(provcfg, "ANTHROPIC_API_KEY", "sk-ant-test-not-a-key")
    client = anthropic_api.get_anthropic_client()
    assert isinstance(client, anthropic.AsyncAnthropic)
    assert client.max_retries == 0


def test_each_turns_first_call_goes_through_on_an_event_loop_of_its_own(monkeypatch, caplog):
    """18 Dec, dev: a worker runs each chat turn in its own asyncio.run(). One client for the process handed the next
    turn a connection of the closed loop: its first call failed ("Event loop is closed") and the route slept its
    15 s back-off before asking again. Real client, real connections, a stand-in server on this machine."""
    import asyncio
    import gc
    import http.server
    import json
    import threading

    from meshpipeline.adapters.model_inference import anthropic_api

    class _Server(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"               # keeps its connections open, as the real one does

        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            body = json.dumps({"id": "m", "type": "message", "role": "assistant", "model": "x",
                               "content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn",
                               "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(provcfg, "ANTHROPIC_API_KEY", "sk-ant-test-not-a-key")
    monkeypatch.setattr(provcfg, "ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")

    async def turn():
        client = anthropic_api.get_anthropic_client()
        assert anthropic_api.get_anthropic_client() is client       # one client through the turn's calls
        for _ in range(2):
            await client.messages.create(model="x", max_tokens=5, messages=[{"role": "user", "content": "a"}])
        gc.collect()                                                 # the last loop's client goes quietly
        await asyncio.sleep(0)
    try:
        for _ in range(4):
            asyncio.run(turn())
    finally:
        server.shutdown()
        server.server_close()
    assert not [r for r in caplog.records if r.levelname == "ERROR"], caplog.text


# --------------------------------------------------------------------------- request shape -----
@pytest.mark.parametrize("role", ROLES)
def test_request_shape_per_role(role):
    req, forced, steer = _build([{"role": "system", "content": "S"}, {"role": "user", "content": "U"}],
                                role=role)
    for banned in ("temperature", "top_p", "top_k", "min_p", "presence_penalty", "stop_sequences"):
        assert banned not in req, banned
    spec = ck.spec_for(role)
    assert req["output_config"] == {"effort": spec.effort}
    assert req["thinking"]["type"] == "adaptive" and "budget_tokens" not in req["thinking"]
    assert req["max_tokens"] >= spec.max_tokens
    kept = {"type": "ephemeral", **({"ttl": spec.cache_ttl} if spec.cache_ttl else {})}
    assert req["system"][-1]["cache_control"] == kept
    assert req["cache_control"] == kept
    if role == "planner":                       # the mesh engineer's route keeps its cache an hour (live run 3)
        assert kept["ttl"] == "1h"
    assert req["messages"][-1]["role"] == "user"
    assert forced is None and steer == ""
    # Every key is a real parameter of the SDK method it is passed to.
    from anthropic.resources.beta.messages.messages import AsyncMessages
    accepted = set(inspect.signature(AsyncMessages.stream).parameters)
    assert set(req) <= accepted, set(req) - accepted


def test_role_efforts_come_from_settings():
    assert {r: ck.spec_for(r).effort for r in ROLES} == {
        "builder": provcfg.BUILDER_EFFORT, "planner": provcfg.PLANNER_EFFORT,
        "visual_reviewer": provcfg.VISUAL_REVIEWER_EFFORT, "intake": provcfg.INTAKE_EFFORT,
        "summarizer": provcfg.SEARCH_SUMMARIZER_EFFORT}


def test_a_hard_ceiling_gets_no_thinking_headroom():
    from meshpipeline.adapters.model_inference.router import _PROPOSE_SPEC
    assert areq.max_tokens_for(_PROPOSE_SPEC) == _PROPOSE_SPEC.max_tokens
    soft = ck.spec_for("intake")
    assert areq.max_tokens_for(soft) == soft.max_tokens + provcfg.ANTHROPIC_THINKING_HEADROOM_TOKENS


def test_fallback_switch(monkeypatch):
    req, _, _ = _build([{"role": "user", "content": "U"}])
    assert req["fallbacks"] == "default" and areq.FALLBACK_BETA in req["betas"]
    monkeypatch.setattr(provcfg, "ANTHROPIC_FALLBACKS", "off")
    req, _, _ = _build([{"role": "user", "content": "U"}])
    assert "fallbacks" not in req and areq.FALLBACK_BETA not in req["betas"]


def test_a_forced_tool_is_never_sent_as_a_forced_choice():
    req, forced, steer = _build([{"role": "user", "content": "U"}], tools=[STRICT_TOOL, LOOSE_TOOL],
                                tool_choice={"type": "function", "function": {"name": "run_mesh"}})
    assert req["tool_choice"] == {"type": "auto"}
    assert forced == "run_mesh" and "run_mesh" in steer
    assert req["messages"][-1]["content"][-1] == {"type": "text", "text": steer}
    strict, loose = req["tools"]
    assert strict["strict"] is True and "eager_input_streaming" not in strict
    assert "strict" not in loose and loose["eager_input_streaming"] is True   # builder streams


def test_required_none_and_parallel_choices():
    _, forced, steer = _build([{"role": "user", "content": "U"}], tools=[STRICT_TOOL],
                              tool_choice="required")
    assert forced == "*" and steer
    req, forced, _ = _build([{"role": "user", "content": "U"}], tools=[STRICT_TOOL], tool_choice="none")
    assert req["tool_choice"] == {"type": "none"} and forced is None
    req, _, _ = _build([{"role": "user", "content": "U"}], tools=[STRICT_TOOL], parallel=False)
    assert req["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    req, _, _ = _build([{"role": "user", "content": "U"}], tool_choice="none")
    assert "tool_choice" not in req and "tools" not in req


def test_the_tools_array_does_not_depend_on_which_tool_is_forced():
    a, _, _ = _build([{"role": "user", "content": "U"}], tools=[STRICT_TOOL, LOOSE_TOOL])
    b, _, _ = _build([{"role": "user", "content": "U"}], tools=[STRICT_TOOL, LOOSE_TOOL],
                     tool_choice={"type": "function", "function": {"name": "note"}})
    assert a["tools"] == b["tools"]


def test_non_streaming_roles_get_no_eager_streaming():
    req, _, _ = _build([{"role": "user", "content": "U"}], tools=[LOOSE_TOOL], role="intake")
    assert "eager_input_streaming" not in req["tools"][0]


def test_images_become_base64_image_blocks():
    convo = [{"role": "user", "content": [
        {"type": "text", "text": "Look."},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PNG}", "detail": "high"}},
        {"type": "image_url", "image_url": {"url": "https://example.com/a.jpg"}}]}]
    req, _, _ = _build(convo, role="visual_reviewer")
    blocks = req["messages"][0]["content"]
    assert blocks[1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                     "data": PNG}}
    assert blocks[2] == {"type": "image", "source": {"type": "url", "url": "https://example.com/a.jpg"}}


def test_tool_turns_merge_into_one_user_message_after_the_calls():
    convo = [{"role": "user", "content": "U"},
             {"role": "assistant", "content": None, "tool_calls": [
                 {"id": "c1", "type": "function", "function": {"name": "run_mesh", "arguments": '{"cells": 5}'}},
                 {"id": "c2", "type": "function", "function": {"name": "note", "arguments": '{"text": "x"}'}}]},
             {"role": "tool", "tool_call_id": "c1", "name": "run_mesh", "content": "ok"},
             {"role": "tool", "tool_call_id": "c2", "name": "note", "content": "done"},
             {"role": "user", "content": "Next."}]
    req, _, _ = _build(convo)
    assistant, user = req["messages"][1], req["messages"][2]
    assert assistant["content"][0] == {"type": "tool_use", "id": "c1", "name": "run_mesh", "input": {"cells": 5}}
    assert [b["type"] for b in user["content"]] == ["tool_result", "tool_result", "text"]
    assert user["content"][0] == {"type": "tool_result", "tool_use_id": "c1", "content": "ok"}


def test_a_later_system_turn_stays_in_place():
    req, _, _ = _build([{"role": "system", "content": "S"}, {"role": "user", "content": "U"},
                        {"role": "system", "content": "Late note."}, {"role": "user", "content": "V"}])
    assert [b["text"] for b in req["system"]] == ["S"]
    assert req["messages"][1] == {"role": "system", "content": [{"type": "text", "text": "Late note."}]}


def test_a_conversation_ending_on_an_assistant_turn_is_not_a_prefill():
    req, _, steer = _build([{"role": "user", "content": "U"}, {"role": "assistant", "content": "partial"}])
    assert req["messages"][-1] == {"role": "user", "content": [{"type": "text", "text": "Continue."}]}
    assert steer == "Continue."


# -------------------------------------------------------------------- stream -> normalised -----
def test_a_streamed_text_reply_normalises_and_feeds_the_reasoning_sink(monkeypatch):
    seen: list[str] = []
    events = [SimpleNamespace(type="thinking", thinking="Look"), SimpleNamespace(type="thinking", thinking=" closer"),
              SimpleNamespace(type="text", text="Done.")]
    msg = _message([{"type": "thinking", "thinking": "Look closer", "signature": "sig"},
                    {"type": "text", "text": "Done."}])
    client = FakeClient(msg, events)
    reply, usage = _invoke(client, monkeypatch, on_reasoning=seen.append)
    result = AnthropicMessages().normalize(reply, TARGET, 1)
    assert seen == ["Look", "Look closer"]
    assert result.assistant_text == "Done." and result.finish_reason == "stop" and result.ok
    assert result.reasoning_text == "Look closer"
    assert usage.ttft_s is not None and result.input_tokens == 10 and result.output_tokens == 5
    assert "session_id" not in client.calls[0]            # langfuse kwargs are not API params


def test_tool_call_round_trip_replays_the_reply_verbatim(monkeypatch):
    convo = [{"role": "system", "content": "You mesh."}, {"role": "user", "content": "Mesh it."}]
    thinking = {"type": "thinking", "thinking": "", "signature": "SIG-1"}
    msg = _message([thinking, {"type": "tool_use", "id": "tu_1", "name": "run_mesh", "input": {"cells": 7}}],
                   stop="tool_use")
    client = FakeClient(msg)
    reply, _ = _invoke(client, monkeypatch, convo, tools=[STRICT_TOOL],
                       tool_choice={"type": "function", "function": {"name": "run_mesh"}})
    result = AnthropicMessages().normalize(reply, TARGET, 1)
    assert result.finish_reason == "tool_calls"
    (call,) = result.tool_calls
    assert (call.id, call.name, json.loads(call.arguments)) == ("tu_1", "run_mesh", {"cells": 7})
    first_request = client.calls[0]

    # Both assistant_turn builders carry the replay; the chat path and decision cache drop it.
    turn = assistant_turn(result)
    assert loop_assistant_turn(result)["provider_replay"] == turn["provider_replay"]
    assert "provider_replay" not in to_provider_messages([turn])[0]
    assert "provider_replay" not in _to_record(result)

    convo2 = [*convo, turn, tool_result_turn(call, "meshed")]
    req2, _, _ = _build(convo2, tools=[STRICT_TOOL])
    # Append-only: the first request's messages (steer included) are a prefix of the second's.
    assert req2["messages"][:len(first_request["messages"])] == first_request["messages"]
    assert req2["messages"][1]["content"][0] == thinking            # thinking replayed unchanged
    assert req2["system"] == first_request["system"] and req2["tools"] == first_request["tools"]


def test_a_conversation_from_another_provider_is_rebuilt_from_neutral_fields():
    convo = [{"role": "user", "content": "U"},
             {"role": "assistant", "content": "Thinking aloud.", "tool_calls": [
                 {"id": "c1", "type": "function", "function": {"name": "note", "arguments": "{bad json"}}]},
             {"role": "tool", "tool_call_id": "c1", "content": "err"}]
    req, _, _ = _build(convo)
    assert req["messages"][1]["content"] == [
        {"type": "text", "text": "Thinking aloud."},
        {"type": "tool_use", "id": "c1", "name": "note", "input": {}}]


# ---------------------------------------------------------------------------- usage/pricing -----
def test_usage_counts_cache_reads_and_writes_in_the_product_convention():
    msg = _message([{"type": "text", "text": "x"}], usage={
        "input_tokens": 100, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200,
        "cache_creation": {"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 0},
        "output_tokens": 50})
    u = usage_from(msg)
    assert (u.input_tokens, u.cached_input_tokens, u.cache_write_tokens, u.cache_write_30m_tokens,
            u.output_tokens) == (1300, 1000, 200, 200, 50)
    cost = estimate_cost("anthropic", "claude-opus-5-5", input_tokens=u.input_tokens,
                         output_tokens=u.output_tokens, cached_input_tokens=u.cached_input_tokens,
                         cache_write_tokens=u.cache_write_tokens,
                         cache_write_30m_tokens=u.cache_write_30m_tokens)
    expected = (100 * 4.00 + 1000 * 0.20 + 200 * 5.00 + 50 * 20.00) / 1e6
    assert cost == pytest.approx(expected)


def test_a_fallback_served_reply_bills_every_iteration():
    msg = _message([{"type": "text", "text": "x"}], usage={
        "input_tokens": 30, "output_tokens": 40,
        "iterations": [
            {"type": "message", "input_tokens": 30, "output_tokens": 3,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
            {"type": "fallback_message", "model": "claude-opus-5", "input_tokens": 30, "output_tokens": 40,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}]})
    u = usage_from(msg)
    assert (u.input_tokens, u.output_tokens) == (60, 43)


# ----------------------------------------------------------------------------- stop reasons -----
def test_refusal_is_a_terminal_policy_rejection(monkeypatch):
    msg = _message([{"type": "text", "text": "partial"}], stop="refusal",
                   stop_details={"type": "refusal", "category": "cyber", "explanation": None})
    with pytest.raises(_PolicyRefusal, match="cyber") as info:
        _invoke(FakeClient(msg), monkeypatch)
    assert _classify(info.value) is FailureCategory.POLICY_REJECTION


def test_max_tokens_truncation_is_length_and_the_cut_call_is_not_runnable(monkeypatch):
    msg = _message([{"type": "text", "text": "Calling"},
                    {"type": "tool_use", "id": "tu_9", "name": "run_mesh", "input": {"cells": 1}}],
                   stop="max_tokens")
    reply, _ = _invoke(FakeClient(msg), monkeypatch, tools=[STRICT_TOOL])
    result = AnthropicMessages().normalize(reply, TARGET, 1)
    assert result.finish_reason == "length"
    assert result.tool_calls[0].arguments.startswith(INVALID_ARGS_PREFIX)
    assert parse_arguments(result.tool_calls[0].arguments) is None      # executor: malformed


def test_max_tokens_spent_on_thinking_alone_is_still_a_length_reply(monkeypatch):
    msg = _message([{"type": "thinking", "thinking": "", "signature": "s"}], stop="max_tokens")
    reply, _ = _invoke(FakeClient(msg), monkeypatch)
    assert AnthropicMessages().normalize(reply, TARGET, 1).finish_reason == "length"


def test_a_call_missing_a_required_field_is_not_runnable(monkeypatch):
    msg = _message([{"type": "tool_use", "id": "tu_2", "name": "note", "input": {}}], stop="tool_use")
    reply, _ = _invoke(FakeClient(msg), monkeypatch, tools=[LOOSE_TOOL])
    result = AnthropicMessages().normalize(reply, TARGET, 1)
    assert parse_arguments(result.tool_calls[0].arguments) is None


@pytest.mark.parametrize("content,stop", [
    ([], "end_turn"),
    ([{"type": "text", "text": "x"}], "pause_turn"),
])
def test_nothing_usable_is_an_empty_response(monkeypatch, content, stop):
    with pytest.raises(_EmptyResponse):
        _invoke(FakeClient(_message(content, stop=stop)), monkeypatch)


def test_a_forced_tool_that_was_not_called_is_asked_for_again(monkeypatch):
    msg = _message([{"type": "text", "text": "I would rather not."}])
    with pytest.raises(_EmptyResponse, match="run_mesh"):
        _invoke(FakeClient(msg), monkeypatch, tools=[STRICT_TOOL],
                tool_choice={"type": "function", "function": {"name": "run_mesh"}})


def test_unparseable_streamed_tool_json_is_an_empty_response(monkeypatch):
    client = FakeClient(_message([]), raise_in_iter=ValueError("Unable to parse tool parameter JSON"))
    with pytest.raises(_EmptyResponse, match="unparseable"):
        _invoke(client, monkeypatch, tools=[LOOSE_TOOL])


def test_a_fallback_reply_reads_the_serving_model_and_replays_by_the_rule(monkeypatch):
    msg = _message([
        {"type": "thinking", "thinking": "", "signature": "declined"},
        {"type": "text", "text": "Partial from the declining model"},
        {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-5"},
         "trigger": {"type": "refusal", "category": "cyber"}},
        {"type": "text", "text": "Served answer."}])
    reply, _ = _invoke(FakeClient(msg), monkeypatch)
    result = AnthropicMessages().normalize(reply, TARGET, 1)
    assert result.assistant_text == "Served answer."
    replay = result.provider_replay["content"]
    assert [b["type"] for b in replay] == ["text", "fallback", "text"]
    assert "from" in replay[1]


# ----------------------------------------------------------------------------- error classes ----
def _status(cls, status, body=None):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx2.Response(status, request=request), body=body)


_REQ = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


@pytest.mark.parametrize("exc,expected", [
    (_status(anthropic.AuthenticationError, 401), FailureCategory.AUTH),
    (_status(anthropic.PermissionDeniedError, 403), FailureCategory.AUTH),
    (_status(anthropic.PaymentRequiredError, 402), FailureCategory.INSUFFICIENT_BALANCE),
    (_status(anthropic.RateLimitError, 429), FailureCategory.RATE_LIMIT),
    (_status(anthropic.RateLimitError, 429, {"type": "error", "error": {
        "type": "rate_limit_error", "message": "x",
        "details": {"error_code": "enforced_spend_limit_reached"}}}), FailureCategory.INSUFFICIENT_BALANCE),
    (_status(anthropic.BadRequestError, 400), FailureCategory.INVALID_REQUEST),
    (_status(anthropic.NotFoundError, 404), FailureCategory.INVALID_REQUEST),
    (_status(anthropic.ContentTooLargeError, 413), FailureCategory.INVALID_REQUEST),
    (_status(anthropic.OverloadedError, 529), FailureCategory.OVERLOAD),
    (_status(anthropic.ServiceUnavailableError, 503), FailureCategory.SERVICE_UNAVAILABLE),
    (_status(anthropic.InternalServerError, 500), FailureCategory.SERVICE_UNAVAILABLE),
    (_status(anthropic.GatewayTimeoutError, 504), FailureCategory.TIMEOUT),
    (anthropic.APITimeoutError(_REQ), FailureCategory.TIMEOUT),
    (anthropic.APIConnectionError(request=_REQ), FailureCategory.CONNECTION),
    # Errors sent INSIDE an accepted stream arrive as a bare APIStatusError on the 200 response.
    (_status(anthropic.APIStatusError, 200, {"type": "error", "error": {"type": "overloaded_error",
                                                                       "message": "x"}}),
     FailureCategory.OVERLOAD),
    (_status(anthropic.APIStatusError, 200, {"type": "error", "error": {"type": "api_error",
                                                                       "message": "x"}}),
     FailureCategory.SERVICE_UNAVAILABLE),
])
def test_each_sdk_error_maps_to_the_existing_category(exc, expected):
    assert providers.classify(exc) is expected
    assert _classify(exc) is expected


def test_an_sdk_error_raised_by_the_call_reaches_routing_unwrapped(monkeypatch):
    exc = _status(anthropic.OverloadedError, 529)
    with pytest.raises(anthropic.OverloadedError):
        _invoke(FakeClient(raise_on_call=exc), monkeypatch)


# ------------------------------------------------------------------------- defaults unchanged ---
def test_pricing_row_is_declared():
    from meshpipeline.adapters.inference_telemetry.pricing import price_for
    assert price_for("anthropic", "claude-opus-5-5") == (4.00, 20.00, 0.20)
