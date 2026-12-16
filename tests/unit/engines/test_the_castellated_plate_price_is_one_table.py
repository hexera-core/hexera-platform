# Responsibility: The castellated recipe's price on the real plate is ONE table, re-derived through the product's own arithmetic rather than quoted from a comment.
# Owns: plan.CASTELLATED_PLATE_PRICE and every figure in the tree that quotes it.
# Boundaries: the price. What the recipe BUILDS is native.stages' arms; whether a machine can hold it is the preflight tests' business.
"""Two different plate price tables stood in this tree and NEITHER was reproducible from the code.

    where                                     level 2       level 3       level 4       level 5
    native.stages / dicts / castellated_cells 292,222,205   287,774,502   346,142,764   458,555,879
    driver                                    292,222,205   289,315,189   345,840,910   462,301,514
    re-derived through geometry.compose       292,218,807   289,315,193   345,840,914   462,301,518

THE FIRST WAS OFF BY A DOMAIN. It priced every row "vs delivered 69,313,632", and the delivered
plan is 69,704,256 - so it came off a domain this code no longer builds, and it misses levels 3, 4
and 5 by 1,540,691, 301,850 and 3,745,639 cells.

THE SECOND WAS OFF BY A COPIED ROW. Levels 3, 4 and 5 are each exactly 4 cells under a re-derivation
at HEAD, which is a float that lands differently somewhere in five band boundaries; level 2 is
3,398 OVER, because that row was carried across from the older table unchanged rather than
re-derived. Which is why it is the only row the two tables agreed on, and the agreement meant
nothing.

So "pick whichever one is right" was not answerable from either. This file re-derives the whole
table through `plan_castellated`, `commensurate_domain` and `Plan.total_cells` - the product's own
path, the one `geometry.compose` takes - with the only thing that needs the customer's CAD frozen
as data: `measure.wetted_area_by_band`'s five rows over the delivered plate's own bands.

WHERE THE FROZEN DATA COMES FROM, so it can be re-measured. `geometry.compose(rec, fluid.stl,
surface_levels=N)` where `rec` is rebuilt from the DELIVERED plate's own `bodyfit_plan.json` of
10 Dec 2026 (`/home/rehaan/ptest/src`) and `fluid.stl` is the customer's coolant surface,
md5 6eeda216... The validation that the reconstruction is the delivered plate and not an
approximation of it is `test_level_zero_reproduces_the_delivered_mesh`: the same call at level 0
comes back at exactly 69,704,256 cells, the count that run delivered.

Every number in here is measured, not invented.
"""
from __future__ import annotations

import pytest

from meshpipeline.engines.bodyfit.plan import (
    CASTELLATED_PLATE_PRICE,
    MEMORY_MARGIN,
    PEAK_BYTES_PER_CELL,
    Box,
    commensurate_domain,
    plan_castellated,
    plan_for_passages,
)

#: The part's own bounding box BEFORE `commensurate_domain` moves it onto a background cell, from
#: the delivered plan's `domain` less its recorded `domain_grown_m`.
RAW_DOMAIN = Box("domain", (-0.05958134681, 0.021610178053, -0.006591216661),
                 (0.11062975972861538, 0.05868117883842857, 0.09040959924451443))

#: The fine scale's own box, measured off the customer's surface by `cad/scales`.
FINE = Box("fine", (-0.007076315116, 0.021610178053, 0.015974188223),
           (0.05291871354, 0.03344617784, 0.067824631929))

#: The cell the LADDER asks for, per axis - domain-independent, read off the part. `plan_castellated`
#: takes this and sizes its background at `wall * 2 ** levels`, which is the whole idea.
WALL_CELL_M = (7.5570933846153844e-06, 0.0008454285562142857, 9.999972224286438e-05)

#: The measured depth planes: the chip interface, the coolant floor, its ceiling, and the top of the
#: fin band. Every level keeps all four - they are well inside the domain on every one.
PLANES = (0.023110177367925647, 0.024110177531838417, 0.0281461775302887, 0.03344617784023285)

CHANNEL_M = 98.242214e-6
DEPTH_M = 0.011835999787
ALONG_PITCH_M = 9.99997236949737e-05

#: `measure.wetted_area_by_band` over the customer's own surface on the delivered plate's bands:
#: (band lo, band hi, area projected on x, on y, on z) in metres and square metres. The first four
#: rows are the same at every level because the planes are; only the LAST band's upper bound moves,
#: because it is the domain's own top face and the commensurate domain is taller at coarser
#: backgrounds. `_rows_for` puts that back.
AREA_ROWS: tuple[tuple[float, float, float, float, float], ...] = (
    (0.021610178053, 0.023110177367925647,
     0.018841804438224433, 0.0007178863082990544, 0.0014941383996872673),
    (0.023110177367925647, 0.024110177531838417,
     7.999998897313676e-06, 0.0007835156803437638, 0.0005796000855132922),
    (0.024110177531838417, 0.0281461775302887,
     0.00043800815657790704, 0.0018085669819991562, 0.0023752725029296245),
    (0.0281461775302887, 0.03344617784023285,
     0.008241020090929311, 0.0057064218104267775, 0.013083366874360153),
    (0.03344617784023285, 0.05880903452642857,
     0.0007166186903502375, 0.008559727739996609, 0.0011515537141633947),
)

