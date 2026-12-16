# Responsibility: Refuse a body-fitted run before the mesher starts, through the shared refusal record, when the plan already decides it will fail.
# Owns: turning plan.py's three refusals into a PreflightRefusal with the right failure cause, and the WALL FIT refusal, whose bar is a gate's and not the plan's.
# Boundaries: it refuses; it never changes a plan to make one fit. Deciding the plan is plan.py's, reporting it is pipeline/executor.py's.
"""The four things about a body-fitted plan that are known before any mesher runs.

Job ac1daa3e meshed a car for 26 minutes, twice, then failed on something readable from the case
before snappyHexMesh started. All four refusals here are that shape: arithmetic, or a measurement
already taken, that settles the run.

  PLACEMENT. Is the box we would mesh on the geometry we are meant to mesh. Asked FIRST, because
  the other two are about the mesh and both of them pass on a box of the right size in the wrong
  place: a domain with the fin field's exact size at an origin 42.03 mm along x from it cleared
  the resolution check, the grid fit, the zone rule, the depth-plane check and the memory check,
  then meshed blank metal for five hours and fifty minutes and delivered a correct 59,058,510-cell
  mesh of 20.81% of the part. `plan.refuse_for_domain_placement` had no caller anywhere in `src/`
  until this was wired in; `plan.window_inside` and `plan.surface_held` had one reading caller,
  `Plan.coverage`, and nothing that could stop a run.

  RESOLUTION. Below about 6.5 cells across a passage the snap stops working, measured on the real
  coolant surface: at 3.23 across the run reported `Finished meshing with 25 illegal faces` AND
  EXITED 0, so nothing downstream would have called it a failure. At 6.46 it was clean. A plan
  under the floor is refused rather than run.

  MEMORY. A plan that cannot fit in RAM cannot run, at a measured 1,610 bytes per cell: 67.8M
  cells is 109.2 GB, and 136.5 GB at the 1.25x margin this refusal applies. A run that dies at 80%
  costs the whole 80%, so the arithmetic is done first.

  BUT MEMORY IS NOT THE CEILING OF THIS ROUTE, which this file used to claim in capitals. The
  first plate-scale run held 42 GB of 256 with 190 GB free and was still bound: snappy's snap is
  single-threaded, so the limit that binds is SERIAL SNAP TIME - about 14 minutes per morph
  iteration at 59M cells, against the fifteen iterations the dict asks for. There is no preflight
  for that. Nothing here measures or refuses a plan whose snap cannot finish in the time available,
  and that is the gap this refusal does not cover.

  WALL FIT. Does the recipe this plan was composed with deliver the body-fitted wall it was asked
  for. `refuse_for_wall_fit` below carries the measurement and the arithmetic; the short of it is
  that a BAFFLED plan is the engine's answer to "the walls must follow the CAD", and the mesh that
  recipe builds is refused by two of this engine's own gates - every time, on the same inputs, and
  five hours into a plate.

WHY THE CAUSE MATTERS AS MUCH AS THE REFUSAL. A memory refusal prices the mesh against a limit of
OURS - the customer's file is sound, the approved setup is sound, and the number that stopped it is
a box we did not provision. `CELL_BUDGET` says that. Reaching for `NOT_BUILT` would have the user
reading "could not prepare its input from your file" and going looking for a fault that is not
there.
"""
from __future__ import annotations

from meshpipeline.engines.bodyfit.plan import (
    FLOOR_CELLS_ACROSS,
    MIN_WINDOW_INSIDE,
    PEAK_BYTES_PER_CELL,
    Plan,
    refuse_for_domain_placement,
    refuse_for_memory,
    refuse_for_resolution,
    surface_held,
    window_inside,
)

#: The gate these stand in for, so the classifier and the planner read one key for both.
REFUSAL_GATE = "bodyfit_plan"

