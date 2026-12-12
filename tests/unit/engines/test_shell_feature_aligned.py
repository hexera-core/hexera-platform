"""SHMESH-149: feature-aligned shell meshing - the detail-at-features level read from the notes, the size plan's
floor at features, the rows across a fillet, and a strip meshed as mapped rows between its long sides' nodes."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest
from tests.unit.engines.test_mesh_requirements import CRITERIA, criteria_answer

from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import shell_requirements as SR
from meshpipeline.engines.gmsh import shell_features as SF


def _req(level_words: str | None = None, level: str | None = None, *, typed: bool = True,
         local: list | None = None) -> dict:
    notes = CRITERIA
    answer = criteria_answer()
    if not typed:
        answer["sizes"] = [s for s in answer["sizes"] if s["what"] == "global"]
    if level_words:
        notes += "\n" + level_words
        answer["element_kind"] = [{"what": f"features_{level}", "value": 0, "quote": level_words}]
    if local:
        answer["local"] = local
    req, dropped, _na = MR.check(json.dumps(answer), notes)
    assert dropped == []
    return req


@pytest.mark.parametrize(("words", "level", "fraction"), [
    ("Strict at features", "strict", 0.5), ("Slightly finer at holes and bends", "low", 0.4),
    ("Finer at holes and edges", "medium", 0.3), ("Much finer at holes and fillets", "high", 0.2)])
def test_the_level_said_in_the_notes_is_the_one_in_force(words, level, fraction):
    req = _req(words, level)
    assert req["kind"]["feature_detail"] == level
    fd = SR.feature_detail(req)
    assert fd == {"level": level, "fraction": fraction, "said": "said"}
    row = next(r for r in req["rows"] if r["field"] == f"features_{level}")
    assert "detail at features" in row["asked"]


def test_with_no_level_said_typed_edges_mean_strict_and_a_global_size_alone_medium():
    assert SR.feature_detail(_req())["level"] == "strict"
    fd = SR.feature_detail(_req(typed=False))
    assert fd["level"] == "medium" and fd["said"] == "default"
    assert SR.feature_detail(MR.empty()) is None          # no global size: our own rules size the shell


def test_a_finer_size_asked_at_a_feature_class_reads_as_medium():
    line = CRITERIA.split("\n")[0]
    local = [{"where": "the holes", "what": "finer", "value": 0, "unit": "none", "quote": line}]
    req = _req(local=local)
    if req.get("local"):
        fd = SR.feature_detail(req)
        assert fd["level"] == "medium" and fd["said"].startswith("from a finer size")


def test_a_later_level_replaces_an_earlier_one():
    notes = CRITERIA + "\nStrict at features\nMuch finer at holes"
    answer = criteria_answer()
    answer["element_kind"] = [{"what": "features_strict", "value": 0, "quote": "Strict at features"},
                              {"what": "features_high", "value": 0, "quote": "Much finer at holes"}]
    req, _dropped, _na = MR.check(json.dumps(answer), notes)
    assert req["kind"]["feature_detail"] == "high"
    assert [r["field"] for r in req["rows"] if r["field"].startswith("features_")] == ["features_high"]


def test_the_size_plan_lets_features_go_down_to_the_level_only():
    rows = lambda: [{"face": 1, "mid": "Mid_1", "wall_mm": 1.0, "size_mm": 3.0, "rule": "SHMESH-4",  # noqa: E731
                     "floored": False, "curve_mm": 0.5, "curve_rule": "SHMESH-3"}]
    strict = SR.size_plan(rows(), _req(), [400.0], planned_max=1.5e6, curved=[(2.0, 3.0)])
    high = SR.size_plan(rows(), _req("Much finer at holes", "high"), [400.0], planned_max=1.5e6, curved=[(2.0, 3.0)])
    assert strict["low_mm"] == pytest.approx(5.0)              # the typed 0.5 x 10 mm: today's plan
    assert strict["feature_detail"]["level"] == "strict"
    assert high["low_mm"] == pytest.approx(2.0)                # 0.2 x 10 mm at features
    assert high["floor_mm"] < strict["floor_mm"]


@pytest.mark.parametrize(("width", "turn", "fmin", "rows"), [
    (6.28, math.pi / 2, 2.5, 2),     # a 90 degree bend r 4 at 5 mm, strict: two rows of 3.1 mm
    (4.71, math.pi / 2, 2.5, 1),     # r 3: two rows would be 2.4 mm, under the strict minimum
    (4.71, math.pi / 2, 1.0, 2),     # the same at high: two rows (45 degrees each)
    (2.0, math.pi / 2, 1.5, 1),      # narrower than the minimum itself: one row, never none
    (12.0, 0.05, 2.5, 2),            # a nearly flat strip: rows of about the size
    (20.0, 0.0, 2.5, 4)])            # flat, 20 mm: 4 rows of 5 mm
def test_rows_across_a_fillet_follow_its_turn_within_the_level(width, turn, fmin, rows):
    assert SF.rows_across(width, turn, size=5.0, fmin=fmin, high=7.5) == rows


def test_rows_across_never_leave_an_element_over_the_longest_edge():
    assert 14.0 / SF.rows_across(14.0, 0.0, size=20.0, fmin=2.5, high=7.5) <= 7.5


def _bracket(gmsh):
    """An L bracket's mid-surface: base 60 x 80, a 90 degree bend r 4, a flange 40 high (one gmsh model)."""
    occ = gmsh.model.occ
    p = [occ.addPoint(0, 0, 0), occ.addPoint(56, 0, 0), occ.addPoint(56, 0, 4), occ.addPoint(60, 0, 4),
         occ.addPoint(60, 0, 40)]
    curves = [occ.addLine(p[0], p[1]), occ.addCircleArc(p[1], p[2], p[3]), occ.addLine(p[3], p[4])]
    faces = []
    for c in curves:
        faces += [t for d, t in occ.extrude([(1, c)], 0, 80, 0) if d == 2]
    occ.removeAllDuplicates()                 # (sewn: the faces share their curves, as a mid-surface's do)
    occ.synchronize()
    faces = [t for _d, t in gmsh.model.getEntities(2)]
    return faces


