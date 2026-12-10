"""THICK_RUNS: SHELL-60's grid points read in runs give the exact classifier's readings, point for point, and the
body itself is left as it was (no triangles added to it)."""
import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeSphere
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.TopAbs import TopAbs_IN
from OCP.TopLoc import TopLoc_Location

from meshpipeline.cad import midsurface as ms


def _plate():
    """A 120 x 80 x 15 plate, a 60 x 40 pocket 10 deep, a through hole, a fillet-like rod along X sunk into the top
    (a curved face running along the grid's lines) and a half-sunk ball."""
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 120.0, 80.0, 15.0).Shape()
    pocket = BRepPrimAPI_MakeBox(gp_Pnt(10, 20, 5), 60.0, 40.0, 11.0).Shape()
    hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(95, 40, -1), gp_Dir(0, 0, 1)), 8.0, 17.0).Shape()
    rod = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(5, 70.3, 15.2), gp_Dir(1, 0, 0)), 3.0, 100.0).Shape()
    ball = BRepPrimAPI_MakeSphere(gp_Pnt(95, 15, 15), 7.0).Shape()
    s = BRepAlgoAPI_Cut(BRepAlgoAPI_Cut(plate, pocket).Shape(), hole).Shape()
    return BRepAlgoAPI_Fuse(BRepAlgoAPI_Fuse(s, rod).Shape(), ball).Shape()


def test_runs_read_as_the_classifier_does():
    solid = _plate()
    h = 0.83
    origin = np.array([-2.0, -2.0, -2.0])
    axes = [np.arange(0, 150), np.arange(0, 102), np.arange(0, 28)]
    idx = np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, 3)
    pts = origin + (idx + 0.5) * h
    tol = 1e-6 * h
    clf = BRepClass3d_SolidClassifier(solid)

    def exact(i):
        clf.Perform(gp_Pnt(*map(float, pts[i])), tol)
        return clf.State() == TopAbs_IN

    asked = []
    got = ms._told_by_runs(solid, pts, origin, h, lambda which: [asked.append(i) or exact(i) for i in which])
    want = [exact(i) for i in range(len(pts))]
    assert got == want
    assert 0 < sum(want) < len(pts)
    assert len(asked) < len(pts) // 5             # (one reading a run; the points by the skin one each)
    for f in ms._faces(solid):                     # (the copy was meshed, never the body)
        assert BRep_Tool.Triangulation_s(f, TopLoc_Location()) is None


def test_a_grid_with_gaps_starts_a_new_run_past_each_gap():
    solid = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 10.0, 10.0, 10.0).Shape()
    h = 1.0
    origin = np.array([-5.0, 0.0, 0.0])
    idx = np.array([[0, 4, 4], [1, 4, 4], [9, 4, 4], [10, 4, 4], [19, 4, 4]])     # (gaps along X)
    pts = origin + (idx + 0.5) * h
    asked = []

    def exact(i):
        asked.append(i)
        c = BRepClass3d_SolidClassifier(solid)
        c.Perform(gp_Pnt(*map(float, pts[i])), 1e-6)
        return c.State() == TopAbs_IN

    assert ms._told_by_runs(solid, pts, origin, h, lambda which: [exact(i) for i in which]) == [
        False, False, True, True, False]
    assert sorted(asked) == [0, 1, 2, 3, 4]                # (each run read at both ends)
