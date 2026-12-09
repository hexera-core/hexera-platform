"""SHMESH-141: a narrow bend, fillet or lip strip between wider faces is meshed as rows - the curvature's rows across
it, the size asked along it - not as small near-square quads."""
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_quadqs as SQQ

#: SHMESH-140: the whole-part test forks gmsh's quad mesher itself (tests/unit/conftest.py)
pytestmark = pytest.mark.forks_quad_mesher


@pytest.fixture
def gm():
    import gmsh

    gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("shell")
    yield gmsh
    gmsh.finalize()


def _bent_sheet(gmsh, r: float = 2.0, length: float = 100.0, legs: float = 40.0):
    """An L-shaped sheet: two flat legs joined by a 90 degree bend of radius r, `length` long. Returns
    (flat faces, bend face)."""
    occ = gmsh.model.occ
    p0, p1 = occ.addPoint(0, 0, 0), occ.addPoint(legs, 0, 0)
    pc, p2 = occ.addPoint(legs, 0, r), occ.addPoint(legs + r, 0, r)
    p3 = occ.addPoint(legs + r, 0, r + legs)
    l1, arc, l2 = occ.addLine(p0, p1), occ.addCircleArc(p1, pc, p2), occ.addLine(p2, p3)
    occ.extrude([(1, l1), (1, arc), (1, l2)], 0, length, 0)
    occ.removeAllDuplicates()
    occ.synchronize()
    faces = [t for _d, t in gmsh.model.getEntities(2)]
    bend = [t for t in faces if gmsh.model.getType(2, t) != "Plane"]
    assert len(bend) == 1
    return [t for t in faces if t not in bend], bend[0]


def _curves(x) -> list[int]:
    """A strip record's corners as they are, or a pair of sides as their curves (each side a list of (curve, from,
    to))."""
    if x and isinstance(x[0], list):
        return [int(c) for side in x for c, _a, _b in side]
    return list(x)


def _rim_fillet(gmsh, rim: float, r: float):
    """A quarter of the fillet round a dish's rim: a quarter circle of radius r swept a quarter turn round an axis at
    distance `rim` (curved both ways)."""
    occ = gmsh.model.occ
    p1, pc, p2 = occ.addPoint(rim, 0, 0), occ.addPoint(rim, 0, r), occ.addPoint(rim + r, 0, r)
    arc = occ.addCircleArc(p1, pc, p2)
    occ.revolve([(1, arc)], 0, 0, 0, 0, 0, 1, math.pi / 2)
    occ.synchronize()
    return [t for _d, t in gmsh.model.getEntities(2)]


def test_a_narrow_bend_between_two_legs_is_a_strip_and_the_legs_are_not(gm):
    flats, bend = _bent_sheet(gm)
    got = SQQ._strips(gm, flats + [bend], dict.fromkeys(flats + [bend], 4.0), {})
    assert set(got["strips"]) == {bend}
    assert got["seen"].get("wide") == len(flats)
    _corners, long_, short_ = (_curves(x) for x in got["strips"][bend])
    # along the bend: the size asked (100 mm at 4 mm - 25, made even), across it: its rows (at least two, even)
    for c in long_:
        assert got["hold"][c] == 26
    for c in short_:
        assert got["hold"][c] >= 2 and got["hold"][c] % 2 == 0


def test_a_bend_shorter_than_twice_the_size_is_not_a_strip(gm):
    flats, bend = _bent_sheet(gm, length=6.0)
    got = SQQ._strips(gm, [bend], {bend: 4.0}, {})
    assert got["strips"] == {}
    assert got["seen"] == {"short": 1}


def test_a_bend_wider_than_its_size_is_not_a_strip(gm):
    flats, bend = _bent_sheet(gm, r=10.0)
    got = SQQ._strips(gm, [bend], {bend: 4.0}, {})
    assert got["strips"] == {}


def test_a_strip_curved_both_ways_keeps_its_curvature_size_along_it(gm):
    # (the fillet round a tight rim: its rows turn as much along the rim as across it, so it stays finer than asked)
    faces = _rim_fillet(gm, rim=5.0, r=2.0)
    assert len(faces) == 1
    t = faces[0]
    got = SQQ._strips(gm, faces, {t: 3.0}, {})
    assert set(got["strips"]) == {t}
    _corners, long_, short_ = (_curves(x) for x in got["strips"][t])
    length = 0.5 * sum(float(gm.model.occ.getMass(1, c)) for c in long_)
    held = dict.fromkeys(short_, 4)
    got = SQQ._strips(gm, faces, {t: 3.0}, held)
    along = length / got["hold"][long_[0]]
    assert along < 0.8 * 3.0
    # the same strip curved one way only (a straight bend) takes the size asked along it
    gm.model.remove()
    gm.model.add("bend")
    flats, bend = _bent_sheet(gm, length=20.0)
    _c, long_b, short_b = (_curves(x) for x in SQQ._strips(gm, [bend], {bend: 3.0}, {})["strips"][bend])
    got_b = SQQ._strips(gm, [bend], {bend: 3.0}, dict.fromkeys(short_b, 4))
    assert 20.0 / got_b["hold"][long_b[0]] > 0.8 * 3.0


