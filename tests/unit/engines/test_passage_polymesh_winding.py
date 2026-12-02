# Responsibility: Verify the passage measure beside a mesh takes a polyMesh wall's own winding (out of the fluid) instead of a vote.
# The CAD-fitted mesh of 131564 (lab bfg6, 2026-11-30) read 0.0 cells across: 95% of its wall points sat in a
# finely meshed band whose normals leaned toward the interior point, the vote turned the wall the wrong way and no
# chord read anything. An annulus whose inner wall is meshed much finer than its outer wall is turned the same way and
# reads its solid core instead of its gap.
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines import passage as PA

_A, _B, _L = 0.010, 0.012, 0.06            # inner and outer radius, length (metres): a 2 mm gap


def _annulus(n_inner: int = 96, n_outer: int = 24, n_z: int = 13):
    """The closed boundary of the fluid between two coaxial tubes, every triangle wound OUT of the fluid (as a
    polyMesh boundary is): (points, triangles, wall triangles). The inner tube is meshed n_inner / n_outer times
    finer round its circumference, so its points outnumber the outer tube's."""
    pts: list = []
    tris: list = []
    wall: list = []

    def ring(r, n, z):
        return [len(pts) + k for k in range(n)], [pts.append((r * math.cos(2 * math.pi * k / n),
                                                             r * math.sin(2 * math.pi * k / n), z))
                                                  for k in range(n)]

    zs = np.linspace(0.0, _L, n_z)
    for r, n, out in ((_B, n_outer, True), (_A, n_inner, False)):
        rings = [ring(r, n, z)[0] for z in zs]
        for j in range(n_z - 1):
            for i in range(n):
                a, b = rings[j][i], rings[j][(i + 1) % n]
                c, d = rings[j + 1][(i + 1) % n], rings[j + 1][i]
                # (a, b, c) turns counter-clockwise round the axis and up: its normal points away from the axis
                f = [[a, b, c], [a, c, d]] if out else [[a, c, b], [a, d, c]]
                tris += f
                wall += f
        if out:
            outer_ends = (rings[0], rings[-1])
        else:
            inner_ends = (rings[0], rings[-1])
    # the two annular ends (the openings), wound out of the fluid: -z at z = 0, +z at z = L
    for end, sign in ((0, -1.0), (1, 1.0)):
        o, i_ = outer_ends[end], inner_ends[end]
        po = np.asarray([pts[k] for k in o])
        pi = np.asarray([pts[k] for k in i_])
        for k in range(len(i_)):
            # each inner edge joined to the outer point nearest its middle
            m = 0.5 * (pi[k] + pi[(k + 1) % len(i_)])
            j = int(np.argmin(np.linalg.norm(po - m, axis=1)))
            t = [i_[k], i_[(k + 1) % len(i_)], o[j]]
            n = np.cross(np.subtract(pts[t[1]], pts[t[0]]), np.subtract(pts[t[2]], pts[t[0]]))
            tris.append(t if n[2] * sign > 0 else [t[0], t[2], t[1]])
        for j in range(len(o)):
            # each outer edge joined to the inner point nearest its middle
            m = 0.5 * (po[j] + po[(j + 1) % len(o)])
            k = int(np.argmin(np.linalg.norm(pi - m, axis=1)))
            t = [o[j], o[(j + 1) % len(o)], i_[k]]
            n = np.cross(np.subtract(pts[t[1]], pts[t[0]]), np.subtract(pts[t[2]], pts[t[0]]))
            tris.append(t if n[2] * sign > 0 else [t[0], t[2], t[1]])
    P = np.asarray(pts, dtype=float)
    W = np.asarray(wall, dtype=np.int64)
    used = np.unique(W)
    remap = np.full(len(P), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    return P, np.asarray(tris, dtype=np.int64), (P[used], remap[W])


def test_a_polymesh_wall_is_read_as_wound_not_by_a_vote():
    pytest.importorskip("pyvista")
    pytest.importorskip("vtk")
    P, F, wall = _annulus()
    voted = PA.passage_of_surface(P, F, wall=wall, max_points=0)
    wound = PA.passage_of_surface(P, F, wall=wall, max_points=0, oriented=True)
    # the vote: the inner tube's points outnumber the outer's and lean toward the interior point - the wall is turned
    # the wrong way and the chords read the solid core (its 10 mm radius), not the 2 mm gap
    assert voted["passage_radius"]["median"] > 3.0 * (_B - _A)
    # as wound: half the 2 mm gap at the wall
    assert wound["passage_radius"]["median"] == pytest.approx(0.5 * (_B - _A), rel=0.15)
    assert wound["passage_radius"]["p05"] > 0.3 * (_B - _A)


def test_a_coarse_copy_is_wound_as_the_wall_it_copies():
    P, F, (wp, wf) = _annulus()
    flipped = wf[:, [0, 2, 1]]
    again = PA.wind_like(wp, flipped, wp, wf)
    assert np.array_equal(again, wf)


def test_the_measure_beside_a_mesh_takes_the_polymesh_winding():
    assert PA.POLYMESH_ORIENTED is True
