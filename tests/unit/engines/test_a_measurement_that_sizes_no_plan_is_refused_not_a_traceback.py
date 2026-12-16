# Responsibility: A measurement that sizes no buildable plan ends the bodyfit attempt as a REFUSAL the customer can read, not as a ValueError out of drive().
# Owns: the `except ValueError` arm around `geometry.compose` in bodyfit/driver.drive, driver._refuse_plan and driver._refuse_our_surface, and which of plan.py's ValueErrors a real part can reach.
# Boundaries: the handler and the reachability. What each raise site means is plan.py's; the refusal record's shape is engines/preflight's.
"""`drive()` called `GEO.compose` inside a `try` whose only handler was `GeometryUnreadable`.

`compose` and everything under it raise **ValueError** in two dozen places, and the ones a REAL
PART reaches escaped `drive()` entirely: the attempt crashed with a bare traceback where a refusal
belongs, so a customer whose CAD measured unusually was told nothing they could act on.

WHICH ONES A MEASUREMENT CAN REACH, driven through `compose` on a surface this route reads
(12 channel walls normal to x on a 100 um pitch, a floor and a ceiling normal to y), 16 Dec 2026:

    what the part measured                        raises              what it says
    part bbox flat on y (extraction or skin)      plan.py:581 Box     box 'domain': y runs 0.0 to 0.0
    cad/scales fine field flat on z               plan.py:581 Box     box 'fine': z runs ...
    the fine field reaches past the part bbox     plan.py:744 Plan    box 'fine' ... is not inside
    scales.fine width_m NaN or negative           plan.py:1458        across_passage_m must be a
                                                                      positive finite length
    a coolant film 1.0 um thin, so a 71.43 nm     plan.py:558 Axis    y: 13 halvings is outside 0..12
      depth cell at DEPTH_CELLS=14

Each one is a MEASUREMENT: `geometry.part_box` reads the first off the coolant extraction's own
bbox record or off the staged skin, `geometry.fine_field` reads the next three off `cad/scales` or
off `measure.surface_bounds(fluid.stl)`, and the last is `fine.extent()[depth_axis] / DEPTH_CELLS`
through `halvings_for_target` against `METAL_CELL_M`. The 1.0 um film is the sharpest of them:
every reading succeeded, the part is a perfectly ordinary microchannel, and the plan that comes
out needs thirteen halvings where `Axis` allows twelve.

AND THE REST OF THE FAMILY IS PROGRAMMER ERROR, which is why this is not a blanket swallow. The
driver passes only its own constants for every literal argument, so none of
  - plan.py:1440 (cells_across under the snap floor - `cells_across_for` returns 12/13/15 only)
  - plan.py:1460, 1400, 1402 (depth_cells, metal_cell_m, tolerance - plan's own constants)
  - plan.py:698, 701, 1446 (the axes - `choose_axes` returns a permutation or GeometryUnreadable)
  - plan.py:706 (a depth plane outside the domain - `geometry.depth_planes` culls against the
    SAME domain object `_plan` is handed)
  - plan.py:713, 718, 723, 736, 1542, 1544, 1552 and geometry.py:349 (every one needs
    `surface_levels > 0`, and `driver.recipe_for` pins the level to `DEFAULT_SURFACE_LEVELS` on
    BOTH of its returns - including the baffled one)
is reachable from `drive()`'s own call. `test_the_driver_cannot_ask_for_a_level_at_all` below pins
the last of those, because it is the one a future edit would break.

THE MARKER IS `PLAN_REFUSED` AND NOT `GEOMETRY_UNREADABLE`. The second means the part's own
geometry did not say WHICH WAY ITS PASSAGES RUN - two readings that disagree - and conflating the
two makes both sentences unreadable. This is the opposite shape: every reading came back and the
plan built from them is arithmetically impossible, which is precisely what
`preflight.check_plan`'s own refusals already end an attempt with.
"""
from __future__ import annotations

import asyncio
import json
import math
import struct
from pathlib import Path

import pytest

from meshpipeline.contracts.failure_cause import FailureCause, describe, retry_can_help
from meshpipeline.engines.bodyfit import driver as D
from meshpipeline.engines.bodyfit import geometry as GEO
from meshpipeline.engines.bodyfit import measure as MEASURE
from meshpipeline.engines.bodyfit import plan as PL
from meshpipeline.engines.bodyfit import preflight as PF
from meshpipeline.engines.bodyfit import runner as R
from meshpipeline.engines.preflight import PREFLIGHT_RECORD, read_refusal

