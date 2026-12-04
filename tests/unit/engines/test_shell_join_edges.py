"""SHMESH-144: runs of edges cut where nothing else meets are joined into one edge before a shell is meshed."""
from __future__ import annotations

import math

import pytest

gmsh = pytest.importorskip("gmsh")
pytest.importorskip("OCP")

from meshpipeline.engines.gmsh import shell_join as SJ  # noqa: E402


@pytest.fixture
def gm():
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("join")
    yield gmsh
    gmsh.finalize()


def _read(gm, path):
    gm.clear()
    gm.model.add("back")
    gm.model.occ.importShapes(str(path), highestDimOnly=False)
    gm.model.occ.synchronize()
    faces = [t for _d, t in gm.model.getEntities(2)]
    curves = [t for _d, t in gm.model.getEntities(1)]
    return faces, curves


def _two_plates_cut(gm, kink_deg: float = 0.0):
    """Two plates side by side sharing one edge, that edge and the first plate's outer side cut at points where nothing
    else meets (each piece a millimetre or two); with kink_deg, a third plate meets the first's far side at that angle."""
    occ = gm.model.occ
    a = occ.addRectangle(0, 0, 0, 50, 40)
    b = occ.addRectangle(50, 0, 0, 50, 40)
    occ.fragment([(2, a)], [(2, b)])
    occ.synchronize()
    pts = [(0, occ.addPoint(50, y, 0)) for y in (10.0, 11.0, 12.5, 30.0)]
    pts += [(0, occ.addPoint(0, y, 0)) for y in (5.0, 6.0, 7.2)]
    faces = [(2, t) for _d, t in gm.model.getEntities(2)]
    occ.fragment(faces, pts)
    occ.synchronize()
    return [t for _d, t in gm.model.getEntities(2)]


def test_cut_edges_are_joined_and_the_faces_kept(gm, tmp_path):
    faces = _two_plates_cut(gm)
    areas = sorted(gm.model.occ.getMass(2, t) for t in faces)
    n_curves = len(gm.model.getEntities(1))
    src, out = tmp_path / "in.brep", tmp_path / "out.brep"
    gm.write(str(src))
    rec = SJ.join_smooth_edges(src, out)
    assert rec["joined"] == 7, rec                 # (four points on the shared edge, three on the free side)
    assert rec["gap_mm"] <= 1e-3, rec
    faces2, curves2 = _read(gm, out)
    assert len(faces2) == len(faces)
    assert sorted(gm.model.occ.getMass(2, t) for t in faces2) == pytest.approx(areas, rel=1e-6)
    assert len(curves2) == n_curves - 7
    # (the shared edge is still one edge both plates share: the model stays sewn)
    shared = [c for c in curves2 if len(gm.model.getAdjacencies(1, c)[0]) == 2]
    assert len(shared) == 1
    assert gm.model.occ.getMass(1, shared[0]) == pytest.approx(40.0, rel=1e-6)


def test_a_corner_is_never_joined(gm, tmp_path):
    occ = gm.model.occ
    occ.addRectangle(0, 0, 0, 30, 20)
    occ.synchronize()
    src, out = tmp_path / "in.brep", tmp_path / "out.brep"
    gm.write(str(src))
    rec = SJ.join_smooth_edges(src, out)
    assert rec["joined"] == 0
    assert not out.exists()


def test_a_kink_past_the_angle_is_kept(gm, tmp_path):
    # (a plate whose side turns by 30 degrees halfway along: that point stays; a 2 degree one goes)
    occ = gm.model.occ

    def plate(turn_deg: float) -> None:
        gm.clear()
        gm.model.add(f"kink{turn_deg}")
        t = math.radians(turn_deg)
        p = [occ.addPoint(0, 0, 0), occ.addPoint(20, 0, 0), occ.addPoint(20 + 20 * math.cos(t), 20 * math.sin(t), 0),
             occ.addPoint(20 + 20 * math.cos(t), 30, 0), occ.addPoint(0, 30, 0)]
        lines = [occ.addLine(p[i], p[(i + 1) % 5]) for i in range(5)]
        occ.addPlaneSurface([occ.addCurveLoop(lines)])
        occ.synchronize()

    plate(30.0)
    src, out = tmp_path / "a.brep", tmp_path / "a_out.brep"
    gm.write(str(src))
    assert SJ.join_smooth_edges(src, out)["joined"] == 0
    plate(2.0)
    src, out = tmp_path / "b.brep", tmp_path / "b_out.brep"
    gm.write(str(src))
    rec = SJ.join_smooth_edges(src, out)
    assert rec["joined"] == 1, rec
    # (the joined curve keeps to the two lines it replaced: a 2 degree kink, the curve through both)
    assert rec["gap_mm"] <= 1e-3


def test_a_hole_of_two_arcs_is_left_for_the_washers(gm, tmp_path):
    occ = gm.model.occ
    plate = occ.addRectangle(-30, -30, 0, 60, 60)
    occ.synchronize()
    c1 = occ.addCircle(0, 0, 0, 8, angle1=0, angle2=math.pi)
    c2 = occ.addCircle(0, 0, 0, 8, angle1=math.pi, angle2=2 * math.pi)
    hole = occ.addPlaneSurface([occ.addCurveLoop([c1, c2])])
    occ.cut([(2, plate)], [(2, hole)])
    occ.synchronize()
    src, out = tmp_path / "in.brep", tmp_path / "out.brep"
    gm.write(str(src))
    rec = SJ.join_smooth_edges(src, out)
    assert rec["joined"] == 0, rec
