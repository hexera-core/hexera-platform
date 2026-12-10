# Responsibility: Read an Anthropic Messages reply: its stop reason, usage, text, tool calls and the
# verbatim copy later turns replay, and turn it into the one result type every role shares.
# Owns: the stop_reason vocabulary (checked BEFORE content is read), usage normalisation (cache
# reads and writes, fallback iterations), tool-input validation and the fallback-boundary rule.
# Boundaries: reading only; no network call, no request building, no retry decision - the checks
# raise the seam's exceptions and routing.execute decides what happens next.
# Collaborates with: anthropic.py (calls check_reply inside the attempt, normalize after it) and
# anthropic_request.py (REPLAY_PROTOCOL, and the steer it recorded).
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from meshpipeline.adapters.model_inference.protocols import _EmptyResponse, _PolicyRefusal
from meshpipeline.adapters.model_inference.protocols.anthropic_request import REPLAY_PROTOCOL
from meshpipeline.adapters.model_inference.routing import Usage
from meshpipeline.contracts.model_inference import (
    ModelRoundResult,
    ProviderAttemptInfo,
    ToolCallRequest,
    ToolDefinition,
)
from meshpipeline.contracts.model_routing import RouteTarget

_MISSING = object()

#: Prefix of the arguments a tool call is given when its input must not be run (truncated by
#: max_tokens, or failing the schema's required keys). Not JSON on purpose: the product's executor
#: (agents/loop/tool_execution.parse_arguments) reads non-JSON as MALFORMED and never runs it, and
#: the model is told so in the tool result - the same path a chat model's broken JSON takes.
INVALID_ARGS_PREFIX = "<unusable tool input"


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """Read a field from an SDK model (attribute) or a plain dict (tests, recorded fixtures)."""
    value = getattr(obj, key, _MISSING)
    if value is not _MISSING:
        return value
    try:
        return obj[key]
    except (KeyError, TypeError, IndexError):
        return default


def _as_dict(block: Any) -> dict:
    """A content block as the plain dict the API accepts back. SDK blocks dump by alias
    (`from`, not `from_`) and drop unset optionals, so the replayed block is the block received."""
    if isinstance(block, dict):
        return dict(block)
    dump = getattr(block, "model_dump", None)
    if dump is not None:
        return dump(by_alias=True, exclude_none=True, mode="json")
    raise TypeError(f"cannot replay content block of type {type(block).__name__}")


@dataclass
class AnthropicReply:
    """What one anthropic attempt hands routing: the final message plus what the attempt learnt
    on the way (the steer it sent, when the first token came, which tool inputs are unusable)."""

    message: Any
    steer: str = ""
    ttft_s: float | None = None
    reasoning_text: str = ""
    unusable_tool_ids: dict[str, str] = field(default_factory=dict)


# ------------------------------------------------------------------------------------ usage -----
def _iteration_totals(usage: Any) -> tuple[int, int, int, int, int] | None:
    iterations = _get(usage, "iterations", None)
    if not iterations:
        return None
    fresh = cached = writes = writes_5m = out = 0
    for it in iterations:
        fresh += int(_get(it, "input_tokens", 0) or 0)
        cached += int(_get(it, "cache_read_input_tokens", 0) or 0)
        w = int(_get(it, "cache_creation_input_tokens", 0) or 0)
        writes += w
        writes_5m += _five_minute_writes(it, w)
        out += int(_get(it, "output_tokens", 0) or 0)
    return fresh, cached, writes, writes_5m, out


def _five_minute_writes(usage: Any, total_writes: int) -> int:
    detail = _get(usage, "cache_creation", None)
    if detail is None:
        # Every breakpoint this protocol sets is the default 5-minute TTL.
        return total_writes
    return int(_get(detail, "ephemeral_5m_input_tokens", 0) or 0)


