"""The body-fitted plate's price, re-derived from ONE run's ledger rather than quoted.

THE PRICE WAS A CROSS-RUN SUBTRACTION, and that is what this file now stops. `BODYFIT_NONSNAP_
SECONDS` shipped as 15,669.5 s: job e98d484a's 17,998 s VM clock MINUS the harvest job's 2,328.5 s
snap stage. The two are provably distinct artifacts - e98d484a reported 23 stages with no clock on
any of them, so 2,328.5 cannot be its snap stage at all, and its result was discarded on extraction
- and a difference of two runs' clocks is not a duration. Every figure here comes from
/home/rehaan/harvest/result.json, the 10 December delivered plate, and nothing is subtracted across
runs.

WHY THE LEDGER FIGURES ARE FROZEN HERE. `result.json` is a 17,855-byte job document on this
laptop's harvest tree and not in the repo, so these five numbers are frozen from it with the key
each came out of named beside it. What is NOT frozen is any arithmetic over them: the ledger is
re-closed below, and every published ratio and projection is recomputed from the product's own
constants so a drift fails here instead of ageing quietly in a comment.
"""
import statistics

from meshpipeline.engines.bodyfit import plan

CEILING_S = 7_200.0          # Corintis call 2 h the ceiling and 1 h the target
TARGET_S = 3_600.0

# --- the delivered plate, frozen from /home/rehaan/harvest/result.json ---------------------------
DELIVERED_STAGE_SUM_S = 7_625.5      # sum(report["seconds"]), 26 clocked stages
DELIVERED_SNAP_STAGE_S = 2_328.5     # report["seconds"]["snappyHexMesh"] - the STAGE WALL
DELIVERED_SNAP_INNER_S = 2_288.37    # log.snappyHexMesh "Finished meshing in" - the INNER clock
DELIVERED_MEASURE_BLOCK_S = 6_234.9  # the unnamed measurement/index block runner.py records
DELIVERED_REPRODUCIBILITY_S = 13_860.4   # reproducibility.seconds
DELIVERED_RETURN_SCOPE_S = 86.2      # return_seconds.scope
DELIVERED_VM_INPUT_S = 0.5           # vm_seconds.input
DELIVERED_ENGINE_S = 13_946.9        # vm_seconds.engine_and_scope
DELIVERED_INTERFACE_FACES = 7_928_859  # log.split, and both polyMesh/boundary files
DELIVERED_CELLS = 69_313_632         # report.snap.snapped_cells

#: THE CLOCK THAT WAS SUBTRACTED FROM, and the job it belongs to. Job e98d484a: 23 stages with NO
#: `seconds` on any of them, 4,371,696 illegal faces, a serial tail, and a result thrown away on
#: extraction. It is here ONLY so the subtraction that produced 15,669.5 can be refused by name.
OTHER_JOB_VM_S = 17_998.0
RETRACTED_NONSNAP_S = 15_669.5

# --- the window pair ----------------------------------------------------------------------------
WINDOW_CELLS = 246_624
WINDOW_BAFFLES = 35_541
#: The per-baffled-face rate the recipe shipped with (76e9fb4a4). It was republished as "the
#: MINIMUM of the 12 draws" and it is not a draw at all - see the test below.
SHIPPED_PER_FACE_MS = 1.098450


def _derived_snap_hours() -> tuple[float, float, float]:
    """(min, median, max) recomputed HERE from the product's own draw table and stage ledger.

    Deliberately a second implementation and not a call to `plan.projected_baffled_snap_hours`:
    this is the arithmetic the published triple is supposed to be, written out independently, so
    the test fails if the product's method changes as well as if its numbers do.
    """
    dens = ((plan.PLATE_PRE_SNAP_FACEZONE / plan.DELIVERED_PLATE_CELLS)
            / (WINDOW_BAFFLES / WINDOW_CELLS))
    st = plan.PLATE_CONTROL_SNAP_STAGES
    hours = [(st["Moved mesh"] * m + st["Displacement smoothed"] * d
              + st["Patch points smoothed"] * p * dens + st["untouched"]) / 3600.0
             for m, d, p in plan.BAFFLED_DRAW_MULTIPLIERS]
    return min(hours), statistics.median(hours), max(hours)


