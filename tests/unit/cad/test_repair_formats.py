# Responsibility: Verify a repaired STEP is written back in the upload's own format (IGES, BREP) and read back to the
# same bodies and volume, in the upload's unit; and that an IGES is written as STEP in the unit it declares.
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("OCP")

from meshpipeline.cad.repair_formats import (  # noqa: E402
    FormatConvertError,
    bodies_and_volume,
    iges_to_step,
    upload_format,
    write_back,
)
from meshpipeline.contracts.geometry_units import LengthUnit  # noqa: E402


def _two_boxes():
    from OCP.BRep import BRep_Builder
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS_Compound

    builder, comp = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(comp)
    builder.Add(comp, BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape())
    builder.Add(comp, BRepPrimAPI_MakeBox(gp_Pnt(50, 0, 0), 5.0, 5.0, 5.0).Shape())
    return comp


def _iges(path: Path, unit: str) -> Path:
    from OCP.IGESControl import IGESControl_Writer
    writer = IGESControl_Writer(unit, 1)
    writer.AddShape(_two_boxes())
    writer.ComputeModel()
    assert writer.Write(str(path))
    return path


def _extent(shape) -> float:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    xmin, _, _, xmax, _, _ = box.Get()
    return xmax - xmin


@pytest.mark.parametrize("unit, applied", [("MM", LengthUnit.millimetre), ("IN", LengthUnit.inch)])
def test_an_iges_round_trips_through_step_with_its_bodies_volume_and_unit(tmp_path, unit, applied):
    from meshpipeline.cad.iges_read import read_iges
    from meshpipeline.cad.repair_formats import _read_step
    from meshpipeline.cad.unit_evidence import parser_applied_unit

    iges = _iges(tmp_path / "part.igs", unit)
    step = tmp_path / "part.step"
    iges_to_step(iges, step)
    assert parser_applied_unit(step) is applied             # staged exactly as the IGES is
    stepped = _read_step(step)
    assert bodies_and_volume(stepped)[0] == 2

    back = tmp_path / "part-repaired.igs"
    record = write_back(step, "iges", back, unit_of=iges)
    assert record["bodies"] == 2
    assert abs(record["volume"] - record["step_volume"]) <= 0.01 * record["step_volume"]
    assert parser_applied_unit(back) is applied              # the customer's unit, kept
    assert abs(_extent(read_iges(back)) - _extent(read_iges(iges))) < 1e-3


def test_a_repaired_step_round_trips_to_brep(tmp_path):
    from meshpipeline.cad.ingest.cad import write_step
    step = tmp_path / "geometry-repaired.step"
    write_step(_two_boxes(), step)
    record = write_back(step, "brep", tmp_path / "geometry-repaired.brep", unit_of=step)
    assert record["bodies"] == 2 and abs(record["volume"] - (6000.0 + 125.0)) < 61.0


def test_a_format_with_no_writer_or_an_unreadable_step_is_refused(tmp_path):
    bad = tmp_path / "bad.step"
    bad.write_text("not a step")
    with pytest.raises(FormatConvertError):
        write_back(bad, "iges", tmp_path / "x.igs", unit_of=bad)
    with pytest.raises(FormatConvertError):
        write_back(bad, "ecxml", tmp_path / "x.ecxml", unit_of=bad)
    with pytest.raises(FormatConvertError):
        iges_to_step(bad, tmp_path / "y.step")


def test_the_upload_format_is_read_from_the_conversion_record(tmp_path):
    from OCP.BRepTools import BRepTools

    from meshpipeline.cad.ingest.canonical import canonicalise
    brep = tmp_path / "in" / "part.brep"
    brep.parent.mkdir()
    BRepTools.Write_s(_two_boxes(), str(brep))
    canonical = canonicalise(brep, tmp_path, stem="geometry")
    assert upload_format(canonical.path) == ("brep", "BREP")
    assert upload_format(tmp_path / "x.igs") == ("iges", "IGES")
    assert upload_format(tmp_path / "x.step") == ("step", "STEP")
