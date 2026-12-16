# Responsibility: An axis's target can be the part's OWN feature pitch, the halving rule does not charge a factor of two for asking, and the plan prints the integer division count that decides whether the pitch lands.
# Owns: engines/bodyfit/plan.py's halvings_for_target, BACKGROUND_TOLERANCE, plan_for_passages(along_pitch_m=...) and Plan.lattice.
# Boundaries: the cell SIZE a stack delivers per band is test_the_cell_a_bodyfit_plan_delivers_is_not_the_cell_it_asked_for.py's business, and the COUNT and the cost are test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py's. This file is about which INTEGER the domain divides into and what asking for a different one costs.
"""The mesh's lattice and the part's features had different pitches, and nothing printed the integer.

MEASURED 2026-12-02 on the delivered plate, `bodyfit-plate2-12011917`, 59,058,510 cells:

    the CAD's z-normal coolant walls in the fin band   an exact 100.000 um grid, phase 9.5987 um,
                                                       spread 4.065 nm
    the mesh's z pitch    50.000000 mm (exactly) over 497 divisions = 100.603622 um
    the beat              +0.603622 um per 100 um, which walks half a cell in 8.33 mm of z
    predicted worst face  49.6992 um
    MEASURED worst face   49.698342 um      agreement to 0.9 nanometres

The domain was ALREADY phase-correct: its z lo mod 100.000 um is 9.600000 um, 1.3 nm from the CAD's
measured 9.598745 um offset, and it spans exactly 500 of the CAD's 100.000 um steps. Only the
DIVISION COUNT was wrong, 497 where the part wants 500, and `round(extent / background)` chose it
because the along-axis target was the channel's WIDTH (100.6300 um) and not the part's own pitch.

THREE THINGS WERE MISSING, and this file holds all three.

  1. `plan_for_passages` had no way to say "use the part's own pitch on this axis". The along
     target was `across_passage_m * ALONG_CELLS_PER_WIDTH` with nothing tying it to the part.

  2. Asking cost a FULL HALVING. `ceil(log2(metal_cell_m / target))` with `metal_cell_m` at the
     channel's 100.6300 um charges a target 0.63% finer a whole doubling of the background. Priced
     through this module on the driver's own arguments: halvings_z 0 -> 1, background_z 200.0 um,
     250 z divisions, and the solid outside the fine box at twice the z cell. That is a coarsening
     wearing the 5.5% the total drops by.

  3. Nothing printed an integer. `target_m`, `background_m` and `grid_fit` are all lengths, so 497
     divisions showed up as "-0.03%" and read as rounding noise.

THE PRICE, all three rows through `plan_for_passages` on the driver's `--plate` arguments:

    along target   halvings    background z    z divisions   delivered z          cells
    100.6300 um    4 / 0 / 0   100.6300 um         497       100.603622 um    59,058,510
    100.0000 um    4 / 0 / 0   100.0000 um         500       100.000000 um    59,415,000
    100.0000 um    4 / 0 / 1   200.0000 um         250       200.000000 um    55,803,500   OLD rule

The first row IS the delivered mesh, to the cell. The second is +0.604% and nothing else: the fine
box is 52,192,000 cells in rows two and three alike, so every one of the 3,611,500 cells row three
is lighter is solid outside the fine box getting a 200.0000 um z cell instead of 100.0000 um.

AND THIS FIXES ONE OF TWO POPULATIONS, which is worth writing down so nobody overclaims it. Of the
culled z faces 46.348% are genuinely z-normal CAD walls on the wrong lattice plane and those this
closes; 51.430% are a real staircase of walls running 22.5 to 25.0 degrees off z, mean error
0.1020 x cell_z, max 48.7679 um, and refining z is the only lever on those. The x axis is NOT the
same problem: its 2,114 CAD planes have a UNIFORM phase against the mesh lattice, -0.4996 to
+0.4999, so there is no x commensurability fix to make.

WHY THE NEW NAMES ARE REACHED THROUGH `P.` AND NOT IMPORTED. `halvings_for_target`,
`BACKGROUND_TOLERANCE` and `Plan.lattice` do not exist on the commit this file was written against,
and a module-level import of them makes the whole file fail to COLLECT there - which proves a
keyword is new and not that a behaviour was wrong. Reached as attributes, the file collects on the
old tree and each test fails at its own first assertion. MEASURED on the unchanged tree
(commit 1b709186e, `src/.../plan.py` md5 802d5d295cdc1efa9b1b6f86f0cb61cd), run out of a copy with
`docs/semiconductor/MUTATION_PROOF.md`'s method and its import probe: **11 failed, 1 passed**. The
one that passes is `test_the_default_path_builds_the_delivered_plate_and_nothing_else`, which is a
lock on the delivered mesh and not a catch, so it is meant to pass there.
"""
from __future__ import annotations