def test_the_delivered_ledger_closes_on_its_own_run():
    """7,625.5 + 6,234.9 = 13,860.4 exactly, and + 86.2 + 0.5 = 13,947.1 against 13,946.9.

    THIS IS WHAT A ONE-RUN LEDGER LOOKS LIKE. The stages and the unnamed block account for
    `reproducibility.seconds` to the tenth, and the whole engine clock to 0.2 s - so there is 86.5 s
    of this run outside the engine, not the 4,137.6 s that was published beside the 15,669.5. That
    4,137.6 was this same cross-run subtraction's remainder and is retracted with it.
    """
    assert abs(DELIVERED_STAGE_SUM_S + DELIVERED_MEASURE_BLOCK_S
               - DELIVERED_REPRODUCIBILITY_S) < 1e-6, (
        "the stage sum plus the unnamed block is the engine's own recorded clock")
    built = DELIVERED_REPRODUCIBILITY_S + DELIVERED_RETURN_SCOPE_S + DELIVERED_VM_INPUT_S
    # 13,947.1 against 13,946.9: one tenth either side of a figure recorded to the tenth
    assert abs(built - DELIVERED_ENGINE_S) < 0.25, built
    outside = built - DELIVERED_REPRODUCIBILITY_S
    assert outside < 100.0, (
        f"{outside:.1f} s of this run is outside the engine; 4,137.6 s was a cross-run remainder")


def test_the_product_carries_the_delivered_runs_own_figures():
    assert plan.DELIVERED_ENGINE_SECONDS == DELIVERED_ENGINE_S
    assert plan.DELIVERED_SNAP_STAGE_SECONDS == DELIVERED_SNAP_STAGE_S
    assert plan.DELIVERED_PLATE_CELLS == DELIVERED_CELLS
    assert plan.PLATE_PRE_SNAP_FACEZONE == DELIVERED_INTERFACE_FACES
    # AND THE MEASUREMENT BLOCK IS DELIBERATELY NOT ONE OF THEM. 6,234.9 s is timed where it runs
    # (`runner`) and derived here from the closed ledger; a copy in `plan` would be a constant
    # nothing reads, which is the defect this file's own subject matter is about.
    assert not hasattr(plan, "DELIVERED_MEASURE_BLOCK_SECONDS"), (
        "a figure no product code reads does not belong in the planner")


def test_the_non_snap_price_is_one_runs_own_subtraction():
    """11,618.4 s, and it is 13,946.9 - 2,328.5 with both figures from the same result document."""
    assert plan.BODYFIT_NONSNAP_SECONDS == DELIVERED_ENGINE_S - DELIVERED_SNAP_STAGE_S
    assert abs(plan.BODYFIT_NONSNAP_SECONDS - 11_618.4) < 1e-6, plan.BODYFIT_NONSNAP_SECONDS


def test_the_cross_run_subtraction_cannot_come_back():
    """The retracted figure, refused by name and by arithmetic.

    15,669.5 is OTHER_JOB_VM_S minus the harvest run's snap STAGE. Job e98d484a clocked no stage at
    all, so 2,328.5 is not its snap stage and the difference prices nothing. Both the figure and
    the two clocks' mixture are refused here.
    """
    assert OTHER_JOB_VM_S - DELIVERED_SNAP_STAGE_S == RETRACTED_NONSNAP_S, (
        "this is the arithmetic that produced the retracted constant")
    assert plan.BODYFIT_NONSNAP_SECONDS != RETRACTED_NONSNAP_S
    assert plan.DELIVERED_ENGINE_SECONDS != OTHER_JOB_VM_S, (
        "the delivered engine clock is the harvest run's 13,946.9, not another job's VM clock")
    # and the inner/stage mixture that a test caught once already, kept refused
    assert abs((DELIVERED_SNAP_STAGE_S - DELIVERED_SNAP_INNER_S) - 40.13) < 0.01


def test_the_published_ratios_are_this_runs_own():
    """1.9371x delivered, 1.6137x with a free snap - and the old "more than two" is withdrawn."""
    assert abs(DELIVERED_ENGINE_S / CEILING_S - 1.937069) < 1e-6
    free_snap = plan.BODYFIT_NONSNAP_SECONDS / CEILING_S
    assert abs(free_snap - 1.613667) < 1e-6, free_snap
    assert free_snap > 1.0, "a free snap still misses the ceiling"
    assert free_snap < 2.0, (
        "a free snap misses the ceiling by 1.61x, not by more than two - that claim rested on the "
        "cross-run 15,669.5 and is withdrawn")
    assert plan.BODYFIT_NONSNAP_SECONDS / TARGET_S < 4.0, (
        "the retracted figure was over 4x the 1 h target; this run's is 3.23x")


