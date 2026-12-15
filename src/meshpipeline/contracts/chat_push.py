# Responsibility: Push a chat reply's live state to the page the moment it changes: the AI mesh engineer's status line while it works ("Building mesh 2…") and the word that its checked reply is ready.
# Owns: the one payload shape ({key, status, doing}) and the port the runtime binds (set_chat_push); publishing never raises.
# Boundaries: no reply text travels here - the page fetches the checked reply from its route, so nothing unchecked is shown; no socket handling (api/v1/ws.py); no Redis (adapters/event_stream/redis.py binds it).
# Collaborates with: application/engineer_chat.py (publishes), api/v1/ws.py (the page's socket), runtime/composition.py (binds the Redis side).
"""THE CHAT'S PUSH (Areen, 15 Dec: a reply shows the moment it is ready, the 10 s poll only as the fallback).

A message to the AI mesh engineer is answered by a worker. While it works, each tool it runs is said as a short status
line in plain words from the tool itself (never a number not measured); once its reply has passed the number check,
the page is told it is ready and fetches it. Both go over this port when the runtime has bound one; with none bound,
publishing does nothing and the page's poll carries the same states.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any, Protocol

logger = logging.getLogger(__name__)

#: the states a payload may carry
THINKING, DONE, FAILED = "thinking", "done", "failed"


class ChatListener(Protocol):
    async def open(self) -> None: ...

    async def next(self, timeout: float) -> str | None: ...

    async def close(self) -> None: ...


_publish: Callable[[str, str], None] | None = None
_listen: Callable[[str], ChatListener] | None = None


def set_chat_push(publish: Callable[[str, str], None] | None, listen: Callable[[str], ChatListener] | None) -> None:
    global _publish, _listen
    _publish, _listen = publish, listen


def payload(key: str, status: str, doing: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"key": str(key), "status": status}
    if doing:
        out["doing"] = str(doing)[:120]
    return out


def publish(session_id: str, key: str, status: str, doing: str = "") -> None:
    """Tell a page watching this conversation what its reply is doing. Never raises: the poll is the fallback."""
    if _publish is None:
        return
    try:
        _publish(str(session_id), json.dumps(payload(key, status, doing)))
    except Exception:  # noqa: BLE001 - a push that fails is caught up by the page's poll
        logger.info("chat push: not sent - session=%s", session_id, exc_info=True)


def listener(session_id: str) -> ChatListener | None:
    """The page's side: this conversation's pushes, or None when the runtime bound no push (the page polls)."""
    return _listen(str(session_id)) if _listen is not None else None


__all__ = ["DONE", "FAILED", "THINKING", "ChatListener", "listener", "payload", "publish", "set_chat_push"]
