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

against the same CAD's 18.4205% in the same box. Neither aborted. `total master points :N of
which attracted to` is the number CONSIDERED, not attracted: B4's last morph block is 71,456
considered, of which 140 went to a feature point, 4,894 to a feature edge, 0 to the nearest surface
and 66,422 are the `rest`.

ONLY TWO OF THE SIX ARMS READ `Mesh OK` ON BOTH REGIONS - A and B4. B6's fluid carries a max
non-orthogonality of 151.717682399 degrees, which checkMesh counts as an error; D3, D4 and E4 each
fail a skewness check on both regions. `native.stages` carries the table.

These tests pin the things that were wrong in the code, each of which the measurement found:

  1. `surface_levels` never reached the cell size, so `min_vol_for` built `minVol` out of a cell
     2 ** (3 * levels) too big and `cells_across` divided a passage by a background.
  2. `surface_levels` never reached the PRICE, so a castellated plan was priced at its background.
  3. Nothing sized a background so that an ISOTROPIC level reaches an ANISOTROPIC wall cell, which
     is the one thing that makes the recipe reachable at this part's 112:1 aspect.
  4. `castellate` was a payload literal beside a `surface_levels` that could say the opposite, and
     the dict writer would then emit `refinementSurfaces { level (n n); }` under
     `castellatedMesh false` - which is exactly the shape that shipped the staircase.

AND THEN THE PRICE ITSELF WAS WRONG THREE MORE WAYS, found by re-running the committed code:

  5. `wetted_area_by_band` tested `lo - tol <= d < hi + tol` per band, so a triangle whose centroid
     lands exactly ON a depth plane - the common case, because a plane is chosen because the CAD has
     a face there - was added to the band below it AND the band above. 14,237 of the plate's 52,332
     in-domain triangles, 26.3066% of its area, `area_y` inflated 1.906618x.
  6. `castellated_cells` matched a row to a band by `b["lo"] - tol <= row.lo < b["hi"] + tol` and
     took the first match, so every row after the first was priced at the PREVIOUS band's cell.
  7. `castellated_cells` unpacked `dx, _dy, dz = self.wall_cell_m` positionally and then put the
     band cell in `dy`, so on a plan whose `depth_axis` is 0 or 2 two of the three cross-sections
     divided by the wrong pair of lengths. `geometry.choose_axes` sets `depth_axis` from the part's
     thinnest extent, so which axis it is is the CAD's choice.

The figures the commit put in three product docstrings - 205,076,034 cells, "2.96x", "4.9x
CHEAPER", "a measured 205 million" - are none of them reachable from this code, and nothing at
plate scale has been built. `test_no_product_docstring_carries_a_price_this_code_cannot_produce`
holds the retired ones out.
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
#: y-normal CAD plane at 0.023110177368 which is also one of the delivered plate's four. THESE ROWS
#: SUM TO `WINDOW_AREA_FLAT` ON EVERY AXIS, which the committed ones did not: band 0 carried
#: 5.306816343010612e-06 of `area_y`, the whole flat figure, because the surface's own face on the
#: plane was counted in both bands. Band 0's share of it is 2.3402394643302904e-06.
WINDOW_AREA_BANDED = (
    (0.021610178053, 0.023110177368,
     5.124839661094227e-05, 2.3402394643302904e-06, 1.6469364211920898e-05),
    (0.023110177368, 0.033446177837000005,
     0.0, 2.9665768786803215e-06, 2.8196233289815714e-06),
)

#: THE FOUR DISTINCT ARMS `plan.SHELL_CELLS_PER_CUT` IS READ OFF, each as its own dictionaries and
#: its own `log.snappyHexMesh` report it: (levels, wall cell m, depth planes, `Initial mesh :
#: cells:`, `Snapped mesh : cells:`). The wall cell is the arm's blockMesh division count over the
#: window divided by `2 ** levels`, which is what `plan_castellated` builds the background from.
#: A FIFTH ARM D3 RAN AND IS NOT HERE: 3 levels off a 512-cell background where D4 runs at 4 off
#: 64, and the two logs are the same mesh to the point - `cells:108312 faces:363692 points:148065`
#: in both - so its 9.6548 against D4's 9.6949 is one mesh minus two backgrounds, not two readings.
CALIBRATION_ARMS = (
    ("B4", 4, (3.0228373562499994e-05, 5.2839284750000015e-05, 2.4999930937500004e-05), (),
     896, 313_131),
    ("B6", 6, (7.557093390624998e-06, 1.3209821187500004e-05, 6.249982734375001e-06), (),
     896, 6_836_109),
    ("D4", 4, (7.557093390625e-06, 0.0007397499965000001, 9.999972375000002e-05), (),
     64, 108_312),
    ("E4", 4, (7.557093390625e-06, 0.0007397499965000001, 9.999972375000002e-05),
     (0.023110177368,), 128, 208_490),
)
#: `Snapped mesh : cells:` from each arm's own snappyHexMesh log, 14 Dec 2026.
BUILT_D4, BUILT_E4 = 108_312, 208_490