def test_the_block_that_is_not_mesh_construction_is_the_one_that_decides():
    """Take the unnamed measurement block out and the rest is 512.0 s over the ceiling.

    This is the finding the cross-run subtraction hid. A 15,669.5 s non-snap figure said no lever
    reaches the ceiling. The run's own ledger says one does: 13,946.9 - 6,234.9 = 7,712.0 s is
    1.0711x, 512 s over, and with the snap stage out as well 5,383.5 s is 0.7477x - INSIDE it.
    """
    # the block is DERIVED from the run's own closed ledger, not read from a product constant:
    # a copy of 6,234.9 in plan.py would be a constant nothing reads
    block = DELIVERED_REPRODUCIBILITY_S - DELIVERED_STAGE_SUM_S
    assert abs(block - DELIVERED_MEASURE_BLOCK_S) < 1e-6, block
    without_block = plan.DELIVERED_ENGINE_SECONDS - block
    assert abs(without_block - 7_712.0) < 1e-6, without_block
    assert abs(without_block / CEILING_S - 1.071111) < 1e-6
    assert 0 < without_block - CEILING_S < 600.0, (
        f"{without_block - CEILING_S:.1f} s over the ceiling, not a factor of two")
    and_the_snap = without_block - plan.DELIVERED_SNAP_STAGE_SECONDS
    assert abs(and_the_snap - 5_383.5) < 1e-6, and_the_snap
    assert and_the_snap < CEILING_S, "with the snap and the unnamed block out this is INSIDE the 2 h"


def test_the_snap_hours_are_derived_and_not_frozen():
    """5.2636 / 6.0868 / 9.3612, recomputed here from the draws and the plate's own stage ledger.

    The triple that shipped - 5.31 / 6.13 / 9.41 - is not reproducible from the recorded draws in
    any of them, which is why the product now DERIVES it.
    """
    lo, med, hi = plan.BAFFLED_PLATE_SNAP_HOURS
    d_lo, d_med, d_hi = _derived_snap_hours()
    assert abs(lo - d_lo) < 1e-9 and abs(med - d_med) < 1e-9 and abs(hi - d_hi) < 1e-9, (
        (lo, med, hi), (d_lo, d_med, d_hi))
    assert lo < med < hi
    assert abs(lo - 5.263621) < 1e-5, lo
    assert abs(med - 6.086790) < 1e-5, med
    assert abs(hi - 9.361248) < 1e-5, hi
    for published in (5.31, 6.13, 9.41):
        assert all(abs(published - h) > 1e-4 for h in (lo, med, hi)), (
            f"{published} is the retracted triple, which the draws do not reproduce")
    assert len(plan.BAFFLED_DRAW_MULTIPLIERS) == 12


def test_the_shipped_per_face_rate_is_not_one_of_the_draws():
    """1.098450 ms was republished as "the MINIMUM of the 12" and is not a draw at all.

    The minimum of the twelve is 1.096480 ms. The rate is kept here because the per-face MODEL is
    still worth pricing - it is the optimistic end of the range - but it is a single-draw figure
    from the recipe's own commit and not a statistic of the twelve.
    """
    per_face = [1.264455, 1.266425, 1.908500, 1.876987, 1.171886, 1.272896,
                1.857573, 1.401761, 1.475198, 1.101826, 1.096480, 1.100701]
    assert len(per_face) == 12
    assert abs(min(per_face) - 1.096480) < 1e-6
    assert all(abs(SHIPPED_PER_FACE_MS - x) > 1e-6 for x in per_face), (
        "1.098450 is not any of the twelve draws, so it is not their minimum")
    assert SHIPPED_PER_FACE_MS > min(per_face), "and it is above the minimum, not equal to it"


