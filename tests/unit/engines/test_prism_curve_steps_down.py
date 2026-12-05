"""LAD-cfd-tmp27 + tmp31: the layer stack wraps round a tight convex curve at full count, and where that breaks the
face limit it steps down at those spots alone."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import prism_layers as PL


def _sphere(r: float, th: int = 24, ph: int = 16):
    import pyvista as pv
    s = pv.Sphere(radius=r, theta_resolution=th, phi_resolution=ph).triangulate().clean()
    V = np.asarray(s.points, float)
    T = np.asarray(s.faces).reshape(-1, 4)[:, 1:]
    c = V[T].mean(axis=1)
    n = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    return V, np.where((np.einsum("ij,ij->i", n, c) < 0)[:, None], T[:, [0, 2, 1]], T)


def test_the_stack_wraps_round_a_tight_curve_with_every_face_inside_the_limit():
    # a 2 mm ball under a 1.5 mm stack: its top layer (0.41 mm) is taller than FLAT_TOP of the wall's faces, but the
    # curve fans the stack out, so every column keeps it
    V, T = _sphere(2.0)
    rec: dict = {}
    st = PL.build(V, T, first=0.2, growth=1.2, n=5, rec=rec, keep_first=False)
    assert rec["nodes_flat_top_fanned"] > 0
    assert (st.s > 0).all() and st.layered.all()
    assert PL.cell_angles(st)[0].max() <= PL.FAN_FACE_MAX
    assert rec["fan_rule"] == PL.RULE_FAN_LOCAL and rec["fan_undo_nodes"] == 0


def test_where_the_curve_rule_breaks_the_limit_the_stack_steps_down_there_alone(monkeypatch):
    # a 1 mm ball, finely gridded: at its poles the triangles are slivers the curve rule still stacks on, and the faces
    # between those columns are past the limit; everywhere else the stack wraps round inside it
    V, T = _sphere(1.0, 48, 24)
    monkeypatch.setattr(PL, "FAN_LOCAL_UNDO", False)
    kept = PL.build(V, T, first=0.2, growth=1.2, n=5, rec={}, keep_first=False)
    assert (PL.cell_angles(kept)[0] > PL.FAN_FACE_MAX).sum() > 0
    monkeypatch.setattr(PL, "FAN_LOCAL_UNDO", True)
    rec: dict = {}
    st = PL.build(V, T, first=0.2, growth=1.2, n=5, rec=rec, keep_first=False)
    assert rec["fan_faces_past_before"] > 0 and rec["fan_faces_past_after"] == 0
    assert (PL.cell_angles(st)[0] > PL.FAN_FACE_MAX).sum() == 0
    assert 0 < rec["fan_undo_nodes"] < 0.25 * len(V)              # there alone
    assert rec["fan_undo_at_mm"]
    lowered = st.s < kept.s - 1e-12
    assert np.count_nonzero(lowered) < 0.25 * len(V)
    assert st.s[~lowered] == pytest.approx(kept.s[~lowered])


def test_a_step_down_that_does_not_square_the_faces_is_taken_back(monkeypatch):
    # the 2 mm ball's worst faces are skewed on the wall itself: lowering their columns would only add faces past
    V, T = _sphere(2.0)
    monkeypatch.setattr(PL, "FAN_FACE_MAX", 45.0)
    monkeypatch.setattr(PL, "FAN_LOCAL_UNDO", False)
    kept = PL.build(V, T, first=0.2, growth=1.2, n=5, rec={}, keep_first=False)
    monkeypatch.setattr(PL, "FAN_LOCAL_UNDO", True)
    rec: dict = {}
    st = PL.build(V, T, first=0.2, growth=1.2, n=5, rec=rec, keep_first=False)
    assert rec["fan_faces_past_before"] > 0 and rec["fan_undo_nodes"] == 0
    assert np.allclose(st.s, kept.s)


def _plate(n: int = 11, size: float = 10.0):
    u = np.linspace(0.0, size, n)
    X, Y = np.meshgrid(u, u, indexing="ij")
    V = np.column_stack([X.ravel(), Y.ravel(), np.zeros(n * n)])
    T = []
    for i in range(n - 1):
        for j in range(n - 1):
            p, q, r, s = i * n + j, (i + 1) * n + j, (i + 1) * n + j + 1, i * n + j + 1
            T += [(p, q, r), (p, r, s)]
    return V, np.array(T)


def test_a_spot_counts_its_layers_from_its_own_faces_not_its_thinnest_neighbour(monkeypatch):
    # LAD-cfd-tmp35: one sliver beside a node no longer decides its count - the node's own faces' mean width does
    V, T = _plate()
    V[60, 0] += 0.45                                       # an interior node moved: two of its faces near slivers
    monkeypatch.setattr(PL, "NODE_WIDTH", "min")
    w_min = PL.node_width(V, T)
    monkeypatch.setattr(PL, "NODE_WIDTH", "mean")
    w_mean = PL.node_width(V, T)
    assert w_mean[60] > 1.3 * w_min[60]
    assert np.allclose(w_mean[[0, 120]], w_min[[0, 120]], rtol=0.3)


def test_the_growth_is_lowered_before_layers_are_dropped():
    # LAD-cfd-tmp35: a 1 mm wall (width 0.71 mm, room 0.29 mm) and a 0.2 mm first layer: at 1.2 two layers fit
    # (0.2, 0.24, 0.288), at 1.1 three (0.2, 0.22, 0.242, 0.266, 0.293): the growth goes down, the first height stays
    V, T = _plate(11, 10.0)
    g, rec = PL.fit_growth(V, T, first=0.2, growth=1.2, n=5)
    assert PL.GROWTH_FLOOR <= g < 1.2 and rec["used"] == g and rec["asked"] == 1.2
    assert rec["mean_layers_used_growth"] > rec["mean_layers_asked_growth"]


def test_a_wall_that_holds_the_asked_stack_keeps_the_asked_growth():
    V, T = _plate(11, 100.0)
    g, rec = PL.fit_growth(V, T, first=0.2, growth=1.2, n=5)
    assert g == 1.2 and rec["mean_layers_used_growth"] == rec["mean_layers_asked_growth"] == 5
