# Responsibility: Hold the clean shell layout to its rules: a free face meshed again as quasi-structured quads keeps
# every node on its edges (the face beside it untouched, no seam opens) and comes out with fewer irregular nodes at
# about the same element count (SHMESH-110); its curves are evened first, half counts round each face even too
# (SHMESH-111); the hole and bend rules (SHMESH-112) and the clean measures in the record (SHMESH-113).
# Boundaries: numpy on small made-up meshes, and gmsh/OpenCASCADE in this process on made-up plates; no solver.
from __future__ import annotations

import math
from collections import Counter

import numpy as np
import pytest

from meshpipeline.engines import shell_clean as SC
from meshpipeline.engines.gmsh import shell_quadqs as SQQ
from meshpipeline.engines.shell_mesh import ShellMesh


# ------------------------------------------------------------------------------------------- the rules
def test_the_hole_rule_counts_round_the_hole_with_a_floor():
    # pi * d / h, at least 8 round a bolt-size hole, 6 round a pin hole much smaller than the elements
    assert SC.hole_rule(40.0, 5.0) == round(math.pi * 40 / 5)
    assert SC.hole_rule(8.0, 8.0) == 8
    assert SC.hole_rule(2.0, 8.0) == 6


def test_the_bend_rule_asks_two_rows_and_three_past_a_right_angle():
    assert SC.bend_rule(30.0) == 2
    assert SC.bend_rule(90.0) == 2
    assert SC.bend_rule(120.0) == 3
    assert SC.bend_rule(180.0) == 3


# ------------------------------------------------------------------------------------------- the measures
def _grid(nx: int, ny: int) -> ShellMesh:
    xyz = np.array([[i, j, 0.0] for j in range(ny + 1) for i in range(nx + 1)], dtype=float)
    q = np.array([[j * (nx + 1) + i, j * (nx + 1) + i + 1, (j + 1) * (nx + 1) + i + 1, (j + 1) * (nx + 1) + i]
                  for j in range(ny) for i in range(nx)], dtype=np.int64)
    n = len(q)
    return ShellMesh(xyz=xyz, quads=q, trias=np.zeros((0, 3), dtype=np.int64), wall=np.ones(n), mid=["Mid_1"] * n,
                     part=["Part_1"] * n)


def _ring(n: int = 16, r: float = 4.0, R: float = 7.0) -> ShellMesh:
    a = np.arange(n) * 2 * math.pi / n
    xyz = np.vstack([np.column_stack([r * np.cos(a), r * np.sin(a), np.zeros(n)]),
                     np.column_stack([R * np.cos(a), R * np.sin(a), np.zeros(n)])])
    q = np.array([[i, (i + 1) % n, n + (i + 1) % n, n + i] for i in range(n)], dtype=np.int64)
    return ShellMesh(xyz=xyz, quads=q, trias=np.zeros((0, 3), dtype=np.int64), wall=np.ones(n), mid=["Mid_1"] * n,
                     part=["Part_1"] * n)


def test_a_mapped_grid_measures_clean():
    m = SC.measure(_grid(6, 4))
    assert m["rule"] == "SHMESH-113"
    assert m["quad_share"] == 1.0 and m["irregular_share"] == 0.0
    assert m["holes"]["count"] == 0 and m["one_row_faces"] == 0


def test_a_hole_with_its_ring_is_seen_with_its_count():
    m = SC.measure(_ring(16, 4.0, 7.0), size_mm=2.0)
    assert m["holes"]["count"] == 1
    h = m["holes"]["list"][0]
    assert h["around"] == 16 and abs(h["d_mm"] - 8.0) < 0.2 and h["washer"]
    assert h["rule_around"] == SC.hole_rule(h["d_mm"], 2.0)


def test_a_bend_counts_its_rows_across():
    # a quarter cylinder r = 5, 3 rows round it and 10 along
    rows, along = 3, 10
    pts = [[5 * math.cos(math.pi / 2 * i / rows), 5 * math.sin(math.pi / 2 * i / rows), 4.0 * j]
           for j in range(along + 1) for i in range(rows + 1)]
    q = [[j * (rows + 1) + i, j * (rows + 1) + i + 1, (j + 1) * (rows + 1) + i + 1, (j + 1) * (rows + 1) + i]
         for j in range(along) for i in range(rows)]
    n = len(q)
    mesh = ShellMesh(xyz=np.array(pts, dtype=float), quads=np.array(q, dtype=np.int64),
                     trias=np.zeros((0, 3), dtype=np.int64), wall=np.ones(n), mid=["Mid_1"] * n, part=["Part_1"] * n)
    m = SC.measure(mesh)
    assert m["bends"]["count"] == 1
    b = m["bends"]["list"][0]
    assert round(b["rows"]) == 3 and abs(b["angle_deg"] - 90.0) < 1.0 and abs(b["r_mm"] - 5.0) < 0.1


