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
  every check the operator harness ran over it - the resolution check and the memory check that
  this file wires, and the grid fit, the zone rule and the depth-plane check that it printed -
  then meshed blank metal for five hours and fifty minutes and delivered a correct 59,058,510-cell
  mesh of 20.81% of the part. (Of those three, the zone rule and the depth-plane check have since
  been deleted and the grid fit lives in the harness: none of the three ever had a caller in
  `src/`, which is the defect this paragraph is really about.) `plan.refuse_for_domain_placement` had no caller anywhere in `src/`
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
    ALONG_CELL_OFF_THE_CAD_M,
    FLOOR_CELLS_ACROSS,
    INT32_DELIVERY_CEILING_CELLS,
    MIN_WINDOW_INSIDE,
    PEAK_BYTES_PER_CELL,
    Plan,
    cheapest_wall_on_the_cad,
    refuse_for_along_cell,
    refuse_for_domain_placement,
    refuse_for_integer_ceiling,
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

#: WHAT THE SHIPPED LADDER KEEPS OF AN ANGLED WALL, as the same share, and it is ZERO.
#:
#: Measured twice, on two meshes, with the product's own instrument (`measure.offaxis_pair` at the
#: 10 degree test): the DELIVERED plate's own report carries `offaxis.mesh_pct` 0.0000% against the
#: CAD's 17.798653623187864% over 5,156,085 wall faces
#: (`/home/rehaan/harvest/result.json`, region fluid), and the control arm of the baffle sweep
#: (`/home/rehaan/cust/rbz/ctl`, the shipped ladder with no baffle) reads 0.0000% against
#: 30.432976484282715% in the window. A lattice does not hold an angled face; there is no setting
#: of the ladder under which it could.
LADDER_KEPT = 0.0


def refuse_for_angled_wall(plan: Plan, offaxis_pct: float | None) -> str:
    """Why a plan of the SHIPPED LADDER cannot be delivered for THIS part, or "" when it can.

    THE REFUSAL ABOVE IS KEYED ON WHAT THE CUSTOMER SAID AND THE GATE IS KEYED ON THE PART, and
    that gap is the whole of what this closes. `refuse_for_wall_fit` fires on `plan.baffled`, which
    is set only when the brief REQUIRED a body-fitted wall. `gates.gate_angle` asks a different
    question and does not care what was asked: it refuses any mesh that kept less than
    `ANGLE_RETENTION` of the angled wall the CAD has, and `LADDER_KEPT` above is 0.0000%. So a
    customer who said nothing about the wall, on a part with an angled one, got no refusal here at
    all, meshed for 3.874139 h, and was refused at `wall_position` with `staircase: true` - which is
    14 December exactly, and which is reachable again on any angled part.

    DRIVEN, 15 December, through `finalize.quality_of` and the registered `BODYFIT_GATES` over the
    delivered plate's own report: `wall_position` REFUSES on both arms - 37.620% of the wall area
    beyond 5.0 um against the 0.100% tail allowance, and 0.0000% of the CAD's 17.7987% angled wall
    kept against a band of 14.2389% to 26.6980% - and `cells_across` refuses beside it. 69,313,632
    cells, every stage exit 0, both regions `Mesh OK`, a conformal interface, and nothing this
    route may deliver.

    AND THE LOOP IT BREAKS. The refusal `_wall_fit` used to offer this plan as the alternative to a
    body-fitted ask ("I can build the mesh this engine does deliver - walls squared onto its own
    grid"), so a customer who took that offer paid for the mesh above and was then told, by
    `_staircase`, to "tell me to use a body-fitted mesh for this part" - the ask that was refused one
    hop earlier. Refusing both plans here, before any mesher, is what makes the refusal happen ONCE
    and cost nothing.

    `ANGLE_MEANINGFUL_PCT` IS THE TRIGGER AND IT IS NOT A NEW BAR. It is the bar below which
    `gate_angle` itself answers N/A - no angled wall to flatten, nothing to judge - and above which
    a mesh that kept 0.0000% is refused. The same number already decides whether this route
    castellates at all (`driver.OFFAXIS_FLOOR_PCT`). Nothing here moves a threshold; it reads the
    gate's own two, on the one measurement that predicts its verdict.

    A PART UNDER THAT FLOOR IS UNTOUCHED, and that is most of the corpus: its walls are already on
    the lattice, the ladder puts the mesh on them, `gate_angle` answers N/A and `gate_position`
    measures a wall where the part's own wall is. An UNMEASURED share is untouched too - a reading
    this route could not take is not evidence of an angled wall, and `geometry.compose` refuses an
    unreadable surface on the next line anyway.
    """
    # the baffle refusal has its own words for a baffled plan; one refusal only
    return "" if plan.baffled else angled_wall_undeliverable(offaxis_pct)


