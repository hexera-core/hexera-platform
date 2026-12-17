# Responsibility: Turn any accepted geometry file into one of the two canonical forms: a CAD solid (STEP/IGES) or a triangle surface (STL).
# Owns: the format decision by content, the pass-through of formats already canonical, the conversions, and the record of what was converted.
# Boundaries: one file in, one canonical file out, in the source's own unit (a COLLADA unit outside the vocabulary aside: its reader converts it exactly into mm); it never scales, repairs or meshes.
# Collaborates with: application/geometry_materializer.py and application/geometry_check.py (its two callers), cad/ingest/readers.py, cad/ingest/cad.py.
from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from meshpipeline.contracts.intake_formats import (
    CANONICAL_SUFFIX,
    NATIVE_UNKNOWN_TOOL,
    GeometryKind,
    format_for_key,
    format_for_suffix,
    native_format_for_suffix,
    unsupported_message,
)

#: Written beside a converted file: what it was converted from, and what the source carried.
SIDECAR_SUFFIX = ".ingest.json"


class IngestError(ValueError):
    """A file that cannot become canonical geometry. The message is a plain sentence for the user."""


@dataclass(frozen=True)
class CanonicalGeometry:
    path: Path                      # the file every consumer reads from here on
    kind: GeometryKind              # what it is: an exact CAD solid, or triangles
    source_format: str              # the format the bytes were read as (contracts key)
    converted: bool                 # False: the uploaded bytes themselves (an already-canonical format)
    regions: tuple[str, ...] = ()   # named groups/bodies the source carried, as written
    notes: tuple[str, ...] = ()
    stats: dict = field(default_factory=dict)
    #: What a thermal model (ECXML) carries beyond its shape, in brief: regions with their fluid or
    #: solid role, material and power, the boundary patches it implies. The whole of it is in the
    #: sidecar beside `path` (cad/ingest/ecxml_build.SIDECAR_SUFFIX).
    physics: dict = field(default_factory=dict)

    def facts(self) -> dict:
        """The plain facts other workstreams read: what kind of geometry this is, and from what."""
        fmt = format_for_key(self.source_format)
        out: dict = {"geometry_kind": self.kind.value, "source_format": self.source_format,
               "source_format_label": fmt.label if fmt else self.source_format,
               "converted": self.converted, "source_regions": list(self.regions)}
        if self.physics:
            out["thermal_model"] = dict(self.physics)
        if self.source_format in _SAID_ON_STAGE and self.notes:
            out["file_notes"] = list(self.notes)
        return out


#: The formats whose reading notes are written for the user and said on the part stage as they
#: stand (RHINO-2: which objects were read from triangles, left out, and why). Other formats'
#: notes are the record's, in the words of the reader that wrote them.
_SAID_ON_STAGE = frozenset({"3dm"})


def _refuse_native(sniffed: str) -> IngestError:
    from meshpipeline.cad.ingest.sniff import native_suffix

    suffix = native_suffix(sniffed) or ""
    if native_format_for_suffix(suffix) is not None:
        return IngestError(unsupported_message(suffix))
    return IngestError(NATIVE_UNKNOWN_TOOL)


def resolve_format(src: Path) -> str:
    """The format key the file IS: its content when that names it, else the suffix's format."""
    from meshpipeline.cad.ingest.sniff import native_suffix, sniff_format

    sniffed = sniff_format(src)
    if native_suffix(sniffed) is not None:
        raise _refuse_native(sniffed or "")
    if sniffed and format_for_key(sniffed) is not None:
        return sniffed
    declared = format_for_suffix(src.suffix)
    if declared is None:
        raise IngestError(unsupported_message(src.suffix.lower()))
    return declared.key


