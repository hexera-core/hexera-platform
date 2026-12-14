# Responsibility: How the engineer and the checker reach a model: the product's router (contracts/model_inference), or recorded replies for tests.
# Boundaries: a port takes the conversation and the tools and returns one normalized round; nothing else.
# Collaborates with: contracts/model_inference.py, engineer/session.py, engineer/checker.py, tests/unit/engineer/*.
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest

ModelPort = Callable[[list[dict[str, Any]], list[dict[str, Any]]], Awaitable[ModelRoundResult]]


def router_engineer(job_id: str = "", user_id: str = "") -> ModelPort:
    """The engineer's own route when the installed router has one, else the planner's (tools and pictures)."""
    from meshpipeline.contracts import model_inference as llm

    async def call(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelRoundResult:
        own = getattr(llm, "call_mesh_engineer", None)
        if own is not None:
            return await own(messages, tools, job_id=job_id, user_id=user_id)
        return await llm.call_planner_model(messages, tools=tools, job_id=job_id, user_id=user_id)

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
        self.when_empty = when_empty

    async def __call__(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelRoundResult:
        self.requests.append(([dict(m) for m in messages], [t["function"]["name"] for t in tools]))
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
