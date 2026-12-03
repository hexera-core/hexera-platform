# Responsibility: Hold the clean shell layout to its rules: a free face meshed again as quasi-structured quads keeps
# every node on its edges (the face beside it untouched, no seam opens) and comes out with fewer irregular nodes at
# about the same element count (SHMESH-110); its curves are evened first, half counts round each face even too
# (SHMESH-111); the hole and bend rules (SHMESH-112) and the clean measures in the record (SHMESH-113).
# Boundaries: numpy on small made-up meshes, and gmsh/OpenCASCADE in this process on made-up plates; no solver.
from __future__ import annotations

import math
import os
from collections import Counter

import numpy as np
import pytest

from meshpipeline.engines import shell_clean as SC
from meshpipeline.engines.gmsh import shell_quadqs as SQQ
from meshpipeline.engines.shell_mesh import ShellMesh

#: SHMESH-140: these tests fork gmsh's quad mesher themselves (tests/unit/conftest.py)
pytestmark = pytest.mark.forks_quad_mesher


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


# ---------------------------------------------------------------------------------------------- SHMESH-114/115/116
def _region_model(gmsh):
    """A transfinite plate beside two free faces (the CAD cut the free plate in two) with a hole each."""
    occ = gmsh.model.occ
    a = occ.addRectangle(0, 0, 0, 100, 120)
    b = occ.addRectangle(100, 0, 0, 100, 120)
    c = occ.addRectangle(200, 0, 0, 100, 120)
    holes = [occ.addDisk(150, 60, 0, 15, 15), occ.addDisk(250, 60, 0, 6, 6)]
    bc, _m = occ.cut([(2, b), (2, c)], [(2, h) for h in holes])
    occ.fragment([(2, a)], bc)
    occ.synchronize()
    fixed: set[int] = set()
    ta = 0
    free = []
    for _d, s in gmsh.model.getEntities(2):
        if occ.getCenterOfMass(2, s)[0] < 100:
            ta = s
            for _d1, cv in gmsh.model.getBoundary([(2, s)], oriented=False):
                gmsh.model.mesh.setTransfiniteCurve(abs(cv), 13)
                fixed.add(abs(cv))
            gmsh.model.mesh.setTransfiniteSurface(s)
            gmsh.model.mesh.setRecombine(2, s)
        else:
            free.append(s)
    return ta, sorted(free), fixed


def _seam_edges(gm) -> int:
    """Free edges inside the part: on a curve two faces share, or inside a face (a rim's edges are free by right)."""
    cnt: Counter = Counter()
    types, _tags, conns = gm.model.mesh.getElements(2)
    for et, c in zip(types, conns, strict=True):
        k = 4 if int(et) == 3 else 3
        for e in np.asarray(c, dtype=np.int64).reshape(-1, k):
            for i in range(k):
                a, b = int(e[i]), int(e[(i + 1) % k])
                cnt[(min(a, b), max(a, b))] += 1
    shared = {c for _d, c in gm.model.getEntities(1) if len(gm.model.getAdjacencies(1, c)[0]) > 1}
    seams = 0
    for (a, b), n in cnt.items():
        if n != 1:
            continue
        for v in (a, b):
            _x, _p, dim, tag = gm.model.mesh.getNode(v)
            if dim == 2 or (dim == 1 and tag in shared):
                seams += 1
                break
    return seams


def _first_mesh(gm, size=8.0):
    gm.option.setNumber("Mesh.MeshSizeMax", size)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    gm.option.setNumber("Mesh.Algorithm", 6)
    gm.model.mesh.generate(2)


def _hole_counts(gm) -> list[int]:
    out = []
    for _d, c in gm.model.getEntities(1):
        if gm.model.getType(1, c) == "Circle":
            _t, tags, _n = gm.model.mesh.getElements(1, c)
            out.append(len(tags[0]))
    return sorted(out)


def test_free_faces_are_meshed_again_together_with_the_curve_between_them(gm):
    ta, free, fixed = _region_model(gm)
    _first_mesh(gm)
    assert _seam_edges(gm) == 0
    a0 = _quads(gm, ta)[3].copy()
    irr0 = sum(_irregular(gm, t) for t in free)
    holes0 = _hole_counts(gm)
    got = SQQ.remesh_region(gm, free, dict.fromkeys(free, 8.0), pinned=fixed)
    assert got["regions"] == 1 and got["regions_kept"] == 1 and got["kept"] == 2, got
    assert got["free_curves"] >= 3           # the curve the two faces share and the two holes' rims
    # the gridded plate untouched, no seam opened (the curve between the free faces re-meshed on both sides)
    assert np.array_equal(_quads(gm, ta)[3], a0)
    assert _seam_edges(gm) == 0
    assert all(set(_quads(gm, t)) <= {2, 3} for t in free)
    assert sum(_irregular(gm, t) for t in free) <= SQQ.REGION_IRREGULAR_SHARE * irr0
    # SHMESH-115: each hole keeps at least its first count
    assert all(n1 >= n0 for n0, n1 in zip(holes0, _hole_counts(gm), strict=True))


