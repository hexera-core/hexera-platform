"""PLAN-cfd-10: the hex core wall is finer at the body's sharp edges (engines/bodyfit/edge_sizing)."""
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import edge_sizing as ES
from meshpipeline.engines.bodyfit import plan as P


def test_edge_size_quarter_of_the_wall_cell_half_a_thin_strip_and_floored():
    assert ES.edge_size(1.0, None, 0.0) == pytest.approx(0.25)
    assert ES.edge_size(1.0, 10.0, 0.0) == pytest.approx(0.25)
    # a blunt trailing edge 0.3 thick: two cells across it
    assert ES.edge_size(1.0, 0.3, 0.0) == pytest.approx(0.15)
    # a knife strip cannot ask for absurd cells: a sixteenth of the wall cell at most (rulebook 146: an eighth before,
    # when the wall cell was twice the narrowest width, not four times)
    assert ES.edge_size(1.0, 1e-6, 0.0) == pytest.approx(1.0 / 16.0)
    # the plan's smallest cell (or the user's) is the floor when it is higher
    assert ES.edge_size(1.0, 1e-6, 0.2) == pytest.approx(0.2)
    assert ES.edge_size(1.0, None, 5.0) == pytest.approx(1.0)


def test_extra_triangles_both_bands_and_nothing_without_edges():
    h, g = 1.0, 0.15
    assert ES.extra_triangles(0.0, h, g) == 0.0
    one = ES.extra_triangles(1.0, h, g)
    # 2 (h - h/4)^2 / (0.433 g h^2 h/4), the band graded at EDGE_RATE when the plan's rate is gentler (rulebook 146)
    assert one == pytest.approx(2 * 0.75 ** 2 / (0.433 * ES.EDGE_RATE * 0.25))
    assert ES.extra_triangles(2.0, h, g) == pytest.approx(2 * one)
    # half the wall cell, twice the triangles per metre
    assert ES.extra_triangles(1.0, 0.5, g) == pytest.approx(2 * one)


def _cube(n: int = 4, side: float = 1.0) -> np.ndarray:
    """A closed cube's triangles (k, 3, 3), each face an n x n grid, outward."""
    tris = []
    u = np.linspace(0.0, side, n + 1)
    for ax in range(3):
        for hi in (0.0, side):
            a, b = [k for k in range(3) if k != ax]
            for i in range(n):
                for j in range(n):
                    q = []
                    for di, dj in ((0, 0), (1, 0), (1, 1), (0, 1)):
                        p = np.zeros(3)
                        p[ax], p[a], p[b] = hi, u[i + di], u[j + dj]
                        q.append(p)
                    for t in ((q[0], q[1], q[2]), (q[0], q[2], q[3])):
                        t = np.array(t)
                        nrm = np.cross(t[1] - t[0], t[2] - t[0])
                        out = 1.0 if hi > 0 else -1.0
                        if nrm[ax] * out < 0:
                            t = t[[0, 2, 1]]
                        tris.append(t)
    return np.array(tris)


def test_sharp_length_reads_a_cubes_twelve_edges_whatever_its_orientation():
    t = _cube()
    assert ES.sharp_length(t) == pytest.approx(12.0)
    # half its faces turned the other way: the turn is read locally, the same edges
    t2 = t.copy()
    t2[::2] = t2[::2][:, [0, 2, 1]]
    assert ES.sharp_length(t2) == pytest.approx(12.0)


def test_sharp_length_leaves_a_smooth_cylinder_side_out():
    n, r, L = 96, 1.0, 3.0
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    ring = np.stack([r * np.cos(a), r * np.sin(a)], axis=1)
    tris = []
    for i in range(n):
        p, q = ring[i], ring[(i + 1) % n]
        b0, b1, t0, t1 = [*p, 0], [*q, 0], [*p, L], [*q, L]
        tris += [[b0, b1, t1], [b0, t1, t0], [[0, 0, 0], b1, b0], [[0, 0, L], t0, t1]]
    got = ES.sharp_length(np.array(tris, float))
    # the two rims only (2 x the polygon's perimeter); the side's 3.75-degree facets are not edges
    assert got == pytest.approx(2 * n * 2 * r * math.sin(math.pi / n), rel=1e-6)


