# Responsibility: Draw one of the engineer's pictures in a process of its own, for the chat's worker.
# Owns: the child of each picture (started, waited for, ended) and how many are drawn at once (the machine's CPUs).
# Boundaries: it knows nothing of what is drawn. A child that dies, or never ends, is an error of that one picture: the
#   tool that asked for it says so to Opus, and no other conversation notices.
# Collaborates with: engineer/drawing.py (set_runner), runtime/celery_worker.py (which sets it on the chat's worker).
from __future__ import annotations

import logging
import multiprocessing
import os
import pickle
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

#: no picture takes this long (the largest sheets take seconds): a child past it is ended
PICTURE_S = 300.0
_at_once = threading.BoundedSemaphore(max(1, os.cpu_count() or 1))


class PictureFailed(RuntimeError):
    """The picture's own process ended without it."""


def _context() -> Any:
    # (a server process forks each child: the worker's own threads are never forked, and a child starts in milliseconds)
    ctx = multiprocessing.get_context("forkserver")
    ctx.set_forkserver_preload(["meshpipeline.engineer.picture_set"])
    return ctx


def _child(conn: Any, fn: Callable[..., Any], args: tuple, kwargs: dict) -> None:
    try:
        conn.send((True, fn(*args, **kwargs)))
    except BaseException as exc:  # noqa: BLE001 - told to the caller
        conn.send((False, f"{type(exc).__name__}: {exc}"))
    finally:
        conn.close()


def in_child(fn: Callable[..., Any], args: tuple, kwargs: dict) -> Any:
    """fn(*args, **kwargs) run in a process of its own; PictureFailed when it raised, died or never ended."""
    ctx = _context()
    with _at_once:
        mine, theirs = ctx.Pipe(duplex=False)
        child = ctx.Process(target=_child, args=(theirs, fn, args, kwargs), daemon=True)
        try:
            child.start()
        except (pickle.PicklingError, TypeError, AttributeError):
            # (something in it cannot be handed to another process: drawn here, as before)
            logger.warning("engineer picture: drawn in the chat's own process", exc_info=True)
            return fn(*args, **kwargs)
        finally:
            theirs.close()
        try:
            if not mine.poll(PICTURE_S):
                raise PictureFailed(f"the picture was not drawn in {PICTURE_S:.0f} s")
            ok, got = mine.recv()
        except EOFError:
            child.join(5)
            raise PictureFailed(f"the picture's process ended (code {child.exitcode})") from None
        finally:
            mine.close()
            if child.is_alive():
                child.join(1)
            if child.is_alive():
                child.kill()
    if not ok:
        raise PictureFailed(str(got))
    return got


__all__ = ["PictureFailed", "in_child"]
