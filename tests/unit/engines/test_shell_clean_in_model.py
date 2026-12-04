"""SHMESH-120..135: the whole part's quad mesh made in the model (no copy), washers kept round its holes."""
from __future__ import annotations

import math
from collections import Counter

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_quadqs as SQQ
from meshpipeline.engines.gmsh import shell_structured as ST

#: SHMESH-140: these tests fork gmsh's quad mesher themselves (tests/unit/conftest.py)
pytestmark = pytest.mark.forks_quad_mesher


@pytest.fixture
def gm():
    import gmsh

    gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("shell")
    yield gmsh
    gmsh.finalize()


def _segments(gmsh, c: int) -> int:
    _t, _tags, nodes = gmsh.model.mesh.getElements(1, c)
    return int(sum(len(x) for x in nodes) // 2) if nodes else 0


def _edges(gmsh) -> Counter:
    cnt: Counter = Counter()
    types, _tags, conns = gmsh.model.mesh.getElements(2)
    for et, c in zip(types, conns, strict=True):
        k = 4 if int(et) == 3 else 3
        for e in np.asarray(c, dtype=np.int64).reshape(-1, k):
            for i in range(k):
                a, b = int(e[i]), int(e[(i + 1) % k])
                cnt[(min(a, b), max(a, b))] += 1
    return cnt


def _plate_with_rings(gmsh, n: int = 12):
    """A plate with two holes, each in an annulus face (a washer's ring drawn), the annuli's curves at n."""
    occ = gmsh.model.occ
    r = occ.addRectangle(0, 0, 0, 100, 60)
    d2, d4 = occ.addDisk(30, 30, 0, 10, 10), occ.addDisk(70, 30, 0, 8, 8)
    h1, h2 = occ.addDisk(30, 30, 0, 5, 5), occ.addDisk(70, 30, 0, 4, 4)
    a1 = occ.cut([(2, d2)], [(2, h1)], removeTool=False)[0]
    a2 = occ.cut([(2, d4)], [(2, h2)], removeTool=False)[0]
    pl = occ.cut([(2, r)], [(2, h1), (2, h2)])[0]
    occ.fragment(pl, a1 + a2)
    occ.synchronize()
    faces = [t for _d, t in gmsh.model.getEntities(2)]
    rings = [t for t in faces if occ.getMass(2, t) < 300]
    held = {}
    for t in rings:
        for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False):
            gmsh.model.mesh.setTransfiniteCurve(abs(c), n + 1)
            held[abs(c)] = n
    gmsh.option.setNumber("Mesh.RecombineAll", 1)
    gmsh.option.setNumber("Mesh.MeshSizeMax", 3.0)
    gmsh.model.mesh.generate(2)
    return faces, rings, held


def test_the_whole_part_is_meshed_in_the_model_with_held_counts_and_rings_after(gm):
    faces, rings, held = _plate_with_rings(gm)
    out = SQQ.whole_model(gm, faces, held, set(rings), budget_s=200.0)
    assert out["kept"] == len(faces), out
    # every held curve keeps its count (the quad mesher was given half of it), the rings are meshed from them
    for c, n in held.items():
        assert _segments(gm, c) == n
    for t in rings:
        _ty, et, _en = gm.model.mesh.getElements(2, t)
        assert sum(len(x) for x in et) > 0
    # conformal: every edge is held by one or two elements, and the one-element edges are the part's rims only
    cnt = _edges(gm)
    assert max(cnt.values()) == 2
    rim = sum(_segments(gm, c) for _d, c in gm.model.getEntities(1) if len(gm.model.getAdjacencies(1, c)[0]) == 1)
    assert sum(1 for v in cnt.values() if v == 1) == rim
    # the count aimed at the first mesh's
    lo, hi = SQQ.IN_MODEL_BAND
    first = out["first"]["elements"]
    assert out["tries"] and (lo * first <= out["tries"][-1][1] <= hi * first or len(out["tries"]) == SQQ.IN_MODEL_TRIES)


def test_a_failed_quad_mesh_leaves_the_first_mesh_as_it_was(gm, monkeypatch):
    faces, rings, held = _plate_with_rings(gm)
    before = gm.model.mesh.getNodes()[0].tolist()

    def broken(*_a, **_k):
        raise RuntimeError("no")

    monkeypatch.setattr(SQQ, "_in_model_child", broken)
    out = SQQ.whole_model(gm, faces, held, set(rings), budget_s=60.0)
    assert out["kept"] == 0 and out["why"]
    assert gm.model.mesh.getNodes()[0].tolist() == before


