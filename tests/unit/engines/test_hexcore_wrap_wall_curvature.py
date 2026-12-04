# Responsibility: Verify LAD-cfd-tmp12 - the wrap wall's curvature is read past its own faceting (a noisy flat panel
# keeps the wall cell, a true curve keeps its radius, a sharp edge its raw turn).
# Boundaries: cad/alpha_wrap/remesh.smoothed_turn / size_field on synthetic triangle grids; mmgs is not run.
from __future__ import annotations

import numpy as np
import pytest

# #
# LAD-cfd-tmp12: the wrap wall's curvature read past its own faceting
# #

def _grid(n: int, h: float, z):
    xs = np.arange(n + 1) * h
    X, Y = np.meshgrid(xs, xs, indexing="ij")
    V = np.column_stack([X.ravel(), Y.ravel(), z(X.ravel(), Y.ravel())])
    idx = np.arange((n + 1) ** 2).reshape(n + 1, n + 1)
    a, b, c, d = idx[:-1, :-1].ravel(), idx[1:, :-1].ravel(), idx[1:, 1:].ravel(), idx[:-1, 1:].ravel()
    F = np.concatenate([np.column_stack([a, b, c]), np.column_stack([a, c, d])])
    return V, F


def test_faceting_noise_on_a_flat_panel_is_not_read_as_curvature():
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap.mesh_ops import areas
    rng = np.random.default_rng(1)
    V, F = _grid(40, 1.0, lambda x, y: 0.0 * x)
    V[:, 2] = rng.uniform(-0.12, 0.12, len(V))           # a skin faceted at its own scale, flat on the whole
    adj, ang, dc = RM._adjacency(V, F)
    smooth, dist, rings = RM.smoothed_turn(V, F, adj, ang, areas(V, F), scale=RM.CURV_SMOOTH_SHARE * 10.0)
    assert rings >= 3 and dist is not None
    raw_radius = float(np.median(dc / np.maximum(ang, 1e-9)))
    read_radius = float(np.median(dist / np.maximum(smooth, 1e-9)))
    assert read_radius > 4.0 * raw_radius, "the facets' own turn is no longer a tight curve"


def test_a_true_curve_keeps_its_radius():
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap.mesh_ops import areas
    R = 20.0
    V, F = _grid(40, 0.5, lambda x, y: R - np.sqrt(R ** 2 - (x - 10.0) ** 2))   # a cylinder of radius 20 along y
    adj, ang, _dc = RM._adjacency(V, F)
    smooth, dist, _rings = RM.smoothed_turn(V, F, adj, ang, areas(V, F), scale=RM.CURV_SMOOTH_SHARE * 4.0)
    C = V[F].mean(axis=1)
    across = np.abs(C[adj[:, 0], 0] - C[adj[:, 1], 0]) > 0.2
    inner = across & (np.abs(C[adj[:, 0], 0] - 10.0) < 6.0)
    assert np.median(dist[inner] / smooth[inner]) == pytest.approx(R, rel=0.15)


def test_a_sharp_edge_keeps_its_raw_turn():
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap.mesh_ops import areas
    V, F = _grid(20, 1.0, lambda x, y: np.where(x > 10.0, (x - 10.0) * 1.5, 0.0))   # a 56 degree crease
    adj, ang, _dc = RM._adjacency(V, F)
    smooth, _d, _r = RM.smoothed_turn(V, F, adj, ang, areas(V, F), scale=5.0)
    sharp = ang > np.radians(RM.SHARP_DEG)
    assert sharp.any() and np.allclose(smooth[sharp], ang[sharp])


def test_the_wrap_wall_s_size_field_keeps_a_noisy_flat_panel_at_the_wall_cell():
    from meshpipeline.cad.alpha_wrap import remesh as RM
    rng = np.random.default_rng(2)
    V, F = _grid(60, 1.0, lambda x, y: 0.0 * x)
    V[:, 2] = rng.uniform(-0.08, 0.08, len(V))
    sv, _lim, rec = RM.size_field(V, F, hmax=8.0, hmin=0.4, thin_floor=0.5)
    assert rec["curvature_rings"] >= 1
    assert rec["area_by_reason"]["panel"] > 0.5 and float(np.median(sv)) > 4.0
