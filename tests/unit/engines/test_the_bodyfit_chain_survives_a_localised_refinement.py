# Responsibility: The body-fitted chain renders the recipe that survives a localised refinement, with several zoned surfaces and a background that lands on every measured plane.
# Owns: dicts.snappy's castellate flag and multi-zone form, dicts.surface_to_cell_zones, dicts.block_mesh's stack, plan.zones_are_separable, and native.stages wiring all of it.
# Boundaries: rendering and the rule. Whether a given mesh passes is the gate tests' business.
"""snappy cannot refine a mesh that `refineMesh` has touched, and that decides the whole recipe.

MEASURED. snappy aborts in `hexRef8` on a mesh with `refineMesh` transition cells in it:
`cell 355 of level 0 uses more than 8 points of equal or lower level`. The trigger is
`danglingCellRefine`, which selected 24 of 11,616 cells, and it has **no dict control** - there is
no `nDangling` key in the shipped caseDicts or in `libsnappyHexMesh.so`.

It matters more than it looks. `refineMesh` is the only source of LOCAL refinement on this route,
and every structured alternative costs the TENSOR PRODUCT, because a structured multi-block grid has
global grid lines per axis: (sum nx)(sum ny)(sum nz) is about **557M** cells on this plate against
the **67.8M** the plan is sized for. Lose `refineMesh` and the route's cell-count case goes with it.

`castellatedMesh false` skips the refine driver entirely. Measured on a window with 48 transition
cells present:

                            castellate True     castellate False
    snappy                  ABORTS              finished, 0 illegal, 11,616 cells
    max non-orthogonality   74.99               30.58
    average                 10.35                2.93
    wall p99                3.109 um  FAIL      0.958 um  PASS
    width CV                0.44%               0.00%  (grid-quantised)

Neither is strictly better - castellate False is grid-quantised and its 0.427 um wall is no better
than the 0.323 um the delivered cfMesh mesh already achieves - but only one of them can be used with
a localised fine box, so it is the default.
"""
from __future__ import annotations

import re

import pytest

from meshpipeline.engines.bodyfit import dicts, native
from meshpipeline.engines.bodyfit.plan import (
    Box,
    plan_castellated,
    plan_for_passages,
    zones_are_separable,
)

MM = 1e-3
UM = 1e-6
PLATE = Box("plate", (0.0, 20.1102 * MM, 0.0), (177.5 * MM, 61.9462 * MM, 101.0 * MM))
FIN = Box("fin_field", (0.0, 21.610162 * MM, 0.0), (57.71 * MM, 23.11 * MM, 50.01 * MM))
CHIP_TOP = 20.130178 * MM
BAND_LO = 21.610178 * MM
BAND_HI = 23.110000 * MM
TWO = (("coolant.stl", "fluid"), ("chip.stl", "chip"))


def _plan():
    return plan_for_passages(PLATE, FIN, 100.63 * UM, 1.4998 * MM)


def _stack_plan():
    """The same plan carrying its own depth planes, which is what makes it a stack.

    The planes are a FIELD of the plan, not a keyword on the dict: a stack is 28% more cells than
    the uniform background on the real plate, so a plan that does not know its planes prices a
    different mesh from the one the dict writes. `dicts.block_mesh` refuses the disagreement - see
    tests/unit/engines/test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py.
    """
    return plan_for_passages(PLATE, FIN, 100.63 * UM, 1.4998 * MM,
                             depth_planes=(CHIP_TOP, BAND_LO))


def _castellated_plan(levels: int = 3):
    """The castellated recipe on the same plate, which is how the product reaches castellation.

    NO `castellate` KWARG ANYWHERE NEAR IT, on purpose. `native.stages` defaults the flag to
    `Plan.castellated`, so a plan with a level on its surfaces reaches the castellated side of
    every branch below with nothing passed at all - which is exactly what `driver` does. The three
    tests here that used to pass `castellate=True` over a `refineMesh` LADDER plan were reaching
    those branches through a dictionary that cannot run: snappy's own refiner over transition cells
    is the measured hexRef8 abort, and `native.stages` now refuses that direction too.
    """
    return plan_castellated(PLATE, wall_cell_m=(7.5571 * UM, 845.4286 * UM, 99.9997 * UM),
                            levels=levels, depth_planes=(CHIP_TOP, BAND_LO))


# ------------------------------------------------------------------- the castellate flag ---
def test_castellation_is_off_by_default_in_the_chain():
    """Because snappy's refine driver cannot survive refineMesh, and refineMesh is the only local
    refinement there is."""
    st = native.stages(_plan(), zoned=TWO, solid_zone="solid", inside_solid=(1e-3, 2e-3, 3e-3))
    snap = next(s for s in st if s.name == "snappyHexMesh")
    assert "castellatedMesh false;" in snap.dict_text


