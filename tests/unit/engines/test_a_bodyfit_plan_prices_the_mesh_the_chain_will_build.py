# Responsibility: A bodyfit plan prices the mesh the chain will actually build, which is a block stack and not a uniform background.
# Owns: Plan.depth_planes, stack_divisions, stack_cells, uniform_cells, total_cells, and what refuse_for_memory and dicts.block_mesh read.
# Boundaries: the cell SIZE a stack delivers per band is test_the_cell_a_bodyfit_plan_delivers_is_not_the_cell_it_asked_for.py's business; this file is about the COUNT and the cost.
"""The plan priced a uniform background and the chain builds a stack, so the plate cost 28% more.

Same defect class as the delivered cell, one level up. `dicts.block_mesh(depth_planes=...)` writes
one block per band so every named plane lands on a cell face, and each band has to take a WHOLE
number of rows. So the depth axis's division count is the SUM of the bands' rows, which is not
`round(extent / background)`. On the real plate:

    uniform arithmetic     358 x  98 x 251     52,950,580 cells      85.3 GB
    the stack it builds    358 x 100 x 251     67,845,128 cells     109.2 GB

Two separate sources of the 14.9 million:

  the depth division count is 100 and not 98, because `ceil` on four bands adds two rows;

  the fine box spans FOUR rows of the fin band and not the three `_centres_in` counts. The fine
  box's own faces ARE depth planes, so its rows are counted and never guessed - and the guess
  under-covers a 1.500 mm band by 219 um, which is the whole coolant layer the route exists for.

AND THE PRICE IS WHAT THE REFUSAL READS. `refuse_for_memory` divides by `peak_bytes`, so the same
plate that needs a 137 GB box was being passed as fitting on a 107 GB one. That is a run that dies
at eighty per cent of the way through a two-hour mesh, which is the exact failure the refusal
exists to prevent.

WHICH ALSO CLOSES AN OPEN QUESTION. "53M or 68M" was never a range: it was the uniform arithmetic
taking three y rows against four. Priced as a stack, the as-declared domain comes to 67,845,128 and
the commensurate one to 67,960,337 - 0.17% apart. The plate is 67.9M cells.

WHY THE PLANES BELONG ON THE PLAN. They used to be a keyword on `dicts.block_mesh` and on
`native.stages` while the Plan knew nothing about them, so the dict built one mesh and the plan
priced another with nothing comparing the two. They are a field now, every caller passes them to
`plan_for_passages`, and `block_mesh` refuses a planes argument that disagrees with the plan it was
handed.
"""
from __future__ import annotations

import math

import pytest

from meshpipeline.engines.bodyfit import dicts, native
from meshpipeline.engines.bodyfit.plan import (
    PEAK_BYTES_PER_CELL,
    Box,
    commensurate_domain,
    plan_for_passages,
    refuse_for_memory,
)

CHANNEL = 100.63e-6
BAND = 1.500e-3

#: The measured planes of the real plate: the chip interface, the coolant floor, its ceiling.
CHIP_TOP = 0.020130178
BAND_LO = 0.021610178
BAND_HI = 0.023110178
PLANES = (CHIP_TOP, BAND_LO, BAND_HI)

PLATE = Box("plate", (0.0, 0.0201102, 0.0), (0.1775, 0.0619462, 0.101))
FINE = Box("fine", (0.0361, BAND_LO, 0.0286), (0.0938, BAND_HI, 0.0786))


def _bare():
    """The plate with no planes named: a uniform background, which is a different mesh."""
    return plan_for_passages(PLATE, FINE, CHANNEL, BAND)


def _stacked():
    """The plate as the chain meshes it."""
    return plan_for_passages(PLATE, FINE, CHANNEL, BAND, depth_planes=PLANES)


# ------------------------------------------------------------------------- the count itself --
def test_the_plate_is_sixty_eight_million_cells_and_not_fifty_three():
    """The headline. The 53M figure is the uniform arithmetic and no mesh on this route has it."""
    p = _stacked()
    assert p.uniform_cells() == 52_950_580, "the figure the uniform arithmetic gives"
    assert p.stack_cells() == 67_845_128, "the figure the stack builds"
    assert p.total_cells() == p.stack_cells(), (
        "a plan that carries depth planes must price the stack, because that is what it becomes")
    assert p.stack_cells() / p.uniform_cells() == pytest.approx(1.2813, abs=0.0005)


def test_the_depth_division_count_is_the_bands_rows_summed():
    p = _stacked()
    assert p.divisions() == (358, 98, 251), "what a uniform background would take"
    assert p.stack_divisions() == (358, 100, 251), "what four bands of whole rows come to"
    assert sum(b["rows"] for b in p.bands()) == 100
    # and the two rows are not a rounding accident: ceil on each band is where they come from
    assert [b["rows"] for b in p.bands()] == [1, 4, 4, 91]
    assert sum(math.ceil(b["extent_m"] / p.axes[1].background_m - 1e-9)
               for b in p.bands()) == 100


