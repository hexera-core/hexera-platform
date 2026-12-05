# Responsibility: Verify LAD-cfd-tmp29 (a flat band tetrahedron is mended where it is by gmsh's local optimisers on the band alone, and is the cube core's stop only when they leave one) and LAD-cfd-tmp28's join order (the band sees the join in one order whatever order it came in).
# Boundaries: a stand-in for gmsh; no mesher.
from __future__ import annotations

from meshpipeline.engines.bodyfit import hexcore_band as HBD


class _Gmsh:
    def __init__(self, fixes_at: str | None, broken: str | None = None):
        self.calls: list = []
        self.flat = 2
        self.fixes_at = fixes_at
        self.broken = broken
        outer = self

        class _mesh:
            @staticmethod
            def optimize(method, force=False, niter=1, dimTags=()):
                outer.calls.append((method, list(dimTags)))
                if method == outer.broken:
                    raise RuntimeError("optimiser stopped")
                if method == outer.fixes_at:
                    outer.flat = 0

        class _model:
            mesh = _mesh
        self.model = _model


def test_a_flat_band_cell_is_mended_on_the_band_alone(monkeypatch):
    g = _Gmsh(fixes_at="Netgen", broken="Relocate3D")
    monkeypatch.setattr(HBD, "_flat_band", lambda gm, size: gm.flat)
    rec: dict = {}
    assert HBD._mend_flat(g, 1.0, 7, rec) == 0
    assert [c[0] for c in g.calls] == ["Relocate3D", "Netgen"]          # stops once none is left
    assert all(c[1] == [(3, 7)] for c in g.calls)                      # the band's volume only
    assert rec["band_flat_mend"][0]["stopped"] and rec["band_flat_mend"][1] == {"method": "Netgen", "flat_left": 0}


def test_a_flat_cell_the_optimisers_leave_is_still_counted(monkeypatch):
    g = _Gmsh(fixes_at=None)
    monkeypatch.setattr(HBD, "_flat_band", lambda gm, size: gm.flat)
    rec: dict = {}
    assert HBD._mend_flat(g, 1.0, 3, rec) == 2 and rec["band_flat_tets_left"] == 2
    assert len(g.calls) == len(HBD.FLAT_MEND_METHODS)


def test_the_join_reaches_the_band_in_one_order_whatever_order_it_came_in():
    import numpy as np
    rng = np.random.default_rng(3)
    X = rng.random((40, 3))
    T = np.array([[i, (i + 1) % 40, (i + 7) % 40] for i in range(40)])
    a = HBD.canonical_join(X, T)
    p = rng.permutation(40)
    inv = np.argsort(p)
    Tp = inv[T][rng.permutation(len(T))][:, [1, 2, 0]]           # points and triangles reordered, corners turned
    b = HBD.canonical_join(X[p], Tp)
    assert np.array_equal(a[0], b[0]) and np.array_equal(a[1], b[1])
    # the same surface: every triangle the same corners in the same turn
    def tri_set(P, TT):
        out = set()
        for t in TT:
            pts = [tuple(np.round(P[i], 12)) for i in t]
            m = pts.index(min(pts))
            out.add(tuple(pts[m:] + pts[:m]))
        return out
    assert tri_set(X, T) == tri_set(a[0], a[1])


def test_slivers_in_the_band_are_swapped_away_on_the_band_alone(monkeypatch):
    # LAD-cfd-tmp34: the band's slivers counted, Netgen's optimiser run on the band's volume alone, counted again
    g = _Gmsh(fixes_at=None)
    left = iter([5, 1])
    monkeypatch.setattr(HBD, "_slivers", lambda gm, v: next(left))
    rec: dict = {}
    assert HBD._mend_slivers(g, 4, rec) is True
    assert [c[0] for c in g.calls] == list(HBD.SLIVER_METHODS) and all(c[1] == [(3, 4)] for c in g.calls)
    assert rec["band_slivers"]["before"] == 5 and rec["band_slivers"]["after"] == 1
    assert rec["band_slivers"]["rule"] == HBD.RULE_SLIVER_MEND


def test_a_band_with_no_sliver_is_left_alone(monkeypatch):
    g = _Gmsh(fixes_at=None)
    monkeypatch.setattr(HBD, "_slivers", lambda gm, v: 0)
    rec: dict = {}
    assert HBD._mend_slivers(g, 4, rec) is False and not g.calls and rec["band_slivers"]["before"] == 0