def usage_from(message: Any) -> Usage:
    """Usage in the product's convention. Anthropic's `input_tokens` EXCLUDES cache reads and cache
    writes; the product's Usage.input_tokens INCLUDES both (pricing.estimate_cost subtracts them
    back out), so the three are summed here. Cache writes at the 5-minute TTL go in the short-TTL
    slot, which _CACHE_WRITE_PRICES prices at the 5-minute rate.

    When a server-side fallback ran, top-level usage covers only the attempt that served the reply;
    `usage.iterations` lists every attempt, the declined one included. Those are summed instead -
    the conservative reading for a spending cap. (All of it is priced at the requested model's
    rate: the fallback model's own rate is not known here.)"""
    raw = _get(message, "usage", None)
    if raw is None:
        return Usage()
    totals = _iteration_totals(raw)
    if totals is None:
        fresh = int(_get(raw, "input_tokens", 0) or 0)
        cached = int(_get(raw, "cache_read_input_tokens", 0) or 0)
        writes = int(_get(raw, "cache_creation_input_tokens", 0) or 0)
        writes_5m = _five_minute_writes(raw, writes)
        out = int(_get(raw, "output_tokens", 0) or 0)
    else:
        fresh, cached, writes, writes_5m, out = totals
    return Usage(input_tokens=fresh + cached + writes, cached_input_tokens=cached,
                 output_tokens=out, cache_write_tokens=writes,
                 cache_write_30m_tokens=min(writes_5m, writes))


def served_by_fallback(message: Any) -> bool:
    usage = _get(message, "usage", None)
    return any(_get(it, "type", None) == "fallback_message"
               for it in (_get(usage, "iterations", None) or []))


# ---------------------------------------------------------------------------------- content -----
def _blocks(message: Any) -> list:
    return list(_get(message, "content", None) or [])


def _after_last_fallback(blocks: list) -> list:
    """The blocks the SERVING model produced. A fallback block marks where a declining model's
    output gives way to the next model's; what precedes the last one is a declined attempt."""
    last = -1
    for i, b in enumerate(blocks):
        if _get(b, "type", None) == "fallback":
            last = i
    return blocks[last + 1:]


def replay_content(message: Any) -> list[dict]:
    """The assistant content to send back on the next turn. Unchanged, except for the documented
    fallback rule: thinking, redacted_thinking and tool_use blocks BEFORE the final fallback block
    are omitted (they belong to a model that declined), the fallback block itself stays put."""
    blocks = [_as_dict(b) for b in _blocks(message)]
    last = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    if last < 0:
        return blocks
    head = [b for b in blocks[:last]
            if b.get("type") not in ("thinking", "redacted_thinking", "tool_use")]
    return head + blocks[last:]


def _required_keys(tools: list[ToolDefinition] | None) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for tool in tools or []:
        fn = tool.get("function") or {}
        req = (fn.get("parameters") or {}).get("required") or ()
        out[fn.get("name") or ""] = tuple(str(k) for k in req)
    return out


def unusable_tool_inputs(message: Any, tools: list[ToolDefinition] | None) -> dict[str, str]:
    """{tool_use id: why} for every call whose input must not be run. Eagerly streamed inputs are
    not validated by the server and the SDK's parser is tolerant, so: a call cut off by max_tokens
    is unusable whatever it parsed to, and every other call must be an object holding its schema's
    required keys."""
    required = _required_keys(tools)
    serving = _after_last_fallback(_blocks(message))
    uses = [b for b in serving if _get(b, "type", None) == "tool_use"]
    bad: dict[str, str] = {}
    truncated = _get(message, "stop_reason", None) == "max_tokens"
    for i, b in enumerate(uses):
        tid = str(_get(b, "id", "") or "")
        args = _get(b, "input", None)
        if truncated and i == len(uses) - 1:
            bad[tid] = "cut off by the output limit"
        elif not isinstance(args, dict):
            bad[tid] = "not a JSON object"
        else:
            missing = [k for k in required.get(str(_get(b, "name", "")), ()) if k not in args]
            if missing:
                bad[tid] = f"missing required field(s) {', '.join(missing)}"
    return bad


