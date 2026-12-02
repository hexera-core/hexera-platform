"""Route P's plain fill grows from the wall's own size at the plan's growth rate (bodyfit_mesh.fill_sizes, PLAN-cfd-9).

A wall whose triangles are finer than the plan's wall cell (as a wrapped wall's are) in a far-field box: with gmsh's
extension from the boundary the wall's size is carried out into the air (the glider's wrapped wall: 46 M tetrahedra
where the cube fill of the same wall gave 3 M); with the graded field the cells grow from it.
"""
from __future__ import annotations

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines.bodyfit import bodyfit_mesh as BM  # noqa: E402

SPEC = {"wall_m": 1.25e-3, "min_m": 1e-5, "far_m": 0.02, "growth_rate": 0.15}
L, SURF = 60.0, 0.5


def _fill(graded: bool) -> tuple[int, np.ndarray, dict]:
    """(tetrahedra, their median edge in distance bands 0-2 / 2-5 / 5-10 / 10-20 mm from the wall, record)."""
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", 1)
        gmsh.option.setNumber("Mesh.RandomSeed", 1)
        gmsh.model.add("wall")
        gmsh.model.occ.addSphere(-15, 0, 0, 10)
        gmsh.model.occ.addSphere(15, 0, 0, 10)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", SURF)
        gmsh.option.setNumber("Mesh.MeshSizeMin", SURF)
        gmsh.model.mesh.generate(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        X = np.zeros((int(tags.max()) + 1, 3))
        X[tags.astype(int)] = xyz.reshape(-1, 3)
        T = [gmsh.model.mesh.getElements(2, s)[2][0].reshape(-1, 3).astype(int) for _d, s in gmsh.model.getEntities(2)]
        gmsh.model.remove()
        gmsh.model.add("vol")
        geo = gmsh.model.geo
        inner = []
        for Ti in T:
            used = np.unique(Ti)
            tag = gmsh.model.addDiscreteEntity(2)
            gmsh.model.mesh.addNodes(2, tag, used.tolist(), X[used].ravel().tolist())
            gmsh.model.mesh.addElementsByType(tag, 2, [], Ti.ravel().tolist())
            inner.append(tag)
        p = {(i, j, k): geo.addPoint((2 * i - 1) * L, (2 * j - 1) * L, (2 * k - 1) * L, 20.0)
             for i in range(2) for j in range(2) for k in range(2)}

        def face(c):
            ls = [geo.addLine(p[a], p[b]) for a, b in zip(c, c[1:] + c[:1], strict=True)]
            return geo.addPlaneSurface([geo.addCurveLoop(ls)])
        fc = [face([(0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)]), face([(1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0)]),
              face([(0, 0, 0), (0, 0, 1), (1, 0, 1), (1, 0, 0)]), face([(0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)]),
              face([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]), face([(0, 0, 1), (0, 1, 1), (1, 1, 1), (1, 0, 1)])]
        geo.removeAllDuplicates()
        geo.synchronize()
        geo.addVolume([geo.addSurfaceLoop(fc), geo.addSurfaceLoop(inner)])
        geo.synchronize()
        rec: dict = {}
        BM.fill_sizes(gmsh, SPEC, inner, rec, graded=graded)
        gmsh.option.setNumber("Mesh.Algorithm3D", 10)
        gmsh.model.mesh.generate(3)
        tg, xyz, _ = gmsh.model.mesh.getNodes()
        P = np.zeros((int(tg.max()) + 1, 3))
        P[tg.astype(int)] = xyz.reshape(-1, 3)
        C = gmsh.model.mesh.getElements(3)[2][0].reshape(-1, 4).astype(int)
    finally:
        gmsh.finalize()
    c = P[C].mean(axis=1)
    d = np.minimum(np.linalg.norm(c - [-15, 0, 0], axis=1), np.linalg.norm(c - [15, 0, 0], axis=1)) - 10.0
    e = np.linalg.norm(P[C[:, 0]] - P[C[:, 1]], axis=1)
    bands = [(0, 2), (2, 5), (5, 10), (10, 20)]
    return len(C), np.array([np.median(e[(d >= a) & (d < b)]) for a, b in bands]), rec


def test_the_fill_grows_from_a_fine_wall_instead_of_keeping_its_size():
    n_old, e_old, _ = _fill(graded=False)
    n_new, e_new, rec = _fill(graded=True)
    # THE MECHANISM: gmsh's extension from the boundary keeps the wall's 0.5 mm size 5-10 mm out into the air
    # (the plan's grading asks for 1.25 + 0.15 x 7.5 = 2.4 mm there)
    assert e_old[2] < 2.2 * SURF
    # THE FIX: from the wall's own size the cells grow at the plan's rate
    assert e_new[0] < 2.2 * SURF                               # still the wall's own size at the wall
    assert e_new[2] > 1.5 * e_old[2] and np.all(np.diff(e_new) > 0)
    assert n_new < 0.8 * n_old
    assert rec["fill_grading"]["rule"] == "PLAN-cfd-9"
    assert rec["fill_grading"]["reach_mm"] == pytest.approx((20.0 - 1.25) / 0.15, rel=1e-6)


def test_the_graded_fill_is_repeatable():
    a = _fill(graded=True)
    b = _fill(graded=True)
    assert a[0] == b[0] and np.array_equal(a[1], b[1])