#: THE REAL PLATE, from the shipped 10 Dec plan: its domain, its four measured depth planes, and
#: its wetted area read off `corintis_fitted/fluid.stl` (md5 6eeda216, 52,334 triangles, 52,332 of
#: them in the domain) by `measure.wetted_area_by_band`. The band boundaries ARE the planes, so one
#: set of rows prices every level - only each band's row count changes with the background.
PLATE_DOMAIN = Box("domain", (-0.05958134681, 0.021610178053, -0.006591216661),
                   (0.11066485295861539, 0.05880903452642857, 0.09060851477051443))
PLATE_PLANES = (0.023110177367925647, 0.024110177531838417, 0.0281461775302887, 0.03344617784)
PLATE_AREA_BY_BAND = (
    (0.021610178053, 0.023110177367925647,
     0.018841804438224433, 0.0007178863082990544, 0.0014941383996872673),
    (0.023110177367925647, 0.024110177531838417,
     7.999998897313676e-06, 0.0007835156803437638, 0.0005796000855132922),
    (0.024110177531838417, 0.0281461775302887,
     0.00043800815657790704, 0.0018085669819991562, 0.0023752725029296245),
    (0.0281461775302887, 0.03344617784,
     0.008241020090929311, 0.0057064218104267775, 0.013083366874360153),
    (0.03344617784, 0.05880903452642857,
     0.0007166186903502375, 0.008559727739996609, 0.0011515537141633947),
)
#: WHAT THE PLATE COSTS AT THIS RECIPE, by level. ARITHMETIC: a measured area times the measured
#: `SHELL_CELLS_PER_CUT`, plus the background the stack builds. Nothing at plate scale has been
#: built - the largest castellated mesh on this part is arm B6's 6,836,109 cells on a window.
PLATE_PRICE = {2: 292_222_205, 3: 287_774_502, 4: 346_142_764, 5: 458_555_879}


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
    # THE BANDS ARE A PARTITION OF THE SAME SURFACE, so splitting it cannot create area. This is
    # what the committed reader broke: every triangle on the plane was in both bands.
    for i in range(3):
        assert sum(r[2 + i] for r in WINDOW_AREA_BANDED) == pytest.approx(
            WINDOW_AREA_FLAT[0][2 + i], rel=1e-12), (
            f"axis {i}: the banded rows sum to {sum(r[2 + i] for r in WINDOW_AREA_BANDED):.9e} "
            f"against the one-band read's {WINDOW_AREA_FLAT[0][2 + i]:.9e}")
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
    `sum(a * |u.i|)` and do not add up to the surface area.

    THE COMMIT SAID BUCKETING OVER-COUNTED THE PLATE 1.68x AND IT DOES THE OPPOSITE. Recomputed
    over the plate domain on this part's own depth bands, with the same wall cells, bucket against
    projection is 0.9629x at level 3, 0.9453x at level 4 and 0.9227x at level 5 - an UNDER-count
    that widens with the level count, which is why the projection is what ships.
    """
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


# ------------------------------------------------------- 5. one band rule, for both callers
def test_a_triangle_on_a_band_face_is_counted_in_exactly_one_band():
    """A DEPTH PLANE IS CHOSEN BECAUSE THE CAD HAS A FACE ON IT, so triangles whose centroids land
    exactly on one are the common case and not the edge case.

    The reader tested `lo - tol <= d < hi + tol` per band and the next band tested
    `lo - tol <= d` against the same coordinate, so every one of them was added twice. On the real
    Corintis coolant surface over the plate domain: 14,237 of 52,332 in-domain triangles, 26.3066%
    of the in-domain area, and `area_y` inflated 1.906618x - because the floors and ceilings of this
    part ARE its depth planes.
    """
    plane = 0.023110177368
    tri = _triangles_astride(plane)
    p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4, depth_planes=(plane,))
    rows = wetted_area_by_band(tri, domain_lo=WIN.lo, domain_hi=WIN.hi, bands=p.bands())
    flat = wetted_area_by_band(tri, domain_lo=WIN.lo, domain_hi=WIN.hi)
    assert len(rows) == 2
    for i in range(3):
        got = sum(r[2 + i] for r in rows)
        assert got == pytest.approx(flat[0][2 + i], rel=1e-12), (
            f"axis {i}: splitting the surface on a plane it has a face on changed its projected "
            f"area from {flat[0][2 + i]:.9e} to {got:.9e}, so a triangle is in two bands at once")


def test_the_reader_and_the_pricer_share_one_band_rule():
    """`plan.band_index` is the statement of the rule and the reader's `searchsorted` is its
    vectorised form, so they are asserted to agree triangle by triangle. Two callers had written
    this rule separately and both had written it wrong in the same direction."""
    import numpy as np

    from meshpipeline.engines.bodyfit.plan import band_index

    tri = _triangles_astride(0.023110177368)
    p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4,
                         depth_planes=(0.023110177368,))
    bands = p.bands()
    rows = wetted_area_by_band(tri, domain_lo=WIN.lo, domain_hi=WIN.hi, bands=bands)
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    mag = np.linalg.norm(cr, axis=1)
    unit = np.abs(cr / mag[:, None])
    cent = tri.mean(axis=1)
    by_hand = [[0.0, 0.0, 0.0] for _ in bands]
    for t in range(len(tri)):
        k = band_index(bands, float(cent[t, 1]))
        assert k is not None, f"triangle {t} at y={cent[t, 1]} sits in no band of {bands}"
        for i in range(3):
            by_hand[k][i] += 0.5 * float(mag[t]) * float(unit[t, i])
    for k in range(len(bands)):
        for i in range(3):
            assert rows[k][2 + i] == pytest.approx(by_hand[k][i], rel=1e-12, abs=1e-18), (
                f"band {k} axis {i}: the reader says {rows[k][2 + i]:.9e} and band_index's own "
                f"assignment says {by_hand[k][i]:.9e}")


def test_every_row_is_priced_at_its_own_bands_cell_and_not_the_one_below():
    """`castellated_cells` matched a row to a band by `b["lo"] - tol <= row.lo < b["hi"] + tol` and
    took the FIRST match. A row's `lo` is the band's own `lo`, which is also the previous band's
    `hi`, so every row after the first matched the band BELOW it. On the plate at level 4 that
    charged the 1.000 mm band's wall at 93.75 um instead of 62.5 and the 25.363 mm band's at 331.25
    instead of 792.59."""
    plane = 0.023110177368
    p = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4, depth_planes=(plane,))
    bands = p.bands()
    assert len(bands) == 2
    cells = [(b["hi"] - b["lo"]) / b["rows"] / 2 ** 4 for b in bands]
    assert cells[0] != pytest.approx(cells[1], rel=1e-6), (
        "the two bands have the same depth cell, so this test cannot tell them apart")
    # area on the SECOND band only, and only on x, so the whole price is `area_x / (dy * dz)`
    area_x = 3.0e-5
    rows = ((bands[0]["lo"], bands[0]["hi"], 0.0, 0.0, 0.0),
            (bands[1]["lo"], bands[1]["hi"], area_x, 0.0, 0.0))
    priced = plan_castellated(WIN, wall_cell_m=DELIVERED_CELL, levels=4, depth_planes=(plane,),
                              wetted_area_by_band_m2=rows)
    dz = priced.wall_cell_m[2]
    want = int(area_x / (cells[1] * dz) * SHELL_CELLS_PER_CUT)
    wrong = int(area_x / (cells[0] * dz) * SHELL_CELLS_PER_CUT)
    assert priced.castellated_cells() == want, (
        f"the row running {rows[1][0]} to {rows[1][1]} was priced at "
        f"{priced.castellated_cells():,} where its own band's {cells[1] * 1e6:.4f} um cell gives "
        f"{want:,}; the band BELOW it gives {wrong:,}")


# ------------------------------------------------- 6. the depth axis is the CAD's choice
#: A cube, so nothing in the domain distinguishes the axes and only the plan's own roles do.
CUBE = Box("cube", (0.0, 0.0, 0.0), (0.01, 0.01, 0.01))


def test_each_area_is_divided_by_the_cross_section_perpendicular_to_its_own_axis():
    """`castellated_cells` unpacked `dx, _dy, dz = self.wall_cell_m` and then substituted the band
    cell for `dy`, which is the right cell only when the depth axis IS y. With `depth_axis` 2 the
    `area_x` term divided by `dz * dz` and the `area_z` term by `dx * dz`."""
    wall = (10.0e-6, 416.6667e-6, 80.6452e-6)
    rows = ((0.0, 0.01, 5.0e-5, 0.0, 0.0),)                 # x-normal area and nothing else
    for depth_axis, across_axis in ((0, 1), (1, 0), (2, 0)):
        p = plan_castellated(CUBE, wall_cell_m=wall, levels=4, across_axis=across_axis,
                             depth_axis=depth_axis, wetted_area_by_band_m2=rows)
        want = int(5.0e-5 / (p.wall_cell_m[1] * p.wall_cell_m[2]) * SHELL_CELLS_PER_CUT)
        assert p.castellated_cells() == want, (
            f"depth_axis={depth_axis}: an x-normal area was priced at "
            f"{p.castellated_cells():,} where its own y-z cross-section gives {want:,}")


def test_the_price_is_the_same_whichever_axis_the_part_calls_its_depth():
    """A cut count is a property of the SURFACE and the CELL, so relabelling the axes cannot change
    it. `geometry.choose_axes` sets `depth_axis` to the part's thinnest extent, so a plan with
    `depth_axis` 0 or 2 is data-dependent and live, not hypothetical."""
    wall = (10.0e-6, 416.6667e-6, 80.6452e-6)
    areas = (5.0e-5, 3.0e-5, 2.0e-5)
    answers = {}
    for depth_axis, order in ((1, (0, 1, 2)), (2, (0, 2, 1)), (0, (1, 0, 2))):
        p = plan_castellated(CUBE, wall_cell_m=tuple(wall[i] for i in order), levels=4,
                             across_axis=2 if depth_axis != 2 else 0, depth_axis=depth_axis,
                             wetted_area_by_band_m2=((0.0, 0.01,
                                                      *(areas[i] for i in order)),))
        answers[depth_axis] = p.castellated_cells()
    assert len(set(answers.values())) == 1, (
        f"the same surface and the same cell priced {answers} depending on which axis the plan "
        f"calls its depth")


# ------------------------------------------------- 7. what the shell factor rests on
def test_the_shell_factor_is_the_top_of_the_four_arms_it_was_read_off():
    """`SHELL_CELLS_PER_CUT` gates a run against a machine, so it is the TOP of its arms and no arm
    may be priced under what it built. The commit read it off "five arms"; D3 and D4 are one mesh,
    so it rests on four, spanning 1.80x."""
    ratios = {}
    for name, levels, wall, planes, background, built in CALIBRATION_ARMS:
        rows = WINDOW_AREA_BANDED if planes else WINDOW_AREA_FLAT
        p = plan_castellated(WIN, wall_cell_m=wall, levels=levels, depth_planes=planes,
                             wetted_area_by_band_m2=rows)
        assert math.prod(p.stack_divisions()) == background, (
            f"{name}: this plan builds a {math.prod(p.stack_divisions()):,}-cell background where "
            f"its own blockMeshDict built {background:,}, so it is not that arm")
        cut = p.castellated_cells() / SHELL_CELLS_PER_CUT
        ratios[name] = (built - background) / cut
        assert p.total_cells() >= built, (
            f"{name} is priced at {p.total_cells():,} and built {built:,} - under-pricing is the "
            f"direction that kills a finished mesh")
    assert len(CALIBRATION_ARMS) == 4
    assert SHELL_CELLS_PER_CUT == pytest.approx(max(ratios.values()), rel=2e-4), (
        f"the constant is {SHELL_CELLS_PER_CUT} and the top of its arms is "
        f"{max(ratios.values()):.4f}: {({k: round(v, 4) for k, v in ratios.items()})}")
    # and the spread is what it rests on, named rather than implied
    assert ratios["E4"] == pytest.approx(5.7380, rel=1e-3), ratios
    assert ratios["B6"] == pytest.approx(7.3790, rel=1e-3), ratios
    assert max(ratios.values()) / min(ratios.values()) == pytest.approx(1.7976, rel=1e-3), ratios


def test_the_plate_price_in_the_product_docstrings_is_the_one_this_code_gives():
    """THE COMMIT PROVED SOMETHING REAL AND THEN PRICED IT WITH NUMBERS THE CODE DOES NOT MAKE.

    `native.stages`, `dicts.snappy` and `Plan.castellated_cells` all stated the plate at
    205,076,034 cells - "2.96x" the delivered 69,313,632 and "4.9x CHEAPER" than the
    1,000,276,353 - and `castellated_cells` called 205 million "measured". No level and no
    shell factor in this code reaches it (it needs an un-banded cut at a retired factor of 7.6113),
    and nothing at plate scale has ever been built. The error was in the UNDER-pricing direction by
    1.40x to 1.69x.

    This test prices the plate from the customer's own wetted area and asserts the product text
    states exactly what comes out, so the two cannot drift apart again.
    """
    for levels, want in sorted(PLATE_PRICE.items()):
        p = plan_castellated(PLATE_DOMAIN, wall_cell_m=DELIVERED_CELL, levels=levels,
                             depth_planes=PLATE_PLANES,
                             wetted_area_by_band_m2=PLATE_AREA_BY_BAND)
        assert p.cells_across(98.242214e-6) == pytest.approx(13.0, rel=1e-3), levels
        assert p.total_cells() == want, (
            f"level {levels} prices the plate at {p.total_cells():,} and the product docstrings "
            f"say {want:,}")
    # the direction the old figures claimed still holds; it was the absolute number that was wrong
    cheapest = min(PLATE_PRICE.values())
    assert cheapest / 69_313_632 == pytest.approx(4.152, rel=1e-3)
    assert cheapest / 1_000_276_353 == pytest.approx(0.2877, rel=1e-3)

    doc = native.stages.__doc__
    for want in PLATE_PRICE.values():
        assert f"{want:,}" in doc, f"native.stages does not state the {want:,} it prices"
    # and every module that quotes a plate figure says what kind of figure it is
    from meshpipeline.engines.bodyfit.plan import Plan as _Plan
    for name, text in (("native.stages", doc),
                       ("dicts.snappy", dicts.snappy.__doc__),
                       ("Plan.castellated_cells", _Plan.castellated_cells.__doc__)):
        assert "ARITHMETIC" in text, (
            f"{name} quotes a plate-scale price without saying it is arithmetic rather than "
            f"measured, and nothing at plate scale has been built")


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


def _triangles_astride(plane: float):
    """A square sitting EXACTLY on `plane`, one below it and one above - the shape of this part.

    The CAD's depth planes were chosen because the surface has faces on them, so the centroid of a
    face on a plane is exactly the plane's own coordinate and the band rule is what decides which
    band owns it.
    """
    import numpy as np

    lo, hi = np.array(WIN.lo), np.array(WIN.hi)
    mid = 0.5 * (lo + hi)
    t = []
    for y in (plane - 3e-4, plane, plane + 3e-4):
        p0 = (mid[0] - 3e-4, y, mid[2] - 3e-4)
        p1 = (mid[0] + 3e-4, y, mid[2] - 3e-4)
        p2 = (mid[0] + 3e-4, y, mid[2] + 3e-4)
        p3 = (mid[0] - 3e-4, y, mid[2] + 3e-4)
        t += [[p0, p1, p2], [p0, p2, p3]]
    # one oblique wall crossing the plane, so area lands on x and z as well as y
    a = (mid[0], plane - 3e-4, mid[2])
    b = (mid[0] + 0.6 * 3e-4, plane - 3e-4, mid[2] + 0.8 * 3e-4)
    t += [[a, b, (b[0], plane + 3e-4, b[2])],
          [a, (b[0], plane + 3e-4, b[2]), (a[0], plane + 3e-4, a[2])]]
    return np.asarray(t, dtype=float)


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