def test_a_face_with_a_hole_or_more_than_four_sides_is_not_a_strip(gm):
    occ = gm.model.occ
    r = occ.addRectangle(0, 0, 0, 100, 4)
    h = occ.addDisk(50, 2, 0, 1, 1)
    occ.cut([(2, r)], [(2, h)])
    occ.synchronize()
    faces = [t for _d, t in gm.model.getEntities(2)]
    got = SQQ._strips(gm, faces, dict.fromkeys(faces, 4.0), {})
    assert got["strips"] == {}
    assert got["seen"] == {"not four sides": 1}


def _along_edges(gmsh, t: int, along: np.ndarray) -> np.ndarray:
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    at = {int(k): i for i, k in enumerate(tags)}
    x = np.asarray(xyz).reshape(-1, 3)
    out = []
    types, _et, conns = gmsh.model.mesh.getElements(2, t)
    for et, c in zip(types, conns, strict=True):
        k = 4 if int(et) == 3 else 3
        for e in np.asarray(c, dtype=np.int64).reshape(-1, k):
            for i in range(k):
                v = x[at[int(e[(i + 1) % k])]] - x[at[int(e[i])]]
                if abs(float(np.dot(v, along))) > 0.9 * float(np.linalg.norm(v)):
                    out.append(float(np.linalg.norm(v)))
    return np.asarray(out)


def test_the_whole_part_meshes_a_bend_as_rows_at_the_size_asked_along_it(gm):
    flats, bend = _bent_sheet(gm, r=3.0)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    gm.option.setNumber("Mesh.MeshSizeMax", 4.0)
    gm.option.setNumber("Mesh.MeshSizeFromCurvature", 12)
    gm.model.mesh.generate(2)
    faces = flats + [bend]
    out = SQQ.whole_model(gm, faces, {}, set(), budget_s=200.0, face_size=dict.fromkeys(faces, 4.0))
    assert out["kept"] == len(faces), out
    assert out.get("strip_faces") == 1 and out.get("strips_meshed") == 1, out
    types, _et, conns = gm.model.mesh.getElements(2, bend)
    assert [int(x) for x in types] == [3]                # all quads
    # (along the bend near the size asked - the quad mesher may add a few nodes on the curves it shares with the
    # legs - and far over the size across it, a quarter of the bend)
    e = _along_edges(gm, bend, np.array([0.0, 1.0, 0.0]))
    assert len(e) and 0.7 * 4.0 < float(np.median(e)) < 1.2 * 4.0


def _bent_sheet_cut_sides(gmsh, cuts: int = 3):
    """The bent sheet with its bend's long sides each cut in `cuts` pieces (short CAD curves along a side, as a
    mid-surface's often are) - the bend made of pieces side by side, fused back to one face per piece of the profile."""
    occ = gmsh.model.occ
    r, legs, length = 2.0, 40.0, 100.0
    p0, p1 = occ.addPoint(0, 0, 0), occ.addPoint(legs, 0, 0)
    pc, p2 = occ.addPoint(legs, 0, r), occ.addPoint(legs + r, 0, r)
    p3 = occ.addPoint(legs + r, 0, r + legs)
    l1, arc, l2 = occ.addLine(p0, p1), occ.addCircleArc(p1, pc, p2), occ.addLine(p2, p3)
    occ.extrude([(1, l1), (1, arc), (1, l2)], 0, length, 0)
    occ.removeAllDuplicates()
    occ.synchronize()
    # (cut lines across the legs only, at the thirds: the bend's long sides are split at the cuts)
    faces = [t for _d, t in gmsh.model.getEntities(2)]
    tools = []
    for k in range(1, cuts):
        y = length * k / cuts
        tools.append((1, occ.addLine(occ.addPoint(-1, y, 0), occ.addPoint(legs + 0.0, y, 0))))
        tools.append((1, occ.addLine(occ.addPoint(legs + r, y, r), occ.addPoint(legs + r, y, r + legs + 1))))
    occ.fragment([(2, t) for t in faces], tools)
    occ.synchronize()
    for d, tag in gmsh.model.getEntities(1):
        if len(gmsh.model.getAdjacencies(1, tag)[0]) == 0:
            occ.remove([(1, tag)], recursive=True)
    occ.synchronize()
    faces = [t for _d, t in gmsh.model.getEntities(2)]
    bend = [t for t in faces if gmsh.model.getType(2, t) != "Plane"]
    return [t for t in faces if t not in bend], bend


