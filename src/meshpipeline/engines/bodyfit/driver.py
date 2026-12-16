# Responsibility: Build a body-fitted mesh for one Builder attempt with no model in the loop: stage the part, read the coolant, compose the plan, run the mesher, report the outcome.
# Boundaries: deterministic. It authors nothing a model could get wrong, and it publishes nothing itself - what the user reads comes through finalize's output and the manifest.
# Collaborates with: agents/builder/invoke.py (calls drive through spec.build_driver), engines/bodyfit/geometry.py and runner.py.
"""One attempt, start to finish, with every number read off the part.

THE ORDER MATTERS AND EACH STEP CAN REFUSE.

  1. find the CAD. The coolant is the space INSIDE the part, so there has to be a solid to cut it
     out of; `input.stl` is a preview of the outside skin and the coolant is not in it.
  2. cut the coolant out, measured: its volume, how many connected passages it is, its narrowest
     width and its scale split. Nothing here is declared by the user.
  3. compose the plan (`geometry.compose`), which is where the across axis, the depth axis, the
     along pitch and the depth bands are read off the surface. A part whose own geometry does not
     say which way its passages run is REFUSED here rather than meshed across their length.
  4. price it against the machine (`preflight.check_plan`). Under about 6.5 cells across a passage
     the snap stops working - measured, at 3.23 across the run reported `Finished meshing with 25
     illegal faces` AND EXITED 0 - so a plan that coarse is refused instead of run.
  5. run the chain where OpenFOAM is, off the WALL of the machine it is on rather than a guessed
     time limit (`contracts/native_time.run_off_the_wall`).

A RETRY A REVIEW ASKED FOR IS MESHED FINER. The build is deterministic, so the same inputs rebuild
exactly the mesh the review just rejected. This route's lever is the across-channel count, which is
the number the whole plan is sized from.
"""
from __future__ import annotations

import asyncio
import logging
import math
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from meshpipeline.engines.bodyfit import gates as GATES
from meshpipeline.engines.bodyfit import plan as PLAN

if TYPE_CHECKING:
    from meshpipeline.agents.builder.driver_run import BuilderDriverRun
    from meshpipeline.contracts.event_stream import ExecutionEventPublisher

logger = logging.getLogger(__name__)

#: Failure markers this driver ends an attempt with (the run record carries them).
NO_SOURCE = "bodyfit_source_missing"
NO_COOLANT = "bodyfit_no_coolant"
GEOMETRY_UNREADABLE = "bodyfit_geometry_unreadable"
PLAN_REFUSED = "bodyfit_plan_refused"
BUILD_FAILED = "bodyfit_build_failed"
#: OUR OWN coolant surface could not be read back, which is not any of the four above: the
#: customer's file was never the thing that failed and a second attempt may well write a good one.
SURFACE_UNREADABLE = "bodyfit_surface_unreadable"

#: The coolant surface, under the name `dicts` and `native.stages` expect beside the case.
FLUID_STL = "fluid.stl"
DOMAIN_STL = "domain.stl"
SURFACE_DIR = "constant/triSurface"

#: How many cells across the channel each mesh fidelity asks for, and the ladder a review-caused
#: retry climbs.
#:
#: EVERY RUNG IS A PLAN CONSTANT AND NOT A NUMBER TYPED HERE, and that is the whole point of the
#: table. `gates.ACROSS_FLOOR` refuses a DELIVERED mesh under 12 cells across, so a fidelity that
#: asked for fewer would build for hours and then be refused by this engine's own gate for doing
#: exactly what it was told - which is the failure this route has already paid for twice, once on
#: a cell budget and once on a patch name. The rungs are therefore the floor, the target and the
#: ceiling the plan module itself declares. `plan.SNAP_FLOOR_CELLS_ACROSS` (6.5) is lower still
#: and is NOT a rung: it is where the snap stops working at all, measured, and nothing should be
#: asked for between it and the gate's floor.
FIDELITY_ACROSS: dict[str, int] = {"draft": int(PLAN.FLOOR_CELLS_ACROSS),
                                   "standard": int(PLAN.TARGET_CELLS_ACROSS),
                                   "max": int(PLAN.CEILING_CELLS_ACROSS)}
FIDELITY_ORDER: tuple[str, ...] = ("draft", "standard", "max")
DEFAULT_FIDELITY = "standard"

#: THE DEFAULT PATH ASKS FOR NO SURFACE LEVEL, AND THAT IS A DECISION WITH A PRICE BEHIND IT.
#:
#: It was an accident until now. `geometry.compose` has taken `surface_levels` since the route was
#: written, this driver never passed it, so `plan.castellated` was False on every job the product
#: could run and `payload["castellate"]` was a constant False with a comment above it saying the
#: value "comes from the plan". It did; the plan could not say anything else.
#:
#: Zero is still the answer, for a COST reason and not a block. Measured 14 Dec 2026 on the real
#: customer surface: castellation with no ladder runs, snaps and splits, and it is the only recipe
#: on this route that has ever moved this part's wall off an axis (16.3004% off-axis against the
#: CAD's 18.4205%, wall 0.227195 um against the shipped recipe's 10.903432 um).
#:
#: THE PRICE, AND THIS IS THE ONE TABLE - `plan.CASTELLATED_PLATE_PRICE` carries it, this module,
#: `native.stages`, `dicts` and `plan.castellated_cells` all quote THAT, and
#: `test_the_castellated_plate_price_is_one_table` re-derives every row through the product's own
#: arithmetic. Two tables used to stand in this tree and neither was reproducible: see that
#: constant for which was which and how each was derived.
#:
#: The derivation: `geometry.compose(rec, corintis_fitted/fluid.stl, surface_levels=N)` with the
#: DELIVERED plate's own extraction record, read back from its `bodyfit_plan.json` of 10 Dec 2026.
#: Level 0 through the same call reproduces that run's own 69,704,256 cells exactly, which is what
#: says the domain is the right one.
#:
#:     levels   total cells   vs the ladder   peak at PEAK_BYTES_PER_CELL
#:       0       69,704,256       1.00x            112.2 GB
#:       2      292,218,807       4.19x            470.5 GB
#:       3      289,315,193       4.15x            465.8 GB
#:       4      345,840,914       4.96x            556.8 GB
#:       5      462,301,518       6.63x            744.3 GB
#:
#: Every level is over the one-hour mesh budget, and what `preflight.check_plan` then says about
#: each, against every machine `contracts/mesh_machine` can give this route (usable GiB, so already
#: net of the 10% the OS and the runner keep) and MEMORY_MARGIN on top:
#:
#:     levels    Cloud Run  hm-8  hm-16  hm-32  hm-64  m1-ultramem-40 (928.7 GB)
#:       0         refused   ref    ref   RUNS   RUNS   RUNS
#:       2         refused   ref    ref    ref    ref   RUNS
#:       3         refused   ref    ref    ref    ref   RUNS
#:       4         refused   ref    ref    ref    ref   RUNS
#:       5         refused   ref    ref    ref    ref   refused (930.4 needed)
#:
#: so the castellated recipe runs on exactly ONE of the six, and only below level 5. On top of that
#: `native.stages` carries the measured checkMesh verdicts, which only two of the six built arms
#: pass. So it is a route that can be ASKED FOR and is priced honestly when it is -
#: `Plan.castellated_cells` prices it by wetted area and `preflight` refuses it against the machine
#: the job actually got, before a mesher starts - and it is not a route this driver picks on its
#: own.
#:
#: HOW TO ASK: say so in the brief AND have a wall that needs it. `engine_fallback.wall_fit_request`
#: reads a required wall fit out of the customer's own words, the same reader `fitness.recommend`
#: uses to choose this engine for a brief that requires one. A brief that required a body-fitted
#: wall and then got the ladder is what 14 December was. But the WORDS are not sufficient on their
#: own - see `surface_levels_for` and `OFFAXIS_FLOOR_PCT`: a part with no angled wall pays the
#: castellated price for a wall it does not have.
DEFAULT_SURFACE_LEVELS = 0