def test_the_face_gmsh_stopped_on_is_read_from_its_log(tmp_path):
    log = tmp_path / "qqm.log"
    log.write_text("Info    : Meshing surface 3 (BSpline surface, Frontal-Delaunay)\nInfo    : Meshing surface 17\n")
    assert SQQ._culprit(str(log)) == 17
    log.write_text("Info    : Meshing surface 47\nInfo    : - Face 27: optimize quad mesh topology\nError   : x\n")
    assert SQQ._culprit(str(log)) == 27
    log.write_text("Info    : nothing here\n")
    assert SQQ._culprit(str(log)) is None


def test_faces_small_against_their_size_are_told(gm):
    occ = gm.model.occ
    occ.addRectangle(0, 0, 0, 100, 60)       # roomy
    occ.addRectangle(0, 100, 0, 100, 4)      # narrow strip
    occ.addRectangle(0, 200, 0, 8, 8)        # small
    occ.synchronize()
    small = SQQ.small_faces(gm, [1, 2, 3], {1: 5.0, 2: 5.0, 3: 5.0})
    assert small == {2, 3}


def test_the_first_meshs_sizes_are_its_elements_mean_edges_held_under_the_ceiling(gm):
    gm.model.occ.addRectangle(0, 0, 0, 40, 20)
    gm.model.occ.synchronize()
    gm.option.setNumber("Mesh.MeshSizeMax", 4.0)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    gm.model.mesh.generate(2)
    st = SQQ._first_sizes(gm, [1], None)
    assert st is not None and st.shape[1] == 12
    assert 2.0 < float(np.median(st[:, 9])) < 5.0
    capped = SQQ._first_sizes(gm, [1], 3.0)
    assert float(capped[:, 9:].max()) <= SQQ.IN_MODEL_CEIL * 3.0 + 1e-12
    assert SQQ._first_sizes(gm, [], None) is None


def test_a_rims_count_is_asked_not_held(gm, monkeypatch):
    # SHMESH-125: a soft curve may come back with another count; a held one may not
    faces, rings, held = _plate_with_rings(gm)
    rim = next(abs(c) for _d, c in gm.model.getBoundary([(2, t) for t in faces if t not in rings], oriented=False)
               if abs(c) not in held)
    ask = dict(held)
    ask[rim] = 2                     # (far too few: the quad mesher is given 1 segment for it)
    out = SQQ.whole_model(gm, faces, ask, set(rings), budget_s=200.0, soft={rim})
    assert out["kept"] == len(faces), out


def test_washer_counts_are_even_on_every_piece_of_a_hole_when_asked(gm):
    occ = gm.model.occ
    # a hole drawn as three arcs of unequal length
    c = occ.addPoint(0, 0, 0)
    p = [occ.addPoint(5 * math.cos(a), 5 * math.sin(a), 0) for a in (0.0, 2.0, 3.6)]
    arcs = [occ.addCircleArc(p[0], c, p[1]), occ.addCircleArc(p[1], c, p[2]), occ.addCircleArc(p[2], c, p[0])]
    ring = occ.addCircle(0, 0, 0, 8)
    occ.synchronize()
    w = ST.Washer(face=0, owner=0, hole=arcs, centre=np.zeros(3), normal=np.array([0.0, 0, 1]),
                  xaxis=np.array([1.0, 0, 0]), r=5.0, R=8.0, n=12, rows=1, out_mm=4.0)
    w.hole_after, w.ring = arcs, ring
    ST.set_counts(gm, [w], even=True)
    gm.model.mesh.generate(1)
    got = [_segments(gm, a) for a in arcs]
    assert sum(got) == 12 and all(k % 2 == 0 for k in got), got


def _drilled_cylinder(gmsh):
    occ = gmsh.model.occ
    cyl = occ.addCylinder(0, 0, -50, 0, 0, 100, 60)
    box = occ.addBox(-100, -100, -60, 200, 100, 120)
    occ.intersect([(3, cyl)], [(3, box)])
    occ.synchronize()
    side = max((t for _d, t in gmsh.model.getEntities(2) if gmsh.model.getType(2, t) == "Cylinder"),
               key=lambda t: occ.getMass(2, t))
    keep = occ.copy([(2, side)])
    occ.remove(occ.getEntities(3), recursive=True)
    occ.synchronize()
    drill = occ.addCylinder(0, -100, 0, 0, 100, 0, 5)
    out, _m = occ.cut(keep, [(3, drill)])
    occ.synchronize()
    return out[0][1]


