# Responsibility: A body-fitted wall that lands on this CAD costs more than the integer ceiling, and every figure that says so is re-derived here.
# Owns: plan.WALL_POSITION_FRONTIER, plan.INT32_DELIVERY_CEILING_CELLS, plan.ALONG_CELL_OFF_THE_CAD_M and the two refusals that read them.
# Boundaries: the price and the refusal. The tail shares are MEASURED and frozen as data; what measures them is engines/bodyfit/measure.py and what judges them is gates.gate_position.
"""The question this file closes: is a body-fitted wall deliverable on this part AT ALL.

C4h proved a castellated wall can sit ON the CAD - 0.0027 um area-weighted, `Mesh OK` on both
regions - and it prices at 13.0929x the int32 delivery ceiling, so it cannot be delivered. The
strand before this one named the experiment that decides it and did not run it: hold the DELIVERED
across (7.5571 um) and along (99.9997 um) wall cells and coarsen only the DEPTH cell until the price
fits, then measure where the wall lands.

IT WAS RUN, AND THE DEPTH CELL WAS THE WRONG AXIS. Eleven arms on 16 December 2026, every one in the
same 8 x 14 x 8 window of the delivered plate's own background on the same corner of the customer's
coolant surface, every one snappy's own castellation at 4 levels, differing only in the wall cell:

  * the depth ladder (the asked experiment) - across and along HELD at the delivered cells, depth
    swept 739.7500 -> 369.8750 -> 184.9375 -> 105.6786 -> 67.2500 -> 36.9875 -> 13.2098 um. The
    share of wall area beyond `gates.POSITION_TAIL_BAR_M` falls 33.2759% -> 2.5550% AND STOPS, 25x
    over the 0.100% allowance at a depth cell five times finer than the ceiling can pay for. Only
    the coarsest rung fails in depth at all (278.7159 um); the rest read 0.0875 um or better, so the
    axis being swept was not the axis carrying the error.

  * the along ladder - across and depth held, along swept. Y56 and G56x04 differ ONLY in the along
    cell and read 2.5550% against 0.0278%, and the ACROSS axis's own error moves with it, 2.0030 um
    to 0.0329 um on the same 7.5571 um across cell. The 1.9 um "across floor" this engine quoted was
    the along cell.

SO THE ANSWER IS NO, AND IT IS A PRICE. The cheapest wall measured to land inside the bar at the
plate's own across cell is 7.5571 x 36.9875 x 49.9999 um - the CHEAPEST arm on this route to pass
`gates.gate_position` outright at that across cell, cell read by `measure.delivered_cell` at
`rung_median`; C4h and B4h pass that gate outright too, and both are refused elsewhere - and it
prices at 1,294,123,869 cells, 1.8455x the ceiling. The dearest cell that FITS the ceiling leaves
3.1194% of its wall outside the bar. The two sets do not meet.

WHAT IS DATA HERE AND WHAT IS DERIVED. The tail shares are measurements and are frozen in
`plan.WALL_POSITION_FRONTIER`; they cannot be re-derived from arithmetic and this file does not
pretend to. Every PRICE in that table is re-derived below through `plan_castellated` +
`commensurate_domain` + `Plan.total_cells` on the real plate, which is the path
`CASTELLATED_PLATE_PRICE` is re-derived down in
`test_the_castellated_plate_price_is_one_table.py`, with that file's frozen customer CAD rows.
"""
from __future__ import annotations

import pytest
from tests.unit.engines.test_the_castellated_plate_price_is_one_table import (
    CHANNEL_M,
    PLANES,
    RAW_DOMAIN,
    _rows_for,
)

from meshpipeline.engines.bodyfit.gates import POSITION_TAIL_SHARE
from meshpipeline.engines.bodyfit.plan import (
    ALONG_CELL_OFF_THE_CAD_M,
    FLOOR_CELLS_ACROSS,
    INT32_DELIVERY_CEILING_CELLS,
    WALL_POSITION_FRONTIER,
    Axis,
    Box,
    Plan,
    cheapest_wall_on_the_cad,
    commensurate_domain,
    dearest_wall_under_the_ceiling,
    plan_castellated,
    refuse_for_along_cell,
    refuse_for_integer_ceiling,
    refuse_for_resolution,
)