#: The levels a brief that REQUIRES a body-fitted wall earns.
#:
#: 3 BECAUSE IT IS THE CHEAPEST AND NOT BECAUSE IT IS THE FINEST - the level is a COST knob and the
#: wall cell is the same at every one of them: `compose` reads a 7.5571 x 845.4286 x 99.9997 um
#: wall cell and 13.0000 cells across the 98.2422 um passage at levels 2, 3, 4 and 5 alike. What
#: moves is the price, and it is not monotonic - the table above has 3 at 289,315,193 cells against
#: 2's 292,218,807 and 4's 345,840,914, because more levels buys a coarser background (cheaper) and
#: pays for a thicker buffer shell at a finer cell (dearer), and the two cross between 3 and 4.
#: Arms D3 and D4 also build the SAME WINDOW MESH cell for cell - 108,312 cells, 363,692 faces and
#: 148,065 points in both logs - so trading a level against the background size costs nothing at
#: window scale and 56.5 million cells at plate scale.
#:
#: `plan_castellated` states the upper bound: `wall_cell * 2 ** levels` has to fit inside the
#: domain on every axis, and on this part the depth axis binds.
BODY_FITTED_SURFACE_LEVELS = 3

#: HOW MUCH ANGLED WALL A PART HAS TO HAVE BEFORE BODY-FITTING IT IS WORTH ANYTHING, as a share of
#: wetted area more than `measure.AXIS_TOL_DEG` off every axis.
#:
#: IT IS `gates.ANGLE_MEANINGFUL_PCT` AND NOT A NEW NUMBER, deliberately, because the two decisions
#: have to agree. Below that share `gates.gate_angle` answers N/A - "there is no angled wall to
#: flatten and this window cannot judge it" - so a route that castellated under this floor would
#: pay the castellated price to produce a wall its own gate then declines to judge. The engine
#: would be buying something the product cannot tell it got.
#:
#: WHAT THE WORDS ALONE COST, measured through `geometry.compose` at levels 0 and 3 on a simple
#: axis-aligned part - 289 straight rectangular channels, 100 um wide on a 200 um pitch, 1.5 mm
#: deep and 50 mm long in a 57.7 x 1.5 x 50 mm field, so the plate's own scale with every face on
#: an axis:
#:
#:     levels   total cells   peak        cells across the 100 um passage   off-axis share
#:       0       60,498,724    97.40 GB              13.0000                   0.0000%
#:       3       82,861,174   133.41 GB              13.0000                   0.0000%
#:
#: 1.370x the cells and 36.0 GB more peak for the same resolution and the same wall, because
#: `plan_castellated` prices by wetted area and a shell factor and has NO TERM for how much of the
#: wall is angled - the multiple is paid whether or not there is an angle to fit. The real plate
#: pays 4.151x for 18.4205% of CAD it genuinely cannot staircase; this part pays 1.370x for
#: 0.0000%. (The refuter's figure for this was "4.15x the cells for nothing": 4.151x is the plate's
#: own ratio and the penalty on an axis-aligned part at plate scale measures 1.370x. Real, smaller.)
#:
#: Measured on the real customer coolant with the same instrument, for the other side of the line:
#: 16.7026% off-axis over the whole surface, 17.1442% inside the fine band, 7.7783% inside the fine
#: box. Every window of it is more than sixteen times this floor, so the plate's verdict does not
#: depend on which window the share is read over - which is why `surface_levels_for` reads the
#: whole surface and does not need the band, which is not known until `compose` has run.
OFFAXIS_FLOOR_PCT = GATES.ANGLE_MEANINGFUL_PCT


def _finer(fidelity: str) -> str:
    """The next fidelity up, or "" when there is none left to climb to."""
    try:
        i = FIDELITY_ORDER.index(fidelity)
    except ValueError:
        return DEFAULT_FIDELITY
    return FIDELITY_ORDER[i + 1] if i + 1 < len(FIDELITY_ORDER) else ""


def _coarser(fidelity: str) -> str:
    """The next fidelity DOWN, or "" when there is none left to give up.

    `_finer` has always existed, for a review that asks for more. Nothing could say what there was
    less of, which is why a size refusal could only offer a rung by name and offered the wrong
    one.
    """
    try:
        i = FIDELITY_ORDER.index(fidelity or DEFAULT_FIDELITY)
    except ValueError:
        return ""
    return FIDELITY_ORDER[i - 1] if i > 0 else ""


def cells_across_for(fidelity: str) -> int:
    return FIDELITY_ACROSS.get(fidelity or DEFAULT_FIDELITY, FIDELITY_ACROSS[DEFAULT_FIDELITY])


def offaxis_pct_of(fluid_stl) -> float | None:
    """How much of this part's wetted area is angled off every mesh axis, or None when unreadable.

    ONE READER FOR TWO DECISIONS. `surface_levels_for` asks it to decide whether body-fitting this
    part would buy anything, and `drive` asks it for `preflight.check_plan`, which refuses a plan
    whose angled wall the shipped lattice cannot keep (`preflight.refuse_for_angled_wall`). Two
    calls of `measure.surface_offaxis_share` and not one shared value, deliberately: it costs
    0.106 s on the customer's 52,334-triangle coolant against a 3.874139 h mesh, and the price of a
    cached share is a second answer to the same question that can go stale.

    None IS UNREADABLE AND IS NOT ZERO. A surface this route could not measure is not evidence of a
    part with no angled wall; both callers treat None as "this says nothing" rather than as a pass.
    `geometry.compose` refuses an unreadable surface on its own next.
    """
    if fluid_stl is None:
        return None
    from meshpipeline.engines.bodyfit.measure import surface_offaxis_share

    try:
        return surface_offaxis_share(fluid_stl)
    except (OSError, ValueError) as exc:
        logger.info("bodyfit: the coolant surface's angle could not be read (%s), so neither the "
                    "recipe nor the pre-flight can read it", exc)
        return None