def canonicalise(src, workdir=None, *, stem: str | None = None,
                 ecxml_form: str = "fused") -> CanonicalGeometry:
    """The canonical form of `src`, written into `workdir` (default: beside it).

    STEP, IGES, VTP and a well-formed STL are returned AS THEY ARE - the bytes the user uploaded,
    so every engine that reads them today reads exactly what it read before. Everything else is
    converted: an exact CAD format to STEP, a mesh format to STL, its named groups kept as named
    STL solids. A file that turns out to be another format than its name says is read as what
    it is.

    An ECXML thermal model has two forms: "fused" (one STEP of conformal named solids plus the
    air, what multi-region snappyHexMesh meshes; the default) and "placed" (its parts where the
    file puts them, nothing joined - what the geometry check draws and the snap-grid mesher
    reads, ecxml_placed)."""
    src = Path(src)
    workdir = Path(workdir) if workdir is not None else src.parent
    workdir.mkdir(parents=True, exist_ok=True)
    stem = stem or src.stem
    key = resolve_format(src)
    fmt = format_for_key(key)
    if fmt is None:                       # resolve_format only answers registered keys
        raise IngestError(unsupported_message(src.suffix.lower()))

    if key == "stl":
        return _canonical_stl(src, workdir, stem)
    if key == "step":
        faceted = _faceted_census(src)
        if faceted is not None:
            return _faceted_step(src, workdir / f"{stem}.stl", faceted)
    if fmt.canonical:
        path = src
        if format_for_suffix(src.suffix) is not fmt:
            # named as something else: the readers downstream dispatch on the suffix, so the
            # bytes get the name of what they are
            path = workdir / f"{stem}{fmt.suffixes[0]}"
            shutil.copy2(src, path)
        return CanonicalGeometry(path=path, kind=fmt.kind, source_format=key,
                                 converted=path != src)

    if key == "ecxml" and ecxml_form == "placed":
        result = ecxml_placed(src, workdir / f"{stem}.stl")
        _write_sidecar(result, declared_unit=_source_unit(src, fmt))
        return result
    dest = workdir / f"{stem}{CANONICAL_SUFFIX[fmt.kind]}"
    if dest.resolve() == src.resolve():
        raise IngestError("internal: the canonical file would overwrite its own source")
    if fmt.kind is GeometryKind.cad:
        result = _cad_to_step(src, key, dest)
    else:
        result = _surface_to_stl(src, key, dest)
    _write_sidecar(result, declared_unit=_source_unit(src, fmt))
    return result


def _faceted_census(src: Path):
    from meshpipeline.cad.ingest.step_facets import is_faceted_step

    try:
        return is_faceted_step(src)
    except (OSError, ValueError):
        return None                  # unreadable here: OpenCASCADE has the last word, as before


def _faceted_step(src: Path, dest: Path, census) -> CanonicalGeometry:
    """A STEP that is a triangle mesh (a scan or an STL a converter wrapped as STEP) goes down
    the SURFACE road: its flat triangles become the canonical STL, exactly, in the file's own
    numbers. On the CAD road every facet would be a face - an opening candidate, a region to
    separate - and OpenCASCADE takes minutes over a hundred thousand of them."""
    from meshpipeline.cad.ingest import limits
    from meshpipeline.cad.ingest.step_facets import (
        FacetedReadError,
        read_faceted,
        read_faceted_occ,
    )
    from meshpipeline.cad.ingest.surface import (
        SurfaceError,
        SurfaceMesh,
        clean,
        stats,
        write_canonical_stl,
    )

    try:
        try:
            pts, tris = read_faceted(src)
        except FacetedReadError:
            pts, tris = read_faceted_occ(src)
        mesh = clean(SurfaceMesh(pts, tris))
    except (FacetedReadError, SurfaceError, limits.ReadLimitExceeded) as exc:
        raise IngestError(f"the faceted STEP file could not be read ({exc})") from exc
    if mesh.n_triangles > limits.MAX_TRIANGLES:
        raise IngestError(limits.too_many_triangles())
    write_canonical_stl(mesh, dest)
    result = CanonicalGeometry(
        path=dest, kind=GeometryKind.surface, source_format="step", converted=True,
        notes=(f"the STEP file is a faceted mesh ({census.describe()}), so it is read as the "
               "triangle surface it is",) + tuple(mesh.notes),
        stats=stats(mesh))
    _write_sidecar(result, declared_unit={"resolved": False, "detail": _faceted_unit_detail(src)})
    return result


