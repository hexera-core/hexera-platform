# Responsibility: Tell a meshing step that is still making progress from one that is STALLED (no progress token
#                 for its stage's window) or CRAWLING (its own measured pace says it will never finish), for an
#                 in-process loop (Watch) and for a child process (ChildWatch, run_watched), stop only the stuck
#                 child's whole process group, and say what happened in one plain sentence.
# Owns: the stage kinds and their windows (measured, below), what counts as a progress token, the crawl rule,
#       the process-group stop, the WatchRecord and its user sentence.
# Boundaries: it never sizes, counts, branches or retries anything: a healthy run never sees it fire and its
#             outputs do not depend on it (WatchRecord.facts() is None while the verdict is ok). It never ends a
#             step that a USER-typed limit did not ask for except as stalled / crawling. What the caller does next
#             (its next planned fallback or coarser step) is the caller's.
"""NO CLOCK ENDS A STEP THAT IS STILL MAKING PROGRESS (the owner, 5 Dec 2026: "stop giving time limits; check
whether something is not moving, or working really really slowly, or stuck on something, and only then fail it").

A step is stopped only when
* it is STALLED: no progress token for its stage kind's window (STAGE_KINDS), or no token AND no CPU in its whole
  process tree for IDLE_WINDOW_S (a tree that neither works nor writes is waiting on something that will not come);
* it is CRAWLING: it gives tokens, but its own counted pace over a long stretch projects a finish beyond
  CRAWL_MULTIPLE times what its counted plan takes at the slowest healthy pace ever measured for its kind, AND
  more than CRAWL_FLOOR_S still to go;
* a time limit the USER typed himself runs out (verdict user_limit).

A PROGRESS TOKEN is: a counter the step reports going up (Watch.tick(done), a counter parsed out of a child's log -
iteration, cells, layers), a NEW distinct line in a watched log (a line repeated over and over is not progress), or
a watched output file growing / a new one appearing. A burning CPU with no token is NOT progress: CPU only keeps
a quiet step from the shorter idle stop, never from its stage window.

THE WINDOWS ARE MEASURED (rule WATCH-2). tools: /home/areen/progress_lab/tools/gaps.py over the healthy hex core
runs of the 4 Dec sweep (batch 001 and the owner cases, 547 runs; gaps closed by a time stop left out). The child
mesher prints a line when a step ENDS and nothing inside one, so its longest healthy quiet is its longest step:
  surface / CAD join   4,040 s (one OpenCASCADE join of an 81-solid assembly)   -> cad_surface 12,120 s
  wrap (one step)      1,862 s (wrap stage tail; single steps up to 1,802 s)     -> wrap         5,640 s
  plan (P, iP)         1,502 s (internal plan)                                    -> plan         4,560 s
  fill (A, iA)           707 s                                                    -> fill         2,160 s
  layers (B, iB)         261 s                                                    -> layers         900 s (floor)
  checks / gates         211 s (parent log, layer-stack gate)                     -> check          900 s (floor)
Each window is 3 times the longest healthy quiet, rounded up to a whole minute, and never under FLOOR_S (900 s,
the stall window every native run already had, RUN-5). A kind with no healthy log yet measured (the fallback
meshers' own logs were not in the evidence) gets the LONGEST measured window until it is measured: a false stop
loses a part, a late stop only costs machine time.
"""
from __future__ import annotations

import enum
import glob
import math
import os
import re
import signal
import subprocess
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The rules this module makes (docs/RULES.md WATCH family).
RULE = "WATCH-1"            # no clock ends a step that still makes progress; stalled / crawling only
WINDOW_RULE = "WATCH-2"     # the stall windows, measured from healthy logs
CRAWL_RULE = "WATCH-3"      # crawling: measured pace, counted plan, absolute floor
STOP_RULE = "WATCH-4"       # the stuck child's whole process group is stopped, the user told in plain words