def test_a_round_hole_of_a_curved_face_is_found_and_its_ring_drawn_on_the_face(gm):
    t = _drilled_cylinder(gm)
    _l, loops = ST._curve_loops(gm, t)
    hole = min(([abs(int(c)) for c in cl] for cl in loops), key=lambda cl: sum(gm.model.occ.getMass(1, c) for c in cl))
    assert ST._circle_of(gm, hole) is None                 # (not a flat circle: it bends with the face)
    got = ST._circle_curved(gm, hole)
    assert got is not None and abs(got[1] - 5.0) < 0.05
    tag_of = {t: 0}
    ws, skipped, _lines = ST.plan_washers(gm, tag_of, {t: 4.0}, lambda r_mm, k: 3.0, 1.0, curved=True)
    assert len(ws) == 1 and ws[0].curved, skipped
    drawn = ST.imprint(gm, ws, tag_of)
    assert drawn and drawn[0].annulus in tag_of
    # the annulus lies on the cylinder: its nodes, once meshed, are on the radius 60
    gm.option.setNumber("Mesh.MeshSizeMax", 2.0)
    ST.set_counts(gm, drawn)
    gm.model.mesh.generate(2)
    _tags, xyz, _p = gm.model.mesh.getNodes(2, drawn[0].annulus, includeBoundary=True)
    X = np.asarray(xyz, dtype=float).reshape(-1, 3)
    assert np.allclose(np.hypot(X[:, 0], X[:, 1]), 60.0, atol=1e-3)


def test_a_face_the_quad_mesher_stops_on_is_meshed_after_it_and_the_rest_kept(gm, monkeypatch):
    # SHMESH-127: local trouble never costs the whole mesh - the face named in its log goes to Frontal-Delaunay
    faces, rings, held = _plate_with_rings(gm)
    plate = next(t for t in faces if t not in rings)
    real = SQQ._in_model_child
    seen: list[set] = []

    def flaky(gmsh, hold, hidden, factor, log, small=frozenset(), *rest):
        seen.append(set(small))
        if plate not in small:
            with open(log, "a") as fh:
                fh.write(f"Info    : - Face {plate}: optimize quad mesh topology\n")
            raise RuntimeError("crash")
        return real(gmsh, hold, hidden, factor, log, small, *rest)

    monkeypatch.setattr(SQQ, "_in_model_child", flaky)
    monkeypatch.setattr(SQQ, "_forked", lambda fn, _t: _raise_no_answer(fn))
    out = SQQ.whole_model(gm, faces, held, set(rings), budget_s=200.0)
    assert out["kept"] == len(faces), out
    assert out.get("crash_faces") == 1 and plate in seen[-1]
    for t in faces:
        _ty, et, _en = gm.model.mesh.getElements(2, t)
        assert sum(len(x) for x in et) > 0


def _raise_no_answer(fn):
    try:
        return fn()
    except RuntimeError as exc:
        raise SQQ._NoAnswer() from exc


def test_a_held_count_the_quad_mesher_changed_is_told_not_refused(gm, monkeypatch):
    faces, rings, held = _plate_with_rings(gm)
    rim = next(abs(c) for _d, c in gm.model.getBoundary([(2, t) for t in faces if t not in rings], oriented=False)
               if abs(c) not in held)
    ask = dict(held)
    ask[rim] = 2
    out = SQQ.whole_model(gm, faces, ask, set(rings), budget_s=200.0)
    assert out["kept"] == len(faces), out


def test_a_seamed_face_is_known(gm):
    gm.model.occ.addCylinder(0, 0, 0, 0, 0, 10, 3)
    gm.model.occ.addRectangle(20, 0, 0, 5, 5)
    gm.model.occ.synchronize()
    side = next(t for _d, t in gm.model.getEntities(2) if gm.model.getType(2, t) == "Cylinder")
    flat = next(t for _d, t in gm.model.getEntities(2) if gm.model.getType(2, t) == "Plane"
                and gm.model.occ.getMass(2, t) == pytest.approx(25.0))
    assert SQQ._seamed(gm, side) and not SQQ._seamed(gm, flat)