def test_a_bend_is_planned_as_a_mapped_strip_and_meshed_as_rows_between_its_sides():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        faces = _bracket(gmsh)
        P = SF.plan(gmsh, faces, dict.fromkeys(faces, 5.0), fmin=2.5, high=7.5)
        bend = [t for t in faces if gmsh.model.getType(2, t) != "Plane"]
        assert list(P.mapped) == bend and P.steps[bend[0]] == "fillet/bend: mapped rows"
        assert all(P.steps[t] == "flat: quad mesher" for t in faces if t not in bend)
        sides, r = P.mapped[bend[0]]
        assert r == 2
        # the long sides are shared with the flats: held, even; the ends are free: exact, meshed after
        assert set(P.hold) == {sides[0][0], sides[2][0]} and all(k % 2 == 0 for k in P.hold.values())
        assert P.exact == {sides[1][0]: 2, sides[3][0]: 2}
        # the long sides meshed (as the quad mesher would), then the ends and the strip
        for c, k in P.hold.items():
            gmsh.model.mesh.setTransfiniteCurve(c, k + 1)
        gmsh.model.mesh.generate(1)
        for c, k in P.exact.items():
            SF.mesh_curve(gmsh, c, k)
        assert SF.mesh_strip(gmsh, bend[0], sides, r) is None
        ty, _et, en = gmsh.model.mesh.getElements(2, bend[0])
        assert list(ty) == [3]
        n = next(iter(P.hold.values()))
        assert len(en[0]) // 4 == n * r                   # n along x r across, all quads
        # every quad's corners lie on the bend (radius 4 about its axis)
        tags, xyz, _ = gmsh.model.mesh.getNodes(2, bend[0], includeBoundary=True)
        X = np.asarray(xyz).reshape(-1, 3)
        rad = np.hypot(X[:, 0] - 56.0, X[:, 2] - 4.0)
        assert np.allclose(rad, 4.0, atol=1e-6)
        assert SF.mesh_strip(gmsh, bend[0], [sides[0], sides[1], sides[2], sides[3]], r + 1) is not None
    finally:
        gmsh.finalize()


