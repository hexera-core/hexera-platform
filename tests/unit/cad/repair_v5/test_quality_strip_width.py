"""A strip's width from its area and perimeter: a band wrapped round an axis is as narrow as a straight one."""

from __future__ import annotations

import math

import pytest

from meshpipeline.cad.repair_v5.quality_kernel import strip_width


def test_a_rectangle_reads_its_short_side():
    assert strip_width(10.0 * 0.2, 2 * (10.0 + 0.2)) == pytest.approx(0.2)
    assert strip_width(4.0, 8.0) == pytest.approx(2.0)          # a square: its side


def test_a_cylinder_band_reads_its_height_not_its_diameter():
    # 7f07861fcd0f's F24: r 3.94 mm, 0.254 mm tall; the seam is counted on both sides
    c = 2 * math.pi * 3.94
    assert strip_width(c * 0.254, 2 * c + 2 * 0.254) == pytest.approx(0.254)


def test_a_compact_face_has_no_strip_width():
    assert strip_width(math.pi, 2 * math.pi) is None            # a unit disc
    assert strip_width(0.0, 1.0) is None


def test_face_widths_takes_the_strip_width_of_a_band():
    pytest.importorskip("OCP")
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v5.quality_kernel import face_widths

    explorer = TopExp_Explorer(BRepPrimAPI_MakeCylinder(3.94, 0.254).Shape(), TopAbs_FACE)
    while explorer.More():
        face = TopoDS.Face_s(explorer.Current())
        if BRepAdaptor_Surface(face).GetType() == GeomAbs_Cylinder:
            _, width, rs_width = face_widths(face)
            assert width == pytest.approx(0.254, rel=1e-3)
            assert rs_width > 5.0                                 # remove_small's own measure is unchanged
            return
        explorer.Next()
    raise AssertionError("no cylindrical face")


def test_a_face_with_a_hole_keeps_its_inertia_width():
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.cad.repair_v5.quality_kernel import _wires, face_widths

    # a 20 x 20 plate face with a 0.4 mm-wide ring left round a hole: the perimeter model would call it narrow
    box = BRepPrimAPI_MakeBox(20.0, 20.0, 1.0).Shape()
    hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(10, 10, -1), gp_Dir(0, 0, 1)), 9.6, 3.0).Shape()
    plate = BRepAlgoAPI_Cut(box, hole).Shape()
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    explorer = TopExp_Explorer(plate, TopAbs_FACE)
    while explorer.More():
        face = TopoDS.Face_s(explorer.Current())
        if _wires(face) == 2:
            assert face_widths(face)[1] > 5.0
            return
        explorer.Next()
    raise AssertionError("no holed face")