def test_the_first_meshs_sizes_can_be_held_over_a_floor(gm):
    gm.model.occ.addRectangle(0, 0, 0, 40, 20)
    gm.model.occ.synchronize()
    gm.option.setNumber("Mesh.MeshSizeMax", 1.0)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    gm.model.mesh.generate(2)
    st = SQQ._first_sizes(gm, [1], None, 2.5)
    assert float(st[:, 9:].min()) >= 2.5 - 1e-12


def test_quad_normals_from_node_parameters_match_the_projected_ones(gm):
    # SHMESH-129: the cheap normals (inside nodes' own parameters) agree with each quad's centre projected
    gm.model.occ.addCylinder(0, 0, 0, 0, 0, 20, 10)
    gm.model.occ.synchronize()
    side = next(t for _d, t in gm.model.getEntities(2) if gm.model.getType(2, t) == "Cylinder")
    gm.option.setNumber("Mesh.MeshSizeMax", 2.0)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    gm.model.mesh.generate(2)
    tags, xyz, par = gm.model.mesh.getNodes(2, side, includeBoundary=True)
    X = dict(zip(tags.tolist(), np.asarray(xyz).reshape(-1, 3), strict=True))
    nt, _x, np_ = gm.model.mesh.getNodes(2, side)
    uv = dict(zip(nt.tolist(), np.asarray(np_).reshape(-1, 2).tolist(), strict=True))
    types, _et, conns = gm.model.mesh.getElements(2, side)
    quads = [tuple(q) for ty, cc in zip(types, conns, strict=True) if ty == 3 for q in cc.reshape(-1, 4).tolist()]
    got = SQQ._quad_normals(gm, side, quads, X, uv)
    ref = SQQ._normals(gm, side, np.asarray([[X[v] for v in q] for q in quads]).mean(axis=1))
    assert float(np.einsum("ij,ij->i", got, ref).min()) > 0.95


def test_points_are_put_onto_a_curved_face_from_parameters_near_them(gm):
    # SHMESH-129: Newton steps from a nearby parameter land on the face, as the from-scratch projection does
    gm.model.occ.addCylinder(0, 0, 0, 0, 0, 20, 10)
    gm.model.occ.synchronize()
    side = next(t for _d, t in gm.model.getEntities(2) if gm.model.getType(2, t) == "Cylinder")
    rng = np.random.default_rng(1)
    a, z = rng.uniform(0.5, 2.5, 40), rng.uniform(2, 18, 40)
    Y = np.column_stack([10.4 * np.cos(a), 10.4 * np.sin(a), z])        # (0.4 off the face)
    _on, uv = gm.model.getClosestPoint(2, side, Y.ravel().tolist())
    start = np.asarray(uv).reshape(-1, 2) + 0.05                          # (a guess near, not exact)
    P, U = SQQ._project_near(gm, side, start, Y)
    assert np.allclose(np.hypot(P[:, 0], P[:, 1]), 10.0, atol=1e-6)
    ref = np.asarray(_on).reshape(-1, 3)
    assert float(np.abs(P - ref).max()) < 1e-3


def _two_plates_with_a_chopped_seam(gmsh):
    """Two plates sharing a seam drawn as five curves, three of them far shorter than the element size."""
    occ = gmsh.model.occ
    pts = [occ.addPoint(x, y, 0) for x, y in [(0, 0), (40, 0), (80, 0), (80, 40), (40, 40), (0, 40)]]
    mid = [occ.addPoint(40, y, 0) for y in (15.0, 15.6, 16.0, 30.0)]
    ln = occ.addLine
    c0, c1, c2, c3, c4, c5 = (ln(pts[0], pts[1]), ln(pts[1], pts[2]), ln(pts[2], pts[3]), ln(pts[3], pts[4]),
                              ln(pts[4], pts[5]), ln(pts[5], pts[0]))
    seam = [ln(pts[1], mid[0]), ln(mid[0], mid[1]), ln(mid[1], mid[2]), ln(mid[2], mid[3]), ln(mid[3], pts[4])]
    s1 = occ.addPlaneSurface([occ.addCurveLoop([c0, *seam, c4, c5])])
    s2 = occ.addPlaneSurface([occ.addCurveLoop([c1, c2, c3] + [-c for c in reversed(seam)])])
    occ.synchronize()
    return [s1, s2], seam, mid


