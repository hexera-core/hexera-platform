"""prism_layers.build(meets=): THE STACK MEETS ANOTHER BOUNDARY PLANE - the wall's layers run into an opening's plane
(the rim keeps its stack, grown inside the plane) instead of tapering to the rim."""
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import prism_layers as PL


def tube(alpha_deg: float, R: float = 10.0, L: float = 12.0, nt: int = 48, nz: int = 10):
    """A tube open at z = 0 and z = L (mm) whose wall leaves the z = 0 plane at `alpha_deg` measured through the fluid
    (90 a plain tube, under 90 a converging nozzle exit: the fluid in the acute wedge), triangles facing into the
    fluid. Returns (V, T, bottom rim nodes, top rim nodes)."""
    a = math.radians(alpha_deg)
    z = np.linspace(0.0, L, nz + 1)
    r = R - z / math.tan(a) if alpha_deg != 90 else np.full_like(z, R)
    th = np.linspace(0, 2 * math.pi, nt, endpoint=False)
    V = np.array([[ri * math.cos(t), ri * math.sin(t), zi] for zi, ri in zip(z, r, strict=True) for t in th])
    T = []
    for i in range(nz):
        for j in range(nt):
            p, q = i * nt + j, i * nt + (j + 1) % nt
            T += [[p, q, q + nt], [p, q + nt, p + nt]]
    T = np.array(T)
    # turned into the fluid (towards the axis)
    c = V[T].mean(axis=1)
    nrm = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    out = np.einsum("ij,ij->i", nrm, np.c_[c[:, 0], c[:, 1], np.zeros(len(c))]) > 0
    T[out] = T[out][:, ::-1]
    return V, T, np.arange(nt), np.arange(nz * nt, (nz + 1) * nt)


def build(alpha):
    V, T, bot, top = tube(alpha)
    rec: dict = {}
    meets = [{"nodes": bot, "normal": [0, 0, -1], "origin": [0, 0, 0]},
             {"nodes": top, "normal": [0, 0, 1], "origin": [0, 0, float(V[:, 2].max())]}]
    st = PL.build(V, T, first=0.1, growth=1.2, n=5, rec=rec, meets=meets)
    return V, st, rec, bot


@pytest.mark.parametrize("alpha", [90.0, 60.0, 30.0])
def test_the_stack_runs_into_the_opening_plane_at_90_60_and_30_degrees(alpha):
    V, st, rec, bot = build(alpha)
    assert rec["meet_nodes"] == 2 * len(bot) and rec["meet_nodes_out_of_cone"] == 0
    # every rim node keeps a stack, its column inside the plane
    assert (st.s[bot] > 0).all()
    assert np.abs(st.D[bot, 2]).max() < 1e-12
    P = st.points()
    ring = st.meet_rings()[0]
    assert len(ring) == 1
    assert np.abs(P[ring[0], 2]).max() < 1e-9
    rad = np.hypot(P[ring[0], 0], P[ring[0], 1])
    assert (rad < np.hypot(V[bot, 0], V[bot, 1]) - 1e-6).all()
    # nothing through the opening: every point of the stack on the fluid side of z = 0
    assert P[:, 2].min() > -1e-9
    # the prism sides on the rim are in the plane: every point of the rim's columns has z = 0
    cols = st.meet_points()[0]
    assert np.abs(P[cols, 2]).max() < 1e-9
    # the filler surface is sound: no crossing, and the stack's prisms all good
    Pf, F = st.filler_surface()
    assert len(PL.crossing_triangles(Pf, F)) == 0
    ids = st.column_ids()
    tl = np.where(st.layered)[0]
    for k in range(st.n):
        assert PL._prism_ok(P[ids[st.T[tl], k]], P[ids[st.T[tl], k + 1]]).all()


def test_a_wall_meeting_the_plane_too_shallow_for_the_cone_tapers_to_its_rim():
    _V, st, rec, bot = build(15.0)
    assert rec["meet_nodes_out_of_cone"] >= len(bot)
    assert (st.s[bot] == 0).all()


def test_a_ring_is_simple_unless_it_crosses_itself_or_another_or_repeats_a_point():
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    sq = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], float)
    inner = 0.5 + 0.25 * (sq - 0.5)
    P = np.vstack([sq, inner, sq + [0.5, 0.0, 0.0]])
    z = [0, 0, 1]
    assert IM.rings_simple(P, [np.arange(4)], z)
    assert IM.rings_simple(P, [np.arange(4), np.arange(4, 8)], z)              # a ring with a hole
    assert not IM.rings_simple(P, [np.array([0, 2, 1, 3])], z)                  # a bow tie
    assert not IM.rings_simple(P, [np.arange(4), np.arange(8, 12)], z)         # two rings crossing
    assert not IM.rings_simple(P, [np.array([0, 1, 2, 0, 3])], z)              # a point used twice
    assert not IM.rings_simple(P, [np.arange(4), np.arange(4)], z)


