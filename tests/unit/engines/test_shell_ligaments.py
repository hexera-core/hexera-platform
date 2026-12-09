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


def test_a_slot_beside_the_plates_edge_and_another_slot_gives_two_strips(gm):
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


def test_a_round_hole_has_no_ligament(gm):
    occ = gm.model.occ
    plate = occ.addRectangle(0, 0, 0, 100, 60)
    occ.cut([(2, plate)], [(2, occ.addDisk(10, 30, 0, 6, 6))])
    occ.synchronize()
    tag_of = {int(t): 0 for _d, t in gm.model.getEntities(2)}
    made, _why = SF.imprint_ligaments(gm, tag_of, dict.fromkeys(tag_of, 5.0))
    assert made == [] and len(tag_of) == 1
