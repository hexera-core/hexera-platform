#!/usr/bin/env python3
"""Build the THREE-REGION deliverable shape entirely from the engine's own modules.

Nothing in this file writes a dictionary. `plan.plan_for_passages` sizes it, `native.stages` orders
every stage and renders every dict through `dicts`, and `measure`/`gates` judge the result. If any
of that has drifted from what was measured, the mesh either does not come out or does not pass.

THE ZONE-RULE CHECK IS GONE, both from here and from `plan.py`. See the note at its old call site
in `main` for the measurement: it could not return a refusal for any `--wide` or `--window` this
file accepts, and nothing in `src/` ever called it.

Run: .venv/bin/python3 -I /home/rehaan/af/engine_three.py [case dir]
"""
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")

from meshpipeline.engines.bodyfit import gates as G  # noqa: E402
from meshpipeline.engines.bodyfit import measure as M
from meshpipeline.engines.bodyfit import native as N
from meshpipeline.engines.bodyfit import plan as P

IMAGE = "us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054"
FLUID = "/home/rehaan/corintis_fitted/fluid.stl"
# REGISTERED, not the raw fit. `chip_fit.stl` is a correct model of the ECXML's SOLID stack -
# `chip_solder.3.1`'s bottom to `TIM_ASIC.1`'s top, 3.549000 mm, agreeing with the file to 0.25 nm
# at both ends - but OUR placement of it put the TIM top 19.999221 um INSIDE the plate. The
# customer's ECXML says nothing about where the chip sits relative to the plate, so that
# registration was ours and so was the overlap. `devtools/semiconductor/register_chip.py` puts the
# TIM top exactly on the plate's bottom face: one plane, which is what a conformal interface
# needs, and no 19.978 um band forcing a blockMesh row at aspect ratio 25.
CHIP = "/home/rehaan/clean_stl/chip_registered.stl"

#: Measured planes - see docs/semiconductor/CHIP_INTERFACE.md.
#: The chip's mating face AND the plate's bottom face, which are now the same plane. Measured off
#: `clean_block.stl`: 20.110178739 mm. It used to be 20.130178, the chip's top before registration.
CHIP_TOP = 0.020110178739
BAND_LO = 0.021610178
BAND_HI = 0.023110000
WIN_X = (0.01995333, 0.020758368)
WIN_Z = (0.040400, 0.041205038)
#: --wide multiplies the window in x and z, to test whether the 4-pitch result extrapolates.
def _wide(win, k):
    lo, hi = win
    return (lo, lo + (hi - lo) * k)
CHANNEL = 100.63e-6

#: How far the cell blockMesh delivers may sit from the cell this file ASKED for before the line
#: below says so. 0.1%, measured: four windows of the same part, same recipe, read against each
#: axis's own wall error - 0.99% on z cost 13.45 um on the z-normal wall while the x-normal wall
#: stayed at 1.06 um, and 1.56% on x cost 2.02 um on the x-normal wall while z stayed at 0.63.
#: A 2% bar - which is what this was - passes the 0.99%. The full table is in
#: `plan.commensurate_domain`, beside the thing that drives the error to zero.
GRID_FIT_BAR = 0.001


def _refuse_for_grid_fit(plan, *, bar: float = GRID_FIT_BAR) -> str:
    """Why this plan cannot be described by the cell it asked for, or "" when it can.

    THIS LIVES HERE AND NOT IN `plan.py` ANY MORE. blockMesh takes an integer division count, so
    the cell it builds is the domain over that count; when the two are far apart the plan's own
    target is not a description of the mesh, and quoting it is how `13.00 cells across` came to be
    published for a mesh that delivers 12.00. But the PRODUCT cannot reach that state: every plan
    in `src/` is built by `geometry.compose`, which runs `plan.commensurate_domain` on a background
    that does not depend on the domain, so `delivered_m == target_m` exactly - measured through
    `compose` on 16 Dec 2026 at 0 to 17 significant digits on all three axes, ladder and
    castellated. `plan.refuse_for_grid_fit` therefore had no caller anywhere in `src/` and is
    deleted; this file is where the state exists, because THIS WINDOW IS TYPED.

    MEASURED OVER WHAT THIS FILE ACCEPTS, 16 Dec 2026, on the real surface's own along pitch:

        --wide=0.25   x -18.750%, z +0.630%   REFUSED
        --wide=1      x  +8.333%, z +0.630%   REFUSED
        --wide=2                 z +0.630%    REFUSED
        --wide=4                 z +0.630%    REFUSED
        --wide=100 / 1e6, --plate, --plate --oneblock, --window=36.1,93.8,28.6,78.6   ""

    So an operator's window misses the cell it asked for on four of its own multipliers, which is
    why the line is still printed here. It is PRINTED and not returned: this file goes on to mesh,
    because a window that quotes the wrong cell still measures a real snap, and the figure above it
    says what the mesh will actually have.
    """
    bad = [f"{name} asked {t * 1e6:.4f} um and gets {g * 1e6:.4f} um ({e * 100:+.2f}%)"
           for name, t, g, e in plan.grid_fit() if abs(e) > bar]
    if not bad:
        return ""
    return (f"the domain does not divide onto this background, so the mesh will not have the cell "
            f"this plan asked for: {'; '.join(bad)}, against a {bar * 100:.0f}% bar. Either move "
            f"the domain onto a whole number of background cells or quote `delivered_m`")

#: The regions the deliverable is made of. A case that arrives with fewer has not had its
#: missing gates fail - it has had them silently not run, which scored ROSTER PASS.
EXPECTED_REGIONS = ("chip", "fluid", "solid")

#: The label column every line in this file is printed in: ten characters, then one space.
_COL = 10

#: THE RATE THE ROOT-MESH WALK RUNS AT, off this tree's own record of it.
#:
#: THE CHAIN IS `cell_pitch` -> `internal_faces` -> `face_geometry`, and `face_geometry` is
#: VECTORISED: one `(m, nverts, 3)` array per vertex count, gathered in blocks of
#: `measure.FACE_BLOCK`. The rate below is the row `measure.FACE_BLOCK`'s own sweep marks
#: `<- shipped`, measured 2026-12-02 in WSL (32 logical cores, 15 GB) on
#: `runs/unit_cell_100um-4across/constant/polyMesh`, 1,915,210 internal faces, best of three
#: repeats. That sweep is re-run when the block size moves - it has moved once already, from
#: 100,000 to 10,000 - so this constant is pinned to that marked row by a test instead of being
#: retyped from memory. The 20,000 faces/s in the same module is THE OLD per-face Python loop,
#: which is not in this tree any more, and about 2.5 h was ITS price for one number off the plate.
#:
#: THE STAGE IS STILL SINGLE-THREADED, which is why its start line still says so. Vectorised is
#: not parallel: nothing on this path forks, so the walk is one core whatever
#: `measure.default_workers()` reports, and a load average of 1.00 under this stage is the reading
#: to expect rather than a pool that failed.
#:
#: THIS IS THE WHOLE CHAIN'S RATE AND NOT THE ARITHMETIC'S, which is a correction. An earlier
#: value here, 5,581,206 faces/s, was `face_geometry` ALONE off a sweep whose own note says the
#: arrays were pre-loaded from .npy, so it priced the walk at a stage that is 11% of it.
#: `measure.internal_faces` measures the chain this stage actually runs, on
#: `runs/corintis_straight_baseline_100um-2across` (594,126,062-byte `faces`, 16,792,444
#: internal faces, WSL): read_faces 23.761 s + face_geometry 3.330 s + read_points 2.621 s =
#: 29.711 s, which is 565,193 internal faces/s. Four fifths of that is string tokenising in
#: Python, so the rate moves with the PARSE and not with the block size.
#:
#: AND TIME IS NO LONGER WHAT BINDS IT. See `PARSE_PEAK_PER_FACES_BYTE`: the constraint is memory.
#:
#: The estimate is printed on the START line and not in a post-mortem, because the whole cost of
#: 2026-12-02 was that this stage printed no line of its own at all. The lead watched load sit at
#: 1.00 for 35 minutes after the wall stage's start line, read the 16-worker pool as having
#: silently failed, and spent 45 minutes on a pool that had already finished. What was
#: single-threaded was this stage.
ROOT_FACES_PER_S = 565_193.0

