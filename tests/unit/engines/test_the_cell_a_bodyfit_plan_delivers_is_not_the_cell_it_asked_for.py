# Responsibility: A bodyfit plan reports the cell blockMesh will build, refuses a box it cannot price, and gives every refined material its own ladder.
# Owns: engines/bodyfit/plan.py's delivered cell, its exact fine-box count, its input validation and its extra boxes.
# Boundaries: arithmetic only. The dict text is dicts.py's tests' business and the stage order is native.py's.
"""The plan published a cell the mesh does not have, and five smaller ways the same thing happened.

THE HEADLINE. `blockMesh` takes an INTEGER division count per axis and divides the DOMAIN by it, so
the cell it builds is `extent / divisions / 2 ** halvings` and not the target the plan chose. On the
probe window every engine mesh on disk delivers 8.3858 um where the plan asked for 7.7408 - which is
12.0000 cells across a 100.63 um channel and not the 13.00 that was published. OpenFOAM's own edge
statistics said so in the log all along: `minLen:1.6771625e-05`, half of which is 8.3858.

And 13 was never reachable on that window. The probe sizes its background off the channel itself
(`metal_cell_m=CHANNEL`), which is four halvings and a 123.8523 um background, and four pitches of
805.038 um is **6.49995 background cells** - so the count rounds DOWN to 6 and the cell comes out
COARSER than asked, at 805.038 / 6 / 16 = 8.3858125 um. Half a part in ten thousand of window width
decided 12 against 13.

THE FIVE OTHERS, each measured on the module as it stood:

  - `cells_across` divided by `min(target_m)` over all three axes, so a plan whose smallest cell
    belonged to the DEPTH axis reported the depth axis's count and cleared the floor at 6.6 across.
  - `fine_box_divisions` rounded `extent / background`, which over-counted the real plate by 27.8%:
    52,950,580 cells published as 67,665,412. `boxToCell` takes a cell when its CENTRE is inside, so
    a 3.5-cell span gives 3 and not 4.
  - the headline sat on a floating-point tie, so the same band depth written as a literal changed
    the answer.
  - no box was checked for ordering or containment: a fine box OUTSIDE the domain priced its full
    refined cell count, and a zero-extent domain divided to one cell per axis and passed every
    refusal in the module.
  - `Axis`'s own "target cell must be positive" guard was unreachable through `plan_for_passages`,
    which raised `ZeroDivisionError` or `math domain error` from inside the arithmetic first.
"""
from __future__ import annotations

import math

import pytest

from meshpipeline.engines.bodyfit import native
from meshpipeline.engines.bodyfit.plan import (
    DEPTH_CELLS,
    FLOOR_CELLS_ACROSS,
    TARGET_CELLS_ACROSS,
    Axis,
    Box,
    Plan,
    Refined,
    commensurate_domain,
    plan_for_passages,
)

CHANNEL = 100.63e-6
BAND = 1.500e-3
WINDOW = 805.038e-6                 # four channel pitches, the probe window every number came from


def _window_plan():
    """The probe window, exactly as `devtools/semiconductor/bodyfit_engine_three.py` builds it -
    `metal_cell_m=CHANNEL`, so four halvings and a 123.8523 um background."""
    lo = (0.036094, 0.0216102, 0.052097)
    hi = (lo[0] + WINDOW, lo[1] + BAND, lo[2] + WINDOW)
    dom = Box("window", lo, hi)
    return plan_for_passages(dom, Box("fine", lo, hi), CHANNEL, BAND, metal_cell_m=CHANNEL)


def _plate_plan():
    dom = Box("plate", (0.0, 0.0201102, 0.0), (0.1775, 0.0619462, 0.101))
    fine = Box("fine", (0.0361, 0.0216102, 0.0286), (0.0938, 0.0231102, 0.0786))
    return plan_for_passages(dom, fine, CHANNEL, BAND)


