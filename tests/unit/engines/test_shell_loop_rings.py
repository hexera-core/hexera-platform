"""SHMESH-145: every hole takes a ring of quads round it, whatever its shape - a slot, a rectangle (O-grid corners), a
spline cut-out - its spokes square to the rim; a ring that cannot be drawn costs only its own hole."""
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_structured as ST


@pytest.fixture
def gm():
    import gmsh

    gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("shell")
    yield gmsh
    gmsh.finalize()


def _plate(gmsh, holes: list) -> int:
    """A 200 x 120 plate with these holes cut out of it (each a list of surfaces, made by the callers)."""
    occ = gmsh.model.occ
    plate = occ.addRectangle(0, 0, 0, 200, 120)
    out, _m = occ.cut([(2, plate)], [(2, x) for h in holes for x in h])
    occ.synchronize()
    return out[0][1]


def _slot(gmsh, x: float, y: float, length: float, width: float) -> list[int]:
    occ = gmsh.model.occ
    r, a = width / 2, (length - width) / 2
    got, _m = occ.fuse([(2, occ.addRectangle(x - a, y - r, 0, 2 * a, width))],
                       [(2, occ.addDisk(x - a, y, 0, r, r)), (2, occ.addDisk(x + a, y, 0, r, r))])
    return [t for _d, t in got]


def _rect(gmsh, x0: float, y0: float, w: float, h: float) -> list[int]:
    return [gmsh.model.occ.addRectangle(x0, y0, 0, w, h)]


def _blob(gmsh, x: float, y: float) -> list[int]:
    occ = gmsh.model.occ
    pts = [occ.addPoint(x + 14 * math.cos(a) * (1 + 0.2 * math.sin(3 * a)), y + 10 * math.sin(a), 0)
           for a in [2 * math.pi * i / 12 for i in range(12)]]
    return [occ.addPlaneSurface([occ.addCurveLoop([occ.addSpline(pts + [pts[0]])])])]


def _rings(gm, t: int, size: float = 4.0):
    ws, skipped, lines = ST.plan_washers(gm, {t: 0}, {t: size}, lambda r_mm, k: 3.0, 1.0)
    drawn = ST.imprint(gm, ws, {t: 0})
    gm.option.setNumber("Mesh.MeshSizeMax", size)
    ST.set_counts(gm, drawn)
    gm.model.mesh.generate(2)
    tags, coords, _p = gm.model.mesh.getNodes()
    tags = np.asarray(tags, dtype=np.int64)
    index = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
    index[tags] = np.arange(len(tags))
    xyz = np.asarray(coords, dtype=float).reshape(-1, 3)
    out = []
    for w in drawn:
        pts, quads = ST.ring_mesh(gm, w, index, xyz, 1.0)
        X = np.vstack([xyz, pts]) if len(pts) else xyz
        out.append((w, X, quads, ST._loop_nodes(gm, w.hole_after, index)))
    return ws, drawn, out, skipped


def _angles(X: np.ndarray, q: np.ndarray) -> np.ndarray:
    P = X[np.atleast_2d(q)]
    a = np.roll(P, 1, axis=1) - P
    b = np.roll(P, -1, axis=1) - P
    c = np.einsum("ijk,ijk->ij", a, b) / (np.linalg.norm(a, axis=2) * np.linalg.norm(b, axis=2))
    return np.degrees(np.arccos(np.clip(c, -1, 1)))


def test_a_slot_takes_a_ring_of_quads_square_to_its_rim(gm):
    t = _plate(gm, [_slot(gm, 100, 60, 40, 12)])
    ws, drawn, out, _s = _rings(gm, t)
    assert len(ws) == 1 and ws[0].loop is not None and len(drawn) == 1
    w, X, quads, rim = out[0]
    assert not w.loop_corner                                    # (a slot's joins are smooth: no corners)
    assert len(quads) == w.n * w.rows
    per_rim = {int(v): int((quads == v).any(axis=1).sum()) for v in rim}
    assert set(per_rim.values()) == {2}                         # (each rim node in two quads: one row round)
    # (on the straight sides, each spoke from the rim goes straight out, square to the side)
    seen = 0
    for q in quads:
        on = [int(v) for v in q if int(v) in per_rim]
        if len(on) != 2 or not all(abs(X[v][1] - 54) < 1e-6 and abs(X[v][0] - 100) < 13.9 for v in on):
            continue
        off = [int(v) for v in q if int(v) not in per_rim]
        assert sorted(X[on][:, 0]) == pytest.approx(sorted(X[off][:, 0]), abs=0.1)
        seen += 1
    assert seen >= 3
    assert _angles(X, quads).max() < 150