import pytest

from meshpipeline.engines.bodyfit import plan as P
from meshpipeline.engines.bodyfit.plan import Box, Refined, plan_for_passages

# --- the driver's own arguments, devtools/semiconductor/bodyfit_engine_three.py --plate ---------
CHIP_TOP = 0.020110178739
BAND_LO = 0.021610178
BAND_HI = 0.023110000
CHANNEL = 100.63e-6
#: The part's own measured z pitch in the fin band: an exact 100.000 um grid, spread 4.065 nm.
PART_PITCH = 100.000e-6
#: The fin field, measured off `fluid.stl` in the fin band - docs/semiconductor/BODY_FITTED_PLAN.md.
X0, X1 = -0.0059275, 0.0517744
Z0, Z1 = 0.0169096, 0.0669096
Y0 = CHIP_TOP - 4 * ((BAND_HI - BAND_LO) / P.DEPTH_CELLS)

DOMAIN = Box("window", (X0, Y0, Z0), (X1, BAND_HI, Z1))
FINE = Box("band", (X0, BAND_LO, Z0), (X1, BAND_HI, Z1))
CHIP = Refined(Box("chip", (X0, Y0, Z0), (X1, CHIP_TOP, Z1)), (0, 2, 0))
PLANES = (CHIP_TOP, BAND_LO)

#: Everything the driver passes, so one row of the price table is one keyword away from the next.
PLATE_KW = {"across_axis": 0, "depth_axis": 1, "metal_cell_m": CHANNEL,
            "depth_planes": PLANES, "extra": (CHIP,)}

#: `Plan.describe()` as it stood on the commit that delivered the 59,058,510-cell mesh, with the
#: `lattice` lines this change adds taken out and the two prose notes left off. FROZEN: the whole
#: point of the default path is that it still builds the mesh that was delivered, so a change to
#: any of these numbers is a change to a shipped deliverable and has to be deliberate.
DELIVERED_DESCRIBE = [
    'domain      57.702 x 3.428 x 50.000 mm',
    'background  123.82 x 107.14 x 100.60 um  (466 x 33 x 497 = 7,642,866 cells)',
    'cell        7.7390 x 107.1357 x 100.6036 um DELIVERED  (halvings 4 / 0 / 0)',
    '            asked for 7.7408 x 107.1301 x 100.6300 um, off by -0.02% / +0.01% / -0.03%',
    'fine box    band         57.70 x 1.50 x 50.00 mm  (466 x 14 x 497 coarse -> 51,878,848 cells)',
    'extra box   chip         57.70 x 0.43 x 50.00 mm  (466 x 4 x 497 coarse, halvings 0 / 2 / 0)',
    'block stack 3 band(s) on 2 named plane(s), 466 x 33 x 497 rows  (the uniform arithmetic '
    'prices 58,826,908 cells, 0.4% low)',
    '             19.681658 ..  20.110179 mm   428.521 um in   4 row(s) of  107.130 um ->    '
    '4 cell(s) of  107.130 um',
    '             20.110179 ..  21.610178 mm  1499.999 um in  15 row(s) of  100.000 um ->   '
    '15 cell(s) of  100.000 um',
    '             21.610178 ..  23.110000 mm  1499.822 um in  14 row(s) of  107.130 um ->   '
    '14 cell(s) of  107.130 um  FINE',
    'total       59,058,510 cells, peak 95.1 GB at 1610 B/cell',
]


