# Responsibility: Run one meshing step of the hex core (a child process, or an in-process loop) under the shared
#                 progress watch: the step runs to its end while it makes progress and is stopped only when it is
#                 STALLED or CRAWLING (engines/progress_watch), at a time limit the USER typed, or by the machine's
#                 memory guard - never by a clock of ours.
# Owns: StepStopped (the stop, a TimeoutExpired so every caller that handled a stopped step still does), the memory
#       guard on a watched child, the job's progress mark on each token, the stop's plain words (stop_words).
# Boundaries: no window, rate, total or limit is chosen here (progress_watch owns the windows; the caller names the
#             step's kind and its tokens); it never sizes, retries or skips anything - what runs next after a stop is
#             the caller's next planned step.
# Collaborates with: engines/progress_watch.py, sandbox/safe_exec.py (MemoryExpired, StalledExpired), sandbox/liveness.py
#                    (the memory guard's share), contracts/progress_clock.py (the job's own deadline moves with progress).
"""INT-tmp48  THE HEX CORE'S STEPS STOP ON A STALL OR A CRAWL, NEVER ON A CLOCK. Every child the hex core starts (its
           gmsh stages, the OpenFOAM tools, the inside wrap's programs, the CAD kernel's fluid build) and its in-process
           wall gate run under the progress watch (WATCH-1..4): a step that still gives progress tokens (a new log line,
           a counter going up, an output file growing) runs to its end, however long; it is stopped only when it gave
           no token for its kind's measured window (STAGE_KINDS), gave no token and burned no CPU for IDLE_WINDOW_S,
           or crawls past CRAWL_MULTIPLE of its counted plan with CRAWL_FLOOR_S still to go - or at a limit the user
           typed (user_limit_s). Then that step alone fails (StepStopped, with its WatchRecord), the caller's next
           planned step runs, and the user is told in the record's own sentence. The memory guard (MEMORY_GUARD_SHARE
           of the machine) still stops a child before the kernel would: that is no clock.
"""
from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from meshpipeline.engines import progress_watch as PW
from meshpipeline.sandbox.safe_exec import MemoryExpired, StalledExpired

RULE = "INT-tmp48"


class StepStopped(StalledExpired):
    """A watched step stopped by its progress watch: stalled, crawling, or at the user's own limit. A TimeoutExpired
    (so a caller that handled a stopped step still does); `record` is the WatchRecord, `verdict` its verdict."""

    def __init__(self, cmd: Any, record: PW.WatchRecord) -> None:
        super().__init__(cmd, None, silence_s=round(float(record.seconds_quiet), 1),
                         ran_s=round(float(record.elapsed_s), 1))
        self.record = record
        self.verdict = record.verdict
        self.stalled = record.verdict in (PW.Verdict.stalled.value, PW.Verdict.crawling.value)
        self.user_limit = record.verdict == PW.Verdict.user_limit.value

    def __str__(self) -> str:
        return self.record.sentence()


def stopped_kind(exc: BaseException) -> str:
    """The route record's "stopped" value for a stopped step: memory, stall, crawl, user_limit (or "" when `exc` is
    no stop this module makes)."""
    if getattr(exc, "out_of_memory", False):
        return "memory"
    rec = getattr(exc, "record", None)
    if isinstance(rec, PW.WatchRecord):
        return {PW.Verdict.crawling.value: "crawl", PW.Verdict.user_limit.value: "user_limit"}.get(rec.verdict, "stall")
    if getattr(exc, "stalled", False):
        return "stall"
    return ""


def stop_words(exc: BaseException, then: str = "so the next approach was used") -> str:
    """The plain sentence for a stopped step: the watch record's own (WatchRecord.sentence), or the memory guard's."""
    rec = getattr(exc, "record", None)
    if isinstance(rec, PW.WatchRecord) and rec.fired:
        return rec.sentence(then=then)
    if getattr(exc, "out_of_memory", False):
        return (f"The step was stopped before the machine ran out of memory "
                f"({float(getattr(exc, 'used_gib', 0.0) or 0.0):.1f} GB in use), {then.strip().rstrip('.')}.")
    silence = getattr(exc, "silence_s", None)
    if silence is not None:
        return f"The step made no progress for {max(1, round(float(silence) / 60.0))} minutes, {then.strip().rstrip('.')}."
    return f"The step stopped, {then.strip().rstrip('.')}."


def over_memory() -> tuple[float, float] | None:
    """(GiB in use, GiB allowed) when the machine is past the memory guard (liveness.MEMORY_GUARD_SHARE); else None."""
    from meshpipeline.sandbox.liveness import MEMORY_GUARD_SHARE, memory_in_use
    try:
        m = memory_in_use()
    except Exception:  # noqa: BLE001 - a look that fails is no reason to stop a step
        return None
    if m is None or m[1] <= 0 or m[0] <= MEMORY_GUARD_SHARE * m[1]:
        return None
    return round(m[0] / 2 ** 30, 2), round(m[1] / 2 ** 30, 2)