def test_a_mesh_with_triangles_is_measured():
    m = _grid(4, 4)
    t = np.array([[0, 1, 5]], dtype=np.int64)
    mixed = ShellMesh(xyz=m.xyz, quads=m.quads[1:], trias=t, wall=np.ones(len(m.quads)), mid=["Mid_1"] * len(m.quads),
                      part=["Part_1"] * len(m.quads))
    got = SC.measure(mixed)
    assert "error" not in got and got["quad_share"] < 1.0 and got["bends"]["count"] == 0


def test_a_measure_never_raises():
    bad = ShellMesh(xyz=np.zeros((0, 3)), quads=np.zeros((0, 4), dtype=np.int64), trias=np.zeros((0, 3), dtype=np.int64),
                    wall=np.zeros(0), mid=[], part=[])
    assert SC.measure(bad) == {}


# ------------------------------------------------------------------------------------------- the re-mesh
def _model(gmsh):
    """A transfinite plate beside a free plate with two holes, sharing one edge."""
    occ = gmsh.model.occ
    a = occ.addRectangle(0, 0, 0, 100, 120)
    b = occ.addRectangle(100, 0, 0, 200, 120)
    holes = [occ.addDisk(170, 60, 0, 15, 15), occ.addDisk(250, 60, 0, 8, 8)]
    b2, _m = occ.cut([(2, b)], [(2, h) for h in holes])
    occ.fragment([(2, a)], b2)
    occ.synchronize()
    fixed: set[int] = set()
    ta = tb = 0
    for _d, s in gmsh.model.getEntities(2):
        if occ.getCenterOfMass(2, s)[0] < 100:
            ta = s
            for _d1, c in gmsh.model.getBoundary([(2, s)], oriented=False):
                gmsh.model.mesh.setTransfiniteCurve(abs(c), 13)
                fixed.add(abs(c))
            gmsh.model.mesh.setTransfiniteSurface(s)
            gmsh.model.mesh.setRecombine(2, s)
        else:
            tb = s
    return ta, tb, fixed


def _quads(gmsh, t):
    types, _tags, conns = gmsh.model.mesh.getElements(2, t)
    return {int(et): np.asarray(c, dtype=np.int64) for et, c in zip(types, conns, strict=True)}


def _free_edges(gmsh) -> int:
    cnt: Counter = Counter()
    types, _tags, conns = gmsh.model.mesh.getElements(2)
    for et, c in zip(types, conns, strict=True):
        k = 4 if int(et) == 3 else 3
        for e in np.asarray(c, dtype=np.int64).reshape(-1, k):
            for i in range(k):
                a, b = int(e[i]), int(e[(i + 1) % k])
                cnt[(min(a, b), max(a, b))] += 1
    return sum(1 for v in cnt.values() if v == 1)


def _irregular(gmsh, t) -> int:
    el = _quads(gmsh, t)
    cnt: Counter = Counter()
    tri: set = set()
    for et, c in el.items():
        k = 4 if et == 3 else 3
        for e in c.reshape(-1, k):
            for v in e:
                cnt[int(v)] += 1
                if k == 3:
                    tri.add(int(v))
    bnd = set()
    for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False):
        tags, _x, _p = gmsh.model.mesh.getNodes(1, abs(int(c)), includeBoundary=True)
        bnd.update(int(x) for x in tags)
    return sum(1 for v, k in cnt.items() if v not in bnd and (k != 4 or v in tri))


@pytest.fixture
def gm():
    import gmsh

    gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("shell")
    yield gmsh
    gmsh.finalize()