# #
# a surface the product really reads: channel walls normal to x, a floor and a ceiling normal to y
# #
PITCH = 100e-6
N_WALLS = 12
X1 = N_WALLS * PITCH
Z1 = 2.0e-3


def _quad(a, b, c, d):
    return [(a, b, c), (a, c, d)]


def _binary_stl(tris) -> bytes:
    out = bytearray(b"\0" * 80) + struct.pack("<I", len(tris))
    for t in tris:
        # NULL FACET NORMALS, as the customer's own fluid.stl stores all 52,334 of its normals.
        out += struct.pack("<3f", 0.0, 0.0, 0.0)
        for v in t:
            out += struct.pack("<3f", *v)
        out += b"\0\0"
    return bytes(out)


def _channels(path: Path, *, y1: float) -> None:
    tris: list = []
    for k in range(N_WALLS + 1):
        x = k * PITCH
        tris += _quad((x, 0.0, 0.0), (x, y1, 0.0), (x, y1, Z1), (x, 0.0, Z1))
    for y in (0.0, y1):
        tris += _quad((0.0, y, 0.0), (X1, y, 0.0), (X1, y, Z1), (0.0, y, Z1))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_binary_stl(tris))


def _rec(*, y1: float, part_lo=None, part_hi=None, width_m: float = PITCH,
         fine_hi=None) -> dict:
    """The coolant extraction record `drive` hands straight to `compose`."""
    return {"narrowest_m": PITCH,
            "volume_m3": X1 * y1 * Z1, "passages": N_WALLS, "wetted_area_m2": 0.0,
            "scales": {"fine": {"lo": [0.0, 0.0, 0.0], "hi": list(fine_hi or [X1, y1, Z1]),
                                "width_m": width_m}},
            "domain": {"bbox_min_m": list(part_lo or [-200e-6, -100e-6, -200e-6]),
                       "bbox_max_m": list(part_hi or [X1 + 200e-6, y1 + 100e-6, Z1 + 200e-6])}}


# #
# the builder-run surface `drive` uses
# #

class _Outcome:
    def __init__(self, produced_deliverable: bool, failure_marker: str, exhausted: bool) -> None:
        self.produced_deliverable = produced_deliverable
        self.terminal_value = failure_marker
        self.exhausted = exhausted


class _Run:
    def __init__(self) -> None:
        self.native_runs = 0
        self.authored = 0
        self.fences: list[str] = []

    async def fence(self, phase: str) -> None:
        self.fences.append(phase)

    def note_authoring(self) -> None:
        self.authored += 1

    def note_native_run(self, *, produced_usable_mesh: bool) -> None:
        self.native_runs += 1

    def outcome(self, *, produced_deliverable: bool, exhausted: bool = False,
                failure_marker: str = ""):
        return _Outcome(produced_deliverable, failure_marker, exhausted)


