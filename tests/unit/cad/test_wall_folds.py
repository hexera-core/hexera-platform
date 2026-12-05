# Responsibility: WALL-tmp37 - a triangle folded flat onto its neighbour or a needle is found, named by place, mended
# where it is, and never handed on: the wall's checks fail on one left, and a graft that leaves one is not used.
"""Flat folds and needles on the wall (cad/alpha_wrap/folds.py, gate.checks, stage._graft)."""
from __future__ import annotations

import numpy as np
import pytest


def _flanged_cylinder(n: int = 48) -> tuple[np.ndarray, np.ndarray]:
    """A closed cylinder (radius 5, 20 long) with a ring flange (radius 8, 2 thick) at z 10..12: two flat ring faces
    meeting the cylinder at sharp inside corners and the flange's rim at sharp outer edges."""
    prof = [(5.0, 0.0), (5.0, 3.0), (5.0, 6.0), (5.0, 10.0), (6.5, 10.0), (8.0, 10.0), (8.0, 12.0), (6.5, 12.0),
            (5.0, 12.0), (5.0, 16.0), (5.0, 20.0)]
    th = np.linspace(0.0, 2 * np.pi, n, endpoint=False)
    V = [[r * np.cos(t), r * np.sin(t), z] for r, z in prof for t in th]
    V += [[0.0, 0.0, 0.0], [0.0, 0.0, 20.0]]
    V = np.array(V)
    bot, top = len(V) - 2, len(V) - 1
    F = []
    for i in range(len(prof) - 1):
        for j in range(n):
            a, b = i * n + j, i * n + (j + 1) % n
            c, d = a + n, b + n
            F += [(a, b, d), (a, d, c)]
    last = (len(prof) - 1) * n
    for j in range(n):
        F.append((bot, (j + 1) % n, j))
        F.append((top, last + j, last + (j + 1) % n))
    F = np.array(F, np.int64)
    from meshpipeline.cad.alpha_wrap.mesh_ops import volumes
    if volumes(V, F).sum() < 0:
        F = F[:, ::-1].copy()
    return V, F


def _edge_on_ring_face(V, F):
    """An edge (a, b) on the lower flat ring face (z 10) and its two triangles."""
    for f in range(len(F)):
        t = F[f].tolist()
        if all(abs(V[x, 2] - 10.0) < 1e-9 for x in t):
            for k in range(3):
                a, b = t[k], t[(k + 1) % 3]
                g = [h for h in range(len(F)) if h != f and a in F[h] and b in F[h]]
                if g and all(abs(V[x, 2] - 10.0) < 1e-9 for x in F[g[0]]):
                    return f, g[0], a, b, t[(k + 2) % 3]
    raise AssertionError("no ring-face edge")


def _with_needle(V, F):
    """The stitching's fault on a flat face: a point put on a ring-face edge on one side only, the gap closed by a
    zero-area triangle lying flat on the edge."""
    f, _g, a, b, c = _edge_on_ring_face(V, F)
    m = len(V)
    V2 = np.vstack([V, 0.5 * (V[a] + V[b])])
    F2 = np.vstack([np.delete(F, f, axis=0), [(a, m, c), (m, b, c), (a, b, m)]])
    return V2, F2


def _turned_over(V, F):
    """A point of the ring face pushed across its neighbours and a little out of the face: its triangles turned over."""
    V2 = V.copy()
    f, _g, a, b, c = _edge_on_ring_face(V, F)
    V2[c] = V[c] + 1.6 * (0.5 * (V[a] + V[b]) - V[c]) + np.array([0.0, 0.0, 0.02])
    return V2, F


def test_the_checks_find_and_name_a_needle_the_crossing_tests_miss():
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap.mend import crossings
    V, F = _flanged_cylinder()
    ck0 = G.checks(V, F)
    assert ck0["passes"] and ck0["flat_folds"] == 0 and ck0["needles"] == 0
    V2, F2 = _with_needle(V, F)
    assert len(crossings(V2, F2)) == 0                          # what the old checks saw: nothing
    ck = G.checks(V2, F2)
    assert not ck["passes"] and ck["needles"] == 1 and ck["open_edges"] == 0
    (x, y, z), = ck["fold_spots"]
    assert abs(z - 10.0) < 0.5 and 5.0 <= np.hypot(x, y) <= 8.0


