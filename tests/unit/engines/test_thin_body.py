# Responsibility: Verify an external body's thin parts get cells of their own size (CFDREQ-43, CFDREQ-44): a thin plate or a wing gets a local region refined for about 4 cells across its own thickness, a chunky body gets nothing, the thickest region gives up cells first under the cell limit, a knife edge never drives the size to zero, and each engine's refinement is written from the plan.
# Boundaries: engines/thin_body.py on synthetic metre triangles; no mesher runs.
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines import thin_body as TB


def _grid(x0, x1, y0, y1, z, nx, ny, flip=False):
    xs, ys = np.linspace(x0, x1, nx + 1), np.linspace(y0, y1, ny + 1)
    out = []
    for i in range(nx):
        for j in range(ny):
            a = [xs[i], ys[j], z(xs[i], ys[j])]
            b = [xs[i + 1], ys[j], z(xs[i + 1], ys[j])]
            c = [xs[i + 1], ys[j + 1], z(xs[i + 1], ys[j + 1])]
            d = [xs[i], ys[j + 1], z(xs[i], ys[j + 1])]
            tris = [[a, b, c], [a, c, d]]
            out += [t[::-1] for t in tris] if flip else tris
    return out


def _box(lo, hi, n=8):
    """A closed box, its faces split n x n (each face's triangles, outward)."""
    import pyvista as pv
    m = pv.Box(bounds=(lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]), level=n).triangulate()
    f = np.asarray(m.faces).reshape(-1, 4)[:, 1:]
    return np.asarray(m.points)[f]


def _plate(thick, *, x=(0.0, 0.3), y=(0.0, 1.0), z0=0.0):
    return _box((x[0], y[0], z0), (x[1], y[1], z0 + thick), n=10)


def _wedge(root=0.02, chord=0.3, span=1.0, nx=30, ny=10):
    """A wing that closes to a knife edge: thickness root at x=0 down to nothing at x=chord."""
    top = _grid(0, chord, 0, span, lambda x, _y: root * (1 - x / chord), nx, ny)
    bot = _grid(0, chord, 0, span, lambda _x, _y: 0.0, nx, ny, flip=True)
    le = [[[0, 0, 0], [0, 0, root], [0, span, root]], [[0, 0, 0], [0, span, root], [0, span, 0]]]
    caps = [[[0, 0, 0], [chord, 0, 0], [0, 0, root]], [[0, span, 0], [0, span, root], [chord, span, 0]]]
    return np.asarray(top + bot + le + caps, dtype=float)


def test_a_chunky_body_gets_no_thin_regions():
    # a 1 m cube at 50 mm wall cells: nothing is thinner than 4 cells (the probe finds no facing surface near)
    assert TB.plan(_box((0, 0, 0), (1, 1, 1)), wall_cell=0.05, budget_cells=1e9) is None


def test_a_thin_plate_gets_about_four_cells_across_its_own_thickness():
    p = TB.plan(_plate(0.01), wall_cell=0.036, budget_cells=1e12)
    assert p is not None and p.kept
    r = p.thinnest()
    assert r.thickness_m == pytest.approx(0.01, rel=0.05)
    # 36 mm -> 2.25 mm (4 levels): 2.2 cells across at 3 levels, 4.4 at 4
    assert {k.bump for k in p.kept} == {4}
    assert p.across_at_thinnest() >= TB.CELLS_ACROSS
    assert not p.held
    words = p.note()
    assert "thin parts of your model" in words and "about 4.4 cells across" in words


def test_a_knife_edge_never_drives_the_size_to_zero():
    p = TB.plan(_wedge(), wall_cell=0.036, budget_cells=1e12)
    assert p is not None
    assert p.knife_triangles > 0
    # every region is sized on its own faces' reading, not the edge's zero: within the bump cap and well above 0
    assert all(1 <= r.bump <= TB.MAX_LEVEL_BUMP for r in p.regions)
    assert min(r.thickness_m for r in p.regions) > 0.5e-3
    # the boxes still cover the trailing edge itself (x = 0.3)
    assert max(r.hi[0] for r in p.kept) > 0.3


def test_the_thickest_region_gives_up_cells_first_under_the_cell_limit():
    tris = np.concatenate([_plate(0.004, x=(0.0, 0.3)), _plate(0.016, x=(1.0, 1.3))])
    full = TB.plan(tris, wall_cell=0.02, budget_cells=1e15, n_layers=3)
    thin, thick = sorted(full.regions, key=lambda r: r.thickness_m)[0], sorted(full.regions,
                                                                             key=lambda r: r.thickness_m)[-1]
    assert thin.need == TB.MAX_LEVEL_BUMP and thick.need == 3
    # a budget that holds every thin region at its need and the thick ones one level less
    budget = sum(r.cost(0.02, 3, r.need if r.thickness_m < 0.01 else r.need - 1) for r in full.regions) * 1.001
    held = TB.plan(tris, wall_cell=0.02, budget_cells=budget, n_layers=3)
    assert held.held
    assert {r.bump for r in held.regions if r.thickness_m < 0.01} == {TB.MAX_LEVEL_BUMP}
    assert {r.bump for r in held.regions if r.thickness_m > 0.01} == {2}
    words = held.note(base_cells=1e6, limit=8e6)
    assert "would need about" in words and "thickest of them gave up cells first" in words
    # nothing to spend: every region dropped, the plan says so rather than refining past the limit
    none = TB.plan(tris, wall_cell=0.02, budget_cells=0.0, n_layers=3)
    assert not none.kept and none.cells == 0


def test_each_engine_writes_its_refinement_from_the_plan():
    p = TB.plan(_plate(0.01), wall_cell=0.036, budget_cells=1e12)
    geom, refine = TB.snappy_regions(p, wall_level=3, max_level=10, prefix="thinZone")
    assert geom.count("searchableBox") == len(p.kept) and "levels ((1e15 7))" in refine
    boxes = TB.cfmesh_boxes(p, max_cell=0.576)              # 0.576 / 2^8 = 2.25 mm
    assert len(boxes) == len(p.kept)
    assert all(math.isclose(b["cellSize"], 0.00225 * 1.001, rel_tol=1e-6) for b in boxes)


def test_a_size_the_user_typed_wins():
    class _Ask:
        global_m = min_m = max_m = None
        wall_m = 0.03
        local: list = []
        region_levels: dict = {}
    assert TB.sizes_typed(_Ask())
    assert not TB.sizes_typed(None)