def _half_band(gmsh):
    """A half-cylinder band 5 high: its long sides the second half (pi..2 pi) of two circles of radius 48 - pieces of
    closed curves whose far end reads back at parameter 0 - and two straight ends. (face, [arc, end, arc, end])."""
    occ = gmsh.model.occ
    a = occ.addCircle(0, 0, 0, 48, angle1=math.pi, angle2=2 * math.pi)
    b = occ.addCircle(0, 0, 5, 48, angle1=math.pi, angle2=2 * math.pi)
    occ.synchronize()
    ends = []
    for i in range(2):
        p = gmsh.model.getValue(1, a, [math.pi * (1 + i)])
        q = gmsh.model.getValue(1, b, [math.pi * (1 + i)])
        ends.append(occ.addLine(occ.addPoint(*p), occ.addPoint(*q)))
    occ.synchronize()
    occ.removeAllDuplicates()
    occ.synchronize()
    curves = [t for _d, t in gmsh.model.getEntities(1)]
    arcs = sorted((c for c in curves if gmsh.model.getType(1, c) != "Line"), key=lambda c: gmsh.model.getValue(1, c, [
        gmsh.model.getParametrizationBounds(1, c)[0][0]])[2])
    lines = [c for c in curves if gmsh.model.getType(1, c) == "Line"]
    loop = occ.addCurveLoop([arcs[0], lines[0], arcs[1], lines[1]])
    f = occ.addSurfaceFilling(loop)
    occ.synchronize()
    curves = [abs(c) for _d, c in gmsh.model.getBoundary([(2, f)], oriented=False)]
    arcs = [c for c in curves if gmsh.model.occ.getMass(1, c) > 20]
    lines = [c for c in curves if c not in arcs]
    return f, [[arcs[0]], [lines[0]], [arcs[1]], [lines[1]]]


def test_a_face_meshed_in_elements_many_times_its_size_is_found():
    # SHMESH-183: the in-model route's guard - face 1's quad spans 30 at a size of 3, face 2's 3 at 3
    from meshpipeline.engines.gmsh import shell_quadqs as SQQ

    nodes = np.array([1, 2, 3, 4, 5, 6, 7, 8], dtype=np.int64)
    X = np.array([[0, 0, 0], [30, 0, 0], [30, 3, 0], [0, 3, 0], [40, 0, 0], [43, 0, 0], [43, 3, 0], [40, 3, 0]], float)
    ents = {(2, 1): (nodes[:4], X[:4].ravel(), np.zeros(0), [3], [np.array([1])], [np.array([1, 2, 3, 4])]),
            (2, 2): (nodes[4:], X[4:].ravel(), np.zeros(0), [3], [np.array([2])], [np.array([5, 6, 7, 8])])}
    assert SQQ._long_faces({"ents": ents}, [1, 2], {1: 3.0, 2: 3.0}) == [1]
    assert SQQ._long_faces({"ents": ents}, [1, 2], None) == []