def test_a_region_that_would_not_be_cleaner_keeps_its_first_mesh(gm, monkeypatch):
    _ta, free, fixed = _region_model(gm)
    _first_mesh(gm)
    before = {t: {k: v.copy() for k, v in _quads(gm, t).items()} for t in free}
    monkeypatch.setattr(SQQ, "REGION_IRREGULAR_SHARE", 0.0)
    got = SQQ.remesh_region(gm, free, dict.fromkeys(free, 8.0), pinned=fixed)
    assert got["regions_kept"] == 0 and "its new mesh is not cleaner than the first" in got["why"]
    for t in free:
        after = _quads(gm, t)
        assert all(np.array_equal(after[k], before[t][k]) for k in before[t])


def test_a_region_past_its_time_keeps_its_first_mesh(gm, monkeypatch):
    _ta, free, fixed = _region_model(gm)
    _first_mesh(gm)
    free0 = _free_edges(gm)
    monkeypatch.setattr(SQQ, "REGION_COPY_S", 1e-4)
    got = SQQ.remesh_region(gm, free, dict.fromkeys(free, 8.0), pinned=fixed)
    assert got["regions_kept"] == 0 and "the quad mesher ran out of time" in got["why"]
    assert _free_edges(gm) == free0


def test_a_face_that_crashes_the_quad_mesher_is_set_aside_and_the_rest_is_meshed(gm, monkeypatch):
    # gmsh's quad mesher crashes on some faces even alone (a trimmed face of very many short curves): the face is
    # found by halving, keeps its first mesh, and the faces round it are meshed with their shared curve pinned
    _ta, free, fixed = _region_model(gm)
    _first_mesh(gm)
    bad = free[-1]
    bad_com = np.asarray(gm.model.occ.getCenterOfMass(2, bad))
    bad0 = {k: v.copy() for k, v in _quads(gm, bad).items()}
    real = gm.model.mesh.generate

    def crashing(dim=3):
        # (in the copy: the face is there when a face's centre is the bad face's)
        if gm.model.getCurrent().endswith("_qqr") and any(
                np.linalg.norm(np.asarray(gm.model.occ.getCenterOfMass(2, s)) - bad_com) < 1e-6
                for _d, s in gm.model.getEntities(2)):
            os._exit(3)
        return real(dim)

    monkeypatch.setattr(gm.model.mesh, "generate", crashing)
    got = SQQ.remesh_region(gm, free, dict.fromkeys(free, 8.0), pinned=fixed)
    assert got.get("crash_faces") == 1, got
    assert bad not in got["faces"]
    after = _quads(gm, bad)
    assert all(np.array_equal(after[k], bad0[k]) for k in bad0)
    assert _seam_edges(gm) == 0


def test_a_face_whose_copy_does_not_match_the_main_model_keeps_its_first_mesh(gm, monkeypatch):
    # faces that touch without sharing a curve (a mid-surface not sewn) can be cut or merged in the copy, so its curves
    # are not found again: the copy is checked before anything is meshed, the face is found by halving and keeps its
    # first mesh, and the faces round it are meshed with their shared curve pinned
    _ta, free, fixed = _region_model(gm)
    _first_mesh(gm)
    bad = free[-1]
    bad_com = np.asarray(gm.model.occ.getCenterOfMass(2, bad))
    bad0 = {k: v.copy() for k, v in _quads(gm, bad).items()}
    real = gm.model.getParametrizationBounds

    def misfit(dim, tag):
        if gm.model.getCurrent().endswith("_qqr") and any(
                np.linalg.norm(np.asarray(gm.model.occ.getCenterOfMass(2, s)) - bad_com) < 1e-6
                for _d, s in gm.model.getEntities(2)):
            raise ValueError(f"{SQQ.MISFIT}: a curve of the copy was not found in the main model")
        return real(dim, tag)

    monkeypatch.setattr(gm.model, "getParametrizationBounds", misfit)
    got = SQQ.remesh_region(gm, free, dict.fromkeys(free, 8.0), pinned=fixed)
    assert got.get("misfit_faces") == 1, got
    assert bad not in got["faces"]
    after = _quads(gm, bad)
    assert all(np.array_equal(after[k], bad0[k]) for k in bad0)
    assert _seam_edges(gm) == 0


def _plate_with_holes(tmp_path, holes):
    pytest.importorskip("OCP.BRepPrimAPI")
    from tests.unit.engines.test_shell_bolt_rings import _plates

    return _plates(tmp_path, [(160.0, 100.0, 2.0, 0.0, holes)])


