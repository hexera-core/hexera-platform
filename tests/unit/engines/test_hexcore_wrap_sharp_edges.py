# Responsibility: Verify LAD-cfd-tmp18 - a wrapped skin gets the file's sharp edges and the lines where its parts meet
# back as rows of edges lying on them, closed and uncrossed.
# Boundaries: cad/alpha_wrap/features (and the projection before it) on synthetic skins; no mesher runs.
from __future__ import annotations

import itertools

import numpy as np
import pytest


def _box(lo, hi):
    V = np.array(list(itertools.product(*zip(lo, hi))), float)
    return V[np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6],
                       [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]])]


def _sphere(level: int):
    pv = pytest.importorskip("pyvista")
    s = pv.Icosphere(radius=1.0, nsub=level)
    return np.asarray(s.points, float), np.asarray(s.faces).reshape(-1, 4)[:, 1:].astype(np.int64)


def _closed(F) -> bool:
    e = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    _u, c = np.unique(e, axis=0, return_counts=True)
    return bool((c == 2).all())


def _to_skin(points, V, F) -> np.ndarray:
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    return SurfaceDistance(V[F], 0.01).query(points)[0]


def _edge_samples(lo, hi, n=40, trim=0.15):
    """Points along the 12 edges of the box lo..hi, away from its corners."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    out = []
    t = np.linspace(trim, 1 - trim, n)
    for ax in range(3):
        o = [i for i in range(3) if i != ax]
        for a, b in itertools.product((lo[o[0]], hi[o[0]]), (lo[o[1]], hi[o[1]])):
            P = np.zeros((n, 3))
            P[:, ax] = lo[ax] + t * (hi[ax] - lo[ax])
            P[:, o[0]], P[:, o[1]] = a, b
            out.append(P)
    return np.concatenate(out)


def test_the_patches_split_at_sharp_edges_and_between_parts_whichever_way_a_part_is_wound():
    from meshpipeline.cad.alpha_wrap import features as FE
    T = np.concatenate([_box((0, 0, 0), (1, 1, 1)), _box((2, 0, 0), (3, 1, 1))[:, ::-1]])
    lab = FE.cad_patches(T)
    assert len(np.unique(lab)) == 12                       # six faces each, wound either way
    assert all(len(np.unique(lab[2 * k:2 * k + 2])) == 1 for k in range(12))


def test_a_rounded_wrap_of_a_cube_gets_its_twelve_edges_back():
    from meshpipeline.cad.alpha_wrap import features as FE
    from meshpipeline.cad.alpha_wrap.project import project_back
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    V, F = _sphere(5)
    # the wrap of the cube -1..1: a rounded box standing 0.02 off its faces, its edges rounded by about 0.15
    p = 10.0
    V = 1.02 * V / (np.abs(V) ** p).sum(axis=1, keepdims=True) ** (1.0 / p)
    T = _box((-1, -1, -1), (1, 1, 1))
    wet = np.ones(len(T), bool)
    Vp, _rec = project_back(V, F, T, wet, 0.02)
    E = _edge_samples((-1, -1, -1), (1, 1, 1))
    before = _to_skin(E, Vp, F)
    V2, F2, parent, rec = FE.recover(Vp, F, T, wet, reach=0.3)
    after = _to_skin(E, V2, F2)
    assert np.percentile(before, 50) > 0.03, (before.max(), after.max(), rec)  # the rounded edges
    assert np.percentile(after, 90) < 0.01 and rec["edge_points"] > 0 and rec["rule"] == FE.RULE
    assert _closed(F2) and len(parent) == len(F2) and not len(wall_crossings(V2, F2))
    # every skin point still on (or very near) the cube
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    assert np.percentile(SurfaceDistance(T, 0.05).query(V2)[0], 99) < 0.03


def test_a_fin_through_a_plate_gets_a_clean_junction_line():
    pv = pytest.importorskip("pyvista")
    from meshpipeline.cad.alpha_wrap import features as FE
    from meshpipeline.cad.alpha_wrap.project import project_back
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    # two separate parts: a plate and a fin standing through it; the skin is the union's level set, a little outside
    plate, fin = ((-1.0, -1.0, -0.3), (1.0, 1.0, 0.0)), ((-0.1, -0.5, -0.2), (0.1, 0.5, 0.8))

    def sd_box(P, lo, hi):
        c, h = 0.5 * (np.asarray(lo) + hi), 0.5 * (np.asarray(hi) - lo)
        q = np.abs(P - c) - h
        return np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0)
    g = pv.ImageData(dimensions=(91, 91, 61), spacing=(0.025, 0.025, 0.025), origin=(-1.125, -1.125, -0.45))
    P = np.asarray(g.points)
    g.point_data["d"] = np.minimum(sd_box(P, *plate), sd_box(P, *fin)) - 0.015
    s = g.contour([0.0], scalars="d").triangulate().clean()
    V, F = np.asarray(s.points, float), np.asarray(s.faces).reshape(-1, 4)[:, 1:].astype(np.int64)
    T = np.concatenate([_box(*plate), _box(*fin)])
    C = T.mean(axis=1)
    # the faces inside the other part are not wetted
    wet = ~((sd_box(C, *plate) < -1e-9) | (sd_box(C, *fin) < -1e-9))
    Vp, _rec = project_back(V, F, T, wet, 0.015)
    y = np.linspace(-0.4, 0.4, 30)
    J = np.concatenate([np.column_stack([np.full(30, x), y, np.zeros(30)]) for x in (-0.1, 0.1)])
    before = _to_skin(J, Vp, F)
    V2, F2, _parent, rec = FE.recover(Vp, F, T, wet, reach=0.1)
    after = _to_skin(J, V2, F2)
    assert np.percentile(after, 90) < 0.004 < np.percentile(before, 90), (before.max(), after.max(), rec)
    assert _closed(F2) and not len(wall_crossings(V2, F2))


def test_a_skin_with_no_sharp_edge_near_is_left_as_it_is():
    from meshpipeline.cad.alpha_wrap import features as FE
    V, F = _sphere(3)
    pv = pytest.importorskip("pyvista")
    ball = pv.Icosphere(radius=1.0, nsub=4)
    T = np.asarray(ball.points)[np.asarray(ball.faces).reshape(-1, 4)[:, 1:]]
    V2, F2, parent, rec = FE.recover(V, F, T, np.ones(len(T), bool), reach=0.1)
    assert len(F2) == len(F) and np.array_equal(parent, np.arange(len(F))) and rec.get("edge_points", 0) == 0