#: Never a shorter window than this: the 15 minutes every native run was already given with no sign of life
#: (contracts/native_time.STALL_WINDOW_S, RUN-5), so nothing that finished before is cut now.
FLOOR_S = 900.0
#: Each window is this many times the longest quiet a healthy run of its kind showed.
WINDOW_MULTIPLE = 3.0
#: A tree that wrote nothing AND burned no CPU (under liveness.MIN_CPU_SHARE of one core) for this long is
#: waiting on something that will not come (a dead rank, a lock): stalled even inside its stage window.
IDLE_WINDOW_S = 900.0

#: CRAWLING (WATCH-3). The healthy spread of pace within one kind is at most 5.1x (internal plan: median 5,506,
#: slowest 1,073 cells/s; plan 2.2x, layer probe 3.5x). A step projected to take more than 20 times what its
#: counted plan takes at the SLOWEST healthy pace ever measured is 4x past any healthy spread...
CRAWL_MULTIPLE = 20.0
#: ...and it must also still have more than 12 hours to go at its own pace (the longest healthy hex core child
#: run measured 2,620 s, 44 minutes: 12 hours is 16 times that) ...
CRAWL_FLOOR_S = 12 * 3600.0
#: ...judged only on its pace over a long stretch: at least this long, and never before the stage window.
CRAWL_PACE_S = 3600.0


class Verdict(str, enum.Enum):
    ok = "ok"
    stalled = "stalled"
    crawling = "crawling"
    user_limit = "user_limit"


@dataclass(frozen=True)
class StageKind:
    name: str
    window_s: float
    plain: str                     # the step as a plain noun phrase ("cell fill"), for the user sentence
    slowest_rate: float | None     # slowest healthy pace measured (units a second), None = not measured
    evidence: str


#: A kind that TICKS FINELY (a token at least every few minutes inside each step, measured on healthy runs) may have a
#: window as short as this instead of FLOOR_S: 3 x its longest healthy quiet, never under 5 minutes.
FINE_FLOOR_S = 300.0


def _window(longest_quiet_s: float, fine: bool = False) -> float:
    floor = FINE_FLOOR_S if fine else FLOOR_S
    return max(floor, math.ceil(WINDOW_MULTIPLE * longest_quiet_s / 60.0) * 60.0)


#: THE ONE TABLE TO LOWER (WATCH-2): per stage kind, the longest quiet a healthy run showed (seconds) and whether the
#: kind ticks finely. Each window is _window() of its row. When a line makes a stage tick finer, it measures its new
#: longest healthy quiet (tools/gaps.py over healthy logs), writes it here and sets fine=True: its window becomes
#: 3 x that, with the 300 s floor. Today's rows: the 4 Dec hex core sweep, where steps print only when they end.
LONGEST_HEALTHY_QUIET_S: dict[str, tuple[float, bool]] = {
    "cad_surface": (4040.0, False),   # child 'surface' 4,040 s; parent tessellation 819 s, inside-space wrap 949 s
    "wrap": (1861.5, False),          # child 'wrap' tail 1,862 s; steps: smallest gap 1,802, wrap 1,726, gate 1,289
    "plan": (1502.3, False),          # child 'iP' 1,502 s, 'P' 694 s, 'P1' 467 s
    "fill": (707.2, False),           # child 'iA' 707 s, 'A' 301 s
    "layers": (261.2, False),         # child 'iBprobe' 261 s, 'iB' 225 s, 'B' 202 s
    "check": (211.3, False),          # parent gates: layer stack 211 s, CAD check 185 s
    # the wall stage's own kinds (cad/alpha_wrap/watched.py): the wrap program that prints its progress (version 3+),
    # the surface re-mesher with its passes printed, the wall's in-process loops ticked per move or round
    "wrap_fine": (1861.5, False),     # not measured yet: the wrap's row
    "remesh": (1861.5, False),        # not measured yet: the wrap's row
    "wall": (1861.5, False),          # not measured yet: the wrap's row
}
#: plain words and slowest healthy pace (cells a second, gaps.py "cells_per_s") per measured kind
_MEASURED_WORDS: dict[str, tuple[str, float | None]] = {
    "cad_surface": ("surface preparation from your CAD", None),
    "wrap": ("wrapping of the part", None),
    "plan": ("cell planning", 1073.0),
    "fill": ("cell fill", 16262.0),
    "layers": ("wall layer growth", 2205.0),
    "check": ("mesh check", None),
    "wrap_fine": ("wrapping of the part", None),
    "remesh": ("re-meshing of the wall", None),
    "wall": ("clean-up of the wall", None),
}
#: Stage kinds (WATCH-2), built from the table above.
STAGE_KINDS: dict[str, StageKind] = {
    name: StageKind(name, _window(quiet, fine), _MEASURED_WORDS[name][0], _MEASURED_WORDS[name][1],
                    f"longest healthy quiet {quiet:,.0f} s{' (fine ticks)' if fine else ''}")
    for name, (quiet, fine) in LONGEST_HEALTHY_QUIET_S.items()}