# ------------------------------------------------------ the delivered cell, which is the headline
def test_the_probe_window_delivers_twelve_cells_across_and_not_the_thirteen_published():
    p = _window_plan()
    asked = p.target_m[p.across_axis]
    got = p.delivered_m[p.across_axis]
    assert math.isclose(asked, CHANNEL / TARGET_CELLS_ACROSS, rel_tol=1e-12)
    assert p.axes[0].halvings == 4 and math.isclose(p.background_m[0] * 1e6, 123.8523, rel_tol=1e-6)
    assert p.divisions()[0] == 6, "805.038 / 123.8523 is 6.49998, which rounds DOWN to 6"
    assert math.isclose(got, WINDOW / 6 / 16, rel_tol=1e-12)
    assert math.isclose(got * 1e6, 8.3858125, rel_tol=1e-9), (
        "OpenFOAM's own edge statistics on this mesh read minLen:1.6771625e-05, half of which is "
        "8.3858 um - the mesh said so in the log all along")
    assert math.isclose(p.cells_across(CHANNEL), 12.00003, rel_tol=1e-6), (
        "12.00 across, which is what every engine mesh on disk delivers, not 13.00")


def test_half_a_part_in_ten_thousand_of_window_width_decided_twelve_against_thirteen():
    """The division count is an integer, so the whole 13-against-12 question turned on which side
    of 6.5 the window fell. It fell 0.00005 below, by 5 nanometres of window width."""
    p = _window_plan()
    exact = WINDOW / p.background_m[0]
    assert 6.4999 < exact < 6.5, f"{exact!r} sits just under the half, so round() goes to 6"
    assert p.divisions()[0] == 6
    # rounding the divisions DOWN makes the cell COARSER, which is why the count fell short
    assert p.delivered_m[0] > p.target_m[0]
    # and one more background cell of window would have given 13
    wider = plan_for_passages(
        Box("w2", p.domain.lo, tuple(p.domain.lo[i] + (WINDOW * 7 / 6.49995 if i != 1
                                                       else BAND) for i in range(3))),
        Box("f2", p.domain.lo, tuple(p.domain.lo[i] + (WINDOW * 7 / 6.49995 if i != 1
                                                       else BAND) for i in range(3))),
        CHANNEL, BAND, metal_cell_m=CHANNEL)
    assert wider.divisions()[0] == 7
    assert wider.cells_across(CHANNEL) == pytest.approx(13.0, abs=0.01)


def test_the_plate_delivers_very_nearly_what_it_asked_for_because_the_domain_is_large():
    """The error is pure integer rounding, so it falls as the domain grows: 0.08% on the plate
    against 19% on the window. The headline is window-sized and the plate is not."""
    p = _plate_plan()
    _, _, _, err = p.grid_fit()[p.across_axis]
    assert abs(err) < 0.001, f"{err:+.5f} on a 177.5 mm domain"
    assert math.isclose(p.cells_across(CHANNEL), 12.9895, rel_tol=1e-4)
    assert FLOOR_CELLS_ACROSS <= p.cells_across(CHANNEL) <= 15


def test_the_plan_quotes_the_error_and_the_commensurate_domain_removes_it():
    """WHAT REPLACES `refuse_for_grid_fit` HERE, which had no caller in `src/` and is deleted (the
    product's own path cannot reach the state - see
    `test_the_grid_the_product_builds_is_the_grid_it_asked_for.py`, which drives `compose`).

    The arithmetic it judged is still read, and it is `Plan.grid_fit`: the as-declared plate is
    0.39% out on y and 0.08% on x, and 0.99% on one axis was measured costing 13.45 um on that
    axis's own walls. Moving the domain onto a whole number of background cells takes every axis to
    zero, which is the only reason nothing in `src/` has to refuse this.
    """
    plate = _plate_plan()
    errs = {name: err for name, _asked, _got, err in plate.grid_fit()}
    assert errs["y"] == pytest.approx(-0.0039, abs=1e-4)
    assert errs["x"] == pytest.approx(0.0008, abs=1e-4)
    moved = plan_for_passages(commensurate_domain(plate.domain, plate.axes), plate.fine,
                              CHANNEL, BAND)
    for name, asked, got, err in moved.grid_fit():
        assert abs(err) <= 2.3e-16, f"axis {name}: {asked!r} -> {got!r} ({err:+.17g})"
    # and the window the headline came off is 8.33% COARSE on its across axis, which is the
    # 12.00-against-13.00 this whole file is about
    assert _window_plan().grid_fit()[0][3] == pytest.approx(0.0833, abs=1e-4)