def _plate(**kw):
    return plan_for_passages(DOMAIN, FINE, CHANNEL, BAND_HI - BAND_LO, **PLATE_KW, **kw)


def _lattice_lines(plan):
    return [ln for ln in plan.describe() if ln.startswith("lattice")]


# ----------------------------------------------- the default path is the mesh that was delivered -
def test_the_default_path_builds_the_delivered_plate_and_nothing_else():
    """No caller that does not ask for a pitch sees any of this.

    The driver's own arguments, which produced `bodyfit-plate2-12011917`: 59,058,510 cells,
    halvings 4 / 0 / 0, 466 x 33 x 497. Every number here is the delivered mesh's, and this test
    is a lock rather than a catch - it passes on the unchanged tree, by design.
    """
    p = _plate()
    assert tuple(a.halvings for a in p.axes) == (4, 0, 0)
    assert p.stack_divisions() == (466, 33, 497)
    assert p.total_cells() == 59_058_510, "the cell count of the delivered plate"
    assert p.target_m[2] == CHANNEL, "the along target is still the channel's width by default"
    assert len(p.notes) == 2, "no note is added when no pitch is asked for"
    got = [ln for ln in p.describe() if not ln.startswith("lattice") and ln not in p.notes]
    assert got == DELIVERED_DESCRIBE


def test_asking_for_the_parts_pitch_costs_the_z_divisions_and_nothing_else():
    """+0.604%, from 497 z divisions to 500. The whole price of the fix, priced here."""
    today, fixed = _plate(), _plate(along_pitch_m=PART_PITCH)
    assert today.total_cells() == 59_058_510
    assert fixed.total_cells() == 59_415_000
    assert fixed.total_cells() / today.total_cells() - 1.0 == pytest.approx(0.00604, abs=1e-5)
    assert today.stack_divisions()[:2] == fixed.stack_divisions()[:2], "x and y do not move"
    assert (today.stack_divisions()[2], fixed.stack_divisions()[2]) == (497, 500)
    assert tuple(a.halvings for a in fixed.axes) == (4, 0, 0), "and no axis gains a halving"


# ------------------------------------------------------------------------- the halving cliff ----
def test_a_target_a_hair_finer_than_the_metal_cell_does_not_buy_a_halving():
    """0.63% finer must not cost a factor of two on the background.

    STATED THROUGH THE ACROSS AXIS FIRST, which needs no new keyword: the across target is
    `across_passage_m / cells_across`, and 1,300.0 um over 13 is exactly the part's 100.000 um
    pitch against a 100.6300 um `metal_cell_m`. So the cliff is reachable through the oldest
    arguments this function has, and this assertion is about the RULE rather than about a keyword
    being new. It fails on the unchanged tree with `halvings == 1`.
    """
    p = plan_for_passages(DOMAIN, FINE, 13 * PART_PITCH, BAND_HI - BAND_LO,
                          across_axis=0, depth_axis=1, metal_cell_m=CHANNEL)
    assert p.target_m[0] == pytest.approx(PART_PITCH, rel=1e-12)
    assert p.axes[0].halvings == 0, (
        f"a target 0.63% finer than the metal cell bought a whole halving: background "
        f"{p.axes[0].background_m * 1e6:.4f} um against the {PART_PITCH * 1e6:.4f} um asked")
    assert p.axes[0].background_m == pytest.approx(PART_PITCH, rel=1e-12)
    assert P.halvings_for_target(PART_PITCH, CHANNEL) == 0