@pytest.mark.parametrize("walk", [True, False])
def test_a_strip_on_closed_curve_pieces_is_laid_as_rows_never_a_fan(walk, monkeypatch):
    # SHMESH-183: the long sides' nodes read in the order their segments join them; read by projected parameters, the
    # far end of a half circle came back at 0 and the rows spanned the band (96 mm elements in a 3 mm mesh). The guard
    # refuses such a grid either way
    gmsh = pytest.importorskip("gmsh")
    monkeypatch.setattr(SF, "SIDE_WALK", walk)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        f, sides = _half_band(gmsh)
        real = gmsh.model.getParametrization

        def wrapped(dim, tag, coord):
            # (as on the IGES half circle: a point at the curve's upper bound reads back at its period's start)
            u = list(real(dim, tag, coord))
            if dim == 1:
                lo, hi = gmsh.model.getParametrizationBounds(1, tag)
                u = [float(lo[0]) - (float(hi[0]) - float(lo[0])) if abs(x - float(hi[0])) < 1e-6 else x for x in u]
            return u

        monkeypatch.setattr(gmsh.model, "getParametrization", wrapped)
        for c in (sides[0][0], sides[2][0]):
            gmsh.model.mesh.setTransfiniteCurve(c, 51)
        for c in (sides[1][0], sides[3][0]):
            gmsh.model.mesh.setTransfiniteCurve(c, 3)
        gmsh.model.mesh.generate(1)
        got = SF.mesh_strip(gmsh, f, sides, 2)
        ty, _et, en = gmsh.model.mesh.getElements(2, f)
        if got is None:
            tags, xyz, _ = gmsh.model.mesh.getNodes()
            at = {int(k): i for i, k in enumerate(tags)}
            X = np.asarray(xyz).reshape(-1, 3)
            Q = np.asarray([at[int(v)] for v in en[0]]).reshape(-1, 4)
            longest = float(np.linalg.norm(X[Q] - X[np.roll(Q, 1, axis=1)], axis=2).max())
            assert len(Q) == 100 and longest < 8.0          # 50 along x 2 across, ~3 mm along (a fan: ~96)
        else:
            assert "span" in got and not len(ty)
        assert (got is None) == walk
    finally:
        gmsh.finalize()



def _plate_with_slot(gmsh, y: float):
    """An 80 x 50 plate with a 6 x 18 slot along x centred at (40, y): its hole two lines and two half-circles."""
    occ = gmsh.model.occ
    pt = occ.addPoint
    a, b, c, d = pt(34, y - 3, 0), pt(46, y - 3, 0), pt(46, y + 3, 0), pt(34, y + 3, 0)
    e1, e2 = pt(49, y, 0), pt(31, y, 0)
    hole = [occ.addLine(a, b), occ.addCircleArc(b, e1, c, center=False), occ.addLine(c, d),
            occ.addCircleArc(d, e2, a, center=False)]
    q = [pt(0, 0, 0), pt(80, 0, 0), pt(80, 50, 0), pt(0, 50, 0)]
    outer = [occ.addLine(q[i], q[(i + 1) % 4]) for i in range(4)]
    occ.addPlaneSurface([occ.addCurveLoop(outer), occ.addCurveLoop(hole)])
    occ.synchronize()
    return [t for _d, t in gmsh.model.getEntities(2)]


def test_a_slot_in_a_flat_plate_gets_a_ring_with_every_piece_counted_like_its_hole_piece():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        faces = _plate_with_slot(gmsh, 25.0)
        tag_of = {faces[0]: 0}
        made, why = SF.imprint_slots(gmsh, tag_of, {faces[0]: 5.0}, low=2.5, high=7.5)
        assert len(made) == 1 and why == {}
        ring = made[0]
        assert len(tag_of) == 2 and ring["annulus"] in tag_of
        assert ring["width"] == pytest.approx(3.0)                  # the end radius, inside 2.5 .. 5
        # every ring piece carries the count of the hole piece it lies beside (lines with lines, arcs with arcs)
        kinds = {c: gmsh.model.getType(1, c) for c in ring["counts"]}
        for kind in ("Line", "Circle"):
            assert len({ring["counts"][c] for c in ring["counts"] if kinds[c] == kind}) == 1
        assert all(v % 2 == 0 for v in ring["counts"].values())
        assert sum(ring["counts"][c] for c in ring["hole"]) == sum(ring["counts"][c] for c in ring["ring"])
        # a second pass draws nothing more (the ring itself is never ringed again)
        again, _w = SF.imprint_slots(gmsh, tag_of, dict.fromkeys(tag_of, 5.0), low=2.5, high=7.5)
        assert again == []
    finally:
        gmsh.finalize()