def test_the_across_count_reads_the_across_axis_and_not_the_smallest_cell_anywhere():
    """A plan whose DEPTH cell is the smallest of the three used to report the depth axis's count,
    because `cells_across` divided by `min(target_m)`. That let a plan resolving its passage at 6.6
    across clear a floor of 12."""
    dom = Box("d", (0.0, 0.0, 0.0), (0.02, 0.02, 0.02))
    # depth 1.5 mm over 300 cells is a 5 um depth cell, finer than the 100.63/13 = 7.74 across cell
    p = plan_for_passages(dom, Box("f", (0.0, 0.0, 0.0), (0.01, 0.01, 0.01)),
                          CHANNEL, BAND, depth_cells=300)
    assert min(p.target_m) == p.target_m[p.depth_axis], "the fixture needs the depth cell smallest"
    assert p.target_m[p.across_axis] > min(p.target_m)
    got = p.cells_across(CHANNEL)
    off_the_wrong_axis = CHANNEL / p.delivered_m[p.depth_axis]
    assert got < off_the_wrong_axis
    assert math.isclose(got, CHANNEL / p.delivered_m[p.across_axis], rel_tol=1e-12)


# ------------------------------------------------- the exact fine-box count, which was 27.8% high
def test_the_fine_box_spans_the_cells_whose_centres_are_in_it_and_not_a_rounded_extent():
    """`boxToCell` selects a cell when its CENTRE is inside the box. A span of 3.5 background cells
    offers 3 centres and rounds to 4, which is where a 27.8% over-count came from."""
    # A 10 x 10 x 10 domain on a 1.0 background, built straight so the arithmetic is visible:
    # centres sit at 0.5, 1.5, ... 9.5 on every axis.
    dom = Box("d", (0.0, 0.0, 0.0), (10.0, 10.0, 10.0))
    one = (Axis("x", 1.0, 0), Axis("y", 1.0, 0), Axis("z", 1.0, 0))
    # A box 3.5 cells wide, OFFSET so its first centre is inside and its last is not:
    # 0.6 .. 4.1 holds 1.5, 2.5 and 3.5. The rounded form answered 4 for the same box.
    p = Plan(domain=dom, axes=one, fine=Box("f", (0.6, 0.6, 0.6), (4.1, 4.1, 4.1)))
    assert p.divisions() == (10, 10, 10)
    assert p.fine_box_divisions() == (3, 3, 3), (
        "1.5, 2.5 and 3.5 are inside 0.6 .. 4.1; 0.5 and 4.5 are not")
    assert round(3.5 / 1.0) == 4, "which is what the rounded form answered"
    # AND THE OFFSET IS THE WHOLE POINT. The same width starting ON a grid line holds FOUR
    # centres, because the last lands exactly on the box face and OpenFOAM counts that in.
    # So the rounded form's error was not a constant: it depended on the box's phase.
    on_grid = Plan(domain=dom, axes=one, fine=Box("f", (0.0, 0.0, 0.0), (3.5, 3.5, 3.5)))
    assert on_grid.fine_box_divisions() == (4, 4, 4)
    # the inclusive boundary: a box reaching 4.5 picks the centre that lands exactly on it
    p2 = Plan(domain=dom, axes=one, fine=Box("f", (0.0, 0.0, 0.0), (4.5, 4.5, 4.5)))
    assert p2.fine_box_divisions() == (5, 5, 5), (
        "OpenFOAM's boundBox::contains is inclusive, so a centre exactly on the bound is IN")


def test_a_uniform_background_over_the_plate_prices_at_fifty_three_million_and_not_sixty_eight():
    """The UNIFORM arithmetic, which is this function's subject and NOT the plate's cell count.

    67,665,412 was the rounded form's answer and it is 27.8% above the uniform mesh it describes.
    The plate itself is meshed as a BLOCK STACK and comes to 67,845,128 - a different number from
    both, for a different reason, priced by `Plan.stack_cells` and proved in
    tests/unit/engines/test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py. Keep the two
    apart: this one is about `_centres_in` and that one is about the bands' rows.
    """
    p = _plate_plan()
    assert p.depth_planes == (), "no planes named, so this is the uniform background"
    assert p.divisions() == (358, 98, 251)
    assert p.background_cells() == 8_806_084
    assert p.total_cells() == p.uniform_cells() == 52_950_580
    assert p.peak_bytes() / 1e9 == pytest.approx(85.2, abs=0.2)


def test_the_headline_does_not_move_when_the_band_depth_is_written_as_a_literal():
    """The rounded form sat on a floating-point tie, so the same geometry written two ways gave two
    different cell counts. The centre count is an integer range and cannot."""
    a = _plate_plan()
    lo = (0.0361, 0.0216102, 0.0286)
    b = plan_for_passages(a.domain, Box("fine", lo, (0.0938, lo[1] + 0.0015, 0.0786)),
                          CHANNEL, 0.0015)
    assert a.total_cells() == b.total_cells()


