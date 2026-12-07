# Responsibility: Tell a FINISHED foamToVTK export from a truncated one, and name the newest finished time directory.
# Boundaries: it reads directory names and looks for one marker file. It runs no export, reads no mesh and judges nothing.
# Collaborates with: engines/cfmesh_conjugate/foam_exec.py (which runs the export) and engines/review_surface.py and engines/cfmesh_conjugate/review_regions.py (which read what it left).
"""foamToVTK's own output layout, beside the engine bundles rather than inside one.

WHY IT IS A PEER. Every fact here is foamToVTK's: it writes `<case>_<n>/` for a time and closes
it with a `<case>_<n>.vtm` beside it, and it names the directory `<case>_<n>` rather than `<n>`.
That is true of any case foamToVTK is pointed at, whichever mesher filled it - which is the
ENGINE-NEUTRALITY criterion `tests/unit/architecture/test_engine_contract_layers.py` states for a
module that sits beside the bundles.

WHY IT WAS SPLIT OUT NOW. `prefer_finished` lived in `engines/cfmesh_conjugate/foam_exec.py` and
`newest_time` lived in that bundle's `review_surface.py`. The surface builder moved out to
`engines/review_surface.py` so the body-fitted route could read it without reaching into another
bundle, and it still has to pick a time directory - so these came with it rather than leaving the
new peer importing a 1,200-line module that pulls in `settings.runtime`, `render.boundary_quality`
and the sandbox. The pair is also needed on BOTH sides of that split:
`cfmesh_conjugate/review_regions.review_volume` picks a time the same way.

A PREFERENCE AND NOT A PRECONDITION is the whole design of `prefer_finished`, and its own
docstring says what that cost to learn.
"""
from __future__ import annotations

from pathlib import Path

#: foamToVTK writes "<case>_<n>.vtm" beside "<case>_<n>/" only once that time is fully written, so
#: a time directory WITHOUT its .vtm is an export that died partway. This is the general guard
#: behind NO_FIELD_TIME: whatever kills an export mid-write leaves this same signature, and a
#: reviewer has to be able to tell a finished export from a truncated one.
VTM_SUFFIX = ".vtm"


def finished_export(time_dir) -> bool:
    """True when foamToVTK finished writing this time directory - see VTM_SUFFIX."""
    d = Path(time_dir)
    return d.is_dir() and d.with_suffix(VTM_SUFFIX).is_file()


def prefer_finished(time_dirs: list) -> list:
    """The finished exports, or all of them when none is finished.

    A PREFERENCE AND NOT A PRECONDITION, deliberately. The .vtm's job is to break the tie between
    a complete export and a half-written one, which is the case that was actually delivered. Made
    a hard requirement it does the opposite of its purpose: a readable internal.vtu whose marker
    is missing for any reason at all would leave the review with no surface where today it has
    one. Falling back costs nothing, because the per-file read is already inside a try/except and
    a region that ends up with nothing now says so by name.
    """
    finished = [d for d in time_dirs if finished_export(d)]
    return finished or list(time_dirs)


def time_index(case_dir_name: str) -> int:
    """foamToVTK names a time directory "<case>_<n>", not "<n>".

    Measured: a run in runs/review wrote VTK/fluid/review_0/, so parsing the whole name as a
    number found no time directory at all and both builders returned empty on a mesh that was
    there. The index is sorted numerically so _10 lands after _9 rather than before it. Same
    reading as engines/surface_deliverable._time_index, which this had got wrong.
    """
    _, _, tail = case_dir_name.rpartition("_")
    try:
        return int(tail)
    except ValueError:
        return -1


def newest_time(region_dir: Path) -> Path | None:
    """The latest FINISHED time directory foamToVTK wrote for a region.

    Only one time describes the mesh as delivered. Globbing across the tree would collect every
    step it wrote, and since patches are named by file stem the same patch would be added twice
    under one region - a surface with the boundary laid on top of itself.

    FINISHED, because "the newest" on its own read a truncated export as the mesh. A live run
    delivered two fluid times: constant (the mesh, 70,361-byte inlet.vtp, complete) and 0 (the
    blank solver fields, 65,539 bytes, stopping mid-base64 with no closing tag). This picked the
    second, pv.read raised "Error parsing input file", the loop in build_region_msh logged it and
    moved on, and the review opened with patches: ['solid'] - no coolant at all - on a mesh whose
    fluid was there and correct. foam_exec.NO_FIELD_TIME stops that export being attempted;
    prefer_finished is what stops a half-written one being believed, whatever wrote it - and it
    prefers rather than requires, so a missing marker can never cost a surface that is readable.
    """
    times = prefer_finished([p for p in region_dir.iterdir() if p.is_dir()])
    if not times:
        return None
    return max(times, key=lambda d: (time_index(d.name), d.name))


__all__ = ["VTM_SUFFIX", "finished_export", "newest_time", "prefer_finished", "time_index"]