#: PEAK RESIDENT MEMORY FOR ONE OF THESE WALKS, PER BYTE OF `faces`.
#:
#: MEASURED 2026-12-02 in WSL on the 594,126,062-byte `faces` of
#: `runs/corintis_straight_baseline_100um-2across`. `measure.internal_faces` records the peak for
#: the whole measurement as 8,271 MiB, which is 14.598x the file; an independent re-measure of
#: `ru_maxrss` in a fresh process read 14.54x. An earlier 14.30 here came from a 7.913 GiB figure
#: that the tree's own measurement does not support, so this is the tree's number and not a
#: second one beside it.
#:
#: The plate's root mesh carries a roughly 6.9 GB `faces` file, so its walk peaks at about 101 GB
#: on a box with 15 GB, against about 5.2 minutes at the rate above. So what this stage can
#: actually fail on is an OOM and not a deadline, and that is the reason the start line leads with
#: the memory and not the clock.
PARSE_PEAK_PER_FACES_BYTE = 14.60

#: Below this, a stage says nothing about whether a worker pool ran: the CPU-time evidence in
#: `_pool_finding` needs a stage long enough for a worker to have been scheduled at all.
POOL_EVIDENCE_MIN_S = 2.0

#: Below this, a rate is the clock's resolution and not a rate. Measured on the engine's own
#: 4-face fixture patch: dividing 21,708,529 interface faces by a 32 microsecond stage printed
#: `668,983,950,555 faces/s`, which is not a number anybody can use. The count still prints.
RATE_MIN_S = 0.1

#: Below this share of the wall time, the child CPU behind a stage is not a pool's.
#:
#: MEASURED, and the `workers x wall` this used to claim was not. On a real 16-worker run of the
#: wall measurement the stage left 13.87 s of child CPU over 4.68 s of wall, which is 2.97x and not
#: 16x: child CPU scales with min(workers, chunk count) and with how much of each child's life is
#: spent working, never with the worker count that was asked for. A fallback to the serial loop
#: forks nothing and leaves exactly ZERO, so a quarter of the wall time sits a factor of twelve
#: below that measured 2.97x and above zero by the whole bar, and neither a slow stage nor a busy
#: box can move the verdict across it.
POOL_CHILD_CPU_MIN_FRAC = 0.25

#: How `measure` says it fell back from its pool to one core: a module-level reader that returns
#: the reason for the LAST parallel attempt, or None. It clears on entry to each measurement, so a
#: reading always belongs to the call just made.
#:
#: SECOND CHOICE, NOT FIRST. `measure.wall_position_error` returns that same record as
#: `err["parallel_fallback"]`, read inside that function immediately after the call it describes,
#: and the per-call value is what `_pool_finding` prefers. This global is for a `measure` whose
#: return does not carry the key, which is also why it is read through `getattr`.
#:
#: AND IT IS PINNED BY A TEST. It is the only wire between this file and `measure`'s pool, and a
#: one-character typo in it reads exactly like "this `measure` has no reader": the finding quietly
#: drops to the weaker instrument and no test that monkeypatches through this constant can notice.
#: `test_a_stage_that_starts_reports_that_it_ended` asserts it names a real attribute of the real
#: module.
FALLBACK_READER = "last_parallel_fallback"


def _now() -> float:
    """CLOCK_MONOTONIC, never the time of day.

    `time.time()` steps when ntp corrects the clock, so an elapsed figure taken off it comes out
    negative or an hour long. The one honest caveat on CLOCK_MONOTONIC is that it STOPS while the
    host is suspended, and this repo has met a suspend already: a laptop slept and took a 13 h run
    with it. A stage that spans a suspend therefore under-reports by however long the host slept,
    which is the right direction for a progress line to be wrong in.
    """
    return time.monotonic()


def _cpu() -> tuple[float, float]:
    """(this process, its reaped children) CPU seconds.

    `os.times()` counts a child's CPU only once it has been WAITED FOR, and a process pool joins
    its workers as it closes, so by the time a measurement returns, its pool's CPU is in this
    total. That is what makes "no pool ran" a measurement here and not an inference from how slow
    the stage felt.
    """
    t = os.times()
    return t.user + t.system, t.children_user + t.children_system


def _secs(dt: float) -> str:
    """`220.4 s`, with a readable form beside it once the number stops being one.

    The seconds are always printed first, so one shape reads the elapsed figure out of every line
    this file ends a stage with.
    """
    if dt < 120.0:
        return f"{dt:.1f} s"
    m, s = divmod(int(dt + 0.5), 60)
    h, m = divmod(m, 60)
    return f"{dt:.1f} s ({h} h {m} m)" if h else f"{dt:.1f} s ({m} m {s} s)"


class _Stage:
    """One stage's START and END line, in the two-column format the rest of this file prints in.

    A STAGE THAT STARTS MUST REPORT THAT IT ENDED. A long stage that announces its start and not
    its end is indistinguishable from a stalled one, and on 2026-12-02 that ambiguity cost 45
    minutes of experiments on a worker pool that was working perfectly.

    So the end line is printed on the way out whatever happened. If the body raised, the line says
    the stage FAILED and how long it took, and the exception then goes through unchanged: a
    traceback under a dangling start line reads like a stall too.

    Nothing here buffers. The driver runs under `python3 -u`, and a start line sitting in a buffer
    is exactly as unreadable as one that was never printed, so every line is flushed as it goes.
    """

    def __init__(self, label: str, what: str):
        self.label, self.what = label, what
        #: the rate basis - work this stage DID - usually only known once it has done it
        self.units, self.unit, self.source = 0, "", ""
        #: a count this stage only READ, printed with its provenance and never divided
        self.shown, self.shown_unit, self.shown_source = 0, "", ""
        self.elapsed = 0.0
        self.cpu_self = self.cpu_children = 0.0
        self._t0 = 0.0
        self._c0 = (0.0, 0.0)

    def count(self, units: int, unit: str, *, source: str = "") -> None:
        """WORK THIS STAGE DID: `units` of `unit`, which the end line may divide by the elapsed.

        A RATE IS A CLAIM ABOUT WORK DONE, so only a count of what was actually processed belongs
        here. Measured 2026-12-02: the pitch stage called this with the face count off the FoamFile
        HEADER before its reader had run, and a run whose reader then refused still printed
        `pitch      done in 7.5 s, 177,175,530 faces at 23,623,404 faces/s` with
        `cell       could not be measured by either instrument` two lines under it. A count like
        that one goes to `declared`.

        `source` says where the count came from when it is not the stage's own tally.
        """
        self.units, self.unit, self.source = int(units), unit, source

    def declared(self, units: int, unit: str, *, source: str = "declared in the header") -> None:
        """A count this stage has READ BUT NOT DONE: printed with where it came from, never divided.

        It is what the start line prices the stage with, and the end line repeats it when there is
        no measured throughput to report - a refusal has still read a header, and whoever reads the
        refusal still wants to know how big the thing refused was.
        """
        self.shown, self.shown_unit, self.shown_source = int(units), unit, source

    def say(self, text: str) -> None:
        """A continuation line under this stage, in the same column as the rest of the file."""
        print(f"{'':<{_COL}} {text}", flush=True)

    def __enter__(self) -> "_Stage":
        self._t0 = _now()
        self._c0 = _cpu()
        print(f"{self.label:<{_COL}} {self.what}", flush=True)
        return self

    def __exit__(self, exc_type, exc, _tb) -> bool:
        self.elapsed = _now() - self._t0
        now = _cpu()
        self.cpu_self = now[0] - self._c0[0]
        self.cpu_children = now[1] - self._c0[1]
        if exc_type is None:
            tail = f"done in {_secs(self.elapsed)}"
            src = f" {self.source}" if self.source else ""
            if self.units and self.elapsed >= RATE_MIN_S:
                tail += (f", {self.units:,} {self.unit}{src} at "
                         f"{self.units / self.elapsed:,.0f} {self.unit}/s")
            elif self.units:
                tail += f", {self.units:,} {self.unit}{src}"
            elif self.shown:
                # READ, NOT DONE, so it is printed as a count and never as a rate.
                tail += f", {self.shown:,} {self.shown_unit} {self.shown_source}"
        else:
            tail = (f"FAILED after {_secs(self.elapsed)}: "
                    f"{exc_type.__name__}: {str(exc).splitlines()[0][:110] if str(exc) else ''}")
        print(f"{self.label:<{_COL}} {tail}", flush=True)
        return False


