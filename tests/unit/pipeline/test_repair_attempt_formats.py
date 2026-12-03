# Responsibility: Verify CAD repair takes every upload whose canonical form is an exact CAD solid - an IGES converted to
# STEP, a BREP as ingest converted it - meshes the repaired STEP, and hands the customer a checked copy in their own
# format; a mesh upload is declined in plain words, and an IGES that cannot be converted meshes the original.
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from tests._geometry_support import geometry_state, interpretation_ref, source_ref

import meshpipeline.settings.cad_repair as rcfg
from meshpipeline.cad.repair.contracts import RepairMeasurement, RepairReport, RepairStatus
from meshpipeline.contracts.geometry_source import MaterializedGeometry
from meshpipeline.contracts.geometry_units import LengthUnit
from meshpipeline.pipeline import repair_words as W
from meshpipeline.pipeline.repair_attempt import node_repair_attempt

pytest.importorskip("OCP")

_GAP = {"code": "wire_gap", "severity": "error", "entity": "edge:8", "region": "unknown", "message": "a gap",
        "measurements": {}, "location": {"centroid": [1.0, 2.0, 3.0]}}


def _box():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    return BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape()


def _solid_iges(path: Path, unit: str = "IN") -> Path:
    """A solid box written as an IGES in BRep mode (MSBO), declaring `unit`."""
    from OCP.IGESControl import IGESControl_Writer
    writer = IGESControl_Writer(unit, 1)
    writer.AddShape(_box())
    writer.ComputeModel()
    assert writer.Write(str(path))
    return path


def _state(path: Path, unit: LengthUnit = LengthUnit.millimetre, **over) -> dict:
    ref = source_ref(local_file=path, filename=path.name)
    geometry = MaterializedGeometry(ref=ref, interpretation=interpretation_ref(geometry_source_id=ref.source_id,
                                                                               unit=unit),
                                    local_path=path)
    state = {"job_id": "job-1", "engine": "snappy", "geometry": geometry.to_state(),
             "repair_status": RepairStatus.repairable.value,
             "repair_report": {"status": "repairable", "report": {
                 "summary": "inspected", "defects": [{"code": "wire_gap", "severity": "error", "count": 1}],
                 "entities": [dict(_GAP)]}}}
    state.update(over)
    return state


@pytest.fixture(autouse=True)
def _opted_in(monkeypatch):
    monkeypatch.setattr(rcfg, "CAD_REPAIR_ENABLED", True)
    monkeypatch.setattr(rcfg, "CAD_REPAIR_AUTONOMOUS", True)


@pytest.fixture
def repairs(monkeypatch):
    """A repair that rewrites the STEP it is given (the same solid, written again) and reports one kept fix."""
    calls = []

    def _repair(source, destination, **kw):
        from meshpipeline.cad.repair.conservative import _write_step
        from meshpipeline.cad.repair_formats import _read_step
        from meshpipeline.cad.unit_evidence import parser_applied_unit
        calls.append((Path(source), Path(destination)))
        _write_step(_read_step(Path(source)), Path(destination), unit=parser_applied_unit(Path(source)))
        return RepairReport(
            defects=(), entities=(), summary="Repaired within the conservative caps.",
            operations=({"name": "fix_face_boundary", "mutated": True, "status": "kept", "basis": "kernel",
                         "targets": ["edge:8"], "defect_code": "wire_gap", "reason": "", "evidence": {},
                         "delta": {}},),
            measurements=tuple(RepairMeasurement(name=k, value=v) for k, v in {
                "stopped_because": "resolved", "resolved": True, "refusals": [], "operations_kept": 1}.items()))

    monkeypatch.setattr("meshpipeline.cad.repair.conservative.repair_step_file", _repair)
    monkeypatch.setattr("meshpipeline.pipeline.repair_promote.stages_for",
                        lambda geometry, engine="", budget_s=None: (True, ""))
    return calls


