# Responsibility: Build the Anthropic Messages request for ONE attempt from the product's neutral
# conversation, tool list, tool choice and sampling spec.
# Owns: the translation of system/user/assistant/tool turns into Messages content blocks, images
# into base64 image blocks, tool definitions into Anthropic tools, the forced-tool steer, the
# effort/thinking/caching/fallback switches, and the replay of earlier Claude replies verbatim.
# Boundaries: builds a dict only; it makes no call and reads no response (anthropic_normalize.py
# reads what comes back, anthropic.py makes the call).
# Collaborates with: call_kwargs.SamplingSpec (the role's intent), settings/providers.py (the
# ANTHROPIC_* switches), contracts/model_inference (the neutral vocabulary and provider_replay).

# THE CLAUDE API RULES THIS MODULE ENCODES (claude-opus-5-5; each is a 400 or a silent wrong answer
# if broken):
#   - no temperature, top_p or top_k, ever; the vLLM extensions (min_p, presence_penalty) neither.
#     A role's sampler settings are dropped with a once-per-target warning, as on the Responses path.
#   - thinking cannot be disabled and has no token budget: it is sent as {"type": "adaptive"} and
#     depth is output_config.effort, set per role (the API default, medium, is never relied on).
#   - no forced tool_choice ("any"/"tool"): a forced tool becomes tool_choice auto plus a steer in
#     the prompt; anthropic.py checks the call happened and retries when it did not.
#   - no assistant prefill: a conversation must end on a user turn.
#   - Claude's own earlier replies (signed thinking blocks included) are sent back unchanged, and
#     everything the reply was produced from - system, tools, earlier messages - is rebuilt
#     byte-identically on every later turn, so the history the API sees only ever grows.
from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any

import meshpipeline.settings.providers as provcfg
from meshpipeline.adapters.model_inference.call_kwargs import SamplingSpec
from meshpipeline.contracts.model_inference import (
    EFFORT_MARK,
    Conversation,
    ParallelToolCalls,
    ToolChoice,
    ToolDefinition,
    is_effort_mark,
)
from meshpipeline.contracts.model_routing import RouteTarget

logger = logging.getLogger(__name__)

#: Marks a provider_replay this protocol wrote. Another protocol's replay (none exists today) is
#: never sent here as if it were Claude's.
REPLAY_PROTOCOL = "anthropic"

#: Server-side refusal fallback (ANTHROPIC_FALLBACKS=default).
FALLBACK_BETA = "server-side-fallback-2026-07-01"
#: Thinking-block binding controls: what the API does when a replayed thinking block no longer
#: matches the history before it. Sent so an edit somewhere in the product's history handling
#: degrades to "that block is dropped" instead of "every later call is a 400" - see THINKING below.
BINDING_BETA = "thinking-binding-controls-2026-08-01"
#: PER-MESSAGE EFFORT (live run 4, 16 Dec): a `role: "system"` message with empty content and `output_config.effort`,
#: right after a user turn, sets the effort from that reply on and keeps the prompt cache (a top-level effort change
#: rebuilds it). The models that take it, with thinking on; any other model is sent no mark.
PER_MESSAGE_EFFORT_BETA = "mid-conversation-output-config-2026-07-01"
PER_MESSAGE_EFFORT_MODELS = ("claude-fable-5-2", "claude-mythos-5-2", "claude-fable-5-1", "claude-mythos-5-1",
                             "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-haiku-5-5")
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

#: claude-opus-5-5's maximum output (thinking included). A role ceiling plus headroom is clamped here.
MAX_OUTPUT_TOKENS = 128_000

#: The sampler fields Claude refuses, as SamplingSpec names them.
_DROPPED_SAMPLING = ("temperature", "top_p", "top_k", "min_p", "presence_penalty")

