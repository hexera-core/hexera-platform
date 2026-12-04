"""SHMESH-142: a round hole drawn as a few spline pieces in a flat face - near a circle but not one exactly - takes a
washer, its ring laid onto the face."""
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


def _plate_with_spline_hole(gmsh, r: float = 5.0, wobble: float = 0.004, pieces: int = 4) -> int:
    """A 100 x 80 plate with a hole of radius r drawn as `pieces` B-splines through points a little off the circle
    (radius times 1 +- wobble)."""
    occ = gmsh.model.occ
    n = 12 * pieces
    pts = []
    for i in range(n):
        a = 2 * math.pi * i / n
        rr = r * (1 + wobble * math.cos(3 * a))
        pts.append(occ.addPoint(50 + rr * math.cos(a), 40 + rr * math.sin(a), 0))
    step = n // pieces
    curves = [occ.addBSpline([pts[(k * step + j) % n] for j in range(step + 1)]) for k in range(pieces)]
    hole = occ.addCurveLoop(curves)
    p = [occ.addPoint(x, y, 0) for x, y in ((0, 0), (100, 0), (100, 80), (0, 80))]
    outer = occ.addCurveLoop([occ.addLine(p[i], p[(i + 1) % 4]) for i in range(4)])
    t = occ.addPlaneSurface([outer, hole])
    occ.synchronize()
    return t


def test_a_round_hole_of_spline_pieces_in_a_flat_face_takes_a_washer(gm, monkeypatch):
    monkeypatch.setattr(ST, "SPLINE_ROUND_WASHERS", True)
    t = _plate_with_spline_hole(gm)
    _l, loops = ST._curve_loops(gm, t)
    hole = min(([abs(int(c)) for c in cl] for cl in loops), key=lambda cl: sum(gm.model.occ.getMass(1, c) for c in cl))
    assert ST._circle_of(gm, hole) is None                 # (not one exact circle)
    ws, skipped, lines = ST.plan_washers(gm, {t: 0}, {t: 4.0}, lambda r_mm, k: 3.0, 1.0)
    assert len(ws) == 1 and ws[0].curved, (skipped, lines)
    assert abs(ws[0].r - 5.0) < 0.1
    drawn = ST.imprint(gm, ws, {t: 0})
    assert drawn
    gm.option.setNumber("Mesh.MeshSizeMax", 4.0)
    ST.set_counts(gm, drawn)
    gm.model.mesh.generate(2)
    _tags, xyz, _p = gm.model.mesh.getNodes(2, drawn[0].annulus, includeBoundary=True)
    X = np.asarray(xyz, dtype=float).reshape(-1, 3)
    assert np.allclose(X[:, 2], 0.0, atol=1e-6)            # (the ring on the face)


def test_a_hole_far_from_round_takes_no_washer_as_a_spline_circle(gm, monkeypatch):
    monkeypatch.setattr(ST, "SPLINE_ROUND_WASHERS", True)
    t = _plate_with_spline_hole(gm, wobble=0.08)
    ws, skipped, _lines = ST.plan_washers(gm, {t: 0}, {t: 4.0}, lambda r_mm, k: 3.0, 1.0)
    assert all(w.loop is not None for w in ws)              # (no round washer: a ring that follows its rim, SHMESH-145)


def test_with_the_switch_off_a_spline_circle_takes_no_washer(gm, monkeypatch):
    monkeypatch.setattr(ST, "SPLINE_ROUND_WASHERS", False)
    t = _plate_with_spline_hole(gm)
    ws, skipped, _lines = ST.plan_washers(gm, {t: 0}, {t: 4.0}, lambda r_mm, k: 3.0, 1.0)
    assert all(w.loop is not None for w in ws)              # (no round washer: a ring that follows its rim, SHMESH-145)
