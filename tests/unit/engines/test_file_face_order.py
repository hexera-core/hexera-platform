"""MESH-1g: solids made from a file's closed faces keep the file's face order, so the face a user picked on the model
is the face the run sizes."""
import math

import pytest

pytest.importorskip("OCP")


def _faces(shape):
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, m)
    return [TopoDS.Face_s(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def _centre(f):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(f, g)
    c = g.CentreOfMass()
    return (round(c.X(), 6), round(c.Y(), 6), round(c.Z(), 6))


def _loose_and_sewn(order):
    """A box's six faces as a file of loose faces in `order`, and the solid sewing makes of them."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Compound
    box = _faces(BRepPrimAPI_MakeBox(0.03, 0.02, 0.01).Shape())
    b = BRep_Builder()
    loose = TopoDS_Compound()
    b.MakeCompound(loose)
    for k in order:
        b.Add(loose, box[k])
    sew = BRepBuilderAPI_Sewing(1e-7)
    for k in reversed(order):                      # sewn in another order than the file lists them
        sew.Add(box[k])
    sew.Perform()
    shell = TopoDS.Shell_s(TopExp_Explorer(sew.SewedShape(), TopAbs_SHELL).Current())
    solid = BRepBuilderAPI_MakeSolid(shell).Solid()
    comp = TopoDS_Compound()
    b.MakeCompound(comp)
    b.Add(comp, solid)
    return loose, comp


def test_the_made_solid_lists_its_faces_in_the_files_order():
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    from meshpipeline.engines import fea_driver as FD
    loose, comp = _loose_and_sewn([3, 0, 5, 1, 4, 2])
    file_order = [_centre(f) for f in _faces(loose)]
    assert [_centre(f) for f in _faces(comp)] != file_order          # sewing changed the numbers
    out = FD.in_file_order(loose, comp, math.dist((0, 0, 0), (0.03, 0.02, 0.01)))
    assert [_centre(f) for f in _faces(out)] == file_order           # face k is the file's face k again
    assert BRepCheck_Analyzer(out).IsValid()
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(out, g)
    assert g.Mass() == pytest.approx(0.03 * 0.02 * 0.01, rel=1e-9)   # the same solid, the right way out


def test_solids_already_in_the_files_order_are_left_as_they_are():
    from meshpipeline.engines import fea_driver as FD
    loose, comp = _loose_and_sewn([0, 1, 2, 3, 4, 5])
    again = FD.in_file_order(comp, comp, 0.04)
    assert again is comp


def test_a_face_the_file_does_not_have_leaves_the_solids_as_sewn():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

    from meshpipeline.engines import fea_driver as FD
    _loose, comp = _loose_and_sewn([3, 0, 5, 1, 4, 2])
    other = BRepPrimAPI_MakeBox(0.05, 0.02, 0.01).Shape()            # another part's faces: nothing ties one to one
    assert FD.in_file_order(other, comp, 0.06) is comp