def surface_levels_for(state, workspace=None, fluid_stl=None) -> tuple[int, str]:
    """How many snappy surface levels this attempt asks for, and WHY, in one sentence.

    TWO CONDITIONS, NOT ONE: the brief has to REQUIRE a body-fitted wall AND the part has to HAVE
    an angled wall. Either alone is the wrong answer.

    THE BRIEF, because castellation is the only recipe measured to deliver a body-fitted wall and
    `spec.delivered_mesh.walls` says this engine delivers one. An engine whose declaration says
    "body-fitted" and whose default recipe delivers a wall 100.0000% axis-aligned is telling the
    customer the wrong thing in the one field `fitness.recommend` reads, and 14 December is what
    that costs: the recommendation flipped to this engine on the turn the customer wrote the words,
    and every attempt the budget allowed later they were told their cells were badly shaped. How
    many that is, is `builder.settings.BUILDER_MAX_TOTAL_ATTEMPTS` and nothing here should restate
    it - 3 at the shipped default (`MAX_BUILDER_RETRIES` 1) and 5 on the stack this was measured on,
    where the containers carry `MAX_BUILDER_RETRIES=3`. The "four 2.4 h attempts" this note used to
    quote is `1 + MAX_BUILDER_RETRIES` at the deployed value, which is neither the setting nor the
    product's own ceiling, and it read as a fact about the route when it is a fact about one
    environment's configuration.

    AND THE PART, because the price is paid whether or not there is an angle to fit.
    `plan_castellated` prices by wetted area and a shell factor and has no term for the wall's
    angle, so an axis-aligned part asking for a body-fitted wall pays 1.370x the cells and 36.0 GB
    more peak for a wall it already had - measured, see `OFFAXIS_FLOOR_PCT`. Worse than wasteful:
    under `gates.ANGLE_MEANINGFUL_PCT` the product's own angle gate answers N/A, so nothing would
    even be able to say the castellation delivered anything. A part a staircase already fits gets
    the staircase, and the reason says so in the words the customer used.

    THE SHARE IS THE PRODUCT'S OWN INSTRUMENT, `measure.surface_offaxis_share`, over the whole
    coolant surface - the same `offaxis_share` the angle gate judges a delivered mesh with, so the
    two cannot drift. Whole surface and not a band, because the band is not known until `compose`
    has run and this choice has to be made before it; on the real plate the whole surface reads
    16.7026% against the fine band's 17.1442% and the fine box's 7.7783%, all three more than
    sixteen times the floor, so the window does not change the verdict.

    `fluid_stl` UNREADABLE OR ABSENT DOES NOT SILENTLY STAIRCASE A BRIEF THAT ASKED: with no
    surface to measure the brief decides alone, which is the behaviour before this check existed.
    Refusing on an unreadable surface is `geometry.compose`'s job and it runs next.

    The reason travels with the number because both go in the log and in the plan's facts: a run
    that castellated and a run that did not must be distinguishable afterwards without re-deriving
    anything.

    THE STATE IS AUTHORITATIVE AND THE WORKSPACE IS THE FALLBACK, in that order, which is the order
    `attempt._context_files` sets up: it regenerates `request.txt` and `review_brief.txt` from state
    on every attempt precisely because a carried-forward workspace can speak for another one. The
    files are read only when state carries nothing, so a driver called with a bare state still sees
    what the customer wrote.
    """
    from meshpipeline.pipeline.engine_fallback import wall_fit_request

    def _say(key: str, fname: str) -> str:
        v = ""
        try:
            v = str((state or {}).get(key) or "")
        except AttributeError:          # a state that is not a mapping says nothing
            v = ""
        if v.strip() or workspace is None:
            return v
        try:
            return (Path(workspace) / fname).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    want = wall_fit_request(_say("request_txt", "request.txt"),
                            _say("review_brief_txt", "review_brief.txt"))
    if want != "body-fitted":
        return DEFAULT_SURFACE_LEVELS, (
            "no body-fitted wall was required in the brief, so this plan takes the shipped "
            "refineMesh ladder and no surface level. That wall is axis-aligned: the ladder "
            "subdivides the lattice and nothing snaps off it")
    share = offaxis_pct_of(fluid_stl)
    if share is not None and share < OFFAXIS_FLOOR_PCT:
        return DEFAULT_SURFACE_LEVELS, (
            f"the brief requires a {want} wall and this part does not have one to fit: "
            f"{share:.4f}% of its wetted area points more than {GATES.ANGLE_AXIS_TOL_DEG:g} "
            f"degrees off every axis, against a floor of {OFFAXIS_FLOOR_PCT:g}%. Its walls are "
            f"already on the lattice, so the shipped refineMesh ladder puts the mesh ON them and "
            f"castellating would cost about 1.4x the cells for a wall that is already fitted - "
            f"and under that floor the angle gate itself answers N/A, so nothing could even "
            f"confirm it had been delivered")
    said = (f"{share:.4f}% of its wetted area is off-axis" if share is not None
            else "its angle was not readable here")
    return BODY_FITTED_SURFACE_LEVELS, (
        f"the brief requires a {want} wall and this part has one to fit ({said}, against a floor "
        f"of {OFFAXIS_FLOOR_PCT:g}%), so the local refinement is snappy's own castellation at "
        f"level {BODY_FITTED_SURFACE_LEVELS} and there is no refineMesh ladder - the only recipe "
        f"measured to put this part's wall off an axis")