def test_a_turned_over_triangle_is_a_flat_fold():
    from meshpipeline.cad.alpha_wrap import folds as FO
    V, F = _turned_over(*_flanged_cylinder())
    c = FO.census(V, F)
    assert c["flat_folds"] >= 1 and len(c["fold_spots"]) == 1


@pytest.mark.parametrize("make", [_with_needle, _turned_over])
def test_the_mend_lays_the_spot_again_and_nothing_else_the_same_twice(make):
    from meshpipeline.cad.alpha_wrap import folds as FO
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap.mesh_ops import volumes
    V0, F0 = _flanged_cylinder()
    V, F = make(V0, F0)
    W1, F1, r1 = FO.mend(V, F)
    W2, F2, r2 = FO.mend(V, F)
    assert np.array_equal(W1, W2) and np.array_equal(F1, F2)
    assert r1["passes"] and r1["points_out"] >= 1 and "left_at" not in r1
    ck = G.checks(W1, F1)
    assert ck["passes"] and ck["crossing_triangles"] == 0 and ck["open_edges"] == 0 and ck["shared_edges"] == 0
    # only the spot changed: every point kept is where it was, the volume is the shape's
    assert np.isin(W1.view([("", W1.dtype)] * 3), V.view([("", V.dtype)] * 3)).all()
    assert volumes(W1, F1).sum() == pytest.approx(volumes(V0, F0).sum(), rel=2e-3)
    assert "folded flat" in FO.words(r1) and "WALL-" not in FO.words(r1)


def test_the_gate_mends_them_as_its_last_pass():
    from meshpipeline.cad.alpha_wrap import gate as G
    V, F = _with_needle(*_flanged_cylinder())
    W, WF, rec = G.gate(V, F, tol=0.01, target=None, several=True)
    assert rec["checks"]["passes"] and rec["checks"]["needles"] == 0 and rec["checks"]["flat_folds"] == 0


def test_a_point_the_gate_keeps_is_never_taken_out_and_the_fold_is_then_named():
    from meshpipeline.cad.alpha_wrap import folds as FO
    V, F = _turned_over(*_flanged_cylinder())
    bad = FO.bad_triangles(V, F)[0]
    W, WF, rec = FO.mend(V, F, keep=np.unique(F[bad]))
    assert not rec["passes"] and rec["left_at"] and np.array_equal(WF, F)
    assert "still has a triangle folded" in FO.words(rec)


def test_a_graft_that_leaves_a_fold_is_not_used(tmp_path, monkeypatch):
    """WALL-tmp37 (2): the stitched wall with a needle the gate could not mend is never handed on - the wall the graft
    was given is kept, the record says why."""
    from meshpipeline.cad.alpha_wrap import graft as GR
    from meshpipeline.cad.alpha_wrap import stage as ST
    V, F = _flanged_cylinder()
    Vn, Fn = _with_needle(V, F)
    monkeypatch.setattr(GR, "graft", lambda *a, **k: (Vn, Fn, {"rule": GR.RULE, "passes": True, "places": 1}))
    from meshpipeline.cad.alpha_wrap import gate as G
    # the gate's passes could not mend it (stood in for: the wall as given)
    monkeypatch.setattr(G, "gate", lambda V_, F_, **k: (V_, F_, {"before": {"slivers": 1}, "checks": {"slivers": 1}}))
    np.savez(tmp_path / "edged.npz", W=V, F=F)
    rec: dict = {"gate": {"checks": {}}}
    ck = G.checks(V, F, several=True)
    W, WF, ck2, _t = ST._graft(rec, tmp_path / "edged.npz", V, F, ck, tol=0.01, timeout_s=60.0,
                               step=lambda name, t: t, t=0.0)
    assert W is V and WF is F and ck2 is ck
    assert rec["graft"]["passes"] is False and rec["graft"]["needles_left"] == 1
    assert "kept as it was before the stitching" in rec["graft"]["kept_words"]