#: The delivered mesh's own cell count, from the run's `bodyfit_plan.json` and from the mesh.
DELIVERED_CELLS = 69_704_256


def _rows_for(domain: Box):
    """The area rows with the last band closed on THIS domain's top face, as `compose` does.

    `Plan.bands` runs from the domain's low face to its high one, so the final band's upper bound is
    the domain's own top and moves with the commensurate domain. Everything else is the part's.
    """
    last = AREA_ROWS[-1]
    return AREA_ROWS[:-1] + ((last[0], domain.hi[1], last[2], last[3], last[4]),)


def _priced(levels: int):
    """One level, down the product's own two passes.

    Pass one sizes the axes on the RAW domain; `commensurate_domain` then moves the domain onto
    those axes' background cell; pass two is the plan the mesh is built from. The order matters and
    it is the whole of why the sizing pass's own numbers are not the price: on this part at level 4
    the sizing pass gives a 257,664-cell background and the plan that gets built is 345,840,914
    cells.
    """
    sizing = plan_castellated(RAW_DOMAIN, wall_cell_m=WALL_CELL_M, levels=levels)
    domain = commensurate_domain(RAW_DOMAIN, sizing.axes)
    return plan_castellated(domain, wall_cell_m=WALL_CELL_M, levels=levels,
                            wetted_area_by_band_m2=_rows_for(domain), depth_planes=PLANES)


def test_level_zero_reproduces_the_delivered_mesh():
    """THE VALIDATION THAT ALL OF THIS IS THE RIGHT PLATE, and the reason the figures can be trusted
    at all: the ladder plan over the same boxes comes back at the cell count that run delivered,
    exactly, so the domain, the axes, the along pitch and the depth planes are the delivered
    plate's own and not a reconstruction of them."""
    sizing = plan_for_passages(RAW_DOMAIN, FINE, CHANNEL_M, DEPTH_M,
                               along_pitch_m=ALONG_PITCH_M)
    domain = commensurate_domain(RAW_DOMAIN, sizing.axes)
    plan = plan_for_passages(domain, FINE, CHANNEL_M, DEPTH_M, along_pitch_m=ALONG_PITCH_M,
                             depth_planes=PLANES)
    assert plan.total_cells() == DELIVERED_CELLS
    assert CASTELLATED_PLATE_PRICE[0] == DELIVERED_CELLS
    # AND THE WALL CELL THE CASTELLATED TABLE IS BUILT ON IS THE CELL THE LADDER ASKS FOR, to 1e-7
    # relative and not exactly: the along axis's target is the fitted pitch 99.9997236949737 um and
    # `compose` hands `plan_castellated` the LADDER PLAN's own `target_m` for that axis, which
    # comes back 99.9997222428 um - 1.45e-8 relative, four orders below anything that moves a cell
    # count. x and y are exact.
    for got, want in zip(plan.target_m, WALL_CELL_M):
        assert got == pytest.approx(want, rel=1e-7)


@pytest.mark.parametrize("levels", (2, 3, 4, 5))
def test_every_row_of_the_table_is_re_derived(levels):
    """The constant is not a comment: every row comes back out of the arithmetic that made it."""
    assert _priced(levels).total_cells() == CASTELLATED_PLATE_PRICE[levels], (
        f"level {levels} no longer prices at the figure the tree quotes - re-measure through "
        f"geometry.compose on the customer's surface and move the constant, do not edit a comment")


def test_the_table_is_the_only_one_and_the_retired_figures_are_not_in_it():
    """The two tables that used to stand here, pinned as NOT the answer so neither comes back."""
    retired = {292_222_205, 287_774_502, 346_142_764, 458_555_879,
               289_315_189, 345_840_910, 462_301_514, 205_076_034}
    assert not retired & set(CASTELLATED_PLATE_PRICE.values())
    assert set(CASTELLATED_PLATE_PRICE) == {0, 2, 3, 4, 5}


#: The LEVEL-0 commensurate domain. The retired `native.stages` table is reproducible on it, held
#: fixed across every level - which is the derivation this test exists to rule out.
LEVEL_0_DOMAIN = Box("domain", (-0.05958134681, 0.021610178053, -0.006591216661),
                     (0.11066485295861539, 0.05880903452642857, 0.09060851477051443))