#: The longest measured window: the one a kind with no evidence yet gets (never a guessed shorter one).
LONGEST_WINDOW_S = max(k.window_s for k in STAGE_KINDS.values())
for _name, _plain in (("mesher", "meshing step"), ("surface_mesh", "surface meshing"),
                      ("volume_mesh", "volume fill"), ("shell", "shell meshing"),
                      ("thermal", "thermal mesh build"), ("repair_pass", "mesh improvement pass"),
                      ("export", "writing of the mesh files")):
    STAGE_KINDS[_name] = StageKind(_name, LONGEST_WINDOW_S, _plain, None,
                                   "no healthy log measured yet: the longest measured window")


def kind_of(kind: str | StageKind) -> StageKind:
    if isinstance(kind, StageKind):
        return kind
    return STAGE_KINDS.get(str(kind)) or StageKind(str(kind), LONGEST_WINDOW_S, "meshing step", None,
                                                   "unknown kind: the longest measured window")


@dataclass(frozen=True)
class WatchRecord:
    """What was watched and how it ended. Only a stopped step's record is ever written anywhere (facts())."""
    kind: str
    watched: str
    verdict: str
    last_token: str = ""
    seconds_quiet: float = 0.0
    elapsed_s: float = 0.0
    window_s: float = 0.0
    why: str = ""                     # no_token | idle | crawl | user_limit
    done: float | None = None
    total: float | None = None
    projected_left_s: float | None = None
    stopped: str = ""                 # what the stop did to a child ("process group" / "process" / "")
    plain: str = ""

    @property
    def fired(self) -> bool:
        return self.verdict != Verdict.ok.value

    def sentence(self, then: str = "so the next approach was used") -> str:
        """The one plain sentence for the user (no tool names, no raw errors)."""
        return user_sentence(self, then=then)

    def facts(self, then: str = "so the next approach was used") -> dict[str, Any] | None:
        """The record for a stopped step's result (rule, verdict, the sentence); None for a healthy step, so a
        healthy run's outputs never carry anything the watch measured."""
        if not self.fired:
            return None
        return {"rule": RULE if self.verdict != Verdict.crawling.value else CRAWL_RULE,
                "stop_rule": STOP_RULE, "kind": self.kind, "watched": self.watched, "verdict": self.verdict,
                "why": self.why, "last_token": self.last_token[:200], "seconds_quiet": round(self.seconds_quiet, 1),
                "elapsed_s": round(self.elapsed_s, 1), "window_s": self.window_s,
                "done": self.done, "total": self.total,
                "projected_left_s": None if self.projected_left_s is None else round(self.projected_left_s),
                "stopped": self.stopped, "words": user_sentence(self, then=then)}


def _minutes(seconds: float) -> int:
    return max(1, int(round(seconds / 60.0)))


def user_sentence(rec: WatchRecord, then: str = "so the next approach was used") -> str:
    """"The <step> made no progress for N minutes, so the next approach was used." (stalled), "... was moving so
    slowly that it would have needed about N more hours, ..." (crawling), "... was stopped at the N-minute limit
    you set, ..." (user_limit); "" for a healthy step. `then` says what the caller did next, in plain words."""
    step = "The " + (rec.plain or kind_of(rec.kind).plain)
    then = then.strip().rstrip(".")
    if rec.verdict == Verdict.crawling.value:
        hours = max(1, int(round((rec.projected_left_s or 0.0) / 3600.0)))
        more = "1 more hour" if hours == 1 else f"{hours} more hours"
        return f"{step} was moving so slowly that it would have needed about {more}, {then}."
    if rec.verdict == Verdict.user_limit.value:
        return f"{step} was stopped at the {_minutes(rec.elapsed_s)}-minute limit you set, {then}."
    if rec.verdict == Verdict.stalled.value:
        n = _minutes(rec.seconds_quiet)
        return f"{step} made no progress for {n} minute{'' if n == 1 else 's'}, {then}."
    return ""