def test_short_curves_on_a_smooth_seam_are_chained(gm):
    faces, seam, _mid = _two_plates_with_a_chopped_seam(gm)
    chains = SQQ.vt_chains(gm, faces, dict.fromkeys(faces, 4.0), set())
    # (the point at 30 joins two long curves: a place the mesh may stop, so the chain ends there)
    assert len(chains) == 1 and sorted(c for c, _s in chains[0]) == sorted(seam[:4])
    # a held curve, or a corner, stops it
    assert SQQ.vt_chains(gm, faces, dict.fromkeys(faces, 4.0), {seam[1]}) == [] or all(
        seam[1] not in [c for c, _s in ch] for ch in SQQ.vt_chains(gm, faces, dict.fromkeys(faces, 4.0), {seam[1]}))
    # large elements against long curves: nothing short, no chain
    assert SQQ.vt_chains(gm, faces, dict.fromkeys(faces, 0.5), set()) == []


def test_the_mesh_runs_evenly_along_a_chopped_seam(gm, monkeypatch):
    monkeypatch.setattr(SQQ, "IN_MODEL_VT", True)      # (measured off by default: kept for the lab)
    faces, seam, mid = _two_plates_with_a_chopped_seam(gm)
    gm.option.setNumber("Mesh.MeshSizeMax", 4.0)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    gm.model.mesh.generate(2)
    out = SQQ.whole_model(gm, faces, {}, set(), budget_s=200.0, face_size=dict.fromkeys(faces, 4.0))
    assert out["kept"] == len(faces) and out.get("vt_chains") == 1, out
    ys = []
    for c in seam:
        _t, x, _p = gm.model.mesh.getNodes(1, c, includeBoundary=True)
        ys += np.asarray(x).reshape(-1, 3)[:, 1].tolist()
    ys = sorted({round(y, 6) for y in ys})
    gaps = np.diff(ys)
    # the points 15.0 / 15.6 / 16.0 pinned nodes 0.4 mm apart: slid (each at most a quarter of the size) wider
    assert float(gaps.min()) > 0.5, ys


def test_a_web_between_rings_narrow_for_its_size_stands_aside(gm):
    # SHMESH-131: twice the area over the boundary's length against twice the element size
    faces, rings, _held = _plate_with_rings(gm)
    plate = [t for t in faces if t not in rings]
    assert SQQ._aside_faces(gm, plate, set(rings), dict.fromkeys(plate, 3.0)) == set()
    assert SQQ._aside_faces(gm, plate, set(rings), dict.fromkeys(plate, 20.0)) == set(plate)
    # (no ring beside it: never)
    assert SQQ._aside_faces(gm, plate, set(), dict.fromkeys(plate, 20.0)) == set()


def _perforated_plate(gmsh, n: int, pitch: float = 10.0, r: float = 3.0):
    """A plate n holes long in one row, the webs between them pitch - 2 r wide."""
    occ = gmsh.model.occ
    p = occ.addRectangle(0, 0, 0, pitch * n, pitch)
    holes = [(2, occ.addDisk(pitch * (i + 0.5), pitch / 2, 0, r, r)) for i in range(n)]
    occ.cut([(2, p)], holes)
    occ.synchronize()
    return [t for _d, t in gmsh.model.getEntities(2)]


def test_a_face_with_many_holes_and_narrow_webs_stands_aside_without_rings(gm):
    # SHMESH-135: no washer rings on this route - the holes in the face itself count
    faces = _perforated_plate(gm, 9)
    assert SQQ._aside_faces(gm, faces, set(), dict.fromkeys(faces, 4.0)) == set(faces)
    assert SQQ.perforated_share(gm, faces, dict.fromkeys(faces, 4.0)) == 1.0
    # (elements small against its webs: kept on the route)
    assert SQQ._aside_faces(gm, faces, set(), dict.fromkeys(faces, 0.5)) == set()


def test_a_face_with_a_few_holes_is_not_a_perforated_sheet(gm):
    faces = _perforated_plate(gm, 4)
    assert SQQ._aside_faces(gm, faces, set(), dict.fromkeys(faces, 4.0)) == set()
    assert SQQ.perforated_share(gm, faces, dict.fromkeys(faces, 4.0)) == 0.0


