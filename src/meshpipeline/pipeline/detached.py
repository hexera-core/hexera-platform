# Responsibility: Run blocking work on a DAEMON thread as an awaitable of the running loop - the one alternative to asyncio.to_thread for work the run may abandon on a clock.
# Boundaries: no knowledge of what the work is; it does not time anything out itself (the caller's asyncio.wait_for does), and it never interrupts the work, which cannot be interrupted.
# Collaborates with: pipeline/simplify_inspect.py and pipeline/simplify_attempt.py (its callers), pipeline/repair_attempt.py (_detached, the same idea for a result-less upload).
"""WORK THE RUN MAY ABANDON, ON A DAEMON THREAD.

`asyncio.to_thread` runs on the loop's default executor, and `asyncio.run` waits for that executor's threads before it
returns - with no timeout, on Python 3.11. A kernel call abandoned on a clock (a STEP read, a Boolean, a meshing pass:
none has an interruption point) therefore went on holding the run's task after its result was committed, and with the
worker's one task at a time, the next customer's job waited behind it. On a daemon thread an abandoned call holds
neither the loop's shutdown nor the process's exit; it finishes or dies with the process, and nobody waits for it.

The caller's context variables go with the work, as `asyncio.to_thread` carries them.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import threading
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")


def on_daemon(fn: Callable[..., T], /, *args: Any, thread_name: str = "detached", **kwargs: Any) -> asyncio.Future[T]:
    """`fn(*args, **kwargs)` on a daemon thread, as a future of the running loop: its result, or its exception.
    Await it under `asyncio.wait_for` for a clock; on expiry or cancel the thread runs on, held by nothing."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[T] = loop.create_future()
    call = functools.partial(contextvars.copy_context().run, fn, *args, **kwargs)

    def settle(result: Any, error: BaseException | None) -> None:
        if done.done():
            return        # abandoned: cancelled by the caller's clock or the run's cancel
        if error is None:
            done.set_result(result)
        else:
            done.set_exception(error)

    def run() -> None:
        result: Any = None
        error: BaseException | None = None
        try:
            result = call()
        except BaseException as exc:  # noqa: BLE001 - handed back to the awaiting loop
            error = exc
        try:
            loop.call_soon_threadsafe(settle, result, error)
        except RuntimeError:
            pass  # the loop has closed: nobody is waiting any more

    threading.Thread(target=run, name=thread_name, daemon=True).start()
    return done