def _touch() -> None:
    try:
        from meshpipeline.contracts import progress_clock
        progress_clock.touch()
    except Exception:  # noqa: BLE001 - the job's mark is a courtesy; the step goes on
        pass


def run_step(args: Sequence[str], kind: str, *, cwd: str | os.PathLike | None = None,
             env: Mapping[str, str] | None = None, log_path: str | os.PathLike | None = None, log_mode: str = "a",
             logs: Sequence[str | os.PathLike] = (), outputs: Sequence[str | os.PathLike] = (),
             counters: Mapping[str, str] | None = None, total: float | None = None, total_counter: str | None = None,
             plain: str = "", user_limit_s: float | None = None, poll_s: float = 5.0,
             window_s: float | None = None, idle: bool = True,
             preexec_fn: Callable[[], None] | None = None, clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], None] = time.sleep, cpu_reader: Callable[[int], float | None] | None = None,
             memory: Callable[[], tuple[float, float] | None] = over_memory,
             popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> subprocess.CompletedProcess:
    """Run `args` (its stdout and stderr to `log_path`, watched) until it ends. Stopped - its whole process group -
    only when the watch finds it stalled / crawling / past the user's limit (StepStopped) or the machine is past its
    memory guard (MemoryExpired). No clock of its own. Returns the CompletedProcess (no output captured).
    `window_s` (a window from the table, progress_watch.LONGEST_WINDOW_S) and `idle` False are for a step whose own
    program is watched INSIDE it (the wrap stage: the wrap program under its own watch, kind "wrap"): this outer watch
    then never stops the step before the inner one has stopped the program and taken its next planned size - it only
    stops a step silent past the longest measured window (one watch decides, never two racing)."""
    out: Any = open(log_path, log_mode + "b") if log_path is not None else subprocess.DEVNULL  # noqa: SIM115
    try:
        kw: dict[str, Any] = {"cwd": None if cwd is None else str(cwd), "env": dict(env) if env is not None else None,
                              "stdout": out, "stderr": subprocess.STDOUT, **PW.new_group()}
        if preexec_fn is not None:
            kw["preexec_fn"] = preexec_fn
        proc = popen(list(args), **kw)
        wkw: dict[str, Any] = {"cpu_reader": cpu_reader} if cpu_reader is not None else {}
        cw = PW.ChildWatch(proc.pid if idle else None, kind,
                           logs=[*logs, *([log_path] if log_path is not None else [])],
                           counters=counters, outputs=outputs, total=total, total_counter=total_counter, clock=clock,
                           user_limit_s=user_limit_s, plain=plain, window_s=window_s,
                           watched=os.path.basename(str(args[0])) if args else "child", **wkw)
        _touch()
        try:
            while proc.poll() is None:
                seen = cw.watch.last_token_at
                verdict = cw.poll()
                if cw.watch.last_token_at != seen:
                    _touch()        # the job's own deadline moves with the step's progress
                if verdict is not None:
                    stopped = PW.kill_group(proc, sleep=sleep)
                    raise StepStopped(list(args), cw.record(stopped=stopped))
                over = memory()
                if over is not None:
                    PW.kill_group(proc, sleep=sleep)
                    raise MemoryExpired(list(args), None, used_gib=over[0], limit_gib=over[1])
                sleep(poll_s)
        except (StepStopped, MemoryExpired):
            raise
        except BaseException:
            # the wait itself was interrupted (a stop of the task): the child is in a group of its own, stopped with us
            PW.kill_group(proc, grace_s=0.0, sleep=sleep)
            raise
        cw.poll()
        return subprocess.CompletedProcess(list(args), proc.returncode)
    finally:
        if log_path is not None and hasattr(out, "close"):
            out.close()


def run_captured(args: Sequence[str], kind: str, *, log_path: str | os.PathLike, **kw: Any) -> subprocess.CompletedProcess:
    """run_step with the step's output read back as text (stdout: stdout and stderr together, stderr "") - a
    captured run that is still watched (its output goes to `log_path`, written fresh)."""
    p = Path(log_path)
    p.unlink(missing_ok=True)
    done = run_step(args, kind, log_path=p, log_mode="w", **kw)
    try:
        text = p.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        text = ""
    return subprocess.CompletedProcess(done.args, done.returncode, text, "")


def loop_watch(kind: str, *, total: float | None = None, plain: str = "", watched: str = "",
               user_limit_s: float | None = None) -> PW.Watch:
    """A progress watch for an in-process loop (the wall gate's passes): tick() each counted step, stuck() for the
    verdict (None while it moves)."""
    return PW.Watch(kind, total=total, plain=plain, watched=watched or kind, user_limit_s=user_limit_s)


__all__ = ["RULE", "StepStopped", "loop_watch", "over_memory", "run_captured", "run_step", "stop_words",
           "stopped_kind"]