def test_holding_the_domain_at_level_zero_prices_a_mesh_this_code_would_refuse():
    """WHY THE RETIRED TABLE IS NOT A SECOND OPINION: it prices meshes the product refuses.

    `plan_castellated`'s background is `wall_cell * 2 ** levels`, which differs by 16x between
    levels 2 and 5, so a domain made commensurate with the LEVEL-0 background is not commensurate
    with any other. `geometry.compose` re-commensurates per level for exactly that reason - its
    first pass exists to produce the axes the domain is then moved onto.

    Hold the domain at level 0 and the old figures come back, and so does the cell nobody asked
    for: at level 3 the plan asks for a 6763.4284 um depth cell and gets 6199.8094, at level 5 it
    asks 27053.7138 and gets 37198.8565. Level 2 is the single row where the level-0 domain happens
    to be commensurate with the level's own background - and it is exactly the row the two old
    tables agreed on, which is why the agreement meant nothing.

    READ OFF `Plan.grid_fit` AND NOT OFF A REFUSAL. `plan.refuse_for_grid_fit` is deleted (it had
    no caller in `src/`); what keeps the product's own path exact is `commensurate_domain`, and the
    last row below is that claim, driven at every level.
    """
    retired = {2: 292_222_205, 3: 287_774_502, 4: 346_142_764, 5: 458_555_879}
    fixed_rows = AREA_ROWS[:-1] + (
        (AREA_ROWS[-1][0], LEVEL_0_DOMAIN.hi[1]) + AREA_ROWS[-1][2:],)
    for levels, old in retired.items():
        held = plan_castellated(LEVEL_0_DOMAIN,
                                wall_cell_m=(7.557093390578391e-06, 0.0008454285560209881,
                                             9.999972375227909e-05),
                                levels=levels, depth_planes=PLANES,
                                wetted_area_by_band_m2=fixed_rows)
        assert held.total_cells() == old, (
            f"level {levels}: the retired figure is no longer reachable even this way, so this "
            f"test no longer explains where it came from")
        missed = [(n, t, g, e) for n, t, g, e in held.grid_fit() if abs(e) > 1e-3]
        if levels == 2:
            assert not missed, "level 2 is the row where the two derivations coincide"
        else:
            assert missed, (
                f"level {levels} was supposed to be a plan whose cell is not the one it asked "
                f"for: {held.grid_fit()}")
        # and the product's own path is EXACT at every level, including those three, because
        # `geometry.compose` commensurates per level - that is what replaces the refusal
        for name, asked, got, err in _priced(levels).grid_fit():
            assert abs(err) < 1e-15, (
                f"level {levels}, axis {name}: {asked!r} -> {got!r} ({err:+.17g}) - exact means "
                f"the integer division count lands on the asked cell, within a float ulp")


def test_the_level_is_a_cost_knob_and_not_a_resolution_knob():
    """The same wall cell and the same count across the passage at every level - which is what makes
    choosing the CHEAPEST level the right choice and not a compromise."""
    for levels in (2, 3, 4, 5):
        p = _priced(levels)
        assert p.cells_across(CHANNEL_M) == pytest.approx(13.0, rel=1e-3), levels
        for got, want in zip(p.wall_cell_m, WALL_CELL_M):
            assert got == pytest.approx(want, rel=1e-9), levels


def test_the_price_is_not_monotonic_in_the_level():
    """Level 3 is cheaper than level 2, which is the whole reason `driver` picks 3: more levels buys
    a coarser background and pays for a thicker shell at a finer cell, and the two cross."""
    cells = CASTELLATED_PLATE_PRICE
    assert cells[3] < cells[2] < cells[4] < cells[5]
    assert min((cells[lv], lv) for lv in (2, 3, 4, 5))[1] == 3


def test_the_peaks_quoted_in_the_tree_are_this_table_in_GB():
    """GB and not GiB: `refuse_for_memory` and the preflight facts both divide by 1e9, and the two
    tables in this tree used to quote different units for the same rows."""
    want = {2: 470.5, 3: 465.8, 4: 556.8, 5: 744.3}
    for lv, gb in want.items():
        assert CASTELLATED_PLATE_PRICE[lv] * PEAK_BYTES_PER_CELL / 1e9 == pytest.approx(gb,
                                                                                        abs=0.05)


def test_level_five_does_not_fit_the_largest_machine_this_route_can_get():
    """Exercised through the refusal itself rather than asserted, because the old table called this
    row ALLOWED at 922.8 GB off a cell count nothing reproduces. At 930.4 GB against m1-ultramem-40's
    928.7 usable it is refused, by 1.7 GB - which `driver`'s table already said and `native`'s
    denied."""
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines.bodyfit.plan import refuse_for_memory

    biggest = max(MM.MACHINES, key=lambda m: MM.usable_gib(m))
    usable = MM.usable_gib(biggest) * (1024.0 ** 3)
    assert refuse_for_memory(_priced(5), usable), (
        f"level 5 needs "
        f"{CASTELLATED_PLATE_PRICE[5] * PEAK_BYTES_PER_CELL * MEMORY_MARGIN / 1e9:.1f} GB against "
        f"{usable / 1e9:.1f} GB usable on {biggest.get('name')}")
    for lv in (2, 3, 4):
        assert not refuse_for_memory(_priced(lv), usable), lv