# --------------------------------------------------------------- the boxes nobody was checking
def test_an_inverted_or_empty_box_is_refused_at_construction():
    with pytest.raises(ValueError, match="empty or inverted"):
        Box("bad", (1.0, 0.0, 0.0), (0.0, 1.0, 1.0))
    with pytest.raises(ValueError, match="empty or inverted"):
        Box("flat", (0.0, 0.0, 0.0), (1.0, 0.0, 1.0))
    with pytest.raises(ValueError, match="not finite"):
        Box("nan", (0.0, 0.0, 0.0), (float("nan"), 1.0, 1.0))


def test_a_fine_box_outside_the_domain_is_refused_rather_than_priced():
    """It used to price its full refined cell count: `boxToCell` selects nothing outside the mesh,
    so the plan was refusing or admitting runs on cells that cannot exist."""
    dom = Box("d", (0.0, 0.0, 0.0), (1e-3, 1e-3, 1e-3))
    outside = Box("f", (1.0, 1.0, 1.0), (1.001, 1.001, 1.001))
    with pytest.raises(ValueError, match="is not inside the domain"):
        plan_for_passages(dom, outside, CHANNEL, BAND)


def test_a_plan_with_a_zero_or_negative_input_says_so_instead_of_raising_from_arithmetic():
    dom = Box("d", (0.0, 0.0, 0.0), (1e-3, 1e-3, 1e-3))
    fine = Box("f", (0.0, 0.0, 0.0), (1e-3, 1e-3, 1e-3))
    with pytest.raises(ValueError, match="across_passage_m must be a positive finite length"):
        plan_for_passages(dom, fine, 0.0, BAND)
    with pytest.raises(ValueError, match="depth_m must be a positive finite length"):
        plan_for_passages(dom, fine, CHANNEL, -1.0)
    with pytest.raises(ValueError, match="depth_cells must be at least 1"):
        plan_for_passages(dom, fine, CHANNEL, BAND, depth_cells=0)


# ----------------------------------------------- the second material, which used to get one cell
def test_a_second_material_gets_its_own_ladder_and_not_the_background_cell():
    """A plan carried exactly ONE fine box, so on the three-region deliverable the chip got no
    refinement at all. Built end to end, every stage exited 0, the split reported 3 regions, and
    the chip region was ONE CELL - six faces, no internal faces - with the only trace anywhere
    being `cellSet chipCells now size 1` in a log nothing reads."""
    dom = Box("d", (0.0, 0.0, 0.0), (0.02, 0.02, 0.02))
    fine = Box("fine", (0.0, 0.01, 0.0), (0.01, 0.02, 0.01))
    chip = Box("chip", (0.0, 0.0, 0.0), (0.01, 0.004, 0.01))
    bare = plan_for_passages(dom, fine, CHANNEL, BAND)
    withchip = plan_for_passages(dom, fine, CHANNEL, BAND,
                                 extra=(Refined(chip, (0, 2, 0)),))
    assert withchip.total_cells() > bare.total_cells()
    # two y halvings over the chip is four times the cells its coarse box held
    coarse = withchip._centres_in(chip)
    assert withchip.extra_cells() == coarse[0] * coarse[1] * coarse[2] * 3
    assert "extra box" in "\n".join(withchip.describe())


def test_the_chain_emits_a_refinement_ladder_for_every_refined_box():
    dom = Box("d", (0.0, 0.0, 0.0), (0.02, 0.02, 0.02))
    fine = Box("fine", (0.0, 0.01, 0.0), (0.01, 0.02, 0.01))
    chip = Box("chip", (0.0, 0.0, 0.0), (0.01, 0.004, 0.01))
    p = plan_for_passages(dom, fine, CHANNEL, BAND, extra=(Refined(chip, (0, 2, 0)),))
    st = native.stages(p, solid_zone="metal", inside_solid=(0.019, 0.019, 0.019),
                       zoned=(("coolant.stl", "fluid"), ("chip.stl", "chip")))
    refines = [s for s in st if s.name.startswith("refine")]
    assert sum("refineMeshDict.chip." in s.dict_name for s in refines) == 2, (
        "the chip's two y halvings each need their own refineMesh pass")
    assert any("refineMeshDict.fine." in s.dict_name for s in refines)
    # and each pass rebuilds its OWN cellSet, because refineMesh renumbers the cells it splits
    sets = [s for s in st if s.name.startswith("topoSet") and s.dict_name.startswith("topoSetDict.")]
    assert any(s.dict_name == "topoSetDict.chip" for s in sets)
    assert len([s for s in sets if s.dict_name != "topoSetDict.zones"]) == len(refines)


