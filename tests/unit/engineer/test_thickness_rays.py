# Responsibility: THE SCENE'S THICKNESS RAYS (18 Dec): the sieve finds the same hits as the plain test, and no ray goes
#   through the full test against every triangle (71 of the 99 s of a 255-face part's first reading).
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engineer import gmsh_facts as GF


def _plain(o, d, a, b, c, eps):
    """Moller-Trumbore, one ray at a time."""
    near, count = np.full(len(o), np.inf), np.zeros(len(o), dtype=np.int64)
    e1, e2 = b - a, c - a
    for i in range(len(o)):
        p = np.cross(d[i], e2)
        det = (p * e1).sum(axis=1)
        ok = np.abs(det) > 1e-14
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        s = o[i] - a
        u = (s * p).sum(axis=1) * inv
        q = np.cross(s, e1)
        v = (q * d[i]).sum(axis=1) * inv
        t = (e2 * q).sum(axis=1) * inv
        hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > eps)
        near[i], count[i] = (t[hit].min() if hit.any() else np.inf), hit.sum()
    return near, count


def _ball(n: int, size: float, at: float):
    """A closed ball of triangles (n rings), its points at `at`."""
    th, ph = np.meshgrid(np.linspace(0, np.pi, n), np.linspace(0, 2 * np.pi, 2 * n), indexing="ij")
    p = np.stack([np.sin(th) * np.cos(ph), np.sin(th) * np.sin(ph), np.cos(th)], axis=-1) * size + at
    q = np.stack([p[:-1, :-1], p[1:, :-1], p[1:, 1:], p[:-1, 1:]], axis=2).reshape(-1, 4, 3)
    return np.concatenate([q[:, [0, 1, 2]], q[:, [0, 2, 3]]]).transpose(1, 0, 2)


@pytest.mark.parametrize("size, at", [(1.0, 0.0), (900.0, 4000.0), (0.004, 0.0)])
def test_the_same_hits_as_the_plain_test(size, at):
    a, b, c = _ball(14, size, at)
    rng = np.random.default_rng(3)
    pick = rng.integers(0, len(a), 120)
    o = (a[pick] + b[pick] + c[pick]) / 3.0
    d = rng.normal(size=(120, 3))
    d /= np.linalg.norm(d, axis=1)[:, None]
    near, count = GF.ray_hits(o, d, a, b, c, eps=size * 1e-6)
    want_near, want_count = _plain(o, d, a, b, c, size * 1e-6)
    assert count.sum() > 30 and (count == want_count).all()
    assert (np.isfinite(near) == np.isfinite(want_near)).all()
    hit = np.isfinite(near)
    assert np.allclose(near[hit], want_near[hit], rtol=1e-9)


def test_no_ray_goes_through_the_full_test_with_every_triangle(monkeypatch):
    a, b, c = _ball(60, 1.0, 0.0)
    o = (a[:400] + b[:400] + c[:400]) / 3.0
    d = -o / np.linalg.norm(o, axis=1)[:, None]
    largest, real = [0], np.cross

    def cross(x, y, *args, **kw):
        out = real(x, y, *args, **kw)
        largest[0] = max(largest[0], out.size // 3)
        return out
    monkeypatch.setattr(GF.np, "cross", cross)
    GF.ray_hits(o, d, a, b, c, eps=1e-6)
    assert largest[0] < 0.05 * len(o) * len(a), f"{largest[0]} of {len(o) * len(a)} pairs crossed"
