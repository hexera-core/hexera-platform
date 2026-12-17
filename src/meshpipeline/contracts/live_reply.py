# Responsibility: Carry what a streaming model call is producing - its thinking summary so far, a tool's input so far, its text so far - to whoever asked to watch this call, as it arrives.
# Owns: the watcher slot (a context variable, so only the call made inside `watching` is watched) and the three hand-offs; a watcher that raises is dropped, never the call.
# Boundaries: no transport (the chat's push is engineer/live.py + contracts/chat_push.py), no provider types (adapters hand plain strings and dicts).
# Collaborates with: adapters/model_inference/protocols/anthropic.py (feeds it), engineer/session.py (watches its talk turns).
"""LIVE MODEL OUTPUT (Areen, 17 Dec: the chat should feel like Claude - the answer appears as it is written).

A caller that wants to see a model call's output while it streams wraps the call in `watching(watcher)`. The protocol
adapter, which already drains the provider's stream, hands each piece to the watcher in this context: the thinking
summary so far, a tool's input so far (the partial JSON as the SDK parsed it), the plain text so far. Nothing is
watched outside `watching`; a watcher that raises is dropped for the rest of the call and the call goes on.
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
from collections.abc import Iterator
from typing import Any, Protocol

logger = logging.getLogger(__name__)


class Watcher(Protocol):
    def started(self) -> None: ...

    def thinking(self, so_far: str) -> None: ...

    def tool_input(self, name: str, so_far: dict[str, Any]) -> None: ...

    def text(self, so_far: str) -> None: ...


_watcher: contextvars.ContextVar[Watcher | None] = contextvars.ContextVar("live_reply_watcher", default=None)


@contextlib.contextmanager
def watching(watcher: Watcher | None) -> Iterator[None]:
    """Watch the model calls made inside this block (and only those)."""
    token = _watcher.set(watcher)
    try:
        yield
    finally:
        _watcher.reset(token)


def _hand(method: str, *args: Any) -> None:
    w = _watcher.get()
    if w is None:
        return
    try:
        getattr(w, method)(*args)
    except Exception:  # noqa: BLE001 - a watcher never costs the call
        logger.info("live reply: watcher dropped", exc_info=True)
        _watcher.set(None)


def started() -> None:
    """An attempt of the call began streaming (a retried call starts again: the watcher starts afresh)."""
    _hand("started")


def thinking(so_far: str) -> None:
    _hand("thinking", str(so_far or ""))


def tool_input(name: str, so_far: Any) -> None:
    if isinstance(so_far, dict):
        _hand("tool_input", str(name or ""), so_far)


def text(so_far: str) -> None:
    _hand("text", str(so_far or ""))


def active() -> bool:
    return _watcher.get() is not None


__all__ = ["Watcher", "active", "started", "text", "thinking", "tool_input", "watching"]