#: WHAT THE BAFFLE RECIPE KEEPS OF THE CAD'S ANGLED WALL, as a share of the CAD's own off-axis area
#: in the same window - `measure.offaxis_pair` at the 10 degree test, judged by `gates.gate_angle`.
#: Measured 15 December 2026 by driving the product's own two gates over every arm of the recipe
#: that exists, on the delivered plate's own lattice in the 246,624-cell window, in the fine box's
#: own depth band (`system/topoSetDict.fine`, y 21.610178 to 33.446178 mm), which is the band
#: `runner._measure_region` hands the measurement on a real run:
#:
#:     arm                       recipe                             kept      checkMesh  skewness
#:     /home/rehaan/cust/rbz/ctl the shipped ladder, no baffle        0.0000%  Mesh OK    2.9756
#:     /home/rehaan/cust/rbz/q025 baffled, maxBoundarySkewness 0.25  19.1074%  Mesh OK    2.9756
#:     /home/rehaan/cust/rbz/rser baffled, serial                    32.8323%  FAILED     4.0940
#:     /home/rehaan/cust/rbz/baf  baffled, 8 ranks - WHAT SHIPS      36.6623%  FAILED     5.7415
#:     /home/rehaan/cust/pB       baffled, both brakes kept          43.0476%  FAILED     9.3681
#:
#: THE LADDER IS MONOTONE: every point of angled wall this recipe buys is paid for in interface
#: skewness, and the whole family tops out at 43.0476% with a skewness 2.34x the bar. So no setting
#: of it clears `gates.ANGLE_RETENTION`, and the two ends below are the ones worth quoting - the
#: best it has ever reached, and the best it reaches with the one brake that makes checkMesh say
#: `Mesh OK` on both regions.
#:
#: THE BAND IS NAMED BECAUSE IT MOVES THE FIGURE AND NOT THE VERDICT. Over the whole patch
#: (`band=None`) the same arms read 35.6758% and 18.6082% - 19 faces outside the band - which is
#: the 35.68% `driver.recipe_for` and `plan.Plan.baffled` quote. Both readings are under the floor.
BAFFLED_KEPT_BEST = 0.366623
BAFFLED_KEPT_CLEAN = 0.191074

#: The interface skewness the arm that keeps the most reads, per region, against
#: `gates.INTERFACE_SKEW_BAR` - which is checkMesh's own 4.0, so checkMesh refuses it too
#: (`***Max skewness = 5.74151166835, 7 highly skew faces detected` and `Failed 1 mesh checks.` on
#: both regions of /home/rehaan/cust/rbz/baf).
BAFFLED_WORST_SKEW = (5.74151166835, 5.73983714137)


