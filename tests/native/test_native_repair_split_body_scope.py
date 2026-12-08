# Responsibility: Prove on the REAL kernel that `split.split_in_bodies` splits only the bodies that own the target
#                 faces: on a part of TOUCHING solids the target face is split, the solid count is unchanged, and the
#                 untouched body comes back as the very same shape (so its workspace ids survive), after a BREP round
#                 trip too (review of PR #589: the hermetic tests reach only `body_scope`).
# Boundaries: the native tier. `body_scope` itself is unit-tested in
#             tests/unit/cad/repair_v4/test_split_contacts_body_scope.py.
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("OCP.BRepAlgoAPI", reason="the CAD kernel is a native-tier dependency")

from OCP.BRep import BRep_Builder  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge  # noqa: E402
from OCP.BRepCheck import BRepCheck_Analyzer  # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox  # noqa: E402
from OCP.BRepTools import BRepTools  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID  # noqa: E402
from OCP.TopExp import TopExp  # noqa: E402
from OCP.TopoDS import TopoDS_Compound, TopoDS_Shape  # noqa: E402
from OCP.TopTools import TopTools_IndexedMapOfShape  # noqa: E402

from meshpipeline.cad.repair_v4.ops.split import split_in_bodies  # noqa: E402


def _map(shape, kind) -> list:
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return [found.FindKey(i) for i in range(1, found.Extent() + 1)]


def _part():
    """Three 10 mm boxes in a row, each touching the next face to face (separate solids, coincident faces)."""
    comp = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(comp)
    boxes = [BRepPrimAPI_MakeBox(gp_Pnt(10.0 * k, 0.0, 0.0), 10.0, 10.0, 10.0).Shape() for k in range(3)]
    for box in boxes:
        builder.Add(comp, box)
    return comp, boxes


def _top_face(solid):
    return max(_map(solid, TopAbs_FACE), key=lambda f: _z_of(f))


def _z_of(face) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return props.CentreOfMass().Z()


def test_only_the_owning_body_is_split_and_the_touching_ones_come_back_unchanged(tmp_path: Path) -> None:
    part, boxes = _part()
    middle = boxes[1]
    target = _top_face(middle)
    # an edge across the middle box's top face, running over the faces it shares with its neighbours
    edge = BRepBuilderAPI_MakeEdge(gp_Pnt(5.0, 5.0, 10.0), gp_Pnt(25.0, 5.0, 10.0)).Edge()

    got = split_in_bodies(part, [target], [edge])
    assert not isinstance(got, str), got
    new, _history = got

    solids = _map(new, TopAbs_SOLID)
    assert len(solids) == 3                                       # the splitter cut no other body
    assert BRepCheck_Analyzer(new).IsValid()
    assert any(s.IsSame(boxes[0]) for s in solids) and any(s.IsSame(boxes[2]) for s in solids)
    split_middle = next(s for s in solids if not s.IsSame(boxes[0]) and not s.IsSame(boxes[2]))
    assert len(_map(split_middle, TopAbs_FACE)) == 7              # its top face is now two faces
    for untouched in (boxes[0], boxes[2]):
        assert len(_map(untouched, TopAbs_FACE)) == 6

    # the BREP the workspace writes and reads back: same counts
    path = tmp_path / "split.brep"
    assert BRepTools.Write_s(new, str(path))
    back = TopoDS_Shape()
    assert BRepTools.Read_s(back, str(path), BRep_Builder())
    assert len(_map(back, TopAbs_SOLID)) == 3
    assert len(_map(back, TopAbs_FACE)) == 6 + 7 + 6
