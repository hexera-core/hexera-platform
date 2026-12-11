# Responsibility: Verify CFDREQ-66/67 (engines/flow_left_out): a body the user left out of a flow mesh reaches the flow run (application/model_spec.for_flow_run), is taken out of the CAD before staging (the kept bodies written in the source's unit, recorded, staged into each attempt), is told with the next best where it cannot be done, and is reported applied only on the built mesh's measure.
# Boundaries: a two-body STEP made in the test with the CAD kernel (OCP; skipped without it); no mesher runs (the real meshes are the lab's proof).
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from meshpipeline.engines import cfd_requirements as CR
from meshpipeline.engines import flow_left_out as FL

pytest.importorskip("OCP.BRepPrimAPI")


def _two_boxes(path: Path) -> Path:
    """A 40 x 20 x 10 mm block (Part_1) and a 10 mm cube 20 mm beside it (Part_2), in millimetres."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from meshpipeline.cad import midsurface as ms
    a = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 40, 20, 10).Shape()
    b = BRepPrimAPI_MakeBox(gp_Pnt(60, 0, 0), 10, 10, 10).Shape()
    w = STEPControl_Writer()
    w.Transfer(ms._compound([a, b]), STEPControl_AsIs)
    assert w.Write(str(path)) == IFSelect_RetDone
    return path


def _spec(*ids: str) -> dict:
    return {"bodies": {pid: {"name": "Cube" if pid == "Part_2" else "", "treatment": "leave_out"} for pid in ids}}


def test_a_body_left_out_is_taken_out_of_the_cad_in_the_source_unit(tmp_path):
    from meshpipeline.cad.scout import read_cad
    from meshpipeline.cad.unit_evidence import parser_applied_unit
    from meshpipeline.engines import body_treatment as BT
    src = _two_boxes(tmp_path / "geometry.step")
    rec = FL.kept_geometry(src, _spec("Part_2"))
    assert rec["status"] == "applied" and rec["left_out"] == ["Part_2"] and rec["bodies"] == 2
    kept = Path(rec["path"])
    assert kept.name == FL.KEPT_NAME and kept.exists()
    assert parser_applied_unit(kept) == parser_applied_unit(src)
    solids = BT.solids_of(kept, 1.0)
    assert len(solids) == 1
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    box = Bnd_Box()
    BRepBndLib.Add_s(read_cad(kept), box)
    assert box.CornerMax().X() == pytest.approx(40.0, abs=1e-3)        # the cube beside it is gone
    assert json.loads(FL.record_path(src).read_text())["status"] == "applied"
    assert FL.original(kept) == str(src) and FL.original(src) == ""
    assert rec["names"]["Part_2"] == "Cube (body 2)"


def test_the_record_is_staged_into_each_attempt(tmp_path):
    src = _two_boxes(tmp_path / "geometry.step")
    rec = FL.kept_geometry(src, _spec("Part_2"))
    ws = tmp_path / "attempt_1"
    ws.mkdir()
    got = FL.stage(ws, rec["path"])
    assert got["status"] == "applied" and (ws / FL.DROPPED_STL).exists() and (ws / FL.KEPT_STL).exists()
    assert FL.read(ws)["dropped_stl"] == FL.DROPPED_STL
    assert FL.stage(tmp_path / "attempt_1", "") == {} and not (ws / FL.FILE).exists()


@pytest.mark.parametrize("ids,why", [(("Part_1", "Part_2"), "every body was asked left out"),
                                     (("Part_7",), "is not a body of this file")])
def test_what_cannot_be_done_meshes_the_whole_part_and_says_so(tmp_path, ids, why):
    src = _two_boxes(tmp_path / "geometry.step")
    rec = FL.kept_geometry(src, _spec(*ids))
    assert rec["status"] == "next_best" and why in rec["why"] and "path" not in rec


def test_a_triangle_file_has_no_bodies_to_leave_out(tmp_path):
    src = tmp_path / "geometry.stl"
    src.write_text("solid a\nendsolid a\n")
    rec = FL.kept_geometry(src, _spec("Part_2"))
    assert rec["status"] == "next_best" and "triangles, not bodies" in rec["why"]
    ws = tmp_path / "w"
    ws.mkdir()
    FL.stage(ws, src)
    (row,) = FL.report_rows(ws)
    assert row["applied"] is False and row["delivered"].startswith("not applied - this file holds triangles")


def test_the_run_meshes_the_kept_file(tmp_path):
    @dataclasses.dataclass(frozen=True)
    class Geo:
        local_path: Path

        @property
        def path(self) -> str:
            return str(self.local_path)

    src = _two_boxes(tmp_path / "geometry.step")
    got = FL.for_run(Geo(src), _spec("Part_2"))
    assert Path(got.path).name == FL.KEPT_NAME
    assert FL.for_run(Geo(src), {"bodies": {}}).path == str(src)


def test_the_flow_spec_carries_a_body_left_out_and_nothing_else_of_the_bodies():
    from meshpipeline.application import model_spec as SPEC
    spec = {"options": {}, "bodies": {"Part_1": {"name": "Block", "treatment": "shell", "material": "steel"},
                                      "Part_2": {"name": "Cube", "treatment": "leave_out", "material": "steel"}}}
    out = SPEC.for_flow_run(spec)
    assert out["bodies"] == {"Part_2": {"name": "Cube", "treatment": "leave_out"}}
    assert FL.asked(out) == ["Part_2"]
    assert SPEC.for_flow_run({"options": {}, "bodies": {"Part_1": {"treatment": "shell"}}}) is None


def test_the_row_is_applied_only_on_the_built_mesh(tmp_path, monkeypatch):
    src = _two_boxes(tmp_path / "geometry.step")
    rec = FL.kept_geometry(src, _spec("Part_2"))
    ws = tmp_path / "w"
    ws.mkdir()
    FL.stage(ws, rec["path"])
    monkeypatch.setattr(FL, "measure", lambda _ws: {"_factor": 1.0, "Part_2": {"faces": 0, "share": 0.0}})
    (row,) = FL.report_rows(ws)
    assert row["met"] is True and row["asked"] == "Cube (body 2) left out of the mesh"
    assert "no face of the mesh lies on it" in row["delivered"]
    monkeypatch.setattr(FL, "measure", lambda _ws: {"_factor": 1.0, "Part_2": {"faces": 120, "share": 0.9}})
    (row,) = FL.report_rows(ws)
    assert row["met"] is False and row["applied"] is False and "120 faces of the mesh still lie on it" in row["delivered"]
    monkeypatch.setattr(FL, "measure", lambda _ws: None)
    (row,) = FL.report_rows(ws)
    assert row["met"] is None and "not measured" in row["delivered"]
    # the flow report carries the row even when the notes asked nothing else
    monkeypatch.setattr(FL, "measure", lambda _ws: {"_factor": 1.0, "Part_2": {"faces": 0, "share": 0.0}})
    got = CR.report(ws, {"cells": 1000}, "snappy")
    assert got is not None and [r["field"] for r in got["rows"]] == [FL.FIELD] and got["met"] == 1
