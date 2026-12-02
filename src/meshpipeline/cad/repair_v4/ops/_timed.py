# Responsibility: One OCCT call bounded by its OWN time limit inside a kernel worker: a forked trial that is killed
#                 when it overruns, then the same call run for real only when the trial finished.
# Owns: `in_child`, `Budget`, `bounded` and the per-call limits.
# Boundaries: no geometry and no OCCT import. Runs inside a kernel worker (the worker pool bounds the WHOLE op; this
#             bounds one call of several). Named with a leading "_" so the ops registry does not import it for ops.
"""A PER-CALL TIME LIMIT INSIDE ONE OP.

The worker pool's limit is per op: when one `BRepAlgoAPI_Defeaturing` call of several hangs, the pool kills the
worker at the op's limit and every removal the op had already made is lost with it. Measured: dev 7f07861fcd0f's
`remove_small` and `defeature` each hit the 300 s op limit on a set of chamfer strips that merge one at a time in
2-5 s each (round 1, merge_sliver: >300 s -> 24 s once the strips went one at a time).

An OCCT call cannot be interrupted from Python, so the bound is a process boundary, as for the pool: the call is
first run in a FORKED child (the worker is single-threaded and the kernel runs with `SetRunParallel(False)`; the
precedent is edge_collapse's `_plate_in_child`). The child only says whether it got a result, and why not; when it
did, the parent makes the same call for real (OCCT is deterministic here, so it gets the same answer, in about the
same time). A call that overruns its limit or crashes is killed and SKIPPED; the op keeps what the others removed.
A success costs the call twice; a hang costs `limit` instead of the op.
"""

from __future__ import annotations

import os
import signal
import time
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")

#: the limit (s) of one feature's or one face's defeaturing call when an op makes several: round 1's chamfer strips
#: took 2-5 s each; f9501251fb30's two slivers on their own solid 0.94 s
#: raised 3x by owner rule 2026-12-02 (was 20.0)
UNIT_CALL_S = 60.0
#: the limit (s) of the first call over the WHOLE set (kept first: where it finishes, the op's result is the same as
#: before this limit existed). Lab, 7f07861fcd0f: at 60 s the hanging set's call alone took 60 of the op's 80-90 s.
#: raised 3x by owner rule 2026-12-02 (was 30.0)
BATCH_CALL_S = 90.0
#: a call is not started with less than this much time left
MIN_CALL_S = 2.0
#: the share of the op's own limit (the pool's) the calls may use; the rest is for reading, writing and the record
BUDGET_SHARE = 0.8
#: the longest note a trial sends back (a pipe holds 64 KiB; the child never blocks on a short write)
NOTE_MAX = 2000


#: Linux `prctl` option: deliver a signal to this process when its parent dies
PR_SET_PDEATHSIG = 1


def die_with_parent(parent: int) -> None:
    """Tie the forked trial's life to the worker that forked it (review, PR #589): the pool kills a worker that
    overran by its pid alone, and a trial still hanging in OCCT would otherwise outlive it, unbounded. On Linux (every
    kernel worker) the kernel SIGKILLs the trial when the worker dies; if the worker already died before that was set,
    the trial leaves at once. Elsewhere (no prctl) nothing is set: the worker's own limit still bounds the trial."""
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    except (OSError, AttributeError):
        return
    if os.getppid() != parent:
        os._exit(1)


def in_child(fn: Callable[[], tuple[bool, str]], timeout_s: float) -> tuple[str, str]:
    """Run `fn` in a forked child for at most `timeout_s`: ("ok" | "no", its note) when it returned (true | false or
    raised), ("timeout", "") when it overran and was killed, ("crashed", "") when it died."""
    read_fd, write_fd = os.pipe()
    parent = os.getpid()
    pid = os.fork()
    if pid == 0:                                    # the child: run, say, leave without any cleanup
        code = 1
        try:
            die_with_parent(parent)
            os.close(read_fd)
            ok, note = fn()
            os.write(write_fd, str(note)[:NOTE_MAX].encode("utf-8", "replace")[:NOTE_MAX])
            code = 0 if ok else 1
        except BaseException as exc:  # noqa: BLE001 - anything the call raised is a "no", with its reason
            try:
                os.write(write_fd, f"{type(exc).__name__}: {exc}"[:NOTE_MAX].encode("utf-8", "replace")[:NOTE_MAX])
            except OSError:
                pass
        finally:
            os._exit(code)
    os.close(write_fd)
    try:
        deadline = time.monotonic() + timeout_s
        while True:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            if time.monotonic() > deadline:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                return "timeout", ""
            time.sleep(0.01)
        if not os.WIFEXITED(status):
            return "crashed", ""
        note = os.read(read_fd, NOTE_MAX * 4).decode("utf-8", "replace")
        return ("ok" if os.WEXITSTATUS(status) == 0 else "no"), note
    finally:
        os.close(read_fd)


class Budget:
    """The time an op's calls may still use: `total_s` from now (None: no bound but each call's own)."""

    def __init__(self, total_s: float | None, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.deadline = None if total_s is None else clock() + total_s

    def limit(self, cap_s: float) -> float | None:
        """The limit for the next call: `cap_s`, cut to half the time left (a success runs twice); None when that
        is under `MIN_CALL_S`."""
        if self.deadline is None:
            return cap_s
        limit = min(cap_s, (self.deadline - self._clock()) / 2)
        return limit if limit >= MIN_CALL_S else None


def op_budget(payload: dict) -> Budget:
    """The calls' budget for a kernel op: `BUDGET_SHARE` of the op's own limit (`payload["budget_s"]`, the pool's
    timeout the parent half passed), or no total bound when the payload names none."""
    total = payload.get("budget_s")
    return Budget(None if total is None else BUDGET_SHARE * float(total))


def bounded(fn: Callable[[], tuple[T | None, str]], cap_s: float, budget: Budget) -> tuple[T | None, str]:
    """`fn()` = (value or None, why), bounded: tried in a child with the budget's limit for a call of `cap_s`, then
    run here for real when the trial got a value. (value, "") or (None, why not); a hang or crash says so in `why`
    ("timeout: ...", "crashed: ...", "budget: ...")."""
    limit = budget.limit(cap_s)
    if limit is None:
        return None, "budget: no time left for another call"

    def trial() -> tuple[bool, str]:
        value, why = fn()
        return value is not None, why

    status, note = in_child(trial, limit)
    if status == "timeout":
        return None, f"timeout: the call overran its {limit:.3g} s limit and was skipped"
    if status == "crashed":
        return None, "crashed: the call killed its process and was skipped"
    if status == "no":
        return None, note or "the call gave no result"
    return fn()


def is_hang(why: str) -> bool:
    """Did `bounded` give up on the call (timeout, crash, no time), rather than the call answer no?"""
    return why.startswith(("timeout:", "crashed:", "budget:"))


__all__: list[Any] = ["BATCH_CALL_S", "Budget", "UNIT_CALL_S", "bounded", "die_with_parent", "in_child", "is_hang",
                     "op_budget"]