def test_a_target_a_whole_factor_of_two_finer_does_buy_a_halving():
    """The band must not eat a halving that is really needed. `ceil` is still the rule.

    The first assertion is the old-API form, so it holds on the unchanged tree too: this is a
    guard against the fix going too far, not a catch.
    """
    half = plan_for_passages(DOMAIN, FINE, 13 * CHANNEL / 2, BAND_HI - BAND_LO,
                             across_axis=0, depth_axis=1, metal_cell_m=CHANNEL)
    assert half.axes[0].halvings == 1
    assert P.halvings_for_target(CHANNEL / 2, CHANNEL) == 1
    assert P.halvings_for_target(CHANNEL / 4, CHANNEL) == 2
    # the plate's own across axis: 13x finer than the channel is four halvings, and four is the
    # number the delivered mesh has.
    assert P.halvings_for_target(CHANNEL / 13, CHANNEL) == 4
    # and a target exactly ON the metal's scale, or coarser than it, needs none.
    assert P.halvings_for_target(CHANNEL, CHANNEL) == 0
    assert P.halvings_for_target(2 * CHANNEL, CHANNEL) == 0


def test_the_band_only_ever_drops_a_halving_a_bare_ceil_would_have_charged():
    """The rule is a one-sided change, which is why no plan in this tree moves.

    Swept over 4,000 targets from 0.4 um to 1,600 um against the 400 um metal cell: the tolerance
    rule equals a bare `ceil` everywhere except inside the band, and inside it is exactly one
    halving lighter. Never two, and never heavier.
    """
    metal = P.METAL_CELL_M
    for k in range(1, 4001):
        t = metal * k / 1000.0
        bare = P.halvings_for_target(t, metal, tolerance=0.0)
        band = P.halvings_for_target(t, metal)
        inside = bare > 0 and t * 2 ** (bare - 1) >= metal * (1.0 - P.BACKGROUND_TOLERANCE)
        assert band == bare - (1 if inside else 0), f"target {t * 1e6:.4f} um"
    # and the band does fire inside that sweep, or the loop above asserted nothing
    assert P.halvings_for_target(metal * 0.99, metal) == 0
    assert P.halvings_for_target(metal * 0.99, metal, tolerance=0.0) == 1


def test_a_tolerance_as_wide_as_a_halving_is_refused():
    """A band at or above 0.5 suppresses halvings that are needed, so it is not a setting."""
    for bad in (0.5, 0.9, 1.0, -0.01, float("nan")):
        with pytest.raises(ValueError, match=r"0\.0 \.\. 0\.5"):
            P.halvings_for_target(PART_PITCH, CHANNEL, tolerance=bad)


# ------------------------------------------------- the integer, printed before anything is meshed
def test_the_plan_prints_the_division_count_beside_the_pitch_it_delivers():
    """497 and 100.603622 um on one line, which is the whole defect made visible."""
    p = _plate()
    lines = _lattice_lines(p)
    assert len(lines) == 3, (
        "the plan reports no integer division count at all, so 497 against 500 is invisible in "
        f"its own output: {p.describe()}")
    zline = next(ln for ln in lines if ln.startswith("lattice     z"))
    assert "497" in zline, zline
    assert "100.603622" in zline, zline
    assert "100.630000 um asked" in zline, zline
    xline = next(ln for ln in lines if ln.startswith("lattice     x"))
    assert "466" in xline and "123.823820" in xline, xline

    z = p.lattice()[2]
    assert (z["name"], z["divisions"]) == ("z", 497)
    assert z["pitch_m"] * 1e6 == pytest.approx(100.603622, abs=1e-6)
    assert z["asked_m"] == CHANNEL