#: The arm that is kept in the table precisely because it does BOTH - clears the bar at 0.0831% and
#: fits the ceiling at 0.8392x - and is refused one arm earlier on resolution. See
#: `test_the_one_arm_that_does_both_is_refused_on_resolution`.
COARSE_ARM = "B4h"


def _plate_cells(wall: tuple[float, float, float]) -> tuple[int, int]:
    """`(cheapest level, cells)` for this wall cell on the real plate, the product's own two passes.

    Pass one sizes the axes on the raw domain, `commensurate_domain` moves the domain onto that
    background, pass two is the plan that would be built. Identical in shape to `_priced` in the
    price-table test; the only difference is that the wall cell varies and the level is searched.
    """
    best: tuple[int, int] | None = None
    for levels in (2, 3, 4, 5, 6):
        try:
            sizing = plan_castellated(RAW_DOMAIN, wall_cell_m=wall, levels=levels)
            domain = commensurate_domain(RAW_DOMAIN, sizing.axes)
            cells = plan_castellated(domain, wall_cell_m=wall, levels=levels,
                                     wetted_area_by_band_m2=_rows_for(domain),
                                     depth_planes=PLANES).total_cells()
        except ValueError:
            continue
        if best is None or cells < best[1]:
            best = (levels, cells)
    assert best is not None, f"the planner refused {wall} at every level"
    return best


def _window_plan(wall: tuple[float, float, float], *, levels: int = 4) -> Plan:
    """A castellated plan whose WALL CELL is `wall`, for driving the refusals.

    The domain is the measurement window itself - 8 x 14 x 8 of the delivered background - so the
    plan is the arm, not a reconstruction of it. `Plan.wall_cell_m` is
    `delivered_background / 2 ** levels`, so each axis's background is the wall cell times the
    level and the division count comes back exactly as the arm was built with.
    """
    lo = (0.011032134, 0.021610178053, 0.063808589)
    ext = (8 * 483.653977e-6, 14 * 845.428556e-6, 8 * 399.998895e-6)
    domain = Box("domain", lo, tuple(lo[i] + ext[i] for i in range(3)))
    axes = tuple(Axis(n, ext[i] / max(1, round(ext[i] / (wall[i] * 2 ** levels))), 0)
                 for i, n in enumerate("xyz"))
    return Plan(domain=domain, axes=axes, fine=domain, surface_levels=levels,
                across_axis=0, depth_axis=1)


@pytest.mark.parametrize("arm", sorted(WALL_POSITION_FRONTIER))
def test_every_price_in_the_frontier_is_re_derived(arm):
    """The price column is not a comment: every row comes back out of the arithmetic that made it.

    Same guard as `test_every_row_of_the_table_is_re_derived` for `CASTELLATED_PLATE_PRICE`, and
    for the same reason - two plate price tables stood in this tree and neither was reproducible.
    """
    wall, _tail, cells = WALL_POSITION_FRONTIER[arm]
    _levels, got = _plate_cells(wall)
    assert got == cells, (arm, got, cells)


def test_no_wall_cell_both_lands_on_the_cad_and_fits_the_ceiling():
    """THE ANSWER, as a set intersection over the measured table.

    Restricted to the across cell the plate's own resolution requirement pins - everything in the
    table at 7.5571 um, which is 13.0 cells across the 98.2422 um passage - the arms that clear the
    position bar and the arms that fit the ceiling are DISJOINT. That is the finding, and if a
    future arm breaks it this test is where it is noticed.
    """
    across = WALL_POSITION_FRONTIER["C4h"][0][0]
    at_plate_across = {n: r for n, r in WALL_POSITION_FRONTIER.items()
                       if abs(r[0][0] - across) <= 1e-6 * across}
    assert len(at_plate_across) == len(WALL_POSITION_FRONTIER) - 1, (
        "only the coarse arm sits off the plate's across cell")
    on_cad = {n for n, (_w, t, _c) in at_plate_across.items() if t <= POSITION_TAIL_SHARE}
    fits = {n for n, (_w, _t, c) in at_plate_across.items()
            if c <= INT32_DELIVERY_CEILING_CELLS}
    assert on_cad, "the table carries no arm inside the position bar"
    assert fits, "the table carries no arm under the ceiling"
    assert not (on_cad & fits), sorted(on_cad & fits)


