"""SHMESH-153/154: the quasi-structured quad layout survives one bad face - a hole cut into arcs keeps its ring, a face
gmsh will not mesh after the quad mesher goes back to it, a hole meshed over sets only its faces aside - and the
cleaner layout wins a tie on the user's limits."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_adapter as SA
from meshpipeline.engines.gmsh import shell_quadqs as SQQ
from meshpipeline.engines.shell_mesh import ShellMesh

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


def _plate_with_split_hole(gmsh):
    """A plate whose round hole's rim is two half circles (as a hole across a cylinder's seam is), and a whole hole."""
    occ = gmsh.model.occ
    r = occ.addRectangle(0, 0, 0, 100, 60)
    a = occ.addPoint(27, 30, 0)
    b = occ.addPoint(33, 30, 0)
    c = occ.addPoint(30, 30, 0)
    arc1 = occ.addCircleArc(a, c, b)
    arc2 = occ.addCircleArc(b, c, a)
    hole1 = occ.addPlaneSurface([occ.addCurveLoop([arc1, arc2])])
    hole2 = occ.addDisk(70, 30, 0, 4, 4)
    occ.cut([(2, r)], [(2, hole1), (2, hole2)])
    occ.synchronize()
    return [t for _d, t in gmsh.model.getEntities(2)]


def test_a_hole_whose_rim_is_two_arcs_is_held_as_one_loop(gm):
    _plate_with_split_hole(gm)
    curves = [int(c) for _d, c in gm.model.getEntities(1)]
    floor = SQQ._rim_floor(gm, curves)
    arcs = [c for c in curves if gm.model.getType(1, c) == "Circle"
            and len(gm.model.getAdjacencies(1, c)[1]) == 2]
    assert len(arcs) == 2
    # (the loop's four shared out over its two arcs; the whole circle - one closed curve, held as before - gets none,
    # the plate's four sides no more than one segment each)
    assert {floor.get(c) for c in arcs} == {-(-SQQ.IN_MODEL_RIM_MIN // 2)}
    whole = [c for c in curves if len(set(gm.model.getAdjacencies(1, c)[1].tolist())) == 1]
    assert whole and not set(whole) & set(floor)
    assert all(v <= 1 for c, v in floor.items() if c not in arcs)


def test_a_seam_its_face_runs_twice_is_no_rim(gm):
    occ = gm.model.occ
    occ.addCylinder(0, 0, 0, 0, 0, 20, 10)
    occ.synchronize()
    side = next(t for _d, t in gm.model.getEntities(2) if gm.model.getType(2, t) == "Cylinder")
    occ.remove([(3, 1)])
    occ.remove([(2, t) for _d, t in gm.model.getEntities(2) if t != side], recursive=True)
    occ.synchronize()
    curves = [int(c) for _d, c in gm.model.getEntities(1)]
    assert SQQ._rim_floor(gm, curves) == {}


def test_the_held_counts_of_a_split_hole_are_raised_in_the_quad_mesher(gm):
    faces = _plate_with_split_hole(gm)
    arcs = [int(c) for _d, c in gm.model.getEntities(1) if gm.model.getType(1, c) == "Circle"
            and len(gm.model.getAdjacencies(1, c)[1]) == 2]
    hold = dict.fromkeys(arcs, 2)          # (one segment each once halved: four round a 6 mm hole after the split)
    res = SQQ._forked(lambda: SQQ._in_model_child(gm, hold, set(), 1.0 / SQQ.IN_MODEL_SHRINK, "/dev/null"), 120.0)
    for c in arcs:
        types = res["ents"][(1, c)][3]
        n = sum(len(x) for x in res["ents"][(1, c)][5]) // 2 if types else 0
        assert n >= SQQ.IN_MODEL_RIM_MIN, (c, n)
    assert all(res["count"].get(t) for t in faces)


def test_a_face_gmsh_will_not_mesh_after_goes_back_to_the_quad_mesher(gm, monkeypatch):
    faces = _plate_with_split_hole(gm)
    plate = faces[0]
    real = SQQ._in_model_child

    def picky(gmsh, hold, hidden, factor, log, small=frozenset(), *rest):
        # (in the forked process: a face to be meshed after the quad mesher refused, as gmsh refuses a periodic one)
        if plate in small:
            raise Exception(f"Impossible to mesh periodic surface {plate}")
        return real(gmsh, hold, hidden, factor, log, small, *rest)

    monkeypatch.setattr(SQQ, "_in_model_child", picky)
    out = SQQ.whole_model(gm, faces, {}, set(), budget_s=200.0, small={plate})
    assert out["kept"] == len(faces), out
    assert out.get("periodic_back") == [plate]
    _ty, et, _en = gm.model.mesh.getElements(2, plate)
    assert sum(len(x) for x in et) > 0


def _mesh(quads, trias=()):
    xyz = np.zeros((int(max([0, *np.ravel(quads), *np.ravel(trias)])) + 1, 3))
    q = np.asarray(quads, dtype=np.int64).reshape(-1, 4)
    t = np.asarray(trias, dtype=np.int64).reshape(-1, 3)
    n = len(q) + len(t)
    return ShellMesh(xyz=xyz, quads=q, trias=t, wall=np.ones(n), mid=["Mid_1"] * n, part=["Part_1"] * n)


def test_the_cleaner_layout_wins_a_tie_inside_the_same_limits(monkeypatch):
    a, b = _mesh([[0, 1, 2, 3]]), _mesh([[0, 1, 2, 3]])
    irr = {id(a): 5.0, id(b): 10.0}
    monkeypatch.setattr(SA.SF, "irregular_per100", lambda m: irr[id(m)])
    # (both inside every limit, the plain one meeting one more line strictly: the cleaner feature mesh stands)
    assert SA._cleaner_ties((0, 0, 0, -6, 0), (0, 0, 0, -7, 0), a, b)
    # (a line past an outer limit on either side: the limits decide, as before)
    assert not SA._cleaner_ties((0, 0, 3, -6, 0), (0, 0, 0, -7, 0), a, b)
    assert not SA._cleaner_ties((0, 0, 0, -6, 0), (1, 0, 0, -7, 0), a, b)
    # (not clearly cleaner: as before)
    irr[id(a)] = 9.5
    assert not SA._cleaner_ties((0, 0, 0, -6, 0), (0, 0, 0, -7, 0), a, b)
    monkeypatch.setattr(SA, "CLEAN_TIE", False)
    irr[id(a)] = 1.0
    assert not SA._cleaner_ties((0, 0, 0, -6, 0), (0, 0, 0, -7, 0), a, b)


def test_a_hole_meshed_over_sets_only_its_faces_aside(monkeypatch):
    bad = (_mesh([[0, 1, 2, 3]]), {"quality": {"valid": False, "rims": {"lost": 1, "lost_faces": [3, 4]}}}, 0)
    good = (_mesh([[0, 1, 2, 3]]), {"quality": {"valid": True, "rims": {"lost": 0}}}, 0)
    asked: list[set] = []

    def again(*_a, **_k):
        asked.append(set(SA._ASIDE_FACES[0]))
        return good

    monkeypatch.setattr(SA, "_mesh_path", again)
    monkeypatch.setattr(SA, "_tri_rounds", lambda got, *_a, **_k: got)
    got = SA._aside_rounds(bad, "x.brep", {})
    assert got is good and asked == [{3, 4}]
    assert got[1]["quality"]["structure"]["clean_aside"]["faces"] == [3, 4]
    assert SA._ASIDE_FACES[0] == set()          # (per part run: cleared after)
    assert any("meshed apart" in n for n in got[0].notes)


def test_no_round_past_the_clock(monkeypatch):
    # (a round that would not leave time for today's mesh is not started - the refusal still has its time)
    bad = (_mesh([[0, 1, 2, 3]]), {"quality": {"valid": False, "rims": {"lost": 1, "lost_faces": [3]}}}, 0)
    monkeypatch.setattr(SA, "_mesh_path", lambda *_a, **_k: pytest.fail("not asked"))
    monkeypatch.setattr(SA, "_limit", lambda: 300.0)
    monkeypatch.setitem(SA._RUN, "first_s", 175.0)
    got = SA._aside_rounds(bad, "x.brep", {}, price=200.0)
    assert got is bad and "no time left" in got[1]["quality"]["structure"]["clean_aside"]["rounds"][0]["why"]
    assert SA._ASIDE_FACES[0] == set()


def test_no_lost_rim_no_round(monkeypatch):
    plain = (_mesh([[0, 1, 2, 3]]), {"quality": {"valid": False, "rims": {"lost": 0}}}, 0)
    monkeypatch.setattr(SA, "_mesh_path", lambda *_a, **_k: pytest.fail("not asked"))
    assert SA._aside_rounds(plain, "x.brep", {}) is plain


def _split_cylinder(gmsh):
    """A quarter cylinder wall (r 60, 80 high) cut by two planes 1 mm apart: two wide faces and a 1 mm band between
    them, all on one smooth surface."""
    occ = gmsh.model.occ
    c = occ.addCylinder(0, 0, 0, 0, 0, 80, 60, angle=1.5707963)
    occ.synchronize()
    side = next(t for _d, t in gmsh.model.getEntities(2) if gmsh.model.getType(2, t) == "Cylinder")
    occ.remove([(3, c)])
    occ.remove([(2, t) for _d, t in gmsh.model.getEntities(2) if t != side], recursive=True)
    cut = [(2, occ.addRectangle(-100, -100, 40, 200, 200)), (2, occ.addRectangle(-100, -100, 41, 200, 200))]
    _out, m = occ.fragment([(2, side)], cut)
    occ.remove([e for mm in m[1:] for e in mm if e not in m[0]], recursive=True)
    occ.synchronize()
    return [t for _d, t in gmsh.model.getEntities(2)]


def test_a_sliver_of_a_smooth_wall_is_left_to_the_quad_mesher(gm):
    faces = _split_cylinder(gm)
    assert len(faces) == 3
    band = min(faces, key=lambda t: gm.model.occ.getMass(2, t))
    sizes = dict.fromkeys(faces, 5.0)
    got = SQQ._strips(gm, faces, sizes, {})
    assert band not in got["strips"]
    assert got["seen"].get("a sliver of a smooth wall") == 1
    # (switched off: the band is a strip, as before)
    old = SQQ.IN_MODEL_SLIVERS_FREE
    try:
        SQQ.IN_MODEL_SLIVERS_FREE = False
        assert band in SQQ._strips(gm, faces, sizes, {})["strips"]
    finally:
        SQQ.IN_MODEL_SLIVERS_FREE = old


def test_a_fillet_between_two_flats_stays_a_strip(gm):
    occ = gm.model.occ
    b = occ.addBox(0, 0, 0, 60, 40, 20)
    occ.synchronize()
    occ.fillet([b], [c for _d, c in gm.model.getBoundary(gm.model.getBoundary([(3, b)]), combined=False,
                                                          oriented=False)][:1], [4.0])
    occ.synchronize()
    fil = next(t for _d, t in gm.model.getEntities(2) if gm.model.getType(2, t) == "Cylinder")
    faces = [t for _d, t in gm.model.getEntities(2)]
    got = SQQ._strips(gm, faces, dict.fromkeys(faces, 5.0), {})
    assert not got["seen"].get("a sliver of a smooth wall")
    assert fil in got["strips"]
    assert not SQQ._smooth_sliver(gm, fil, got["strips"][fil][1], set())


def test_a_hole_near_an_edge_is_held_finer_and_one_far_off_is_not(gm, monkeypatch):
    # (SHMESH-156: a 12 mm hole 2 mm from the plate edge, its rim at 8 segments of 4.7 mm - held at 16; a hole in the
    # open plate as it was; the outer edge never)
    occ = gm.model.occ
    r = occ.addRectangle(0, 0, 0, 100, 16)
    occ.cut([(2, r)], [(2, occ.addDisk(20, 8, 0, 6, 6)), (2, occ.addDisk(70, 8, 0, 2, 2))])
    occ.synchronize()
    (t,) = [t_ for _d, t_ in gm.model.getEntities(2)]
    curves = [abs(int(c)) for _d, c in gm.model.getBoundary([(2, t)], oriented=False)]
    ln = {c: occ.getMass(1, c) for c in curves}
    near = next(c for c in curves if abs(ln[c] - 2 * np.pi * 6) < 1e-6)
    hold = {c: 8 if c == near else 4 for c in curves}
    assert SQQ._neck_floor(gm, hold) == {near: 8}     # (16 after the quad mesher's split: 8 is its half)
    monkeypatch.setattr(SQQ, "IN_MODEL_NECK", None)
    assert SQQ._neck_floor(gm, hold) == {}


def _boss_top(gmsh):
    """A boss top: a flat disc r 20 inside a quarter-round fillet (r 3) made of two half tori."""
    import math

    occ = gmsh.model.occ
    top = occ.addDisk(0, 0, 10, 20, 20)
    halves = []
    for k in range(2):
        tor = occ.addTorus(0, 0, 7, 20, 3, angle=math.pi)
        occ.rotate([(3, tor)], 0, 0, 0, 0, 0, 1, k * math.pi)
        occ.synchronize()
        halves += [s for _d, s in gmsh.model.getBoundary([(3, tor)], oriented=False)
                   if gmsh.model.getType(2, s) == "Torus"]
        occ.remove([(3, tor)])
    occ.remove([(2, s) for _d, s in occ.getEntities(2) if s not in halves and s != top], recursive=True)
    occ.synchronize()
    box = occ.addBox(-30, -30, 7, 60, 60, 10)
    keep_ = occ.cut([(3, box)], [(3, occ.addCylinder(0, 0, 0, 0, 0, 20, 20))])[0]
    out, _m = occ.intersect([(2, s) for s in halves], keep_, removeTool=True)
    occ.fragment([(2, top)], out)
    occ.removeAllDuplicates()
    occ.synchronize()
    return [t for _d, t in gmsh.model.getEntities(2)]


def test_a_fillet_round_a_flat_top_is_counted_at_the_top_size(gm, monkeypatch):
    # (SHMESH-158: the first mesh fine at the fillet - 74 segments round each half - set the top's rim, and its quads
    # grow as that count squared; held at the top's own 5 mm, 14)
    from meshpipeline.engines.gmsh import shell_features as SF

    faces = _boss_top(gm)
    size = {t: (5.0 if gm.model.getType(2, t) == "Plane" else 2.5) for t in faces}
    gm.option.setNumber("Mesh.MeshSizeMax", 1.0)
    gm.model.mesh.generate(1)
    P = SF.plan(gm, faces, size, fmin=0.5, high=None)
    assert len(P.mapped) == 2 and set(P.hold.values()) == {14}
    monkeypatch.setattr(SF, "STRIP_ALONG_NEIGHBOUR", False)
    P = SF.plan(gm, faces, size, fmin=0.5, high=None)
    assert set(P.hold.values()) == {74}


def _ents_of(gmsh):
    out = {}
    for d, t in gmsh.model.getEntities():
        nt, nx, npar = gmsh.model.mesh.getNodes(d, t)
        types, etags, enodes = gmsh.model.mesh.getElements(d, t)
        out[(d, t)] = (np.asarray(nt), np.asarray(nx), np.asarray(npar), list(types), list(etags),
                       [np.asarray(e) for e in enodes])
    return out


def test_a_folded_quad_is_mended_where_it_lies_by_moving_its_node(gm):
    # (SHMESH-159: a 4 x 4 grid of quads, one inside node thrown past its neighbours - four quads folded - put back
    # by moves alone, nothing meshed again)
    occ = gm.model.occ
    occ.addRectangle(0, 0, 0, 40, 40)
    occ.synchronize()
    for _d, c in gm.model.getEntities(1):
        gm.model.mesh.setTransfiniteCurve(c, 5)
    gm.model.mesh.setTransfiniteSurface(1)
    gm.model.mesh.setRecombine(2, 1)
    gm.model.mesh.generate(2)
    res = {"ents": _ents_of(gm)}
    nt, nx, npar, ty, et, en = res["ents"][(2, 1)]
    X = nx.reshape(-1, 3).copy()
    i = int(np.argmin(np.linalg.norm(X - [20, 20, 0], axis=1)))
    X[i] = [31.0, 29.0, 0.0]
    npar = npar.reshape(-1, 2).copy()
    npar[i] = [31.0, 29.0]
    res["ents"][(2, 1)] = (nt, X.ravel(), npar.ravel(), ty, et, en)
    assert SQQ._in_model_measure(gm, res, [1], set())["folded"]
    got = SQQ._untangle(gm, res, [1], until=1e18)
    assert got["folded_before"] >= 1 and got["folded_after"] == 0 and got["moved"] >= 1
    assert not SQQ._in_model_measure(gm, res, [1], set())["folded"]


def test_a_fold_on_the_edge_of_a_face_is_swapped_with_its_neighbour(gm):
    # (SHMESH-159: two quads of a hexagon split through its one reflex corner the wrong way - one folded, every node
    # on the face's edge, none to move - split the other way)
    occ = gm.model.occ
    occ.addRectangle(-1, -1, 0, 4, 3)
    occ.synchronize()
    h = np.asarray([[0, 0, 0], [1, 0.6, 0], [2, 0, 0], [2, 1, 0], [1, 1, 0], [0, 1, 0]], dtype=float)
    tags = np.arange(1, 7)
    quads = np.asarray([[1, 2, 3, 4], [4, 5, 6, 1]], dtype=np.uint64)
    e0 = np.zeros(0)
    res = {"ents": {(1, 99): (tags, h.ravel(), e0, [], [], []),
                    (2, 1): (np.zeros(0, dtype=np.int64), e0, e0, [3], [np.asarray([1, 2])], [quads.ravel()])}}
    assert SQQ._in_model_measure(gm, res, [1], set())["folded"]
    got = SQQ._untangle(gm, res, [1], until=1e18)
    assert got["swapped"] == 1 and got["folded_after"] == 0
    assert not SQQ._in_model_measure(gm, res, [1], set())["folded"]


def test_a_flat_quad_with_no_node_to_move_and_no_swap_is_split_into_two_triangles(gm):
    # (SHMESH-159: one quad alone on a small face, a corner flat at 180 degrees - no inside node, no neighbour - split
    # across the diagonal that leaves both triangles sound; the face keeps every other element)
    occ = gm.model.occ
    occ.addRectangle(-1, -1, 0, 4, 3)
    occ.synchronize()
    h = np.asarray([[0, 0, 0], [1, 0, 0], [2, 0, 0], [1, 1, 0]], dtype=float)
    tags = np.arange(1, 5)
    quads = np.asarray([[1, 2, 3, 4]], dtype=np.uint64)
    e0 = np.zeros(0)
    res = {"ents": {(1, 99): (tags, h.ravel(), e0, [], [], []),
                    (2, 1): (np.zeros(0, dtype=np.int64), e0, e0, [3], [np.asarray([7])], [quads.ravel()])},
           "count": {1: 1}}
    assert SQQ._in_model_measure(gm, res, [1], set())["folded"]
    got = SQQ._untangle(gm, res, [1], until=1e18)
    assert got["split"] == 1 and got["folded_after"] == 0
    m = SQQ._in_model_measure(gm, res, [1], set())
    assert not m["folded"] and m["trias"] == 2 and m["elements"] == 2 and res["count"][1] == 2