# ------------------------------------------------------------------------------- stop reason ----
def check_reply(reply: AnthropicReply, *, forced: str | None, label: str) -> None:
    """Check stop_reason BEFORE anything reads content, raising what routing must see:
    refusal -> _PolicyRefusal (terminal), nothing usable -> _EmptyResponse (asked again), a forced
    tool that was not called -> _EmptyResponse (the steer did not hold; asked again)."""
    message = reply.message
    stop = _get(message, "stop_reason", None)
    if stop == "refusal":
        details = _get(message, "stop_details", None)
        category = _get(details, "category", None) if details is not None else None
        raise _PolicyRefusal(f"{label}: Claude declined the request "
                             f"(category={category or 'unspecified'}"
                             f"{', after the server-side fallback' if served_by_fallback(message) else ''})")
    serving = _after_last_fallback(_blocks(message))
    if stop == "pause_turn":
        # Only server tools pause a turn and this protocol sends none; a pause here has nothing
        # this product can resume, so the turn is asked for again.
        raise _EmptyResponse(f"{label}: turn paused (pause_turn) with no server tool to resume")
    has_text = any(_get(b, "type", None) == "text" and (_get(b, "text", "") or "") for b in serving)
    tool_uses = [b for b in serving if _get(b, "type", None) == "tool_use"]
    if not has_text and not tool_uses:
        if stop == "max_tokens" and _get(message, "usage", None) is not None:
            # Thinking used the whole budget: a truncation, already paid for. Returned as
            # finish_reason "length" (like the Responses path's reasoning-only incomplete reply)
            # so the builder's truncation recovery sees it, rather than retried blindly.
            return
        raise _EmptyResponse(f"{label}: no text and no tool call (stop_reason={stop})")
    if forced and stop != "max_tokens":
        names = {str(_get(b, "name", "") or "") for b in tool_uses}
        if not names or (forced != "*" and forced not in names):
            raise _EmptyResponse(f"{label}: the forced tool {forced!r} was not called "
                                 f"(called: {sorted(names) or 'none'})")


_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls",
           "max_tokens": "length", "model_context_window_exceeded": "length"}


def normalize(reply: AnthropicReply, target: RouteTarget, attempts: int) -> ModelRoundResult:
    message = reply.message
    serving = _after_last_fallback(_blocks(message))
    text = "".join(str(_get(b, "text", "") or "") for b in serving if _get(b, "type", None) == "text")
    calls: list[ToolCallRequest] = []
    for b in serving:
        if _get(b, "type", None) != "tool_use":
            continue
        tid = str(_get(b, "id", "") or "")
        args = _get(b, "input", None)
        why = reply.unusable_tool_ids.get(tid)
        if why is not None:
            arguments = f"{INVALID_ARGS_PREFIX}: {why}> {json.dumps(args, default=str)[:2000]}"
        else:
            arguments = json.dumps(args if args is not None else {}, ensure_ascii=False)
        calls.append(ToolCallRequest(id=tid, name=str(_get(b, "name", "") or ""), arguments=arguments))
    stop = str(_get(message, "stop_reason", "") or "")
    finish = _FINISH.get(stop, stop)
    if finish == "stop" and calls:
        finish = "tool_calls"
    usage = usage_from(message)
    replay = {"protocol": REPLAY_PROTOCOL, "model": str(_get(message, "model", "") or target.model),
              "content": replay_content(message)}
    if reply.steer:
        replay["steer"] = reply.steer
    return ModelRoundResult(
        tool_calls=tuple(calls),
        assistant_text=text,
        reasoning_text=reply.reasoning_text,
        reasoning_tokens=0,          # not reported separately by this API; 0 = not reported
        finish_reason=finish,
        input_tokens=usage.input_tokens,
        cached_input_tokens=usage.cached_input_tokens,
        output_tokens=usage.output_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        cache_write_30m_tokens=usage.cache_write_30m_tokens,
        provider=ProviderAttemptInfo(attempts=attempts, provider=target.provider, model=target.model),
        provider_replay=replay,
    )