def test_the_cheapest_wall_on_the_cad_is_the_measured_one_and_what_it_costs():
    """The two ends of the gap, named, so the refusal's numbers have one source."""
    arm, wall, tail, cells = cheapest_wall_on_the_cad(
        across_m=WALL_POSITION_FRONTIER["C4h"][0][0])
    assert arm == "G20x04", arm
    assert cells == 1_294_123_869, cells
    assert tail <= POSITION_TAIL_SHARE
    assert cells / INT32_DELIVERY_CEILING_CELLS == pytest.approx(1.8455, abs=5e-5)
    # and the best a plan that FITS has ever done on position, which is the other end of it
    dear, _dw, dear_tail, dear_cells = dearest_wall_under_the_ceiling()
    assert dear == "G04x04", dear
    assert dear_cells <= INT32_DELIVERY_CEILING_CELLS
    assert dear_tail == pytest.approx(0.031194), dear_tail
    assert dear_tail > POSITION_TAIL_SHARE * 30, "the dearest fitting arm misses the bar by 30x+"
    # the window arm's own wall cell is the one the table carries, to the micron
    assert [round(v * 1e6, 4) for v in wall] == [7.5571, 36.9875, 49.9999]


def test_the_one_arm_that_does_both_is_refused_on_resolution():
    """B4h clears the bar AND fits the ceiling, and is thrown out one arm earlier - not by this.

    It is kept in the table rather than dropped from it, because a table that silently omitted the
    row that contradicts the headline would be the table lying. What refuses it is
    `refuse_for_resolution`, on 3.25 cells across the passage against a floor of 12.
    """
    wall, tail, cells = WALL_POSITION_FRONTIER[COARSE_ARM]
    assert tail <= POSITION_TAIL_SHARE
    assert cells <= INT32_DELIVERY_CEILING_CELLS
    plan = _window_plan(wall)
    across = plan.cells_across(CHANNEL_M)
    assert across < FLOOR_CELLS_ACROSS, across
    assert refuse_for_resolution(plan, CHANNEL_M)
    # AND IT IS NOT WHAT THE CEILING REFUSAL WOULD OFFER. `cheapest_wall_on_the_cad` is asked for
    # one across cell for exactly this reason.
    assert cheapest_wall_on_the_cad(across_m=wall[0])[0] == COARSE_ARM
    assert cheapest_wall_on_the_cad(
        across_m=WALL_POSITION_FRONTIER["C4h"][0][0])[0] != COARSE_ARM


def test_the_ceiling_refusal_fires_on_the_wall_that_lands_on_the_cad():
    """C4h's wall is ON the CAD and `refuse_for_integer_ceiling` is what stops it."""
    wall, tail, cells = WALL_POSITION_FRONTIER["C4h"]
    assert tail == 0.0
    plan = _window_plan(wall)
    # the window plan is small; the refusal is about the PLATE price, so drive it on the plate plan
    levels, _cells = _plate_cells(wall)
    sizing = plan_castellated(RAW_DOMAIN, wall_cell_m=wall, levels=levels)
    domain = commensurate_domain(RAW_DOMAIN, sizing.axes)
    plate = plan_castellated(domain, wall_cell_m=wall, levels=levels,
                             wetted_area_by_band_m2=_rows_for(domain), depth_planes=PLANES)
    assert plate.total_cells() == cells
    why = refuse_for_integer_ceiling(plate)
    assert why, "a wall at 13.09x the ceiling must be refused"
    assert f"{INT32_DELIVERY_CEILING_CELLS:,}" in why
    assert "G20x04" in why, why
    assert "1,294,123,869" in why, why
    # and the window arm of the same cell is UNDER the ceiling, so the refusal is on the price and
    # not on the cell: the same wall cell on a small domain is not refused
    assert refuse_for_integer_ceiling(plan) == ""