def test_castellation_comes_from_the_plan_and_needs_no_kwarg():
    """A plan with a level on its surfaces IS the castellated recipe, and that is all it takes."""
    st = native.stages(_castellated_plan(), zoned=TWO, solid_zone="solid",
                       inside_solid=(1e-3, 2e-3, 3e-3))
    snap = next(s for s in st if s.name == "snappyHexMesh")
    assert "castellatedMesh true;" in snap.dict_text


def test_neither_flag_can_contradict_the_plan():
    """BOTH directions are dictionaries that cannot run, and both are refused here.

    `castellate=False` over a level is the staircase dict - `refinementSurfaces { level (n n); }`
    under `castellatedMesh false`. `castellate=True` over a `refineMesh` ladder is snappy's own
    refiner over transition cells, the measured hexRef8 abort through `danglingCellRefine`. The
    guard used to let the second through, on the reason that refusing it would put the zone-source
    branch below out of reach of any test. It does not:
    `test_the_zones_come_from_castellation_when_it_is_on` reaches that branch with no kwarg.
    """
    with pytest.raises(ValueError) as ladder:
        native.stages(_plan(), zoned=TWO, solid_zone="solid", inside_solid=(1e-3, 2e-3, 3e-3),
                      castellate=True)
    assert "danglingCellRefine" in str(ladder.value)
    with pytest.raises(ValueError) as staircase:
        native.stages(_castellated_plan(), zoned=TWO, solid_zone="solid",
                      inside_solid=(1e-3, 2e-3, 3e-3), castellate=False)
    assert "called it body-fitted" in str(staircase.value)


def test_the_zones_come_from_the_surfaces_when_castellation_is_off():
    """Castellation marks the zones as it cuts. Without it the surfaces have to be asked."""
    st = native.stages(_plan(), zoned=TWO, solid_zone="solid", inside_solid=(1e-3, 2e-3, 3e-3))
    z = next(s for s in st if s.name == "zones")
    assert "surfaceToCell" in z.dict_text
    assert "useSurfaceOrientation true" in z.dict_text, (
        "a closed surface can only say which side is inside if it is asked to")
    assert "includeCut false" in z.dict_text, (
        "a cell belongs to a zone only if its CENTRE is inside, which is what makes each channel a "
        "whole number of cells")


def test_the_zones_come_from_castellation_when_it_is_on():
    """Reached with NO kwarg, off a castellated plan - which is how the product reaches it."""
    st = native.stages(_castellated_plan(), zoned=TWO, solid_zone="solid",
                       inside_solid=(1e-3, 2e-3, 3e-3))
    z = next(s for s in st if s.name == "zones")
    assert "surfaceToCell" not in z.dict_text
    assert "zoneToCell" in z.dict_text and "zones (fluid chip)" in z.dict_text


def test_the_containing_material_is_the_complement_either_way():
    """Both recipes, each reached through its own plan rather than through a contradicting kwarg."""
    for tag, p in (("castellated", _castellated_plan()), ("ladder", _plan())):
        st = native.stages(p, zoned=TWO, solid_zone="solid", inside_solid=(1e-3, 2e-3, 3e-3))
        z = next(s for s in st if s.name == "zones")
        assert "action invert" in z.dict_text, tag
        assert "name solid; type cellZoneSet" in z.dict_text, tag
        snap = next(s for s in st if s.name == "snappyHexMesh")
        assert "cellZone solid" not in snap.dict_text, (
            "the containing material must never be a zoned surface")


# ---------------------------------------------------------------------- several surfaces ---
def test_two_disjoint_surfaces_each_carry_a_zone():
    snap = dicts.snappy(_plan(), zoned=TWO, inside_solid=(0, 0, 0))
    assert re.findall(r"cellZone (\w+);", snap) == ["fluid", "chip"]
    assert snap.count("cellZoneInside inside") == 2
    assert snap.count("triSurfaceMesh") == 2
    assert snap.count('eMesh"') == 2, "every surface needs its features extracted"


def test_one_surface_still_works_through_the_shorthand():
    snap = dicts.snappy(_plan(), surface="coolant.stl", zone="fluid", inside_solid=(0, 0, 0))
    assert re.findall(r"cellZone (\w+);", snap) == ["fluid"]


def test_the_feature_dict_holds_one_entry_per_surface_in_one_file():
    st = native.stages(_plan(), zoned=TWO, solid_zone="solid", inside_solid=(0, 0, 0))
    sfe = next(s for s in st if s.name == "surfaceFeatureExtract")
    assert sfe.dict_text.count("FoamFile") == 1, "one dictionary, not two concatenated headers"
    assert "coolant.stl" in sfe.dict_text and "chip.stl" in sfe.dict_text
    assert sfe.dict_text.count("includedAngle") == 2