def angled_wall_undeliverable(offaxis_pct: float | None) -> str:
    """`refuse_for_angled_wall`'s words, asked of the SHARE alone and not of a plan.

    Both arms of `check_plan`'s wall-fit refusal need this answer: the baffled arm asks it to decide
    whether it may still offer the squared grid, the unbaffled arm asks it as its own refusal. One
    function so the two can never disagree about the same part.
    """
    if offaxis_pct is None:
        return ""
    from meshpipeline.engines.bodyfit.gates import ANGLE_MEANINGFUL_PCT, ANGLE_RETENTION

    try:
        share = float(offaxis_pct)
    except (TypeError, ValueError):
        return ""
    if not share == share or share < ANGLE_MEANINGFUL_PCT:   # NaN, or no angled wall to flatten
        return ""
    return (f"{share:.4f}% of this part's wetted area is angled off every mesh axis, and the only "
            f"recipe this route can deliver puts the wall on the cell lattice, which keeps "
            f"{LADDER_KEPT * 100:.4f}% of that - measured on the delivered plate's own report and "
            f"on the control arm of the baffle sweep. gates.gate_angle requires "
            f"{ANGLE_RETENTION * 100:.0f}% of it and gates.gate_position then reads the same wall "
            f"as out of place, so this plan would build a mesh this engine refuses, in full, every "
            f"time. It is refused here instead of after the mesher. A part whose walls are already "
            f"on the lattice - under {ANGLE_MEANINGFUL_PCT:g}% off-axis - is not this case and is "
            f"meshed as before")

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
    a projected 8.49 to 12.59 h of meshing per attempt - the delivered staircase's own 3.87 h chain
    with its snap stage replaced by the baffled projection, not the 5.00 h that used to be quoted
    here, which was another job's VM clock - every attempt the builder allows, each one
    deterministic and identical, and then a refusal whose own advice
    (`contracts/failure_cause._staircase`) is "tell
    me to use a body-fitted mesh for this part", which is the request that started it.

    IT IS THE RECIPE THAT IS REFUSED AND NOT THE PART, which is why this reads no measurement of
    the part. `BAFFLED_KEPT_BEST` above is the whole family measured through the product's own
    gates: the arm that keeps the most angled wall reaches 36.6623% and fails checkMesh at 5.74,
    the arm that passes checkMesh keeps 19.1074%, and the ladder between them is monotone. No plan
    built this way is deliverable, and no part-dependent test could change that.

    AND THE 80% FLOOR IS NOT UNREACHABLE - measured, and it is what makes this a refusal of the
    recipe and not of the gate. snappy's own castellation reaches it on the same surface
    (/home/rehaan/cust/snapexp). THE RETENTION IS QUOTED WITH THE WALL POSITION BESIDE IT, because
    a retention alone ranked these arms backwards: the arm with the BEST retention has the WORST
    wall. Both columns are `measure.offaxis_pair` and `measure.wall_position_error` over each arm's
    own `fluid_to_solid` patch, in its own blockMeshDict's depth band, against the customer surface:

        arm   kept      wall vs CAD   cells across   checkMesh (fluid / solid)
                                    (planned, vs 98.2422 um)
        D4    95.0101%    36.1180 um     13.00        Failed 1 / Failed 1, skew 9.99236280998
        B4    88.4903%     0.2272 um      3.25        Mesh OK / Mesh OK
        C4h   82.8743%     0.0027 um     13.00        Mesh OK / Mesh OK
        B6h   82.8571%     0.0027 um     13.00        Mesh OK / Failed 1, ONE face at 4.88638927077

    D4 IS NOT THE ARM TO CITE FOR THIS. Its wall sits 36.1180 um from the CAD - 3.3125x arm A, the
    STAIRCASE control in the same window, and 1.0478x the delivered plate's own 34.4706 um
    (`/home/rehaan/harvest/result.json`, region fluid) - with 33.2759% of its wall area beyond the
    5.0 um `POSITION_TAIL_BAR_M` and a y axis 278.7159 um off, 0.3815 of its own 730.6600 um depth
    wall cell. It keeps the most angled wall of any arm and is further from the CAD than the
    staircase it would replace, so `gate_angle` passes it and `gate_position` refuses it.

    AND B4's COARSENESS IS FIXABLE, which is what this note used to leave as the end of the road.
    B4's 896-cell background puts 3.25 cells across the 98.2422 um passage where
    `FLOOR_CELLS_ACROSS` asks for 12; raising the resolution with the SAME mechanism reaches both.
    C4h is `plan_castellated`'s own shape at `levels=4` on a near-isotropic wall cell
    (7.5571 x 13.2098 x 6.2500 um): 6,876,457 cells in the window, 13.0 cells across, 0.0027 um
    area-weighted from the CAD with 0.000% of the area beyond 5.0 um, 82.8743% retention, and
    `Mesh OK` on BOTH regions with zero interface faces over `INTERFACE_SKEW_BAR`. It clears
    `gate_angle`, `gate_check_mesh` and `gate_interface_skew` outright. `gate_position` it clears
    ONLY with a per-axis cell supplied - `measure.cell_from_patch_areas` refuses on this patch, so
    as SHIPPED the gate comes back passed=False for want of a bar - and `gate_across` refuses it on
    the width CV and the mode count whatever cell is supplied. The 13.00 column is the PLANNED
    count against a declared 98.2422 um passage; the gate's own chord scan on C4h and B6h reads a
    105.7412 um median and 13.9922 cells.

    SO THE REFUSAL IS A PRICE AND NOT A FIT, and that is the correction. What puts the wall on the
    CAD is the near-isotropic wall cell, and on the real plate that recipe prices at 9,382,891,084
    cells through `plan_castellated` on the product's own path - 134.6100x the delivered PLAN's
    69,704,256, 135.3686x the 69,313,632 cells its snap delivered, and 13.3807x the int32 delivery
    ceiling of `plan.INT32_DELIVERY_CEILING_CELLS`, 701,226,715 (13.0929x at the cheapest level,
    which is 5 at 9,181,056,634). Holding x and the along axis at the delivered values and sweeping
    ONLY the depth wall cell, the ceiling falls between 63.0 um (695,261,990 cells, 0.9915x, the
    finest depth cell measured to fit) and 62.0 um (722,794,703, 1.0308x) - 66.0 um reads
    686,956,721 (0.9796x) and 60.0 um 738,610,564 (1.0533x), and the price is NOT monotone in the
    depth cell because the cheapest level flips: 68.0 um costs 658,417,873 at levels=4 while 66.0 um
    costs more at levels=3. 63.0 um is 4.77x coarser than the cell C4h needed.

    AND THE DEPTH CELL WAS THE WRONG AXIS, which is what measuring it settled. Eleven more arms were
    built on 16 December (`plan.WALL_POSITION_FRONTIER`): coarsening ONLY the depth cell takes the
    wall area beyond the 5.0 um bar from 33.2759% at 739.7500 um to 2.5550% at 13.2098 um and no
    further - 25x over the 0.100% allowance at a depth cell five times finer than the ceiling can
    pay for - while the depth axis's own error at the fine end is 0.0391 um and contributes nothing.
    The 66.0 um question therefore has an answer and it is no, and so does every other depth cell at
    the delivered along cell. What moves it is the ALONG cell: the same across and depth cells at
    49.9999 um along read 0.0278% where 99.9997 um read 2.5550%, and the across axis's own error
    falls from 2.0030 um to 0.0329 um on the SAME 7.5571 um cell, so the "across floor" this file
    used to quote was the along cell. The cheapest wall that lands inside the bar is
    7.5571 x 36.9875 x 49.9999 um at 1,294,123,869 plate cells, 1.8455x the ceiling, and it passes
    `gates.gate_position` outright. IT IS THE CHEAPEST ARM THAT DOES AND NOT THE FIRST, which this
    paragraph said: re-measured 16 December off their own meshes through the `measure.delivered_cell`
    that is now at HEAD, C4h and B4h pass that same gate outright too - C4h at 0.0027 um
    area-weighted and 0.0000% of its area beyond the bar, better on both than this arm's 0.0786 um
    and 0.0284%. Neither is deliverable: C4h prices at 13.0929x this ceiling, and B4h is refused one
    arm earlier by `refuse_for_resolution` at 3.25 cells across the passage.

    So what this engine has no recipe for is a body-fitted wall UNDER THE INTEGER CEILING - measured
    now rather than extrapolated - and saying so before the mesher is the only honest shape left.
    `plan.refuse_for_integer_ceiling` and `plan.refuse_for_along_cell` are where it is said.

    A PLAN THAT IS NOT BAFFLED IS NOT THIS ASK and is not refused HERE - it is refused next door by
    `refuse_for_angled_wall`, on the part rather than on the words, because `gates.gate_angle` does
    not care what was asked. This function answers "the recipe you asked for cannot reach the fit";
    that one answers "the recipe that is left cannot be delivered for this part either".

    AND WHAT THE ATTEMPT WOULD COST IS PART OF THE REFUSAL, because it is the whole reason the
    refusal is worth having rather than a verdict after the fact. `plan.
    projected_baffled_build_hours` prices it off the delivered plate's own ledger plus the baffled
    snap projection - 8.49 h at the most favourable of twelve draws, 12.59 h at the worst - and
    those hours are what a run that is not refused here spends before reaching the same answer. It
    is HOURS and not a verdict against a budget: the ceiling is a customer's number (Corintis say
    1 h, 2 h maximum) and not this engine's, and a bar nobody can trace back to a customer does not
    belong in an engine constant.
    """
    if not plan.baffled:
        return ""
    from meshpipeline.engines.bodyfit.gates import ANGLE_RETENTION, INTERFACE_SKEW_BAR
    from meshpipeline.engines.bodyfit.plan import projected_baffled_build_hours

    best, _median, worst = projected_baffled_build_hours()
    return (f"a body-fitted wall was required, and the recipe this route reaches for it - the "
            f"pre-snap interface faceZone - is measured not to deliver one. The arm that keeps the "
            f"most angled wall keeps {BAFFLED_KEPT_BEST * 100:.2f}% of the CAD's, where "
            f"gates.gate_angle requires {ANGLE_RETENTION * 100:.0f}%, and its interface reads "
            f"{BAFFLED_WORST_SKEW[0]:.6g} and {BAFFLED_WORST_SKEW[1]:.6g} skewness against the "
            f"{INTERFACE_SKEW_BAR:g} that gates.gate_interface_skew and checkMesh both apply, so "
            f"checkMesh refuses it as well. The arm that passes checkMesh keeps "
            f"{BAFFLED_KEPT_CLEAN * 100:.2f}%, further under the floor, and the ladder between "
            f"them is monotone. This plan would build a mesh this engine refuses, in full, every "
            f"time, and the full build is a projected {best:.2f} h at the most favourable of "
            f"twelve measured draws and {worst:.2f} h at the worst, so it is refused here instead "
            f"of after the mesher")


def check_plan(plan: Plan, *, passage_m: float, available_bytes: float, surface_bounds: dict,
               workspace=None, fidelity: str = "", coarser_fidelity: str = "",
               offaxis_pct: float | None = None):
    """The refusal this plan earns, or None.

    Writes the record into `workspace` when one is given, which is the only thing that crosses
    from the builder to the executor.

    `offaxis_pct` IS THE PART'S OWN ANGLED-WALL SHARE, `measure.surface_offaxis_share` over the
    whole coolant surface - the same instrument and the same tolerance `gates.gate_angle` judges a
    delivered mesh with. It is what makes `refuse_for_angled_wall` reachable. Optional and defaulted
    to None, which means UNMEASURED and refuses nothing: a reading this route could not take is not
    evidence of an angled wall. `driver.drive` measures it on every attempt (0.106 s on the
    customer's 52,334-triangle coolant), so the refusal it unlocks is not skippable on the real
    path.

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
    # THE INTEGER CEILING, AFTER MEMORY AND BEFORE THE WALL. A plan over OpenFOAM's int32 face
    # addressing is built and THEN thrown away - it happened on this part, to a finished 283M-cell
    # plate - so it is the same shape of refusal as memory and carries the same CELL_BUDGET facts.
    # It is second to memory because a box we did not provision is a smaller claim than a mesh no
    # box could deliver, and a plan over both should hear the fixable one.
    if not why:
        why = refuse_for_integer_ceiling(plan)
        cause = FailureCause.CELL_BUDGET.value
        # THE CHEAPEST WALL THAT LANDED ON THIS CAD AT THIS PLAN'S OWN ACROSS CELL, or None when
        # the frontier has not measured that cell. Read once; both facts below come off it.
        _on_cad = cheapest_wall_on_the_cad(across_m=plan.wall_cell_m[plan.across_axis])
        facts = {"cells": plan.total_cells(),
                 # THE KEYS CELL_BUDGET's SENTENCE READS, with the ceiling as the limit rather than
                 # a machine's RAM. Same two numbers, different limit, one renderer.
                 "limit": INT32_DELIVERY_CEILING_CELLS,
                 "integer_ceiling": INT32_DELIVERY_CEILING_CELLS,
                 "x_ceiling": round(plan.total_cells() / INT32_DELIVERY_CEILING_CELLS, 4),
                 # the cheapest wall that has ever landed on this CAD, and its own price, so the
                 # record travels with the refusal rather than living only in the builder text
                 "cheapest_wall_on_cad": list(_on_cad[1]) if _on_cad else [],
                 "cheapest_wall_on_cad_cells": _on_cad[3] if _on_cad else None,
                 "ours_not_theirs": True,
                 "fidelity": str(fidelity or ""),
                 "coarser_fidelity": str(coarser_fidelity or "")}
    # AND THE ALONG CELL, which a price refusal cannot catch. Arms Y11 and G04x04 both FIT the
    # ceiling - 0.9380x and 0.9547x - and both leave 3.1% to 3.7% of the wall area outside the
    # position bar, so a plan can be affordable and still be built for nothing. MESH_QUALITY and
    # not CELL_BUDGET: the mesh would be built and refused on what its walls came out as.
    if not why:
        why = refuse_for_along_cell(plan)
        cause = FailureCause.MESH_QUALITY.value
        _along = next(i for i in range(3) if i not in (plan.across_axis, plan.depth_axis))
        facts = {"wall_fit": True,
                 # the customer asked for this wall: a castellated plan is only composed when the
                 # body-fitted route was chosen, so there is no "the part decided" arm here
                 "asked": True,
                 "along_cell_um": round(plan.wall_cell_m[_along] * 1e6, 4),
                 "along_cell_off_cad_um": round(ALONG_CELL_OFF_THE_CAD_M * 1e6, 4),
                 "across_cell_um": round(plan.wall_cell_m[plan.across_axis] * 1e6, 4),
                 "depth_cell_um": round(plan.wall_cell_m[plan.depth_axis] * 1e6, 4),
                 "staircase_refused_too": bool(angled_wall_undeliverable(offaxis_pct)),
                 # a refusal about OUR recipe's reach, never about their file
                 "ours_not_theirs": True}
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
        from meshpipeline.engines.bodyfit.plan import projected_baffled_build_hours

        # IS THE SQUARED GRID AN ALTERNATIVE FOR THIS PART. Read once and used by both arms below,
        # because the answer is the same measurement either way: the ask decides WHICH refusal the
        # customer reads, the part decides whether the other plan is worth offering. Without this
        # the body-fitted refusal offered a mesh the gate chain refuses - see
        # `refuse_for_angled_wall` for the 3.874139 h that cost.
        _grid_refused = bool(angled_wall_undeliverable(offaxis_pct))
        why = refuse_for_wall_fit(plan)
        cause = FailureCause.MESH_QUALITY.value
        facts = {"wall_fit": True,
                 # WHICH SENTENCE THE CUSTOMER GETS. True when they required the fit (this is the
                 # answer to their ask); False when they said nothing and the part decided.
                 "asked": True,
                 "kept_pct": round(BAFFLED_KEPT_BEST * 100, 4),
                 "kept_clean_pct": round(BAFFLED_KEPT_CLEAN * 100, 4),
                 "skew": list(BAFFLED_WORST_SKEW),
                 # the two bars, read off the gates rather than restated, so a bar that moves
                 # moves the sentence the customer reads with it
                 "retention_floor_pct": round(ANGLE_RETENTION * 100, 4),
                 "skew_bar": INTERFACE_SKEW_BAR,
                 # WHAT THE ATTEMPT THIS REFUSAL SAVES WOULD HAVE COST, in hours of build, as
                 # (best, median, worst) over the twelve measured draws. The refusal's whole value
                 # is that it is reached before the mesher rather than after it, and this is the
                 # size of that difference - `plan.projected_baffled_build_hours` derives it from
                 # the delivered plate's own ledger and the baffled snap projection.
                 "projected_build_h": [round(h, 4) for h in projected_baffled_build_hours()],
                 # THE OFFER THE REFUSAL MAY MAKE, and the one it may not. `_wall_fit` reads this
                 # and drops "I can build the mesh this engine does deliver" when the engine's own
                 # gates would refuse that mesh too.
                 "staircase_refused_too": _grid_refused,
                 # a refusal about OUR recipe, never about their file
                 "ours_not_theirs": True}
        if _grid_refused and offaxis_pct is not None:
            facts["offaxis_cad_pct"] = round(float(offaxis_pct), 4)
    if not why:
        # AND THE SAME REFUSAL FOR A CUSTOMER WHO NEVER ASKED, which is the arm 14 December was
        # missing. Last, like the one above, so a plan that is misplaced, under-resolved or over
        # memory is told about that first.
        from meshpipeline.engines.bodyfit.gates import ANGLE_MEANINGFUL_PCT, ANGLE_RETENTION

        why = refuse_for_angled_wall(plan, offaxis_pct)
        cause = FailureCause.MESH_QUALITY.value
        facts = {"wall_fit": True,
                 "asked": False,
                 "kept_pct": round(LADDER_KEPT * 100, 4),
                 "retention_floor_pct": round(ANGLE_RETENTION * 100, 4),
                 "meaningful_pct": ANGLE_MEANINGFUL_PCT,
                 "offaxis_cad_pct": (round(float(offaxis_pct), 4)
                                     if offaxis_pct is not None else None),
                 "staircase_refused_too": True,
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