def _faceted_unit_detail(src: Path) -> str:
    """Why a faceted STEP's unit is asked: the label is the converter's, not the designer's - a
    mesh has no unit to carry, so whatever the converter wrote is a default (a metre header over
    millimetre numbers makes a 300 mm aorta 300 m long)."""
    try:
        from meshpipeline.cad.unit_evidence import _step_evidence

        said = _step_evidence(src)
        label = said.unit.value if said.resolved and said.unit is not None else ""
    except Exception:  # noqa: BLE001 - the detail is a courtesy
        label = ""
    states = f" (it states {label})" if label else ""
    return (f"the STEP file is a faceted mesh: its unit label{states} was written by the "
            "program that converted it, so it is not taken as the part's unit")


def surface_to_stl(src, dest) -> CanonicalGeometry:
    """Any surface file (VTP included, which canonicalise passes through for the engine that reads
    it natively) written as the canonical STL at `dest`, for an engine that reads only STL."""
    src, dest = Path(src), Path(dest)
    key = resolve_format(src)
    fmt = format_for_key(key)
    if fmt is None or fmt.kind is not GeometryKind.surface:
        raise IngestError(f"{src.suffix or 'this file'} is not a surface")
    return _surface_to_stl(src, key, dest)


def _source_unit(src: Path, fmt) -> dict:
    """What the SOURCE states about its unit, kept beside the converted file - which carries none
    (STL) or only the converter's label (STEP from a BREP)."""
    if not fmt.declares_units:
        return {"resolved": False, "detail": f"the uploaded {fmt.label} does not record a unit"}
    from meshpipeline.cad.ingest.units import declared_unit

    try:
        evidence = declared_unit(src, fmt.key)
    except Exception:  # noqa: BLE001 - a unit that cannot be read is asked, never assumed
        evidence = None
    if evidence is None:
        return {"resolved": False, "detail": f"the {fmt.label}'s unit could not be read"}
    return {"resolved": bool(evidence.resolved),
            "unit": evidence.unit.value if evidence.unit is not None else None,
            "detail": evidence.detail}


def _cad_to_step(src: Path, key: str, dest: Path) -> CanonicalGeometry:
    from meshpipeline.cad.ingest.cad import CadReadError, brep_to_step

    if key == "ecxml":
        return _ecxml_to_step(src, dest)
    if key == "3dm":
        return _3dm_to_step(src, dest)
    if key != "brep":
        raise IngestError(f"internal: no CAD converter for {key!r}")
    try:
        stats = brep_to_step(src, dest)
    except CadReadError as exc:
        raise IngestError(str(exc)) from exc
    notes = []
    if stats.get("solids", 0) == 0:
        notes.append("the BREP file holds surfaces but no closed solid")
    return CanonicalGeometry(path=dest, kind=GeometryKind.cad, source_format=key, converted=True,
                             notes=tuple(notes), stats=stats)


#: INGEST-3dm-cache (dev, 11 Dec, a 20 MB yacht of 20,641 faces): the Rhino model is rebuilt as exact CAD once per
#: upload on a worker, not once per step. The check read it in 325 s, then its FEA naming (the walls, the face map)
#: and its CFD naming (the flow parts, the face map) each converted it again - 881 s and 551 s of naming with no
#: model call in the first. The STEP written is kept on the worker's disk under the file's own digest, for a while.
RHINO_CACHE_DIR = Path(tempfile.gettempdir()) / "hexera_3dm_steps"
RHINO_CACHE_KEEP_S = 3 * 3600.0
RHINO_CACHE_MAX = 6
#: bumped when the conversion itself changes, so a kept STEP of the old one is never served
RHINO_CACHE_VERSION = "1"


