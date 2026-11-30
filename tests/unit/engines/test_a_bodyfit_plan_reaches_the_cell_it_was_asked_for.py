# Responsibility: A body-fitted plan reaches the exact cell its passage requirement implies, and refuses when it cannot fit or cannot resolve.
# Owns: engines/bodyfit/plan.py's arithmetic and its two refusals.
# Boundaries: arithmetic only; rendering the dicts and running the stages are other modules' tests.
"""A plan is sized from the PASSAGE, never from a background cell.

This is the defect the whole route exists to undo. The conjugate engine chose a background cell and
let the across-channel count fall out of it, then reported the shortfall ungated - which is how a
customer came to be told four cells across a channel whose own product rule asks for thirteen.

So the plan here works the other way: the target cell comes from "13 across a 100.63 um passage",
and each axis's background is that target times a power of two, so the fine box reaches the target
EXACTLY rather than approximately.

The three measured facts it is built on, all from the real Corintis plate on 2026-11-30:

  - isotropic at 12.95 across is 10.0e9 cells for the fin band; anisotropic is 51.9M
  - a background fine in x over the whole 177.5 mm plate is 9.0e9 cells, so the fine cell must be
    LOCAL
  - snappy's own refinement halves all three axes at once, so it cannot make it local; refineMesh
    with `directions ( tan1 )` doubles one axis, measured taking a block's aspect 1 -> 2 -> 4 -> 8
    with checkMesh OK at every step
"""
from __future__ import annotations

import math

import pytest

from meshpipeline.engines.bodyfit.plan import (
    CEILING_CELLS_ACROSS,
    FLOOR_CELLS_ACROSS,
    PEAK_BYTES_PER_CELL,
    SNAP_FLOOR_CELLS_ACROSS,
    TARGET_CELLS_ACROSS,
    Axis,
    Box,
    Plan,
    plan_for_passages,
    refuse_for_memory,
    refuse_for_resolution,
)

MM = 1e-3
UM = 1e-6

#: The real plate, measured: clean_block.stl's bounding box.
PLATE = Box("plate", (0.0, 20.1102 * MM, 0.0), (177.500 * MM, 61.9462 * MM, 101.000 * MM))
#: The fin band, measured: STEP sections bisected to a 63 nanometre window, and the fin field's
#: footprint from a centroid histogram of the band.
FIN = Box("fin_field", (0.0, 21.610162 * MM, 0.0), (57.71 * MM, 23.110000 * MM, 50.01 * MM))
CHANNEL = 100.63 * UM
BAND_DEPTH = 23.110000 * MM - 21.610162 * MM
BROAD = 2.112 * MM


@pytest.fixture
def plate_plan() -> Plan:
    return plan_for_passages(PLATE, FIN, CHANNEL, BAND_DEPTH, across_axis=0, depth_axis=1)


def test_the_cell_the_plan_delivers_is_not_the_cell_it_asked_for_and_both_are_reported(plate_plan):
    """blockMesh takes an INTEGER division count, so the cell it builds is the domain over that
    count and not the target. Quoting the target is how `13.00 cells across` was published for a
    mesh that delivers 12.00: the probe window is 6.500000 background cells, a perfect rounding
    tie, so 13 was not reachable there at all."""
    asked = plate_plan.target_m[plate_plan.across_axis]
    assert math.isclose(asked, CHANNEL / TARGET_CELLS_ACROSS, rel_tol=1e-12)

    # 177.500 mm / 495.4112 um is 358.3 divisions, which rounds to 358, so the delivered
    # background is 495.8101 um and the delivered cell is that over 2**6.
    got = plate_plan.delivered_m[plate_plan.across_axis]
    assert plate_plan.divisions()[0] == 358
    assert math.isclose(got, 0.1775 / 358 / 64, rel_tol=1e-12)
    assert got > asked, "the integer rounding went DOWN in divisions, so the cell came out coarser"

    # and the count across comes off the delivered cell, not the asked-for one
    assert math.isclose(plate_plan.cells_across(CHANNEL), CHANNEL / got, rel_tol=1e-12)
    assert math.isclose(plate_plan.cells_across(CHANNEL), 12.9895, rel_tol=1e-4), (
        "the real figure on this plate is 12.99 across, not the 13.00 the target implies")
    assert FLOOR_CELLS_ACROSS <= plate_plan.cells_across(CHANNEL) <= 15


def test_the_count_asked_for_sits_inside_the_customers_range(plate_plan):
    got = plate_plan.cells_across(CHANNEL)
    assert FLOOR_CELLS_ACROSS <= got <= CEILING_CELLS_ACROSS


def test_every_background_cell_is_a_power_of_two_above_its_target(plate_plan):
    """The whole point. A background that is not a power of two above the target cannot reach it,
    and the fine cell becomes whatever falls out."""
    for a in plate_plan.axes:
        ratio = a.background_m / a.target_m
        assert math.isclose(ratio, 2 ** a.halvings, rel_tol=1e-12), (
            f"{a.name}: background {a.background_m * 1e6:.4f} um is {ratio:.4f}x its target, "
            f"which is not 2^{a.halvings}")


def test_the_depth_axis_gets_the_declared_number_of_cells_through_the_band(plate_plan):
    from meshpipeline.engines.bodyfit.plan import DEPTH_CELLS
    assert math.isclose(plate_plan.target_m[1], BAND_DEPTH / DEPTH_CELLS, rel_tol=1e-12)