def test_faces_repaired_as_triangles_are_meshed_after_as_triangles(gm, monkeypatch):
    # SHMESH-133: the child meshes the faces it is told to as triangles, the rest as quads
    faces, rings, held = _plate_with_rings(gm)
    plate = next(t for t in faces if t not in rings)
    res = SQQ._forked(lambda: SQQ._in_model_child(gm, held, set(rings), 1.0 / SQQ.IN_MODEL_SHRINK, "/dev/null",
                                                  {plate}, None, None, None, {plate}), 120.0)
    types = res["ents"][(2, plate)][3]
    assert types == [2], types
    for t in rings:
        assert 3 in res["ents"][(2, t)][3]


def test_a_narrow_ring_is_one_row_of_quads_with_its_nodes_paired():
    # SHMESH-136: a 0.4 mm ring between two circles (a tube meeting its flange) - its triangles could only be needles;
    # with both circles at one count it is one row of quads, inside Nastran's limits
    import gmsh

    from meshpipeline.engines import shell_quality as SQ

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        occ.cut([(2, occ.addDisk(0, 0, 0, 157.5, 157.5))], [(2, occ.addDisk(0, 0, 0, 157.1, 157.1))])
        occ.synchronize()
        (_d, t), = gmsh.model.getEntities(2)
        assert SQQ._ring_sides(gmsh, t) is not None and SQQ._narrow(gmsh, t, 12.0)
        for loop in SQQ._ring_sides(gmsh, t):
            for c in loop:
                gmsh.model.mesh.setTransfiniteCurve(c, 81)
        gmsh.model.mesh.generate(1)
        assert SQQ._zip_ring(gmsh, t)
        types, _et, en = gmsh.model.mesh.getElements(2, t)
        assert list(types) == [3] and len(en[0]) // 4 == 80
        nt, nx, _p = gmsh.model.mesh.getNodes()
        X = dict(zip(nt.tolist(), np.asarray(nx).reshape(-1, 3), strict=True))
        P = np.asarray([X[v] for v in en[0].tolist()], dtype=float)
        past = SQ._quad_past(SQ.quad_measures(P, np.arange(len(P)).reshape(-1, 4)), SQ.IN_FORCE)
        assert int(past.sum()) == 0
    finally:
        gmsh.finalize()


def test_a_forked_mesher_that_uses_no_cpu_is_stopped_as_stuck_not_at_its_time(monkeypatch):
    # SHMESH-140: a child waiting on a lock it inherited at the fork sits at 0% CPU; it is stopped once idle, not at
    # its full time
    import time

    monkeypatch.setattr(SQQ, "FORK_IDLE_S", 1.0)
    t0 = time.monotonic()
    with pytest.raises(TimeoutError, match="stuck"):
        SQQ._forked(lambda: time.sleep(30), 20.0)
    assert time.monotonic() - t0 < 10.0
    assert SQQ._forked(lambda: sum(range(10)), 20.0) == 45


def test_a_quad_mesher_forked_after_the_staged_box_is_read_still_meshes(tmp_path):
    # SHMESH-140: gmsh's STL bounds start OpenCASCADE's thread pool; a process forked after that has the pool but not
    # its threads, and gmsh's quad mesher waited on them forever (read here: "stuck: no CPU used" after 19 s on this
    # box; read in a child of its own: 0.3 s). Run in a fresh process: this one may hold the pool already
    import subprocess
    import sys
    import textwrap

    import gmsh

    if gmsh.isInitialized():
        gmsh.finalize()
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 0.2, 0.1, 0.05)
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "box.step"))
    finally:
        gmsh.finalize()
    code = textwrap.dedent("""
        import sys
        from meshpipeline.engines import fea_driver as FD
        from meshpipeline.engines.gmsh import shell_quadqs as SQQ
        box, diag = FD._metre_box(sys.argv[1])
        def mesh():
            import gmsh
            gmsh.initialize(["-noenv"], readConfigFiles=False)
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.occ.importShapes(sys.argv[1])
            gmsh.model.occ.synchronize()
            gmsh.option.setNumber("Mesh.MeshSizeMax", 0.01)
            gmsh.option.setNumber("Mesh.Algorithm", 11)
            gmsh.model.mesh.generate(2)
            n = sum(len(t) for t in gmsh.model.mesh.getElements(2)[1])
            gmsh.finalize()
            return n
        print(round(diag, 6), SQQ._forked(mesh, 60.0))
        """)
    got = subprocess.run([sys.executable, "-c", code, str(tmp_path / "box.step")], capture_output=True, text=True,
                         timeout=300)
    assert got.returncode == 0, got.stderr[-2000:]
    diag, n = got.stdout.split()[-2:]
    assert float(diag) == pytest.approx(math.sqrt(0.2**2 + 0.1**2 + 0.05**2), rel=0.05) and int(n) > 100


