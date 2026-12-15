# Responsibility: The queue of the CFD simplification shadow: its start, handed off after a run's terminal commit, and each look at its check while it runs - bound at composition to the task queue, so the application never imports it.
# Boundaries: an interface and its binding only; what a start or a look does is application/cfd_simplify_shadow's.
# Collaborates with: application/post_terminal.py and application/cfd_simplify_shadow.py (its callers), runtime/composition.py (binds it to Celery: adapters/pipeline_execution/celery.py).
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

Enqueuer = Callable[..., Any]
"""enqueue_start(facts=...) and enqueue_watch(job_id=..., handle=..., plan=..., countdown=seconds)."""

_start: Enqueuer | None = None
_watch: Enqueuer | None = None


def set_enqueuers(*, start: Enqueuer | None, watch: Enqueuer | None) -> None:
    global _start, _watch
    _start, _watch = start, watch


def _queued(enqueuer: Enqueuer | None, what: str, **kwargs: Any) -> bool:
    if enqueuer is None:
        return False
    try:
        enqueuer(**kwargs)
    except Exception as exc:  # noqa: BLE001 - a shadow not queued is a shadow not run, never a run's failure
        logger.warning("cfd simplify shadow: its %s was not queued (%s) - job_id=%s", what, type(exc).__name__,
                       kwargs.get("job_id") or (kwargs.get("facts") or {}).get("job_id"))
        return False
    return True


def enqueue_start(*, facts: dict) -> bool:
    """Queue the shadow's start. False when nothing is configured to, or the queue refused it; never raises."""
    return _queued(_start, "start", facts=facts)


def enqueue_watch(*, job_id: str, handle: dict, plan: dict, countdown: int) -> bool:
    """Queue the next look at a running check. False when it could not be; never raises."""
    return _queued(_watch, "watch", job_id=job_id, handle=handle, plan=plan, countdown=countdown)


__all__ = ["Enqueuer", "enqueue_start", "enqueue_watch", "set_enqueuers"]