# ------------------------------------------- the width bias, which belongs to the window not the route
def test_the_two_width_populations_at_five_times_the_window_are_twelve_and_thirteen_of_one_cell():
    """The published explanation was that the part's own pitch varies +-1% and the grid phase
    drifts a whole cell over forty pitches. It does not survive the arithmetic: both measured
    populations are exact whole multiples of the 5x window's own delivered cell."""
    lo = (0.036094, 0.0216102, 0.052097)
    wide = 5 * WINDOW
    dom = Box("w5", lo, (lo[0] + wide, lo[1] + BAND, lo[2] + wide))
    p = plan_for_passages(dom, Box("f5", dom.lo, dom.hi), CHANNEL, BAND, metal_cell_m=CHANNEL)
    assert p.divisions()[0] == 32, "4,025.19 / 123.8523 is 32.49992, which rounds DOWN to 32"
    cell = p.delivered_m[p.across_axis]
    assert cell * 1e6 == pytest.approx(7.861699, rel=1e-6)

    byn = {k: (w, b) for k, w, b in p.width_quantisation(CHANNEL)}
    # the measured mesh: 78.9% at 102.20 um and 21.1% at 94.34
    assert byn[13][0] * 1e6 == pytest.approx(102.20, abs=0.01)
    assert byn[12][0] * 1e6 == pytest.approx(94.34, abs=0.01)
    assert byn[13][1] == pytest.approx(0.01562, abs=1e-5), "the published +1.56% median bias"
    # and the gap between them IS one delivered cell, which is the measured 7.86 um
    assert (byn[13][0] - byn[12][0]) * 1e6 == pytest.approx(7.86, abs=0.01)


def test_the_four_pitch_window_lands_twelve_cells_exactly_on_the_channel():
    """Which is why its width CV was measured at exactly 0.00%: there is nothing for it to vary
    between. 12 x 8.385813 is 100.630 um and the channel is 100.63."""
    p = _window_plan()
    byn = {k: (w, b) for k, w, b in p.width_quantisation(CHANNEL)}
    assert abs(byn[12][1]) < 1e-5
    assert abs(byn[13][1]) > 0.08, "the next whole number is 8.3% away, so no channel reaches it"


def test_the_plate_is_not_the_probe_and_its_bias_is_a_twentieth_of_the_published_one():
    """The +1.56% belongs to a 4 mm probe window, not to the plate. 177.5 mm over 358 divisions
    gives 7.74693 um, so 13 cells is 100.710 um against a 100.63 um channel. ARITHMETIC, not a
    measured mesh: the plate has not been built on this route."""
    p = _plate_plan()
    byn = {k: (w, b) for k, w, b in p.width_quantisation(CHANNEL)}
    assert byn[13][1] == pytest.approx(0.0008, abs=0.0002)
    assert abs(byn[12][1]) > 0.07, (
        "and the next option is 7.6% away, which no channel on this part reaches, so the plate "
        "should come out unimodal where the probe came out bimodal")


# ------------------------------------- the domain moved onto its own grid, which is the whole lever
def test_padding_the_domain_onto_its_background_makes_every_cell_exact():
    """`blockMesh` divides the domain by an integer count, so the cell is only the cell that was
    asked for when the extent is a whole multiple of the background. Measured on four windows of
    the real part: commensurate gives a median channel width on the channel to five decimals, and
    each axis's walls back at the snap's own residual - 0.75 um and 0.63 um, against 2.02 and 13.45
    when those axes were 1.56% and 0.99% out."""
    p = _plate_plan()
    assert any(abs(e) > 1e-4 for _, _, _, e in p.grid_fit())
    p2 = plan_for_passages(commensurate_domain(p.domain, p.axes), p.fine, CHANNEL, BAND)
    for name, asked, got, err in p2.grid_fit():
        assert err == pytest.approx(0.0, abs=1e-12), f"{name} is {err:+.3e} out"
        assert got == pytest.approx(asked, rel=1e-12)
    assert p2.cells_across(CHANNEL) == pytest.approx(TARGET_CELLS_ACROSS, rel=1e-9)
    # and 13 whole cells then land exactly on the channel
    byn = {k: b for k, _, b in p2.width_quantisation(CHANNEL)}
    assert byn[13] == pytest.approx(0.0, abs=1e-12)