class Watch:
    """Progress watch for an in-process loop.

        w = Watch("fill", total=planned_cells)
        for i, block in enumerate(blocks):
            ...work...
            w.tick(i + 1)
            if w.stuck():
                raise StepStuck(w.record())

    tick(done) is a token only when `done` is past the most seen so far; a tick that repeats a count is not.
    tick() with no count is a token (a step that only knows it moved on)."""

    def __init__(self, kind: str | StageKind, *, total: float | None = None, watched: str = "",
                 clock: Callable[[], float] = time.monotonic, window_s: float | None = None,
                 user_limit_s: float | None = None, plain: str = "") -> None:
        self.kind = kind_of(kind)
        self.window_s = float(window_s) if window_s is not None else self.kind.window_s
        self.total = total
        self.watched = watched or self.kind.name
        self.user_limit_s = user_limit_s
        self.plain = plain
        self._clock = clock
        self.started = clock()
        self.last_token_at = self.started
        self.last_token = ""
        self.done: float | None = None
        self._pace: deque[tuple[float, float]] = deque()      # (time, done) on each counted token
        self._verdict = Verdict.ok
        self._why = ""
        self._projected: float | None = None

    # --- tokens
    def tick(self, done: float | None = None, total: float | None = None, token: str = "") -> bool:
        """Report progress. Returns whether this was a token."""
        now = self._clock()
        if total is not None:
            self.total = total
        if done is None:
            self._token(now, token or "tick")
            return True
        if self.done is None or done > self.done:
            self.done = float(done)
            self._pace.append((now, self.done))
            self._token(now, token or f"{done:g}")
            return True
        return False

    def token(self, what: str) -> None:
        """A progress token that is not a count (a new line, a file that grew)."""
        self._token(self._clock(), what)

    def _token(self, now: float, what: str) -> None:
        self.last_token_at = now
        self.last_token = what

    # --- verdict
    def quiet_s(self, now: float | None = None) -> float:
        return max(0.0, (self._clock() if now is None else now) - self.last_token_at)

    def stuck(self, *, idle: bool = False) -> Verdict | None:
        """None while the step makes progress; Verdict.stalled / .crawling / .user_limit once it does not.
        `idle` = the caller saw no CPU in the step's process tree since its last token (ChildWatch passes it)."""
        if self._verdict is not Verdict.ok:
            return self._verdict
        now = self._clock()
        elapsed = now - self.started
        quiet = now - self.last_token_at
        if self.user_limit_s is not None and elapsed >= self.user_limit_s:
            return self._fire(Verdict.user_limit, "user_limit")
        if quiet >= self.window_s:
            return self._fire(Verdict.stalled, "no_token")
        if idle and quiet >= min(IDLE_WINDOW_S, self.window_s):
            return self._fire(Verdict.stalled, "idle")
        if self._crawling(now, elapsed):
            return self._fire(Verdict.crawling, "crawl")
        return None

    def _crawling(self, now: float, elapsed: float) -> bool:
        if self.total is None or self.done is None or self.total <= self.done:
            return False
        stretch = max(CRAWL_PACE_S, self.window_s)
        if elapsed < stretch:
            return False
        while len(self._pace) > 2 and self._pace[1][0] <= now - stretch:
            self._pace.popleft()
        t0, d0 = self._pace[0] if self._pace and self._pace[0][0] <= now - stretch else (self.started, 0.0)
        span = now - t0
        if span < stretch:
            return False
        rate = (self.done - d0) / span
        if rate <= 0.0:
            return False        # no counted progress over the stretch: the stall window decides, not the pace
        left = (self.total - self.done) / rate
        self._projected = left
        if left <= CRAWL_FLOOR_S:
            return False
        if self.kind.slowest_rate:
            planned_s = self.total / self.kind.slowest_rate
            if elapsed + left <= CRAWL_MULTIPLE * planned_s:
                return False
        return True

    def _fire(self, verdict: Verdict, why: str) -> Verdict:
        self._verdict, self._why = verdict, why
        return verdict

    def record(self, *, stopped: str = "") -> WatchRecord:
        now = self._clock()
        return WatchRecord(kind=self.kind.name, watched=self.watched, verdict=self._verdict.value,
                           last_token=self.last_token, seconds_quiet=now - self.last_token_at,
                           elapsed_s=now - self.started, window_s=self.window_s, why=self._why, done=self.done,
                           total=self.total, projected_left_s=self._projected, stopped=stopped,
                           plain=self.plain)


