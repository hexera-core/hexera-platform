# Responsibility: Speak the Anthropic Messages API (Claude) for ONE attempt against one target.
# Owns: dispatching that attempt through the official SDK's stream helper, feeding the reasoning
# sink and liveness log from its events, and handing back what WireProtocol promises.
# Boundaries: one attempt against one target; it decides no retry and builds no policy - the
# request is anthropic_request.py's, the reading of the reply is anthropic_normalize.py's, and
# retry/backoff/breaker/failover stay in routing.execute (the SDK's own retries are off, see
# anthropic_api.py).
# Collaborates with: providers.client_for (the AsyncAnthropic client), anthropic_request.py,
# anthropic_normalize.py, and the seam exceptions in protocols/__init__.py.

# ONE CODE PATH FOR EVERY ROLE. Streamed roles (builder, planner, reviewer) and the rest (intake,
# summarizer, the repair proposer) all go through `client.beta.messages.stream(...)` and
# `get_final_message()`: the helper assembles the message, so streaming changes nothing about what
# is read, and a long thinking turn is never at risk of the SDK's non-streaming time limit. The
# beta namespace is used because the request opts into two beta features (the server-side refusal
# fallback and thinking-block binding controls); everything else in it is the GA Messages API.
from __future__ import annotations

import inspect
import logging
import time
from typing import Any

from meshpipeline.adapters.model_inference import providers
from meshpipeline.adapters.model_inference.call_kwargs import SamplingSpec
from meshpipeline.adapters.model_inference.protocols import _EmptyResponse, anthropic_normalize
from meshpipeline.adapters.model_inference.protocols.anthropic_normalize import AnthropicReply
from meshpipeline.adapters.model_inference.protocols.anthropic_request import build_request
from meshpipeline.adapters.model_inference.routing import Usage
from meshpipeline.contracts import live_reply
from meshpipeline.contracts.model_inference import (
    Conversation,
    ModelRoundResult,
    ParallelToolCalls,
    ReasoningSink,
    ToolChoice,
    ToolDefinition,
)
from meshpipeline.contracts.model_routing import RouteTarget

logger = logging.getLogger(__name__)

_HEARTBEAT_SECONDS = 15.0
#: Stream events that mean the model has started producing output (for time-to-first-token).
_CONTENT_EVENTS = ("text", "thinking", "input_json", "content_block_delta")


async def consume_anthropic_stream(stream: Any, *, label: str,
                                   on_reasoning: ReasoningSink = None) -> AnthropicReply:
    """Drain the SDK stream for liveness and the reasoning sink, then take the SDK's own assembled
    message. Nothing here reconstructs content: get_final_message() already did that."""
    t_start = time.monotonic()
    t_first: float | None = None
    t_beat = t_start
    n_events = 0
    reasoning: list[str] = []
    # LIVE OUTPUT (contracts/live_reply): only when the caller watches this call - the thinking summary, each tool's
    # input and the text so far, as the SDK has parsed them. Each attempt starts its watcher afresh.
    watched = live_reply.active()
    if watched:
        live_reply.started()
    tool_names: dict[int, str] = {}
    text_parts: list[str] = []
    async for event in stream:
        n_events += 1
        now = time.monotonic()
        kind = getattr(event, "type", None)
        if watched:
            _watch(event, kind, tool_names, text_parts)
        if t_first is None and kind in _CONTENT_EVENTS:
            t_first = now
            logger.info("consume_anthropic_stream[%s]: first output after %.1fs", label, now - t_start)
        if now - t_beat >= _HEARTBEAT_SECONDS:
            logger.info("consume_anthropic_stream[%s]: alive - %d events, %.0fs elapsed, "
                        "reasoning=%dch (still streaming)", label, n_events, now - t_start,
                        sum(len(p) for p in reasoning))
            t_beat = now
        if kind == "thinking":
            delta = getattr(event, "thinking", "") or ""
            if delta:
                reasoning.append(delta)
                if on_reasoning is not None:
                    try:
                        # Cumulative, like every other protocol's sink handshake (ReasoningSink is
                        # "the reasoning so far"); sinks come sync or async.
                        emitted = on_reasoning("".join(reasoning))
                        if inspect.isawaitable(emitted):
                            await emitted
                    except Exception:            # never let a trace failure break the stream
                        on_reasoning = None
        if watched and kind == "thinking" and reasoning:
            live_reply.thinking("".join(reasoning))
    message = await stream.get_final_message()
    logger.info("consume_anthropic_stream[%s]: done stop=%s events=%d elapsed=%.1fs",
                label, getattr(message, "stop_reason", None), n_events, time.monotonic() - t_start)
    return AnthropicReply(message=message,
                          ttft_s=(t_first - t_start) if t_first is not None else None,
                          reasoning_text="".join(reasoning))