#: JSON Schema keywords strict tool use does not accept (claude-api structured outputs, "Not
#: supported"). A tool whose schema uses any of them is sent without `strict`.
_STRICT_UNSUPPORTED = frozenset({
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "pattern", "minItems", "maxItems", "uniqueItems", "contains",
    "minContains", "maxContains", "minProperties", "maxProperties", "patternProperties",
    "propertyNames", "dependentRequired", "dependentSchemas", "if", "then", "else", "not",
    "unevaluatedProperties", "unevaluatedItems", "prefixItems", "oneOf",
})

_warned: set[tuple[str, str]] = set()

_DATA_URL = re.compile(r"^data:(?P<mime>[\w.+-]+/[\w.+-]+)?(?P<b64>;base64)?,(?P<data>.*)$", re.S)
_IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")


def _warn_dropped(target: RouteTarget, field: str) -> None:
    key = (target.label, field)
    if key in _warned:
        return
    _warned.add(key)
    logger.warning("anthropic route %s: dropping %s - Claude does not accept sampler settings; "
                   "this role's depth is its *_EFFORT setting instead", target.label, field)


def effort_for(spec: SamplingSpec) -> str:
    """The role's effort. A spec that states none falls back on the role's other intent: a role
    that asked for no thinking elsewhere (thinking_off) gets the least, every other role medium."""
    if spec.effort:
        return spec.effort
    return "low" if spec.thinking_off else "medium"


def max_tokens_for(spec: SamplingSpec) -> int:
    """Thinking counts against max_tokens and cannot be turned off, so a ceiling sized for the reply
    alone gets headroom - unless the caller reserved spend against that exact ceiling."""
    if spec.hard_max_tokens:
        return spec.max_tokens
    return min(MAX_OUTPUT_TOKENS, spec.max_tokens + max(0, provcfg.ANTHROPIC_THINKING_HEADROOM_TOKENS))


def thinking_config(spec: SamplingSpec | None = None) -> dict[str, Any]:
    # THINKING. Adaptive is the only form claude-opus-5-5 accepts; `display` decides whether its
    # text comes back. `drop_block` is the documented way to get ONE behaviour when a replayed
    # thinking block fails the conversation check: with the field unset the API "might or might
    # not" 400. The product's loops append, so the check should always pass; drop_block is the
    # guard for the history edits that are not append-only (a recovered/compacted builder history
    # carries no thinking at all, so it never trips this).
    # A role may ask for its own display (the mesh engineer's chat shows its thinking summary live).
    display = (spec.thinking_display if spec is not None and spec.thinking_display
               else provcfg.ANTHROPIC_THINKING_DISPLAY)
    return {"type": "adaptive", "display": display,
            "block_binding": {"prefix_mismatch_behavior": "drop_block"}}


# ---------------------------------------------------------------------------------- content -----
def _image_block(part: dict) -> dict | None:
    image = part.get("image_url") or {}
    url = image.get("url") if isinstance(image, dict) else image
    if not isinstance(url, str) or not url:
        return None
    m = _DATA_URL.match(url)
    if m:
        mime = (m.group("mime") or "").lower()
        data = m.group("data")
        if not m.group("b64"):
            # A percent-encoded data URL is legal but nobody sends images that way; encode it
            # rather than mislabel it.
            from urllib.parse import unquote_to_bytes
            data = base64.b64encode(unquote_to_bytes(data)).decode("ascii")
        if mime == "image/jpg":
            mime = "image/jpeg"
        if mime not in _IMAGE_TYPES:
            raise ValueError(f"anthropic: image media type {mime or '(none)'!r} is not one of "
                             f"{_IMAGE_TYPES}")
        # `detail` (an OpenAI resolution hint) has no Claude equivalent and is dropped.
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
    if url.startswith(("http://", "https://")):
        return {"type": "image", "source": {"type": "url", "url": url}}
    raise ValueError(f"anthropic: unsupported image URL scheme in {url[:40]!r}")