def recipe_for(state, workspace=None, fluid_stl=None) -> tuple[int, bool, str]:
    """WHICH of the two body-fitting recipes this attempt gets: (levels, baffled, why).

    `surface_levels_for` answers whether this attempt has EARNED a body-fitted wall - the brief
    requires one and the part has an angle to fit - and that question is unchanged. This answers
    WHICH mechanism delivers it, and the answer is the pre-snap faceZone, not castellation.

    THE TWO ARE BOTH MEASURED AND ONE IS FREE. Castellation reaches the wall by building a finer
    shell: `CASTELLATED_PLATE_PRICE` puts the plate at 289,315,193 cells at its cheapest level,
    4.151x the delivered 69,704,256, and `preflight.check_plan` then allows it on exactly one of
    the six machines `contracts/mesh_machine` can give this route. The baffle recipe reaches the
    same wall on the lattice the ladder already builds: ONE extra `topoSet` stage before the snap,
    filling the interface faceZone that every delivered run left declared and empty, and
    `createZoneBaffles` then has faces to attract. Measured on the delivered plate's own lattice,
    control arm against the 8-rank baffled arm this wires: 246,624 cells / 766,016 faces / 273,456
    points IN AND OUT OF BOTH - ZERO extra cells - and a wall that keeps 35.68% of the CAD's
    off-axis area at the 10 degree test (11.1273% of the arm's own wetted area off-axis over the
    CAD's 31.1901% in the same box) where the staircase keeps 0.0000%.

    THE SPLIT AND THE WALL DISTANCE, with the arm each one is from, because this paragraph quoted
    the control's split as the baffled arm's and quoted a median neither arm has. The baffled arm
    (/home/rehaan/cust/rbz/baf) splits 144,955 fluid + 101,669 solid with a 35,564-face interface,
    conformal to 1.4304896e-17 m with its area equal to 1.9594542e-16 relative; the control
    (rbz/ctl) is 144,938 + 101,686 with 35,541 at 1.3877788e-17 m. And the wall sits 8.555 um from
    the CAD against the staircase's 17.811 um - 2.08x closer, not 45x - on the area-weighted mean
    of `measure.wall_position_error` over the whole `fluid_to_solid` patch, p95 11.925 um against
    39.937 um. The MEDIAN of that patch is sub-nanometre on both arms and favours the staircase
    (3.842e-14 m against 1.116e-13 m), so it is not the figure to quote: the axis-parallel majority
    of the patch is on the CAD either way, and what a conjugate case feels is an area integral.

    SO THE LEVELS ARE NOT WHAT A BODY-FITTED ASK BUYS ANY MORE. `BODY_FITTED_SURFACE_LEVELS` and
    `plan.plan_castellated` stay exactly as they are and stay reachable - a caller that asks
    `compose` for a level still gets the castellated plan, priced and refused by the same
    machinery - but the route no longer spends 4.151x the cells on a mechanism the cheaper one
    already delivers.

    AND IT IS NOT FREE OF CONSEQUENCE, which is the part the customer has to decide. The arm this
    wires - `dicts.BAFFLED_MAX_BOUNDARY_SKEWNESS` with the volume-ratio and face-weight brakes
    released - is REFUSED, by TWO gates and not one, and `preflight.refuse_for_wall_fit` answers
    with both of them BEFORE a mesher starts: nothing this function returns `baffled=True` for
    reaches `runner.write_plan`, so no plate is meshed for 5.00 h to earn the refusal.

    THE RANK COUNT MOVES THE MARGIN, NOT THE VERDICT, and that is a correction: this paragraph said
    "the refusal is the RANK COUNT's and not the recipe's" and the serial arm refutes it. At the 8
    ranks `native.mesh_ranks` returns (/home/rehaan/cust/rbz/baf) the interface is seven faces of
    35,564 per region at 5.74151166835 (fluid) / 5.73983714137 (solid) - 1.4353779x checkMesh's
    hard 4.0 - and the same plan through the same stages serially (rbz/rser) is four faces of
    35,549 at 4.09397225225 / 4.12261148536, arm q10's numbers to all twelve digits, which is
    1.0234931x the same bar and `Failed 1 mesh checks.` on both regions just the same. Serial does
    not clear it; it clears it by less.

    AND THE GATE THAT DECIDES IS THE ANGLE ONE, 2.18x away where the skew bar is 1.44x away, which
    is why no setting of this recipe is deliverable: `gates.ANGLE_RETENTION` asks for 80% of the
    CAD's angled wall and the whole family tops out at 36.6623% (`preflight.BAFFLED_KEPT_BEST`,
    this arm in the fine box's own depth band; 35.6758% over the whole patch, which is the figure
    quoted above), while the only arm checkMesh passes keeps 19.1074%. That refusal travels;
    nothing here moves a bar to avoid it.

    `surface_levels_for` IS CALLED WITH ALL THREE ARGUMENTS and that is deliberate: the two-
    condition test is only two-condition if the coolant surface actually reaches it.
    """
    levels, why = surface_levels_for(state, workspace, fluid_stl)
    if levels <= DEFAULT_SURFACE_LEVELS:
        return levels, False, why
    return DEFAULT_SURFACE_LEVELS, True, (
        why.replace(
            f"the local refinement is snappy's own castellation at level "
            f"{BODY_FITTED_SURFACE_LEVELS} and there is no refineMesh ladder - the only recipe "
            f"measured to put this part's wall off an axis",
            "the interface faceZone is filled before the snap so snappy baffles it and the snap "
            "attracts the wall onto the CAD. That is the shipped refineMesh lattice with ONE extra "
            "topoSet stage and no extra cell: measured at the same cells, faces and points in and "
            "out, against castellation's 4.151x. It is refused before any mesher runs, by the "
            "angle gate on the 36.6623% of the CAD's angled wall it keeps against a floor of 80% "
            "and by the interface skewness gate on seven faces of 35,564 per region at the eight "
            "ranks this route runs, and that refusal is reported rather than avoided"))


def available_bytes(workspace) -> float:
    """The memory the plan is priced against: what one run may use of the machine THIS JOB got.

    NOT THIS PROCESS'S MEMORY. The plan composes on whatever host the builder runs on and the mesh
    is built somewhere else, so pricing against the composer's RAM prices the wrong machine in both
    directions: it admits a plan a 32 GiB Cloud Run job would be killed for, and it refuses one a
    961 GiB VM would hold. `contracts/mesh_machine` is the record of which machine the job was
    given, and `usable_gib` is its own answer for what a run may use of it - the OS, the container
    runtime and the runner keep the rest, which is a 10% share this module does not get to restate.

    No record means Cloud Run, which is what `usable_gib(None)` already answers.
    """
    from meshpipeline.contracts import mesh_machine as MM

    decision = MM.read(workspace) or {}
    machine = MM._by_name(str(decision.get("machine") or "")) if decision else None
    return float(MM.usable_gib(machine)) * (1024.0 ** 3)


def _refuse_geometry(workspace, why: str) -> None:
    """Write the refusal record the executor reads, so a geometry the route cannot read is
    reported as that and not as a mesher that crashed.

    `ladder_exhausted` RIDES WITH IT, and it has to. This is a statement about the FILE: the same
    part read again says the same thing, so a second attempt earns the identical refusal and there
    is no rung left to climb. Without it `retry_can_help` keeps the run retrying a measurement that
    cannot change.
    """
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.preflight import PreflightRefusal

    PreflightRefusal(
        gate="bodyfit_geometry", cause=FailureCause.GEOMETRY_REJECTED.value,
        builder_text=f"[BODYFIT_GEOMETRY] {why}",
        facts={"reason": why, "deterministic": True, "ladder_exhausted": True},
    ).write(workspace)