def test_a_met_cap_whose_ring_crosses_goes_back_to_its_staged_cap_before_gmsh_sees_it(monkeypatch):
    """gmsh can hang meshing a crossed ring (a lab cap on 00294116 ran 20 minutes): such a cap is never handed to
    cap_inside_rings; it closes with its staged triangles, its rim bare, and the record names it."""
    pytest.importorskip("gmsh")
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    V, T, bot, top = tube(90.0)
    zt = float(V[:, 2].max())
    X = np.vstack([V, [[0.0, 0.0, 0.0], [0.0, 0.0, zt]]])
    cb, ct = len(V), len(V) + 1
    capb = np.array([[cb, bot[j], bot[(j + 1) % len(bot)]] for j in range(len(bot))])   # facing +z, into the fluid
    capt = np.array([[ct, top[(j + 1) % len(top)], top[j]] for j in range(len(top))])   # facing -z
    allT = np.vstack([T, capb, capt])
    grp = np.r_[np.zeros(len(T), int), np.ones(len(capb), int), np.full(len(capt), 2)]
    remap = np.r_[np.arange(len(V)), -1, -1]
    real = IM.rings_simple
    monkeypatch.setattr(IM, "rings_simple", lambda P, loops, nrm: False if nrm[2] < 0 else real(P, loops, nrm))
    meshed = []
    real_cap = IM.cap_inside_rings
    monkeypatch.setattr(IM, "cap_inside_rings", lambda P, loops, nrm: meshed.append(list(nrm)) or real_cap(P, loops, nrm))
    rec: dict = {}
    stack, _P, _F, cap_keys, _capof = IM._stack_and_caps(X, allT, grp, 2, V, T, remap, 0.1, 1.2, 5, rec)
    assert rec["caps_ring_crossed_kept_staged"] == [0]
    assert "caps_crossed_kept_staged" not in rec and "rim_in_plane_undone" not in rec
    assert rec["caps_met_in_plane"] == 1
    assert meshed and all(nrm[2] > 0 for nrm in meshed)                          # the bottom (port 0) never meshed
    assert (stack.s[bot] == 0).all() and (stack.s[top] > 0).all()
    assert sorted(set(cap_keys.values())) == [1, 2]


def test_plan_scale_bare_nodes_closing_and_meets_work_together():
    """The wrapped external path passes plan_scale= and bare_nodes=, the internal path closing= and meets=: one call
    with all four keeps each rule - the met rim keeps its stack in the plane, bare nodes stay bare, the capped half
    stays capped, and the filler surface does not cross."""
    V, T, bot, top = tube(90.0)
    nV = len(V)
    zt = float(V[:, 2].max())
    capt = np.array([[nV, top[(j + 1) % len(top)], top[j]] for j in range(len(top))])
    bare = np.isin(np.arange(nV), top)
    mid = 5 * 48 + 7
    bare[mid] = True
    scale = np.where(V[:, 0] > 0, 0.5, 1.0)
    rec: dict = {}
    st = PL.build(V, T, first=0.1, growth=1.2, n=5, rec=rec, plan_scale=scale, bare_nodes=bare,
                  closing=(np.array([[0.0, 0.0, zt]]), capt),
                  meets=[{"nodes": bot, "normal": [0, 0, -1], "origin": [0, 0, 0]}])
    assert rec["meet_nodes"] == len(bot) and len(st.meet_rings()) == 1
    assert (st.s[bot] > 0).all() and (st.s[top] == 0).all() and st.s[mid] == 0
    assert st.s[V[:, 0] > 0].max() <= 0.5 + 1e-12
    P = st.points()
    assert np.abs(P[st.meet_points()[0], 2]).max() < 1e-9
    Pf, F = st.filler_surface()
    assert len(PL.crossing_triangles(Pf, F)) == 0


def test_without_meets_the_stack_is_unchanged():
    V, T, bot, top = tube(90.0)
    a = PL.build(V, T, first=0.1, growth=1.2, n=5, rec={}, bare_nodes=np.isin(np.arange(len(V)), np.r_[bot, top]))
    b = PL.build(V, T, first=0.1, growth=1.2, n=5, rec={}, bare_nodes=np.isin(np.arange(len(V)), np.r_[bot, top]),
                 meets=None)
    assert np.array_equal(a.s, b.s) and np.array_equal(a.D, b.D) and a.meets is None and b.meet_rings() == []