class StepStuck(RuntimeError):
    """Raised by an in-process loop its Watch found stuck; carries the record (and its plain sentence)."""

    def __init__(self, record: WatchRecord) -> None:
        super().__init__(record.sentence())
        self.record = record


# ---------------------------------------------------------------------------------------------- child processes

#: Common counters in mesher logs (an iteration, a cell count, a layer iteration). A caller may pass its own.
COUNTERS: Mapping[str, str] = {
    "iteration": r"(?:^|\s)(?:[Ii]teration|[Ii]ter|Time)\s*[=:]?\s*(\d+)\b",
    "cells": r"\b(?:cells|nCells|cell count)\s*[=:]?\s*(\d+)\b",
    "layer_iteration": r"[Ll]ayer\s+(?:addition\s+)?iteration\s+(\d+)",
}


@dataclass
class _LogTail:
    path: Path
    offset: int = 0
    partial: str = ""

    def read(self) -> list[str]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.offset:              # the log was rewritten: read it from the start again
            self.offset, self.partial = 0, ""
        if size == self.offset:
            return []
        with open(self.path, "rb") as fh:
            fh.seek(self.offset)
            chunk = fh.read(min(size - self.offset, 4 * 1024 * 1024))
        self.offset += len(chunk)
        text = self.partial + chunk.decode("utf-8", errors="replace")
        lines = text.split("\n")
        self.partial = lines.pop()
        return [ln.rstrip("\r") for ln in lines]


def _output_sizes(patterns: Iterable[str | os.PathLike]) -> dict[str, int]:
    out: dict[str, int] = {}
    for p in patterns:
        s = str(p)
        names = sorted(glob.glob(s, recursive=True)) if any(c in s for c in "*?[") else [s]
        for name in names:
            try:
                if os.path.isfile(name):
                    out[name] = os.path.getsize(name)
                elif os.path.isdir(name):
                    for root, _dirs, files in os.walk(name):
                        for f in files:
                            fp = os.path.join(root, f)
                            try:
                                out[fp] = os.path.getsize(fp)
                            except OSError:
                                pass
            except OSError:
                pass
    return out


def _tree_cpu(pid: int) -> float | None:
    """CPU seconds of a process and everything it started (Linux /proc); None where it cannot be read."""
    try:
        from meshpipeline.sandbox.liveness import sample_tree
        s = sample_tree(pid)
        return None if s is None else float(s.cpu_s)
    except Exception:  # noqa: BLE001 - no reading is no sign either way
        return None