def test_a_process_that_cannot_fork_the_quad_mesher_is_found(tmp_path):
    # SHMESH-140: gmsh's STL bounds leave a process whose forked quad mesher waits forever; the canary finds it (a
    # fresh process: this one may hold the pool already), and every later fork from it fails at once
    import subprocess
    import sys
    import textwrap

    code = textwrap.dedent("""
        import time
        import gmsh
        from meshpipeline.engines.gmsh import shell_quadqs as SQQ
        clean = SQQ.fork_poisoned()
        gmsh.initialize(["-noenv"], readConfigFiles=False)
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCBoundsUseStl", 1)
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.model.getBoundingBox(-1, -1)
        gmsh.finalize()
        t0 = time.monotonic()
        found = SQQ.fork_poisoned()
        t1 = time.monotonic()
        try:
            SQQ._forked(lambda: 1, 60.0)
            words = "forked"
        except TimeoutError as exc:
            words = str(exc)
        print(clean, found, round(t1 - t0, 1), round(time.monotonic() - t1, 1), "|", words)
        """)
    got = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
    assert got.returncode == 0, got.stderr[-2000:]
    head, words = got.stdout.strip().splitlines()[-1].split(" | ")
    clean, found, took, after = head.split()
    assert (clean, found) == ("False", "True") and float(took) < 10.0 and float(after) < 1.0
    assert "SHMESH-140" in words


def test_a_fresh_process_takes_on_the_settings_and_run_state_it_is_handed():
    # SHMESH-140: a spawned shell run gets what a fork gave it - a module's settings set, its run state's dicts and
    # lists filled in place (every name bound to them sees it)
    from meshpipeline.engines.gmsh import shell_adapter as SA

    state = SA.module_state()
    assert state["meshpipeline.engines.gmsh.shell_quadqs"]["PLACE_ASIDE"] is SQQ.PLACE_ASIDE
    # ...but not what is true of this process only: a fresh process handed "poisoned" took today's mesh
    assert not ({"_POISONED", "_CLEAN_TIDS"} & set(state["meshpipeline.engines.gmsh.shell_quadqs"]))
    clock = SA._CLOCK
    was_c, was_flag = dict(clock), SQQ.CANARY_IDLE_S
    try:
        SA.apply_state({"meshpipeline.engines.gmsh.shell_adapter": {"_CLOCK": {"t0": 1.5}},
                        "meshpipeline.engines.gmsh.shell_quadqs": {"CANARY_IDLE_S": 7.0},
                        "meshpipeline.no_such_module": {"X": 1}})
        assert SA._CLOCK is clock and clock == {"t0": 1.5} and SQQ.CANARY_IDLE_S == 7.0
    finally:
        clock.clear()
        clock.update(was_c)
        SQQ.CANARY_IDLE_S = was_flag


def test_a_try_out_of_time_goes_again_without_the_cavity_remeshing_before_a_face_is_given_up(gm, monkeypatch):
    # SHMESH-148: gmsh's 0 is ALL its topology methods; the next try is 110 (no cavity remeshing), no face lost
    faces, rings, held = _plate_with_rings(gm)
    real = SQQ._in_model_child
    topos: list = []

    def slow(gmsh, hold, hidden, factor, log, small, sizes, topo, *rest):
        topos.append(topo)
        if topo != SQQ.IN_MODEL_TOPO_LIGHT:
            raise TimeoutError("ran out of time")
        return real(gmsh, hold, hidden, factor, log, small, sizes, topo, *rest)

    monkeypatch.setattr(SQQ, "_in_model_child", slow)
    monkeypatch.setattr(SQQ, "_forked", lambda fn, _t: fn())
    out = SQQ.whole_model(gm, faces, held, set(rings), budget_s=200.0)
    assert topos[:2] == [SQQ.IN_MODEL_TOPO, SQQ.IN_MODEL_TOPO_LIGHT]
    assert out["kept"] == len(faces) and not out.get("crash_faces")
    assert out["topology_optimisation"] == "no cavity remeshing"