def test_a_slot_too_close_to_an_edge_keeps_no_ring_and_says_why():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        faces = _plate_with_slot(gmsh, 4.5)
        made, why = SF.imprint_slots(gmsh, {faces[0]: 0}, {faces[0]: 5.0}, low=2.5, high=7.5)
        assert made == [] and why == {"too close to an edge or another hole": 1}
    finally:
        gmsh.finalize()


def _grid(split: bool = False):
    from meshpipeline.engines.shell_mesh import ShellMesh

    xyz = np.array([[x, y, 0.0] for y in range(4) for x in range(4)], dtype=float)
    quads = [[y * 4 + x, y * 4 + x + 1, (y + 1) * 4 + x + 1, (y + 1) * 4 + x] for y in range(3) for x in range(3)]
    trias = []
    if split:
        q = quads.pop(4)                         # the middle quad as two triangles
        trias = [[q[0], q[1], q[2]], [q[0], q[2], q[3]]]
    n = len(quads) + len(trias)
    return ShellMesh(xyz=xyz, quads=np.array(quads, dtype=np.int64).reshape(-1, 4),
                     trias=np.array(trias, dtype=np.int64).reshape(-1, 3), wall=np.ones(n), mid=["Mid_1"] * n,
                     part=["Part_1"] * n)


def test_the_guard_reads_irregular_nodes_and_triangles():
    plain, split = _grid(), _grid(split=True)
    assert SF.irregular_per100(plain) == 0.0                      # 4 inside nodes, each with four quads
    assert SF.irregular_per100(split) == pytest.approx(100.0 * 4 / 10)
    assert SF.guard_words(plain, plain) is None
    assert "irregular" in SF.guard_words(split, plain)
    assert SF.guard_words(plain, split) is None


def test_the_plain_reading_is_exactly_the_baseline_one():
    req = _req("Much finer at holes", "high", typed=False)
    assert SR.feature_detail(req)["level"] == "high"
    assert SR.feature_detail(SR.plain(req)) is None
    rows = lambda: [{"face": 1, "mid": "Mid_1", "wall_mm": 1.0, "size_mm": 3.0, "rule": "SHMESH-4",  # noqa: E731
                     "floored": False, "curve_mm": 0.5, "curve_rule": "SHMESH-3"}]
    plain = SR.size_plan(rows(), SR.plain(req), [400.0], planned_max=1.5e6, curved=[(2.0, 3.0)])
    assert plain["low_mm"] == pytest.approx(SR.BAND[0] * 10.0) and "feature_detail" not in plain
    assert SR.plain(None) is None


def test_strips_given_back_are_the_nearest_to_the_failing_face():
    # three plates in a row: the strip two faces away from the failing face is found through the one between
    import gmsh

    from meshpipeline.engines.gmsh import shell_quadqs as SQQ

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        r = [gmsh.model.occ.addRectangle(10.0 * k, 0, 0, 10, 10) for k in range(3)]
        gmsh.model.occ.fragment([(2, r[0])], [(2, r[1]), (2, r[2])])
        gmsh.model.occ.synchronize()
        faces = sorted(t for _d, t in gmsh.model.getEntities(2))
        by_x = sorted(faces, key=lambda t: gmsh.model.getBoundingBox(2, t)[0])
        a, b, c = by_x
        assert SQQ._strips_near(gmsh, c, {a: None}) == {a}
        assert SQQ._strips_near(gmsh, c, {b: None, a: None}) == {b}
        assert SQQ._strips_near(gmsh, a, {a: None}) == {a}
    finally:
        gmsh.finalize()
