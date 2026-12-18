# Responsibility: Verify CUSP-1: a face that narrows to a point between a split line (an edge between two pieces of one smooth surface) and an edge touching it is found, and meshed through the point - the worst element there lifted from a sliver to a fair shape, the surface closed and on the CAD, the split line's spare nodes gone - while a real edge is never taken for a split line, a part with no such point meshes as before, and a cusp that cannot be closed is left as drawn, never fatal.
# Boundaries: a small plate built in the test (gmsh OCC), planned and meshed in-process with the FEA route's own mesh step (engineer/routes/gmsh_fea._generate). Areen's IGES (the case it was made for) is the lab's (~/feastl_lab, 18 Dec).
from __future__ import annotations

import math

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engineer.routes import gmsh_fea  # noqa: E402
from meshpipeline.engines.gmsh import fea_cusp as CUSP  # noqa: E402

R = 4.0
POINT = (20.0, 10.0, 5.0)


def _plate(split: bool = True) -> None:
    """A 40 x 20 x 5 mm plate with a hole of radius 4 mm whose top rim touches the line y = 10 at (20, 10, 5). With
    `split` the top face is cut along y = 10 (two coplanar faces) and along x = 20 above the hole (the rim in two
    halves), as an IGES writer cuts a pipe into halves: the two faces beside the hole then narrow to (20, 10, 5)
    between the line and the rim, at 0 degrees."""
    occ = gmsh.model.occ
    box = occ.addBox(0, 0, 0, 40, 20, 5)
    cyl = occ.addCylinder(20, 10 + R, -1, 0, 0, 7, R)
    occ.rotate([(3, cyl)], 20, 10 + R, 0, 0, 0, 1, -math.pi / 2)      # the rim's own vertex at the touching point
    out, _ = occ.cut([(3, box)], [(3, cyl)])
    if split:
        r1 = occ.addRectangle(0, 10, 5, 40, 10)
        r2 = occ.addRectangle(20, 10, 5, 20, 10)
        occ.fragment(out, [(2, r1), (2, r2)])
    occ.synchronize()
    loose = [(2, s) for _d, s in gmsh.model.getEntities(2) if not len(gmsh.model.getAdjacencies(2, s)[0])]
    if loose:
        occ.remove(loose, recursive=True)
        occ.synchronize()


@pytest.fixture
def model():
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        yield gmsh
    finally:
        gmsh.finalize()


def _sizes(size: float) -> None:
    gmsh.option.setNumber("Mesh.MeshSizeMax", size)
    gmsh.option.setNumber("Mesh.MeshSizeMin", size)
    gmsh.option.setNumber("Mesh.Algorithm", 6)
    gmsh.option.setNumber("Mesh.Algorithm3D", 1)


def _nodes() -> np.ndarray:
    nt, xyz, _p = gmsh.model.mesh.getNodes()
    X = np.zeros((int(nt.max()) + 1, 3))
    X[np.asarray(nt, dtype=np.int64)] = np.asarray(xyz, dtype=float).reshape(-1, 3)
    return X


def _worst_near(at, reach: float) -> float:
    """The worst corner scaled Jacobian of the tetrahedra whose middle is within `reach` of `at`."""
    X = _nodes()
    types, _tags, nodes = gmsh.model.mesh.getElements(3)
    C = np.concatenate([np.asarray(nd, dtype=np.int64).reshape(-1, 4) for et, nd in zip(types, nodes, strict=True)
                        if int(et) == 4])
    P = X[C]
    P = P[np.linalg.norm(P.mean(axis=1) - np.asarray(at), axis=1) < reach]
    sj = []
    for i0, i1, i2, i3 in ((0, 1, 2, 3), (1, 2, 0, 3), (2, 0, 1, 3), (3, 0, 2, 1)):
        e1, e2, e3 = P[:, i1] - P[:, i0], P[:, i2] - P[:, i0], P[:, i3] - P[:, i0]
        d = np.einsum("ij,ij->i", e1, np.cross(e2, e3))
        sj.append(d / (np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1) * np.linalg.norm(e3, axis=1)))
    return float((np.min(np.asarray(sj), axis=0) * math.sqrt(2.0)).min())