def test_a_plan_under_the_ceiling_is_still_refused_on_the_along_cell():
    """Y11 and G04x04 FIT the ceiling and miss the bar, which a price refusal cannot catch.

    This is the arm that makes the pair of refusals necessary rather than decorative: without it a
    plan at 0.9380x the ceiling goes to the mesher and comes back refused by `gate_position` after
    the hours are spent.
    """
    wall, tail, cells = WALL_POSITION_FRONTIER["Y11"]
    assert cells < INT32_DELIVERY_CEILING_CELLS
    assert tail > POSITION_TAIL_SHARE
    plan = _window_plan(wall)
    assert plan.wall_cell_m[2] == pytest.approx(ALONG_CELL_OFF_THE_CAD_M, rel=1e-9)
    why = refuse_for_along_cell(plan)
    assert why, "the delivered along cell is measured off the CAD at every depth"
    assert "Y56" in why and "D4" in why, why
    # the refusal quotes the measured range at that along cell and not a bar of its own
    assert f"{min(t for _w, t, _c in WALL_POSITION_FRONTIER.values() if _w[2] == wall[2]) * 100:.4f}%" in why, why
    # EIGHT ARMS AT THAT ALONG CELL AND EVERY ONE OF THEM MISSED, which is what the refusal claims.
    # Eight arms over seven distinct depth cells: H5 and Y02 reach the same wall cell at levels 5
    # and 4 off different backgrounds, and both miss - the one check this ladder has that the LEVEL
    # does not decide it, which D3 and D4 made once already at the coarse end.
    at_bar = [n for n, (w, t, _c) in WALL_POSITION_FRONTIER.items()
              if abs(w[2] - ALONG_CELL_OFF_THE_CAD_M) <= 1e-12 * ALONG_CELL_OFF_THE_CAD_M]
    assert len(at_bar) == 8, sorted(at_bar)
    assert len({WALL_POSITION_FRONTIER[n][0][1] for n in at_bar}) == 7, sorted(at_bar)
    assert all(WALL_POSITION_FRONTIER[n][1] > POSITION_TAIL_SHARE for n in at_bar)
    # and the same across and depth cells one step finer along are NOT refused
    finer = (wall[0], wall[1], WALL_POSITION_FRONTIER["G11x04"][0][2])
    assert refuse_for_along_cell(_window_plan(finer)) == ""


def test_the_along_refusal_says_nothing_about_an_across_cell_it_never_measured():
    """A coarse along cell on an UNMEASURED across cell is not refused on this part's table.

    The frontier is seventeen arms on one customer surface. Another part's along pitch is its own
    feature pitch and this measurement does not reach it; refusing on the strength of a measurement
    of a different geometry is the error the refuted error-per-cell ratio made.
    """
    _w, _t, _c = WALL_POSITION_FRONTIER["Y11"]
    stranger = (3.0e-06, _w[1], _w[2])
    assert not any(abs(w[0] - stranger[0]) <= 1e-6 * w[0]
                   for w, _tt, _cc in WALL_POSITION_FRONTIER.values())
    plan = _window_plan(stranger)
    assert plan.wall_cell_m[2] == pytest.approx(ALONG_CELL_OFF_THE_CAD_M, rel=1e-9)
    assert refuse_for_along_cell(plan) == ""


def test_the_along_refusal_leaves_a_plan_that_is_not_castellated_alone():
    """A ladder plan is a staircase by construction and is refused next door, not here."""
    wall, _tail, _cells = WALL_POSITION_FRONTIER["Y11"]
    lo = (0.011032134, 0.021610178053, 0.063808589)
    ext = (8 * 483.653977e-6, 14 * 845.428556e-6, 8 * 399.998895e-6)
    domain = Box("domain", lo, tuple(lo[i] + ext[i] for i in range(3)))
    ladder = Plan(domain=domain,
                  axes=tuple(Axis(n, ext[i] / max(1, round(ext[i] / wall[i])), 0)
                             for i, n in enumerate("xyz")),
                  fine=domain, surface_levels=0, across_axis=0, depth_axis=1)
    assert not ladder.castellated
    assert refuse_for_along_cell(ladder) == ""
