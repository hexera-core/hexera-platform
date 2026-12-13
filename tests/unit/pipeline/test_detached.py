"""pipeline/detached.on_daemon: blocking work the run may abandon, held by nothing once abandoned."""
from __future__ import annotations

import asyncio
import contextvars
import threading
import time

import pytest

from meshpipeline.pipeline.detached import on_daemon

_JOB: contextvars.ContextVar[str] = contextvars.ContextVar("job", default="")


def test_the_result_and_the_callers_context_come_back():
    async def main():
        _JOB.set("job-7")
        return await on_daemon(lambda a, b=0: (a + b, _JOB.get(), threading.current_thread().daemon), 2, b=3)
    assert asyncio.run(main()) == (5, "job-7", True)


def test_an_exception_in_the_work_is_raised_to_the_caller():
    def fails():
        raise ValueError("bad geometry")

    async def main():
        await on_daemon(fails)
    with pytest.raises(ValueError, match="bad geometry"):
        asyncio.run(main())


def test_work_abandoned_on_the_clock_does_not_hold_the_run():
    # asyncio.to_thread's thread would hold asyncio.run until it ended: this one is let go
    release = threading.Event()

    async def main():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(on_daemon(release.wait, 30, thread_name="abandoned"), timeout=0.05)
    t0 = time.monotonic()
    asyncio.run(main())
    assert time.monotonic() - t0 < 5.0
    assert any(t.name == "abandoned" and t.daemon for t in threading.enumerate())
    release.set()