class ChildWatch:
    """Progress watch for a child process: tokens from its logs (a new distinct line, a counter going up) and its
    output files (one growing, a new one appearing). Call poll() at each look; it returns None while the child
    makes progress and the Verdict once it is stuck (then stop it: kill_group)."""

    #: how many recent lines a new line is compared with: a line repeated within them is not progress
    RECENT_LINES = 64

    def __init__(self, pid: int | None, kind: str | StageKind, *, logs: Sequence[str | os.PathLike] = (),
                 counters: Mapping[str, str] | None = None, outputs: Sequence[str | os.PathLike] = (),
                 total: float | None = None, total_counter: str | None = None, lines_are_tokens: bool = True,
                 watched: str = "", clock: Callable[[], float] = time.monotonic,
                 cpu_reader: Callable[[int], float | None] = _tree_cpu, window_s: float | None = None,
                 user_limit_s: float | None = None, plain: str = "") -> None:
        self.pid = pid
        self.watch = Watch(kind, total=total, watched=watched or ", ".join(str(p) for p in logs) or "child",
                           clock=clock, window_s=window_s, user_limit_s=user_limit_s, plain=plain)
        self._clock = clock
        self._logs = [_LogTail(Path(p)) for p in logs]
        self._counters = {k: re.compile(v) for k, v in (COUNTERS if counters is None else counters).items()}
        self._total_counter = total_counter
        self._best: dict[str, int] = {}
        self._recent: deque[str] = deque(maxlen=self.RECENT_LINES)
        self._lines_are_tokens = lines_are_tokens
        self._outputs = tuple(outputs)
        self._sizes = _output_sizes(self._outputs)
        self._cpu_reader = cpu_reader
        self._cpu = cpu_reader(pid) if pid is not None else None
        self._cpu_t = clock()
        self._idle_since: float | None = None

    def _idle_s(self) -> float:
        """How long the child's whole tree has burned no real CPU AND given no token (0 while it works).
        CPU is never a token: it only keeps a quiet child from the shorter idle stop."""
        if self.pid is None:
            return 0.0
        now = self._clock()
        cpu = self._cpu_reader(self.pid)
        if cpu is None or self._cpu is None:
            self._cpu, self._cpu_t, self._idle_since = cpu, now, None
            return 0.0
        from meshpipeline.sandbox.liveness import MIN_CPU_S, MIN_CPU_SHARE
        burned, dt = cpu - self._cpu, max(0.0, now - self._cpu_t)
        if burned >= max(MIN_CPU_S, MIN_CPU_SHARE * dt):
            self._idle_since = None
        elif self._idle_since is None:
            self._idle_since = self._cpu_t
        self._cpu, self._cpu_t = cpu, now
        if self._idle_since is None:
            return 0.0
        return max(0.0, now - max(self._idle_since, self.watch.last_token_at))

    def poll(self) -> Verdict | None:
        for tail in self._logs:
            for line in tail.read():
                self._line(line)
        sizes = _output_sizes(self._outputs)
        for name, size in sizes.items():
            if size > self._sizes.get(name, -1):
                self.watch.token(f"file {os.path.basename(name)} {size} bytes")
        self._sizes = sizes
        idle = self._idle_s() >= min(IDLE_WINDOW_S, self.watch.window_s)
        return self.watch.stuck(idle=idle)

    def _line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        moved = False
        for name, rx in self._counters.items():
            for m in rx.finditer(text):
                try:
                    v = int(m.group(1))
                except (IndexError, ValueError):
                    continue
                if v > self._best.get(name, -1):
                    self._best[name] = v
                    moved = True
                    if name == self._total_counter or (self._total_counter is None and len(self._counters) == 1):
                        self.watch.tick(v, token=f"{name} {v}")
        if moved:
            self.watch.token(text[:200])
        elif self._lines_are_tokens and text not in self._recent:
            self.watch.token(text[:200])
        self._recent.append(text)

    def record(self, *, stopped: str = "") -> WatchRecord:
        return self.watch.record(stopped=stopped)


def new_group() -> dict[str, Any]:
    """Popen keyword arguments that put a child in its own process group, so kill_group stops all it started."""
    return {"start_new_session": True} if os.name == "posix" else {}