def _triangles() -> np.ndarray:
    tris = []
    for _d, s in gmsh.model.getEntities(2):
        for et, nd in zip(*[gmsh.model.mesh.getElements(2, s)[i] for i in (0, 2)], strict=True):
            if int(et) == 2:
                tris.append(np.asarray(nd, dtype=np.int64).reshape(-1, 3))
    return np.concatenate(tris)


def test_the_two_cusps_at_the_split_line_are_found(model):
    _plate()
    cusps = CUSP.plan(gmsh)
    assert len(cusps) == 2
    assert all(c["at"] == list(POINT) and c["angle_deg"] < 0.5 for c in cusps)
    # each one: a face beside the hole, its split line along y = 10 onto the rim, the face below the line across it
    assert len({c["face"] for c in cusps}) == 2 and len({c["other"] for c in cusps}) == 1
    for c in cusps:
        lo, hi = gmsh.model.getParametrizationBounds(1, c["split"])
        mid = gmsh.model.getValue(1, c["split"], [0.5 * (lo[0] + hi[0])])
        assert abs(mid[1] - 10.0) < 1e-6 and abs(mid[2] - 5.0) < 1e-6           # the split line y = 10 on top
        assert gmsh.model.getType(1, c["keep"]) == "Circle"                        # onto the rim


def test_no_split_line_no_cusp(model):
    # the same hole on an uncut top face: the rim touches no edge, so nothing is found
    _plate(split=False)
    assert CUSP.plan(gmsh) == []


def test_a_real_edge_is_never_a_split_line(model):
    _plate()
    diag = math.dist((0, 0, 0), (40, 20, 5))
    top = [s for _d, s in gmsh.model.getEntities(2) if abs(gmsh.model.getBoundingBox(2, s)[2] - 5) < 1e-6
           and abs(gmsh.model.getBoundingBox(2, s)[5] - 5) < 1e-6]
    side = next(s for _d, s in gmsh.model.getEntities(2) if abs(gmsh.model.getBoundingBox(2, s)[1]) < 1e-6
                and abs(gmsh.model.getBoundingBox(2, s)[4]) < 1e-6)               # the face y = 0
    edge = next(c for _d, c in gmsh.model.getBoundary([(2, side)], oriented=False)
                if set(gmsh.model.getAdjacencies(1, abs(c))[0]) & set(top))
    pair = [int(s) for s in gmsh.model.getAdjacencies(1, abs(edge))[0]]
    assert not CUSP.one_surface(gmsh, abs(edge), pair[0], pair[1], diag)          # 90 degrees: a real edge
    split = CUSP.plan(gmsh)[0]
    assert CUSP.one_surface(gmsh, split["split"], split["face"], split["other"], diag)   # coplanar pieces


def test_meshing_through_the_cusp_lifts_the_worst_shape(model):
    _plate()
    _sizes(0.5)
    gmsh_fea._generate(gmsh, {}, [])
    before = _worst_near(POINT, 4.0)
    gmsh.model.mesh.clear()
    cusps = CUSP.plan(gmsh)
    done = gmsh_fea._generate(gmsh, {}, cusps)
    after = _worst_near(POINT, 4.0)
    assert before < 0.1                       # the needle at the point: a sliver however fine the elements
    assert len(done) == 2 and after > 0.15    # 0.051 -> 0.213 when made (gmsh 4.15)
    rec = CUSP.record(cusps, done)
    assert all(r["closed"] and r["triangles_dropped"] > 0 for r in rec["cusps"])
    assert "2 cusp(s)" in CUSP.words(rec) and "CAD file is unchanged" in CUSP.words(rec)


def test_the_closed_surface_stays_closed_on_the_cad_and_the_split_line_spares_go(model):
    _plate()
    _sizes(0.5)
    cusps = CUSP.plan(gmsh)
    done = gmsh_fea._generate(gmsh, {}, cusps)
    assert len(done) == 2
    T = _triangles()
    E = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    _u, counts = np.unique(E, axis=0, return_counts=True)
    assert np.all(counts == 2)                                                     # closed, no edge used thrice
    X = _nodes()
    top = np.unique(T[np.all(np.abs(X[T][:, :, 2] - 5.0) < 1e-6, axis=1)])
    near = top[np.linalg.norm(X[top] - np.asarray(POINT), axis=1) < 3.0]
    # every top node near the point on the top face, outside the hole (none moved off the CAD)
    assert np.all(np.hypot(X[near, 0] - 20.0, X[near, 1] - (10.0 + R)) >= R - 1e-6)
    for c in done:
        reach = float(c["reach"])
        tags, xyz, _p = gmsh.model.mesh.getNodes(1, c["split"])
        P = np.asarray(xyz).reshape(-1, 3)
        assert not np.any(np.linalg.norm(P - np.asarray(POINT), axis=1) < reach - 1e-6)   # no spare node left


