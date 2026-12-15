# Responsibility: The body-fitted route can actually body-fit - castellation without a refineMesh ladder, sized so an isotropic level lands on an anisotropic wall cell, and priced by wetted area.
# Owns: Plan.wall_cell_m / Plan.castellated / Plan.castellated_cells, plan_castellated, measure.wetted_area_by_band, and the castellate decision in native.stages and runner.
# Boundaries: arithmetic and the stage list. Running OpenFOAM is the experiment's job, not a unit test's.
"""The delivered "body-fitted" plate was a staircase, and the reason was one circular note.

`native.stages` said `castellate` defaults to False as "a measured necessity": snappy aborts in
hexRef8 via `danglingCellRefine` on a mesh `refineMesh` has left transition cells in. True, and
circular - `refineMesh` is the only local refiner on this route ONLY BECAUSE castellation is off.

MEASURED, 14 Dec 2026, on a 3.869 x 11.836 x 3.200 mm window of the real customer coolant surface,
every dictionary rendered by the product and run in the delivered mesh image:

    arm  recipe                                       cells    off-axis   wall vs CAD
    A    SHIPPED: refineMesh (6,0,2) + level (0 0)   229,376    0.0000%     10.903 um
    B4   castellation level (4 4), NO refineMesh     313,131   16.3004%      0.227 um
    D4   as B4, background at the DELIVERED aspect   108,312   17.5014%     36.118 um

against the same CAD's 18.4205% in the same box. Arm A attracted 0 of 0 points on all 15 morph
iterations; B4 attracted 71,456 and D4 23,575. Neither aborted.

These tests pin the four things that were wrong in the code, each of which the measurement found:

  1. `surface_levels` never reached the cell size, so `min_vol_for` built `minVol` out of a cell
     2 ** (3 * levels) too big and `cells_across` divided a passage by a background.
  2. `surface_levels` never reached the PRICE, so a castellated plan was priced at its background.
  3. Nothing sized a background so that an ISOTROPIC level reaches an ANISOTROPIC wall cell, which
     is the one thing that makes the recipe reachable at this part's 112:1 aspect.
  4. `castellate` was a payload literal beside a `surface_levels` that could say the opposite, and
     the dict writer would then emit `refinementSurfaces { level (n n); }` under
     `castellatedMesh false` - which is exactly the shape that shipped the staircase.
"""
from __future__ import annotations

import math

import pytest

from meshpipeline.engines.bodyfit import dicts, native
from meshpipeline.engines.bodyfit.measure import wetted_area_by_band
from meshpipeline.engines.bodyfit.plan import (
    SHELL_CELLS_PER_CUT,
    Axis,
    Box,
    Plan,
    plan_castellated,
)

#: The cell `measure.cell_from_patch_areas` read off arm A's own delivered wall, to five digits the
#: delivered plate's plan: 7.5571 x 845.4286 x 99.9997 um.
DELIVERED_CELL = (7.557093390578391e-06, 0.0008454285560209881, 9.999972375227909e-05)

#: The measured window, eight background cells of the delivered run's own lattice on x and z and
#: the whole coolant band on y.
WIN = Box("domain", (0.011032134, 0.021610178053, 0.063808589),
          (0.011032134 + 8 * 483.653977e-6,
           0.021610178053 + 14 * 845.428556e-6,
           0.063808589 + 8 * 399.998895e-6))


def _ladder_plan() -> Plan:
    """The SHIPPED plate plan, from its own `bodyfit_plan.json` of 10 Dec 2026."""
    return Plan(
        domain=Box("domain", (-0.05958134681, 0.021610178053, -0.006591216661),
                   (0.11066485295861539, 0.05880903452642857, 0.09060851477051443)),
        axes=(Axis("x", 7.5570933846153844e-06, 6),
              Axis("y", 0.0008454285562142857, 0),
              Axis("z", 9.99997236949737e-05, 2)),
        fine=Box("fine", (-0.007076315116, 0.021610178053, 0.015974188223),
                 (0.05291871354, 0.03344617784, 0.067824631929)),
        depth_planes=(0.023110177367925647, 0.024110177531838417,
                      0.0281461775302887, 0.03344617784))