def _rhino_key(src: Path) -> str:
    import hashlib
    h = hashlib.sha256(RHINO_CACHE_VERSION.encode())
    with open(src, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _rhino_kept(key: str, dest: Path) -> CanonicalGeometry | None:
    """The conversion kept for this file, copied to `dest`; None when none is kept (or it cannot be read). Never
    raises."""
    import json
    import shutil
    import time
    try:
        step, meta = RHINO_CACHE_DIR / f"{key}.step", RHINO_CACHE_DIR / f"{key}.json"
        if not (step.is_file() and meta.is_file()) or time.time() - meta.stat().st_mtime > RHINO_CACHE_KEEP_S:
            return None
        m = json.loads(meta.read_text(encoding="utf-8"))
        shutil.copyfile(step, dest)
        return CanonicalGeometry(path=dest, kind=GeometryKind.cad, source_format="3dm", converted=True,
                                 regions=tuple(m.get("regions") or ()), notes=tuple(m.get("notes") or ()),
                                 stats=dict(m.get("stats") or {}))
    except Exception:  # noqa: BLE001 - converted again, as before
        return None


def _rhino_keep(key: str, got: CanonicalGeometry) -> None:
    """Keep a conversion for the next step on this worker (written whole, then renamed in: a step reading meanwhile
    never sees half a file); the oldest past RHINO_CACHE_MAX go. Best effort."""
    import json
    import os
    import shutil
    import time
    try:
        RHINO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tag = f".{os.getpid()}.{time.time_ns()}.tmp"
        step, meta = RHINO_CACHE_DIR / f"{key}.step", RHINO_CACHE_DIR / f"{key}.json"
        shutil.copyfile(got.path, step.with_name(step.name + tag))
        os.replace(step.with_name(step.name + tag), step)
        meta.with_name(meta.name + tag).write_text(json.dumps(
            {"regions": list(got.regions), "notes": list(got.notes), "stats": got.stats}, default=str), encoding="utf-8")
        os.replace(meta.with_name(meta.name + tag), meta)
        kept = sorted(RHINO_CACHE_DIR.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for old in kept[RHINO_CACHE_MAX:]:
            for f in (old, old.with_suffix(".step")):
                f.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - not kept: the next step converts it again
        return


def _3dm_to_step(src: Path, dest: Path) -> CanonicalGeometry:
    try:
        key = _rhino_key(src)
    except OSError:
        key = ""
    got = _rhino_kept(key, dest) if key else None
    if got is not None:
        return got
    got = _3dm_convert(src, dest)
    if key and got.kind is GeometryKind.cad:
        _rhino_keep(key, got)
    return got


def _3dm_convert(src: Path, dest: Path) -> CanonicalGeometry:
    """A Rhino model as exact CAD (cad/ingest/rhino_cad): every Brep, extrusion and surface on its
    own NURBS, one named body per object, written as one STEP in the file's own numbers - the path
    a STEP upload takes from here on. A mesh object, or an object whose exact read fails, is
    carried as its triangles beside them; each kind is said in a note. A model with no exact
    object at all (meshes only), or with meshes too fine to carry as CAD faces, is read from its
    triangles as a whole - the surface path, as before."""
    from meshpipeline.cad.ingest.rhino_cad import (
        SUBD_ONLY,
        RhinoCadError,
        read_3dm_cad,
        write_bodies_step,
    )

    try:
        read = read_3dm_cad(src)
    except RhinoCadError as exc:
        raise IngestError(str(exc)) from exc
    except ImportError as exc:                  # rhino3dm is in the image (requirements/runtime)
        raise IngestError("the Rhino reader is not installed here") from exc
    if read.exact_count == 0 or read.too_fine:
        try:
            whole = _surface_to_stl(src, "3dm", dest.with_suffix(".stl"))
        except IngestError:
            if read.subd and not read.bodies:
                raise IngestError(SUBD_ONLY.rstrip(".")) from None
            if read.exact_count == 0:
                raise
            whole = None
        if whole is not None:
            meshes_only = read.mesh_objects == read.surface_objects
            if meshes_only:
                said: tuple[str, ...] = ("this Rhino file holds only meshes, so it is meshed from "
                                         "their triangles",)
            else:
                said = ("this Rhino file is read from the triangles Rhino saved with it"
                        + (" - its meshes are too fine to carry beside the exact surfaces"
                           if read.too_fine else ""),
                        *[n for n in read.notes() if "too fine" not in n])
            return CanonicalGeometry(path=whole.path, kind=GeometryKind.surface,
                                     source_format="3dm", converted=True, regions=whole.regions,
                                     notes=(*said, *whole.notes), stats=whole.stats)
    if not read.bodies:
        raise IngestError("the Rhino file holds no surfaces, solids or meshes")
    from meshpipeline.cad.ingest.cad import shape_stats

    try:
        names = write_bodies_step(read.bodies, dest)
    except RhinoCadError as exc:
        raise IngestError(str(exc)) from exc
    stats = shape_stats(_compound([b.shape for b in read.bodies]))
    stats.update({"rhino_objects": read.surface_objects, "exact_objects": read.exact_count,
                  "mesh_objects": len(read.meshes), "triangle_objects": len(read.from_triangles),
                  "left_out_objects": len(read.left_out) + len(read.too_fine) + len(read.subd),
                  "seam_splits": read.seam_splits, "tolerance": read.tolerance})
    regions = tuple(names) if len(set(names)) > 1 else ()
    return CanonicalGeometry(path=dest, kind=GeometryKind.cad, source_format="3dm",
                             converted=True, regions=regions, notes=tuple(read.notes()),
                             stats=stats)


def _compound(shapes):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    b = BRep_Builder()
    comp = TopoDS_Compound()
    b.MakeCompound(comp)
    for s in shapes:
        b.Add(comp, s)
    return comp


def _ecxml_to_step(src: Path, dest: Path) -> CanonicalGeometry:
    """An ECXML thermal model as one STEP holding a named solid per part and the air around them,
    its physics written beside it (cad/ingest/ecxml_build). When the parts cannot be joined (the
    fused build refuses or OpenCASCADE fails), the model is still read: as its placed parts
    (ecxml_placed), which the placed-parts mesher meshes without joining anything - said in a
    note, so nobody takes it for the fused form."""
    from meshpipeline.cad.ingest.ecxml import EcxmlError, read_ecxml
    from meshpipeline.cad.ingest.ecxml_build import ecxml_to_step, physics_summary

    try:
        read_ecxml(src)
    except EcxmlError as exc:
        raise IngestError(f"the ECXML model could not be converted: {exc}") from exc
    try:
        built, stats = ecxml_to_step(src, dest)
    except EcxmlError as exc:
        placed = ecxml_placed(src, dest.with_suffix(".stl"))
        note = (f"the parts could not be joined into one conformal STEP ({exc}); the model is kept "
                "as its placed parts, which the placed-parts mesher (snap grid) meshes without "
                "joining them")
        return CanonicalGeometry(path=placed.path, kind=placed.kind, source_format="ecxml",
                                 converted=True, regions=placed.regions,
                                 notes=(note, *placed.notes), stats=placed.stats,
                                 physics={**placed.physics, "fused": False,
                                          "fused_refusal": str(exc)})
    return CanonicalGeometry(path=dest, kind=GeometryKind.cad, source_format="ecxml",
                             converted=True, regions=built.region_names,
                             notes=tuple(built.notes), stats=stats,
                             physics=physics_summary(built.sidecar))


def ecxml_placed(src: Path, dest: Path) -> CanonicalGeometry:
    """An ECXML thermal model as its PLACED parts (cad/ingest/ecxml_place): one STL of named
    solids, each part where the file puts it, nothing joined, in millimetres - with the physics
    beside it in the same sidecar as the fused form. What the geometry check draws and measures,
    and what the placed-parts mesher needs; no boolean, so it costs milliseconds per part."""
    from meshpipeline.cad.ingest.ecxml import EcxmlError
    from meshpipeline.cad.ingest.ecxml_build import physics_summary
    from meshpipeline.cad.ingest.ecxml_place import write_placed

    try:
        placement, sidecar = write_placed(src, dest)
    except EcxmlError as exc:
        raise IngestError(f"the ECXML model could not be read: {exc}") from exc
    live = [n for p, n in zip(placement.parts, placement.names) if not p.dropped]
    return CanonicalGeometry(
        path=dest, kind=GeometryKind.surface, source_format="ecxml", converted=True,
        regions=("air", *live), notes=tuple(placement.notes),
        stats={"regions": len(live) + 1, "fluid_regions": 1, "placed_parts": len(live)},
        physics={**physics_summary(sidecar), "placed_parts": True})


def surface_stl(canonical: CanonicalGeometry, workdir) -> Path:
    """A canonical SURFACE as an STL file, for a reader that takes only STL (the engineer's gmsh, 17 Dec): the STL
    itself, or the triangles of a surface passed through under its own format (VTP) written as one, read and cleaned
    the way any surface upload is. Raises IngestError for a CAD canonical or a surface that cannot be read."""
    path = Path(canonical.path)
    if canonical.kind is not GeometryKind.surface:
        raise IngestError("internal: only a surface has an STL form")
    if path.suffix.lower() == ".stl":
        return path
    dest = Path(workdir) / f"{path.stem}.surface.stl"
    return _surface_to_stl(path, canonical.source_format, dest).path


def _surface_to_stl(src: Path, key: str, dest: Path) -> CanonicalGeometry:
    from meshpipeline.cad.ingest import limits
    from meshpipeline.cad.ingest.readers import read_surface
    from meshpipeline.cad.ingest.surface import SurfaceError, clean, stats, write_canonical_stl

    try:
        mesh = clean(read_surface(src, key))
    except (SurfaceError, limits.ReadLimitExceeded) as exc:
        raise IngestError(str(exc)) from exc
    if mesh.n_triangles > limits.MAX_TRIANGLES:
        raise IngestError(limits.too_many_triangles())
    regions = write_canonical_stl(mesh, dest)
    return CanonicalGeometry(path=dest, kind=GeometryKind.surface, source_format=key,
                             converted=True, regions=regions, notes=tuple(mesh.notes),
                             stats=stats(mesh))


def _canonical_stl(src: Path, workdir: Path, stem: str) -> CanonicalGeometry:
    """An STL every reader here can read is passed through untouched. Two kinds are not, and are
    rewritten: a BINARY file whose header starts with "solid" (SolidWorks writes these; the ASCII
    readers downstream take it for text and fail), and an ASCII file the line readers cannot
    follow (leading blanks, upper-case keywords)."""
    named_stl = src.suffix.lower() == ".stl"
    if _stl_reads_as_is(src):
        tidied = _tidied_stl(src, workdir / f"{stem}.canonical.stl" if named_stl
                             else workdir / f"{stem}.stl")
        if tidied is not None:
            _write_sidecar(tidied)
            return tidied
        path = src
        if not named_stl:
            path = workdir / f"{stem}.stl"       # an STL named as something else
            shutil.copy2(src, path)
        return CanonicalGeometry(path=path, kind=GeometryKind.surface, source_format="stl",
                                 converted=not named_stl, regions=_ascii_solid_names(path))
    dest = workdir / f"{stem}.canonical.stl" if named_stl else workdir / f"{stem}.stl"
    try:
        result = _surface_to_stl(src, "stl", dest)
    except IngestError:
        if not named_stl:
            raise
        # An .stl this reader cannot follow either goes on exactly as it always has: the
        # engines' own readers have the last word on it, and nothing is refused here that was
        # accepted before.
        return CanonicalGeometry(path=src, kind=GeometryKind.surface, source_format="stl",
                                 converted=False,
                                 notes=("the STL could not be checked before meshing",))
    result = CanonicalGeometry(path=result.path, kind=result.kind, source_format="stl",
                               converted=True, regions=result.regions,
                               notes=result.notes + ("the STL was rewritten so every reader "
                                                     "reads it the same way",),
                               stats=result.stats)
    _write_sidecar(result)
    return result


#: Above these an uploaded STL is passed on unchecked, as it always was: the safe cleanup reads
#: every triangle, and a file this large is better left to the engines than held in memory twice.
_TIDY_MAX_BINARY_TRIANGLES = 2_000_000
_TIDY_MAX_ASCII_BYTES = 200 * 1024 * 1024


def _tidied_stl(src: Path, dest: Path) -> CanonicalGeometry | None:
    """The uploaded STL after the safe cleanup (surface.tidy) - or None when the cleanup changes
    nothing, so a clean file stays the very bytes the user uploaded. An ASCII file keeps its
    solids under their own names; a binary one stays binary."""
    import struct

    from meshpipeline.cad.ingest.surface import (
        SurfaceError,
        read_stl,
        safe_solid_name,
        stats,
        tidy,
        write_ascii_solids,
        write_binary_stl,
    )

    size = src.stat().st_size
    with src.open("rb") as fh:
        head = fh.read(84)
    binary = len(head) == 84 and 84 + 50 * struct.unpack("<I", head[80:84])[0] == size
    if binary and (size - 84) // 50 > _TIDY_MAX_BINARY_TRIANGLES:
        return None
    if not binary and size > _TIDY_MAX_ASCII_BYTES:
        return None
    try:
        mesh, report = tidy(read_stl(src))
    except (SurfaceError, ValueError, MemoryError):
        return None
    if not report.changed:
        return None
    corners = mesh.corners()
    if binary:
        write_binary_stl(dest, corners)
        regions: tuple[str, ...] = ()
    else:
        solids: dict = {}
        for gi in sorted(set(mesh.group.tolist())):
            raw = mesh.names[gi] if 0 <= gi < len(mesh.names) else ""
            name = safe_solid_name(raw) or "surface"
            prev = solids.get(name)
            part = corners[mesh.group == gi]
            solids[name] = part if prev is None else np.vstack([prev, part])
        write_ascii_solids(dest, solids)
        regions = tuple(n for n in solids) if len(solids) > 1 else ()
    return CanonicalGeometry(path=dest, kind=GeometryKind.surface, source_format="stl",
                             converted=True, regions=regions,
                             notes=tuple(report.notes()), stats=stats(mesh))


def _ascii_solid_names(path: Path) -> tuple[str, ...]:
    """The distinct, meaningful solid names of an ASCII STL - () for binary or a single solid."""
    from meshpipeline.cad.regions import _meaningful

    names: dict[str, None] = {}          # insertion-ordered set: one lookup per solid line
    with path.open("rb") as fh:
        if fh.read(5) != b"solid":
            return ()
        fh.seek(0)
        for line in fh:
            if line.startswith(b"solid"):
                name = line[5:].decode("latin-1").strip()
                if name not in names and _meaningful(name):
                    names[name] = None
    return tuple(names) if len(names) > 1 else ()


def _stl_reads_as_is(path: Path) -> bool:
    import struct

    size = path.stat().st_size
    with path.open("rb") as fh:
        head = fh.read(4096)
    if size >= 84 and len(head) >= 84:
        n = struct.unpack("<I", head[80:84])[0]
        if n > 0 and 84 + 50 * n == size:
            return head[:5] != b"solid"
    # ASCII: the line readers want "solid" first and lower-case keywords
    return head[:5] == b"solid" and b"facet" in head and b"vertex" in head


def _write_sidecar(result: CanonicalGeometry, *, declared_unit: dict | None = None) -> None:
    record = asdict(result)
    record["path"] = result.path.name
    record["kind"] = result.kind.value
    record["declared_unit"] = declared_unit or {
        "resolved": False, "detail": "the uploaded STL does not record a unit"}
    Path(str(result.path) + SIDECAR_SUFFIX).write_text(json.dumps(record, indent=1, default=str))


def read_sidecar(path) -> dict | None:
    """What the canonical file at `path` was converted from, or None for an uploaded original."""
    side = Path(str(path) + SIDECAR_SUFFIX)
    if not side.is_file():
        return None
    try:
        return json.loads(side.read_text())
    except (OSError, ValueError):
        return None