def refuse_for_wall_fit(plan: Plan) -> str:
    """Why a body-fitted ask cannot be delivered by the recipe it reaches, or "" when it can.

    THE DEFECT THIS EXISTS TO STOP, which shipped on 14 December and is what a customer met. A
    brief that requires a body-fitted wall reaches `driver.recipe_for`, which returns the baffle
    recipe, and the mesh that recipe builds is refused by TWO of this engine's own gates:
    `gates.gate_angle` on the angled wall it did not keep, and `gate_check_mesh` /
    `gates.gate_interface_skew` on the skewness the snap put in the interface. On the plate that is
    5.00 h of meshing per attempt, every attempt the builder allows, each one deterministic and
    identical - and then a refusal whose own advice (`contracts/failure_cause._staircase`) is "tell
    me to use a body-fitted mesh for this part", which is the request that started it.

    IT IS THE RECIPE THAT IS REFUSED AND NOT THE PART, which is why this reads no measurement of
    the part. `BAFFLED_KEPT_BEST` above is the whole family measured through the product's own
    gates: the arm that keeps the most angled wall reaches 36.6623% and fails checkMesh at 5.74,
    the arm that passes checkMesh keeps 19.1074%, and the ladder between them is monotone. No plan
    built this way is deliverable, and no part-dependent test could change that.

    AND THE 80% FLOOR IS NOT UNREACHABLE - measured, and it is what makes this a refusal of the
    recipe and not of the gate. snappy's own castellation reaches it on the same surface
    (/home/rehaan/cust/snapexp): arm D4, castellating to the delivered plate's own wall cell, keeps
    95.0101% of the CAD's angled wall, and arm B4 keeps 88.4903% with `Mesh OK` on both regions and
    `Detected 0 illegal faces`. Neither is deliverable either - D4 finishes with 1,908 illegal faces
    and max skewness 9.99236280998, and B4's 896-cell background puts 3.25 cells across the
    98.2422 um passage where `FLOOR_CELLS_ACROSS` asks for 12 and `refuse_for_resolution`'s own
    snap floor asks for 6.46 - but between them they refute "no mesh can pass this gate". The gate
    is right. This engine has no recipe that reaches it on a mesh it can also deliver, and saying
    so before the mesher is the only honest shape left.

    A PLAN THAT IS NOT BAFFLED IS NOT THIS ASK and is untouched: the shipped ladder delivers a
    lattice-aligned wall and `driver.surface_levels_for` says so in the words the customer used.
    """
    if not plan.baffled:
        return ""
    from meshpipeline.engines.bodyfit.gates import ANGLE_RETENTION, INTERFACE_SKEW_BAR

    return (f"a body-fitted wall was required, and the recipe this route reaches for it - the "
            f"pre-snap interface faceZone - is measured not to deliver one. The arm that keeps the "
            f"most angled wall keeps {BAFFLED_KEPT_BEST * 100:.2f}% of the CAD's, where "
            f"gates.gate_angle requires {ANGLE_RETENTION * 100:.0f}%, and its interface reads "
            f"{BAFFLED_WORST_SKEW[0]:.6g} and {BAFFLED_WORST_SKEW[1]:.6g} skewness against the "
            f"{INTERFACE_SKEW_BAR:g} that gates.gate_interface_skew and checkMesh both apply, so "
            f"checkMesh refuses it as well. The arm that passes checkMesh keeps "
            f"{BAFFLED_KEPT_CLEAN * 100:.2f}%, further under the floor, and the ladder between "
            f"them is monotone. This plan would build a mesh this engine refuses, in full, every "
            f"time, so it is refused here instead of after the mesher")