def test_the_plan_is_three_to_four_times_smaller_than_the_delivered_cfmesh_mesh(plate_plan):
    """The delivered plate, from its own manifest: 328,714,251 cells at a median 3.9988 across.

    This plan is 13.00 across. So it must be both FINER and SMALLER, which is the claim the route
    change rests on, and a regression in either direction should fail here.
    """
    DELIVERED = 328_714_251
    got = plate_plan.total_cells()
    assert got < DELIVERED / 3.0, (
        f"{got:,} cells is not comfortably under the delivered {DELIVERED:,}")
    assert got > 40_000_000, (
        f"{got:,} cells is suspiciously small for a 13-across plate; the fin box is probably "
        f"not being refined")


def test_a_uniform_fine_background_would_be_billions(plate_plan):
    """Why the fine cell has to be local, as arithmetic rather than as a comment."""
    fine_everywhere = Plan(domain=PLATE, fine=PLATE,
                           axes=tuple(Axis(a.name, a.target_m, 0) for a in plate_plan.axes))
    assert fine_everywhere.total_cells() > 5e9, (
        "a background at the target cell over the whole plate should be billions of cells; if it "
        "is not, the measured plate extent or the target cell has changed")


def test_memory_refuses_a_plan_that_cannot_fit_and_says_why(plate_plan):
    small = 13e9                 # this laptop's available memory
    why = refuse_for_memory(plate_plan, small)
    assert why, "a 67M-cell plan must be refused on 13 GB"
    assert "GB" in why and "memory in ONE process" in why
    big = plate_plan.peak_bytes() * 2.0
    assert refuse_for_memory(plate_plan, big) == "", "it must pass on a box with the memory"


def test_memory_carries_a_margin_for_the_transition_cells(plate_plan):
    """refineMesh leaves polyhedral transition cells at the boundary of each refined set, measured
    at 2.2% on a small probe, and the cell estimate leaves them out. Under-counting is the unsafe
    direction, so the refusal carries a margin."""
    exact = plate_plan.peak_bytes()
    assert refuse_for_memory(plate_plan, exact), (
        "a box with EXACTLY the estimated bytes must still be refused, because the estimate is "
        "known to under-count")


def test_resolution_refuses_a_plan_that_does_not_resolve_its_passage(plate_plan):
    assert refuse_for_resolution(plate_plan, CHANNEL) == ""
    # a passage half the width the plan was built for gets half the cells across
    # 90% of the channel is 11.69 across: under the declared floor of 12, over the snap floor
    narrow = refuse_for_resolution(plate_plan, CHANNEL * 0.9)
    assert narrow and "under the declared floor" in narrow, narrow
    # half the channel is 6.49 across, which is under the SNAP floor and refused harder
    half = refuse_for_resolution(plate_plan, CHANNEL / 2)
    assert half and "snap floor" in half


def test_a_plan_below_the_measured_snap_floor_is_refused_at_construction():
    """3.23 cells across reported "Finished meshing with 25 illegal faces" AND exited 0, so the
    floor is a construction-time refusal and not a warning."""
    with pytest.raises(ValueError, match="snap floor"):
        plan_for_passages(PLATE, FIN, CHANNEL, BAND_DEPTH, cells_across=4)
    assert SNAP_FLOOR_CELLS_ACROSS > 4, "the floor must sit above the count that failed"


def test_an_axis_refuses_a_nonsense_cell():
    with pytest.raises(ValueError, match="positive"):
        Axis("x", 0.0, 3)
    with pytest.raises(ValueError, match="halvings"):
        Axis("x", 1e-6, 99)


def test_the_broad_passage_is_served_by_isotropic_levels_not_by_the_fine_cell(plate_plan):
    """A 2.112 mm serpentine passage does not want a 7.74 um cell. The background gives it 4.26
    across in x, so two isotropic snappy levels bring it to 17.1 - and isotropic is right there,
    because a millimetre-scale passage has no direction to be anisotropic about."""
    bg_across = BROAD / plate_plan.background_m[0]
    assert 3.0 < bg_across < 6.0, f"the background gives {bg_across:.2f} across the broad passage"
    assert BROAD / (plate_plan.background_m[0] / 4) > FLOOR_CELLS_ACROSS, (
        "two isotropic levels should carry the broad passage past the floor")


def test_the_memory_constant_is_named_once_and_is_the_snappy_one(plate_plan):
    """gmshToFoam's 970 B/cell is a different route's number and must not be reached for here."""
    from meshpipeline.engines.bodyfit.plan import GMSH_TO_FOAM_BYTES_PER_CELL
    assert PEAK_BYTES_PER_CELL != GMSH_TO_FOAM_BYTES_PER_CELL
    assert math.isclose(plate_plan.peak_bytes(),
                        plate_plan.total_cells() * PEAK_BYTES_PER_CELL, rel_tol=1e-12)


def test_the_plan_describes_itself_in_numbers(plate_plan):
    lines = plate_plan.describe()
    text = "\n".join(lines)
    assert "background" in text and "total" in text
    assert "DELIVERED" in text and "asked for" in text, (
        "the description must carry the cell the mesh GETS and the one it was asked for, side by "
        "side: quoting only the target is how a customer was told 13.00 for a mesh at 12.00")
    assert "GB" in text
    # no line may be an adjective where a number belongs
    assert "about" not in text.lower()