def test_a_big_part_starts_without_the_cavity_remeshing(gm, monkeypatch):
    faces, rings, held = _plate_with_rings(gm)
    real = SQQ._in_model_child
    topos: list = []

    def seen(gmsh, hold, hidden, factor, log, small, sizes, topo, *rest):
        topos.append(topo)
        return real(gmsh, hold, hidden, factor, log, small, sizes, topo, *rest)

    monkeypatch.setattr(SQQ, "IN_MODEL_TOPO_BIG", 10)
    monkeypatch.setattr(SQQ, "_in_model_child", seen)
    monkeypatch.setattr(SQQ, "_forked", lambda fn, _t: fn())
    out = SQQ.whole_model(gm, faces, held, set(rings), budget_s=200.0)
    assert topos and set(topos) == {SQQ.IN_MODEL_TOPO_LIGHT}
    assert out["kept"] == len(faces) and out.get("topology_light")


def test_the_sizes_view_is_thinned_to_the_middle_size_keeping_the_fine_places():
    # SHMESH-148: a 100 x 100 plate in 1 mm triangles, sizes 4 to 6 (as a first mesh's are) except a 2 x 2 patch of
    # 0.5 - thinned to about 100
    rng = np.random.default_rng(5)
    rows = []
    for i in range(100):
        for j in range(100):
            for tri in (((i, j), (i + 1, j), (i + 1, j + 1)), ((i, j), (i + 1, j + 1), (i, j + 1))):
                s = 0.5 if (40 <= i < 42 and 40 <= j < 42) else float(rng.uniform(4.0, 6.0))
                rows.append([c for p in tri for c in (*p, 0.0)] + [s, s, s])
    V = np.array(rows, dtype=float)
    out = SQQ._thin_view(V, 100)
    assert 80 <= len(out) <= 400                               # (the cell with the patch keeps its 200 rows)
    assert out[:, 9].min() == 0.5                              # (the fine patch keeps its size)
    plain = out[out[:, 9] > 1.0, 9]
    assert 4.7 <= float(np.median(plain)) <= 5.3               # (the middle size, not the smallest)


def test_the_smoother_judges_nodes_that_share_no_quad_together(gm):
    """SHMESH-148: the settle step moves the nodes of a group sharing no quad all at once - each still only where none
    of its quads gets worse - and evens a shaken grid."""
    gmsh = gm
    gmsh.model.occ.addRectangle(0, 0, 0, 10, 10)
    gmsh.model.occ.synchronize()
    t = int(gmsh.model.getEntities(2)[0][1])
    n = 11
    ij = [(i, j) for i in range(n) for j in range(n)]
    edge = [p for p in ij if 0 in p or n - 1 in p]
    order = edge + [p for p in ij if p not in edge]
    at = {p: k for k, p in enumerate(order)}
    rng = np.random.default_rng(3)
    X = np.array([[i, j, 0.0] for i, j in order], dtype=float)
    nb_ = len(edge)
    X[nb_:, :2] += rng.uniform(-0.3, 0.3, (len(X) - nb_, 2))
    lq = [(at[(i, j)], at[(i + 1, j)], at[(i + 1, j + 1)], at[(i, j + 1)]) for i in range(n - 1) for j in range(n - 1)]
    Q = np.asarray(lq)
    N = np.tile([0.0, 0.0, 1.0], (len(lq), 1))
    grid = np.array([[i, j, 0.0] for i, j in order], dtype=float)
    worst0, off0 = SQQ._jacs(X[Q], N).min(), np.abs(X[nb_:] - grid[nb_:]).mean()
    SQQ._smooth(gmsh, t, X, lq, nb_, 6)
    assert SQQ._jacs(X[Q], N).min() >= worst0
    assert np.abs(X[nb_:] - grid[nb_:]).mean() < 0.5 * off0
    assert np.allclose(X[:nb_], grid[:nb_])                    # (the edge nodes stay)
    ins = np.arange(nb_, len(X))
    groups = SQQ._apart(ins, [[k for k, q in enumerate(lq) if i in q] for i in ins], len(lq))
    assert sorted(int(j) for g, _kk, _at in groups for j in g) == list(range(len(ins)))
    for g, kk, _at in groups:
        assert len(set(kk.tolist())) == len(kk)                # (no quad twice in a group)
