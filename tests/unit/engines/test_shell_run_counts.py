"""SHMESH-166: each run of four-sided faces the quad mesher averages over is given one count first."""
from __future__ import annotations

import pytest

from meshpipeline.engines.gmsh import shell_quadqs as SQQ

#: these tests fork gmsh's quad mesher themselves (tests/unit/conftest.py)
pytestmark = pytest.mark.forks_quad_mesher


@pytest.fixture
def gm():
    import gmsh

    gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("runs")
    yield gmsh
    gmsh.finalize()


def test_runs_join_curves_across_four_sided_faces():
    # faces 1 and 2 share curve 12; across face 1: 11-12, 13-14; across face 2: 12-22, 23-24
    opp = {1: {11: 12, 12: 11, 13: 14, 14: 13}, 2: {12: 22, 22: 12, 23: 24, 24: 23}}
    runs = SQQ.runs_of(opp)
    assert {11, 12, 22} in runs and {13, 14} in runs and {23, 24} in runs


def test_a_run_takes_the_kept_out_faces_count_else_the_largest_held():
    run = {1, 2, 3}
    assert SQQ.run_count(run, {1: 4, 2: 6}, fixed=set()) == 6
    assert SQQ.run_count(run, {1: 4, 2: 6}, fixed={1}) == 4
    assert SQQ.run_count(run, {1: 4, 2: 6}, fixed={1, 2}) is None        # two rings disagree: left to gmsh
    assert SQQ.run_count(run, {}, fixed=set()) is None                    # nothing held: left to gmsh
    assert SQQ.run_count(run, {1: 4}, fixed=set(), locked={3}) is None    # a joined chain in it: left alone


def _three_in_a_row(gmsh):
    occ = gmsh.model.occ
    rs = [occ.addRectangle(20.0 * i, 0, 0, 20, 20) for i in range(3)]
    occ.fragment([(2, rs[0])], [(2, r) for r in rs[1:]])
    occ.synchronize()
    faces = sorted(int(t) for _d, t in gmsh.model.getEntities(2))
    xs = {}
    for _d, c in gmsh.model.getEntities(1):
        lo = gmsh.model.getBoundingBox(1, c)
        if abs(lo[0] - lo[3]) < 1e-3:
            xs[round(0.5 * (lo[0] + lo[3]))] = int(c)
    return faces, xs


def test_the_runs_counts_are_set_from_the_ring_beside_them(gm):
    faces, xs = _three_in_a_row(gm)
    middle = [t for t in faces if abs(gm.model.occ.getCenterOfMass(2, t)[0] - 30) < 1][0]
    # the middle face kept out (a ring) at 10 along its sides; the free ends held at 6 and 8
    out = SQQ.run_counts(gm, {xs[0]: 6, xs[20]: 10, xs[40]: 10, xs[60]: 8}, {middle})
    assert out == {xs[0]: 10, xs[60]: 10}


def test_the_quad_mesher_keeps_a_held_count_across_its_run(gm):
    faces, xs = _three_in_a_row(gm)
    held = {xs[0]: 8, xs[20]: 12, xs[40]: 16, xs[60]: 8}
    for c, n in held.items():
        gm.model.mesh.setTransfiniteCurve(c, n + 1)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    gm.option.setNumber("Mesh.MeshSizeMax", 2.0)
    gm.model.mesh.generate(2)
    out = SQQ.whole_model(gm, faces, held, set(), budget_s=200.0)
    assert out["kept"] == len(faces), out
    segs = []
    for x in (0, 20, 40, 60):
        _t, _tags, nodes = gm.model.mesh.getElements(1, xs[x])
        segs.append(int(sum(len(a) for a in nodes) // 2))
    # one count along the run, the largest held: no face across it is coarser than asked
    assert len(set(segs)) == 1 and segs[0] >= 16, segs