def _refuse_plan(workspace, why: str) -> None:
    """Write the refusal record for a MEASUREMENT THIS ROUTE CANNOT SIZE A PLAN FROM, so a part
    whose numbers do not make a buildable plan is reported as a refusal and not as a traceback.

    NOT `_refuse_geometry` ABOVE, and the two are not the same thing. `GEOMETRY_UNREADABLE` means
    the part's own geometry did not say WHICH WAY ITS PASSAGES RUN - `geometry.choose_axes` and
    `geometry.part_box` raise `GeometryUnreadable` for that, and the customer is told a reading
    disagreed with another. This one is the opposite shape: every reading came back and the plan
    built from them is arithmetically impossible - a box with no extent, a fine field outside the
    part, a depth cell that needs 13 halvings. Rendering the second as the first makes both
    sentences unreadable, so it keeps `PLAN_REFUSED` - the marker `preflight.check_plan`'s own
    refusals already end an attempt with, which is exactly what this is: a plan refused before any
    mesher starts.

    THE GATE IS `preflight.REFUSAL_GATE` FOR THE SAME REASON. This is the plan refusing, so it
    stands in for the gate every other plan refusal stands in for, and the classifier and the
    planner read one key for all of them.

    `deterministic` AND `ladder_exhausted` RIDE WITH IT, and here they are not belt and braces -
    see `retry_can_help`. The cause alone already answers "no retry" (`_NOT_RETRYABLE` holds
    GEOMETRY_REJECTED), and the facts answer it a second way because this route's retry lever makes
    these WORSE, not better: `review_caused_retry` climbs `_finer`, a finer fidelity asks for MORE
    cells across, which is a SMALLER target cell, which is MORE halvings. The 1.0 um coolant film
    that raises "y: 13 halvings is outside 0..12" at `standard` raises 13 at `max` too. There is no
    rung to climb.
    """
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.bodyfit.preflight import REFUSAL_GATE
    from meshpipeline.engines.preflight import PreflightRefusal

    PreflightRefusal(
        gate=REFUSAL_GATE, cause=FailureCause.GEOMETRY_REJECTED.value,
        builder_text=f"[{REFUSAL_GATE.upper()}] {why}",
        facts={"reason": why, "deterministic": True, "ladder_exhausted": True,
               # A plan this route cannot size is a statement about the FILE and the numbers read
               # off it, never about a machine we did not provision - same as every other
               # GEOMETRY_REJECTED refusal on this route.
               "ours_not_theirs": False},
    ).write(workspace)


def _refuse_our_surface(workspace, why: str) -> None:
    """Write the refusal record for OUR OWN coolant surface coming back unreadable, so a fault in a
    file WE wrote is reported as ours and stays retryable.

    NOT `_refuse_plan` AND NOT `_refuse_geometry`, and the difference is whose file failed. Both of
    those are GEOMETRY_REJECTED, which `errors.FailureClass.DOMAIN_REJECTED` renders as "the
    problem is in the geometry file, NOT OUR SYSTEMS ... Fix the geometry and upload it again" -
    true of a part whose passages do not say which way they run, and false in every clause here.
    `fluid.stl` is written by `cad.fluid_volume.surface_bounded` into this attempt's own workspace;
    when `measure` cannot read it back, what failed is OUR extraction, our write or our disk. The
    customer has nothing to fix and nothing to upload again.

    SO THE CAUSE IS `NOT_BUILT` AND `deterministic` IS DELIBERATELY ABSENT. NOT_BUILT is already
    "the engine's own preparation stopped before the native run", which is exactly this, and it is
    the one cause whose retry answer is read off the facts rather than fixed:
    `retry_can_help(NOT_BUILT, facts)` is True unless `deterministic` is set. A plan refusal IS
    deterministic - the same arithmetic over the same numbers - and this is not: the extraction runs
    again from the CAD, and a write that ran out of disk or came back short can come good. Saying
    `ladder_exhausted` here would suppress the one attempt that could fix it, which is what the
    GEOMETRY_REJECTED arm was doing.

    `our_input` IS WHAT PICKS THE SENTENCE (`contracts/failure_cause._describe`, the NOT_BUILT
    branch). Without it the customer reads "could not prepare its input from your file", which
    sends them hunting for a fault in a file that has none - the same defect the `priced_out` arm
    was added for.
    """
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.bodyfit.preflight import REFUSAL_GATE
    from meshpipeline.engines.preflight import PreflightRefusal

    PreflightRefusal(
        gate=REFUSAL_GATE, cause=FailureCause.NOT_BUILT.value,
        builder_text=f"[{REFUSAL_GATE.upper()}] the coolant surface this engine writes out of the "
                     f"CAD could not be read back: {why}",
        facts={"reason": why, "engine": "bodyfit",
               # the file that failed is one WE wrote, so the sentence must not name their upload
               "our_input": True,
               "ours_not_theirs": True},
    ).write(workspace)