def test_a_rectangle_takes_square_o_grid_corners(gm):
    t = _plate(gm, [_rect(gm, 80, 40, 40, 30)])
    _ws, drawn, out, _s = _rings(gm, t)
    assert len(drawn) == 1
    w, X, quads, rim = out[0]
    assert len(w.loop_corner) == 4
    n_o = w.n + 8
    assert len(quads) == w.n + 4 + (w.rows - 1) * n_o
    corners = [(80, 40), (120, 40), (120, 70), (80, 70)]
    for cx, cy in corners:
        v = int(rim[np.argmin(np.linalg.norm(X[rim][:, :2] - np.array([cx, cy]), axis=1))])
        own = quads[(quads == v).any(axis=1)]
        assert len(own) == 3                                    # (the corner's own quad and one each side)
        corner_q = [q for q in own if not any(int(u) in set(rim.tolist()) - {v} for u in q)]
        assert len(corner_q) == 1
        assert 80 < _angles(X, corner_q[0]).min() and _angles(X, corner_q[0]).max() < 100   # (near square)
    assert _angles(X, quads).max() < 150


def test_a_spline_cut_out_takes_a_ring(gm):
    t = _plate(gm, [_blob(gm, 100, 60)])
    ws, drawn, out, _s = _rings(gm, t)
    assert len(drawn) == 1 and ws[0].loop is not None
    w, X, quads, rim = out[0]
    assert len(quads) == w.n * w.rows
    assert {int((quads == v).any(axis=1).sum()) for v in rim} == {2}


def test_a_ring_that_cannot_be_drawn_costs_only_its_own_hole(gm, monkeypatch):
    t = _plate(gm, [_slot(gm, 60, 60, 40, 12), _rect(gm, 120, 40, 40, 30)])
    real = ST._ring_points

    def broken(gmsh, w, t_):
        Q = real(gmsh, w, t_)
        if w.loop_corner:                                       # (the rectangle's ring pushed across the plate's edge)
            Q = Q + np.array([0.0, 60.0, 0.0])
        return Q

    monkeypatch.setattr(ST, "_ring_points", broken)
    ws, skipped, _lines = ST.plan_washers(gm, {t: 0}, {t: 4.0}, lambda r_mm, k: 3.0, 1.0)
    assert len(ws) == 2
    drawn = ST.imprint(gm, ws, {t: 0})
    assert len(drawn) == 1 and not drawn[0].loop_corner         # (the slot keeps its ring)
    lost = [w for w in ws if w not in drawn][0]
    assert lost.info.get("washer") is False and "cut another edge" in lost.info.get("why", "")


def test_a_slot_narrower_than_half_a_size_takes_no_ring(gm):
    t = _plate(gm, [_slot(gm, 100, 60, 40, 1.6)])
    ws, _skipped, lines = ST.plan_washers(gm, {t: 0}, {t: 4.0}, lambda r_mm, k: 3.0, 1.0)
    assert not [w for w in ws if w.loop is not None]
    assert "narrower than half an element" in repr(lines) + repr(_skipped) + repr([w.info for w in ws])


def test_a_round_hole_big_enough_takes_twelve_nodes():
    assert ST._round_floor(5.0, 4.0) == ST.ROUND_BIG == 12     # (a 10 mm hole at 4 mm: edges of 2.6 mm)
    assert ST._round_floor(3.0, 4.0) == ST.WASHER_MIN           # (a 6 mm hole keeps 8: 12 would be 1.6 mm edges)
