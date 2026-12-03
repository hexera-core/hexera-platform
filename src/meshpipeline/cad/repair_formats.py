# Responsibility: Carry any exact-CAD upload across the STEP-only CAD repair and back: what format the customer sent,
# an IGES read the product's one way (cad/iges_read) and written as STEP in the unit it declares, and a repaired STEP
# written back in the upload's own format where OpenCascade has a writer (IGES, BREP) - checked by reading it back.
# Boundaries: converts and checks files; it repairs nothing, decides nothing about a run, and raises nothing but
# FormatConvertError. BREP and ECXML uploads already arrive as STEP (cad/ingest/canonical); STEP stays STEP.
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: OpenCascade's `write.iges.unit` name for each unit the pipeline resolves.
_IGES_UNIT_NAMES = {"mm": "MM", "cm": "CM", "m": "M", "in": "IN"}

#: A copy's volume may differ from the repaired STEP's by at most this fraction (1%).
VOLUME_TOLERANCE = 0.01

#: Upload formats the repaired STEP is written back to, as (format key, file suffix).
WRITERS = {"iges": ".igs", "brep": ".brep"}


class FormatConvertError(RuntimeError):
    """A file could not be carried to STEP for repair, or a repaired STEP back to the upload's format."""


def upload_format(path) -> tuple[str, str]:
    """(format key, label) of what the customer uploaded, for the canonical file at `path`: the source the conversion
    recorded beside a converted file (cad/ingest/canonical), else the file's own format. ("", "") when unknown."""
    from meshpipeline.cad.ingest.canonical import read_sidecar
    from meshpipeline.contracts.intake_formats import format_for_key, format_for_suffix

    side = read_sidecar(path) or {}
    fmt = format_for_key(str(side.get("source_format") or "")) or format_for_suffix(Path(path).suffix)
    if fmt is None:
        return "", ""
    return fmt.key, _SHORT.get(fmt.key, fmt.label)


#: How a format is named in a sentence.
_SHORT = {"step": "STEP", "iges": "IGES", "brep": "BREP", "ecxml": "ECXML", "stl": "STL", "vtp": "VTP"}


def _unit_of(path: Path):
    """The unit the parser applies to `path` (cad/unit_evidence), which a converted file declares so it stages the
    same as the upload."""
    from meshpipeline.cad.unit_evidence import parser_applied_unit

    return parser_applied_unit(path)


def iges_to_step(iges: Path, step: Path) -> None:
    """Write the shape in `iges` (read by cad/iges_read: B-splines kept whole, corners cut) to `step`, DECLARING the
    unit the parser applied to the IGES - so staging reads the STEP exactly as it reads the IGES, and the upload's
    approved interpretation still holds for it. Raises FormatConvertError."""
    from meshpipeline.cad.iges_read import read_iges

    try:
        shape = read_iges(iges)
        if shape is None or shape.IsNull():
            raise FormatConvertError("the IGES file holds no shape")
        from meshpipeline.cad.repair.conservative import _write_step

        _write_step(shape, Path(step), unit=_unit_of(Path(iges)))
    except FormatConvertError:
        raise
    except Exception as exc:  # noqa: BLE001 - every failure here is "it could not be converted"
        raise FormatConvertError(f"{type(exc).__name__}: {str(exc)[:200]}") from exc
    if not Path(step).exists() or Path(step).stat().st_size == 0:
        raise FormatConvertError("the STEP file was not written")


def _read_step(step: Path):
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    if reader.ReadFile(str(step)) != IFSelect_RetDone:
        raise FormatConvertError(f"the repaired STEP {Path(step).name} could not be read")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape is None or shape.IsNull():
        raise FormatConvertError("the repaired STEP holds no shape")
    return shape


def bodies_and_volume(shape) -> tuple[int, float]:
    """(solids, or shells when there are none; total volume of the solids)."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    def count(kind) -> int:
        n, explorer = 0, TopExp_Explorer(shape, kind)
        while explorer.More():
            n += 1
            explorer.Next()
        return n

    solids = count(TopAbs_SOLID)
    if not solids:
        return count(TopAbs_SHELL), 0.0
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return solids, abs(float(props.Mass()))


def _checked(before, after, what: str) -> None:
    if after[0] != before[0]:
        raise FormatConvertError(f"the {what} copy reads back with {after[0]} bodies where the repaired STEP has "
                                 f"{before[0]}")
    if before[1] > 0 and abs(after[1] - before[1]) > VOLUME_TOLERANCE * before[1]:
        raise FormatConvertError(f"the {what} copy's volume differs from the repaired STEP's by "
                                 f"{abs(after[1] - before[1]) / before[1]:.1%}")


def _write_iges(shape, dest: Path, unit_of: Path):
    from OCP.IGESControl import IGESControl_Writer
    from OCP.Interface import Interface_Static

    from meshpipeline.cad.iges_read import read_iges

    unit = _unit_of(Path(unit_of))
    name = _IGES_UNIT_NAMES.get(str(getattr(unit, "value", unit) or "mm"))
    if name is None:
        raise FormatConvertError(f"the upload's unit {unit!r} has no IGES name here")
    writer = IGESControl_Writer(name, 1)            # 1: BRep mode (MSBO solids), so a solid stays a solid
    if not Interface_Static.SetIVal_s("write.iges.brep.mode", 1):
        raise FormatConvertError("OpenCascade refused write.iges.brep.mode=1")
    if not writer.AddShape(shape):
        raise FormatConvertError("the repaired shape could not be added to the IGES writer")
    writer.ComputeModel()
    if not writer.Write(str(dest)):
        raise FormatConvertError("the IGES file could not be written")
    return read_iges(dest)


def _write_brep(shape, dest: Path, unit_of: Path):
    """A BREP records no unit: the repaired STEP's millimetres are written as they read, which is how the upload's
    numbers came in (cad/ingest/cad.write_step labels them millimetres unchanged)."""
    from OCP.BRepTools import BRepTools

    from meshpipeline.cad.ingest.cad import read_brep

    if not BRepTools.Write_s(shape, str(dest)):
        raise FormatConvertError("the BREP file could not be written")
    return read_brep(dest)


def write_back(step: Path, fmt: str, dest: Path, *, unit_of: Path) -> dict:
    """Write the repaired `step` as the upload's own format `fmt` (a WRITERS key) at `dest`, in the unit the upload
    `unit_of` declares; then read it back and check it holds as many bodies as the STEP and a volume within
    VOLUME_TOLERANCE of it. Returns what was checked. Raises FormatConvertError."""
    writer = {"iges": _write_iges, "brep": _write_brep}.get(fmt)
    if writer is None:
        raise FormatConvertError(f"no writer for {fmt!r}")
    try:
        shape = _read_step(Path(step))
        before = bodies_and_volume(shape)
        back = writer(shape, Path(dest), Path(unit_of))
        if back is None or back.IsNull():
            raise FormatConvertError(f"the {fmt} copy reads back empty")
        after = bodies_and_volume(back)
    except FormatConvertError:
        raise
    except Exception as exc:  # noqa: BLE001 - every failure here is "no copy"
        raise FormatConvertError(f"{type(exc).__name__}: {str(exc)[:200]}") from exc
    _checked(before, after, fmt.upper())
    return {"path": str(dest), "format": fmt, "bodies": after[0], "volume": after[1], "step_volume": before[1]}


__all__ = ["VOLUME_TOLERANCE", "WRITERS", "FormatConvertError", "bodies_and_volume", "iges_to_step",
           "upload_format", "write_back"]
