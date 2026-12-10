"""SHMESH-167: a ligament (a hole's straight side beside a straight edge) is cut out as a four-sided strip."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_features as SF


@pytest.fixture
def gm():
    import gmsh

    gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("lig")
    yield gmsh
    gmsh.finalize()


def test_the_strip_between_two_parallel_lines_is_found():
    a0, a1 = np.array([0.0, 4.0, 0.0]), np.array([40.0, 4.0, 0.0])      # a slot's side
    b0, b1 = np.array([-20.0, 0.0, 0.0]), np.array([80.0, 0.0, 0.0])    # the plate's edge, 4 mm away
    p0, q0, q1, p1 = SF.ligament_cut(a0, a1, b0, b1, h=5.0)
    assert np.allclose(p0, [0, 4, 0]) and np.allclose(q0, [0, 0, 0])
    assert np.allclose(q1, [40, 0, 0]) and np.allclose(p1, [40, 4, 0])
    # too far apart (two sizes), not parallel, or beside each other too short a way: no strip
    assert SF.ligament_cut(a0 + [0, 7, 0], a1 + [0, 7, 0], b0, b1, h=5.0) is None
    assert SF.ligament_cut(a0, a1 + [0, 5, 0], b0, b1, h=5.0) is None
    assert SF.ligament_cut(a0, a0 + [8, 0, 0], b0, b1, h=5.0) is None


def _slot(occ, x, y, w, L):
    """A slot along y: centre (x, y), width w, overall length L."""
    r = w / 2.0
    s = occ.addRectangle(x - r, y - L / 2 + r, 0, w, L - w)
    d1 = occ.addDisk(x, y - L / 2 + r, 0, r, r)
    d2 = occ.addDisk(x, y + L / 2 - r, 0, r, r)
    out, _m = occ.fuse([(2, s)], [(2, d1), (2, d2)])
    return out


def test_a_slot_beside_the_plates_edge_and_another_slot_gives_two_strips(gm, monkeypatch):
    monkeypatch.setattr(SF, "LIG_FANS", False)
    occ = gm.model.occ
    plate = occ.addRectangle(0, 0, 0, 100, 60)
    tools = _slot(occ, 9, 30, 10, 50) + _slot(occ, 22, 30, 10, 50)        # 4 mm from the edge, 3 mm apart
    occ.cut([(2, plate)], tools)
    occ.synchronize()
    tag_of = {int(t): 0 for _d, t in gm.model.getEntities(2)}
    made, why = SF.imprint_ligaments(gm, tag_of, dict.fromkeys(tag_of, 5.0))
    assert len(made) == 2, why
    areas = sorted(round(gm.model.occ.getMass(2, t), 3) for t in made)
    assert areas == [3.0 * 40.0, 4.0 * 40.0]
    for t in made:
        assert len({abs(c) for _d, c in gm.model.getBoundary([(2, t)], oriented=False)}) == 4
    # the plate is still one piece with its strips: nothing lost
    assert abs(sum(gm.model.occ.getMass(2, t) for t in tag_of) - (6000.0 - 2 * (40 * 10 + np.pi * 25))) < 1e-6 * 6000


def test_a_strip_runs_on_round_the_slot_ends_with_a_square_end(gm, monkeypatch):
    """SHMESH-173: the strips' ends fan round the slots' round ends (and on along the plate's edge, LIG_FAN_EDGE),
    each end a circle arc square to both sides, about LIG_FAN_CROSS sizes across."""
    from meshpipeline.engines.gmsh import shell_quadqs as SQQ

    monkeypatch.setattr(SF, "LIG_FAN_EDGE", True)
    occ = gm.model.occ
    plate = occ.addRectangle(0, 0, 0, 100, 60)
    tools = _slot(occ, 9, 30, 10, 50) + _slot(occ, 22, 30, 10, 50)        # 4 mm from the edge, 3 mm apart
    occ.cut([(2, plate)], tools)
    occ.synchronize()
    tag_of = {int(t): 0 for _d, t in gm.model.getEntities(2)}
    made, why = SF.imprint_ligaments(gm, tag_of, dict.fromkeys(tag_of, 5.0))
    assert len(made) == 2 and why.get("fanned ends") == 4, why
    for t in made:
        sides = SQQ._strip_sides(gm, t)
        assert sides is not None                    # (four clear corners)
        assert gm.model.occ.getMass(2, t) > 3.0 * 40.0 + 5.0
        ends = [s for s in sides[0] if len(s) == 1 and gm.model.getType(1, s[0][0]) == "Circle"]
        assert len(ends) == 2
        for side in ends:
            c = side[0][0]
            L = gm.model.occ.getMass(1, c)
            assert 0.5 * 5.0 < L <= SF.LIG_FAN_CROSS * 5.0 + 1e-6
            # square to both sides at both of its ends: the cut's tangent is across the curve it meets
            for p in gm.model.getBoundary([(1, c)], oriented=False):
                x = np.asarray(gm.model.getValue(0, abs(p[1]), []))
                u = gm.model.getParametrization(1, c, x.tolist())
                tc = np.asarray(gm.model.getDerivative(1, c, list(u)))
                others = [abs(int(k)) for k in gm.model.getAdjacencies(0, abs(p[1]))[0] if abs(int(k)) != c]
                for o in others:
                    uo = gm.model.getParametrization(1, o, x.tolist())
                    to = np.asarray(gm.model.getDerivative(1, o, list(uo)))
                    cosang = abs(float(tc @ to)) / (np.linalg.norm(tc) * np.linalg.norm(to))
                    assert cosang < 0.05, (c, o, cosang)
    # nothing lost
    assert abs(sum(gm.model.occ.getMass(2, t) for t in tag_of) - (6000.0 - 2 * (40 * 10 + np.pi * 25))) < 1e-6 * 6000


def test_only_a_strip_between_two_round_ends_fans_by_default(gm):
    """SHMESH-173: the strip between the two slots fans at both ends; the one by the plate's edge keeps straight ends."""
    occ = gm.model.occ
    plate = occ.addRectangle(0, 0, 0, 100, 60)
    occ.cut([(2, plate)], _slot(occ, 9, 30, 10, 50) + _slot(occ, 22, 30, 10, 50))
    occ.synchronize()
    tag_of = {int(t): 0 for _d, t in gm.model.getEntities(2)}
    fans: list = []
    made, why = SF.imprint_ligaments(gm, tag_of, dict.fromkeys(tag_of, 5.0), fans_out=fans)
    assert len(made) == 2 and why.get("fanned ends") == 2 and len(fans) == 2, why
    assert all(f["b_hole"] for f in fans)


@pytest.mark.parametrize("fade", [True, False])
def test_a_strips_lines_across_run_straight_past_a_bent_end(gm, monkeypatch, fade):
    """SHMESH-175: a strip 40 x 4 whose right end is an arc (a fanned ligament's end) - its lines across are straight
    from 1.5 widths off that end on (the plain blend bent every one of them, fading down the strip)."""
    from meshpipeline.engines.gmsh import shell_quadqs as SQQ

    monkeypatch.setattr(SQQ, "STRIP_END_FADE", fade)
    occ = gm.model.occ
    p = [occ.addPoint(*xy, 0) for xy in ((0, 0), (40, 0), (40, 4), (0, 4))]
    cen = occ.addPoint(37.9, 2, 0)                  # (the arc bulges 0.8 past x = 40)
    cl = [occ.addLine(p[0], p[1]), occ.addCircleArc(p[1], cen, p[2]), occ.addLine(p[2], p[3]),
          occ.addLine(p[3], p[0])]
    t = occ.addPlaneSurface([occ.addCurveLoop(cl)])
    occ.remove([(0, cen)])
    occ.synchronize()
    for c, k in zip(cl, (10, 2, 10, 2), strict=True):
        gm.model.mesh.setTransfiniteCurve(c, k + 1)
    gm.model.mesh.generate(1)

    def n_of(c):
        return len(gm.model.mesh.getElements(1, abs(int(c)))[1][0])

    why: dict = {}
    assert SQQ._grid_strip(gm, t, {}, why, n_of, lambda c: False), why
    tags, X, _ = gm.model.mesh.getNodes(2, t, includeBoundary=False)
    X = np.asarray(X).reshape(-1, 3)
    assert len(X) == 9                              # (one row of inner nodes, 9 of them)
    # every inner node sits on its line across: x a multiple of 4 (the bottom's and top's nodes)
    off = np.abs(X[:, 0] - 4.0 * np.round(X[:, 0] / 4.0))
    far = X[:, 0] < 40 - 1.5 * 4 - 1e-9
    if fade:
        assert float(off[far].max()) < 1e-6
    else:
        assert float(off[far].max()) > 0.2


def test_a_round_hole_has_no_ligament(gm):
    occ = gm.model.occ
    plate = occ.addRectangle(0, 0, 0, 100, 60)
    occ.cut([(2, plate)], [(2, occ.addDisk(10, 30, 0, 6, 6))])
    occ.synchronize()
    tag_of = {int(t): 0 for _d, t in gm.model.getEntities(2)}
    made, _why = SF.imprint_ligaments(gm, tag_of, dict.fromkeys(tag_of, 5.0))
    assert made == [] and len(tag_of) == 1