def kill_group(proc: subprocess.Popen, *, grace_s: float = 10.0,
               sleep: Callable[[float], None] = time.sleep) -> str:
    """Stop a stuck child and everything it started: SIGTERM to its process group, SIGKILL after `grace_s`.
    Never signals the caller's own group (a child started without new_group() is stopped alone).
    Returns "process group", "process" or "" (it had already ended)."""
    if proc.poll() is not None:
        return ""
    what = "process"
    pgid = None
    own = None
    if os.name == "posix":
        try:
            own = os.getpgid(0)
            pgid = os.getpgid(proc.pid)
            if pgid == own:
                pgid = None
        except OSError:
            pgid = None
    # EVERYTHING IT STARTED, read before the stop: a tool it started in a session of its own (a nested watched
    # run, an mpirun helper) is not in its group and would outlive it (as sandbox/safe_exec._kill_process_group)
    below_groups: set[int] = set()
    if pgid is not None:
        try:
            from meshpipeline.sandbox.liveness import descendants
            for pid in descendants(proc.pid):
                try:
                    g = os.getpgid(pid)
                except OSError:
                    continue
                if g not in (pgid, own):
                    below_groups.add(g)
        except Exception:  # noqa: BLE001, S110 - the group stop below still runs
            pass

    def _send(sig: int) -> None:
        try:
            if pgid is not None:
                os.killpg(pgid, sig)
            else:
                proc.send_signal(sig)
        except (OSError, ProcessLookupError):
            pass
        for g in below_groups:
            try:
                os.killpg(g, sig)
            except (OSError, ProcessLookupError):
                pass

    if pgid is not None:
        what = "process group"
    _send(signal.SIGTERM)
    waited = 0.0
    step = 0.5
    while waited < grace_s and proc.poll() is None:
        sleep(step)
        waited += step
    if pgid is not None:
        _send(signal.SIGKILL)       # whatever of the group is left (ranks, helpers), even if the leader ended
    elif proc.poll() is None:
        _send(signal.SIGKILL)
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        pass
    return what


@dataclass
class ChildOutcome:
    returncode: int | None
    record: WatchRecord
    command: list[str] = field(default_factory=list)

    @property
    def stopped(self) -> bool:
        return self.record.fired


def run_watched(cmd: Sequence[str], kind: str | StageKind, *, cwd: str | os.PathLike | None = None,
                env: Mapping[str, str] | None = None, log_path: str | os.PathLike | None = None,
                logs: Sequence[str | os.PathLike] = (), counters: Mapping[str, str] | None = None,
                outputs: Sequence[str | os.PathLike] = (), total: float | None = None,
                total_counter: str | None = None, poll_s: float = 5.0, user_limit_s: float | None = None,
                clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                cpu_reader: Callable[[int], float | None] = _tree_cpu, window_s: float | None = None,
                plain: str = "", popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> ChildOutcome:
    """Run `cmd` in its own process group until it ends, or until it is stalled / crawling (then its whole group
    is stopped). Its stdout and stderr go to `log_path` (watched) when given; `logs` are more logs to watch.
    No clock of its own: only the watch, and `user_limit_s` when the user typed one."""
    out_fh = open(log_path, "ab") if log_path is not None else subprocess.DEVNULL
    try:
        proc = popen(list(cmd), cwd=cwd, env=dict(env) if env is not None else None, stdout=out_fh,
                     stderr=subprocess.STDOUT, **new_group())
        watched = list(logs) + ([log_path] if log_path is not None else [])
        w = ChildWatch(proc.pid, kind, logs=watched, counters=counters, outputs=outputs, total=total,
                       total_counter=total_counter, clock=clock, cpu_reader=cpu_reader, window_s=window_s,
                       user_limit_s=user_limit_s, plain=plain,
                       watched=os.path.basename(str(cmd[0])) if cmd else "child")
        while proc.poll() is None:
            if w.poll() is not None:
                stopped = kill_group(proc, sleep=sleep)
                return ChildOutcome(proc.returncode, w.record(stopped=stopped), list(cmd))
            sleep(poll_s)
        w.poll()
        return ChildOutcome(proc.returncode, w.record(), list(cmd))
    finally:
        if log_path is not None and hasattr(out_fh, "close"):
            out_fh.close()


__all__ = ["COUNTERS", "CRAWL_FLOOR_S", "CRAWL_MULTIPLE", "CRAWL_PACE_S", "CRAWL_RULE", "FLOOR_S", "IDLE_WINDOW_S",
           "LONGEST_WINDOW_S", "RULE", "STAGE_KINDS", "STOP_RULE", "WINDOW_MULTIPLE", "WINDOW_RULE", "ChildOutcome",
           "ChildWatch", "StageKind", "StepStuck", "Verdict", "Watch", "WatchRecord", "kill_group", "kind_of",
           "new_group", "run_watched", "user_sentence"]