# --------------------------------------------------------------------------- 1. the wall cell
def test_a_surface_level_reaches_the_cell_size_the_dicts_are_built_from():
    """`level (n n)` halves all three axes, so the cell at the wall is NOT `delivered_m`.

    Measured on arm D4: background 120.9135 x 11836.0 x 1599.9956 um at `level (4 4)` delivered a
    7.5571 x 739.75 x 99.9997 um wall. Off `delivered_m` the plan claimed the background.
    """
    p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4)
    bg = p.delivered_background_m
    wall = p.wall_cell_m
    assert wall != bg, (
        "a plan with 4 surface levels reports the same cell at the wall as in the far field, so "
        "nothing in it knows that hexRef8 halves every axis at every level")
    for i in range(3):
        assert wall[i] == pytest.approx(bg[i] / 16, rel=1e-12)
    assert wall[0] == pytest.approx(7.5571e-6, rel=1e-4)
    assert wall[2] == pytest.approx(99.9997e-6, rel=1e-4)


def test_min_vol_is_the_floor_under_the_cell_the_snap_is_moving():
    """`minVol` is compared against the pyramids of the cells being snapped, which sit at the WALL.

    Measured, arm D4: built off `delivered_m` the dict carried minVol 3.82e-14 against a wall-cell
    face pyramid of 9.32e-14 - a floor at 41% of a HEALTHY cell where MIN_VOL_SAFETY asks for
    0.01% - and the run finished with 1,908 faces in error.
    """
    p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4)
    mv = dicts.min_vol_for(p)
    pyramid = math.prod(p.wall_cell_m) / 6.0
    assert mv == pytest.approx(pyramid * dicts.MIN_VOL_SAFETY, rel=1e-9)
    assert mv < pyramid * 1e-3, (
        f"minVol {mv:.3e} sits at {mv / pyramid:.3f} of a healthy wall cell's face pyramid "
        f"{pyramid:.3e}; MIN_VOL_SAFETY asks for {dicts.MIN_VOL_SAFETY}")
    assert f"minVol {mv:.3g}" in dicts.snappy(
        p, inside_solid=(0.0, 0.0, 0.0), surface="fluid.stl", zone="fluid", castellate=True)


def test_cells_across_is_counted_at_the_wall_and_not_in_the_far_field():
    """Arm D4 resolves the 98.2422 um passage at 13.00; off `delivered_m` it claimed 0.81."""
    p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4)
    assert p.cells_across(98.242214e-6) == pytest.approx(13.0, rel=1e-3)
    assert p.width_quantisation(98.242214e-6)[0][1] < 98.242214e-6


# --------------------------------------------------------------------------- 2. the price
#: `measure.wetted_area_by_band` read off the real customer surface over the measured window, as
#: literals so this test is arithmetic and not a second reader of a 2.6 MB STL. One row, because
#: arms B4 and D4 carry no depth plane.
WINDOW_AREA_FLAT = (
    (0.021610178053, 0.033446177837000005,
     5.124839661094227e-05, 5.306816343010612e-06, 1.928898754090247e-05),
)
#: The same surface split on arm E4's own depth plane - the window's measured coolant ceiling, a
#: y-normal CAD plane at 0.023110177368 which is also one of the delivered plate's four.
WINDOW_AREA_BANDED = (
    (0.021610178053, 0.023110177368,
     5.124839661094227e-05, 5.306816343010612e-06, 1.6469364211920898e-05),
    (0.023110177368, 0.033446177837000005,
     0.0, 2.9665768786803215e-06, 2.8196233289815714e-06),
)
#: `Snapped mesh : cells:` from each arm's own snappyHexMesh log, 14 Dec 2026.
BUILT_D4, BUILT_E4 = 108_312, 208_490


