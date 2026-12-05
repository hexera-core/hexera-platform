# Responsibility: Run the hex core's fill-side child steps (the routes' fills, the cube cutting, the cut, the join,
#                 the layers) under the shared progress watch instead of a clock (LAD-cfd-tmp69).
# Owns: which watch kind each fill-side step is, and the one call that runs a step watched.
# Boundaries: never sizes, counts, branches or retries anything; a healthy step never sees it. A stuck step (stalled
#             or crawling, engines/progress_watch) is stopped and raised as a StalledExpired carrying the watch's
#             record, so every caller that already takes "stalled" to its next planned step still does.
# Collaborates with: engines/progress_watch.py (the windows, tokens and the stop), sandbox/safe_exec.run_guarded
#                    (process group and memory guard), engines/bodyfit/runner.py (_foam, _stage).
"""LAD-cfd-tmp69, NO CLOCK ENDS A FILL-SIDE STEP THAT IS STILL MAKING PROGRESS (the owner, 5 Dec): the routes' fills,
the cube cutting, the cut, the join and the layers run with no time limit of their own; each is stopped only when the
shared watch says it is stalled (no progress token - a new log line, a counter going up, an output file growing - for
its kind's window) or crawling. The memory guard stays."""
from __future__ import annotations

import subprocess
import time
from collections.abc import Sequence
from pathlib import Path

from meshpipeline.engines import progress_watch as PW

RULE = "LAD-cfd-tmp69"

#: the child mesher's stages by the watch kind their healthy quiet was measured as (progress_watch.STAGE_KINDS)
STAGE_KIND = {"A": "fill", "A2": "fill", "T": "fill", "T1": "fill", "iA": "fill",
              "P": "plan", "P1": "plan", "iP": "plan",
              "B": "layers", "iB": "layers", "iBprobe": "layers"}
#: a native command by its first word
COMMAND_KIND = {"snappyHexMesh": "fill", "blockMesh": "fill", "subsetMesh": "fill", "mergeMeshes": "fill",
                "stitchMesh": "fill", "decomposePar": "fill", "reconstructParMesh": "fill", "mpirun": "fill",
                "checkMesh": "check"}


def kind_of_stage(stage: str) -> str | None:
    """The watch kind of a child mesher stage, or None for a stage this module does not watch (the wall's)."""
    return STAGE_KIND.get(str(stage))


def kind_of_command(cmd: str) -> str:
    words = str(cmd).split()
    for w in words:
        if w in COMMAND_KIND:
            return COMMAND_KIND[w]
    return "fill"


class WatchStopped(subprocess.TimeoutExpired):
    """A fill-side step the watch stopped: a StalledExpired-like TimeoutExpired (stalled=True) carrying the record."""

    def __init__(self, cmd, record: PW.WatchRecord) -> None:
        super().__init__(cmd, 0)
        self.stalled = True
        self.out_of_memory = False
        self.watch = record
        self.silence_s = 0.0

    def __str__(self) -> str:
        return self.watch.sentence()


def run(args: Sequence[str], kind: str, *, log: Path, outputs: Sequence[str] = (), window_s: float | None = None,
        **kwargs) -> subprocess.CompletedProcess:
    """`args` to the end under the watch (no clock), stdout and stderr appended to `log` (watched); raises
    WatchStopped when the watch stops it. Memory stops come through as before (MemoryExpired). `window_s`: tests
    only (the kind's measured window otherwise)."""
    from meshpipeline.sandbox.safe_exec import StoppedByWatch, run_guarded
    cw = PW.ChildWatch(None, kind, logs=[log], outputs=list(outputs), window_s=window_s,
                       watched=Path(str(args[0])).name if args else "")

    quiet = [0.0]

    def watch() -> str | None:
        verdict = cw.poll()
        quiet[0] = max(quiet[0], cw.watch.quiet_s())
        return None if verdict is None else cw.record().sentence()
    window = float(window_s) if window_s else PW.kind_of(kind).window_s
    t0 = time.monotonic()
    try:
        with Path(log).open("a") as fh:
            try:
                return run_guarded(list(args), timeout=None, stall_s=window, watch=watch, stdout=fh,
                                   stderr=subprocess.STDOUT, **kwargs)
            except StoppedByWatch:
                raise WatchStopped(list(args), cw.record(stopped="the step's process group")) from None
    finally:
        _note_quiet(Path(log).parent, kind, args, quiet[0], time.monotonic() - t0)


#: the longest quiet each watched step showed, one line a step, beside its log (the windows come down from these)
QUIET_FILE = "fill_watch_quiet.jsonl"


def _note_quiet(where: Path, kind: str, args: Sequence[str], quiet_s: float, elapsed_s: float) -> None:
    import json
    try:
        with (where / QUIET_FILE).open("a") as fh:
            fh.write(json.dumps({"kind": kind, "step": " ".join(str(a) for a in args)[-120:],
                                 "longest_quiet_s": round(quiet_s, 1), "elapsed_s": round(elapsed_s, 1)}) + "\n")
    except OSError:
        pass


__all__ = ["COMMAND_KIND", "RULE", "STAGE_KIND", "WatchStopped", "kind_of_command", "kind_of_stage", "run"]