async def drive(workspace, state, *, job_id: str, publish: ExecutionEventPublisher,
                run: BuilderDriverRun, source_path: str = ""):
    from meshpipeline.agents.builder.driver_run import (
        STOP_IDENTICAL_RERUN,
        STOP_REVIEWED_CASE_REPEATS,
        review_caused_retry,
    )
    from meshpipeline.cad.fluid_volume import surface_bounded
    from meshpipeline.contracts.mesh_execution import (
        note_native_pass,
        note_native_payload,
        refused_identical_rerun,
    )
    from meshpipeline.contracts.native_time import run_off_the_wall
    from meshpipeline.engines.bodyfit import geometry as GEO
    from meshpipeline.engines.bodyfit import measure as MEASURE
    from meshpipeline.engines.bodyfit import preflight as PF
    from meshpipeline.engines.bodyfit import runner as R
    # THE CAD STAGING IS A PEER AND IS NOT CLONED. `find_source`, `cad_scale` and `skin_bounds`
    # answer "which uploaded file is the part", "what makes its coordinates metres" and "how big
    # is its skin" - none of which has anything to do with how the part is then meshed, which is
    # why they sit at `engines/cad_staging.py` beside the bundles instead of inside the cut-cell
    # one. `cad_scale` in particular is load-bearing and easy to get wrong: OpenCASCADE hands back
    # millimetres whatever the file declared, and a route that forgot it asked for micron cells
    # across a 170 mm plate and burned 250 of 251 GiB before being killed.
    from meshpipeline.engines.cad_staging import cad_scale, find_source, skin_bounds

    ws = Path(workspace)
    src = find_source(ws, source_path)
    if src is None:
        logger.warning("bodyfit: no CAD solid beside %s - job_id=%s", source_path, job_id)
        await run.fence("deliver builder outcome")
        return False, NO_SOURCE, run.outcome(produced_deliverable=False, exhausted=True,
                                             failure_marker=NO_SOURCE)

    sdir = ws / SURFACE_DIR
    sdir.mkdir(parents=True, exist_ok=True)
    fluid_stl = sdir / FLUID_STL
    rec = await asyncio.to_thread(surface_bounded, src, fluid_stl, scale=cad_scale(src),
                                  kind="cad", domain_path=sdir / DOMAIN_STL,
                                  domain_patch="domain_box")
    if not rec:
        logger.warning("bodyfit: no coolant found in %s - job_id=%s", src.name, job_id)
        await run.fence("deliver builder outcome")
        return False, NO_COOLANT, run.outcome(produced_deliverable=False, exhausted=True,
                                              failure_marker=NO_COOLANT)

    # THE COOLANT SURFACE IS A FILE OF OURS, SO A FAULT IN IT IS OURS. `surface_bounded` above cuts
    # the coolant out of the customer's CAD and writes `fluid.stl` into OUR OWN workspace; every
    # reader after this point reads that file and not theirs. Read back HERE, before the `try`
    # around `compose`, for exactly the reason `skin_bounds` is read before it: `measure` raises
    # ValueError on a surface it cannot read, and inside that handler the fault in our file came
    # out as the CUSTOMER'S refusal. Driven through this `drive` on a zero-triangle extraction,
    # 16 Dec 2026, before this check existed:
    #
    #   marker          bodyfit_plan_refused, cause geometry_rejected, ours_not_theirs False
    #   the customer    "This geometry cannot be meshed as it is - the problem is in the geometry
    #                   file, not our systems: /tmp/<our workspace>/constant/triSurface/fluid.stl
    #                   carries no triangles. Fix the geometry and upload it again."
    #   retry_can_help  False - the one retry that could have fixed it was suppressed
    #
    # Their file was never read. The path in that sentence is a temp directory of ours, the fix it
    # asks for is to a file that is not at fault, and the refusal was final.
    # AND A BOUND IT READS BACK AS NaN IS THE SAME FAULT, which raising is not. `surface_bounds`
    # takes `min`/`max` over the vertices, and one non-finite coordinate in a surface of ours
    # propagates through both without an exception - so the check above passes and the NaN travels
    # into `fine_field`, which on a ONE-SCALE part (`scales.fine` absent - "what every other part
    # in the corpus is") reads the fine box off THIS FILE. Driven through this `drive` on a
    # fluid.stl of ours carrying one NaN vertex, 16 Dec 2026, with the read-back above in place:
    #
    #   marker          bodyfit_plan_refused, cause geometry_rejected, ours_not_theirs False
    #   the customer    "This geometry cannot be meshed as it is - the problem is in the geometry
    #                   file, not our systems: box 'fine': x bound is not finite (nan, nan). Fix
    #                   the geometry and upload it again."
    #   retry_can_help  False - deterministic and ladder_exhausted, both set
    #
    # An inf vertex reads the same way ("(0.0, inf)"). It is our own extraction in both, so it is
    # refused here as ours rather than reaching the handler that answers for the PART.
    try:
        lo_m, hi_m = await asyncio.to_thread(MEASURE.surface_bounds, fluid_stl)
    except (OSError, ValueError) as exc:
        # `logger.exception` keeps the traceback on our side, where this belongs.
        logger.exception("bodyfit: the coolant surface WE wrote could not be read back - "
                         "job_id=%s", job_id)
        _refuse_our_surface(ws, str(exc).replace(str(fluid_stl), FLUID_STL))
        await run.fence("deliver builder outcome")
        return False, SURFACE_UNREADABLE, run.outcome(produced_deliverable=False,
                                                      failure_marker=SURFACE_UNREADABLE)
    if not all(math.isfinite(v) for v in (*lo_m, *hi_m)):
        bad = ", ".join(f"{'xyz'[i]} {lo_m[i]} to {hi_m[i]}" for i in range(3)
                        if not (math.isfinite(lo_m[i]) and math.isfinite(hi_m[i])))
        logger.error("bodyfit: the coolant surface WE wrote reads back non-finite (%s) - "
                     "job_id=%s", bad, job_id)
        _refuse_our_surface(ws, f"{FLUID_STL} reads back with a non-finite bound ({bad})")
        await run.fence("deliver builder outcome")
        return False, SURFACE_UNREADABLE, run.outcome(produced_deliverable=False,
                                                      failure_marker=SURFACE_UNREADABLE)

    fidelity = str(state.get("effective_mesh_fidelity", "") or "") or DEFAULT_FIDELITY
    if review_caused_retry(state):
        fidelity = _finer(fidelity)
        if not fidelity:
            await run.fence("deliver builder outcome")
            return False, STOP_REVIEWED_CASE_REPEATS, run.outcome(
                produced_deliverable=False, failure_marker=STOP_REVIEWED_CASE_REPEATS)

    levels, baffled, levels_why = recipe_for(state, ws, fluid_stl)
    logger.info("bodyfit: surface_levels=%d baffled=%s - %s - job_id=%s",
                levels, baffled, levels_why, job_id)
    # READ BEFORE THE `try`, AND THAT IS THE WHOLE POINT OF THE TWO LINES. An argument evaluated
    # inside it is inside the handler's blast radius, and `skin_bounds` does not measure the part's
    # plan at all - it reads a staged file OF OURS (`cad_staging._SKIN`) through `cad.stl_io`,
    # whose `StlReadError` IS A SUBCLASS OF ValueError. Left in the call, an `input.stl` our own
    # staging wrote short came back to the customer through `failure_cause.describe` as "This
    # geometry cannot be meshed as it is - the problem is in the geometry file, NOT OUR SYSTEMS:
    # the STL file is empty. Fix the geometry and upload it again", with `ours_not_theirs` False
    # and `retry_can_help` no, so the one retry that would have fixed it was suppressed. Driven
    # through this `drive` on a zero-byte and a 40-byte skin, 16 Dec 2026:
    # `[BODYFIT_PLAN] the STL file is empty` and `[BODYFIT_PLAN] not an STL: 40 bytes ...`.
    # `cells_across_for` comes out with it so the `try` holds exactly `compose` and nothing else,
    # which is what the handler below documents and what makes its reachability argument true.
    across_cells = cells_across_for(fidelity)
    part_skin = skin_bounds(ws)
    try:
        composed = await asyncio.to_thread(
            GEO.compose, rec, fluid_stl,
            cells_across=across_cells,
            surface_levels=levels, baffled=baffled,
            skin_bounds=part_skin)
    except GEO.GeometryUnreadable as exc:
        # THE PART'S OWN GEOMETRY DID NOT SAY WHICH WAY ITS PASSAGES RUN. Refused here, before any
        # mesher starts, with the measurement that disagreed in the message - see geometry.py's
        # header for the two readings and why a guess is worse than a refusal.
        logger.warning("bodyfit: %s - job_id=%s", exc, job_id)
        _refuse_geometry(ws, str(exc))
        await run.fence("deliver builder outcome")
        return False, GEOMETRY_UNREADABLE, run.outcome(
            produced_deliverable=False, exhausted=True, failure_marker=GEOMETRY_UNREADABLE)
    except ValueError as exc:
        # THE MEASUREMENT CAME BACK AND THE PLAN IT SIZES IS IMPOSSIBLE. `compose` and everything
        # under it raise ValueError, this handler used to catch only `GeometryUnreadable`, and the
        # ones a REAL PART reaches escaped `drive` as a bare traceback - the attempt crashed where
        # a refusal belongs. Driven through `compose` on a surface this route reads, 16 Dec 2026:
        #
        #     what the part measured                      raises                 says
        #     part bbox flat on y (extraction or skin)    plan.py:562 Box        "box 'domain': y
        #                                                                        runs 0.0 to 0.0"
        #     cad/scales fine field flat on z             plan.py:562 Box        "box 'fine': z ..."
        #     part bbox NaN or inf on any axis            plan.py:560 Box        "box 'domain': x
        #       (the extraction record's own bbox, or                             bound is not
        #        the staged skin it falls back to)                                finite (nan, ...)"
        #     cad/scales fine field NaN on any axis       plan.py:560 Box        "box 'fine': z
        #                                                                        bound is not
        #                                                                        finite (0.0, nan)"
        #     the fine field reaches past the part bbox   plan.py:725 Plan       "box 'fine' ... is
        #                                                                        not inside"
        #     scales.fine width_m NaN or negative         plan.py:1475           "across_passage_m
        #       (the two-scale arm has no positivity                              must be a positive
        #        guard; the one-scale arm raises                                  finite length"
        #        GeometryUnreadable above)
        #     a coolant film 1.0 um thin -> a 71.43 nm    plan.py:539 Axis       "y: 13 halvings is
        #       depth cell at DEPTH_CELLS                                         outside 0..12"
        #
        # THE TWO NON-FINITE ROWS ARE THE SAME `Box.__post_init__` AS THE FLAT ONES and belong to
        # neither of the families below: they are MEASUREMENTS, driven here on 16 Dec 2026 (a NaN
        # `bbox_min_m[0]`, an infinite `bbox_max_m[1]`, a NaN fine-field `hi[2]`), and this table
        # had only the flat arm. Both read off numbers this route is HANDED - the extraction
        # record's own bbox or `cad/scales` - so GEOMETRY_REJECTED is the right cause for them, the
        # same as the flat arm beside them.
        #
        # WHAT IS NOT IN THIS TABLE ANY MORE: `measure` raising on `fluid.stl` itself. That file is
        # OURS, and it is read back above this `try` now - see `_refuse_our_surface` for the
        # sentence a zero-triangle extraction used to send the customer from inside here.
        #
        # AND IT DOES NOT SWALLOW A BUG, which is the thing a bare `except ValueError` usually
        # does. The rest of that family is PROGRAMMER ERROR - a caller passing a bad literal - and
        # none of it is reachable from THIS call, because every literal argument here comes from
        # this driver's own tables: `cells_across_for` returns only `FIDELITY_ACROSS`'s 12/13/15,
        # all above `plan.SNAP_FLOOR_CELLS_ACROSS` (plan.py:1457); `depth_cells` and `metal_cell_m`
        # are plan's own constants (1477, 1417, 1419); `choose_axes` returns a permutation of
        # (0, 1, 2) or raises `GeometryUnreadable` (679, 682, 1463); `geometry.depth_planes` culls
        # against the SAME domain `_plan` is handed (687); and `recipe_for` pins the level to
        # `DEFAULT_SURFACE_LEVELS` on BOTH of its returns, so nothing a customer can ask for passes
        # `surface_levels > 0` and the whole castellated family is unreachable from here (694, 699,
        # 704, 717, 1559, 1561, 1569, and geometry.py:349's "level AND the pre-snap faceZone").
        # `logger.exception` keeps the traceback in our own log whatever gets here, so a bug that
        # does reach it is still visible - it is the CUSTOMER who stops getting a crash.
        logger.exception("bodyfit: the measurement does not size a plan this route can build - "
                         "job_id=%s", job_id)
        _refuse_plan(ws, str(exc))
        await run.fence("deliver builder outcome")
        return False, PLAN_REFUSED, run.outcome(
            produced_deliverable=False, exhausted=True, failure_marker=PLAN_REFUSED)

    # WHERE IT RUNS (RUN-1, contracts/mesh_machine): a bigger machine replaces shrinking a mesh
    # to fit. `available_bytes` above READS this decision and nothing was writing one for this
    # engine, so every body-fitted plan was priced against the Cloud Run job's 28.8 GiB share.
    # Measured on the first run of the real cold plate through the product: 69,704,256 cells,
    # "needs about 140.3 GB ... against 30.9 GB available" - the plan was the right answer and the
    # machine was the wrong question. The decision travels in the workspace and the executor reads
    # it at dispatch; this runs in the pre-flight, which is before that.
    from meshpipeline.contracts import mesh_machine as MM

    machine = MM.choose(
        process_gib=composed.plan.peak_bytes() * PLAN.MEMORY_MARGIN / (1024.0 ** 3),
        workspace_gib=composed.plan.total_cells() * PLAN.WRITTEN_BYTES_PER_CELL / (1024.0 ** 3),
        why=f"body-fitted plan at {cells_across_for(fidelity)} cells across the passage")
    MM.write(ws, machine)
    if machine.get("where") == "gce":
        logger.info("bodyfit: %s - job_id=%s", machine.get("words"), job_id)

    # `surface_bounds` IS WHAT MAKES THE PLACEMENT REFUSAL REACHABLE, and it is named here rather
    # than defaulted in `check_plan` so it cannot be skipped by omission. The name travels into the
    # customer's refusal text ("only 18.80% of the box to be meshed is inside your coolant"), so it
    # is the word the brief uses and not an internal one.
    #
    # `offaxis_pct` IS WHAT MAKES THE ANGLED-WALL REFUSAL REACHABLE, and it is measured here on
    # EVERY attempt rather than only on one that asked for a body-fitted wall. `gates.gate_angle`
    # refuses a mesh for keeping too little of the part's angled wall whatever the brief said, and
    # the shipped lattice keeps 0.0000% of it - so a customer who said nothing used to mesh for
    # 3.874139 h and be refused at the manifest. See `preflight.refuse_for_angled_wall`.
    refusal = PF.check_plan(composed.plan, passage_m=composed.across_passage_m,
                            available_bytes=available_bytes(ws), workspace=ws,
                            surface_bounds={
                                "coolant": (composed.fine_field.lo, composed.fine_field.hi)},
                            fidelity=fidelity, coarser_fidelity=_coarser(fidelity),
                            offaxis_pct=offaxis_pct_of(fluid_stl))
    if refusal is not None:
        logger.warning("bodyfit: the plan was refused before meshing - %s - job_id=%s",
                       refusal.facts.get("reason"), job_id)
        await run.fence("deliver builder outcome")
        return False, PLAN_REFUSED, run.outcome(produced_deliverable=False, exhausted=True,
                                                failure_marker=PLAN_REFUSED)

    payload = R.plan_to_dict(composed)
    # WHICH SURFACE CARRIES WHICH ZONE, and which material is the one that CONTAINS the others and
    # is therefore made by complement. The coolant is zoned from its own surface; the metal is
    # never a zoned surface, because a surface that contains another cannot carry its own zone -
    # two nested closed surfaces each claiming `cellZoneInside inside` leave the one listed
    # SECOND with no cells at all, silently and at exit 0 - measured in image 1:bd444ec2fa19,
    # `zoneOuter size:12802  zoneInner size:0` with the container first against `zoneInner
    # size:512  zoneOuter size:12290` with it second. There is no `already marked as being in
    # zone` flood: that line appeared ZERO times on both arms. See `dicts`' trap 5.
    payload["zoned"] = [[FLUID_STL, R.FLUID_REGION]]
    payload["solid_zone"] = R.SOLID_REGION
    # NOT A LITERAL FALSE ANY MORE, AND NO LONGER A CONSTANT ONE EITHER. It was a literal, under a
    # note in `native.stages` calling the value "a measured necessity", and that note was wrong:
    # the hexRef8 abort it cited happens because `refineMesh` left transition cells, and
    # `refineMesh` only runs because castellation is off. Measured on the real customer surface
    # 14 Dec 2026 - castellation with no ladder does not abort, and it is the only recipe on this
    # route that has ever moved a wall point off an axis. The value comes from the plan, which is
    # the only thing that knows whether it has a ladder - and until `surface_levels_for` above the
    # plan could only ever say False, because nothing passed a level to `compose`.
    payload["castellate"] = composed.plan.castellated
    payload["surface_levels_why"] = levels_why
    payload["fidelity"] = fidelity
    # NO LAYER PASS IS ASKED FOR, AND THAT IS A DECISION WITH A MEASUREMENT BEHIND IT rather than
    # a key nobody set. `runner` reads `layers` off this payload and the layers gate answers N/A
    # when it is zero, so the absence used to be indistinguishable from an oversight - and it was
    # read as one.
    #
    # What a layer pass buys here was measured and came back far smaller than it was claimed to
    # be: the research sweep's "6 points of Nusselt" was refuted at 1.27. What it costs is real -
    # it is a second serial snappyHexMesh pass per zone, post-split (it cannot run in the snap
    # pass: one patch and empty faceZones), on a route whose build already does not fit in one
    # job. So this path does not request one. The stages, the reader and the gate all work and
    # are exercised; set this key to turn them on for a run that wants them.
    payload["layers"] = 0
    payload["layer_zones"] = []
    R.write_plan(ws, payload)
    run.note_authoring()
    note_native_pass(ws, 1)
    note_native_payload(ws, [R.PLAN_NAME, f"{SURFACE_DIR}/{FLUID_STL}"])

    # WHERE THIS DOMAIN SITS RELATIVE TO WHAT IT IS MESHING, on every run. This is the READING; the
    # REFUSAL is `plan.refuse_for_domain_placement` in `preflight.check_plan` above, which runs
    # before this point and before any mesher. Logged against the measured fine field, which is the
    # box the refusal is taken against and the only one a castellated plan can be read on at all.
    _cov = composed.facts.get("coverage_fine_field") or composed.plan.coverage()
    logger.info("bodyfit: domain coverage - inside %s, holds %s - job_id=%s",
                {k: f"{v * 100:.2f}%" for k, v in _cov["window_inside"].items()},
                {k: f"{v * 100:.2f}%" for k, v in _cov["surface_held"].items()}, job_id)
    logger.info("bodyfit: %s cells planned, %.2f cells across a %.4f um passage, cell "
                "(%.4f, %.4f, %.4f) um, axes across=%s depth=%s along=%s - job_id=%s",
                format(composed.plan.total_cells(), ","),
                composed.facts.get("cells_across") or 0.0,
                composed.across_passage_m * 1e6,
                *[v * 1e6 for v in composed.plan.delivered_m],
                *composed.axis_names, job_id)

    await run.fence("start native mesh")
    from meshpipeline.engines.runtime import get_engine
    engine = get_engine("bodyfit")
    result = await asyncio.to_thread(
        run_off_the_wall, ws, lambda cap: engine.run_cartesian_mesh(ws, timeout=cap),
        engine="bodyfit", job_id=job_id)
    await run.fence("accept native mesh output")
    if refused_identical_rerun(result):
        logger.error("bodyfit: %s", result.get("guidance")
                     or "an earlier attempt of this run already ran this exact case")
        run.note_native_run(produced_usable_mesh=False)
        await run.fence("deliver builder outcome")
        return False, STOP_IDENTICAL_RERUN, run.outcome(
            produced_deliverable=False, failure_marker=STOP_IDENTICAL_RERUN)
    ok = result.get("rc") == 0
    run.note_native_run(produced_usable_mesh=ok)
    if not ok:
        logger.warning("bodyfit: the mesher failed - job_id=%s rc=%s: %s", job_id,
                       result.get("rc"),
                       str(result.get("log_tail") or "").strip().splitlines()[-1:] or "")
    await run.fence("deliver builder outcome")
    outcome = run.outcome(produced_deliverable=ok, exhausted=not ok,
                          failure_marker="" if ok else BUILD_FAILED)
    return outcome.produced_deliverable, (outcome.terminal_value or BUILD_FAILED), outcome


__all__ = ["BODY_FITTED_SURFACE_LEVELS", "BUILD_FAILED", "DEFAULT_FIDELITY",
           "DEFAULT_SURFACE_LEVELS", "FIDELITY_ACROSS", "FIDELITY_ORDER",
           "GEOMETRY_UNREADABLE", "NO_COOLANT", "NO_SOURCE", "PLAN_REFUSED",
           "SURFACE_UNREADABLE", "available_bytes", "cells_across_for", "drive",
           "offaxis_pct_of", "recipe_for", "surface_levels_for"]