def _plate_plan(arm: str) -> Plan:
    """The real-plate castellated plan at `arm`'s wall cell, at its cheapest level."""
    wall, _tail, cells = WALL_POSITION_FRONTIER[arm]
    levels, _c = _plate_cells(wall)
    sizing = plan_castellated(RAW_DOMAIN, wall_cell_m=wall, levels=levels)
    domain = commensurate_domain(RAW_DOMAIN, sizing.axes)
    plate = plan_castellated(domain, wall_cell_m=wall, levels=levels,
                             wetted_area_by_band_m2=_rows_for(domain), depth_planes=PLANES)
    assert plate.total_cells() == cells
    return plate


def _refusal(plan: Plan):
    """What `preflight.check_plan` - the thing `driver.drive` actually calls - says about a plan.

    Memory is unbounded and the bounds are empty on purpose: this asks which arm of `check_plan`
    answers, not whether some other arm could. `offaxis_pct` is the customer coolant's own measured
    share, so the angled-wall arm downstream is reachable and cannot be the reason a test passes.
    """
    from meshpipeline.engines.bodyfit import preflight as PF
    return PF.check_plan(plan, passage_m=CHANNEL_M, available_bytes=1e18, surface_bounds={},
                         offaxis_pct=18.4205)


def test_the_ceiling_refusal_is_what_check_plan_answers_and_not_just_a_function():
    """THE WIRING, not the function: `check_plan` has to be the thing that says it.

    Both refusals above are tested by calling them directly, and that is a test of arithmetic. The
    claim they are made for is that a castellated plan MEETS them before a mesher, which only
    `preflight.check_plan` can keep - and deleting either call from it left this file's other
    twenty-four tests green, which is how a refusal comes to have a caller on paper and none in the
    path. Driven on the real plate at G20x04's own wall cell, the cheapest wall measured onto this
    CAD: 1.8455x the ceiling, so the ceiling arm is the one that must answer.
    """
    plate = _plate_plan("G20x04")
    assert plate.total_cells() > INT32_DELIVERY_CEILING_CELLS
    refusal = _refusal(plate)
    assert refusal is not None, "a plan at 1.8455x the int32 ceiling must not reach a mesher"
    assert refusal.cause == "cell_budget", refusal.cause
    assert "int32 face addressing" in refusal.builder_text, refusal.builder_text
    assert f"{INT32_DELIVERY_CEILING_CELLS:,}" in refusal.builder_text
    # and the facts the customer's own CELL_BUDGET sentence is rendered from travel with it
    assert refusal.facts["cells"] == plate.total_cells()
    assert refusal.facts["limit"] == INT32_DELIVERY_CEILING_CELLS
    assert refusal.facts["x_ceiling"] == pytest.approx(
        plate.total_cells() / INT32_DELIVERY_CEILING_CELLS, rel=1e-4)


def test_the_along_refusal_is_what_check_plan_answers_for_a_plan_that_fits():
    """The same wiring on the arm the ceiling cannot catch, which is the whole point of the pair.

    Y11 FITS the ceiling at 0.9380x, so `refuse_for_integer_ceiling` returns "" on it and only the
    along arm is left between this plan and five hours of mesher.
    """
    plate = _plate_plan("Y11")
    assert plate.total_cells() < INT32_DELIVERY_CEILING_CELLS
    refusal = _refusal(plate)
    assert refusal is not None
    assert refusal.cause == "mesh_quality", refusal.cause
    assert "along the passage, at or coarser than the" in refusal.builder_text, refusal.builder_text
    assert refusal.facts["along_cell_um"] == pytest.approx(ALONG_CELL_OFF_THE_CAD_M * 1e6, rel=1e-6)
    assert refusal.facts["across_cell_um"] == pytest.approx(7.5571, abs=1e-4)