def _pool_finding(stage: _Stage, asked: int, err: dict | None = None) -> str:
    """Whether the wall stage ran on the pool it asked for, FROM EVIDENCE.

    Not from how slow it felt, which is what was read off the load average on 2026-12-02 and read
    wrong: the pool had finished and the 1.00 belonged to the stage after it.

    TWO INSTRUMENTS, and the measurement's own report wins when it has one, because only it can
    tell "no fork" from "no /dev/shm in the container" from "one chunk".

    THAT REPORT IS READ OFF THE RETURN, NOT OFF A GLOBAL. The wall position measurement carries it
    back as `err["parallel_fallback"]`, read inside that function immediately after the call it
    describes and with a comment saying why it has to be read there; the module global
    `measure.<FALLBACK_READER>()` is the same record a few calls later, which is the weaker of two
    sources of truth. So the returned value is preferred and the global is read only when the
    return does not carry the key at all.

    THE SECOND INSTRUMENT IS CHILD CPU TIME, and it is what answers when there is no report to
    read. `os.times()` counts a reaped child's CPU, and the parallel path solves its chunks in
    child processes and joins them, so a pool that ran leaves child CPU well above the wall time
    and a fallback leaves exactly none. HOW FAR above is not the worker count: measured on a real
    16-worker run, 13.87 s of child CPU over 4.68 s of wall, 2.97x. `POOL_CHILD_CPU_MIN_FRAC` is a
    quarter of the wall, which that measurement clears by a factor of twelve. No reading from the
    first instrument is NOT evidence that a pool ran: it also reads empty when no measurement was
    taken at all, so it is never used to make that claim.
    """
    fell = None
    # THE PER-CALL TRUTH FIRST. `in`, not `.get()`: a key that is present and None is the
    # measurement saying this call did NOT fall back, which is an answer, where a missing key is a
    # `measure` that cannot answer and is the only reason to go to the global.
    if isinstance(err, dict) and "parallel_fallback" in err:
        fell = err["parallel_fallback"]
    else:
        reader = getattr(M, FALLBACK_READER, None)
        if callable(reader):
            try:
                fell = reader()
            except Exception:  # noqa: BLE001 - a progress line may not fail the measurement
                fell = None
    if isinstance(fell, dict):
        why = fell.get("reason") or "no reason was recorded"
        err, msg = fell.get("error"), fell.get("message")
        if err:
            why += f" ({err}: {str(msg)[:80]})" if msg else f" ({err})"
        return (f"SERIAL: {asked} worker(s) were asked for and the measurement fell back to one "
                f"core: {why}")
    if asked <= 1:
        return f"{asked} worker(s) asked for, so one core is the request here and not a fallback"
    if stage.elapsed < POOL_EVIDENCE_MIN_S:
        return (f"{asked} worker(s) asked for; {_secs(stage.elapsed)} is too short to tell a pool "
                f"from one core, so nothing is claimed about which one ran")
    if stage.cpu_children <= POOL_CHILD_CPU_MIN_FRAC * stage.elapsed:
        return (f"SERIAL: {asked} worker(s) were asked for and {stage.cpu_children:,.1f} s of "
                f"child CPU was spent over {_secs(stage.elapsed)} of wall, so no pool ran and "
                f"this answer came off one core")
    return (f"{asked} worker(s) asked for and {stage.cpu_children:,.1f} s of child CPU spent over "
            f"{_secs(stage.elapsed)} of wall, "
            f"{(stage.cpu_children + stage.cpu_self) / stage.elapsed:.2f}x, so the pool ran")


def _read_binary_stl(path):
    """The triangles of a BINARY STL, as an (n, 3, 3) float64 array.

    `measure` DOES HAVE AN STL READER, so this is not here because none exists.
    `measure._stl_triangles` handles both ASCII and binary, and on this driver's own `fluid.stl`
    it returns exactly what the arithmetic below returns: both are (52334, 3, 3) float64 and
    `np.array_equal` is True, max absolute difference 0.0. The inline copy is kept only because a
    devtool should not reach for a private name. What WAS dead is the probe this read used to sit
    under, `tri = M._read_stl(FLUID) if hasattr(M, "_read_stl") else None`: `_read_stl` exists
    nowhere in the tree, so that branch could not be taken - except by a test monkeypatching that
    name onto `measure`, which is how the tests came to exercise a reader no run of this file has
    ever used. One reader, and the tests drive the one that runs.

    80-byte header, uint32 triangle count, then 50 bytes per triangle: a 12-byte normal, three
    12-byte vertices, a 2-byte attribute word. The stored normal is dropped - every consumer here
    recomputes it by Newell's method off the vertices, which is exact for a non-planar polygon
    where a stored normal need not even be unit.
    """
    import numpy as np
    with open(path, "rb") as fh:
        fh.read(80)
        n = int(np.frombuffer(fh.read(4), dtype="<u4")[0])
        raw = np.frombuffer(fh.read(50 * n), dtype=np.uint8).reshape(n, 50)
    return raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)


def _bytes(n: float) -> str:
    """A size in decimal GB/MB/KB, which is the unit this tree quotes mesh files in."""
    for unit, scale in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if n >= scale:
            return f"{n / scale:.3g} {unit}"
    return f"{n:.0f} B"


def _internal_face_count(polymesh: Path) -> tuple[int | None, int, str]:
    """How many internal faces the next stage will walk, and how big `faces` is, from HEADERS only.

    The point is to print the cost BEFORE paying it, so this may not read the mesh: parsing that
    file peaks at about `PARSE_PEAK_PER_FACES_BYTE` times its own size, which on the plate is about
    99 GB. The declared count is the first integer after the FoamFile header, `boundary` is small
    and declares each patch's own face count, and OpenFOAM writes the internal faces FIRST, so the
    difference is exactly what the walk iterates over. The file's SIZE is returned beside the count
    because it, and not the count, is what the memory estimate is measured against.

    (None, size, why) rather than an exception, because a progress line is not worth failing a
    measurement for.
    """
    polymesh = Path(polymesh)
    faces = polymesh / "faces"
    try:
        size = faces.stat().st_size
        with open(faces, "rb") as fh:
            head = fh.read(8192).decode("utf-8", errors="replace")
    except OSError as exc:
        return None, 0, f"{faces}: {exc.strerror or exc}"
    # MATCH THE HEADER'S BRACE, do not cut at the first one. Every polyMesh file this chain writes
    # carries a `note` or `arch` sub-block, and cutting at the first `}` lands INSIDE the header,
    # where `location "constant/polyMesh"` is then read as data. measure._body learned this the
    # same way.
    depth, cut = 0, -1
    for i, ch in enumerate(head):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                cut = i + 1
                break
    if cut < 0:
        return None, size, f"no FoamFile header closed inside the first 8 KiB of {faces}"
    total = None
    for tok in head[cut:].replace("(", " ").replace(")", " ").split():
        if tok.isdigit():
            total = int(tok)
            break
    if total is None:
        return None, size, f"no declared face count follows the header in {faces}"
    try:
        bnd = M.read_boundary(polymesh)
    except Exception as exc:  # noqa: BLE001 - a progress line may not fail the measurement
        return None, size, f"{polymesh / 'boundary'}: {exc}"
    internal = total - sum(nf for nf, _ in bnd.values())
    if internal <= 0:
        return None, size, (f"{total:,} faces are declared and {total - internal:,} of them are on "
                            f"the boundary, so the internal count is not readable")
    return internal, size, ""


