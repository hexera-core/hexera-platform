"""thicken_wall (owner 2026-12-04): a material wall too thin for the check's facets is grown outward, reviewed."""

from __future__ import annotations

from pathlib import Path

import pytest

from meshpipeline.cad.repair_v4 import limits, seq
from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v4.ops import REGISTRY
from meshpipeline.cad.repair_v5 import gap_close as GC
from meshpipeline.cad.repair_v5.result import WALL_THICKENED, from_v5


def _wall_defect(gap: float = 0.05, between: str | None = "material") -> Defect:
    cause = {"a": "F9", "b": "F21", "body_a": "B2", "body_b": "B2", "gap_mm": gap, "h_mm": 6.4}
    if between is not None:
        cause["between"] = between
    return Defect("S@F9", "mesher", "edge_through_face", ("F9",), cls="close_faces", cause=cause)


def test_every_wall_row_offers_the_thickening_after_the_splits_and_never_a_closure() -> None:
    for kind in ("wall", "wall_coaxial", "unsure", "unsure_coaxial"):
        ops = [r[0] for r in GC.ROWS[kind]]
        assert "thicken_wall" in ops
        assert ops.index("thicken_wall") > max(ops.index(o) for o in ("split_by_proximity", "split_angle"))
    for kind in GC.ROWS:
        if kind.startswith(("gap_one", "gap_two")):
            assert "thicken_wall" not in {r[0] for r in GC.ROWS[kind]}


def test_the_thickening_is_sized_from_the_measured_wall_and_aimed_at_its_pair() -> None:
    d = _wall_defect()
    faces, params = seq.params_for("thicken_wall", d)
    assert faces == ["F9", "F21"]
    assert params["thickness_mm"] == pytest.approx(limits.THICKEN_WALL_MIN_GAPS * 0.05)
    assert params["max_mm"] == pytest.approx(GC.move_limit_mm(params["thickness_mm"] - 0.05))
    assert seq.aim_reason("thicken_wall", d) is None
    with pytest.raises(seq.NoParameters):
        seq.params_for("thicken_wall", _wall_defect(between="air"))
    with pytest.raises(seq.NoParameters):
        seq.params_for("thicken_wall", _wall_defect(gap=0.0))


def test_one_engine_the_thickening_is_the_fill_kernel_and_class_only() -> None:
    fill, thick = REGISTRY["fill_gap"], REGISTRY["thicken_wall"]
    assert thick.v5_class_only and type(thick).apply is type(fill).apply
    assert set(thick.params_schema["required"]) == {"thickness_mm", "max_mm"}


def test_a_delivered_thickening_goes_to_review_and_has_customer_words() -> None:
    from meshpipeline.contracts.repair_plain import FLAG_WORDS

    faithful = type("F", (), {"max_dev_mm": 0.01, "volume_ratio": 1.0, "bbox_ratio": 1.0})()
    v = type("V", (), {"clean": True, "panel": [], "faithful": faithful})()
    kw = {"choice": "v5", "input_verdict": v, "history": (), "matches": (), "seconds": 1.0, "spend_usd": 0.0}
    r = from_v5(final_verdict=v, delivered=True, wall_thickened=True, **kw)
    assert WALL_THICKENED in r.flags and r.needs_review
    assert GC.thickened_any([{"op": "thicken_wall"}]) and not GC.thickened_any([{"op": "fill_gap"}])
    assert WALL_THICKENED in FLAG_WORDS


def _pocketed_box(tmp_path: Path) -> tuple[str, int, int]:
    """A 10 mm box with a pocket that leaves a 0.05 mm wall at y in [0, 0.05]: (brep, pocket face, outer face)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v4.ws_kernel import _maps

    box = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(10, 10, 10)).Shape()
    pocket = BRepPrimAPI_MakeBox(gp_Pnt(1, 0.05, 1), gp_Pnt(9, 9, 11)).Shape()
    shape = BRepAlgoAPI_Cut(box, pocket).Shape()
    path = tmp_path / "in.brep"
    BRepTools.Write_s(shape, str(path))
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    faces = _maps(shape)["face"]
    found = {}
    for i in range(1, faces.Extent() + 1):
        p = GProp_GProps()
        BRepGProp.SurfaceProperties_s(TopoDS.Face_s(faces.FindKey(i)), p)
        c = p.CentreOfMass()
        if abs(c.Y() - 0.05) < 1e-9:
            found["pocket"] = i
        elif abs(c.Y()) < 1e-9:
            found["outer"] = i
    return str(path), found["pocket"], found["outer"]


def test_the_kernel_grows_the_wall_away_from_its_material_to_the_thickness(tmp_path: Path) -> None:
    pytest.importorskip("OCP")
    from meshpipeline.cad.repair_v4 import kernel_calls  # noqa: F401 - registers the kernel fns
    from meshpipeline.cad.repair_v4.body_kernel import _volume
    from meshpipeline.cad.repair_v4.ops.gap_close import _fill_gap
    from meshpipeline.cad.repair_v4.ws_kernel import _maps, read_brep

    brep, pocket, outer = _pocketed_box(tmp_path)
    params = GC.thicken_params({"gap_mm": 0.05}, None)
    payload = {"brep_path": brep, "out_path": str(tmp_path / "out.brep"), "quantum": 1e-6, "part_diag_mm": 17.3,
               "faces": [pocket, outer], "params": params, "target_ids": ["F1", "F2"], "ids": {}}
    res = _fill_gap(payload)
    assert "declined" not in res, res
    m = res["params"]["measured"]
    assert m["method"] == "thicken" and m["side_faces"] == 1
    assert m["moved_mm"] == pytest.approx(params["thickness_mm"] - 0.05, rel=0.05)
    old, new = read_brep(brep), read_brep(str(tmp_path / "out.brep"))
    assert _maps(new)["solid"].Extent() == 1
    # the pocket's floor (8 x 9 mm) moved 0.2 mm into the pocket, away from the material; the box's outside stayed
    assert abs(_volume(new)) - abs(_volume(old)) == pytest.approx(8 * 9 * 0.2, rel=0.02)
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    BRepBndLib.Add_s(new, b)
    assert b.Get()[1] == pytest.approx(0.0, abs=1e-6)


def test_the_kernel_declines_air_between_the_faces(tmp_path: Path) -> None:
    pytest.importorskip("OCP")
    from meshpipeline.cad.repair_v4 import kernel_calls  # noqa: F401 - registers the kernel fns
    from meshpipeline.cad.repair_v4.ops.gap_close import _fill_gap

    brep, pocket, outer = _pocketed_box(tmp_path)
    from meshpipeline.cad.repair_v4.ws_kernel import _maps, read_brep
    # the pocket's two side walls (x = 1 and x = 9) face each other across 8 mm of AIR
    shape = read_brep(brep)
    faces = _maps(shape)["face"]
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopoDS import TopoDS
    sides = []
    for i in range(1, faces.Extent() + 1):
        p = GProp_GProps()
        BRepGProp.SurfaceProperties_s(TopoDS.Face_s(faces.FindKey(i)), p)
        if abs(p.CentreOfMass().X() - 1) < 1e-9 or abs(p.CentreOfMass().X() - 9) < 1e-9:
            sides.append(i)
    payload = {"brep_path": brep, "out_path": str(tmp_path / "out.brep"), "quantum": 1e-6, "part_diag_mm": 17.3,
               "faces": sides, "params": {"thickness_mm": 40.0, "max_mm": 40.0}, "target_ids": ["F1", "F2"],
               "ids": {}}
    assert "not_a_wall" in _fill_gap(payload)["declined"]
