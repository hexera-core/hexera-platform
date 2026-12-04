# Responsibility: Verify CAD simplification inspection finds the features a part was built with - a through hole, edge fillets, the round ends of a slot - classifies each, and never offers a slot end for removal.
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("OCP")


def _plate_with_features():
    """100 x 50 x 20 block: one through hole (r 5), its four vertical edges filleted (r 2), and a
    through slot 20 long with r 4 round ends - built, so what should be found is known."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    block = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(100, 50, 20)).Shape()
    fil = BRepFilletAPI_MakeFillet(block)
    e = TopExp_Explorer(block, TopAbs_EDGE)
    from OCP.BRep import BRep_Tool
    from OCP.TopExp import TopExp
    while e.More():
        edge = TopoDS.Edge_s(e.Current())
        a, b = TopExp.FirstVertex_s(edge), TopExp.LastVertex_s(edge)
        pa, pb = BRep_Tool.Pnt_s(a), BRep_Tool.Pnt_s(b)
        if abs(pa.X() - pb.X()) < 1e-9 and abs(pa.Y() - pb.Y()) < 1e-9:   # a vertical edge
            fil.Add(2.0, edge)
        e.Next()
    shape = fil.Shape()
    z = gp_Dir(0, 0, 1)
    hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(25, 25, -1), z), 5.0, 22.0).Shape()
    shape = BRepAlgoAPI_Cut(shape, hole).Shape()
    slot = BRepPrimAPI_MakeBox(gp_Pnt(60, 21, -1), gp_Pnt(80, 29, 21)).Shape()
    for x in (60.0, 80.0):
        slot = BRepAlgoAPI_Fuse(slot, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 25, -1), z), 4.0, 22.0).Shape()).Shape()
    return BRepAlgoAPI_Cut(shape, slot).Shape()


def test_finds_the_hole_the_fillets_and_the_slot_ends():
    from meshpipeline.cad.simplify.contracts import FeatureKind
    from meshpipeline.cad.simplify.recognise import recognise

    found, diag = recognise(_plate_with_features())
    by_kind: dict = {}
    for c in found:
        by_kind.setdefault(c.kind, []).append(c)

    holes = by_kind.get(FeatureKind.hole, [])
    assert len(holes) == 1, [c.to_dict() for c in found]
    assert holes[0].radius == pytest.approx(5.0)
    assert holes[0].concave
    assert holes[0].centroid[0] == pytest.approx(25.0, abs=1e-6)
    assert holes[0].removable                   # r 5 on a 114 diagonal: a small hole

    blends = by_kind.get(FeatureKind.blend, [])
    assert len(blends) == 4                     # the four vertical edge fillets, none touching another
    assert all(not b.concave and b.radius == pytest.approx(2.0) for b in blends)

    ends = by_kind.get(FeatureKind.slot_end, [])
    assert len(ends) == 2
    # MEASURED ON THE NIST CORPUS: OpenCASCADE's defeaturing hands a slot end back unchanged
    # while reporting success, so offering one for removal would offer a no-op as a saving
    assert not any(e.removable for e in ends)
    assert diag == pytest.approx((100**2 + 50**2 + 20**2) ** 0.5, rel=1e-3)


def test_a_bore_that_defines_the_part_is_reported_and_never_removable():
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.cad.simplify.contracts import FeatureKind, could_remove
    from meshpipeline.cad.simplify.recognise import HOLE_RATIO, recognise

    # 100 x 50 x 20 block (diagonal 114): a bore r 15 (0.13 of it, a bearing seat) and a hole r 3
    shape = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(100, 50, 20)).Shape()
    z = gp_Dir(0, 0, 1)
    for x, r in ((30.0, 15.0), (80.0, 3.0)):
        shape = BRepAlgoAPI_Cut(shape, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 25, -1), z), r, 22.0).Shape()).Shape()

    found, diag = recognise(shape)
    holes = sorted((c for c in found if c.kind is FeatureKind.hole), key=lambda c: c.radius)
    assert [round(c.radius) for c in holes] == [3, 15], [c.to_dict() for c in found]
    small, bore = holes
    assert bore.radius_ratio >= HOLE_RATIO > small.radius_ratio
    assert small.removable and could_remove(small)
    assert not bore.removable and not could_remove(bore)


@pytest.mark.parametrize("seat", ["top", "bottom"])        # with the seat below, the bore seeds the group
def test_a_stepped_hole_is_as_large_as_its_widest_cylinder(seat):
    # a bearing seat (r 12, 0.105 of the diagonal) over a through-bore (r 4), joined by a chamfered step (a cone): one
    # feature, sized by the seat - never by the bore that happened to seed it - so it is never removable. (A flat step
    # parts them: the bore and the seat are then two holes, each sized by its own cylinder)
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.cad.simplify.contracts import FeatureKind
    from meshpipeline.cad.simplify.recognise import HOLE_RATIO, recognise
    shape = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(100, 50, 20)).Shape()
    z = gp_Dir(0, 0, 1)
    bore = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(50, 25, -1), z), 4.0, 22.0).Shape()
    step = (BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(50, 25, 10), z), 4.0, 12.0, 4.0).Shape() if seat == "top"
            else BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(50, 25, 6), z), 12.0, 4.0, 4.0).Shape())
    cup = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(50, 25, 14 if seat == "top" else -1), z), 12.0, 7.0).Shape()
    for tool in (bore, step, cup):
        shape = BRepAlgoAPI_Cut(shape, tool).Shape()
    found, diag = recognise(shape)
    holes = [c for c in found if c.kind is FeatureKind.hole]
    assert len(holes) == 1 and len(holes[0].faces) >= 3, [c.to_dict() for c in found]
    assert holes[0].radius == pytest.approx(12.0) and holes[0].radius_ratio >= HOLE_RATIO
    assert not holes[0].removable


@pytest.mark.parametrize(("kind", "ratio", "expected"), [
    ("hole", 0.079, True), ("hole", 0.08, False), ("hole", 0.3, False),
    ("blend", 0.029, True), ("slot_end", 0.01, False),
])
def test_removable_by_kind_and_size(kind, ratio, expected):
    from meshpipeline.cad.simplify.contracts import FeatureKind
    from meshpipeline.cad.simplify.recognise import _removable

    assert _removable(FeatureKind(kind), ratio * 100.0, 100.0) is expected


def test_a_smaller_feature_is_priced_finer():
    from meshpipeline.cad.simplify.recognise import feature_size, surface_cells

    # PLAN-fea-4: 6 elements per quarter turn, so the edge scales with the radius
    assert feature_size(2.0) == pytest.approx(feature_size(4.0) / 2)
    assert surface_cells(100.0, feature_size(2.0)) > surface_cells(100.0, feature_size(4.0))
    assert surface_cells(100.0, 0.0) == 0


def test_inspect_reads_a_step_file_and_changes_nothing(tmp_path):
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from tests._geometry_support import interpretation_ref, source_ref

    from meshpipeline.cad.simplify.contracts import SimplifyMode, SimplifyStatus
    from meshpipeline.cad.simplify.inspect import inspect_features
    from meshpipeline.contracts.geometry_source import MaterializedGeometry

    step = tmp_path / "plate.step"
    w = STEPControl_Writer()
    w.Transfer(_plate_with_features(), STEPControl_AsIs)
    w.Write(str(step))
    before = step.read_bytes()
    ref = source_ref(local_file=step, filename="plate.step")
    geometry = MaterializedGeometry(ref=ref, interpretation=interpretation_ref(geometry_source_id=ref.source_id),
                                    local_path=step)

    result = inspect_features(geometry)

    assert result.status is SimplifyStatus.candidates
    assert result.policy.mode is SimplifyMode.inspect
    assert result.output is None
    assert step.read_bytes() == before
    payload = result.to_dict()
    assert payload["report"]["operations"] == [{"name": "inspect", "mutated": False}]
    assert {c["kind"] for c in payload["report"]["candidates"]} == {"hole", "blend", "slot_end"}
    assert "Nothing was changed" in payload["report"]["summary"]


def test_a_triangle_surface_is_inconclusive_not_clean(tmp_path):
    from tests._geometry_support import materialized

    from meshpipeline.cad.simplify.contracts import SimplifyStatus
    from meshpipeline.cad.simplify.inspect import inspect_features

    geometry = materialized(tmp_path, filename="part.stl")
    assert Path(geometry.path).suffix == ".stl"

    result = inspect_features(geometry)

    assert result.status is SimplifyStatus.inconclusive
    assert result.report.diagnostics["not_inspected"] == "not_a_cad_solid"