def _watch(event: Any, kind: Any, tool_names: dict[int, str], text_parts: list[str]) -> None:
    """One stream event handed to the call's watcher: a tool's input so far (with the tool's name, from its block's
    start), or the plain text so far. Thinking goes from the loop above, with the reasoning it already keeps."""
    if kind == "content_block_start":
        block = getattr(event, "content_block", None)
        if getattr(block, "type", None) in ("tool_use", "server_tool_use"):
            tool_names[int(getattr(event, "index", 0) or 0)] = str(getattr(block, "name", "") or "")
    elif kind == "input_json":
        snap = getattr(event, "snapshot", None)
        if isinstance(snap, dict):
            # (the SDK's event carries no index: the newest tool block is the one streaming)
            name = tool_names[max(tool_names)] if tool_names else ""
            live_reply.tool_input(name, snap)
    elif kind == "text":
        delta = getattr(event, "text", "") or ""
        if delta:
            text_parts.append(delta)
            live_reply.text("".join(text_parts))


class AnthropicMessages:
    """The Anthropic Messages protocol - the only wire format `anthropic` speaks."""

    async def invoke(
        self, target: RouteTarget, conversation: Conversation, *,
        tools: list[ToolDefinition] | None, tool_choice: ToolChoice,
        spec: SamplingSpec, parallel_tool_calls: ParallelToolCalls,
        on_reasoning: ReasoningSink, label: str, trace: dict,
    ) -> tuple[Any, Usage]:
        request, forced, steer = build_request(
            target, conversation, tools=tools, tool_choice=tool_choice, spec=spec,
            parallel_tool_calls=parallel_tool_calls)
        # Resolved through the MODULE per attempt (see responses.py): the patch point the safety
        # tests use to prove no provider is dialled.
        await providers.ready(target)
        client = providers.client_for(target)
        # `trace` is not forwarded: langfuse's {session_id, user_id, name} are not Messages API
        # parameters and langfuse does not wrap the anthropic SDK. OpenTelemetry, which instruments
        # the HTTP layer, and the product's own inference telemetry (routing._emit) are unaffected.
        try:
            async with client.beta.messages.stream(**request) as stream:
                reply = await consume_anthropic_stream(stream, label=label,
                                                       on_reasoning=on_reasoning)
        except ValueError as exc:
            # The SDK's tool-input parser could not read the JSON at all (eagerly streamed input
            # is not validated by the server). It raised before the tool_use block completed, so
            # there is no call to answer: the turn is asked for again, within routing's budget.
            # API errors are not ValueError and propagate to classification untouched.
            raise _EmptyResponse(f"{label}: unparseable tool input from the model ({exc})") from exc
        reply.steer = steer
        anthropic_normalize.check_reply(reply, forced=forced, label=label)
        reply.unusable_tool_ids = anthropic_normalize.unusable_tool_inputs(reply.message, tools)
        if reply.unusable_tool_ids:
            logger.warning("%s: %d tool call(s) will not be run: %s", label,
                           len(reply.unusable_tool_ids), reply.unusable_tool_ids)
        usage = anthropic_normalize.usage_from(reply.message)
        usage.ttft_s = reply.ttft_s
        return reply, usage

    def normalize(self, response: Any, target: RouteTarget, attempts: int) -> ModelRoundResult:
        return anthropic_normalize.normalize(response, target, attempts)
