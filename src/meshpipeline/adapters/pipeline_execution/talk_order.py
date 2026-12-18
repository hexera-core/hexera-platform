# Responsibility: Keep one conversation's chat turns in the order its messages were sent, on whichever workers take them.
# Owns: the conversation's line in Redis (one list a session: the keys of its turns not ended yet).
# Boundaries: an adapter (it talks to Redis). It orders turns of ONE conversation and nothing else: no other chat is ever
#   waited on, and a Redis that cannot answer never holds a message back.
# Collaborates with: runtime/composition._enqueue_engineer_talk (join), adapters/pipeline_execution/celery.engineer_talk
#   (in_order), geometry_running.py (the running mark that says an earlier turn is alive).
"""TURNS OF ONE CONVERSATION, ONE AFTER THE OTHER (18 Dec). A worker runs a hundred turns at once, so two messages of
one chat would be answered side by side from the same record, and the later save would lose the other's words. A message
takes its place when it is queued; its turn begins when every earlier one has ended, or is gone: the queue hands turns out
in the order they came, so an earlier one that shows no running mark (refreshed while it runs) for GONE_S after a later
one was taken was lost with its worker."""
from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable, Iterator
from typing import Any

from meshpipeline.adapters.pipeline_execution.geometry_running import (
    RUNNING_TALK_KEY_TEMPLATE,
    _default_client,
    _prefix,
    running_key,
)

logger = logging.getLogger(__name__)

LINE_KEY_TEMPLATE = "chat:turns:{session_id}"
LINE_TTL_S = 3600
POLL_S = 0.2
#: an earlier turn with no running mark for this long is gone
GONE_S = 10.0


def talk_task_id(session_id: str, key: str) -> str:
    """The celery id of message `key`'s turn: one task per message, so the same one queued twice runs once."""
    return f"engineer-talk-{session_id}-{key}"


def _line(session_id: str) -> str:
    return _prefix() + LINE_KEY_TEMPLATE.format(session_id=session_id)


def _text(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


def join(session_id: str, key: str, *, client_factory: Callable[[], Any] | None = None) -> None:
    """Message `key`'s place at the end of its conversation's line. Never raises."""
    try:
        client = (client_factory or _default_client)()
        client.rpush(_line(session_id), key)
        client.expire(_line(session_id), LINE_TTL_S)
    except Exception as exc:  # noqa: BLE001 - the turn then runs when a worker takes it
        logger.info("chat order: no place taken (%s) - session=%s", type(exc).__name__, session_id)


def _wait_for_earlier(client: Any, session_id: str, key: str) -> None:
    line = _line(session_id)
    seen: dict[str, float] = {}        # (an earlier turn: when it last showed it is going)
    while True:
        keys = [_text(k) for k in client.lrange(line, 0, -1)]
        earlier = keys[:keys.index(key)] if key in keys else []
        now = time.monotonic()
        for other in earlier:
            mark = running_key(_prefix(), talk_task_id(session_id, other), RUNNING_TALK_KEY_TEMPLATE)
            if client.exists(mark):
                seen[other] = now
            elif now - seen.setdefault(other, now) >= GONE_S:
                client.lrem(line, 0, other)
        if not earlier:
            return
        time.sleep(POLL_S)


@contextlib.contextmanager
def in_order(session_id: str, key: str, *, client_factory: Callable[[], Any] | None = None) -> Iterator[float]:
    """Run the block once this conversation's earlier messages have been answered (how many seconds that took), then
    leave the line."""
    client, since = None, time.monotonic()
    try:
        client = (client_factory or _default_client)()
        _wait_for_earlier(client, session_id, key)
    except Exception as exc:  # noqa: BLE001 - never held back by Redis
        logger.info("chat order: not kept (%s) - session=%s", type(exc).__name__, session_id)
    try:
        yield round(time.monotonic() - since, 2)
    finally:
        try:
            if client is not None:
                client.lrem(_line(session_id), 0, key)
        except Exception:  # noqa: BLE001 - it is gone for the others after GONE_S
            logger.info("chat order: a turn did not leave the line - session=%s", session_id)


__all__ = ["GONE_S", "LINE_KEY_TEMPLATE", "in_order", "join", "talk_task_id"]