def test_skin_edges_and_the_wrap_keeps_its_edges_finer_until_the_budget_needs_them():
    from meshpipeline.cad.alpha_wrap.mesh_ops import weld
    from meshpipeline.cad.alpha_wrap.remesh import size_field
    t = _cube(n=12, side=12.0)
    V, F = weld(t, tol=1e-9)
    E, _pairs, ang = ES.skin_edges(V, F)
    assert len(E) == 12 * 12 and np.allclose(ang, 90.0)
    # within its budget the edges keep at most hmax / 4 (a crisp skin edge's own curvature size asks finer still -
    # the edge size never makes it coarser)
    on_edge = np.isin(np.arange(len(V)), np.unique(E))
    sv, _lim, rec = size_field(V, F, hmax=4.0, hmin=0.1, thin_floor=0.0, budget=10**9)
    assert rec["sharp_edges"] == 12 * 12 and rec["edge_steps"] == 0
    assert sv[on_edge].max() <= 1.0 + 1e-9
    # rulebook 146: a budget the panels alone cannot meet - the panels coarsen to hmax first, then the edges (the edges
    # are paid for from the same budget, last; never a step aside)
    sv, _lim, rec = size_field(V, F, hmax=4.0, hmin=0.1, thin_floor=0.0, budget=10)
    assert rec["edge_steps"] > 0 and sv[on_edge].max() > 1.0
    assert sv[~on_edge].max() == pytest.approx(4.0)


def test_plan_estimate_prices_the_edges():
    kw = {"wall_area_m2": 1.0, "wall_m": 0.01, "layers": 5, "far_m": 0.5, "domain_min": [-5, -5, -5],
          "domain_max": [5, 5, 5], "wake_min": [0, 0, 0], "wake_max": [1, 1, 1], "wake_m": 0.05}
    base = P.estimate_cells(**kw)
    more = P.estimate_cells(**kw, edge_m=2.0)
    assert more - base == pytest.approx(P.edge_triangles(2.0, 0.01) * 6, abs=2)
    assert P.CURVATURE_POINTS == 48


def test_wall_count_does_not_count_the_planned_edges_twice():
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_cells
    spec = {"estimated_cells": 1000, "wall_m": 0.1, "wall_area_m2": 0.433, "layers": 4, "edge_triangles": 50.0}
    # 100 triangles planned on the panels, 50 on the edges: a wall of 150 is the plan
    assert wall_cells(spec, 150) == 1000
    assert wall_cells(spec, 160) == 1000 + 10 * 5


gmsh = pytest.importorskip("gmsh")


@pytest.fixture
def model():
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("edges")
    yield gmsh
    gmsh.finalize()


def test_sharp_curves_box_corners_not_the_cylinder_seam_nor_a_tangent_fillet(model):
    b = model.model.occ.addBox(0, 0, 0, 4, 2, 0.5)
    model.model.occ.addCylinder(10, 0, 0, 0, 0, 3, 1)
    model.model.occ.fillet([b], [1], [0.2])
    model.model.occ.synchronize()
    rows = ES.sharp_curves(model)
    degs = sorted(round(r["deg"]) for r in rows)
    # the cylinder's two rims at 90; its seam (one face on both sides) is not an edge
    cyl = [r for r in rows if abs(r["length"] - 2 * math.pi) < 1e-6]
    assert len(cyl) == 2
    # no tangent edge of the fillet is read sharp; every reported edge turns 90 degrees
    assert set(degs) == {90}
    # the box's thin side faces (0.5 tall) set the local thickness near them
    assert min(r["width"] for r in rows) < 0.5 + 1e-6


def test_edge_fields_one_threshold_per_size_growing_back_at_the_rate(model):
    model.model.occ.addBox(0, 0, 0, 4, 4, 4)
    model.model.occ.synchronize()
    rows = ES.sharp_curves(model)
    assert len(rows) == 12
    ids, rec = ES.edge_fields(model, rows, h=1.0, floor=0.0, rate=0.15)
    assert len(ids) == 1 and rec["sized_curves"] == 12 and rec["length"] == pytest.approx(48.0)
    th = ids[0]
    assert model.model.mesh.field.getNumber(th, "SizeMin") == pytest.approx(0.25)
    # rulebook 146: the band grows at EDGE_RATE (0.3, the wrapped wall's 1.3 a cell) when the plan's rate is gentler
    assert model.model.mesh.field.getNumber(th, "DistMax") == pytest.approx(0.25 + 0.75 / ES.EDGE_RATE)
    assert rec["band_rate"] == ES.EDGE_RATE
    ids, _rec = ES.edge_fields(model, rows, h=1.0, floor=0.0, rate=0.5)       # a steeper plan rate stands
    assert model.model.mesh.field.getNumber(ids[0], "DistMax") == pytest.approx(0.25 + 0.75 / 0.5)


