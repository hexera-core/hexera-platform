# Responsibility: How the engineer and the checker reach a model: the product's router (contracts/model_inference), or recorded replies for tests.
# Boundaries: a port takes the conversation and the tools and returns one normalized round; nothing else.
# Collaborates with: contracts/model_inference.py, engineer/session.py, engineer/checker.py, tests/unit/engineer/*.
from __future__ import annotations

import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest

ModelPort = Callable[..., Awaitable[ModelRoundResult]]
logger = logging.getLogger(__name__)


def router_engineer(job_id: str = "", user_id: str = "") -> ModelPort:
    """The engineer's own route when the installed router has one, else the planner's (tools and pictures).
    `effort`: this round's thinking depth ("" = the route's own)."""
    from meshpipeline.contracts import model_inference as llm

    async def call(messages: list[dict[str, Any]], tools: list[dict[str, Any]], effort: str = "") -> ModelRoundResult:
        own = getattr(llm, "call_mesh_engineer", None)
        if own is not None:
            return await own(messages, tools, job_id=job_id, user_id=user_id)
        return await llm.call_planner_model(messages, tools=tools, job_id=job_id, user_id=user_id,
                                            **({"effort": effort} if effort else {}))

    return call


def takes_effort(port: Any) -> bool:
    """Whether a port takes a per-call effort (the router's does; a recorded one may not)."""
    try:
        return "effort" in inspect.signature(port).parameters
    except (TypeError, ValueError):
        return False


#: THE TIMING LINES IN THE RECORD (live run 2, 15 Dec: the worker's log never reaches Cloud Logging): one JSON line per
#: model call and per build in the engineer's folder, kept in the record and beside it in the store
#: (engineer/record.save: sessions/<session>/engineer/timings.jsonl) - read without a shell on the worker
TIMINGS = "timings.jsonl"


def keep_row(row: dict[str, Any], log_to: Path | None) -> None:
    """One timing line added to the folder's timings file (`log_to`); never a reason to fail the work."""
    if log_to is None:
        return
    try:
        log_to.parent.mkdir(parents=True, exist_ok=True)
        with open(log_to, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": round(time.time(), 3), **row}, sort_keys=True, default=str) + "\n")
    except OSError:
        logger.info("engineer: a timing line was not kept", exc_info=True)


def log_call(role: str, *, effort: str, rounds: int, reply: ModelRoundResult | None, seconds: float,
             job_id: str = "", log_to: Path | None = None) -> dict[str, Any]:
    """WHERE THE TIME GOES (Areen, 15 Dec): one structured line per model call - who asked, how hard it thought,
    which round of the turn, the tokens in (and how many were read from or written to the prompt cache), the tokens
    out and the seconds. No prompt text. Logged, and kept in `log_to` (TIMINGS). Returns the fields."""
    row = {"role": role, "effort": effort, "round": int(rounds), "seconds": round(float(seconds), 2),
           "input_tokens": int(getattr(reply, "input_tokens", 0) or 0),
           "cache_read_tokens": int(getattr(reply, "cached_input_tokens", 0) or 0),
           "cache_write_tokens": int(getattr(reply, "cache_write_tokens", 0) or 0),
           "output_tokens": int(getattr(reply, "output_tokens", 0) or 0),
           # (more than one: the seconds hold a failed try and the wait before the next - 18 Dec, 15 s of a first call)
           "attempts": int(getattr(getattr(reply, "provider", None), "attempts", 0) or 0),
           "ok": bool(reply is not None and getattr(reply, "ok", False)), "job_id": str(job_id or "")}
    logger.info("engineer_model_call %s", json.dumps(row, sort_keys=True))
    keep_row(row, log_to)
    return row


def timed_checker(port: ModelPort, *, effort: str = "", job_id: str = "", log_to: Path | None = None) -> ModelPort:
    """The checker's port with its one log line per call (it always runs at its route's own effort)."""
    rounds = {"n": 0}

    async def call(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelRoundResult:
        rounds["n"] += 1
        t0 = time.monotonic()
        reply = None
        try:
            reply = await port(messages, tools)
            return reply
        finally:
            log_call("checker", effort=effort, rounds=rounds["n"], reply=reply, seconds=time.monotonic() - t0,
                     job_id=job_id, log_to=log_to)

    return call


def router_checker(job_id: str = "", user_id: str = "") -> ModelPort:
    """The checker's own route when the router has one, else the visual reviewer's - a different call from the
    engineer's, so the mesh is never graded by the model that built it."""
    from meshpipeline.contracts import model_inference as llm

    async def call(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelRoundResult:
        own = getattr(llm, "call_mesh_checker", None)
        if own is not None:
            return await own(messages, tools, job_id=job_id, user_id=user_id)
        return await llm.call_reviewer_with_tools(messages, tools, job_id=job_id, user_id=user_id)

    return call


def reply(*calls: tuple[str, dict[str, Any]], text: str = "") -> ModelRoundResult:
    """A model round made by hand (recorded replies)."""
    return ModelRoundResult(
        tool_calls=tuple(ToolCallRequest(id=f"call_{i}_{name}", name=name, arguments=json.dumps(args))
                         for i, (name, args) in enumerate(calls)),
        assistant_text=text)


class Recorded:
    """Plays back recorded model replies in order. An entry is a ModelRoundResult, or a function of the
    conversation so far that returns one (for replies that use numbers the tools returned). Every request is kept
    for the test to read."""

    def __init__(self, replies: list[Any], *, when_empty: ModelRoundResult | None = None):
        self.replies = list(replies)
        self.requests: list[tuple[list[dict[str, Any]], list[str]]] = []
        #: the effort each request was asked at ("" = the route's own), in order
        self.efforts: list[str] = []
        #: each request's whole conversation as the provider would get it, serialized (the prefix tests read it)
        self.sent: list[str] = []
        self.when_empty = when_empty

    async def __call__(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                       effort: str = "") -> ModelRoundResult:
        self.requests.append(([dict(m) for m in messages], [t["function"]["name"] for t in tools]))
        self.efforts.append(effort)
        self.sent.append(json.dumps({"tools": tools, "messages": messages}, sort_keys=True, default=str))
        if not self.replies:
            if self.when_empty is not None:
                return self.when_empty
            return ModelRoundResult(failure_marker="no more recorded replies")
        nxt = self.replies.pop(0)
        return nxt(messages) if callable(nxt) else nxt


def last_tool_result(messages: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """The newest result of a tool in the conversation, parsed (recorded replies read numbers from it)."""
    for m in reversed(messages):
        if m.get("role") == "tool" and m.get("name") == name:
            try:
                return json.loads(m.get("content") or "{}")
            except json.JSONDecodeError:
                return {}
    return {}