#: How wide a wrapped line runs before it continues on the next one. Not a truncation: nothing is
#: dropped at this width, it is where a continuation begins.
WRAP_WIDTH = 118


def _say(text: str, *, indent: int = _COL + 1) -> None:
    """One line of this file's column format, WRAPPED rather than cut.

    EVERY FIXED CUT IN THIS FILE WAS A FINDING LOSING ITS REASON, and the 500-division run is what
    showed it. `print(line[:200])` on the roster ended the wall-position verdict at
    `per axis against 0.2` - mid-number - and the per-axis table that is the whole reason that gate
    is per-axis had been computed, formatted and then discarded by the print. A 5.5 hour run whose
    finding was not in its output.

    Writing the net for that found three more of the same shape: a refusal's reason cut to 150
    with `return 1` underneath it, the stage-exit verdict cut to 400, and the snap verdict's reason
    cut to 160. A larger constant fixes none of them, it only moves the cut, so there is no
    constant here that can be wrong - only a width at which a line continues.
    """
    print(textwrap.fill(text, width=WRAP_WIDTH, subsequent_indent=" " * indent,
                        break_long_words=False, break_on_hyphens=False))


def _stage_ended(log: Path) -> bool | None:
    """Did this stage's log say it finished. None when there is no log to read.

    `End` is what every OpenFOAM utility prints on the way out, and `Finished meshing` is what
    snappyHexMesh prints as well. Anchored to the start of a line so a stage that merely mentions
    the word does not count as having finished.
    """
    try:
        t = log.read_text(errors="replace")
    except OSError:
        return None
    return bool(re.search(r"^(End|Finished meshing)", t, re.M))