def test_a_box_wall_is_finer_along_its_edges(model):
    model.model.occ.addBox(0, 0, 0, 8, 8, 8)
    model.model.occ.synchronize()
    rows = ES.sharp_curves(model)
    ids, _rec = ES.edge_fields(model, rows, h=1.0, floor=0.01, rate=0.15)
    ES.set_background(model, ids)
    model.option.setNumber("Mesh.MeshSizeMax", 1.0)
    model.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
    model.model.mesh.generate(2)
    got = ES.edge_cells_on(model, rows)
    assert got["edge_segment_max"] < 0.3
    assert model.model.mesh.field.getNumber(ids[0], "StopAtDistMax") == 1


def test_the_edge_cells_stay_at_the_edges_and_the_panels_keep_the_wall_cell(model):
    # a 30 mm plate with all-sharp borders: with gmsh's spreading of curve sizes across faces (a1) its top took the
    # edge cell all over; with the fields alone the middle keeps the wall cell, the edges a quarter of it
    import numpy as np
    model.model.occ.addBox(0, 0, 0, 30, 30, 3)
    model.model.occ.synchronize()
    rows = ES.sharp_curves(model)
    ids, _rec = ES.edge_fields(model, rows, h=1.0, floor=0.01, rate=0.15)
    s_ids, _s = ES.short_fields(model, ES.short_curve_rows(model, h=1.0, floor=0.01), h=1.0, rate=0.15)
    ES.set_background(model, ids + s_ids)
    model.option.setNumber("Mesh.MeshSizeMax", 1.0)
    model.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    model.model.mesh.generate(2)
    assert ES.edge_cells_on(model, rows)["edge_segment_max"] < 0.3
    tag, xyz, _ = model.model.mesh.getNodes()
    X = np.asarray(xyz).reshape(-1, 3)
    ix = {int(t): i for i, t in enumerate(tag)}
    _t, en = model.model.mesh.getElementsByType(2)
    T = np.array([ix[int(n)] for n in en]).reshape(-1, 3)
    C = X[T].mean(axis=1)
    mid = (np.abs(C[:, 0] - 15) < 3) & (np.abs(C[:, 1] - 15) < 3) & (C[:, 2] > 2.9)
    side = np.linalg.norm(X[T[:, 1]] - X[T[:, 0]], axis=1)
    assert mid.sum() > 10 and np.median(side[mid]) > 0.8


def test_the_refit_never_coarsens_past_the_finest_edge_cell():
    assert ES.finest_edge({"groups": [{"edge_cell": 0.3}, {"edge_cell": 0.2}]}) == 0.2
    assert ES.finest_edge({"groups": []}) is None and ES.finest_edge(None) is None


def test_a_wall_with_shared_edges_is_meshed_again_without_those_edge_cells_then_without_any():
    # rulebook 146: the edge cells never cost a wall - the lab 7-blade propeller's blade edges converging near the tips
    # left 7 triangle edges shared by more than two triangles (curves 33/35, 42/44, 51/53); without those edge cells, none
    rows = [{"curve": c} for c in (33, 35, 42, 44, 51, 53, 60)]
    first = ES.retry_rows(rows, {33, 35, 42, 44, 51, 53}, 0)
    assert [r["curve"] for r in first] == [60]
    assert ES.retry_rows(first, {60}, 1) == []                 # still shared: once with no edge cells (as before)
    assert ES.retry_rows([], {1}, 2) is None                   # nothing more to take away: the wall stands as meshed
    assert ES.retry_rows(rows, set(), 0) == []                 # shared edges on no sized curve: straight to none
    assert ES.retry_rows(rows, {33}, ES.SHARED_RETRIES) is None
