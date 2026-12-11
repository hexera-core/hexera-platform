# Responsibility: Pin VER-mark34 (11 Dec): the local re-mesh's surface pass cuts a triangle into four like it where half its size is wanted (rows stay rows), fits the triangles beside them, never touches the patch's own edge; its plain-float triangle maths gives numpy's numbers; and the seam mend leaves a result that needs nothing as it was.
# Boundaries: the surface patch class alone, on a flat sheet with no CAD; no gmsh, no model.
from __future__ import annotations

import math

import numpy as np

from meshpipeline.engines.gmsh import fea_region_tools as RT


def _sheet(n: int = 8):
    """An n x n sheet of unit squares, each cut in two: (points, triangles)."""
    xs, ys = np.meshgrid(np.arange(n + 1.0), np.arange(n + 1.0), indexing="ij")
    P = np.c_[xs.ravel(), ys.ravel(), np.zeros((n + 1) ** 2)]
    T = []
    for i in range(n):
        for j in range(n):
            a, b, c, d = i * (n + 1) + j, (i + 1) * (n + 1) + j, (i + 1) * (n + 1) + j + 1, i * (n + 1) + j + 1
            T += [[a, b, c], [a, c, d]]
    return P, np.array(T)


def _area(P, T):
    return 0.5 * np.linalg.norm(np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]]), axis=1)


def test_half_the_size_wanted_cuts_each_triangle_into_four_like_it():
    P, T = _sheet()
    pa = RT._Patch(P, T, np.ones(len(T), int), np.zeros(len(P), bool), None, lambda X: np.full(len(X), 0.5), set())
    red = pa.seed()
    Q, T2, _tags = pa.result()
    assert red > 60 and RT._sheet_ok(T2)
    a = _area(Q, T2)
    assert a.sum() == np.float64(64.0) or math.isclose(float(a.sum()), 64.0, rel_tol=1e-12)
    # no triangle turned over, none thinner than the fitting cuts make (half a right triangle)
    n = np.cross(Q[T2[:, 1]] - Q[T2[:, 0]], Q[T2[:, 2]] - Q[T2[:, 0]])[:, 2]
    assert (n > 0).all()
    # the inside is the old pattern at half the size: most triangles a quarter of the old half square
    assert np.isclose(a, 0.125).mean() > 0.7
    # the sheet's own edge is as it was: no node added on it
    on_edge = (Q[:, 0] == 0) | (Q[:, 0] == 8) | (Q[:, 1] == 0) | (Q[:, 1] == 8)
    assert int(on_edge.sum()) == 32
    # the size already there: nothing is cut
    pb = RT._Patch(P, T, np.ones(len(T), int), np.zeros(len(P), bool), None, lambda X: np.full(len(X), 1.0), set())
    assert pb.seed() == 0 and len(pb.result()[1]) == len(T)


def test_a_kept_edge_is_never_cut():
    P, T = _sheet(4)
    kept = {(6, 12)}                                         # one inside edge a kept element stands on
    pa = RT._Patch(P, T, np.ones(len(T), int), np.zeros(len(P), bool), None, lambda X: np.full(len(X), 0.5), kept)
    pa.seed()
    _Q, T2, _tags = pa.result()
    e = np.sort(np.concatenate([T2[:, [0, 1]], T2[:, [1, 2]], T2[:, [2, 0]]]), axis=1)
    assert ((e[:, 0] == 6) & (e[:, 1] == 12)).sum() == 2 and RT._sheet_ok(T2)


def test_the_plain_float_triangle_maths_gives_the_same_numbers():
    rng = np.random.default_rng(3)
    pa = RT._Patch.__new__(RT._Patch)
    for _ in range(300):
        a, b, c = rng.normal(size=(3, 3))
        n = np.cross(b - a, c - a)
        assert np.allclose(pa._normal(a, b, c), n / np.linalg.norm(n), atol=1e-12)

        def ang(p, q, r):
            u, w = q - p, r - p
            return math.degrees(math.acos(max(-1.0, min(1.0, float(u @ w) / float(np.linalg.norm(u) * np.linalg.norm(w))))))
        assert math.isclose(pa._min_angle(a, b, c), min(ang(a, b, c), ang(b, c, a), ang(c, a, b)), abs_tol=1e-9)


def test_a_result_that_holds_its_shape_is_left_as_it_was():
    class _M:
        elements = np.zeros((0, 4), np.int64)
    res = RT.ToolResult(True, _M(), measured={"worst_shape": [0.4, 0.5]})
    assert RT._seam_mend(None, res, 0.3) is res