def test_a_whole_route_that_fails_meshes_the_part_as_before_with_the_refusal_recorded(tmp_path, monkeypatch):
    # SHMESH-116: the whole route refused (here: the quad re-mesh failing) never costs the part its mesh - it is meshed
    # again as before (washers on), and the record says the whole route was not kept
    from tests.unit.engines.test_shell_structured import _criteria

    from meshpipeline.engines.gmsh import shell_adapter as SA

    brep, rec = _plate_with_holes(tmp_path, [(40.0, 50.0, 12.0), (120.0, 50.0, 12.0)])
    monkeypatch.setattr(SQQ, "CLEAN_FREE", True)

    def broken(*_a, **_k):
        raise KeyError(-16)

    monkeypatch.setattr(SQQ, "remesh_region", broken)
    monkeypatch.setattr(SQQ, "whole_model", broken)        # (SHMESH-120: the in-model route's re-mesh)
    mesh, applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=_criteria())
    st = applied["quality"]["structure"]
    assert st["clean_free_whole"]["kept"] is False
    assert "KeyError" in str(st["clean_free_whole"]["why"])
    assert st["washers"] == 2
    assert mesh.n_elements > 0


def test_a_perforated_sheet_keeps_its_rings_and_takes_no_whole_route(tmp_path, monkeypatch):
    # SHMESH-116: past WHOLE_MAX_HOLES round holes the copy route's part is refused before anything is meshed (rings
    # round each hole are a perforated sheet's pattern); SHMESH-127: the in-model route has no such stand-aside
    from tests.unit.engines.test_shell_structured import _criteria

    from meshpipeline.engines.gmsh import shell_adapter as SA

    holes = [(30.0 + 33.0 * i, 30.0 + 40.0 * j, 8.0) for i in range(4) for j in range(2)]
    brep, rec = _plate_with_holes(tmp_path, holes)
    monkeypatch.setattr(SQQ, "CLEAN_FREE", True)
    monkeypatch.setattr(SA, "WHOLE_MAX_HOLES", 6)
    monkeypatch.setattr(SQQ, "IN_MODEL", False)
    _mesh, applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=_criteria())
    st = applied["quality"]["structure"]
    assert st["clean_free_whole"]["holes"] == 8
    assert st["washers"] == 8


def test_faces_that_touch_without_sharing_an_edge_are_told_apart_from_sewn_ones(gm):
    # SHMESH-116: two plates along one edge, not sewn - the whole route's copy could not be matched back; sewn, it can
    from meshpipeline.engines.gmsh import shell_adapter as SA

    gm.model.occ.addRectangle(0, 0, 0, 10, 10)
    gm.model.occ.addRectangle(10, 0, 0, 10, 10)
    gm.model.occ.synchronize()
    assert SA._not_sewn(gm)
    gm.model.occ.fragment(gm.model.occ.getEntities(2), [])
    gm.model.occ.synchronize()
    assert not SA._not_sewn(gm)
    assert len(gm.model.getEntities(2)) == 2


def test_a_flat_face_written_as_a_b_spline_is_flat_and_a_curved_one_is_not(gm):
    # SHMESH-118: a two-skin mid-surface writes every face as a B-spline - a flat one must still read as flat
    from meshpipeline.engines.gmsh import shell_structured as ST

    gm.model.occ.addRectangle(0, 0, 0, 40, 20)
    gm.model.occ.addCylinder(100, 0, 0, 0, 0, 30, 10)
    gm.model.occ.convertToNURBS(gm.model.occ.getEntities(2))
    gm.model.occ.synchronize()
    kinds = {t: gm.model.getType(2, t) for _d, t in gm.model.getEntities(2)}
    assert "Spline" in kinds[1], kinds          # (the plate)
    # (gmsh keeps the faces it converted beside the B-spline ones: every face lying in one z plane is flat, no other)
    for t in kinds:
        box = gm.model.getBoundingBox(2, t)
        assert ST._flat(gm, t) == (abs(box[5] - box[2]) < 1e-3), (t, kinds[t])


def test_the_round_holes_of_a_flat_b_spline_face_get_washers(tmp_path):
    # SHMESH-118: today's washer step took only gmsh "Plane" faces; the same plate written as B-splines (as the two-skin
    # mid-surface writes it) had no hole seen and no ring
    pytest.importorskip("OCP.BRepBuilderAPI")
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape
    from tests.unit.engines.test_shell_structured import _criteria

    from meshpipeline.engines.gmsh import shell_adapter as SA

    brep, rec = _plate_with_holes(tmp_path, [(40.0, 50.0, 12.0), (120.0, 50.0, 12.0)])
    shape = TopoDS_Shape()
    BRepTools.Read_s(shape, str(brep), BRep_Builder())
    nurbs = tmp_path / "nurbs.brep"
    BRepTools.Write_s(BRepBuilderAPI_NurbsConvert(shape, True).Shape(), str(nurbs))
    _mesh, applied = SA.mesh_shell(nurbs, rec, mm_per_unit=1.0, requirements=_criteria())
    st = applied["quality"]["structure"]
    assert st["holes"] == 2 and st["washers"] == 2