def _no_triangles(path: Path) -> None:
    """A binary STL header with a facet count of ZERO - what `surface_bounded` leaves behind when
    the extraction comes back empty, or when the write runs out of disk after the header."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytearray(b"\0" * 80) + struct.pack("<I", 0))


def _drive_a_part(tmp_path: Path, monkeypatch, *, y1: float, rec: dict, stub_skin: bool = True,
                  surface=None):
    """The REAL `drive` over a real surface, with only the CAD staging replaced.

    `GEO.compose` IS NOT STUBBED - it runs, reads the STL this writes, and raises (or does not) on
    its own arithmetic. That is the whole point: a test that monkeypatched `compose` to raise would
    pass against a handler that catches a thing no part produces.

    `stub_skin=False` leaves the REAL `cad_staging.skin_bounds` in place, so the caller's own
    `input.stl` in the workspace is read by `cad.stl_io` - which is how the blast-radius row below
    puts a staged file of ours, rather than the part, in front of the handler.
    """
    from meshpipeline.cad import fluid_volume as FV
    from meshpipeline.contracts import native_time as NT
    from meshpipeline.engines import cad_staging as CS

    cad = tmp_path / "part.step"
    cad.write_text("")
    monkeypatch.setattr(CS, "find_source", lambda ws, source_path="": cad)
    monkeypatch.setattr(CS, "cad_scale", lambda src: 1.0)
    if stub_skin:
        monkeypatch.setattr(CS, "skin_bounds",
                            lambda ws: ([-200e-6, -100e-6, -200e-6],
                                        [X1 + 200e-6, y1 + 100e-6, Z1 + 200e-6]))

    def _bounded(src, out, **kw):
        # THE SURFACE IS WRITTEN BY US. `surface_bounded` cuts the coolant out of the CAD and
        # writes `fluid.stl` into our own workspace, which is why `surface` can stand in for what
        # that write produced.
        (surface or (lambda path: _channels(path, y1=y1)))(Path(out))
        return rec

    monkeypatch.setattr(FV, "surface_bounded", _bounded)

    started: list = []
    monkeypatch.setattr(NT, "run_off_the_wall",
                        lambda *a, **k: started.append(1) or {"rc": 0})

    run = _Run()
    got = asyncio.run(D.drive(tmp_path, {}, job_id="t", publish=None, run=run))
    return got, run, started


# #
# 1. the measurements that reach a ValueError really do reach one
# #

#: Every arm is (what the part measured, the rec, the text plan.py puts in the message).
MEASURED_ARMS = [
    pytest.param(1.0e-6, _rec(y1=1.0e-6), "halvings is outside 0..12", id="a-1um-coolant-film"),
    pytest.param(300e-6, _rec(y1=300e-6, part_lo=[-200e-6, 0.0, -200e-6],
                              part_hi=[X1 + 200e-6, 0.0, Z1 + 200e-6]),
                 "empty or inverted", id="a-part-bbox-flat-on-y"),
    pytest.param(300e-6, _rec(y1=300e-6, part_lo=[0.0, 0.0, 0.0],
                              part_hi=[X1 * 0.5, 300e-6, Z1]),
                 "is not inside the domain", id="a-fine-field-outside-the-part"),
    pytest.param(300e-6, _rec(y1=300e-6, width_m=float("nan")),
                 "positive finite length", id="a-non-finite-measured-width"),
    # THE NON-FINITE BOUND, which this table did not have and which is `Box.__post_init__`'s OTHER
    # raise (plan.py:560, beside the flat-box one at 562). Measured 16 Dec 2026 through `compose`:
    # a NaN in the extraction record's own bbox and a NaN in `cad/scales`' fine field both reach
    # it, so it belongs with the measurements and not with the programmer-error family below.
    pytest.param(300e-6, _rec(y1=300e-6, part_lo=[float("nan"), -100e-6, -200e-6]),
                 "bound is not finite", id="a-non-finite-part-bbox"),
    pytest.param(300e-6, _rec(y1=300e-6, fine_hi=[X1, 300e-6, float("nan")]),
                 "bound is not finite", id="a-non-finite-fine-field"),
]


@pytest.mark.parametrize(("y1", "rec", "says"), MEASURED_ARMS)
def test_the_measurement_really_raises_a_valueerror_out_of_compose(tmp_path, y1, rec, says):
    """NOT VACUOUS, asserted first: `compose` raises a REAL ValueError on each of these, and it is
    a ValueError and not the `GeometryUnreadable` the old handler already caught. Without this row
    the refusal tests below could be passing against a part the route reads perfectly well."""
    stl = tmp_path / "fluid.stl"
    _channels(stl, y1=y1)
    with pytest.raises(ValueError) as caught:
        GEO.compose(rec, stl, cells_across=D.cells_across_for(D.DEFAULT_FIDELITY),
                    surface_levels=0, baffled=False)
    assert not isinstance(caught.value, GEO.GeometryUnreadable), (
        "this arm is already handled - it does not exercise the new handler")
    assert says in str(caught.value), str(caught.value)


# #
# 2. and the attempt is REFUSED rather than raising
# #

@pytest.mark.parametrize(("y1", "rec", "says"), MEASURED_ARMS)
def test_the_attempt_is_refused_and_does_not_raise(tmp_path, monkeypatch, y1, rec, says):
    """THE WHOLE POINT, EXECUTED. Before the handler each of these came out of `drive` as a
    traceback; the attempt crashed and the customer got no sentence at all."""
    (ok, marker, outcome), run, started = _drive_a_part(tmp_path, monkeypatch, y1=y1, rec=rec)

    assert ok is False
    assert marker == D.PLAN_REFUSED
    assert outcome.produced_deliverable is False
    assert outcome.exhausted is True
    # NOT the geometry marker: that one means the part did not say which way its passages run.
    assert marker != D.GEOMETRY_UNREADABLE
    # no mesher was started and no plan was authored - the refusal is before both
    assert started == []
    assert run.native_runs == 0
    assert run.authored == 0
    assert not (tmp_path / R.PLAN_NAME).exists()
    # the lease is handed back exactly as every other refusal on this route hands it back
    assert run.fences[-1] == "deliver builder outcome"


@pytest.mark.parametrize(("y1", "rec", "says"), MEASURED_ARMS)
def test_the_refusal_the_customer_reads_carries_the_measurement(tmp_path, monkeypatch, y1, rec,
                                                                says):
    """A refusal with no number in it tells the customer nothing, so plan.py's own sentence - the
    one naming the box, the axis and the figure that stopped it - travels into the record."""
    _drive_a_part(tmp_path, monkeypatch, y1=y1, rec=rec)

    refusal = read_refusal(tmp_path)
    assert refusal is not None, "no refusal record - the executor would report a missing mesh"
    assert refusal.gate == PF.REFUSAL_GATE
    assert refusal.cause == FailureCause.GEOMETRY_REJECTED.value
    assert says in refusal.builder_text
    assert says in str(refusal.facts.get("reason") or "")
    # a plan this route cannot size is a fact about the FILE, never about a machine of ours
    assert refusal.facts.get("ours_not_theirs") is False
    # and it is on disk as JSON the executor can actually read back
    on_disk = json.loads((tmp_path / PREFLIGHT_RECORD).read_text(encoding="utf-8"))
    assert on_disk["cause"] == FailureCause.GEOMETRY_REJECTED.value


# #
# 3. retry_can_help is the honest answer
# #

@pytest.mark.parametrize(("y1", "rec", "says"), MEASURED_ARMS)
def test_no_retry_is_started_because_none_could_help(tmp_path, monkeypatch, y1, rec, says):
    """A degenerate measurement is deterministic: the same file measures the same way, and this
    route's only retry lever makes these WORSE. `review_caused_retry` climbs `_finer`, a finer
    fidelity asks for MORE cells across the passage, which is a SMALLER target cell, which is MORE
    halvings - so saying a retry could help would spend the customer's time twice for a strictly
    worse plan."""
    _drive_a_part(tmp_path, monkeypatch, y1=y1, rec=rec)
    refusal = read_refusal(tmp_path)
    assert refusal is not None

    assert retry_can_help(refusal.cause, refusal.facts) is False
    # BOTH HALVES CARRY IT, as `_refuse_geometry` sets them, and neither is decoration. The cause
    # alone answers no - GEOMETRY_REJECTED is in `_NOT_RETRYABLE`:
    assert retry_can_help(refusal.cause, {}) is False
    # and the facts alone answer no against a cause that IS retryable, which is what makes the
    # deterministic/ladder_exhausted pair worth writing rather than inheriting:
    assert retry_can_help(FailureCause.MESH_QUALITY, {}) is True
    assert retry_can_help(FailureCause.MESH_QUALITY, refusal.facts) is False


def test_the_finer_rung_cannot_rescue_the_film(tmp_path):
    """The arithmetic behind the row above, on the arm it bites hardest: at EVERY rung of
    `FIDELITY_ACROSS` the 1.0 um film still needs more halvings than `Axis` allows, so there is no
    fidelity to climb to. Driven, not asserted from the comment."""
    stl = tmp_path / "fluid.stl"
    _channels(stl, y1=1.0e-6)
    rec = _rec(y1=1.0e-6)
    for rung in D.FIDELITY_ORDER:
        with pytest.raises(ValueError, match="halvings is outside"):
            GEO.compose(rec, stl, cells_across=D.cells_across_for(rung))
    # the depth cell is what binds, and it does not move with the fidelity at all
    assert 1.0e-6 / PL.DEPTH_CELLS < PL.METAL_CELL_M / 2 ** 12


# #
# 4. the programmer-error family stays unreachable, which is what makes the handler safe
# #

def test_the_driver_cannot_ask_for_a_level_at_all(tmp_path):
    """EVERY `surface_levels > 0` ValueError under `compose` is a programmer error only because
    `recipe_for` pins the level to zero on BOTH of its returns - including the baffled one, which
    IS still reachable from a customer brief (`preflight.check_plan` refuses that part, and it runs
    AFTER `compose`). Change either return and geometry.py:349's "level AND the pre-snap faceZone"
    becomes a customer-reachable crash that this handler would then render as a refusal, hiding it.
    """
    stl = tmp_path / "fluid.stl"
    _channels(stl, y1=300e-6)
    brief = "the walls must follow the CAD exactly - body-fitted walls, not a staircase"

    for state in ({}, {"request_txt": brief}, {"review_brief_txt": brief}):
        levels, _baffled, _why = D.recipe_for(state, tmp_path, stl)
        assert levels == D.DEFAULT_SURFACE_LEVELS == 0, (
            f"recipe_for returned level {levels} for {state!r} - geometry.py:349 and plan.py's "
            f"castellated raises are now reachable from drive() and the ValueError handler would "
            f"report a programmer error as a refusal")


@pytest.mark.parametrize(("what", "skin"), [
    pytest.param("a write that ran out of disk", b"", id="a-zero-byte-staged-skin"),
    pytest.param("a write cut short", b"\0" * 40, id="a-staged-skin-cut-short"),
])
def test_a_staged_skin_of_ours_is_not_rendered_as_the_customers_refusal(tmp_path, monkeypatch,
                                                                       what, skin):
    """THE HANDLER'S BLAST RADIUS IS `compose` AND NOTHING BESIDE IT, which is why `skin_bounds`
    and `cells_across_for` are read on the lines ABOVE the `try` rather than in the call.

    `skin_bounds` measures nothing about the plan: it reads `cad_staging._SKIN`, a file OUR OWN
    staging wrote, through `cad.stl_io` - and `StlReadError` IS A SUBCLASS OF ValueError. Evaluated
    inside the call it sat inside this handler, and a skin of ours that came out empty or cut short
    reached the customer through `failure_cause.describe` as "This geometry cannot be meshed as it
    is - the problem is in the geometry file, not our systems: the STL file is empty. Fix the
    geometry and upload it again", with `ours_not_theirs` False and `retry_can_help` no - so the
    one retry that could have fixed it was suppressed as well. Driven here, not argued.
    """
    from meshpipeline.cad.stl_io import StlReadError
    from meshpipeline.engines import cad_staging as CS

    (tmp_path / CS._SKIN).write_bytes(skin)
    raised = None
    try:
        _drive_a_part(tmp_path, monkeypatch, y1=300e-6, rec=_rec(y1=300e-6), stub_skin=False)
    except StlReadError as exc:
        raised = exc
    # ASSERTED BEFORE THE RAISE, so a regression fails saying what it did rather than what it
    # did not do: with `skin_bounds` back inside the `try`, `drive` returns a refusal instead.
    back = read_refusal(tmp_path)
    assert back is None, (
        f"{what} in a staged skin OF OURS was written as the customer's own geometry refusal "
        f"({back.builder_text if back else ''}) - skin_bounds has moved back inside the try "
        f"around compose, where StlReadError is caught as a ValueError")
    assert raised is not None, (
        f"{what} was read without complaint, so this row exercises nothing - cad.stl_io no "
        f"longer refuses it and the guard needs a skin it does refuse")


def test_the_fidelity_table_stays_above_the_snap_floor(tmp_path):
    """plan.py:1440 is the other arm the handler must not be asked to cover: it fires on a
    `cells_across` under `SNAP_FLOOR_CELLS_ACROSS`, and every rung this driver can pass is above
    it. A rung added below the floor would turn a configuration mistake into a quiet refusal."""
    for rung in D.FIDELITY_ORDER:
        assert D.cells_across_for(rung) >= PL.SNAP_FLOOR_CELLS_ACROSS


# #
# 5. and a file WE wrote is never reported as the customer's
# #

def test_a_coolant_surface_of_ours_that_cannot_be_read_is_not_their_refusal(tmp_path, monkeypatch):
    """`drive` writes `fluid.stl` ITSELF - `surface_bounded` cuts the coolant out of the CAD into
    our own workspace - and then every reader downstream reads that file and not the customer's.

    DRIVEN, 16 Dec 2026, on a zero-triangle extraction, BEFORE the read-back above the `try`:

        marker          bodyfit_plan_refused, cause geometry_rejected
        the customer    "This geometry cannot be meshed as it is - the problem is in the geometry
                        file, not our systems: /tmp/<our workspace>/constant/triSurface/fluid.stl
                        carries no triangles. Fix the geometry and upload it again."
        ours_not_theirs False, retry_can_help False

    Their file had not been read. The path in that sentence is a temp directory of ours, the fix it
    asks for is to a file with nothing wrong with it, and the refusal was final - `compose` raised
    `measure`'s ValueError from inside the handler that answers for the PART'S measurements.
    """
    (ok, marker, outcome), run, started = _drive_a_part(
        tmp_path, monkeypatch, y1=300e-6, rec=_rec(y1=300e-6), surface=_no_triangles)

    assert ok is False
    assert marker == D.SURFACE_UNREADABLE, f"{marker} - a fault in our own file is its own stop"
    assert marker != D.PLAN_REFUSED, "that marker answers for the part's measurements"
    assert started == [] and run.native_runs == 0 and run.authored == 0

    refusal = read_refusal(tmp_path)
    assert refusal is not None
    assert refusal.cause == FailureCause.NOT_BUILT.value, (
        "no mesher was started and nothing about the geometry was judged")
    assert refusal.facts.get("our_input") is True
    assert refusal.facts.get("ours_not_theirs") is True
    # the engine's own words, with OUR path reduced to the file's name
    assert "fluid.stl carries no triangles" in str(refusal.facts.get("reason"))
    assert str(tmp_path) not in refusal.builder_text, "our workspace path is not customer material"


def test_the_retry_that_could_fix_our_own_file_is_not_suppressed(tmp_path, monkeypatch):
    """The whole point of the cause, and the opposite of every other refusal on this route: the
    extraction runs again from the CAD, so a write that came back short can come good. `deterministic`
    is therefore absent, which is the one thing `retry_can_help` reads for NOT_BUILT."""
    _drive_a_part(tmp_path, monkeypatch, y1=300e-6, rec=_rec(y1=300e-6), surface=_no_triangles)
    refusal = read_refusal(tmp_path)
    assert refusal is not None

    assert retry_can_help(refusal.cause, refusal.facts) is True
    assert not refusal.facts.get("deterministic"), (
        "a file we write again from the CAD is not a deterministic arithmetic refusal")
    assert not refusal.facts.get("ladder_exhausted")


def test_the_customer_is_not_sent_to_fix_a_file_that_is_ours(tmp_path, monkeypatch):
    """THE SENTENCE ITSELF, read through the product's own renderer rather than asserted from the
    facts. `errors.FailureClass.DOMAIN_REJECTED` is the wording that was reaching them."""
    _drive_a_part(tmp_path, monkeypatch, y1=300e-6, rec=_rec(y1=300e-6), surface=_no_triangles)
    refusal = read_refusal(tmp_path)
    what, nxt = describe(refusal.cause, refusal.facts, engine="bodyfit")

    assert what.startswith("No mesh was built:"), (
        "NOT_BUILT's account asserts that no mesh exists (ACCOUNTS_DENY_A_MESH) and must keep "
        "saying so")
    assert "the problem is in the geometry file" not in what
    assert "Fix the geometry and upload it again" not in (what + nxt)
    assert "from your file" not in what, (
        "the default NOT_BUILT wording blames the upload, which is the defect one arm up")
    assert "ours" in what or "our" in what
    assert "run it again" in nxt, "a retry can help here, and the words have to say so"
    assert str(tmp_path) not in what + nxt


def test_the_surface_really_is_unreadable_so_this_is_not_vacuous(tmp_path):
    """ASSERTED BEFORE THE ARMS ABOVE MEAN ANYTHING: `compose` really does raise on this file, and
    it raises the plain ValueError the handler around it would have caught and mis-attributed."""
    stl = tmp_path / "fluid.stl"
    _no_triangles(stl)
    with pytest.raises(ValueError) as caught:
        GEO.compose(_rec(y1=300e-6), stl, cells_across=D.cells_across_for(D.DEFAULT_FIDELITY))
    assert "carries no triangles" in str(caught.value)
    assert not isinstance(caught.value, GEO.GeometryUnreadable)


# #
# 6. and a bound of ours that reads back NaN is the same fault, which raising is not
# #

def _nan_vertex(path: Path) -> None:
    """The same surface with ONE non-finite coordinate - a degenerate tessellation of ours, or a
    float32 overflow in the write. `surface_bounds` takes `min`/`max` over the vertices, so this
    does NOT raise: the NaN comes back as the bounding box."""
    tris = []
    for k in range(N_WALLS + 1):
        x = k * PITCH
        tris += _quad((x, 0.0, 0.0), (x, 300e-6, 0.0), (x, 300e-6, Z1), (x, 0.0, Z1))
    for y in (0.0, 300e-6):
        tris += _quad((0.0, y, 0.0), (X1, y, 0.0), (X1, y, Z1), (0.0, y, Z1))
    tris[0] = ((float("nan"), 0.0, 0.0), tris[0][1], tris[0][2])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_binary_stl(tris))


def _one_scale_rec() -> dict:
    """The extraction record of a part with ONE scale of passage - no `scales.fine`, which
    `geometry.fine_field` calls "what every other part in the corpus is". The fine box is then read
    off `measure.surface_bounds(fluid.stl)`: OUR OWN FILE."""
    rec = _rec(y1=300e-6)
    rec.pop("scales")
    return rec


def test_a_non_finite_bound_in_our_own_surface_does_not_raise_so_this_is_not_vacuous(tmp_path):
    """FIRST, BECAUSE THE ARM BELOW DEPENDS ON IT: a NaN vertex gets THROUGH the read-back - the
    check above it cannot see this one - and `compose` then raises on the FINE box, which on a
    one-scale part is read off this file of ours and not off anything the customer sent."""
    stl = tmp_path / "fluid.stl"
    _nan_vertex(stl)
    lo, hi = MEASURE.surface_bounds(stl)
    assert not all(math.isfinite(v) for v in (*lo, *hi)), (
        "surface_bounds raised or came back finite, so the read-back above already covers this")

    with pytest.raises(ValueError) as caught:
        GEO.compose(_one_scale_rec(), stl, cells_across=D.cells_across_for(D.DEFAULT_FIDELITY))
    assert "box 'fine'" in str(caught.value) and "not finite" in str(caught.value)


def test_a_non_finite_bound_in_our_own_surface_is_reported_as_ours(tmp_path, monkeypatch):
    """THE SECOND ARM OF THE SAME DEFECT. Driven through this `drive` on 16 Dec 2026 with the
    zero-triangle read-back in place but no finiteness check, the NaN came out as

        marker bodyfit_plan_refused, cause geometry_rejected, ours_not_theirs False,
        retry_can_help False, "the problem is in the geometry file, not our systems: box 'fine':
        x bound is not finite (nan, nan). Fix the geometry and upload it again."

    Their file was never read: that bound is `measure.surface_bounds` over OUR OWN `fluid.stl`.
    """
    (ok, marker, outcome), run, started = _drive_a_part(
        tmp_path, monkeypatch, y1=300e-6, rec=_one_scale_rec(), surface=_nan_vertex)

    assert ok is False
    assert marker == D.SURFACE_UNREADABLE, f"{marker} - a NaN in our own file is not their refusal"
    assert started == [] and run.native_runs == 0 and run.authored == 0

    refusal = read_refusal(tmp_path)
    assert refusal is not None
    assert refusal.cause == FailureCause.NOT_BUILT.value
    assert refusal.facts.get("our_input") is True
    assert refusal.facts.get("ours_not_theirs") is True
    assert "non-finite bound" in str(refusal.facts.get("reason"))
    assert "x nan to nan" in str(refusal.facts.get("reason")), refusal.facts.get("reason")
    assert str(tmp_path) not in refusal.builder_text

    what, nxt = describe(refusal.cause, refusal.facts, engine="bodyfit")
    assert "the problem is in the geometry file" not in what
    assert "Fix the geometry and upload it again" not in (what + nxt)
    assert retry_can_help(refusal.cause, refusal.facts) is True
