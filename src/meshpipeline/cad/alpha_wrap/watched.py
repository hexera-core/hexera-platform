# Responsibility: WATCH-1 for the wall stage - the one place the wrap's programs and the wall's own loops meet the
# progress watch (engines/progress_watch): a child program run until it ends or is stuck, an in-process loop ticked
# until it ends or is stuck, and the longest quiet each kind showed (information for the window table only).
# Owns: which stage kind each step is watched as, the wrap program's progress counter, the quiet bookkeeping.
# Boundaries: never sizes, counts or branches anything; a step it finds stuck fails alone and its caller takes its next
# planned step (said with the record's sentence). No clock of its own.
# Collaborates with: engines/progress_watch.py (frozen API), cad/alpha_wrap/wrap.py, remesh.py, local.py, gate.py,
# graft.py, features.py, inside.py.
"""WATCH-1 IN THE WALL STAGE: every step of the wall runs until it is done or the progress watch finds it stuck.

* the wrap program (hexera-alphawrap 3 and later) prints a line every WRAP_TICK_GATES gates it treats, at each of its
  phases and when it writes: kind "wrap_fine" (a short window). An older program prints only at its end: kind "wrap"
  (the long window it was measured with), never the short one.
* the surface re-mesher prints its passes (verbosity REMESH_VERBOSITY): kind "remesh".
* the wall's own loops (the gate's moves, the stitching, the sharp edges, the inside corners) tick per move or round:
  kind "wall".
QUIET keeps the longest quiet each kind showed in this process - information only (it goes to the record's
"watch_quiet_s", never into the wall), read to set the window table's rows (tools: hexwall_lab/quiet.py)."""
from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

#: the wrap program's progress line: "[aw] gates <n> steiner <m>" every WRAP_TICK_GATES gates (alphawrap.cpp)
WRAP_COUNTER = {"gates": r"^\[aw\] gates (\d+)"}
#: the program version from which it prints progress lines
WRAP_TICKS_FROM = 3
#: the re-mesher's verbosity under the watch: its passes are printed (output only, the mesh is the same)
REMESH_VERBOSITY = "5"
#: the longest quiet each kind showed in this process (s) - information only
QUIET: dict[str, float] = {}
_VERSION: dict[str, int] = {}


def on() -> bool:
    """Whether the wall stage runs under the progress watch (wrap.WATCHED, False only for legacy clock tests)."""
    from meshpipeline.cad.alpha_wrap import wrap as WR
    return bool(WR.WATCHED[0])


def _note(kind: str, quiet_s: float) -> None:
    if quiet_s > QUIET.get(kind, 0.0):
        QUIET[kind] = round(float(quiet_s), 1)


def program_version(exe: str) -> int:
    """The wrap program's own version number (`--version`: "hexera-alphawrap N ..."), 0 when it cannot be read."""
    if exe in _VERSION:
        return _VERSION[exe]
    v = 0
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60, check=False)
        parts = (r.stdout or "").split()
        if len(parts) >= 2 and parts[0] == "hexera-alphawrap" and parts[1].isdigit():
            v = int(parts[1])
    except (OSError, subprocess.SubprocessError):
        v = 0
    _VERSION[exe] = v
    return v


def wrap_kind(exe: str) -> tuple[str, dict[str, str] | None, str | None]:
    """(stage kind, counters, total counter) the wrap program is watched with: the short window only for a program that
    prints its progress."""
    if program_version(exe) >= WRAP_TICKS_FROM:
        return "wrap_fine", WRAP_COUNTER, "gates"
    return "wrap", None, None


def run_child(cmd: Sequence[str], kind: str, *, log_path: Path, cwd: str | os.PathLike | None = None,
              outputs: Sequence[str | os.PathLike] = (), counters: Mapping[str, str] | None = None,
              total_counter: str | None = None, plain: str = "", poll_s: float = 2.0,
              popen: Callable[..., subprocess.Popen] = subprocess.Popen,
              sleep: Callable[[float], None] = time.sleep) -> Any:
    """progress_watch.run_watched's loop, the longest quiet kept (QUIET): runs `cmd` (stdout and stderr to `log_path`)
    until it ends or is stalled / crawling (then its whole group is stopped). Returns progress_watch.ChildOutcome."""
    from meshpipeline.engines import progress_watch as PW
    with open(log_path, "ab") as fh:
        proc = popen(list(cmd), cwd=None if cwd is None else str(cwd), stdout=fh, stderr=subprocess.STDOUT,
                     **PW.new_group())
        w = PW.ChildWatch(proc.pid, kind, logs=[log_path], counters=counters, outputs=outputs,
                          total_counter=total_counter, plain=plain,
                          watched=os.path.basename(str(cmd[0])) if cmd else "child")
        while proc.poll() is None:
            verdict = w.poll()
            _note(kind, w.watch.quiet_s())
            if verdict is not None:
                stopped = PW.kill_group(proc, sleep=sleep)
                return PW.ChildOutcome(proc.returncode, w.record(stopped=stopped), list(cmd))
            sleep(poll_s)
        w.poll()
        return PW.ChildOutcome(proc.returncode, w.record(), list(cmd))


class Loop:
    """An in-process loop of the wall under the watch (kind "wall"): tick(done) at each move or round; stuck() is the
    verdict (None while it moves). Off (never stuck) when the stage is not watched."""

    def __init__(self, what: str, *, total: float | None = None, kind: str = "wall", plain: str = "",
                 every: int = 1) -> None:
        from meshpipeline.engines import progress_watch as PW
        self.kind = kind
        self.w = PW.Watch(kind, total=total, watched=what, plain=plain) if on() else None
        # a fast loop (the gate's moves) hands on only every `every`-th tick: the watch keeps a pace entry per count
        self.every = max(1, int(every))
        self._n = 0
        self.verdict: Any = None

    def tick(self, done: float | None = None) -> bool:
        """Report progress; True once the loop is stuck (stop it, take the next planned step)."""
        if self.w is None:
            return False
        self._n += 1
        if self._n % self.every:
            return False
        # judged BEFORE the tick: the move or round since the last one took past the window (stalled), or the pace says
        # it will never end (crawling) - an in-process step cannot be judged while it runs
        if self.stuck():
            return True
        self.w.tick(done)
        return False

    def stuck(self) -> bool:
        if self.w is None:
            return False
        _note(self.kind, self.w.quiet_s())
        self.verdict = self.w.stuck()
        return self.verdict is not None

    def done(self) -> None:
        """The loop ended: its last quiet noted."""
        if self.w is not None:
            _note(self.kind, self.w.quiet_s())

    def facts(self, then: str) -> dict | None:
        """The stopped step's record (rule, verdict, the plain sentence); None while it was healthy."""
        if self.w is None or self.verdict is None:
            return None
        return self.w.record().facts(then=then)


__all__ = ["QUIET", "REMESH_VERBOSITY", "WRAP_COUNTER", "Loop", "on", "program_version", "run_child", "wrap_kind"]