def test_a_round_hole_left_without_a_ring_keeps_the_hole_rules_count(tmp_path):
    # SHMESH-119: two holes too close together for washers - each rim still carries the hole rule's elements round it
    from tests.unit.engines.test_shell_structured import _criteria

    from meshpipeline.engines import shell_clean as SC
    from meshpipeline.engines.gmsh import shell_adapter as SA

    brep, rec = _plate_with_holes(tmp_path, [(70.0, 50.0, 7.0), (79.0, 50.0, 7.0)])
    mesh, applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=_criteria())
    st = applied["quality"]["structure"]
    assert st["washers"] == 0 and st["holes_counted"] == 2, {k: st.get(k) for k in ("washers", "no_washer")}
    xyz = mesh.xyz
    for cx in (70.0, 79.0):
        on_rim = np.abs(np.hypot(xyz[:, 0] - cx, xyz[:, 1] - 50.0) - 3.5) < 1e-6
        assert int(on_rim.sum()) >= SC.hole_rule(7.0, 10.0)


def test_the_short_edge_merge_never_takes_a_held_rim_node():
    # SHMESH-119: an edge under the floor is merged (SHMESH-12) - but not when an end is on a round hole's rim
    from meshpipeline.engines import shell_mesh

    xyz = np.array([[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0], [20, 0, 0], [20, 10, 0], [10, 5, 0],
                    [10, 5.3, 0]], float)
    Q = np.array([[0, 1, 6, 3], [1, 4, 5, 6]], dtype=np.int64)
    T = np.array([[6, 7, 3], [6, 5, 7], [7, 2, 3], [7, 5, 2]], dtype=np.int64)
    limit = np.array([1.0])
    *_r, merged = shell_mesh.collapse_short(xyz, Q, T, [0, 0], [0] * 4, limit)
    *_h, held = shell_mesh.collapse_short(xyz, Q, T, [0, 0], [0] * 4, limit, frozenset({7}))
    assert (merged, held) == (1, 0)


def test_a_perforated_sheet_takes_the_in_model_route_with_its_rings(tmp_path, monkeypatch):
    # SHMESH-127: many holes are no reason to refuse the whole part in the model
    from tests.unit.engines.test_shell_structured import _criteria

    from meshpipeline.engines.gmsh import shell_adapter as SA

    holes = [(30.0 + 33.0 * i, 30.0 + 40.0 * j, 8.0) for i in range(4) for j in range(2)]
    brep, rec = _plate_with_holes(tmp_path, holes)
    monkeypatch.setattr(SQQ, "CLEAN_FREE", True)
    monkeypatch.setattr(SA, "WHOLE_MAX_HOLES", 6)
    mesh, applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=_criteria())
    st = applied["quality"]["structure"]
    assert "holes" not in (st.get("clean_free_whole") or {})
    assert st["washers"] == 8 and mesh.n_elements > 0



def test_faces_past_nastrans_limits_are_meshed_again_as_triangles(tmp_path, monkeypatch):
    # SHMESH-136: trouble mended locally - the faces holding elements past Nastran's limits meshed again as all
    # triangles, the clean mesh kept (never today's), the record telling it
    import numpy as np
    from tests.unit.engines.test_shell_structured import _criteria

    from meshpipeline.engines.gmsh import shell_adapter as SA

    brep, rec = _plate_with_holes(tmp_path, [(40.0, 50.0, 12.0), (120.0, 50.0, 12.0)])
    real = SA._mesh_path

    def told(*a, **k):
        mesh, applied, past_n = real(*a, **k)
        if not SA._TRI_FACES[0]:
            applied.setdefault("quality", {})["nastran_past"] = {"taper": 3}
        return mesh, applied, past_n

    monkeypatch.setattr(SA, "_mesh_path", told)
    monkeypatch.setattr(SA, "_bad_faces", lambda m: {int(np.bincount(np.asarray(m.face_of)).argmax())})
    mesh, applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=_criteria())
    st = applied["quality"]["structure"]
    rep = st["clean_tri_repair"]
    assert rep["faces"] == 1 and rep["rounds"][0]["kept"] and rep["rounds"][0]["past_after"] == 0
    assert rep["tria_share"] > 0.2 and len(mesh.trias) > 0
    assert (st.get("clean_free_whole") or {}).get("kept") is not False
    assert any("meshed again as triangles" in n for n in mesh.notes)
    assert not SA._TRI_FACES[0]