def test_the_padding_only_ever_grows_the_domain_and_by_less_than_one_background_cell():
    """Shrinking would clip the part. Growing adds up to one background cell of material that is
    not there, on an outer face: 351.9 um in x and 32.5 um in z on the real plate, which is 0.2%
    and 0.03% of each dimension."""
    p = _plate_plan()
    d2 = commensurate_domain(p.domain, p.axes)
    assert d2.lo == p.domain.lo, "the low face carries the measured planes and must not move"
    for i in range(3):
        grew = d2.hi[i] - p.domain.hi[i]
        assert grew >= 0.0, f"axis {i} shrank, which would clip the part"
        assert grew < p.axes[i].background_m, f"axis {i} grew by more than one background cell"
    assert (d2.hi[0] - p.domain.hi[0]) * 1e6 == pytest.approx(351.9, abs=0.5)
    assert (d2.hi[2] - p.domain.hi[2]) * 1e6 == pytest.approx(32.5, abs=0.5)


def test_padding_an_already_commensurate_domain_changes_nothing():
    lo = (0.0, 0.0, 0.0)
    dom = Box("d", lo, (0.01, 0.01, 0.01))
    one = (Axis("x", 1e-4, 0), Axis("y", 1e-4, 0), Axis("z", 1e-4, 0))
    p = Plan(domain=dom, axes=one, fine=Box("f", lo, (0.005, 0.005, 0.005)))
    assert commensurate_domain(p.domain, p.axes).hi == pytest.approx(dom.hi)


# ------------------------------- the block stack, whose depth cell is not the one the plan reports
#: The measured planes a plate stack lands on - the chip interface, the coolant floor, its ceiling.
CHIP_TOP = 0.020130178
BAND_LO = 0.021610178
BAND_HI = 0.023110178


def _stacked_plate():
    dom = Box("plate", (0.0, 0.0201102, 0.0), (0.1775, 0.0619462, 0.101))
    fine = Box("fine", (0.0361, BAND_LO, 0.0286), (0.0938, BAND_HI, 0.0786))
    return plan_for_passages(dom, fine, CHANNEL, BAND)


def test_a_block_stack_gives_the_fin_band_sixteen_cells_where_the_plan_reports_fourteen():
    """Same class of error as the headline one, one axis over. `block_mesh(depth_planes=...)` has to
    give each band a WHOLE number of rows, so the depth cell is per band and `delivered_m` - the
    uniform-background figure - stops being a cell any band has."""
    p = _stacked_plate()
    bands = p.bands((CHIP_TOP, BAND_LO, BAND_HI))
    assert len(bands) == 4
    fine = [b for b in bands if b["in_fine"]]
    assert len(fine) == 1
    assert fine[0]["rows"] == 4
    assert fine[0]["cells"] == 16, "four rows at two halvings is sixteen cells, not fourteen"
    assert fine[0]["cell_m"] * 1e6 == pytest.approx(93.750, abs=0.001)
    # and the plan reports a cell no band has
    assert p.delivered_m[p.depth_axis] * 1e6 == pytest.approx(106.724, abs=0.001)
    assert p.target_m[p.depth_axis] * 1e6 == pytest.approx(107.143, abs=0.001)


def test_fourteen_cells_through_the_depth_is_unreachable_at_two_halvings():
    """Arithmetic, not bad luck: a band gets `rows` rows and `rows * 2**halvings` cells, so the
    count is always a multiple of 2**halvings and 14 is not a multiple of 4."""
    p = _stacked_plate()
    h = p.axes[p.depth_axis].halvings
    assert h == 2
    assert DEPTH_CELLS % (2 ** h) != 0
    for b in p.bands((CHIP_TOP, BAND_LO, BAND_HI)):
        assert b["cells"] % (2 ** h if b["in_fine"] else 1) == 0


def test_the_halvings_do_not_apply_outside_the_fine_box():
    """A band outside the fine box keeps its row as its cell; nothing divides it further. Reporting
    otherwise claimed a 19.978 um band held four cells of 4.994 um."""
    p = _stacked_plate()
    for b in p.bands((CHIP_TOP, BAND_LO, BAND_HI)):
        if not b["in_fine"]:
            assert b["cells"] == b["rows"]
            assert b["cell_m"] == pytest.approx(b["row_m"])


