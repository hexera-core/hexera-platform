# Responsibility: Verify hex core on parts made of several solids (a hub and its blades): the narrowest width read on the wall the fused body keeps (PLAN-cfd-9).
# Boundaries: pure functions and small triangle sets only; no mesher runs.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import staging as S


def _box(lo, hi, n: int = 6) -> np.ndarray:
    """A closed box as triangles (each face an n x n grid, normals out), metres."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    out = []
    g = np.linspace(0.0, 1.0, n + 1)
    for ax in range(3):
        u, v = [a for a in range(3) if a != ax]
        for side, sgn in ((lo[ax], -1.0), (hi[ax], 1.0)):
            for i in range(n):
                for j in range(n):
                    def pt(a, b, _u=u, _v=v, _ax=ax, _side=side):
                        p = np.zeros(3)
                        p[_ax] = _side
                        p[_u] = lo[_u] + a * (hi[_u] - lo[_u])
                        p[_v] = lo[_v] + b * (hi[_v] - lo[_v])
                        return p
                    a0, a1, b0, b1 = g[i], g[i + 1], g[j], g[j + 1]
                    q = [pt(a0, b0), pt(a1, b0), pt(a1, b1), pt(a0, b1)]
                    for t in ((q[0], q[1], q[2]), (q[0], q[2], q[3])):
                        nrm = np.cross(t[1] - t[0], t[2] - t[0])
                        out.append(t if float(nrm[ax]) * sgn > 0 else (t[0], t[2], t[1]))
    return np.asarray(out, float)


def test_one_solid_reads_its_thickness_as_before():
    plate = _box([0, 0, 0], [0.1, 0.004, 0.1])
    w = S.narrowest_width(plate, samples=800)
    assert w == pytest.approx(0.004, rel=0.05)


def test_a_blade_sunk_into_its_hub_reads_the_blade_not_the_overlap():
    """The 6-blade impeller of 1 Dec: hub and blades are separate solids passing into each other; the chords between a
    blade face inside the hub and the hub's face read micrometres and set the wall cell. Only the fused wall counts."""
    hub = _box([0, 0, 0], [0.1, 0.1, 0.1])
    # a 10 mm root pad sunk 0.2 mm into the hub's face over the whole face (the overlap is a quarter of the area)
    blade = _box([0.0, 0.0, 0.0998], [0.1, 0.1, 0.1098])
    both = np.vstack([hub, blade])
    w = S.narrowest_width(both, samples=3000)
    assert w is not None and w > 0.008


def test_two_solids_face_to_face_are_a_contact_not_a_gap():
    """A blade drawn on the hub's face (touching, a few micrometres apart as the tessellations fall): no width there."""
    hub = _box([0, 0, 0], [0.1, 0.1, 0.1])
    blade = _box([0.0, 0.0, 0.100003], [0.1, 0.1, 0.110003])
    w = S.narrowest_width(np.vstack([hub, blade]), samples=3000)
    assert w is not None and w > 0.008


def test_a_real_gap_between_two_solids_still_counts():
    a = _box([0, 0, 0], [0.1, 0.1, 0.1])
    b = _box([0.103, 0, 0], [0.2, 0.1, 0.1])                    # 3 mm apart: the flow goes through
    w = S.narrowest_width(np.vstack([a, b]), samples=4000)
    assert w is not None and w == pytest.approx(0.003, rel=0.1)


def test_solids_are_told_apart_and_turned_outward():
    a = _box([0, 0, 0], [1, 1, 1], n=1)
    b = _box([2, 0, 0], [3, 1, 1], n=1)[:, ::-1]                  # wound inward
    t = np.vstack([a, b])
    comp = S.solid_of(t)
    assert len(set(comp[:12].tolist())) == 1 and len(set(comp[12:].tolist())) == 1 and comp[0] != comp[12]
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    out = n * S.outward_signs(t, n, comp)[:, None]
    c = t.mean(axis=1)
    centre = np.where(comp[:, None] == comp[0], [0.5, 0.5, 0.5], [2.5, 0.5, 0.5])
    assert (np.einsum("ij,ij->i", out, c - centre) > 0).all()