def _content_blocks(content: Any) -> list[dict]:
    """A neutral turn's content as Messages blocks. Empty text is dropped: the API rejects an
    empty text block."""
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks: list[dict] = []
    for part in content:
        if isinstance(part, str):
            if part:
                blocks.append({"type": "text", "text": part})
            continue
        kind = part.get("type")
        if kind == "text":
            text = part.get("text") or ""
            if text:
                blocks.append({"type": "text", "text": text})
        elif kind == "image_url":
            block = _image_block(part)
            if block is not None:
                blocks.append(block)
        elif kind == "image" and isinstance(part.get("source"), dict):
            blocks.append(dict(part))                    # already a Claude image block
        else:
            raise ValueError(f"anthropic: unsupported content part type {kind!r}")
    return blocks


def _text_of(content: Any) -> str:
    return "\n\n".join(b["text"] for b in _content_blocks(content) if b["type"] == "text")


def _tool_use_input(arguments: Any) -> dict:
    if isinstance(arguments, dict):
        return arguments
    try:
        parsed = json.loads(arguments or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _assistant_blocks(msg: dict) -> tuple[list[dict], str]:
    """The assistant turn's blocks and the steer the request that produced it carried ("" if
    none). A turn Claude produced is replayed VERBATIM from provider_replay; any other assistant
    turn (another provider's, a decision-cache replay) is rebuilt from its neutral fields."""
    replay = msg.get("provider_replay")
    if isinstance(replay, dict) and replay.get("protocol") == REPLAY_PROTOCOL:
        return [dict(b) for b in replay.get("content") or []], str(replay.get("steer") or "")
    blocks = _content_blocks(msg.get("content"))
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        blocks.append({"type": "tool_use", "id": call.get("id") or "",
                       "name": fn.get("name") or "", "input": _tool_use_input(fn.get("arguments"))})
    return blocks, ""


def _tool_result_block(msg: dict) -> dict:
    content = msg.get("content")
    if isinstance(content, list):
        blocks = _content_blocks(content)
        body: Any = blocks if blocks else ""
    else:
        body = "" if content is None else str(content)
    return {"type": "tool_result", "tool_use_id": msg.get("tool_call_id") or "", "content": body}


def _append(out: list[dict], role: str, blocks: list[dict]) -> None:
    # Consecutive same-role turns are MERGED: tool results answering one assistant turn must all
    # sit in the single user message that follows it, and a user note after them joins that
    # message (tool_result blocks first, then text - the order the API requires).
    if out and out[-1]["role"] == role and role in ("user", "assistant"):
        out[-1]["content"].extend(blocks)
    else:
        out.append({"role": role, "content": list(blocks)})


def _add_steer(out: list[dict], steer: str) -> None:
    """Append the steer as it was appended when the request carrying it was built: to the final
    user message if the list ends on one, else as a user message of its own. build_request and
    the replay of a later turn both call this with the list in the same state, so the bytes match."""
    if not steer:
        return
    if out and out[-1]["role"] == "user":
        out[-1]["content"].append({"type": "text", "text": steer})
    else:
        out.append({"role": "user", "content": [{"type": "text", "text": steer}]})


def takes_per_message_effort(model: str) -> bool:
    m = str(model or "").lower()
    return any(m == k or m.endswith("/" + k) or m.endswith("." + k) or m.startswith(k + "@") or m.startswith(k + "-v")
               for k in PER_MESSAGE_EFFORT_MODELS)


def build_messages(conversation: Conversation, *, per_message_effort: bool = False) -> tuple[list[dict], list[dict]]:
    """(system blocks, messages). Leading system turns form the top-level system prompt; a system
    turn later in the conversation stays where it is, as a mid-conversation system message, so the
    prefix before it is never rewritten. An effort mark becomes the per-message effort message where the model
    takes one (`per_message_effort`), and is left out otherwise."""
    system: list[dict] = []
    out: list[dict] = []
    for msg in conversation:
        role = msg.get("role")
        if role is None:
            raise ValueError(f"a conversation turn has no role: {sorted(msg)!r}")
        if is_effort_mark(msg):
            level = str(msg[EFFORT_MARK])
            if per_message_effort and out and level in EFFORT_LEVELS:
                out.append({"role": "system", "content": [], "output_config": {"effort": level}})
            continue
        if role == "system":
            text = _text_of(msg.get("content"))
            if not text:
                continue
            if not out:
                system.append({"type": "text", "text": text})
            else:
                out.append({"role": "system", "content": [{"type": "text", "text": text}]})
        elif role == "user":
            blocks = _content_blocks(msg.get("content"))
            if blocks:
                _append(out, "user", blocks)
        elif role == "tool":
            _append(out, "user", [_tool_result_block(msg)])
        elif role == "assistant":
            blocks, steer = _assistant_blocks(msg)
            _add_steer(out, steer)
            if blocks:
                _append(out, "assistant", blocks)
        else:
            raise ValueError(f"anthropic: unsupported conversation role {role!r}")
    return system, out


# ------------------------------------------------------------------------------------ tools -----
def strict_compatible(schema: Any) -> bool:
    """True when a tool's parameter schema meets strict tool use's rules: every object closes its
    properties (additionalProperties false) and no unsupported keyword appears anywhere."""
    def walk(node: Any, depth: int) -> bool:
        if depth > 32:
            return False
        if isinstance(node, list):
            return all(walk(n, depth + 1) for n in node)
        if not isinstance(node, dict):
            return True
        if _STRICT_UNSUPPORTED & node.keys():
            return False
        kind = node.get("type")
        is_object = kind == "object" or (isinstance(kind, list) and "object" in kind) or "properties" in node
        if is_object and node.get("additionalProperties", None) is not False:
            return False
        if "additionalProperties" in node and node["additionalProperties"] is not False:
            return False
        for key in ("properties", "$defs", "definitions"):
            sub = node.get(key)
            if isinstance(sub, dict) and not all(walk(v, depth + 1) for v in sub.values()):
                return False
        for key in ("items", "anyOf", "allOf"):
            if key in node and not walk(node[key], depth + 1):
                return False
        return True
    return isinstance(schema, dict) and walk(schema, 0)


def build_tools(tools: list[ToolDefinition] | None, *, stream: bool) -> list[dict]:
    """The tool definitions as Claude tools. A pure function of the definitions and whether the
    role streams - never of which tool is forced this round - so the tools array is identical on
    every round of a conversation (it is part of the prefix the thinking-block check and the
    prompt cache both compare)."""
    out: list[dict] = []
    for tool in tools or []:
        fn = tool.get("function") or {}
        schema = fn.get("parameters") or {"type": "object", "properties": {}}
        entry: dict[str, Any] = {"name": fn.get("name") or "", "input_schema": schema}
        if fn.get("description"):
            entry["description"] = fn["description"]
        if strict_compatible(schema):
            # Schema-valid arguments guaranteed by the API: the replacement for forced tool use.
            entry["strict"] = True
        elif stream:
            # Inputs stream as they are generated, unvalidated by the server; anthropic.py
            # validates them before they are handed on (the eager-input-streaming guidance).
            entry["eager_input_streaming"] = True
        out.append(entry)
    return out


def forced_tool(tool_choice: ToolChoice, tools: list[ToolDefinition] | None) -> str | None:
    """The tool the caller FORCED, or "*" for "any tool" (tool_choice "required"); None when the
    choice is the model's."""
    if not tools:
        return None
    if tool_choice == "required":
        return "*"
    if isinstance(tool_choice, dict):
        name = ((tool_choice.get("function") or {}).get("name")
                or tool_choice.get("name") or "")
        return name or "*"
    return None


def steer_text(forced: str) -> str:
    if forced == "*":
        return "Respond by calling one of the provided tools now."
    return f"Respond by calling the `{forced}` tool now."


def _tool_choice(tool_choice: ToolChoice, tools: list[ToolDefinition] | None,
                 parallel_tool_calls: ParallelToolCalls) -> dict | None:
    if not tools:
        return None
    if tool_choice == "none":
        return {"type": "none"}
    choice: dict[str, Any] = {"type": "auto"}
    if parallel_tool_calls is False:
        choice["disable_parallel_tool_use"] = True
    return choice


def _cache_control(spec: SamplingSpec) -> dict[str, Any]:
    """A breakpoint, kept as long as the role asks (SamplingSpec.cache_ttl): both breakpoints carry the same life, so a
    longer-lived entry never follows a shorter one in the prefix."""
    ttl = str(getattr(spec, "cache_ttl", "") or "")
    return {"type": "ephemeral", **({"ttl": ttl} if ttl else {})}


# ---------------------------------------------------------------------------------- request -----
def build_request(target: RouteTarget, conversation: Conversation, *,
                  tools: list[ToolDefinition] | None, tool_choice: ToolChoice,
                  spec: SamplingSpec, parallel_tool_calls: ParallelToolCalls,
                  ) -> tuple[dict[str, Any], str | None, str]:
    """(kwargs for client.beta.messages.stream, the forced tool or None, the steer sent or "")."""
    for field in _DROPPED_SAMPLING:
        if getattr(spec, field, None) is not None:
            _warn_dropped(target, field)

    marks = [str(m[EFFORT_MARK]) for m in conversation if is_effort_mark(m) and str(m[EFFORT_MARK]) in EFFORT_LEVELS]
    per_message = bool(marks) and takes_per_message_effort(target.model)
    system, messages = build_messages(conversation, per_message_effort=per_message)
    forced = forced_tool(tool_choice, tools)
    steer = steer_text(forced) if forced else ""
    # (an effort mark right after the user's turn is part of that turn: the request still ends on it)
    tail = [m for m in messages if not (m["role"] == "system" and m.get("output_config") and not m.get("content"))]
    if not steer and (not tail or tail[-1]["role"] != "user"):
        # No prefill on this model: the request must end on a user turn. A conversation ending
        # on an assistant (or system) turn is a caller asking for a continuation, so say exactly
        # that - recorded like a steer, so the next turn rebuilds this request's bytes.
        steer = "Continue."
    _add_steer(messages, steer)

    request: dict[str, Any] = {
        "model": target.model,
        "max_tokens": max_tokens_for(spec),
        "messages": messages,
        "thinking": thinking_config(spec),
        "output_config": {"effort": effort_for(spec)},
        # Automatic caching: one moving breakpoint on the conversation tail, so each agent turn
        # reads everything the previous turn wrote.
        "cache_control": _cache_control(spec),
        "betas": [BINDING_BETA],
    }
    if system:
        # An explicit breakpoint on the static prefix (tools render before system, so this one
        # caches both): the shared part keeps a read point whatever happens in `messages`.
        system[-1] = {**system[-1], "cache_control": _cache_control(spec)}
        request["system"] = system
    claude_tools = build_tools(tools, stream=spec.stream)
    if claude_tools:
        request["tools"] = claude_tools
    choice = _tool_choice(tool_choice, tools, parallel_tool_calls)
    if choice is not None:
        request["tool_choice"] = choice
    if per_message:
        # the effort lives in the conversation: the top-level value is the first mark's and never changes, so the
        # cached prefix holds; a per-call effort the router set is the same mark's level and is not sent twice
        request["output_config"] = {"effort": marks[0]}
        request["betas"].append(PER_MESSAGE_EFFORT_BETA)
    if provcfg.ANTHROPIC_FALLBACKS == "default":
        request["fallbacks"] = "default"
        request["betas"].append(FALLBACK_BETA)
    return request, forced, steer