def test_band_rows_round_up_because_the_background_cell_is_a_ceiling():
    """Rounding to nearest gave the 1,480 um band three rows of 493.333 um, which is 23% coarser
    than the 400 um metal cell it was sized for. The background is the coarsest the metal may be."""
    p = _stacked_plate()
    bg = p.axes[p.depth_axis].background_m
    for b in p.bands((CHIP_TOP, BAND_LO, BAND_HI)):
        if b["extent_m"] > bg:
            assert b["row_m"] <= bg + 1e-15, (
                f"a band row of {b['row_m'] * 1e6:.3f} um is coarser than the {bg * 1e6:.3f} um "
                f"background it was sized for")


def test_a_stack_meshes_its_bands_finer_than_asked_and_never_coarser():
    """WHY `refuse_for_depth_planes` IS DELETED RATHER THAN WIRED. It read these same bands and
    refused the plan when a band's cell was not the target - "16 cells of 93.7500 um, not the 14
    of 107.1429 um this plan asked for". Measured through `geometry.compose` on 16 Dec 2026 it
    fired on EVERY banded plan this route builds, the delivered plate included, so wiring it
    refuses the mesh that shipped on 10 Dec. And every band it can fire on is FINER than asked,
    which is arithmetic: `rows = ceil(extent / background)` leaves `row_m <= background`, and the
    halvings only divide that further. A refusal that can only fire on a finer mesh is not one.
    """
    p = _stacked_plate()
    want = p.target_m[p.depth_axis]
    bg = p.axes[p.depth_axis].background_m
    for b in p.bands((CHIP_TOP, BAND_LO, BAND_HI)):
        assert b["row_m"] <= bg + 1e-15
        if b["in_fine"]:
            assert b["cell_m"] <= want + 1e-15, (
                f"the fine band's {b['cell_m'] * 1e6:.4f} um cell is coarser than the "
                f"{want * 1e6:.4f} um this plan asked for")
    # the numbers the refusal used to carry are the BANDS' own, which is what remains to read
    fine = next(b for b in p.bands((CHIP_TOP, BAND_LO, BAND_HI)) if b["in_fine"])
    assert fine["cells"] == 16 and fine["cell_m"] * 1e6 == pytest.approx(93.75, abs=1e-9)


def test_a_band_thinner_than_half_a_cell_is_reported_with_its_aspect_ratio():
    """A 19.978 um band against a 495.8 um cell on the other axes is an aspect ratio of 25.

    THE REFUSAL THAT NAMED IT BLAMED THE CUSTOMER'S CAD and it was wrong to. That band was the
    19.999 um the chip STL overlapped the plate by, and the overlap was OURS: `chip_fit.stl` is a
    correct model of the ECXML's solid stack - `chip_solder.3.1`'s bottom to `TIM_ASIC.1`'s top,
    3.549000 mm, agreeing with the file to 0.25 nm at both ends - and the customer's ECXML says
    nothing about where the chip sits relative to the plate.
    `devtools/semiconductor/register_chip.py` puts the TIM top exactly on the plate's bottom face
    and the band stops existing.

    So the band is REPORTED and not refused: `bands()` marks it `thin`, `describe()` prints it
    with THIN beside it, and what a cell of that shape does to a mesh is judged on the mesh by
    checkMesh - the delivered plate carried this band and came back `Mesh OK` on both regions.
    """
    p = _stacked_plate()
    thin = [b for b in p.bands((CHIP_TOP, BAND_LO, BAND_HI)) if b["thin"]]
    assert len(thin) == 1 and thin[0]["extent_m"] * 1e6 == pytest.approx(19.978, abs=0.01)
    assert thin[0]["rows"] == 1, "a band under half a background cell forces one row"
    across = p.delivered_background_m[p.across_axis]
    assert across / thin[0]["row_m"] == pytest.approx(25.0, abs=0.5)
    # and a plan that CARRIES the planes - which is what `geometry.compose` builds - prints it
    carried = plan_for_passages(p.domain, p.fine, CHANNEL, BAND,
                                depth_planes=(CHIP_TOP, BAND_LO, BAND_HI))
    assert "THIN" in "\n".join(carried.describe()), (
        "the band a reader has to see is in the description")