def check_plan(plan: Plan, *, passage_m: float, available_bytes: float, surface_bounds: dict,
               workspace=None, fidelity: str = "", coarser_fidelity: str = ""):
    """The refusal this plan earns, or None.

    Writes the record into `workspace` when one is given, which is the only thing that crosses
    from the builder to the executor.

    `surface_bounds` IS REQUIRED AND NOT DEFAULTED, deliberately. It maps a surface name to its
    measured bounds - `geometry.Composed.fine_field` is what the driver passes - and it is the only
    thing here that can say whether the domain is in the right PLACE. A default of `{}` would make
    the placement refusal skippable by omission, which is exactly how
    `plan.refuse_for_surface_coverage` came to have no caller in `src/` at all. A caller with
    nothing to measure has to pass `{}` and say so.
    """
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.preflight import PreflightRefusal

    # PLACEMENT FIRST. Both refusals below are about the MESH, and a box of the right size in the
    # wrong place passes both - see this module's header for the five hours and fifty minutes that
    # cost. The cause is GEOMETRY_REJECTED and not CELL_BUDGET: nothing here is a limit of ours,
    # and `_NOT_RETRYABLE` already holds that cause because the same file gives the same box again.
    why = refuse_for_domain_placement(plan.domain, surface_bounds)
    if why:
        refusal = PreflightRefusal(
            gate=REFUSAL_GATE, cause=FailureCause.GEOMETRY_REJECTED.value,
            builder_text=f"[{REFUSAL_GATE.upper()}] {why}",
            facts={"reason": why, "deterministic": True, "ladder_exhausted": True,
                   "window_inside": {k: round(v, 6)
                                     for k, v in window_inside(plan.domain, surface_bounds).items()},
                   "surface_held": {k: round(v, 6)
                                    for k, v in surface_held(plan.domain, surface_bounds).items()},
                   "floor": MIN_WINDOW_INSIDE,
                   # A placement refusal is a statement about the FILE and the box read off it,
                   # never about a machine we did not provision.
                   "ours_not_theirs": False})
        if workspace is not None:
            refusal.write(workspace)
        return refusal

    # THE KEYS THE PRODUCT'S OWN READER READS, and that is the whole reason they are named here.
    # `contracts/failure_cause.py` builds the customer's two sentences from `cells_across` AND
    # `needed` for UNDER_RESOLVED, and from `cells` AND `limit` for CELL_BUDGET. Written without
    # the second of each pair, both sentences came out with no numbers in them at all - "The mesh
    # is too coarse where the passage is narrowest." and "The mesh came out too big for one job."
    # - which is a refusal that tells the customer nothing they can act on.
    why = refuse_for_resolution(plan, passage_m)
    cause = FailureCause.UNDER_RESOLVED.value
    facts: dict = {"cells_across": round(plan.cells_across(passage_m), 4),
                   "needed": FLOOR_CELLS_ACROSS,
                   "passage_um": round(passage_m * 1e6, 4),
                   # the DELIVERED cell on the ACROSS axis, which is the one the count came off
                   "across_cell_um": round(plan.delivered_m[plan.across_axis] * 1e6, 4)}
    if not why:
        why = refuse_for_memory(plan, available_bytes)
        cause = FailureCause.CELL_BUDGET.value
        facts = {"cells": plan.total_cells(),
                 "limit": int(available_bytes / PEAK_BYTES_PER_CELL),
                 "peak_gb": round(plan.peak_bytes() / 1e9, 2),
                 "available_gb": round(available_bytes / 1e9, 2),
                 "bytes_per_cell": PEAK_BYTES_PER_CELL,
                 # A size refusal prices the mesh against a limit of OURS, not a fault in the file.
                 "ours_not_theirs": True,
                 # WHAT THE CUSTOMER COULD ACTUALLY TURN DOWN. contracts/failure_cause renders the
                 # advice and cannot import an engine, so the rung names come from here or not at
                 # all. Empty when the caller did not say, which keeps the generic wording.
                 "fidelity": str(fidelity or ""),
                 "coarser_fidelity": str(coarser_fidelity or "")}
    # WALL FIT LAST, so that every refusal that was already reachable keeps its own words. A plan
    # that is also misplaced, under-resolved or over memory is told about THAT first: those are
    # facts about this plan, and this one is a fact about the recipe, which is the same on every
    # plan built with it. It is only reached by a plan that would otherwise have gone to a mesher.
    #
    # MESH_QUALITY AND NOT CELL_BUDGET OR GEOMETRY_REJECTED. Nothing here is a machine we did not
    # provision and nothing here is a fault in the file: the mesh would be built, and it would be
    # refused on what its walls and its interface came out as. `facts["wall_fit"]` is what
    # `contracts/failure_cause._wall_fit` renders from - a sibling of the `staircase` branch, told
    # to a customer who has already asked for the body-fitted mesh that branch recommends.
    if not why:
        from meshpipeline.engines.bodyfit.gates import ANGLE_RETENTION, INTERFACE_SKEW_BAR

        why = refuse_for_wall_fit(plan)
        cause = FailureCause.MESH_QUALITY.value
        facts = {"wall_fit": True,
                 "kept_pct": round(BAFFLED_KEPT_BEST * 100, 4),
                 "kept_clean_pct": round(BAFFLED_KEPT_CLEAN * 100, 4),
                 "skew": list(BAFFLED_WORST_SKEW),
                 # the two bars, read off the gates rather than restated, so a bar that moves
                 # moves the sentence the customer reads with it
                 "retention_floor_pct": round(ANGLE_RETENTION * 100, 4),
                 "skew_bar": INTERFACE_SKEW_BAR,
                 # a refusal about OUR recipe, never about their file
                 "ours_not_theirs": True}
    if not why:
        return None
    refusal = PreflightRefusal(gate=REFUSAL_GATE, cause=cause,
                               builder_text=f"[{REFUSAL_GATE.upper()}] {why}",
                               # `deterministic` ALONE leaves the refusal retryable: the product's
                               # `retry_can_help` only stops a retry when `ladder_exhausted` is
                               # there too. This is pure arithmetic over the same inputs, so a
                               # second attempt builds the identical plan and earns the identical
                               # refusal - there is no ladder left to walk.
                               facts={**facts, "reason": why, "deterministic": True,
                                      "ladder_exhausted": True})
    if workspace is not None:
        refusal.write(workspace)
    return refusal
