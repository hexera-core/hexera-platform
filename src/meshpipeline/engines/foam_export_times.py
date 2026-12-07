# Responsibility: foamToVTK's own output layout, and the two bounds any one of its exports runs under - a FINISHED export told from a truncated one, the newest finished time directory, and the time and the mesh size an export is allowed.
# Boundaries: it reads directory names, looks for one marker file, and states two numbers. It runs no export, reads no mesh and judges nothing.
# Collaborates with: engines/cfmesh_conjugate/foam_exec.py and engines/bodyfit/review_aids.py (which each run their OWN export under these bounds) and engines/review_surface.py and engines/cfmesh_conjugate/review_regions.py (which read what one left).
"""foamToVTK's own output layout, beside the engine bundles rather than inside one.

WHY IT IS A PEER. Every fact here is foamToVTK's: it writes `<case>_<n>/` for a time and closes
it with a `<case>_<n>.vtm` beside it, and it names the directory `<case>_<n>` rather than `<n>`.
That is true of any case foamToVTK is pointed at, whichever mesher filled it - which is the
ENGINE-NEUTRALITY criterion `tests/unit/architecture/test_engine_contract_layers.py` states for a
module that sits beside the bundles.

WHY IT WAS SPLIT OUT. `prefer_finished` lived in `engines/cfmesh_conjugate/foam_exec.py` and
`newest_time` lived in that bundle's `review_surface.py`. The surface builder moved out to
`engines/review_surface.py` so the body-fitted route could read it without reaching into another
bundle, and it still has to pick a time directory - so these came with it rather than leaving the
new peer importing a 1,200-line module that pulls in `settings.runtime`, `render.boundary_quality`
and the sandbox. The pair is also needed on BOTH sides of that split:
`cfmesh_conjugate/review_regions.review_volume` picks a time the same way.

A PREFERENCE AND NOT A PRECONDITION is the whole design of `prefer_finished`, and its own
docstring says what that cost to learn.

AND WHY THE TWO BOUNDS ARE HERE TOO, which is the second engine's doing. `engines/bodyfit` now
exports an interior of its own, and it needs the same two numbers: how long a foamToVTK may take,
and the mesh size above which a REFUSED mesh does not get one. What it does NOT need is the
cut-cell engine's exporter. That function is most of a rank-merging export - `processor_dirs`,
`_volume_from_ranks`, `export_workers`, a merge and the `.vtm` written after it - all of it there
because that engine "delivers the regions across N ranks with no reconstructParMesh"; its module
reaches into `cfmesh_conjugate.pinch` to find those ranks, so it could not move here without
bringing that bundle with it, and the body-fitted chain runs every stage serially and has no ranks
to merge. So the two engines keep their own exports and share the two numbers that bound one,
which is exactly the membership test the peer pin states: neither number is about which mesher
built the mesh.
"""
from __future__ import annotations

from pathlib import Path

#: foamToVTK writes "<case>_<n>.vtm" beside "<case>_<n>/" only once that time is fully written, so
#: a time directory WITHOUT its .vtm is an export that died partway. This is the general guard
#: behind NO_FIELD_TIME: whatever kills an export mid-write leaves this same signature, and a
#: reviewer has to be able to tell a finished export from a truncated one.
VTM_SUFFIX = ".vtm"

#: HOW LONG foamToVTK MAY TAKE TO WRITE A MESH OUT. It was 300 s, a fixed ceiling from when meshes
#: were small, and it is the same mistake `foam_exec.CHECK_TIMEOUT_S` records: foamToVTK walks
#: every cell and writes every one of them to disk, so its cost follows the cell count and not the
#: clock. Measured on the first real customer mesh (102,630,992 cells, 2026-10-28): the VTK
#: directories were created at 21:05:37 and the run gave up at 21:10:38 - 301 s - leaving
#: `VTK/fluid` and `VTK/solid` empty.
#:
#: THAT WAS NOT A LOST PICTURE, IT WAS A LOST RUN, on the route it happened on. On the cut-cell
#: route `review_surface.build_region_msh` converts this very export into the msh that
#: `mesh_paths.surface` names, and that artifact is required=True - so no export, no surface, no
#: review, and a mesh that took 1.75 hours to build could not reach `succeeded` because a picture
#: of it timed out. The body-fitted route builds the same required artifact out of the boundary
#: index instead, so there a timed-out export costs the INTERIOR and not the surface. The ceiling
#: is the same number either way, which is why it is stated once.
#:
#: A CEILING AND NOT A BUDGET. Both callers take `min(this, what is left of the run)`, because the
#: machine's own life is derived from the run's budget
#: (`adapters/mesh_execution/gce_vm.lifetime_seconds`) and an export allowed its own 7,200 s after
#: a chain that had already spent the budget is an export that finishes after the VM is deleted.
EXPORT_TIMEOUT_S = 7200.0

#: THE INTERIOR EXPORT IS SKIPPED ABOVE THIS, when the mesh was REFUSED. foamToVTK writes a second
#: copy of every cell, and on a mesh this size that copy is hundreds of gigabytes - measured on
#: 2026-10-29, where a 336,666,582-cell mesh whose own gate had ALREADY refused it (the coolant
#: came out in 5 pieces) was still being exported with 168 GB left on the disk, and the export had
#: to be killed by hand to stop it taking the box with it.
#:
#: A refused mesh gets no review, so the slices it would feed are slices nobody asks for.
#:
#: ...and ONLY above this size, because the always-export rule is deliberate and right at the
#: sizes it was written for: a 10M-cell refusal exports in seconds and a reviewer may yet be asked
#: about it, a 300M one cannot. Both engines that export an interior declare
#: `review_requires_the_interior`, so neither skips by size on the SUCCESS path at all; the
#: cut-cell route's `native.VOLUME_ALWAYS_ON_SUCCESS` is where that decision is written down.
#:
#: WHAT A SKIP COSTS DIFFERS BY ROUTE, and the difference is not this number's. On the cut-cell
#: route the review SURFACE is converted from the boundary .vtp tree this same export writes, so a
#: refusal over this size is delivered with no picture of itself at all - the honest cost of not
#: writing hundreds of gigabytes for a mesh its own gate has thrown away. On the body-fitted route
#: the surface comes from the boundary index beside the mesh, so a reader of a refusal over this
#: size still gets a picture of what was refused. Each route says which it is where it skips.
VOLUME_SKIP_ABOVE_CELLS = 40_000_000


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


__all__ = ["EXPORT_TIMEOUT_S", "VOLUME_SKIP_ABOVE_CELLS", "VTM_SUFFIX", "finished_export",
           "newest_time", "prefer_finished", "time_index"]