def test_curves_are_evened_and_half_counts_round_a_face_even(gm):
    _ta, tb, fixed = _model(gm)
    gm.option.setNumber("Mesh.MeshSizeMax", 8.0)
    ok, _bumped, _why = SQQ.even_curves(gm, [tb], fixed, {})
    assert ok == [tb]
    gm.model.mesh.generate(1)
    segs = {}
    for _d, c in gm.model.getBoundary([(2, tb)], oriented=False):
        _t, tags, _n = gm.model.mesh.getElements(1, abs(int(c)))
        segs[abs(int(c))] = len(tags[0])
    assert all(n % 2 == 0 for n in segs.values())
    assert sum(n // 2 for n in segs.values()) % 2 == 0


def test_a_free_face_meshed_again_keeps_its_edges_and_comes_out_cleaner(gm):
    ta, tb, fixed = _model(gm)
    gm.option.setNumber("Mesh.MeshSizeMax", 8.0)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    gm.option.setNumber("Mesh.Algorithm", 6)
    ok, _b, _w = SQQ.even_curves(gm, [tb], fixed, {})
    gm.model.mesh.generate(2)
    free0, irr0 = _free_edges(gm), _irregular(gm, tb)
    n0 = sum(len(c) // 4 for et, c in _quads(gm, tb).items() if et == 3) + \
        sum(len(c) // 3 for et, c in _quads(gm, tb).items() if et == 2)
    a0 = _quads(gm, ta)[3].copy()
    got = SQQ.remesh(gm, ok, {tb: 8.0})
    assert got["kept"] == 1, got
    # the face beside it untouched, no seam opened, all quads, cleaner, about as many elements
    assert np.array_equal(_quads(gm, ta)[3], a0)
    assert _free_edges(gm) == free0
    el = _quads(gm, tb)
    assert set(el) == {3}
    assert _irregular(gm, tb) <= SQQ.IRREGULAR_SHARE * irr0
    n1 = len(el[3]) // 4
    assert SQQ.COUNT_BAND[0] * n0 <= n1 <= SQQ.COUNT_BAND[1] * n0


def test_a_face_whose_mesh_would_not_be_cleaner_keeps_its_first(gm, monkeypatch):
    _ta, tb, fixed = _model(gm)
    gm.option.setNumber("Mesh.MeshSizeMax", 8.0)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    ok, _b, _w = SQQ.even_curves(gm, [tb], fixed, {})
    gm.model.mesh.generate(2)
    before = {k: v.copy() for k, v in _quads(gm, tb).items()}
    monkeypatch.setattr(SQQ, "IRREGULAR_SHARE", 0.0)
    got = SQQ.remesh(gm, ok, {tb: 8.0})
    assert got["kept"] == 0 and "its new mesh is not cleaner than the first" in got["why"]
    after = _quads(gm, tb)
    assert set(after) == set(before) and all(np.array_equal(after[k], before[k]) for k in before)


def test_an_odd_curve_costs_one_triangle_and_no_seam(gm, monkeypatch):
    # the edge shared with the gridded plate held at 13 segments (odd): the face is still cleaned, one triangle there
    ta, tb, fixed = _model(gm)
    shared = {abs(int(c)) for _d, c in gm.model.getBoundary([(2, ta)], oriented=False)} & \
        {abs(int(c)) for _d, c in gm.model.getBoundary([(2, tb)], oriented=False)}
    for c in shared:
        gm.model.mesh.setTransfiniteCurve(c, 14)
    gm.option.setNumber("Mesh.MeshSizeMax", 8.0)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    even, _b, why = SQQ.even_curves(gm, [tb], fixed, {})
    assert even == [] and why == {"another step set its count": 1}
    gm.model.mesh.generate(2)
    free0 = _free_edges(gm)
    monkeypatch.setattr(SQQ, "QQS_TOPO", None)
    got = SQQ.remesh(gm, [tb], {tb: 8.0})
    assert _free_edges(gm) == free0
    if got["kept"]:
        assert len(_quads(gm, tb).get(2, [])) // 3 == 1


def test_a_copy_past_its_time_keeps_the_first_mesh(gm, monkeypatch):
    _ta, tb, fixed = _model(gm)
    gm.option.setNumber("Mesh.MeshSizeMax", 8.0)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    ok, _b, _w = SQQ.even_curves(gm, [tb], fixed, {})
    gm.model.mesh.generate(2)
    before = {k: v.copy() for k, v in _quads(gm, tb).items()}
    monkeypatch.setattr(SQQ, "COPY_MAX_S", 1e-4)
    got = SQQ.remesh(gm, ok, {tb: 8.0})
    assert got["kept"] == 0 and any("TimeoutError" in k for k in got["why"])
    after = _quads(gm, tb)
    assert all(np.array_equal(after[k], before[k]) for k in before)
