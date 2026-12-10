# Responsibility: Prove on the REAL kernel what `verdict.same_part` reads from op records and the loss kernel: the
#                 removed-feature sizes `ws_kernel.history_record` writes (`removed_sizes_of`), and the UNION volume
#                 (`loss_kernel._union_volume`, overlaps counted once).
# Boundaries: the native tier. The metric rules themselves are unit-tested in tests/unit/cad/repair_v4/test_same_part.py.
from __future__ import annotations

import math

import pytest

pytest.importorskip("OCP.BRepAlgoAPI", reason="the CAD kernel is a native-tier dependency")

from OCP.BRep import BRep_Builder  # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox  # noqa: E402
from OCP.BRepTools import BRepTools_History  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402
from OCP.TopAbs import TopAbs_FACE  # noqa: E402
from OCP.TopExp import TopExp  # noqa: E402
from OCP.TopoDS import TopoDS_Compound  # noqa: E402
from OCP.TopTools import TopTools_IndexedMapOfShape  # noqa: E402

from meshpipeline.cad.repair_v4.loss_kernel import _union_volume  # noqa: E402
from meshpipeline.cad.repair_v4.ws_kernel import removed_sizes_of, shape_size  # noqa: E402


def _compound(*shapes):
    comp = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(comp)
    for s in shapes:
        builder.Add(comp, s)
    return comp


def _faces(shape) -> list:
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, found)
    return [found.FindKey(i) for i in range(1, found.Extent() + 1)]


def test_a_dropped_body_is_sized_as_a_body() -> None:
    big = BRepPrimAPI_MakeBox(100.0, 100.0, 100.0).Shape()
    small = BRepPrimAPI_MakeBox(gp_Pnt(200.0, 0.0, 0.0), 1.0, 1.0, 1.0).Shape()
    history = BRepTools_History()
    history.Remove(small)
    got = removed_sizes_of(_compound(big, small), _compound(big), history)
    assert [r["kind"] for r in got] == ["body"]
    assert got[0]["diag_mm"] == pytest.approx(math.sqrt(3.0), rel=1e-3)
    assert got[0]["area_mm2"] == pytest.approx(6.0, rel=1e-6)


def test_removed_faces_are_grouped_by_shared_edges() -> None:
    box = BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape()
    faces = _faces(box)
    # x=0 and y=0 share an edge: ONE group; x=0 and x=10 are opposite: TWO groups
    x0 = next(f for f in faces if shape_size([f])["area_mm2"] == pytest.approx(600.0) and _centre(f)[0] < 1)
    y0 = next(f for f in faces if shape_size([f])["area_mm2"] == pytest.approx(300.0) and _centre(f)[1] < 1)
    x1 = next(f for f in faces if shape_size([f])["area_mm2"] == pytest.approx(600.0) and _centre(f)[0] > 9)
    adjacent, opposite = BRepTools_History(), BRepTools_History()
    for f in (x0, y0):
        adjacent.Remove(f)
    for f in (x0, x1):
        opposite.Remove(f)
    one = removed_sizes_of(box, box, adjacent)
    assert [r["faces"] for r in one] == [2] and one[0]["kind"] == "feature"
    assert one[0]["area_mm2"] == pytest.approx(900.0)
    assert one[0]["diag_mm"] == pytest.approx(math.sqrt(10 ** 2 + 20 ** 2 + 30 ** 2), rel=1e-3)
    two = removed_sizes_of(box, box, opposite)
    assert sorted(r["faces"] for r in two) == [1, 1]


def _centre(face) -> tuple[float, float, float]:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    c = props.CentreOfMass()
    return c.X(), c.Y(), c.Z()


def test_the_union_volume_counts_an_overlap_once() -> None:
    a = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    b = BRepPrimAPI_MakeBox(gp_Pnt(5.0, 0.0, 0.0), 10.0, 10.0, 10.0).Shape()
    assert _union_volume([a, b]) == pytest.approx(1500.0, rel=1e-6)     # summed volume would be 2000
    assert _union_volume([a]) == pytest.approx(1000.0, rel=1e-6)