def test_two_surfaces_claiming_one_zone_is_refused():
    with pytest.raises(ValueError, match="same zone"):
        dicts.snappy(_plan(), zoned=(("a.stl", "z"), ("b.stl", "z")), inside_solid=(0, 0, 0))


def test_no_surfaces_at_all_is_refused():
    with pytest.raises(ValueError, match="at least one"):
        dicts.snappy(_plan(), inside_solid=(0, 0, 0))


# ------------------------------------------------------------------------- the zone rule ---
def test_disjoint_zones_are_separable():
    boxes = {"coolant": Box("c", (0, BAND_LO, 0), (1e-3, BAND_HI, 1e-3)),
             "chip": Box("h", (0, 16 * MM, 0), (1e-3, CHIP_TOP, 1e-3))}
    assert zones_are_separable(boxes) == ""


def test_a_zone_that_contains_another_is_refused_with_the_reason():
    boxes = {"plate": PLATE, "coolant": FIN}
    why = zones_are_separable(boxes)
    assert why
    assert "contains" in why and "COMPLEMENT" in why
    assert "later dict entry" in why, (
        "the refusal has to say WHY, because the failure is a flood of warnings and a silent "
        "takeover rather than an error")


def test_the_rule_is_containment_and_not_overlap():
    """Two boxes that merely overlap are not nested, and the rule is about nesting. This is the
    distinction that makes the three-region mesh possible at all."""
    a = Box("a", (0, 0, 0), (2e-3, 2e-3, 2e-3))
    b = Box("b", (1e-3, 1e-3, 1e-3), (3e-3, 3e-3, 3e-3))
    assert zones_are_separable({"a": a, "b": b}) == ""


# --------------------------------------------------------------------------- the y stack ---
def test_one_block_when_no_plane_is_named():
    t = dicts.block_mesh(_plan())
    assert t.count("hex (") == 1
    assert "defaultPatch" not in t


def test_a_block_per_band_when_planes_are_named():
    t = dicts.block_mesh(_stack_plan())
    assert t.count("hex (") == 3, "chip slab, metal, coolant band"
    assert "defaultPatch" in t, (
        "hand-writing twenty-two outer faces for a stack is tedious and wrong-able")
    assert "boundary ();" in t


def test_every_named_plane_is_a_block_boundary():
    """The point of the stack. A single block left the coolant floor 88.5 nanometres off and that
    still cost 3.1 um of wall error, because the snap drags the misalignment into the sidewalls."""
    import numpy as np
    t = dicts.block_mesh(_stack_plan())
    ys = sorted({float(m.group(2)) for m in
                 re.finditer(r"\(([-\d.e+]+) ([-\d.e+]+) ([-\d.e+]+)\)", t)})
    for plane in (CHIP_TOP, BAND_LO):
        assert min(abs(np.array(ys) - plane)) < 1e-12, (
            f"{plane} is not a vertex level; it would land wherever the division fell")


def test_the_stack_vertices_are_in_the_canonical_order():
    """A block's division triple follows its OWN local axes: i is vertex 0->1, j is 0->3, k is 0->4.
    Any other order applies (nx ny nz) to scrambled axes, which blockMesh reports as a
    "Sub-division mismatch" between two stacked blocks."""
    import numpy as np
    t = dicts.block_mesh(_stack_plan())
    verts = np.array([[float(g) for g in m.groups()] for m in
                      re.finditer(r"\(([-\d.e+]+) ([-\d.e+]+) ([-\d.e+]+)\)", t)])
    first = re.search(r"hex \(([\d ]+)\)", t).group(1).split()
    i0, i1, i3, i4 = (verts[int(first[k])] for k in (0, 1, 3, 4))
    assert i1[0] > i0[0] and abs(i1[1] - i0[1]) < 1e-15, "i must be +x"
    assert i3[1] > i0[1] and abs(i3[0] - i0[0]) < 1e-15, "j must be +y"
    assert i4[2] > i0[2] and abs(i4[0] - i0[0]) < 1e-15, "k must be +z"


def test_a_plane_outside_the_domain_is_refused():
    with pytest.raises(ValueError, match="outside the domain"):
        dicts.block_mesh(_plan(), depth_planes=(1.0,))


def test_the_chain_passes_the_planes_through_to_the_block():
    st = native.stages(_stack_plan(), zoned=TWO, solid_zone="solid", inside_solid=(0, 0, 0))
    bm = next(s for s in st if s.name == "blockMesh")
    assert bm.dict_text.count("hex (") == 3