def test_a_castellated_plan_is_priced_by_wetted_area_and_not_by_its_background():
    """Castellation refines what the SURFACE cuts, so no box in `plan` describes its cost.

    Arm D4 built 108,312 cells off a 64-cell background. A plan that prices castellation at nothing
    hands `refuse_for_memory` the 64.
    """
    bare = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4)
    priced = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4,
                              wetted_area_by_band_m2=WINDOW_AREA_FLAT)
    assert bare.castellated_cells() == 0
    assert priced.castellated_cells() > 0
    assert priced.total_cells() > 100 * math.prod(priced.stack_divisions()), (
        "a castellated plan is priced within two orders of its own background, so the levels are "
        "costing nothing in the arithmetic that gates the run against a machine")
    # THE ESTIMATE MAY NOT SIT UNDER THE MEASURED BUILD - that is the direction that kills a
    # finished mesh - and must stay inside the spread of the calibration arms.
    assert priced.total_cells() >= BUILT_D4
    assert priced.total_cells() <= BUILT_D4 * SHELL_CELLS_PER_CUT
    # arm D4 is the arm SHELL_CELLS_PER_CUT was set from, so it is reproduced to within rounding
    assert priced.total_cells() == pytest.approx(BUILT_D4, rel=0.02)


def test_the_price_uses_each_bands_own_depth_cell():
    """A block STACK has a different depth cell per band, and the area is not spread evenly.

    On the real plate at level 4 the bands' wall cells run 62.5 to 792.6 um. Arm E4's first band is
    1.5 mm, so its wall cell is 93.75 um against the uniform figure's 739.75 - and the whole of the
    window's oblique wall sits in that band.
    """
    flat = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4,
                            wetted_area_by_band_m2=WINDOW_AREA_FLAT)
    banded = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4,
                              depth_planes=(0.023110177368,),
                              wetted_area_by_band_m2=WINDOW_AREA_BANDED)
    assert len(banded.wetted_area_by_band_m2) == 2
    assert banded.castellated_cells() != flat.castellated_cells(), (
        "the banded plan prices exactly as the uniform one, so each band's own depth cell is not "
        "reaching the arithmetic")
    assert banded.castellated_cells() > flat.castellated_cells()
    assert banded.total_cells() >= BUILT_E4


def test_the_wetted_area_reader_lands_on_the_literals_it_is_pinned_against():
    """The literals above came off `wetted_area_by_band`, so the reader is exercised on geometry it
    can be checked on: two oblique walls, a floor and a ceiling, areas known exactly."""
    import numpy as np

    tri = _window_triangles()
    rows = wetted_area_by_band(tri, domain_lo=WIN.lo, domain_hi=WIN.hi)
    assert len(rows) == 1
    lo, hi, ax, ay, az = rows[0]
    assert (lo, hi) == (WIN.lo[1], WIN.hi[1])
    # three faces and only three face y - two 6e-4 squares and the second band's 4e-4 right
    # triangle - so their whole area lands on area_y and none of it anywhere else
    assert ay == pytest.approx(2 * (6e-4) ** 2 + 0.5 * (4e-4) ** 2, rel=1e-9)
    # the oblique walls face (0.8, 0, -0.6) and its opposite, so they split 0.8 / 0.6 x against z
    assert ax / az == pytest.approx(0.8 / 0.6, rel=1e-6)
    # and nothing outside the domain is counted
    far = np.asarray([[[9.0, 9.0, 9.0], [9.1, 9.0, 9.0], [9.0, 9.1, 9.0]]], dtype=float)
    assert wetted_area_by_band(far, domain_lo=WIN.lo, domain_hi=WIN.hi) == ((WIN.lo[1], WIN.hi[1],
                                                                            0.0, 0.0, 0.0),)