def main(argv) -> int:
    case = Path(argv[1] if len(argv) > 1 else "/home/rehaan/af/eng3")
    k = next((float(a.split("=")[1]) for a in argv if a.startswith("--wide=")), 1.0)
    x0, x1 = _wide(WIN_X, k)
    z0, z1 = _wide(WIN_Z, k)
    # --window=x0,x1,z0,z1 IN MILLIMETRES, for an extent `--wide` cannot reach. `--wide` scales
    # the reference window from ITS OWN origin at x 19.95 mm, so no multiplier expresses the plate.
    raw = next((a.split("=")[1] for a in argv if a.startswith("--window=")), "")
    if "--plate" in argv:
        # MEASURED, NOT TYPED, and that is the whole point of this branch.
        #
        # This used to be the literal string "36.1,93.8,28.6,78.6". The fin field is 57.7019 x
        # 50.0000 mm and that window is 57.700 x 50.000, so the SIZE was measured and agrees to two
        # microns. The ORIGIN was typed, and it is 42.03 mm out along x and 11.69 mm out along z.
        # The result is 19.81% wetted, and it meshed for five hours and fifty minutes on
        # 2026-12-01 and produced a correct three-region 59,058,510 cell mesh of a fifth of the
        # part.
        #
        # The fin band matters as much as the measurement. The coolant is a manifold running y
        # 21.61 to 58.68 mm whose whole bounding box spans x -59.58 to 110.63; the fin field is the
        # bottom 1.5 mm of it and spans -5.93 to 51.77. Measured against the whole surface, this
        # would be wrong in the other direction.
        with _Stage("--plate", f"measuring the fin field off {FLUID} in the band "
                               f"{BAND_LO * 1e3:.4f} to {BAND_HI * 1e3:.4f} mm") as stg:
            lo, hi = M.surface_bounds(FLUID, band=(BAND_LO, BAND_HI), axis=1)
            raw = "%.6f,%.6f,%.6f,%.6f" % (lo[0] * 1e3, hi[0] * 1e3, lo[2] * 1e3, hi[2] * 1e3)
            stg.say(f"the fin field is {raw} mm")
    if raw:
        v = [float(t) * 1e-3 for t in raw.split(",")]
        if len(v) != 4 or v[1] <= v[0] or v[3] <= v[2]:
            print("--window takes x0,x1,z0,z1 in mm, with x1 > x0 and z1 > z0")
            return 2
        (x0, x1), (z0, z1) = (v[0], v[1]), (v[2], v[3])
    band_cell = (BAND_HI - BAND_LO) / P.DEPTH_CELLS
    y0 = CHIP_TOP - 4 * band_cell

    domain = P.Box("window", (x0, y0, z0), (x1, BAND_HI, z1))
    fine = (domain if "--nofine" in sys.argv
            else P.Box("band", (x0, BAND_LO, z0), (x1, BAND_HI, z1)))
    # THE CHIP NEEDS ITS OWN LADDER. Its slab here is 4 depth cells thick, which is ONE cell of
    # the 428.53 um background - and that is exactly how the three-region case came out with a
    # one-cell chip region: six faces, no internal faces, every stage exit 0. Two y halvings give
    # it four cells through its thickness, which is what a conduction problem through a die needs.
    chip_box = P.Box("chip", (x0, y0, z0), (x1, CHIP_TOP, z1))
    chip_halvings = (0, int(next((a.split("=")[1] for a in argv if a.startswith("--chipy=")), 2)), 0)
    # THE PLANES GO ON THE PLAN, not on the stages call. A block stack is a different mesh from
    # a uniform background - 28.1% more cells on the real plate, 109.2 GB against 85.3 - so a plan
    # that does not carry its planes prices a mesh nobody builds, and `refuse_for_memory` below
    # reads that price. `dicts.block_mesh` now refuses the disagreement outright.
    planes = () if "--oneblock" in sys.argv else (CHIP_TOP, BAND_LO)
    # THE ALONG AXIS LANDS ON THE PART, not on the channel width. The along axis is whichever one
    # is neither across (0) nor depth (1), so 2 here. `surface_lattice` fits a uniform lattice
    # through that axis's own plane set and returns None when the part has none to land on; the
    # default then stands and the line below says which happened.
    along_axis = 3 - 0 - 1
    with _Stage("lattice", f"fitting a lattice through {Path(FLUID).name}'s "
                           f"{'xyz'[along_axis]}-normal planes in the fin band") as stg:
        lat = M.surface_lattice(FLUID, along_axis, band=(BAND_LO, BAND_HI), depth_axis=1)
        stg.count(lat.get("n_planes") or 0, "plane(s)")
    along_pitch = lat.get("pitch_m")
    if along_pitch is not None:
        print(f"lattice    the part's own {'xyz'[along_axis]} features sit on a "
              f"{along_pitch * 1e6:.6f} um pitch, phase {lat['phase_m'] * 1e6:.6f} um, worst "
              f"residual {lat['residual_m'] * 1e9:.4f} nm over {lat['inlier_planes']:,} of "
              f"{lat['n_planes']:,} plane(s) carrying {lat['area_share'] * 100:.3f}% of that "
              f"axis's area. Planning the along cell onto it instead of the "
              f"{CHANNEL * P.ALONG_CELLS_PER_WIDTH * 1e6:.4f} um channel width")
    else:
        print(f"lattice    the part's {'xyz'[along_axis]} features are on no lattice, so the "
              f"along cell stays at the channel width: {lat.get('why', '')[:180]}")

    plan = P.plan_for_passages(domain, fine, CHANNEL, BAND_HI - BAND_LO,
                               across_axis=0, depth_axis=1, metal_cell_m=CHANNEL,
                               along_pitch_m=along_pitch,
                               depth_planes=planes,
                               extra=() if "--nochipfine" in sys.argv
                               else (P.Refined(chip_box, chip_halvings),))
    print("\n".join(plan.describe()))
    print("grid fit   " + ", ".join("%s asked %.4f um gets %.4f um (%+.2f%%)"
                                    % (n, t * 1e6, g * 1e6, e * 100)
                                    for n, t, g, e in plan.grid_fit()))
    print("quantised  " + ", ".join("%d cells = %.4f um (%+.3f%%)" % (k, w * 1e6, b * 100)
                                    for k, w, b in plan.width_quantisation(CHANNEL)))
    why = _refuse_for_grid_fit(plan)
    print("grid       " + (why[:140] if why else "the domain divides onto this background"))

    # THE ZONE RULE IS NOT CHECKED HERE ANY MORE, AND THE CHECK THAT USED TO BE WAS UNFALSIFIABLE.
    #
    # The rule is: no zoned surface may contain another. `plan.zones_are_separable` printed
    # "zone rule  the two zoned surfaces are separable" on every run of this file, and it was the
    # only caller it had anywhere - three product docstrings cited it as "the check" and nothing in
    # `src/` called it. Measured over every x/z this file can produce (`--wide` at 0.25, 1, 4, 100
    # and 1e6, and `--window` typed at the fin field, the 5 h 50 m window, +-1 m and a 0.2 um slit),
    # it returns "" in all nine: the coolant box and `chip_box` are built from the SAME x0, x1, z0,
    # z1, so each is trivially inside the other on those two axes, and their y bands come from
    # constants that cannot overlap - chip [19.681658, 20.110179] mm against coolant
    # [21.610178, 23.110000] mm, CHIP_TOP being 1.5 mm below BAND_LO by construction. Neither box
    # can ever contain the other, so the line said "separable" unconditionally.
    #
    # WHAT THE RULE COSTS IF IT IS EVER BROKEN, measured in image 1:bd444ec2fa19 rather than
    # quoted: two nested boxes through `dicts.snappy` and `dicts.block_mesh` on an 8,000-cell
    # background give `zoneOuter size:12802  zoneInner size:0` at exit 0 WITH THE CONTAINER
    # LISTED FIRST, and `zoneInner size:512  zoneOuter size:12290` with the pairs swapped - so
    # what loses its cells is the entry listed SECOND - where two disjoint boxes give
    # `zoneLeft size:10272  zoneRight size:10272`. It is NOT the `findCellZoneInsideWalk ... but already marked as being in zone`
    # flood the old docstring claimed (zero occurrences), and it is the CONTAINING entry that takes
    # everything, not "the later dict entry". If this file ever grows a third material, or gives
    # the chip its own x/z, the rule becomes live and a refusal has to come back with it.

    # DOES THE WINDOW CONTAIN THE PART? Nothing above asks. The resolution, grid, depth and memory
    # checks are all about the mesh, and all four passed on a window with the fin field's exact
    # SIZE at an origin 42.03 mm along x and 11.69 mm along z from where the fin field starts. (A
    # fifth, the zone rule, is counted out of this sentence because it never judged anything - see
    # the note above.) That window was 19.81% wetted, it meshed for five hours and fifty minutes, and it
    # produced a correct three-region 59,058,510 cell mesh of 20.81% of the part.
    #
    # The coolant is measured IN THE FIN BAND, not whole: it is a manifold running y 21.61 to
    # 58.68 mm and the fin field is the bottom 1.5 mm, so its whole bounding box spans x -59.58 to
    # 110.63 mm where the fin field spans -5.93 to 51.77.
    held = {}
    try:
        # THE STAGE IS INSIDE THE `try`, not around it, so a surface that cannot be read still
        # gets its end line before the refusal prints. A start line with nothing under it is the
        # defect this file is being fixed for.
        with _Stage("surfaces", f"reading {Path(FLUID).name} in the fin band and "
                                f"{Path(CHIP).name} whole"):
            held["coolant"] = M.surface_bounds(FLUID, band=(BAND_LO, BAND_HI), axis=1)
            held["chip"] = M.surface_bounds(CHIP)
    except (OSError, ValueError) as exc:
        print(f"coverage   could not read a surface: {exc}")
        return 1
    cov = P.window_inside(domain, held)
    print("coverage   " + ", ".join(f"{k}: {v * 100:.2f}% of the window inside it" for k, v in sorted(cov.items())))
    for k, (lo, hi) in sorted(held.items()):
        print(f"           {k:<8} x {lo[0] * 1e3:9.4f} to {hi[0] * 1e3:9.4f}, "
              f"z {lo[2] * 1e3:9.4f} to {hi[2] * 1e3:9.4f} mm")
    why = P.refuse_for_surface_coverage(domain, held)
    if why:
        print(f"REFUSED    {why}")
        return 1
    # MemAvailable, NOT `SC_AVPHYS_PAGES`. AVPHYS is the kernel's `free` column, which excludes
    # reclaimable page cache: on this box it read 0.5 GB while `free` reported 11 GB available,
    # and the memory refusal then killed a 317,000-cell probe that fits twenty times over. The
    # number a plan has to fit in is what the kernel will HAND BACK, which is MemAvailable.
    def _available() -> float:
        try:
            for line in open("/proc/meminfo"):
                if line.startswith("MemAvailable:"):
                    return float(line.split()[1]) * 1024.0
        except OSError:
            pass
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")

    # THE DEPTH-PLANE CHECK IS GONE from this loop and from `plan.py`, and it was refusing the
    # wrong thing. `plan.refuse_for_depth_planes` had no caller in `src/` either, and what it
    # fired on is a band the stack meshes FINER than asked: `plan.bands` rounds rows UP, so
    # `row_m <= background` and a band's cell is never coarser than the target. Measured through
    # `geometry.compose` on 16 Dec 2026 it returned a refusal for EVERY banded plan the product
    # builds - the delivered plate on both arms (a 19.978 um band at aspect 25, and the fin band's
    # 16 cells of 93.750 um where 14 of 107.143 were asked) - so wiring it would have refused the
    # mesh this route delivered on 10 Dec. Here it was reachable on exactly one arm of this file,
    # `--plate --nofine`, where it exited 1 on a fine band getting 15 cells of 100.0000 um instead
    # of 14 of 107.1301: finer again. What the stack delivers per band is printed above by
    # `plan.describe()`, band by band, with THIN marked.
    for name, fn in (("resolution", lambda: P.refuse_for_resolution(plan, CHANNEL)),
                     ("memory", lambda: P.refuse_for_memory(plan, _available()))):
        w = fn()
        _say(f"{name:<10} {w or 'fits'}")
        if w:
            return 1

    inside = ((x0 + x1) / 2, 0.5 * (CHIP_TOP + BAND_LO), (z0 + z1) / 2)
    # --layers=N reaches the layer pass, which until now nothing in this devtool could do: the
    # six mandatory addLayersControls keys went in without the path ever being run end to end.
    # `native.layers_were_added` is the only honest verdict here, because a pass that adds ZERO
    # layers on this geometry prints `Finished meshing without any errors` and exits 0.
    layers = int(next((a.split("=")[1] for a in argv if a.startswith("--layers=")), 0))
    # --layerfinal=F sets finalLayerThickness, the outermost layer as a fraction of the local
    # cell. 0.5 delivered 0.139 layers of 4; a thinner stack is the one lever untried.
    lf = float(next((a.split("=")[1] for a in argv if a.startswith("--layerfinal=")), 0.5))
    # --layermin=F sets minThickness, the minimum OVERALL stack thickness. Not the constraint
    # that binds here: at 0.1 of a cell the floor is 774 nm and even a 0.25 stack is 4.66 um.
    # The gate is maxNonOrtho, and a THINNER layer is more non-orthogonal, not less.
    lm = float(next((a.split("=")[1] for a in argv if a.startswith("--layermin=")), 0.1))
    st = N.stages(plan, zoned=(("coolant.stl", "fluid"), ("chip.stl", "chip")),
                  solid_zone="solid", inside_solid=inside, layers=layers,
                  layer_final_fraction=lf, layer_min_fraction=lm,
                  castellate="--castellate" in sys.argv)
    print(f"stages     {len(st)}: " + " -> ".join(s.name for s in st))

    # --measure-only WRITES NOTHING AND RUNS NOTHING. Everything below this branch reads the case
    # off disk - the checkMesh logs, the boundary files, the polyMesh - so the gates and the
    # measurement work unchanged over a mesh that already exists. It exists because the plate mesh
    # was finished and good and the measurement after it had to be killed for taking longer than
    # the mesh did; the alternatives were a 7 h re-mesh, or a second copy of the call sequence that
    # decides which band, which patch, which axis and which cell, and a second copy of THAT is a
    # second source of truth for what the delivered resolution IS.
    #
    # THE GUARD STARTS HERE AND NOT TWENTY LINES LOWER, which is the whole lesson. The first
    # version of it wrapped only the docker stage run, because that is the part that MESHES. The
    # `shutil.rmtree(case)` below rebuilds the case from scratch on every run, so --measure-only
    # deleted the 59,058,510 cell mesh it had been asked to measure, and every log.* beside it. A
    # guard on a read-only mode has to cover everything that WRITES, not everything that is slow.
    #: (stage name, argv[0], returncode) per stage actually run. Empty under --measure-only, which
    #: `gates.gate_stage_exits` reads as N/A and not as a pass: nothing ran, so nothing passed.
    exits: list[tuple[str, str, int]] = []

    if "--measure-only" in argv:
        print("--measure-only  nothing is written and nothing is run; "
              "the case on disk is measured as it stands")
    else:
        if case.exists():
            shutil.rmtree(case)
        (case / "constant" / "triSurface").mkdir(parents=True)
        (case / "system").mkdir(exist_ok=True)
        shutil.copy(FLUID, case / "constant" / "triSurface" / "coolant.stl")
        shutil.copy(CHIP, case / "constant" / "triSurface" / "chip.stl")
        from meshpipeline.engines.bodyfit import dicts
        for name, text in dicts.case_skeleton().items():
            (case / "system" / name).write_text(text)
        for s in st:
            if s.dict_name:
                # a region's dicts live in `system/<region>/`, so a name may carry a directory
                out_path = case / "system" / s.dict_name
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(s.dict_text)
        print("case written from the engine's own modules, no hand-written dicts")

        uid = os.getuid()
        # ONE CONTAINER PER STAGE, AND A LINE PER STAGE. The twenty stages used to be joined into
        # one shell string in one `docker run`, so this blocked on a single call for the whole
        # build: measured 6,812 s of silence between the plan and the roster on the 500-division
        # plate, which nothing in the output could tell from a hang.
        #
        # A container costs about a second to start, so twenty of them cost twenty seconds of a
        # build measured in hours. NOTHING IS CARRIED IN SHELL STATE between stages: `source
        # BASHRC` already ran per invocation, the case is a bind mount, and OpenFOAM stages talk to
        # each other only through files in it. The stages see exactly what they saw before.
        #
        # The exit codes are collected and judged by `gates.gate_stage_exits`. The chain still runs
        # every stage even after one fails, which the gate docstring explains and this file's own
        # header comment gives the reason for.
        for i, stage in enumerate(st, 1):
            cmd = f"{' '.join(stage.argv)} > {stage.log_name()} 2>&1"
            with _Stage(stage.name, f"{i} of {len(st)}: {cmd}") as stg:
                r = subprocess.run(
                    f"docker run --rm -u {uid}:{uid} -v {case.resolve()}:/case -w /case "
                    f"--entrypoint bash {IMAGE} -lc \"source {N.BASHRC}; {cmd}\"",
                    shell=True, check=False)
                exits.append((stage.name, stage.argv[0], r.returncode))
                # Printed only when it is non-zero. Twenty `exit 0` lines bury the one that
                # matters, and the gate below reports the whole set either way.
                if r.returncode != 0:
                    stg.say(f"EXIT {r.returncode}")
                # THE SECOND INSTRUMENT, and the reason there are two. Measured on the 497 chain
                # that produced a mesh which solved 20 outer iterations with zero faults: all 23
                # of its stage logs end with `End` and none holds a `FOAM FATAL`. So a good run's
                # stages do finish cleanly. But the same table shows `End` is not exit 0 - the
                # three `checkMesh` stages print it while reporting failed checks - so a utility
                # that prints `End` and still exits non-zero is a case I have no evidence about.
                ended = _stage_ended(case / stage.log_name())
                if r.returncode != 0 and ended is False and stage.argv[0] not in G.EXIT_REPORTED_NOT_GATED:
                    # BOTH instruments agree this stage is dead. Every real failure gives both: a
                    # segfault leaves neither, a FOAM FATAL prints its error and no `End`.
                    stg.say(f"DEAD: exit {r.returncode} and no End line in {stage.log_name()}. "
                            f"Stopping the chain rather than building {len(st) - i} more stage(s) "
                            f"on top of it")
                    break
                if (r.returncode != 0) != (ended is False) and ended is not None:
                    # The instruments DISAGREE, which is the case with no evidence behind it. It is
                    # printed loudly and the chain carries on, so the next run says which way this
                    # goes instead of me guessing now.
                    stg.say(f"INSTRUMENTS DISAGREE: exit {r.returncode} but "
                            f"{'an' if ended else 'no'} End line in {stage.log_name()}. Carrying "
                            f"on, because this is the one case the 497 chain gave no evidence for")

    # EVERY FINDING BELOW IS JUDGED, which it was not. These were printed in full and then
    # scored ROSTER PASS with exit 0, because only the three measurement arms reached the roster:
    # `Failed 5 mesh checks.` on two regions, a snap with 7,431 illegal faces, a blockMesh FATAL, a
    # layers pass that added nothing, a split with no region count, and one region instead of three.
    stage_vs: list = []

    # FIRST, because a stage that died explains every finding under it. This used to be unjudged
    # and unprinted: see the comment on the stage loop above.
    ev = G.gate_stage_exits(exits)
    _say(f"exits      {ev.line()}")
    stage_vs.append(ev)

    bm = (case / "log.blockMesh")
    if bm.exists():
        t = bm.read_text(errors="replace")
        print("blockMesh  " + ("FATAL: " + t.split("FATAL")[1].splitlines()[1].strip()
                               if "FATAL" in t else "ok"))
        stage_vs.append(G.gate_block_mesh(t))
    log = case / "log.snappyHexMesh"
    if log.exists():
        t = log.read_text(errors="replace")
        v = N.snappy_verdict(t)
        _say(f"snap       finished={v['finished']} illegal={v['illegal']} "
             f"cells={v['snapped_cells']} {v['why']}")
        stage_vs.append(G.gate_snap(v))
        print(f"           nested-surface flood line x{t.count('already marked as being in zone')}")
        if layers:
            assert not N.layers_were_added(t)[0], (
                "the snap pass must not add layers; they go in a post-split pass of their own")
    zf = case / "constant" / "polyMesh" / "cellZones"
    if zf.exists():
        z = N.cell_zones(zf.read_text(errors="replace"))
        print("zones      " + ", ".join(f"{k} {n:,}" for k, n in z.items())
              + f"   (sum {sum(z.values()):,})")
    # THE LAYERS ARE READ FROM THEIR OWN LOG, which is the whole point of them being their own
    # stage. Reading the snap log for them said "no layer pass ran" about a stage that had run
    # and died.
    if layers:
        inner = lf / 1.5 ** (layers - 1)
        print(f"layer dict {layers} layers, finalLayerThickness {lf:g}, minThickness {lm:g}, "
              f"expansion 1.5: stack about "
              f"{lf * (1 - 1.5 ** -layers) / (1 - 1.5 ** -1):.3f} cells per side, innermost "
              f"{inner:.4f} cells = {inner / lm:.2f}x the minimum"
              + ("" if inner > lm else "  <-- BELOW the minimum, every face will be rejected"))
    for lg in sorted(case.glob("log.addLayers.*")):
        zone = lg.name.rsplit(".", 1)[1]
        ok, why = N.layers_only_verdict(lg.read_text(errors="replace"))
        print(f"layers     {zone}: " + ("ADDED, " + why if ok else "NONE. " + why))
        stage_vs.append(G.gate_layers(zone, ok, why, requested=bool(layers)))
    sl = case / "log.split"
    if sl.exists():
        sv = N.split_verdict(sl.read_text(errors="replace"))
        print(f"split      {sv}")
        stage_vs.append(G.gate_split(sv, len(EXPECTED_REGIONS)))
    regions = sorted(p.name for p in (case / "constant").iterdir()
                     if p.is_dir() and p.name not in ("triSurface", "polyMesh",
                                                      "extendedFeatureEdgeMesh"))
    print(f"regions    {len(regions)}: " + ", ".join(regions))
    stage_vs.append(G.gate_regions(regions, EXPECTED_REGIONS))
    # ONE checkMesh PER DELIVERED REGION. `-allRegions` reads constant/regionProperties, which
    # this chain never wrote, so it warned once and checked the PRE-SPLIT root mesh - every
    # `Mesh OK` the chain ever reported was the wrong mesh.
    for region in regions:
        cm = case / f"log.checkMesh.{region}"
        if not cm.exists():
            print(f"check      {region}: no log")
            stage_vs.append(G.gate_check_mesh(region, None))
            continue
        t = cm.read_text(errors="replace")
        stage_vs.append(G.gate_check_mesh(region, t))
        if "No regionProperties" in t:
            print(f"check      {region}: WRONG MESH - fell back to the default region")
        keep = [ln.strip() for ln in t.splitlines()
                if any(w in ln for w in ("cells:", "Number of regions", "Max aspect",
                                         "non-orthogonality", "Max skewness", "Mesh OK",
                                         "Failed", "severely non-orthogonal"))]
        print(f"check      {region}: " + " | ".join(keep[:7]))
        for ln in keep[7:]:
            print(f"             {ln}")

    print()
    if (case / "constant" / "fluid" / "polyMesh").exists():
        import numpy as np
        # EVERY STAGE FROM HERE DOWN SAYS WHEN IT ENDED, and that is not decoration. On
        # 2026-12-02 the wall stage printed its start line and nothing else was printed until
        # every measurement below had finished. Load sat at 1.00 for 35 minutes after that line,
        # which was read as the 16-worker pool having silently failed, and 45 minutes went into a
        # pool that had already finished: what was single-threaded was the root-mesh pitch, which
        # printed no line of its own at all. A stage that announces its start and not its end is
        # indistinguishable from a stalled one.
        fluid_mesh = case / "constant" / "fluid" / "polyMesh"
        with _Stage("patch", f"reading the fluid_to_solid faces off {fluid_mesh}") as stg:
            p = M.patch_geometry(fluid_mesh, "fluid_to_solid")
            stg.count(len(p.centre), "faces")
        with _Stage("cad", f"reading {FLUID} and culling it to the patch's box grown 3 mm") as stg:
            tri = _read_binary_stl(FLUID)
            tlo, thi = tri.min(axis=1), tri.max(axis=1)
            keep = np.ones(len(tri), dtype=bool)
            c = p.centre
            for i in range(3):
                keep &= (thi[:, i] >= c[:, i].min() - 3e-3) & (tlo[:, i] <= c[:, i].max() + 3e-3)
            stg.count(len(tri), "triangles")
            stg.say(f"{int(keep.sum()):,} of {len(tri):,} triangles are within 3 mm of the patch "
                    f"and go to the measurement")
        # ONE CORE WAS 4.5 HOURS ON THIS PATCH, which is why this measurement had never
        # been run at plate scale: 5,387,302 faces at the measured 333 points/s, each
        # needing the exact distance to the nearest of about 1,748 candidate triangles.
        # Every point is independent of every other, so the box's cores answer the same
        # question in about a sixteenth of the time, and the answer is bit-identical
        # because the chunks and their order are unchanged.
        nw = M.default_workers()
        with _Stage("wall", f"measuring {len(p.centre):,} faces against the CAD on {nw} "
                            f"physical core(s)") as wall_stage:
            wall_stage.count(len(p.centre), "faces")
            err = M.wall_position_error(p, tri[keep], band=(BAND_LO, BAND_HI), workers=nw)
        # AND WHETHER THE POOL RAN IS REPORTED, rather than left to be read off the load average.
        # Reading it off the load average is what was done on 2026-12-02 and it was wrong: the
        # pool had finished and the 1.00 belonged to the next stage.
        #
        # `err` IS PASSED, because the measurement's own record of the fallback comes back on it as
        # `parallel_fallback`, read there immediately after the call it describes. The module global
        # says the same thing one call later and is the weaker source.
        wall_stage.say(_pool_finding(wall_stage, nw, err))
        with _Stage("across", f"counting the passages across x over {len(p.centre):,} patch "
                              f"faces") as stg:
            stg.count(len(p.centre), "faces")
            across = M.cells_across(p, 0, CHANNEL, band=(BAND_LO, BAND_HI))
        # THE CELL COMES OFF THE MESH, not off the plan. `min(plan.target_m)` is the cell that was
        # ASKED for, and feeding it here made the across arm a channel-width check wearing a
        # cell-count name: it printed 13.0000 on this very case, whose own internal face planes
        # say 8.3858 um and therefore 12. The root mesh, because a region mesh's internal faces
        # stop at every wall and its plane count mixes the channels with the fins.
        # AND THIS IS THE STAGE WHOSE SILENCE COST THE TIME, so its start line carries what makes
        # it expensive: how many faces it is about to walk, that it walks them on one core, and
        # what parsing that file PEAKS AT - which is the constraint that actually binds it now
        # that `face_geometry` is vectorised. Both figures come off this tree's own measurements;
        # see `ROOT_FACES_PER_S` and `PARSE_PEAK_PER_FACES_BYTE`.
        root = case / "constant" / "polyMesh"
        n_int, faces_bytes, why_int = _internal_face_count(root)
        if n_int:
            cost = n_int / ROOT_FACES_PER_S
            peak = faces_bytes * PARSE_PEAK_PER_FACES_BYTE
            expensive = (f"{n_int:,} internal faces declared, about {_secs(cost)} at the "
                         f"{ROOT_FACES_PER_S:,.0f} faces/s measured in WSL on the engine's own "
                         f"1,915,210-face case; MEMORY is the constraint, not time: parsing this "
                         f"{_bytes(faces_bytes)} faces file peaks at about {_bytes(peak)}, "
                         f"{PARSE_PEAK_PER_FACES_BYTE:.2f}x measured")
        else:
            expensive = f"its internal face count could not be read ({why_int})"
        with _Stage("pitch", f"walking the ROOT mesh at {root} SINGLE-THREADED: "
                             f"{expensive}") as stg:
            if n_int:
                # THE HEADER'S COUNT IS NOT WORK DONE. It prints as a count on the way out and
                # never as a rate; see `_Stage.count` for the line that made this distinction.
                stg.declared(n_int, "faces")
            pitch = M.cell_pitch(root, 0, passage_m=CHANNEL, band=(BAND_LO, BAND_HI))
            # AND A RATE ONLY IF THE WALK ACTUALLY HAPPENED. `cell_pitch` reports `faces` - the
            # internal faces it kept - only once `internal_faces` has read the mesh; a refusal that
            # never got that far carries no count at all, and the two refusals that return early
            # carry no `faces` key either.
            if n_int and pitch.get("faces"):
                stg.count(n_int, "faces", source="declared in the header")
        # TWO INSTRUMENTS FOR ONE NUMBER, because at plate scale the first one has no answer
        # available: the root mesh costs about 99 GB to read and a region mesh's planes stop at
        # every wall, where span/(planes+1) answered 14.843635 um against a truth of 7.738989 -
        # 6.78 cells across a channel whose true count is 13. The second reads the patch `p` that
        # is already loaded above for the wall position, and for an axis-aligned cell the three
        # face areas give the three edges exactly.
        with _Stage("areas", f"solving the cell from the interface patch's {len(p.centre):,} "
                             f"face areas") as stg:
            stg.count(len(p.centre), "faces")
            areas = M.cell_from_patch_areas(p)
        if pitch["pitch_m"] is not None:
            cell = pitch["pitch_m"]
            print("cell       %.4f um MEASURED: %d internal face planes over %.4f um is %d cells "
                  "(asked for %.4f um, flat over %d of %d tolerances)"
                  % (cell * 1e6, pitch["planes"], pitch["span_m"] * 1e6, pitch["cells"],
                     min(plan.target_m) * 1e6, pitch["plateau"], len(pitch["scan"])))
            if areas["cell_m"] is not None:
                # TWO INDEPENDENT READINGS AGREEING is the strongest thing we can say about this
                # number, and a disagreement is something to know before quoting either of them.
                ax = areas["cell_m"][0]
                off = (ax - cell) / cell * 100.0 if cell else float("inf")
                print(f"           cross-check: the interface patch's own face areas give "
                      f"{ax * 1e6:.4f} um, {off:+.3f}% from the plane count")
            else:
                print(f"           cross-check unavailable: {areas['why'][:150]}")
        elif areas["cell_m"] is not None:
            cell = areas["cell_m"][0]
            shares = ", ".join(f"axis {a['axis']} {a['faces']:,} faces at {a['share'] * 100:.2f}%"
                               for a in areas["axes"])
            print(f"cell       {cell * 1e6:.4f} um MEASURED from the interface patch's own face "
                  f"areas: dx = sqrt(A_y*A_z/A_x) over {areas['faces']:,} faces ({shares}), "
                  f"{areas['axis_aligned_share'] * 100:.2f}% of them axis-aligned")
            print(f"           the plane count could not answer: {pitch['why'][:140]}")
        else:
            # AND THE PLAN'S NUMBER IS NOT A FALLBACK, which is what this branch used to do. It
            # assigned the plan's own smallest target - 7.7408 um, the cell that was ASKED for -
            # and handed it to `gate_across`, which printed `PASS  cells across: 13.0000 cells
            # across a median 100.6300 um passage at a measured 7.7408 um cell` and exited 0.
            # "12 to 15 cells across the channel" is the customer's hard acceptance requirement,
            # so that line reported our own request back to us as the evidence that we had met it.
            # `gates.gate_across` says in words that the cell MUST be the pitch measured off the
            # mesh's own points, and `gates._unreadable` exists to refuse exactly this input, so
            # the None goes through and the gate refuses itself rather than being skipped.
            cell = None
            print("cell       could not be measured by either instrument")
            print(f"           planes: {pitch['why'][:130]}")
            print(f"           areas:  {areas['why'][:130]}")
            print("           the across gate is REFUSED and not judged: the only other cell to "
                  "divide a measured width by is the one the plan asked for, and that is a "
                  "request and not a measurement")
        # THE CELL REACHES THE POSITION GATE. Its per-axis arm compares each axis's wall error
        # against THAT axis's own cell, and with no cell it appended "the caller handed over
        # no cell" to every verdict and the roster came back FAIL for a reason that was not
        # about the mesh. `areas["cell_m"]` is the three delivered edges read off the
        # interface patch's own face areas; when it is None the gate refuses itself and says
        # so, which is the behaviour that was wanted and not the one that was happening.
        vs = [G.gate_position(err, areas.get("cell_m")), G.gate_across(across, cell)]
        for a, b in (("fluid", "solid"), ("chip", "solid")):
            if (case / "constant" / a).exists() and (case / "constant" / b).exists():
                # BOTH REGION MESHES ARE READ HERE, which on the plate is two 20 million face
                # boundaries, so this stage is timed like the rest and not treated as a lookup.
                with _Stage("conformal", f"comparing the {a}/{b} interface faces off both "
                                         f"region meshes") as stg:
                    con = M.conformality(case, a, b)
                    faces = con.get("faces") if isinstance(con, dict) else None
                    if isinstance(faces, tuple) and faces:
                        stg.count(max(faces), "faces")
                vs.append(G.gate_conformal(con))
            else:
                # A MISSING REGION USED TO REMOVE ITS OWN GATE. Measured: a case with
                # `regions 1: fluid` ran ZERO conformal gates and the two arms that did run
                # carried it to ROSTER PASS and exit 0, with the chip never mentioned again. A
                # roster that is SHORTER because a region is missing reads exactly like a roster
                # that is clean.
                absent = [r for r in (a, b) if not (case / "constant" / r).exists()]
                vs.append(G.Verdict(
                    f"conformal {a}/{b}", False,
                    f"region(s) {absent} are not on this mesh, so this interface cannot be "
                    f"measured and was not judged. An unjudged interface is not a conformal one"))
        vs += stage_vs
        ok, lines = G.judge(*vs)
        for line in lines:
            # WRAPPED, NOT CUT. This was `print(line[:200])`, and on the 500-division run it
            # ended the wall-position verdict at `per axis against 0.2` - mid-number, with the
            # per-axis table that is the whole reason that gate is per-axis computed, formatted
            # and discarded. A 5.5 hour run whose finding is not in its output.
            #
            # No bigger number instead of 200: that fixes this line and truncates the next longer
            # one, which is the same bug with a larger constant. Continuation lines are indented
            # to the verdict's own text so the roster still reads as a column.
            _say(line, indent=6)
        print()
        print(f"ROSTER     {'PASS' if ok else 'FAIL'}")
        # THE EXIT CODE IS THE VERDICT. `return 0` used to sit at the function's own indent,
        # outside this block and not conditioned on `ok`, so a ROSTER FAIL exited 0 - and a case
        # with no fluid region at all exited 0 having printed no ROSTER line whatsoever.
        # Nothing in this repo drives this devtool by its status today, which is exactly why a
        # silent 0 had not bitten yet: grep finds six documentation lines and two test files and
        # no shell script, no Makefile target and no `&&` chain. A verdict that lives only in
        # stdout is one nothing can be driven by, which is the thing being fixed.
        return 0 if ok else 1
    print("ROSTER     FAIL: there is no fluid region at "
          f"{case / 'constant' / 'fluid' / 'polyMesh'}, so not one gate was run and nothing about "
          f"this mesh has been judged. An unjudged mesh is not a cleared one")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