def test_a_banded_depth_axis_does_not_quote_a_uniform_pitch_it_does_not_have():
    """There is no single delivered pitch on a block stack, so none is printed.

    Measured on this plate: the depth axis takes 33 rows where `divisions()` says 32, and the
    three bands come out 107.130 / 100.000 / 107.130 um - none of which is the 107.1357 um
    `delivered_background_m` divides to. Quoting that figure beside the band table would be a
    second source of truth for one mesh.
    """
    p = _plate()
    assert p.divisions()[1] == 32, "which is NOT what the stack builds"
    line = next((ln for ln in _lattice_lines(p) if ln.startswith("lattice     y")), "")
    assert "33 row(s) over 3 band(s)" in line, line
    assert "107.1357" not in line, line

    y = p.lattice()[1]
    assert y["banded"] is True
    assert y["pitch_m"] is None and y["error"] is None and y["cell_m"] is None
    assert y["divisions"] == 33 == sum(b["rows"] for b in p.bands())

    # with no planes there is no stack, so the depth axis reports its pitch like any other
    bare = plan_for_passages(DOMAIN, FINE, CHANNEL, BAND_HI - BAND_LO,
                             across_axis=0, depth_axis=1, metal_cell_m=CHANNEL)
    assert bare.lattice()[1]["banded"] is False
    assert bare.lattice()[1]["pitch_m"] == pytest.approx(
        bare.delivered_background_m[1], rel=1e-15)


def test_every_lattice_division_count_is_the_one_the_stack_builds():
    """`lattice` reads `stack_divisions`, so the plan cannot print two counts for one mesh."""
    p = _plate()
    printed = _lattice_lines(p)
    assert len(printed) == 3, p.describe()
    assert "466" in printed[0] and "33" in printed[1] and "497" in printed[2], printed
    stack_line = next(ln for ln in p.describe() if ln.startswith("block stack"))
    assert "466 x 33 x 497 rows" in stack_line, stack_line
    assert tuple(ax["divisions"] for ax in p.lattice()) == p.stack_divisions()


# -------------------------------------------- a pitch the domain divides onto lands exactly ------
def test_an_along_pitch_the_domain_divides_onto_is_delivered_exactly():
    """The domain was already phase-correct and spans exactly 500 of the part's 100.000 um steps.

    So this is not an approximation that got closer: 50.000000 mm over 500 is 100.000000 um, and
    the delivered pitch equals the asked pitch to the last bit.
    """
    assert DOMAIN.extent()[2] == pytest.approx(0.050, rel=1e-15), "50.000000 mm of z"
    p = _plate(along_pitch_m=PART_PITCH)
    z = p.lattice()[2]
    assert z["divisions"] == 500
    assert z["pitch_m"] == pytest.approx(PART_PITCH, rel=1e-12)
    assert z["error"] == pytest.approx(0.0, abs=1e-12)
    assert p.delivered_m[2] == pytest.approx(PART_PITCH, rel=1e-12)
    assert "100.000000 um DELIVERED" in next(
        ln for ln in _lattice_lines(p) if ln.startswith("lattice     z"))
    assert p.grid_fit()[2][3] == pytest.approx(0.0, abs=1e-12), (
        "and the error `Plan.grid_fit` reports on z is zero, which is the whole claim")


def test_the_along_pitch_is_the_target_on_the_along_axis_and_only_there():
    """The keyword names the axis a passage is swept ALONG, not whichever axis is third by luck."""
    p = _plate(along_pitch_m=PART_PITCH)
    assert p.target_m[2] == PART_PITCH
    assert p.target_m[0] == pytest.approx(CHANNEL / P.TARGET_CELLS_ACROSS, rel=1e-15)
    assert p.target_m[1] == pytest.approx((BAND_HI - BAND_LO) / P.DEPTH_CELLS, rel=1e-15)
    # along_axis follows across/depth: with depth on z, the along axis is y.
    q = plan_for_passages(DOMAIN, FINE, CHANNEL, DOMAIN.extent()[2],
                          across_axis=0, depth_axis=2, metal_cell_m=CHANNEL,
                          along_pitch_m=PART_PITCH)
    assert q.target_m[1] == PART_PITCH
    assert q.target_m[2] != PART_PITCH

    note = next((n for n in p.notes if "along axis" in n), "")
    assert "the along axis is z at 100.0000 um asked" in note, note
    assert "100.6300 um passage width" in note, note


def test_an_along_pitch_that_is_not_a_length_is_refused():
    """A sentence from here, not a traceback out of `log2`. `Axis`'s own guard is unreachable."""
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="along_pitch_m must be a positive finite length"):
            _plate(along_pitch_m=bad)