def test_the_per_face_model_sits_below_the_measured_range():
    """Pricing the baffles per baffled face gives 3.05 h, under a measured minimum of 5.26 h.

    The multiplier is right - the plate really would create 7,928,859 baffles. The STRUCTURE is
    wrong: a median 79.50% of the extra is a mesh-wide motion loop the baffle count does not enter.
    """
    per_face_h = (DELIVERED_SNAP_INNER_S
                  + SHIPPED_PER_FACE_MS * 1e-3 * plan.PLATE_PRE_SNAP_FACEZONE) / 3600.0
    assert abs(per_face_h - 3.055) < 0.01, per_face_h
    lo, med, _hi = plan.BAFFLED_PLATE_SNAP_HOURS
    assert per_face_h < lo, (
        "the per-face model is supposed to be the optimistic end OUTSIDE the measured range")
    assert med / per_face_h > 1.9, med / per_face_h


def test_the_motion_passes_are_read_off_the_product_by_baffle_count():
    """288 against 18 is the scaling law, and the baffle count does not enter it.

    THIS IS THE GUARD THAT USED TO COMPARE TWO LITERALS IN ITS OWN FILE - `MEASURED_PASSES[27_603]
    == MEASURED_PASSES[35_541]`, 288 against 288, six lines under the dict that defined both, with
    the product constant never entering. The product now holds the table keyed BY BAFFLE COUNT, so
    the claim it rests on - two different baffle counts, the same pass count - is a statement about
    the product and fails here when the product stops making it.
    """
    passes = plan.BAFFLED_SNAP_MOTION_PASSES
    baffled = {n: p for n, p in passes.items() if n}
    assert len(baffled) >= 2, (
        "the invariance claim needs at least two baffle counts in the product to be sayable")
    assert len(set(baffled.values())) == 1, (
        f"the pass count moved with the baffle count ({baffled}), which revives the per-face model")
    assert set(baffled) == {27_603, 35_541}, baffled
    assert passes[0] == 18
    ratio = next(iter(baffled.values())) / passes[0]
    assert abs(ratio - 16.0) < 1e-9, ratio


def test_the_projected_build_is_the_non_snap_price_plus_the_snap():
    """8.49 h best, 12.59 h worst - and the preflight refusal quotes it."""
    best, med, worst = plan.projected_baffled_build_hours()
    lo, mid, hi = plan.BAFFLED_PLATE_SNAP_HOURS
    for got, snap_h in ((best, lo), (med, mid), (worst, hi)):
        assert abs(got - (plan.BODYFIT_NONSNAP_SECONDS + snap_h * 3600.0) / 3600.0) < 1e-9
    assert abs(best - 8.490955) < 1e-5, best
    assert abs(worst - 12.588581) < 1e-5, worst
    assert best * 3600.0 / CEILING_S > 4.0, "over the ceiling at the most favourable of twelve draws"


def test_the_baffle_density_factor_is_read_off_the_measured_zone():
    """0.793776: the plate is LESS baffle-dense than the window, which is why only the patch-point
    term is rescaled. 0.1143910 interface faces per cell against the window's 0.1441101."""
    plate = plan.PLATE_PRE_SNAP_FACEZONE / plan.DELIVERED_PLATE_CELLS
    window = WINDOW_BAFFLES / WINDOW_CELLS
    assert plate < window
    assert abs(plan.baffle_density_factor() - plate / window) < 1e-12
    assert abs(plan.baffle_density_factor() - 0.793776) < 1e-5


def test_the_plate_control_snap_ledger_is_the_plates_own():
    """The four rows are read off the delivered run's own log and sum to 2,195.34 of its 2,288.37.

    PROSE-ANCHORED, and the docstring says so: re-reading `log.snappyHexMesh` needs the harvest
    tree, which is not in the repo. What IS checked is that the rows are the plate's own clock and
    not the window's - every one of them is larger than the whole window snap - and that the
    remainder outside them is the 93.03 s the constant's docstring accounts for rather than silence.
    """
    st = plan.PLATE_CONTROL_SNAP_STAGES
    assert set(st) == {"Moved mesh", "Displacement smoothed", "Patch points smoothed", "untouched"}
    assert abs(sum(st.values()) - 2_195.34) < 0.01, sum(st.values())
    outside = DELIVERED_SNAP_INNER_S - sum(st.values())
    assert abs(outside - 93.03) < 0.01, outside
    assert min(st.values()) > 100.0, "these are the plate's seconds, not the window's"