def test_the_wetted_area_is_a_projection_and_not_a_bucket():
    """An oblique face crosses cells on more than one axis, so the per-axis figures are
    `sum(a * |u.i|)` and do not add up to the surface area. Bucketing each triangle onto the
    largest component of its normal over-counted the real plate 1.68x."""
    import numpy as np

    tri = _window_triangles()
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = float((0.5 * np.linalg.norm(cr, axis=1)).sum())
    _lo, _hi, ax, ay, az = wetted_area_by_band(
        tri, domain_lo=WIN.lo, domain_hi=WIN.hi)[0]
    # every projection is at most the area, and an oblique face is in two of them at once, so the
    # three together are MORE than the area - a bucket would make them exactly equal to it
    assert max(ax, ay, az) <= area + 1e-12
    assert ax + ay + az > area, (
        f"the three projections sum to {ax + ay + az:.6e} against an area of {area:.6e}, so every "
        f"triangle was charged to exactly one axis and the oblique ones are being under-counted "
        f"on the axis they also cross")


# --------------------------------------------------------------------------- 3. the sizing
def test_an_isotropic_level_reaches_an_anisotropic_wall_cell():
    """THE ONE IDEA. hexRef8 keeps the background's aspect at every level, so a background sized at
    `wall_cell * 2 ** levels` lands an ISOTROPIC castellation on a 112:1 ANISOTROPIC target - which
    is what the refineMesh ladder was there to reach and what put the transition cells in front of
    `danglingCellRefine`."""
    for levels in (1, 2, 3, 4):
        p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=levels)
        assert p.surface_levels == levels
        assert [a.halvings for a in p.axes] == [0, 0, 0]
        assert p.cells_across(98.242214e-6) == pytest.approx(13.0, rel=1e-3), (
            f"at {levels} levels the wall does not land on the delivered resolution")


def test_a_castellated_plan_emits_no_refinement_stage_at_all():
    """No `refineMesh` pass means no transition cells means nothing for `danglingCellRefine` to
    abort on. That is the whole of why the combination works, so the stage list is pinned."""
    p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4)
    names = [s.name for s in native.stages(
        p, solid_zone="solid", inside_solid=(WIN.hi[0] - 1e-5, WIN.hi[1] - 1e-5, WIN.hi[2] - 1e-5),
        zoned=(("fluid.stl", "fluid"),), castellate=True)]
    assert not [n for n in names if n.startswith(("refine", "topoSet"))], names
    assert names[:3] == ["blockMesh", "surfaceFeatureExtract", "snappyHexMesh"]
    assert "splitMeshRegions" in names


def test_a_level_and_a_ladder_cannot_both_be_asked_for():
    """They are mutually exclusive on this route, and a plan carrying both would render
    `refinementSurfaces { level (n n); }` into a dict whose `castellatedMesh` is false - the exact
    shape of the delivered staircase."""
    with pytest.raises(ValueError) as e:
        Plan(domain=WIN, axes=(Axis("x", 1e-5, 6), Axis("y", 1e-4, 0), Axis("z", 1e-4, 2)),
             fine=WIN, surface_levels=4)
    assert "danglingCellRefine" in str(e.value)


def test_a_background_bigger_than_the_domain_is_said_and_not_swallowed():
    """`divisions` clamps with `max(1, round(...))`, so an impossible background silently becomes
    one row. The clamp is safe for resolution and never free, so the plan has to name it."""
    p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4)
    said = [n for n in p.notes if n.startswith("y:")]
    assert said, p.notes
    assert "739.75" in said[0] and "ONE row" in said[0]
    with pytest.raises(ValueError, match="at least one surface level"):
        plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=0)