def test_a_part_with_no_cusp_meshes_as_before(model):
    _plate(split=False)
    _sizes(1.0)
    assert gmsh_fea._generate(gmsh, {}, CUSP.plan(gmsh)) == []
    a = _nodes().copy()
    gmsh.model.mesh.clear()
    gmsh.model.mesh.generate(3)
    assert np.array_equal(a, _nodes())


def test_a_cusp_that_cannot_be_closed_is_left_as_drawn(model):
    _plate()
    _sizes(1.0)
    cusps = CUSP.plan(gmsh)
    gmsh.model.mesh.generate(1)
    assert CUSP.align(gmsh, cusps) == 2
    gmsh.model.mesh.generate(2)
    for c in cusps:                                   # pairs that name no node: nothing is changed, nothing raised
        c["pairs"] = [([99.0, 99.0, 99.0], [98.0, 98.0, 98.0])]
    n = len(_triangles())
    assert CUSP.close(gmsh, cusps) == []
    assert len(_triangles()) == n
    assert all("not found" in c["left"] for c in cusps)
    rec = CUSP.record(cusps, [])
    assert not any(r["closed"] for r in rec["cusps"]) and "left as drawn" in CUSP.words(rec)


def test_the_route_plans_cusps_only_on_a_cad_part_gmsh_meshes(model):
    _plate()
    assert gmsh_fea._cusps(gmsh, {"surface": True}, "hxt", {}) == []          # a part read from triangles
    assert gmsh_fea._cusps(gmsh, {}, "ftetwild", {}) == []                     # fTetWild fills it itself
    assert len(gmsh_fea._cusps(gmsh, {}, "delaunay", {})) == 2


def test_a_mesh_the_cusps_break_is_made_again_as_drawn(model, monkeypatch):
    # local fix, never fatal: closing raises (or the volume mesher refuses) -> the part meshed as drawn, each cusp says why
    _plate()
    _sizes(1.0)
    cusps = CUSP.plan(gmsh)

    def boom(_gmsh, _cusps):
        raise RuntimeError("the volume mesher refused")

    monkeypatch.setattr(CUSP, "close", boom)
    assert gmsh_fea._generate(gmsh, {}, cusps) == []
    assert sum(len(t) for t in gmsh.model.mesh.getElements(3)[1]) > 0
    assert all("meshed as drawn" in c["left"] for c in cusps)
    assert "left as drawn" in CUSP.words(CUSP.record(cusps, []))


def _fan(model, inner):
    """A discrete face: the triangle A B C cut into three round one inner node."""
    s = gmsh.model.addDiscreteEntity(2)
    pts = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (5.0, 8.0, 0.0), inner]
    gmsh.model.mesh.addNodes(2, s, [1, 2, 3, 4], [v for p in pts for v in p])
    gmsh.model.mesh.addElementsByType(s, 2, [1, 2, 3], [1, 2, 4, 2, 3, 4, 3, 1, 4])
    return s


def test_a_three_triangle_fan_near_the_point_is_made_one_triangle(model):
    # at the zip's end a node with three triangles round it sits on a curved face: the volume mesher fills the dip
    # under it with a flat tetrahedron (areen.IGS plain mesh: 0.0029). It is taken out, even when it lies on an edge
    for inner in ((5.0, 2.5, 0.0), (5.0, 1e-7, 0.0)):
        gmsh.model.add(f"fan{inner[1]}")
        s = _fan(model, inner)
        c = {"face": s, "point": 1, "at": [0.0, 0.0, 0.0], "reach": 8.0}
        assert CUSP._drop_fans(gmsh, c) == 1
        _types, _tags, nodes = gmsh.model.mesh.getElements(2, s)
        assert sorted(np.asarray(nodes[0]).tolist()) == [1, 2, 3]
    gmsh.model.add("far")
    s = _fan(model, (5.0, 2.5, 0.0))
    assert CUSP._drop_fans(gmsh, {"face": s, "point": 1, "at": [100.0, 0.0, 0.0], "reach": 8.0}) == 0  # out of reach
