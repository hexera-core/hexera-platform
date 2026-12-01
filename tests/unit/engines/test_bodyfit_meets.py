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


def test_without_meets_the_stack_is_unchanged():
    V, T, bot, top = tube(90.0)
    a = PL.build(V, T, first=0.1, growth=1.2, n=5, rec={}, bare_nodes=np.isin(np.arange(len(V)), np.r_[bot, top]))
    b = PL.build(V, T, first=0.1, growth=1.2, n=5, rec={}, bare_nodes=np.isin(np.arange(len(V)), np.r_[bot, top]),
                 meets=None)
    assert np.array_equal(a.s, b.s) and np.array_equal(a.D, b.D) and a.meets is None and b.meet_rings() == []
