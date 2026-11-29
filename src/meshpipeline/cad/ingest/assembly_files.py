# Responsibility: Turn several CAD files uploaded together into ONE assembly file (STEP), each file's parts placed by their own coordinates and named from the file's own product names, or else from the file's name.
# Owns: the choice of how to combine (the files' own STEP text, joined, when they agree on schema and unit; else OpenCASCADE's reading of each, written as one STEP in millimetres), and the refusal a user reads for a file that cannot join an assembly.
# Boundaries: no healing, no meshing, no moving: every part stays where its file puts it (a file is only converted to the assembly's millimetres, by the unit it states - a BREP, which states none, by the unit the other files agree on). The upload calls it once, in a process of its own under a time and memory limit, before the combined file is stored as the session's one source.
# Collaborates with: api/v1/upload.py (several files in one upload), cad/step_units.py (each file's declared length unit), cad/fea_assembly.py (the part names it reads back: generic product names are replaced by the file's name here).
"""SEVERAL FILES, ONE ASSEMBLY.

An engineer often has an assembly as one file per part (a flange, its bolts, a gasket), each drawn
in the assembly's own coordinates. Uploaded together they become one STEP of several bodies - the
same thing as an assembly exported as one file - and everything after the upload treats it so.

* ALL STEP, one schema family and one length unit: the files' own text is joined (entity numbers
  shifted so none collide): nothing is re-read or re-written, every product name and unit is the
  file's own. A body named only generically ("SOLID", "Part1", a number) takes the file's name,
  numbered when the file holds more than one such body - and so does the instance that places it,
  because what reports a file's regions and what names its bodies read different fields of it.
* ANYTHING ELSE (IGES, BREP, or STEP files in different units): each file is read by OpenCASCADE
  (which converts a STEP or IGES file's stated unit to millimetres) and the whole is written as one
  STEP in millimetres, each file's shape named after the file.
* A BREP STATES NO UNIT (its numbers are raw): it is drawn in the unit the other files state, when
  they agree on one, and converted by it, so every part keeps its size against the others. If NO
  file states a unit, the numbers are kept as they are and the unit is left for the user to confirm
  (`unit_known` False), as for any single BREP. If the files that state one disagree, the size of
  the BREP against them is unknown: it is refused in words.
* A STEP OR IGES FILE whose unit we cannot name (several units, an unusual one) is still converted to
  millimetres by OpenCASCADE, so it is never scaled again; the joined file's unit is then left for
  the user to confirm, as that file's would be on its own.
* THE TEXT is scanned once, left to right: quoted strings and comments are skipped as wholes (an
  unclosed one runs to the end of the file), so a DATA; or ENDSEC; inside a product name is never
  taken for a section boundary, and no input makes the scan slower than linear.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

#: The most files one assembly upload takes.
MAX_FILES = 64
#: What each file may be: an exact CAD solid.
STEP_SUFFIXES = (".step", ".stp")
CAD_SUFFIXES = (*STEP_SUFFIXES, ".iges", ".igs", ".brep", ".brp")

NOT_CAD = ("Several files are joined into one assembly only when each is a CAD solid (STEP, IGES or BREP): "
           "{name} is not. Upload it on its own, or export the whole assembly as one STEP file.")
#: ...AND WHEN THE OTHER FILE IS A MODEL RATHER THAN A PART, which is a different thing to say.
#: An ECXML is a thermal model - parts, materials, powers, fans - and joining it into an assembly
#: is not what anyone wants done with it; neither is being told it "is not a CAD solid", which
#: reads as a complaint about the file. The first real customer's input is exactly this pair: a
#: STEP of the cold plate and a chip.ecxml beside it (Corintis, 2026-10-29).
#:
#: It says what to do today. Carrying the two together - the STEP meshed, the ECXML's powers and
#: materials filling in the solver case's blanks - is the feature this refusal is standing in for,
#: and promising it here would be a promise the upload route cannot keep.
NOT_CAD_MODEL = (
    "{name} is a thermal model (its parts, their materials and powers), not a part to join into "
    "an assembly - so the two cannot be uploaded together yet. Upload the CAD on its own to mesh "
    "the geometry, or the model on its own to mesh what it describes. Which one you want decides "
    "which: the CAD gives you the plate's own faces, the model gives you every part in it.")
TOO_MANY = ("An assembly upload takes at most {n} files. Export the assembly as one STEP file and upload that.")

_SCHEMA = re.compile(rb"FILE_SCHEMA\s*\(\s*\(\s*'([^']*)'", re.IGNORECASE)
#: A quoted string ('' inside it) or a comment, each taken whole - an unclosed one runs to the end, so
#: the scan never restarts inside it (linear on any input).
_SKIP = rb"'[^']*(?:''[^']*)*(?:'|\Z)|/\*.*?(?:\*/|\Z)"
#: ...or an entity reference: only the last is renumbered.
_TOKEN = re.compile(_SKIP + rb"|#(\d+)", re.DOTALL)
#: ...or a section keyword outside strings and comments.
_SECTION = re.compile(_SKIP + rb"|(?<![A-Za-z0-9_])(DATA|ENDSEC)\s*;", re.DOTALL | re.IGNORECASE)
#: A STEP field as written: a quoted string, or `$` / `*` for one the file leaves unset. The cold
#: plate writes `$` for PRODUCT_DEFINITION_FORMATION's second field, so a pattern that demanded a
#: quoted string there reached none of its six parts.
_FIELD = rb"(?:'(?:[^']|'')*'|\$|\*)"
#: A BODY'S OWN NAME: the entity number the text assigns it (where it does), then its id and name.
_PRODUCT = re.compile(rb"(?:#(\d+)\s*=\s*)?(?<![A-Za-z0-9_])PRODUCT\s*\(\s*("
                      + _FIELD + rb")\s*,\s*(" + _FIELD + rb")")
#: ...AND THE TWO HOPS from the definition an instance refers to down to that PRODUCT, each step
#: naming the next by reference: PRODUCT_DEFINITION -> PRODUCT_DEFINITION_FORMATION -> PRODUCT.
_DEFINITION = re.compile(rb"#(\d+)\s*=\s*PRODUCT_DEFINITION(?:_WITH_ASSOCIATED_DOCUMENTS)?\s*\(\s*"
                         + _FIELD + rb"\s*,\s*" + _FIELD + rb"\s*,\s*#(\d+)")
_FORMATION = re.compile(rb"#(\d+)\s*=\s*PRODUCT_DEFINITION_FORMATION(?:_WITH_SPECIFIED_SOURCE)?\s*\(\s*"
                        + _FIELD + rb"\s*,\s*" + _FIELD + rb"\s*,\s*#(\d+)")
#: ...AND THE INSTANCE that places a body: (id, name, description, the parent's definition, the
#: body's own). The fifth is the body - the occurrence relates a parent to the child it places.
_INSTANCE = re.compile(rb"(?<![A-Za-z0-9_])NEXT_ASSEMBLY_USAGE_OCCURRENCE\s*\(\s*(" + _FIELD
                       + rb")\s*,\s*(" + _FIELD + rb")\s*,\s*(" + _FIELD + rb")\s*,\s*#\d+\s*,\s*#(\d+)")


class AssemblyFilesError(ValueError):
    """Files that cannot be joined into one assembly; the message is a plain sentence for the user."""


@dataclass(frozen=True)
class Member:
    path: Path
    name: str          # the name the part takes when its file names it only generically


def _schema_family(text: bytes) -> str:
    m = _SCHEMA.search(text)
    if not m:
        return ""
    return m.group(1).decode("latin-1").split("{")[0].strip().upper()


def _unit(path: Path) -> tuple:
    from meshpipeline.cad.step_units import declared_lengths

    found = declared_lengths(path)
    return tuple(sorted(round(d.metres, 12) for d in found if d.metres is not None))


def can_join_as_text(members: list[Member]) -> bool:
    """Whether the files' own STEP text can simply be joined: all STEP, one schema family, one length
    unit declared by every file."""
    if not all(m.path.suffix.lower() in STEP_SUFFIXES for m in members):
        return False
    schemas = {_schema_family(m.path.read_bytes()[:20000]) for m in members}
    units = {_unit(m.path) for m in members}
    return len(schemas) == 1 and "" not in schemas and len(units) == 1 and all(len(u) == 1 for u in units)


def _sections(text: bytes) -> tuple[bytes, bytes]:
    """(the header, up to and including DATA;), (the data section's body): the keywords found
    outside quoted strings and comments."""
    data_end = None
    for m in _SECTION.finditer(text):
        word = (m.group(1) or b"").upper()
        if data_end is None and word == b"DATA":
            data_end = m.end()
        elif data_end is not None and word == b"ENDSEC":
            return text[:data_end], text[data_end:m.start()]
    if data_end is None:
        raise AssemblyFilesError("A STEP file in the upload has no DATA section.")
    raise AssemblyFilesError("A STEP file in the upload has no end to its DATA section.")


def _renumbered(body: bytes, offset: int) -> tuple[bytes, int]:
    """The data section with every entity number shifted by `offset`, and the largest number in it."""
    top = 0

    def shift(m: re.Match) -> bytes:
        nonlocal top
        if m.group(1) is None:
            return m.group(0)
        v = int(m.group(1))
        top = max(top, v)
        return b"#" + str(v + offset).encode()

    return _TOKEN.sub(shift, body), top


def _field(raw: bytes) -> str:
    """A STEP field as the file means it: a quoted string's own text, or "" for one left unset."""
    said = raw.decode("latin-1", "replace")
    return said[1:-1].replace("''", "'") if said.startswith("'") else ""


def _renamed(m: re.Match, said: str, *fields: int) -> bytes:
    """`m`'s own text with each of `fields` (whole STEP fields, adjacent and in order) set to `said`."""
    quoted = b"'" + said.replace("'", "''").encode("latin-1", "replace") + b"'"
    start, whole = m.start(0), m.group(0)
    return (whole[:m.start(fields[0]) - start] + b",".join(quoted for _ in fields)
            + whole[m.end(fields[-1]) - start:])


def _named(body: bytes, name: str) -> bytes:
    """Every body the file names only generically, named after the file instead: `name` when it holds
    one such body, else `name` numbered per body - the rule join_occ already applies to the shapes
    it reads.

    THE INSTANCE AS WELL AS THE PRODUCT, because the two reads look at different fields of the same
    body: cad/regions.py reads the instance (the occurrence), fea_assembly.read_body_names prefers
    the product. Naming only the product left the real pair - ColdPlateAssembly_CLEAN.step and
    chip.step, 25 bodies between them - reporting 16 regions: the chip's 19 instances kept the ids
    its exporter wrote, "1" to "19", and regions.py drops a name under 2 characters, so nine bodies
    had no region at all. Measured 2026-11-29; those same two files now read 25.
    """
    from meshpipeline.cad.fea_assembly import readable_body_name

    formation_of = {int(m.group(1)): int(m.group(2)) for m in _DEFINITION.finditer(body)}
    product_of_formation = {int(m.group(1)): int(m.group(2)) for m in _FORMATION.finditer(body)}
    own = {int(m.group(1)): readable_body_name(_field(m.group(3)))
           for m in _PRODUCT.finditer(body) if m.group(1)}

    def product_of(definition: int) -> int | None:
        """The PRODUCT a definition is of, or None where the file's own text does not reach one."""
        return product_of_formation.get(formation_of.get(definition, 0))

    # THE BODIES ARE THE PLACED PRODUCTS. A product no instance places is the file's own assembly
    # container (OpenCASCADE writes one when it writes a compound), which is no body: it takes the
    # file's name whole rather than a number, so a file holding one body still reads as just the
    # file's name - what the joined-text test asserts for a flange and a bolt.
    placed: list[int] = []
    for m in _INSTANCE.finditer(body):
        p = product_of(int(m.group(4)))
        if p is not None and p not in placed:
            placed.append(p)
    anonymous = [p for p in placed if not own.get(p)]
    assigned = {p: (f"{name} {k + 1}" if len(anonymous) > 1 else name)
                for k, p in enumerate(anonymous)}

    def rename_product(m: re.Match) -> bytes:
        if readable_body_name(_field(m.group(3))):
            return m.group(0)
        return _renamed(m, assigned.get(int(m.group(1)) if m.group(1) else 0, name), 2, 3)

    def rename_instance(m: re.Match) -> bytes:
        # ALL THREE FIELDS, and only where NONE of them reads as a name. OpenCASCADE named the
        # component from the description when all three were set and from the id when the other two
        # were empty (both measured on the joined pair), so which one it reads is not a field to
        # pick - and a description someone typed is a name this must not write over.
        if any(readable_body_name(_field(m.group(k))) for k in (1, 2, 3)):
            return m.group(0)
        p = product_of(int(m.group(4)))
        if p is None:
            return m.group(0)
        return _renamed(m, own.get(p) or assigned.get(p) or name, 1, 2, 3)

    return _INSTANCE.sub(rename_instance, _PRODUCT.sub(rename_product, body))


def join_text(members: list[Member], dest: Path) -> None:
    """The STEP files' own text, joined into one (see the module text)."""
    out: list[bytes] = []
    offset = 0
    head = None
    for m in members:
        text = m.path.read_bytes()
        h, body = _sections(text)
        if head is None:
            head = re.sub(rb"FILE_NAME\s*\(\s*'(?:[^']|'')*'", b"FILE_NAME('assembly.step'", h, count=1)
        shifted, top = _renumbered(body, offset)
        out.append(_named(shifted, m.name))
        offset += top
    assert head is not None
    dest.write_bytes(head + b"\n" + b"\n".join(part.strip(b"\r\n") for part in out)
                     + b"\nENDSEC;\nEND-ISO-10303-21;\n")


def _read(path: Path):
    suffix = path.suffix.lower()
    if suffix in (".brep", ".brp"):
        from meshpipeline.cad.ingest.cad import read_brep

        return read_brep(path)
    from meshpipeline.cad.scout import read_cad

    return read_cad(path)


#: Said when a file states no unit and the files that do disagree.
UNIT_UNKNOWN = ("{name} does not state its unit, and the other files use different units, so its size against "
                "them is unknown. Export it as STEP (which records its unit) and upload the files again.")


def _stated_metres(path: Path) -> float | None:
    """The length unit a STEP or IGES file states (metres per unit), or None (a BREP, or none read)."""
    if path.suffix.lower() not in (*STEP_SUFFIXES, ".iges", ".igs"):
        return None
    try:
        from meshpipeline.cad.unit_evidence import read_declared_unit
        from meshpipeline.contracts.geometry_units import scale_to_metres

        ev = read_declared_unit(path)
        return float(scale_to_metres(ev.unit)) if ev.resolved and ev.unit is not None else None
    except Exception:  # noqa: BLE001 - an unreadable unit is no unit stated
        return None


def _raw(m: Member) -> bool:
    """A file whose numbers OpenCASCADE reads as they are (a BREP): no unit to convert by."""
    return m.path.suffix.lower() in (".brep", ".brp")


def unit_plan(members: list[Member]) -> tuple[dict[int, float], bool]:
    """How each BREP is converted (member index -> factor to millimetres on its raw numbers), and
    whether the joined file's unit is known (see the module text)."""
    stated = [None if _raw(m) else _stated_metres(m.path) for m in members]
    raw = [k for k, m in enumerate(members) if _raw(m)]
    unnamed = any(v is None for k, v in enumerate(stated) if k not in raw)   # converted, unit not named
    known = {round(v, 12) for v in stated if v is not None}
    if not raw:
        return {}, not unnamed
    if not known:
        return {}, False
    if len(known) > 1:
        raise AssemblyFilesError(UNIT_UNKNOWN.format(name=members[raw[0]].path.name))
    to_mm = next(iter(known)) / 1e-3
    return dict.fromkeys(raw, to_mm), not unnamed


def _scaled(shape, factor: float):
    if abs(factor - 1.0) < 1e-12:
        return shape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Pnt, gp_Trsf

    t = gp_Trsf()
    t.SetScale(gp_Pnt(0.0, 0.0, 0.0), float(factor))     # about the origin: a unit change, never a move
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def join_occ(members: list[Member], dest: Path, scale: dict[int, float] | None = None) -> None:
    """Each file read by OpenCASCADE, all written as one STEP in millimetres, each file's shape named
    after the file. `scale`: member index -> factor on the raw numbers of a file that states no unit."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.STEPControl import STEPControl_AsIs
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    doc = TDocStd_Document(TCollection_ExtendedString("assembly"))
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    from meshpipeline.cad.fea_assembly import match_body_names, read_body_names, solids

    for k_m, m in enumerate(members):
        shape = _read(m.path)
        if shape.IsNull():
            raise AssemblyFilesError(f"{m.path.name} holds no shape to join.")
        shape = _scaled(shape, (scale or {}).get(k_m, 1.0))
        # EACH BODY UNDER ITS OWN NAME: the file's product names where it gives them, else the file's
        bodies = solids(shape)
        said: list[str] = []
        if m.path.suffix.lower() in STEP_SUFFIXES and bodies:
            try:
                said = match_body_names(read_body_names(m.path), bodies)
            except Exception:  # noqa: BLE001 - a courtesy: the file's name still names it
                said = []
        if len(bodies) <= 1:
            pieces = [(shape, (said[0] if said else "") or m.name)]
        else:
            pieces = [(b, (said[k] if k < len(said) else "") or f"{m.name} {k + 1}") for k, b in enumerate(bodies)]
        for piece, name in pieces:
            label = tool.AddShape(piece, False)
            TDataStd_Name.Set_s(label, TCollection_ExtendedString(name))
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    writer = STEPCAFControl_Writer()
    writer.SetNameMode(True)
    # SPLIT, because the pin has to go between them: this used to be one `or`, and the header
    # OpenCASCADE fills during `Transfer` carries the wall clock (ecxml_build.STEP_TIME_STAMP).
    if not writer.Transfer(doc, STEPControl_AsIs):
        raise AssemblyFilesError("The files could not be written as one assembly.")
    from meshpipeline.cad.ingest.ecxml_build import _pin_step_time_stamp

    _pin_step_time_stamp(writer.ChangeWriter().Model())
    if writer.Write(str(dest)) != IFSelect_RetDone:
        raise AssemblyFilesError("The files could not be written as one assembly.")


#: THE GUARD on the join, which reads whole CAD models (and scans whole STEP texts): it runs in a
#: process of its own (the API's never holds them), stopped past these.
JOIN_TIMEOUT_S = 300
JOIN_MEMORY_MB = 4096
#: ...SIZED TO THE FILES: every megabyte joined adds this much time, up to the ceiling - under the
#: API request's own 900 s, so the user is told why instead of the request being cut off. A few small
#: files keep JOIN_TIMEOUT_S; a big assembly is not refused on the small one's clock.
JOIN_S_PER_MB = 4.0
JOIN_TIMEOUT_CEILING_S = 840


def join_timeout_s(members: list) -> float:
    """How long the join of these files may take: JOIN_TIMEOUT_S, plus JOIN_S_PER_MB for each
    megabyte, under JOIN_TIMEOUT_CEILING_S."""
    total = 0
    for m in members:
        try:
            total += Path(m.path).stat().st_size
        except OSError:
            continue
    return min(float(JOIN_TIMEOUT_CEILING_S), JOIN_TIMEOUT_S + JOIN_S_PER_MB * total / 1e6)
TOO_HEAVY = ("The files could not be joined into one assembly here ({why}). Export the assembly as one "
             "STEP file and upload that.")


def _combine(members: list[Member], dest: Path) -> dict:
    """The join itself, in this process: the files' own text when they can, else OpenCASCADE."""
    if can_join_as_text(members):
        join_text(members, dest)
        return {"files": len(members), "method": "text", "unit_known": True}
    scale, known = unit_plan(members)
    join_occ(members, dest, scale)
    return {"files": len(members), "method": "occ", "unit_known": known}


def combine_guarded(members: list[Member], dest: Path, *, timeout_s: float = JOIN_TIMEOUT_S,
                    memory_mb: int = JOIN_MEMORY_MB) -> dict:
    """The join in a process of its own, killed past `timeout_s` or `memory_mb`: a hard model (or a
    hostile text) costs that process, never the caller's."""
    import json
    import subprocess
    import sys

    from meshpipeline.sandbox.safe_exec import run_guarded

    spec = json.dumps({"dest": str(dest), "memory_mb": int(memory_mb),
                       "members": [{"path": str(m.path), "name": m.name} for m in members]})
    try:
        proc = run_guarded([sys.executable, "-m", "meshpipeline.cad.ingest.assembly_files", spec],
                           timeout=timeout_s, capture_output=True, text=True)
    except subprocess.TimeoutExpired as exc:
        raise AssemblyFilesError(TOO_HEAVY.format(why=f"it took over {int(timeout_s)} s")) from exc
    if proc.returncode != 0 or not dest.exists():
        said = (proc.stderr or "").strip().splitlines()
        last = said[-1] if said else ""
        if last.startswith("AssemblyFilesError: "):
            raise AssemblyFilesError(last.split(": ", 1)[1])
        why = "it needed more memory than allowed" if "MemoryError" in last or proc.returncode < 0 else \
            "the CAD kernel could not read them"
        raise AssemblyFilesError(TOO_HEAVY.format(why=why))
    lines = (proc.stdout or "").strip().splitlines()
    try:
        return dict(json.loads(lines[-1]))
    except (IndexError, ValueError):
        return {"files": len(members), "method": "occ", "unit_known": False}


def _main(argv: list[str]) -> int:
    """The guarded join's own process: the spec is JSON (dest, memory_mb, members); prints how."""
    import json
    import resource
    import sys

    spec = json.loads(argv[0])
    cap = int(spec.get("memory_mb") or JOIN_MEMORY_MB) * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    try:
        how = _combine([Member(Path(m["path"]), str(m["name"])) for m in spec["members"]], Path(spec["dest"]))
    except AssemblyFilesError as exc:
        print(f"AssemblyFilesError: {exc}", file=sys.stderr)
        return 3
    print(json.dumps(how))
    return 0


def combine(members: list[Member], dest: Path | str, *, guarded: bool = True) -> dict:
    """Join `members` into the STEP file `dest`; returns how ({"files", "method", "unit_known"}).
    `guarded`: the join in its own process under a time and memory limit (the upload's way)."""
    dest = Path(dest)
    if len(members) > MAX_FILES:
        raise AssemblyFilesError(TOO_MANY.format(n=MAX_FILES))
    for m in members:
        if m.path.suffix.lower() not in CAD_SUFFIXES:
            raise AssemblyFilesError(NOT_CAD.format(name=m.name))
    if not guarded:
        return _combine(members, dest)
    return combine_guarded(members, dest, timeout_s=join_timeout_s(members))


__all__ = ["CAD_SUFFIXES", "JOIN_MEMORY_MB", "JOIN_S_PER_MB", "JOIN_TIMEOUT_CEILING_S", "JOIN_TIMEOUT_S", "MAX_FILES", "NOT_CAD", "NOT_CAD_MODEL", "TOO_HEAVY", "TOO_MANY",
           "UNIT_UNKNOWN", "AssemblyFilesError", "Member", "can_join_as_text", "combine", "combine_guarded", "join_timeout_s",
           "join_occ", "join_text", "unit_plan"]


if __name__ == "__main__":
    import sys as _sys

    _sys.exit(_main(_sys.argv[1:]))