def test_a_bend_whose_long_sides_are_cut_in_pieces_is_still_one_strip(gm):
    flats, bend = _bent_sheet_cut_sides(gm)
    assert len(bend) == 1
    sides, corners = SQQ._strip_sides(gm, bend[0])
    assert sorted(len(s) for s in sides) == [1, 1, 3, 3]
    got = SQQ._strips(gm, flats + bend, dict.fromkeys(flats + bend, 4.0), {})
    assert set(got["strips"]) == set(bend)
    _co, long_, _short = got["strips"][bend[0]]
    # (each long side's pieces held at counts that add up to one count, the same on both sides)
    tot = [sum(got["hold"][c] for c, _a, _b in side) for side in long_]
    assert tot[0] == tot[1]
    assert all(got["hold"][c] % 2 == 0 for side in long_ for c, _a, _b in side)
    # (each piece at about the size along: its own count, by its own length)
    for side in long_:
        for c, _a, _b in side:
            assert 0.75 * 4.0 < gm.model.occ.getMass(1, c) / got["hold"][c] < 1.35 * 4.0


def _bent_sheet_one_side_chopped(gmsh):
    """The bent sheet with one long side of its bend cut near one end into several short pieces (a long curve and ten
    of about a millimetre) - the other side whole."""
    occ = gmsh.model.occ
    r, legs, length = 2.0, 40.0, 100.0
    p0, p1 = occ.addPoint(0, 0, 0), occ.addPoint(legs, 0, 0)
    pc, p2 = occ.addPoint(legs, 0, r), occ.addPoint(legs + r, 0, r)
    p3 = occ.addPoint(legs + r, 0, r + legs)
    l1, arc, l2 = occ.addLine(p0, p1), occ.addCircleArc(p1, pc, p2), occ.addLine(p2, p3)
    occ.extrude([(1, l1), (1, arc), (1, l2)], 0, length, 0)
    occ.removeAllDuplicates()
    occ.synchronize()
    faces = [t for _d, t in gmsh.model.getEntities(2)]
    # (points on the bend's first long side split it: no other face is cut)
    occ.fragment([(2, t) for t in faces], [(0, occ.addPoint(legs, y, 0)) for y in (90.0, 91.0, 92.2, 93.0, 94.1, 95.0, 96.0, 97.0, 98.5, 99.3)])
    occ.synchronize()
    faces = [t for _d, t in gmsh.model.getEntities(2)]
    bend = [t for t in faces if gmsh.model.getType(2, t) != "Plane"]
    return [t for t in faces if t not in bend], bend


def test_short_pieces_on_a_side_do_not_take_the_count_off_its_long_curve(gm):
    # (before: a side's count was shared among its pieces at two each at least, so ten short pieces left the long
    # curve beside them a few segments - 15 mm elements on it and on the leg beside it, asked 4)
    flats, bend = _bent_sheet_one_side_chopped(gm)
    got = SQQ._strips(gm, flats + bend, dict.fromkeys(flats + bend, 4.0), {})
    assert set(got["strips"]) == set(bend)
    _co, long_, _short = got["strips"][bend[0]]
    tot = [sum(got["hold"][c] for c, _a, _b in side) for side in long_]
    assert tot[0] == tot[1]
    for side in long_:
        for c, _a, _b in side:
            assert gm.model.occ.getMass(1, c) / got["hold"][c] < 1.35 * 4.0


def test_the_whole_part_meshes_a_bend_with_cut_sides_as_rows(gm):
    flats, bend = _bent_sheet_cut_sides(gm)
    gm.option.setNumber("Mesh.RecombineAll", 1)
    gm.option.setNumber("Mesh.MeshSizeMax", 4.0)
    gm.option.setNumber("Mesh.MeshSizeFromCurvature", 12)
    gm.model.mesh.generate(2)
    faces = flats + bend
    out = SQQ.whole_model(gm, faces, {}, set(), budget_s=200.0, face_size=dict.fromkeys(faces, 4.0))
    assert out["kept"] == len(faces), out
    assert out.get("strips_meshed") == 1, out
    types, _et, _c = gm.model.mesh.getElements(2, bend[0])
    assert [int(x) for x in types] == [3]