def test_the_fine_box_spans_four_rows_of_the_fin_band_and_not_the_three_centres_give():
    """The second source, and the one that costs the customer geometry rather than memory.

    `_centres_in` asks how many background cell CENTRES fall inside the fine box, which is the
    right question for a uniform background and the wrong one for a stack: the fine box's faces
    ARE depth planes, so the band is covered row for row. Three rows of 426.9 um cover 1,280 um of
    a 1,500 um band, so 219 um of coolant would get the metal cell.
    """
    p = _stacked()
    assert p.fine_box_divisions()[1] == 3, "the guess"
    fine_rows = sum(b["rows"] for b in p.bands() if b["in_fine"])
    assert fine_rows == 4, "the count"
    # against the DELIVERED background, because that is the row blockMesh builds - 426.898 um,
    # not the 428.571 the plan asked for.
    shortfall = BAND - 3 * p.delivered_background_m[1]
    assert shortfall * 1e6 == pytest.approx(219.306, abs=0.01), (
        "three background rows do not reach across the fin band")
    assert p.bands()[2]["extent_m"] == pytest.approx(BAND, rel=1e-9)


def test_a_plan_with_no_depth_planes_prices_exactly_what_it_always_did():
    """The regression guard. Nothing about a uniform plan changes, and `total_cells` is still the
    number every other test in this suite asserts against."""
    p = _bare()
    assert p.depth_planes == ()
    assert p.total_cells() == p.uniform_cells() == 52_950_580
    assert p.stack_cells() == p.total_cells(), "with no planes there is no stack to price"
    assert p.stack_divisions() == p.divisions()
    assert p.bands() == p.bands(()), "no planes means one band, the whole domain"
    assert len(p.bands()) == 1


# ---------------------------------------------------------- what the price is actually FOR --
def test_a_plate_that_fits_on_paper_does_not_fit_once_it_is_priced_as_a_stack():
    """THE CUSTOMER-FACING DEFECT. Same geometry, same machine, two answers.

    This is not an accounting nicety. `refuse_for_memory` is the only thing standing between a
    plan and a two-hour mesh that dies at eighty per cent, and it was reading a number 22% below
    the mesh it was about to build.
    """
    box = 128e9
    assert refuse_for_memory(_bare(), box) == "", (
        "the uniform price fits in 128 GB, which is how this got through")
    why = refuse_for_memory(_stacked(), box)
    assert why, "the mesh that actually gets built does not fit in 128 GB"
    assert "67,845,128" in why
    assert "136.5 GB" in why


def test_the_peak_and_the_refusal_both_read_the_stack():
    p = _stacked()
    assert p.peak_bytes() == p.stack_cells() * PEAK_BYTES_PER_CELL
    assert p.peak_bytes() / 1e9 == pytest.approx(109.2, abs=0.2)
    assert refuse_for_memory(p, p.peak_bytes() * 2.0) == "", "it must pass on a box with the memory"


def test_the_commensurate_domain_prices_the_same_mesh_so_fifty_three_against_sixty_eight_was_never_a_range():
    """Priced as a stack the two domains come within 0.17%, so the plate is one number: 67.9M.

    Un-padded the uniform arithmetic says 52,950,580 and padded it says 67,690,010, and that whole
    14.7 million was one background y row - `boxToCell` taking 3 or 4 by phase. Pricing the stack
    removes the phase from the question.
    """
    padded = commensurate_domain(PLATE, _bare().axes)
    a = _stacked()
    b = plan_for_passages(padded, FINE, CHANNEL, BAND, depth_planes=PLANES)
    assert b.stack_cells() == 67_960_337
    assert abs(b.stack_cells() / a.stack_cells() - 1.0) < 0.002, (
        f"{a.stack_cells():,} against {b.stack_cells():,}")
    # and the padded one is the commensurate one, so it is the one to mesh
    assert all(abs(e) < 1e-9 for _n, _t, _g, e in b.grid_fit())
    assert b.cells_across(CHANNEL) == pytest.approx(13.0, abs=1e-6)


# -------------------------------------------------- the dict and the plan are one mesh now --
def test_block_mesh_takes_its_planes_from_the_plan_when_it_is_given_none():
    p = _stacked()
    text = dicts.block_mesh(p)
    assert text.count("hex (") == 4, "four bands, four blocks"
    assert "(358 1 251)" in text and "(358 4 251)" in text and "(358 91 251)" in text


def test_the_plan_the_chain_used_to_carry_cannot_be_handed_a_stacks_planes():
    """THE PROOF WRITTEN IN THE OLD API, so it fails on the broken version for the reason the
    defect is and not because a keyword is new.

    Everything here existed before: a plan built without planes, `total_cells`, and
    `block_mesh(plan, depth_planes=...)`. That call wrote a four-block stack of 67,845,128 cells
    while the plan beside it priced 52,950,580, and nothing in the module compared the two. Every
    other test in this file needs the new field to say what it says; this one does not.
    """
    bare = _bare()
    assert bare.total_cells() == 52_950_580, "the price the chain carried"
    with pytest.raises(ValueError, match="two different meshes"):
        dicts.block_mesh(bare, depth_planes=PLANES)


