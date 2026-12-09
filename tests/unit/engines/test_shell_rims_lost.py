"""SHMESH-146: a hole of the mid-surface meshed over is found - every free loop of the mid-surface must have the mesh's
free edges along it - and a seam of a closed face is no hole."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.shell_mesh import ShellMesh, rims_lost


def _grid(n: int, hole: tuple[int, int] | None) -> ShellMesh:
    """An n x n grid of 1 mm quads; hole: (first, last) cell index of a square hole in the middle, or None."""
    xs = np.arange(n + 1, dtype=float)
    xyz = np.array([[x, y, 0.0] for y in xs for x in xs])
    quads = []
    for j in range(n):
        for i in range(n):
            if hole and hole[0] <= i <= hole[1] and hole[0] <= j <= hole[1]:
                continue
            a = j * (n + 1) + i
            quads.append([a, a + 1, a + n + 2, a + n + 1])
    q = np.array(quads, dtype=np.int64)
    k = len(q)
    return ShellMesh(xyz=xyz, quads=q, trias=np.zeros((0, 3), dtype=np.int64), wall=np.ones(k),
                     mid=["Mid_1"] * k, part=["Part_1"] * k)


def _square(lo: float, hi: float, k: int = 8) -> np.ndarray:
    t = np.linspace(lo, hi, k, endpoint=False)
    return np.vstack([np.c_[t, np.full(k, lo), np.zeros(k)], np.c_[np.full(k, hi), t, np.zeros(k)],
                      np.c_[t[::-1] + (hi - lo) / k, np.full(k, hi), np.zeros(k)],
                      np.c_[np.full(k, lo), t[::-1] + (hi - lo) / k, np.zeros(k)]])


def test_an_open_hole_is_found_and_a_hole_meshed_over_is_lost():
    rims = [_square(0.0, 12.0), _square(4.0, 8.0)]
    assert rims_lost(_grid(12, (4, 7)), rims) == []
    assert rims_lost(_grid(12, None), rims) == [1]             # (the hole meshed over; the outer edge stands)


def test_a_small_hole_is_not_found_on_the_plate_edge_beside_it():
    # (a 1 mm hole one cell in from the edge, meshed over: the plate's edge 1 mm away does not count for it)
    rims = [_square(1.0, 2.0, 4)]
    assert rims_lost(_grid(12, None), rims) == [0]
    assert rims_lost(_grid(12, (1, 1)), rims) == []


@pytest.fixture
def gm():
    import gmsh

    gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("rims")
    yield gmsh
    gmsh.finalize()


def test_the_model_rims_are_holes_and_edges_never_a_seam(gm):
    from meshpipeline.engines.gmsh import shell_adapter as SA

    occ = gm.model.occ
    plate = occ.addRectangle(0, 0, 0, 100, 60)
    occ.cut([(2, plate)], [(2, occ.addDisk(50, 30, 0, 6, 6))])
    tube = occ.addCylinder(200, 0, 0, 0, 0, 80, 20)
    occ.synchronize()
    caps = [t for _d, t in gm.model.getBoundary([(3, tube)], oriented=False)
            if gm.model.getType(2, t) == "Plane"]
    occ.remove([(3, tube)])
    occ.remove([(2, t) for t in caps], recursive=True)
    occ.synchronize()
    loops = SA._rim_loops(gm, 1.0)
    spans = sorted(round(float(np.linalg.norm(lp["points"].max(0) - lp["points"].min(0)))) for lp in loops)
    # (the plate's edge, its hole, the tube's two end circles - no seam line of the tube)
    assert len(loops) == 4
    assert spans[0] < 20 and spans[1] > 40                      # (the 12 mm hole; the others 56 mm and more)
    assert all(lp["points"].shape[1] == 3 and len(lp["faces"]) == 1 for lp in loops)



class _FakeModel:
    # (a model of straight curves: tag -> (face, start point, end point); just the calls _rim_loops makes)
    def __init__(self, curves, points):
        self.curves, self.points = curves, points
        self.occ = self

    def getEntities(self, dim):
        return [(1, c) for c in self.curves]

    def getAdjacencies(self, dim, c):
        f, a, b = self.curves[c]
        return [f], [a, b]

    def getMass(self, dim, c):
        _f, a, b = self.curves[c]
        return float(np.linalg.norm(np.subtract(self.points[b], self.points[a])))

    def getBoundary(self, dims, combined=False, oriented=True):
        f = dims[0][1]
        return [(1, c) for c, v in self.curves.items() if v[0] == f]

    def getParametrizationBounds(self, dim, c):
        return [0.0], [1.0]

    def getValue(self, dim, c, us):
        _f, a, b = self.curves[c]
        A, B = np.asarray(self.points[a], float), np.asarray(self.points[b], float)
        return np.concatenate([A + u * (B - A) for u in us]).tolist()


def test_a_free_chain_that_does_not_close_is_no_rim():
    # (SHMESH-161: a square hole - four free curves closing on themselves - is a rim; two free lines whose ends meet
    # only curves shared by two faces - a crack the mesh sews shut, as on the la_air_sk end wall - are not)
    from meshpipeline.engines.gmsh import shell_adapter as SA

    pts = {1: (0, 0, 0), 2: (10, 0, 0), 3: (10, 10, 0), 4: (0, 10, 0), 5: (50, 0, 0), 6: (50, 30, 0), 7: (55, 0, 0),
           8: (55, 30, 0)}
    curves = {1: (1, 1, 2), 2: (1, 2, 3), 3: (1, 3, 4), 4: (1, 4, 1), 5: (2, 5, 6), 6: (3, 7, 8)}

    class G:
        model = _FakeModel(curves, pts)

    loops = SA._rim_loops(G, 1.0)
    assert len(loops) == 1 and len(loops[0]["points"]) > 4
    SA.RIM_OPEN_CHAINS = True
    try:
        assert len(SA._rim_loops(G, 1.0)) == 3
    finally:
        SA.RIM_OPEN_CHAINS = False


def test_a_pinhole_far_smaller_than_an_element_is_no_lost_hole():
    # (SHMESH-161: a loop 0.05 mm across in a 1 mm mesh - faces meeting a hair apart - is sewn shut, not a hole lost)
    pins: list[int] = []
    rims = [_square(5.0, 5.05, 3), _square(4.0, 8.0)]
    assert rims_lost(_grid(12, None), rims, pins) == [1] and pins == [0]