# --------------------------------------------------------------------------- 4. no regression
def test_the_shipped_ladder_plan_is_untouched_by_any_of_this():
    """Every plan the route has delivered has `surface_levels` 0, where the wall cell IS the
    delivered cell. The 10 Dec plate plan priced 69,704,256 cells and must still."""
    p = _ladder_plan()
    assert p.castellated is False
    assert p.castellated_cells() == 0
    assert p.wall_cell_m == p.delivered_m
    assert p.total_cells() == 69_704_256
    assert p.cells_across(98.242214e-6) == pytest.approx(13.0, rel=1e-3)
    assert f"minVol {dicts.min_vol_for(p):.3g}" == "minVol 1.06e-17"


def test_the_payload_cannot_contradict_the_plan_about_castellation():
    """`castellate` was a literal in the driver sitting beside a `surface_levels` that could say
    the opposite. It now comes from the plan, and a payload that disagrees is a refusal."""
    from meshpipeline.engines.bodyfit import runner as R

    p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4)
    d = R.plan_to_dict(_Composed(p))
    assert d["surface_levels"] == 4
    back = R.plan_from_dict(d)
    assert back.castellated is True
    assert back.surface_levels == 4

    rows = ((0.0, 1.0, 1e-4, 2e-4, 3e-4),)
    with_area = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4,
                                 wetted_area_by_band_m2=rows)
    d2 = R.plan_to_dict(_Composed(with_area))
    assert R.plan_from_dict(d2).wetted_area_by_band_m2 == rows, (
        "the wetted area does not survive the trip to the mesher, so a castellated plan arrives "
        "priced at its background alone")


def test_a_malformed_wetted_area_row_is_refused():
    with pytest.raises(ValueError, match="area_x, area_y, area_z"):
        plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4,
                         wetted_area_by_band_m2=((0.0, 1.0, 1e-4),))
    with pytest.raises(ValueError, match="empty or"):
        plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4,
                         wetted_area_by_band_m2=((1.0, 1.0, 1e-4, 1e-4, 1e-4),))


# --------------------------------------------------------------------------- helpers
class _Composed:
    """The shape `runner.plan_to_dict` reads, with nothing in it but the plan."""

    def __init__(self, plan):
        self.plan = plan
        self.across_passage_m = 98.242214e-6
        self.depth_m = 0.011835999787
        self.along_pitch_m = 9.99997236949737e-05
        self.along_axis = 2
        self.facts: dict = {}


def _window_triangles():
    """Two channel walls at 30 degrees to x, their floor and their ceiling - enough geometry to
    make the projection and the banding do something, with no file to read."""
    import numpy as np

    lo, hi = np.array(WIN.lo), np.array(WIN.hi)
    mid = 0.5 * (lo + hi)
    y0, y1 = lo[1] + 1e-4, 0.023110177368 - 1e-5
    t = []
    for sx, sz in ((0.6, 0.8), (-0.6, -0.8)):          # two oblique sidewalls
        a = (mid[0], y0, mid[2])
        b = (mid[0] + sx * 3e-4, y0, mid[2] + sz * 3e-4)
        t += [[a, b, (b[0], y1, b[2])], [a, (b[0], y1, b[2]), (a[0], y1, a[2])]]
    for y in (y0, y1):                                  # floor and ceiling, normal to y
        p0 = (mid[0] - 3e-4, y, mid[2] - 3e-4)
        p1 = (mid[0] + 3e-4, y, mid[2] - 3e-4)
        p2 = (mid[0] + 3e-4, y, mid[2] + 3e-4)
        p3 = (mid[0] - 3e-4, y, mid[2] + 3e-4)
        t += [[p0, p1, p2], [p0, p2, p3]]
    # one triangle up in the second band, so the banded price differs from the flat one
    yb = 0.023110177368 + 2e-4
    t += [[(mid[0] - 2e-4, yb, mid[2] - 2e-4), (mid[0] + 2e-4, yb, mid[2] - 2e-4),
           (mid[0] + 2e-4, yb, mid[2] + 2e-4)]]
    return np.asarray(t, dtype=float)
