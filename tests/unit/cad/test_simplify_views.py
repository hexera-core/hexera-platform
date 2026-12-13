# Responsibility: Verify the simplification reviewer's pictures are drawn in the bounded child from the STEP itself, one sheet per eight candidates, each a real PNG - and that a failure is no pictures, never an error.
from __future__ import annotations

from pathlib import Path

import pytest


def _plate_step(path: Path, holes: int) -> Path:
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(20 * holes + 20, 40, 8)).Shape()
    for n in range(holes):
        plate = BRepAlgoAPI_Cut(plate, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20 + 20 * n, 20, -1),
                                                                        gp_Dir(0, 0, 1)), 3.0, 10.0).Shape()).Shape()
    w = STEPControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(plate, STEPControl_AsIs)
    w.Write(str(path))
    return path


def test_the_candidates_are_drawn_from_the_step_in_the_child_eight_to_a_sheet(tmp_path):
    pytest.importorskip("pyvista")
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import recognise
    from meshpipeline.cad.simplify.views import review_sheets_from_file
    src = _plate_step(tmp_path / "plate.step", 9)
    cands, _ = recognise(_read_shape(src))
    holes = [c.to_dict() for c in cands if c.kind.value == "hole"]
    assert len(holes) == 9
    sheets = review_sheets_from_file(src, holes, budget_s=120)
    assert [len(ids) for ids, _ in sheets] == [8, 1]
    assert [i for ids, _ in sheets for i in ids] == [c["id"] for c in holes]
    assert all(png[:8] == b"\x89PNG\r\n\x1a\n" for _, png in sheets)


def test_no_candidates_or_no_time_is_no_pictures(tmp_path):
    from meshpipeline.cad.simplify.views import review_sheets_from_file
    src = tmp_path / "missing.step"
    assert review_sheets_from_file(src, [], budget_s=60) == []
    assert review_sheets_from_file(src, [{"id": "hole0", "faces": [1]}], budget_s=0) == []
    assert review_sheets_from_file(src, [{"id": "hole0", "faces": [1]}], budget_s=30) == []      # no such file
