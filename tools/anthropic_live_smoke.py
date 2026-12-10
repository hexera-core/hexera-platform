# Responsibility: Live smoke of the anthropic protocol: each role's real request shape once against
# the Claude API (text, a tool round trip, an image), printing only PASS/FAIL and token counts.
# Boundaries: a manual operator check, never run by the test suite; it reads ANTHROPIC_API_KEY from
# the environment (never prints it) and prints no model output, so a log of it is safe to share.
# Usage: ANTHROPIC_API_KEY must be exported; then, from the repo root,
#   PYTHONPATH=src python tools/anthropic_live_smoke.py [role ...]
# (roles default to all five: builder planner visual_reviewer intake summarizer)
from __future__ import annotations

import asyncio
import os
import struct
import sys
import zlib

from meshpipeline.adapters.model_inference import call_kwargs as ck
from meshpipeline.adapters.model_inference.protocols.anthropic import AnthropicMessages
from meshpipeline.adapters.model_inference.router import _classify
from meshpipeline.contracts.model_inference import assistant_turn, tool_result_turn
from meshpipeline.contracts.model_routing import RouteTarget

MODEL = os.environ.get("ANTHROPIC_SMOKE_MODEL", "claude-opus-5-5")
ROLES = ("builder", "planner", "visual_reviewer", "intake", "summarizer")

TOOL = {"type": "function", "function": {
    "name": "record_number", "description": "Record one integer the user asked you to record.",
    "parameters": {"type": "object", "properties": {"value": {"type": "integer"}},
                   "required": ["value"], "additionalProperties": False}}}


def _red_png(size: int = 32) -> str:
    """A solid red PNG, base64, built with the standard library."""
    import base64
    row = b"\x00" + b"\xff\x00\x00" * size
    raw = zlib.compress(row * size)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", raw) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode("ascii")


async def _call(role: str, convo, **kw):
    target = RouteTarget(provider="anthropic", model=MODEL, account="default", circuit_group=role)
    proto = AnthropicMessages()
    reply, _usage = await proto.invoke(target, convo, tools=kw.get("tools"),
                                       tool_choice=kw.get("tool_choice", "auto"),
                                       spec=ck.spec_for(role), parallel_tool_calls=None,
                                       on_reasoning=None, label=f"smoke:{role}", trace={})
    return proto.normalize(reply, target, 1)


def _report(role: str, check: str, ok: bool, result=None, err: BaseException | None = None) -> bool:
    if result is not None:
        tokens = (f"in={result.input_tokens} cached={result.cached_input_tokens} "
                  f"write={result.cache_write_tokens} out={result.output_tokens} "
                  f"finish={result.finish_reason}")
    else:
        tokens = ""
    why = f" ({type(err).__name__}: {_classify(err).value})" if err is not None else ""
    print(f"{role:<16} {check:<6} {'PASS' if ok else 'FAIL'} {tokens}{why}", flush=True)
    return ok


async def _role(role: str) -> bool:
    system = {"role": "system", "content": "You are a terse test assistant."}
    passed = True
    # text
    try:
        r = await _call(role, [system, {"role": "user", "content": "Reply with the single word: ready"}])
        passed &= _report(role, "text", bool(r.assistant_text.strip()) and not r.tool_calls, r)
    except Exception as exc:  # noqa: BLE001
        passed &= _report(role, "text", False, err=exc)
    # tool round trip: a forced call, then the result back, then a text answer
    try:
        convo = [system, {"role": "user", "content": "Record the number 42."}]
        r1 = await _call(role, convo, tools=[TOOL],
                         tool_choice={"type": "function", "function": {"name": "record_number"}})
        ok = bool(r1.tool_calls) and r1.tool_calls[0].name == "record_number"
        if ok:
            convo += [assistant_turn(r1), tool_result_turn(r1.tool_calls[0], "recorded"),
                      {"role": "user", "content": "Say done."}]
            r2 = await _call(role, convo, tools=[TOOL])
            ok = bool(r2.assistant_text.strip())
            r1 = r2
        passed &= _report(role, "tool", ok, r1)
    except Exception as exc:  # noqa: BLE001
        passed &= _report(role, "tool", False, err=exc)
    # image
    try:
        r = await _call(role, [system, {"role": "user", "content": [
            {"type": "text", "text": "What single colour fills this image? One word."},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_red_png()}"}}]}])
        passed &= _report(role, "image", "red" in r.assistant_text.lower(), r)
    except Exception as exc:  # noqa: BLE001
        passed &= _report(role, "image", False, err=exc)
    return passed


async def _main(roles) -> int:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set; nothing run.")
        return 2
    results = [await _role(r) for r in roles]
    print("ALL PASS" if all(results) else "SOME FAILED")
    return 0 if all(results) else 1


if __name__ == "__main__":
    wanted = tuple(sys.argv[1:]) or ROLES
    unknown = [r for r in wanted if r not in ROLES]
    if unknown:
        print(f"unknown role(s): {unknown}; roles: {list(ROLES)}")
        sys.exit(2)
    sys.exit(asyncio.run(_main(wanted)))