def test_a_dict_that_would_build_a_different_mesh_than_the_plan_priced_is_refused():
    """How this hid: the planes were a keyword on the dict while the plan knew nothing about them,
    so the dict built a stack and the plan priced a uniform background with nothing comparing the
    two."""
    with pytest.raises(ValueError, match="two different meshes"):
        dicts.block_mesh(_stacked(), depth_planes=(BAND_LO,))
    # and the reverse: a bare plan handed planes is the same disagreement
    with pytest.raises(ValueError, match="two different meshes"):
        dicts.block_mesh(_bare(), depth_planes=PLANES)
    # passing the plan's own planes explicitly is fine, because it is the same mesh
    assert dicts.block_mesh(_stacked(), depth_planes=PLANES) == dicts.block_mesh(_stacked())


def test_a_depth_plane_outside_the_domain_is_refused_when_the_plan_is_made():
    """It was caught in `dicts.block_mesh`, which is after the plan has been priced, refused for
    memory and described. A plan that cannot be built is not a plan."""
    with pytest.raises(ValueError, match="not inside the domain"):
        plan_for_passages(PLATE, FINE, CHANNEL, BAND, depth_planes=(1.0,))
    with pytest.raises(ValueError, match="not inside the domain"):
        plan_for_passages(PLATE, FINE, CHANNEL, BAND, depth_planes=(float("nan"),))


def test_the_native_chain_builds_the_stack_the_plan_carries_without_being_told_twice():
    stages = native.stages(_stacked(), solid_zone="metal", inside_solid=(0.0, 0.0, 0.0),
                           surface="coolant.stl", fluid_zone="coolant")
    block = next(s for s in stages if s.name == "blockMesh")
    assert block.dict_name == "blockMeshDict"
    assert block.dict_text.count("hex (") == 4


def test_no_band_is_ever_coarser_than_the_cell_the_plan_asked_for():
    """WHAT REPLACES `refuse_for_depth_planes`, which had no caller in `src/` and is deleted.

    It read `plan.bands()` and refused a band whose cell is not the plan's target. Every state it
    could reach is one the stack meshes FINER than asked, which is arithmetic and not luck:
    `bands` takes `rows = ceil(extent / background)`, so `row_m <= background` and the halvings
    only divide that further. Driven over the plate's own planes and over a stack with no
    halvings at all - a refusal that can only fire on a finer mesh is not a refusal.
    """
    for p in (_stacked(), plan_for_passages(PLATE, FINE, CHANNEL, BAND, metal_cell_m=CHANNEL,
                                            depth_planes=PLANES)):
        want = p.target_m[p.depth_axis]
        bg = p.axes[p.depth_axis].background_m
        for b in p.bands():
            assert b["row_m"] <= bg + 1e-15, (
                f"a band row of {b['row_m'] * 1e6:.4f} um is coarser than the {bg * 1e6:.4f} um "
                f"background it was sized for")
            if b["in_fine"]:
                assert b["cell_m"] <= want + 1e-15, (
                    f"the fine band's {b['cell_m'] * 1e6:.4f} um cell is coarser than the "
                    f"{want * 1e6:.4f} um this plan asked for")
    # and the figures that used to be the refusal's own words are the BANDS' now, which is where
    # the stack is described: 16 cells of 93.750 um where 14 of 107.1429 were asked.
    fine_band = next(b for b in _stacked().bands() if b["in_fine"])
    assert fine_band["cells"] == 16 and fine_band["cell_m"] * 1e6 == pytest.approx(93.75, abs=1e-9)
    assert _stacked().target_m[1] * 1e6 == pytest.approx(107.1429, abs=1e-4)


# ------------------------------------------------------------- what the customer is shown --
def test_describe_prints_one_cell_count_and_not_two():
    """A description that prints the uniform count beside the stack's band table is two sources of
    truth for one mesh, which is how every defect in this module has started."""
    lines = _stacked().describe()
    text = "\n".join(lines)
    assert "67,845,128" in text
    assert "8,806,084" not in text, "the uniform background count is not this mesh's"
    assert "358 x 100 x 251" in text
    # the uniform figure appears ONCE, named as the thing it is
    assert text.count("52,950,580") == 1
    assert "the uniform arithmetic prices" in text
    # and the band table is there, so the depth cell no band has cannot be read as one
    assert "93.750" in text and "19.978" in text
    assert sum("row(s) of" in ln for ln in lines) == 4


def test_a_bare_plans_description_says_nothing_about_a_stack():
    text = "\n".join(_bare().describe())
    assert "block stack" not in text
    assert "52,950,580" in text
    assert "row(s) of" not in text