def test_an_iges_upload_is_repaired_as_step_and_handed_back_as_iges(tmp_path, repairs):
    iges = _solid_iges(tmp_path / "part.igs")
    state = _state(iges, unit=LengthUnit.inch)
    out = asyncio.run(node_repair_attempt(state))

    record = out["repair_attempt"]
    assert record["attempted"] is True, record
    # the repair ran on the IGES written as STEP, in the unit the IGES declares
    (source, destination), = repairs
    assert source.suffix == ".step" and destination.name == "part-repaired.step"
    from meshpipeline.cad.unit_evidence import parser_applied_unit
    assert parser_applied_unit(source) is LengthUnit.inch
    # the mesher stages the repaired STEP; the lineage names the IGES it replaced
    assert out["geometry"]["ref"]["suffix_hint"] == ".step"
    assert out["geometry"]["local_path"] == str(destination)
    assert out["geometry"]["ref"]["object_key"].endswith("/repaired.step")
    assert out["repair_lineage"]["original"]["suffix_hint"] == ".igs"
    assert out["repair_lineage"]["repaired"]["suffix_hint"] == ".step"
    assert out["geometry"]["interpretation"]["unit"] == "in"
    # the customer's download: an IGES copy, read back and checked
    copy = record["native_copy"]
    assert copy["format"] == "iges" and Path(copy["path"]).name == "part-repaired.igs"
    assert Path(copy["path"]).is_file() and copy["bodies"] == 1
    assert record["original_format"] == "iges"
    line = W.repair_check_words(state, out)
    assert line.endswith("; delivered as IGES") and "not repaired yet" not in line


def test_an_iges_that_cannot_be_converted_meshes_the_original_and_says_so(tmp_path, repairs):
    bad = tmp_path / "part.igs"
    bad.write_text("this is not an IGES file\n")
    state = _state(bad)
    out = asyncio.run(node_repair_attempt(state))
    assert out["repair_attempt"]["attempted"] is False
    assert out["repair_attempt"]["outcome"] == "iges_convert"
    assert "geometry" not in out and repairs == []
    assert W.repair_check_words(state, out) == \
        "Your IGES file could not be converted for repair; meshing your original file"


def test_a_brep_upload_is_repaired_and_handed_back_as_brep(tmp_path, repairs):
    from OCP.BRepTools import BRepTools

    from meshpipeline.cad.ingest.canonical import canonicalise
    brep = tmp_path / "upload" / "part.brep"
    brep.parent.mkdir()
    assert BRepTools.Write_s(_box(), str(brep))
    canonical = canonicalise(brep, tmp_path, stem="geometry")       # what the materialiser hands the run
    assert canonical.path.suffix == ".step"
    state = _state(canonical.path)
    out = asyncio.run(node_repair_attempt(state))

    record = out["repair_attempt"]
    assert record["attempted"] is True, record
    assert out["geometry"]["ref"]["suffix_hint"] == ".step"
    copy = record["native_copy"]
    assert copy["format"] == "brep" and copy["path"].endswith(".brep") and Path(copy["path"]).is_file()
    assert copy["bodies"] == 1 and abs(copy["volume"] - 6000.0) < 60.0
    assert W.repair_check_words(state, out).endswith("; delivered as BREP")


def test_a_mesh_upload_is_not_cad_repaired_and_says_so(tmp_path, repairs):
    state = _state(Path(geometry_state(tmp_path, filename="part.stl")["local_path"]))
    out = asyncio.run(node_repair_attempt(state))
    assert out["repair_attempt"]["attempted"] is False
    assert out["repair_attempt"]["outcome"] == "mesh"
    assert "geometry" not in out and repairs == []
    assert W.repair_check_words(state, out) == "Mesh files aren't CAD-repaired; meshing as uploaded"


def test_a_format_with_no_writer_is_handed_back_as_step_and_says_so():
    record = {"attempted": True, "operations": [], "original_format": "ecxml",
              "native_copy": {"format": "ecxml", "label": "ECXML", "no_writer": True}}
    assert W.repair_check_words({"repair_report": {"report": {}}, "repair_status": "repairable"},
                                {"repair_attempt": record}) == \
        "Repaired your part; delivered as STEP, as ECXML cannot be written back"


# The repair node publishes its Repair check step through the ownership-checked port; stood in for here.
@pytest.fixture(autouse=True)
def _execution_publisher(monkeypatch):
    from tests.execution_publisher_double import install

    import meshpipeline.application.execution_publisher as _ep
    return install(monkeypatch, _ep)
