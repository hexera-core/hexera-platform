"""The body-fitted plate\x27s price, re-derived rather than quoted.

The recipe shipped with a projection built on ONE draw of the control/baffled pair and two models
that disagreed by 1.96x, and the window could not tell them apart because the plate\x27s own pre-snap
faceZone had never been measured. It has been now (`plan.PLATE_PRE_SNAP_FACEZONE`), and it does not
rescue the per-face model - it confirms that model\x27s multiplier while the motion-pass count refutes
its structure. Every figure below is frozen from a measurement whose source is named in the
docstring of the constant it checks; these tests re-derive the arithmetic so a drift fails here
instead of ageing quietly in a comment.
"""
from meshpipeline.engines.bodyfit import plan

CEILING_S = 7_200.0          # Corintis call 2 h the ceiling and 1 h the target
TARGET_S = 3_600.0

# --- the delivered plate, frozen from /home/rehaan/harvest -------------------------------------
DELIVERED_SNAP_S = 2_288.37          # log.snappyHexMesh, "Finished meshing in" - INNER clock
DELIVERED_SNAP_STAGE_S = 2_328.5     # report["seconds"]["snappyHexMesh"] - the STAGE WALL
DELIVERED_VM_S = 17_998.0            # the job\x27s VM clock, quoted in runner.py
DELIVERED_INTERFACE_FACES = 7_928_859  # log.split, and both polyMesh/boundary files
DELIVERED_CELLS = 69_313_632

# --- the window pair, frozen from /home/rehaan/cust/rbz and the 12 fresh draws -------------------
WINDOW_CELLS = 246_624
WINDOW_BAFFLES = 35_541
WINDOW_PER_FACE_MS = 1.098450        # the per-face rate the recipe shipped with
# motion passes, measured: (baffle count -> passes). Two baffle counts, three rank counts.
MEASURED_PASSES = {0: 18, 27_603: 288, 35_541: 288}


def test_the_plate_pre_snap_facezone_is_the_delivered_interface():
    """The zone is the fluid/solid internal faces, which is what the split counts and the wall is."""
    assert plan.PLATE_PRE_SNAP_FACEZONE == DELIVERED_INTERFACE_FACES


def test_the_motion_passes_do_not_depend_on_the_baffle_count():
    """288 against 18 is the scaling law, and the baffle count does not enter it.

    This is the measurement that decides between the two models. If the extra work were per
    baffled face, the arm with 27,603 baffles would do fewer passes than the arm with 35,541. It
    does not - both do exactly 288, as do all three rank counts.
    """
    assert plan.BAFFLED_SNAP_MOTION_PASSES["control"] == MEASURED_PASSES[0]
    assert plan.BAFFLED_SNAP_MOTION_PASSES["baffled"] == MEASURED_PASSES[35_541]
    assert MEASURED_PASSES[27_603] == MEASURED_PASSES[35_541], (
        "the pass count moved with the baffle count, which would revive the per-face model")
    ratio = plan.BAFFLED_SNAP_MOTION_PASSES["baffled"] / plan.BAFFLED_SNAP_MOTION_PASSES["control"]
    assert abs(ratio - 16.0) < 1e-9


def test_the_per_face_model_sits_below_the_measured_range():
    """Pricing the baffles per baffled face gives 3.05 h, under a measured minimum of 5.31 h.

    The multiplier is right - the plate really would create 7,928,859 baffles. The STRUCTURE is
    wrong: 79.5% of the extra is a mesh-wide motion loop the baffle count does not enter.
    """
    per_face_h = (DELIVERED_SNAP_S
                  + WINDOW_PER_FACE_MS * 1e-3 * plan.PLATE_PRE_SNAP_FACEZONE) / 3600.0
    assert abs(per_face_h - 3.055) < 0.01, per_face_h
    lo, med, hi = plan.BAFFLED_PLATE_SNAP_HOURS
    assert lo < med < hi, (lo, med, hi)
    assert per_face_h < lo, (
        "the per-face model is supposed to be the optimistic end OUTSIDE the measured range")
    assert med / per_face_h > 1.9, med / per_face_h


def test_a_snap_that_cost_nothing_would_still_miss_the_ceiling():
    """The finding the baffle arithmetic kept hiding: body-fitting is not what breaks the budget."""
    # the STAGE wall, not snappy's inner clock: the two differ by 40.13 s of mpirun launch,
    # and mixing them is exactly the denominator bug this file exists to stop
    assert abs(plan.BODYFIT_NONSNAP_SECONDS - (DELIVERED_VM_S - DELIVERED_SNAP_STAGE_S)) < 1.0
    mixed = DELIVERED_VM_S - DELIVERED_SNAP_S
    assert abs(mixed - plan.BODYFIT_NONSNAP_SECONDS - 40.13) < 0.01, mixed
    assert plan.BODYFIT_NONSNAP_SECONDS / CEILING_S > 2.0, "a free snap would now fit the ceiling"
    assert plan.BODYFIT_NONSNAP_SECONDS / TARGET_S > 4.0


def test_the_body_fitted_plate_misses_the_ceiling_on_every_draw():
    """Not "probably over" - over at the most favourable draw of twelve."""
    lo, _med, hi = plan.BAFFLED_PLATE_SNAP_HOURS
    best = plan.BODYFIT_NONSNAP_SECONDS + lo * 3600.0
    worst = plan.BODYFIT_NONSNAP_SECONDS + hi * 3600.0
    assert best / CEILING_S > 4.5, best / CEILING_S
    assert worst / CEILING_S > 6.0, worst / CEILING_S


def test_the_delivered_staircase_was_already_over_before_any_baffling():
    assert DELIVERED_VM_S / CEILING_S > 2.4
    assert DELIVERED_SNAP_S / DELIVERED_VM_S < 0.13, (
        "the snap is a small part of the delivered clock, which is the whole point")


def test_the_snap_is_parallel_whatever_the_state_note_says():
    """226.14 s on one rank against 51.27 s on eight is 4.41x, so the snap is not a serial pass."""
    r = plan.BAFFLED_WINDOW_SNAP_BY_RANKS
    assert r[1] / r[8] > 4.0, r
    # and 32 ranks is WORSE on a window this small - reported, not explained away
    assert r[32] > r[8], r
    assert WINDOW_CELLS // 32 < 10_000, "the 32-rank row is communication-bound by construction"


def test_the_plate_baffles_more_faces_per_cell_than_the_window_does_not_hold():
    """The plate is LESS baffle-dense than the window, so a per-cell model is not the per-face one.

    0.11440 interface faces per cell on the plate against 0.14411 on the window: the plate has
    0.7938x the density, which is exactly the factor the patch-point term is rescaled by.
    """
    plate = plan.PLATE_PRE_SNAP_FACEZONE / DELIVERED_CELLS
    window = WINDOW_BAFFLES / WINDOW_CELLS
    assert plate < window
    assert abs(plate / window - 0.7938) < 1e-3, plate / window
