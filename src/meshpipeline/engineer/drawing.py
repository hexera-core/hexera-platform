# Responsibility: Where the engineer's pictures are drawn: here, or in a process of their own when the host says so.
# Owns: the one call every picture goes through (drawn) and the runner a host may set for it (set_runner).
# Boundaries: it draws nothing and starts no process itself. The chat's worker sets a runner (runtime/drawing_child), because it
#   holds a hundred conversations in one process; a mesh run's worker sets none and draws in place.
# Collaborates with: engineer/session.py, engineer/ws_tools/checks_compare.py (the callers), runtime/drawing_child.py.
from __future__ import annotations

from collections.abc import Callable
from typing import Any

#: runner(fn, args, kwargs) -> what fn(*args, **kwargs) returns
Runner = Callable[[Callable[..., Any], tuple, dict], Any]
_runner: Runner | None = None


def set_runner(runner: Runner | None) -> None:
    global _runner
    _runner = runner


def drawn(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """fn(*args, **kwargs): one picture, or one sheet of them."""
    return fn(*args, **kwargs) if _runner is None else _runner(fn, args, kwargs)


__all__ = ["drawn", "set_runner"]
