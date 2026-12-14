# Responsibility: Build what a body-fitted review opens, on the machine that still has the mesh.
# Owns: this route's region set for the review surface, its own interior export, the path that export leaves, and what the report records about both.
# Boundaries: it converts and records. It judges no mesh (gates.py), measures none (measure.py) and renders no frame.
"""The two things a body-fitted review opens: the delivered boundary, and the coolant's cells.

WHY THE SURFACE EXISTS AT ALL, and it is not a nicety. `_shared._RENDER_ARTIFACTS` declares
`mesh_paths.surface` `required=True`, and `engines/manifest._published_surface` publishes
`mesh.msh` or states its absence - so a run that writes no mesh.msh is refused EVIDENCE_MISSING at
the review before any renderer starts, after the hours the mesh cost. Nothing in this package
wrote one. The cut-cell route learned the identical lesson expensively on job 57b613d7:
283,410,955 cells, every gating criterion passed, and the reviewer refused for "required artifact
'mesh_paths.surface' does not exist".

WHAT THE SURFACE IS BUILT FROM, and this is the half that matters at plate size. The boundary
index is already written beside the delivered mesh - `runner._run_bodyfit_local` calls
`boundary_index.write_index` once per region, after the mappedWall retype so the stamp matches the
`boundary` file on disk - and `engines/review_surface` reads exactly that. The file it writes is
sized by the triangle budget rather than by the mesh (about 125 MB at 1 M delivered faces and 1.4%
SMALLER at 16 M, measured under `review_surface.REVIEW_MAX_TRIANGLES`), which is what makes a
61.5 M-cell delivery reviewable at all.

AND IT IS NOT BUILT FROM THE STAGED CAD, which is the trap next door.
`snappy_multiregion/multiregion_runner.py` builds its review msh out of
`constant/triSurface/<region>.stl` - the surfaces the mesher was GIVEN. Here that would be the one
picture a reviewer must not be shown. The whole claim of this route is that the delivered wall
sits ON the CAD, so drawing the CAD and labelling it the delivered boundary makes a body-fitted
mesh and a staircased one identical - and telling those two apart is the entire reason
`finalize.quality_of` publishes a wall position at all.

THE SURFACE IS BUILT FIRST, AND THAT IS THE OPPOSITE ORDER TO THE CUT-CELL ROUTE'S, now that this
one exports an interior too. There it has to come second, because its surface is converted from
the .vtp tree the export writes - "the surface needs the same export too" (native.py) - so an
export that does not happen takes the required artifact with it. Here the two are independent: the
surface comes from the index and the interior from `foamToVTK`. `review_surface.build_region_msh`
prefers a .vtp tree over the index when BOTH are on disk ("THE EXPORT STILL WINS WHEN IT IS
THERE"), so building the surface first is also what keeps the delivered boundary, rather than
foamToVTK's copy of it, the thing the review opens on a first run. The REQUIRED artifact therefore
goes first and cannot be lost to the optional one running out of budget, which is the whole
benefit of their being independent and is worth spending the two lines of ordering on.

WHY THE INTERIOR IS EXPORTED ON EVERY SUCCESSFUL RUN AT ANY SIZE. `spec.review_requires_the_
interior` is True, and it is true for a measured reason: outside the channel a snapped mesh and a
staircased one deliver identical patch areas, identical cell counts and identical checkMesh
numbers, so the only place they differ is inside. `render_adapter.expand_region_targets` offers a
region when a volume resolved or a cut frame came home that a cell is countable in, and
`base.expected_target_obligations` never waives the region obligation for an engine that declares
the interior - so a run with no interior is a run that cannot reach a verdict about the one thing
this route adds. Switching the export off by size would make every large body-fitted mesh an
inconclusive review by construction. What is bounded instead is TIME (what is left of the run's
budget, from which the machine's own life is derived) and DISK (the unread regions' copies are
given back as soon as they are written).

A REFUSED MESH OVER `VOLUME_SKIP_ABOVE_CELLS` IS THE ONE CASE THAT DOES NOT EXPORT: a refused mesh
gets no review, so the slices it would feed are slices nobody asks for, and a 336,666,582-cell
export had to be killed by hand once to stop it taking its box with it. The SURFACE is still built
on that path here, which is the part that differs from the cut-cell route - it comes from the
index, not from the export - so a reader of a refusal over this size still gets a picture of what
was refused.

WHY THE EXPORT IS THIS PACKAGE'S OWN AND NOT THE CUT-CELL ENGINE'S, and it is no longer a refusal
to borrow. `cfmesh_conjugate/foam_exec.export_volume_vtk` is most of a rank-merging export:
`processor_dirs`, `_volume_from_ranks`, `export_workers`, `RANK_VTK_DIRNAME`,
`RANK_EXPORT_PEAK_BYTES`, a merge and a `.vtm` written afterwards, all of it there because THAT
engine "delivers the regions across N ranks with no reconstructParMesh" (its own words).

THIS CHAIN IS NOT SERIAL ANY MORE, so the reason that used to be written here is dead.
`native.stages` ends in `_parallelise`, which inserts `decomposePar` and `redistributePar` and
puts `snappyHexMesh`, every `refineMesh`/`topoSet` and `splitMeshRegions -cellZonesOnly` under
mpirun, then merges ONE REGION PER STAGE. What still makes the serial command below the whole of
what this route needs is not the absence of ranks but the ORDER: this module runs after the
merges, `runner` proves every merged region against `native.REQUIRED_POLYMESH` and only then
deletes the `processor*` copy, so by the time anything here opens a mesh there is exactly one
`constant/<region>/polyMesh` and no processor directories at all. `spec.py` depends on the same
fact from the other end: the deliverable's `must_contain` is a TWO-STAR pattern that is only safe
because this bundle declares no `processor*` member, so a bodyfit bundle is always a merged one.

AND THE DECOMPOSED-REVIEW MACHINERY IS NOT THE OTHER ENGINE'S TO BORROW. It is shared product
code this package may already import, and partly already does:
`engines/determinism.CONJUGATE_MERGE_REGIONS`, `render/boundary_index.index_is_decomposed` and
`write_index_decomposed`, `render/boundary_quality`, and `engines/polymesh_surface.processor_dirs`
/ `decomposed_region_boundary` / `decomposed_rank_spans` - `viewer.py` here already imports from
`polymesh_surface` and `native.py` from `determinism`. Only the publisher,
`cfmesh_conjugate/conjugate._publish_decomposed_boundaries`, is engine-private; and
`export_volume_vtk` itself still reaches into `cfmesh_conjugate.pinch`, so that ONE function could
not become a shared peer without taking that bundle with it.

THE BLOCKER IS `measure.py`, AND IT IS NOT THE FILE FORMAT. Its header says "Everything here reads
ASCII polyMesh with numpy and nothing else", and that is the smaller half of it: `read_points`,
`read_faces` and `read_boundary` each `read_text()` ONE polyMesh directory, and the string
`processor` does not occur anywhere in the module. There is no union across ranks and no rank-span
arithmetic, so on a decomposed delivery every number this route gates on - cells across the
passage, the wall position, the interface conformality - would describe ONE rank's partition and
nothing would say so. The format is not what stands in the way: `dicts.case_skeleton` writes
`writeFormat ascii` and the parallel utilities obey `system/controlDict` (measured in
`boundary_index._foam_format`, on a case whose controlDict said binary and whose processor
directories therefore were), so this chain's own processor directories would be ascii. NOBODY HAS
PUT THEM THROUGH THESE READERS and nobody has measured what a decomposed bodyfit review costs.
What IS shared already is the pair of numbers that bound any foamToVTK export, and those are
`engines/foam_export_times.py`, the peer that already names that tool's output layout.

THE CUTS ARE STILL EMPTY, and that is a stated absence rather than an oversight. The frames the
cut-cell route draws on the mesher (`native._render_cuts`) are how a 10.4 GB interior is reviewed
without travelling, and nothing here draws one yet - so at plate size the interior exported above
is the artifact, and `return_scope` is what decides whether it comes home.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

#: What the log lines call this pass, so an operator reading a body-fitted run's log does not have
#: to know whose builder ran.
WHO = "bodyfit review"

#: The phase the SURFACE pass is watched under (`engines/dispatch.PHASE_LOG` writes `<phase>.log`
#: in the workspace). THE SAME STRING the cut-cell route uses for the same pass, deliberately: the
#: name is what an operator and the liveness watch read, the two engines never share a workspace,
#: and declaring it here rather than importing `cfmesh_conjugate.native.SURFACE_PHASE` keeps a
#: 2,500 line module out of the import graph for one word.
SURFACE_PHASE = "review_surface"

#: The region whose cells the review actually opens, named and never globbed. The merged root
#: export `VTK/<case>_<n>/internal.vtu` is the whole block as one body, which is the very thing a
#: review of a split has to be able to tell a real split apart from - and with both on disk a glob
#: returns the coolant's only by alphabetical luck. Every OTHER region's copy is a second copy of
#: every cell that nothing reads, and is given back below.
READ_VOLUME_REGION = "fluid"

#: Where foamToVTK puts a region's cells, and the log the export's own output goes to. The log name
#: follows this package's `log.<stage>` convention so it sits beside the chain's own logs, and it
#: is the only record of why an export that landed nothing landed nothing.
_INTERNAL = "internal.vtu"
VOLUME_LOG = "log.foamToVTK"

#: The serial export, and every flag on it is load-bearing:
#:
#:   -constant     the MESH time. `-noZero` on top excludes the blank field time the solver case
#:                 carries, which is what killed a cut-cell export outright: foamToVTK exits 1 on
#:                 <<HEXERA_FILL_THIS_IN>> values and leaves a time directory with no .vtm beside
#:                 it (foam_exec.NO_FIELD_TIME has the four-row measurement).
#:   -noFaceZones  this chain tags cell zones to split on and the zones are not evidence.
#:   -region       THE COOLANT AND NOTHING ELSE. This used to be `-allRegions`, on the written
#:                 grounds that "the serial command takes no -region, so -allRegions is how a
#:                 per-region tree is got at all". THAT IS NOT TRUE OF THE DEPLOYED IMAGE and was
#:                 checked rather than argued: `foamToVTK -help` in mesh@sha256:bd444ec2fa19 - the
#:                 digest the Cloud Run job points at - prints "-region <name>  Use specified mesh
#:                 region. Eg, -region gas" beside "-allRegions". Probed on a two-region case built
#:                 and split inside that image with this exact argv, `-allRegions` wrote
#:                 `VTK/case_0/internal.vtu` and `-region fluid` wrote
#:                 `VTK/fluid/case_0/internal.vtu` - which is the path `review_volume` already
#:                 reads (`ws / "VTK" / region`), so nothing downstream changes. `splitMeshRegions`
#:                 writes `system/<region>/` itself, so the region's own fvSchemes lookup resolves.
#:
#:                 WHAT IT IS WORTH, measured on the delivered 69,313,632-cell run's own logs:
#:                 `log.foamToVTK` line 47 says `End: 681.11 s`, and the solid is 49-51% of the
#:                 mesh by four independent bases from those same logs - cells 34,060,243/69,313,632
#:                 = 49.14%, faces 109,994,885/220,199,567 = 49.95%, points 41,883,964/81,709,812 =
#:                 51.26%, and bytes 2,696,249,210/5,261,094,696 = 51.25%. So ~335-349 s of that
#:                 export built a file `_drop_unread_volumes` then deleted.
#:
#:                 AND IT LOWERS THE PEAK, which deleting afterwards explicitly could not do
#:                 (`_drop_unread_volumes`: "WHAT IT DOES NOT DO is lower the PEAK: the files exist
#:                 while foamToVTK is writing them"). The 2.70 GB solid copy is now never written.
#:                 `_drop_unread_volumes` stays and is kept honest by a test: a delivery with a
#:                 third region still has only the coolant's copy on the disk.
#:
#:                 WITHOUT A REGION FLAG AT ALL the serial command reads the UNSPLIT root mesh that
#:                 `splitMeshRegions -overwrite` leaves behind - the merged block, the one thing a
#:                 review of a split must not be handed. That part of the old note was right and is
#:                 why this is `-region <name>` and not nothing.
VOLUME_ARGV = ("foamToVTK", "-constant", "-noZero", "-noFaceZones", "-region", READ_VOLUME_REGION)

#: Said when no OpenFOAM environment was named. The export is the one thing in this module that
#: needs a tool on PATH, and a run reaches here with `bashrc` from `_run_bodyfit_local`; every
#: caller OUTSIDE the pipeline (the tests, a reader of a finished workspace) has no environment to
#: give and must not be handed a bash syntax error dressed up as a failed export.
NO_BASHRC_WHY = (
    "no OpenFOAM environment was named, so the interior export was not attempted: foamToVTK is "
    "only on PATH once an etc/bashrc has been sourced (native.BASHRC is the one the chain uses), "
    "and this call was made without one")

#: Why there are no cut FRAMES, carried in the report rather than left as a bare empty list,
#: because `finalize` publishes this key straight into the manifest and an absence with no reason
#: beside it reads as a renderer that failed.
NO_CUTS_WHY = (
    "no cut was drawn on the mesher, so the interior exported above is the artifact a region is "
    "inspected through. The frames are not published with empty windows either: "
    "manifest._published_cuts drops a frame whose picture is not on disk, and "
    "render_adapter.expand_region_targets offers a region for a volume that resolved or a frame a "
    "cell is countable in")


#: Bytes one exported interior cell takes in an `internal.vtu`, MEASURED and not guessed: job
#: 0ff6f9e5's fluid interior was 10,366,611,525 B over 91,323,244 cells
#: (cfmesh_conjugate/native.py:809), which is 113.52 B a cell.
INTERNAL_BYTES_PER_CELL = 113.52

#: How much of the home side's read ceiling a PUBLISHED interior may fill. The ceiling
#: (`render_adapter.VOLUME_READ_CEILING_BYTES`, 1.20 GiB) is a hard refusal in `build_backend`,
#: and the figure above is one mesh's average, so the slab is aimed well under it rather than at
#: it. A slab that comes out over the ceiling is a slab nobody can open, which is the thing being
#: fixed.
SLAB_FILL = 0.70

#: Where the slab goes. NOT under `VTK/<region>/` - `review_volume` resolves that tree through
#: `foam_export_times.newest_time`, which expects foamToVTK's own `<case>_<n>` naming, and a
#: hand-made directory in it would either be picked over a real export or ignored. This path is
#: published directly instead.
SLAB_DIR = "VTK/coolant_slab"

#: Said when the coolant's interior is too big for the home side and a slab was published for it.
#: Carried in the report because `finalize` publishes these keys and a swapped artifact with no
#: reason beside it reads as an export that went wrong.
SLAB_WHY = (
    "the coolant's whole interior is past what the review worker can open "
    "(sandbox/render_adapter.VOLUME_READ_CEILING_BYTES, and sandbox/backend reads a .vtu WHOLE "
    "into a process capped at 16 GiB), so a slab of it was cut here - where the mesh and the "
    "memory are - and published in its place. The slab's boundary IS a cross-section of the "
    "coolant's interior, which is the one thing this route exists to show: whether the channel "
    "wall was snapped onto the CAD or left on the cell lattice")


def review_regions(found, *, fluid: str = READ_VOLUME_REGION):
    """The regions one review surface carries, FLUID FIRST, off what is actually on disk.

    THE ORDER IS LOAD-BEARING, twice over. `ReviewRegions` keeps the EARLIER region's side of each
    `<a>_to_<b>` interface pair and drops the later one - they are the same surface, measured at
    93,600 faces on both sides of the cut-cell plate - and `review_surface._fit` gives the
    interface patches first claim on the triangle budget. Putting the fluid first therefore means
    the surface the review opens this file to look at is the WETTED wall, carried once, at the
    resolution the budget can afford, rather than the metal's copy of it.

    READ OFF DISK, never off the plan. `runner` already learned this about the regions it checks:
    `split_verdict` answers how many regions came out and does not name them, and a case with the
    right count and the wrong names is exactly what the region gate exists for.
    """
    from meshpipeline.engines.review_surface import ReviewRegions

    names = [n for n in ([fluid] if fluid in found else []) if n] + \
            sorted(n for n in found if n != fluid)
    return ReviewRegions(names=tuple(names), who=WHO, model="bodyfit")


def review_volume(workspace, *, region: str = READ_VOLUME_REGION) -> str | None:
    """THIS route's coolant cells, as a workspace-relative path, or None.

    ITS OWN AND NOT THE CUT-CELL ENGINE'S. `cfmesh_conjugate/review_regions.review_volume` answers
    the same question, and that module's own docstring says why it stays there: it is built around
    `conjugate.FLUID_REGION`, this engine's region names are its own
    (`runner.FLUID_REGION`/`SOLID_REGION`/`CHIP_REGION`), and "a `region=` parameter with a default
    would re-open exactly what its docstring refuses - that the coolant is named and never
    globbed". So the question is answered twice, three lines each, rather than one bundle reaching
    into another for a path join. `engines/snapgrid/native.py` is the third.

    WHAT IS SHARED IS `newest_time`, which is the part that was ever hard: foamToVTK names a time
    directory `<case>_<n>` rather than `<n>`, and a time directory with no `.vtm` beside it is an
    export that died partway and reads as a mesh. Both facts are foamToVTK's, both are measured in
    `engines/foam_export_times.py`, and both bit a real run before they were.
    """
    from meshpipeline.engines.foam_export_times import newest_time

    ws = Path(workspace)
    region_dir = ws / "VTK" / region
    if not region_dir.is_dir():
        return None
    latest = newest_time(region_dir)
    if latest is None:
        return None
    hit = latest / _INTERNAL
    return hit.relative_to(ws).as_posix() if hit.is_file() else None


def export_volume(workspace, *, bashrc: str, timeout: float | None = None) -> str | None:
    """Run the serial export and answer with the coolant's file, or None.

    THROUGH THIS PACKAGE'S OWN `runner._run`, which is the whole reason this is three lines: that
    helper already hands `run_guarded` a FILE handle rather than a pipe, so the stall watch
    resolves the log it reads off the handle (`safe_exec._log_of`) and a foamToVTK that HANGS is
    stopped after STALL_WINDOW_S instead of sitting on the rest of the run's budget. Those are the
    two halves of `contracts/native_time`, and the chain's stages already get both.

    NEVER RAISES AND NEVER READS THE EXIT CODE. It globs for what landed, the same way the cut-cell
    route's export does, because an export stopped by ENOSPC and one stopped by anything else
    arrive looking identical - so what is reported is the file, or its absence.
    """
    # the import is deferred because `runner` imports this module back, at the point it writes
    # report["review"]; both edges are inside functions, so neither is a cycle at import time.
    from meshpipeline.engines.bodyfit.runner import _run

    ws = Path(workspace)
    rc, _text = _run(ws, VOLUME_ARGV, VOLUME_LOG, bashrc=bashrc,
                     timeout=None if timeout is None else int(timeout))
    if rc != 0:
        logger.warning("%s: %s exited %d; %s has what it printed", WHO, VOLUME_ARGV[0], rc,
                       VOLUME_LOG)
    return review_volume(ws)


def _surface(ws: Path, found, *, budget_left_s: float | None, out: dict) -> None:
    """`mesh.msh`, the required artifact, out of the boundary index beside the mesh."""
    from meshpipeline.engines.review_surface import (
        REVIEW_MSH,
        build_region_msh,
    )

    regions = review_regions(found)
    out["surface_regions"] = list(regions.names)
    if not regions.names:
        out["surface_why"] = ("the split delivered no region directory, so there is no delivered "
                              "boundary to convert")
        logger.error("%s: %s", WHO, out["surface_why"])
        return

    # WATCHED, for the same reason the boundary index is. This is an index read followed by a gmsh
    # write and neither prints a line into the workspace, so without this the run goes dark for
    # the length of it and `dispatch` cannot tell a working conversion from a stalled one - which
    # on this route is the difference between a delivered mesh and a lease lost to silence. The
    # EXPORT below needs none of this: it is a child process writing its own log, which is the
    # sign of life `runtime/mesh_runner._output_mark` already reads.
    from meshpipeline.engines.dispatch import watching_progress

    try:
        fit: dict = {}
        with watching_progress(ws, phase=SURFACE_PHASE,
                               watch_paths=(str(ws / REVIEW_MSH),)):
            groups, bbox = build_region_msh(ws, into=fit, budget_left_s=budget_left_s,
                                            regions=regions)
        out.update(fit)
        if groups:
            out["surface"] = REVIEW_MSH
            out["groups"] = {str(k): [int(t) for t in v] for k, v in groups.items()}
            out["bbox"] = list(bbox) if bbox else None
        else:
            # WHY IT IS MISSING, RECORDED, and the builder's own refusal comes first: it writes
            # `surface_refused` into `fit` when the boundary is past its ceiling or past the
            # budget, and "no boundary index was written" of an index that was written and read
            # sends a reader to look for a bug that is not there.
            out.setdefault("surface_why", out.get("surface_refused") or (
                "the boundary index beside the delivered mesh yielded no patch, so there was "
                "nothing to convert - see report['boundary_index'] for which region failed"))
            logger.error("%s: no review surface was built: %s", WHO, out["surface_why"])
    except Exception:                        # noqa: BLE001 - a built mesh is never lost to this
        out["surface_why"] = "the review surface raised; see the log"
        logger.warning("%s: the review surface failed (non-fatal)", WHO, exc_info=True)


def _drop_unread_volumes(ws: Path, found, out: dict) -> None:
    """Give back every region's copy of its cells except the one the review opens.

    `foamToVTK -allRegions` writes an `internal.vtu` per region - a second copy of every cell,
    every time - and only the coolant's is ever read. On a cold plate the metal is most of the
    mesh, so this is the larger half of the export. It is not a new policy:
    `engines/return_scope.OPTIONAL_GLOBS` is ("VTK/**/internal.vtu",) and already gives them up
    largest-first when the archive will not fit. This drops them on the DISK instead, which is
    where a run can die, and before the return has to compress every byte of them to decide.

    WHAT IT DOES NOT DO is lower the PEAK: the files exist while foamToVTK is writing them.
    """
    freed = 0
    for region in sorted(set(found) - {READ_VOLUME_REGION}):
        for p in sorted((ws / "VTK" / region).glob(f"*/{_INTERNAL}")):
            try:
                if p.is_file():
                    freed += p.stat().st_size
                    p.unlink()
            except OSError:
                logger.warning("%s: could not drop %s after the export", WHO, p, exc_info=True)
    if freed:
        out["volume_dropped_bytes"] = int(freed)
        out["volume_dropped"] = (
            f"every region but {READ_VOLUME_REGION} had its cells exported and then dropped "
            f"({freed / 2**30:.2f} GiB): the review opens the coolant's volume and only the "
            "coolant's, and return_scope already gives these files up first on the way home")
        logger.info("%s: %s", WHO, out["volume_dropped"])


def _volume(ws: Path, found, *, bashrc: str, refused: bool, cells: int,
            budget_left_s: float | None, out: dict) -> None:
    """The coolant's cells, so the region obligation this engine never waives can be met."""
    from meshpipeline.engines.foam_export_times import (
        EXPORT_TIMEOUT_S,
        VOLUME_SKIP_ABOVE_CELLS,
    )

    if READ_VOLUME_REGION not in set(found):
        out["volume_why"] = (
            f"this delivery has no {READ_VOLUME_REGION} region "
            f"({', '.join(sorted(found)) or 'none'}), so there is no coolant interior to export - "
            "the review opens the coolant's volume and only the coolant's")
        logger.warning("%s: %s", WHO, out["volume_why"])
        return
    if refused and int(cells) > VOLUME_SKIP_ABOVE_CELLS:
        out["volume_why"] = (
            f"the mesh was refused and has {int(cells):,} cells, over the "
            f"{VOLUME_SKIP_ABOVE_CELLS:,} this will export, so the interior - a second copy of "
            "every cell - is not written: no review will open it, and at this size it is "
            "hundreds of gigabytes of disk. The review SURFACE above is still built, because on "
            "this route it comes from the boundary index and not from this export")
        logger.warning("%s: %s", WHO, out["volume_why"])
        return
    if not bashrc:
        out["volume_why"] = NO_BASHRC_WHY
        logger.warning("%s: %s", WHO, out["volume_why"])
        return
    allow = (EXPORT_TIMEOUT_S if budget_left_s is None
             else min(EXPORT_TIMEOUT_S, float(budget_left_s)))
    if allow <= 0.0:
        # THE BUDGET WAS ALREADY SPENT. Said as the resource it is, not as an export that failed:
        # the mesh is on disk and what ran out is the run's time, which a reader has to be able
        # to tell apart from a foamToVTK that broke.
        out["volume_why"] = (
            "the run's budget was spent before the interior export could start, so it was not "
            "attempted (the budget is the WALL of the machine this run was given, read by "
            "native_time.wall_for - the engine's run_timeout is an estimate that sets the "
            "machine's life, and is not what stops a run)")
        logger.error("%s: %s", WHO, out["volume_why"])
        return

    # HOW MUCH ROOM THERE WAS, recorded before the export rather than inferred after it. Running
    # out of disk is what forced a 336 M-cell export to be killed by hand, and the export does not
    # look at foamToVTK's exit code to decide what it got - it globs for what landed - so an
    # export stopped by ENOSPC and one stopped by anything else arrive here looking identical.
    # This is the one number that tells them apart.
    try:
        import shutil

        out["disk_free_bytes_before_export"] = int(shutil.disk_usage(ws).free)
    except OSError:
        logger.warning("%s: could not read the free disk before the export", WHO, exc_info=True)

    try:
        out["volume"] = export_volume(ws, bashrc=bashrc, timeout=allow)
    except Exception:                        # noqa: BLE001 - a built mesh is never lost to this
        logger.warning("%s: the interior export failed (non-fatal)", WHO, exc_info=True)
    if out.get("volume"):
        out["volume_bytes"] = sum(
            p.stat().st_size
            for p in (ws / "VTK" / READ_VOLUME_REGION).glob(f"*/{_INTERNAL}") if p.is_file())
    else:
        # OUTSIDE THE `if`, like the drop below. `review_volume` rejects a time directory with no
        # `.vtm` beside it (`foam_export_times.prefer_finished`), so a falsy answer is EXACTLY the
        # case where foamToVTK was killed partway and left bytes nothing can read on the disk that
        # the archive will then compress every one of.
        out.setdefault("volume_why", (
            "foamToVTK landed no readable interior for the coolant: it was killed partway, or it "
            f"ran out of disk - see {VOLUME_LOG} beside the mesh, and "
            "disk_free_bytes_before_export above"))
        logger.error("%s: %s", WHO, out["volume_why"])
        # ...and whatever a part-written export did leave is still named, so a reader knows the
        # path in the report is not a file.
        partial = sorted((ws / "VTK" / READ_VOLUME_REGION).glob(f"*/{_INTERNAL}"))
        if partial:
            out["volume_partial"] = [p.relative_to(ws).as_posix() for p in partial]
    _drop_unread_volumes(ws, found, out)


def _slab_budget_bytes() -> int:
    """What a published interior may weigh, off the home side's own ceiling rather than a copy."""
    from meshpipeline.sandbox.render_adapter import VOLUME_READ_CEILING_BYTES

    return int(float(VOLUME_READ_CEILING_BYTES) * SLAB_FILL)


def _thin_axis_of(bbox, thin_axis: int | None) -> tuple[int, str]:
    """Which axis the slab is THIN along, and how that was decided.

    THE CALLER KNOWS AND THIS MODULE DOES NOT. A slab thin along the streamwise axis shows the
    channel array in cross-section - every channel's width and the fin between them, which is what
    `cells_across` is gated on. A slab thin along the width axis shows one channel's length and
    says nothing about how many cells are across it. The plan names `across_axis` and `depth_axis`,
    so the streamwise one is whichever is left; `_run_bodyfit_local` passes it.

    With no axis given, the longest extent is the honest fallback (a cold plate is longest along
    its flow) and the report says that is what happened, so a reader never reads a guess as a
    plan's decision.
    """
    if thin_axis in (0, 1, 2):
        return int(thin_axis), "the plan's streamwise axis (the one across_axis and depth_axis leave)"
    lo, hi = (bbox or {}).get("lo"), (bbox or {}).get("hi")
    if lo and hi and len(lo) == 3 and len(hi) == 3:
        spans = [float(hi[k]) - float(lo[k]) for k in range(3)]
        return int(max(range(3), key=lambda k: spans[k])), (
            "the longest extent of the mesh, because no streamwise axis was passed in")
    return 0, "x, because neither an axis nor a bounding box was available"


def _slab(ws: Path, out: dict, *, thin_axis: int | None) -> None:
    """Publish a slab of the coolant's interior when the whole of it cannot be opened at home.

    NON-FATAL IN EVERY BRANCH, like everything else here: a mesh that cost hours is never lost
    over a picture of it, and the full interior stays on disk and stays named either way.

    THE CUT IS MADE WITH pyvista AND NOT WITH subsetMesh, deliberately - but NOT for the reason
    this used to give. It said `foamToVTK`'s serial form "takes no `-region` on this route ... a
    flag this bundle has measured as unavailable", and VOLUME_ARGV now records the probe that
    refutes that: the flag is there in the deployed image and the engine uses it. The real reason
    is simpler. The .vtu is already on the disk of a machine with hundreds of gigabytes, a read
    runs at about 250 MB/s (manifest._published_cuts has the measurement), and a clip is one call.
    """
    vol = out.get("volume")
    size = out.get("volume_bytes")
    if not vol or not isinstance(size, int) or size <= 0:
        return
    budget = _slab_budget_bytes()
    if size <= budget:
        return

    out["volume_full"] = vol
    out["volume_full_bytes"] = size
    axis, axis_why = _thin_axis_of(out.get("bbox"), thin_axis)
    out["volume_slab_axis"] = axis
    out["volume_slab_axis_why"] = axis_why
    try:
        from meshpipeline.sandbox.backend import pv

        src = ws / vol
        got = pv.read(str(src))
        cells = int(getattr(got, "n_cells", 0) or 0)
        if cells <= 0:
            out["volume_why"] = (
                f"the coolant's interior is {size:,} B, past the {budget:,} B a review worker can "
                f"open, and it could not be re-read here to cut a slab out of it ({vol} read as "
                "no cells), so nothing was published in its place")
            logger.error("%s: %s", WHO, out["volume_why"])
            return

        # HOW THICK, from the bytes rather than from a cell count: the file's own size over the
        # budget is the exact factor it has to come down by, and it needs no estimate at all.
        # The floor is what keeps the cut from being thinner than the cells it is cutting - a
        # clip narrower than one cell returns an empty mesh, which is a picture of nothing.
        keep = max(float(budget) / float(size), 2.0 / max(1.0, float(cells)) ** (1.0 / 3.0))
        b = [float(v) for v in got.bounds]
        lo, hi = b[2 * axis], b[2 * axis + 1]
        span = hi - lo
        half = max(span * keep, span * 1e-6) / 2.0
        mid = (lo + hi) / 2.0
        box = list(b)
        box[2 * axis], box[2 * axis + 1] = mid - half, mid + half
        # `crinkle=True` BECAUSE THE COUNT BELOW IS PUBLISHED AS CELLS. A plain clip cuts the
        # cells it crosses and tetrahedralises them, so `slab_cells` would be a count of clip
        # fragments narrated to the reader as cells. Measured in this repo's own venv on a
        # 64,000-voxel grid, a 1/20 slab: plain clip 19,200 cells, every one a tetrahedron;
        # crinkled 3,200 cells, every one a voxel. The sibling route reached the same figure
        # independently and says so at cfmesh_conjugate/native.py:1553. Whole cells also
        # store several times smaller, so the byte budget above is met with room to spare.
        slab = got.clip_box(box, invert=False, crinkle=True)
        slab_cells = int(getattr(slab, "n_cells", 0) or 0)
        if slab_cells <= 0:
            out["volume_why"] = (
                f"the coolant's interior is {size:,} B, past the {budget:,} B a review worker can "
                f"open, and the slab cut out of it along axis {axis} came back empty, so nothing "
                "was published in its place")
            logger.error("%s: %s", WHO, out["volume_why"])
            return

        dest = ws / SLAB_DIR / _INTERNAL
        dest.parent.mkdir(parents=True, exist_ok=True)
        slab.save(str(dest))
        out["volume"] = dest.relative_to(ws).as_posix()
        out["volume_bytes"] = int(dest.stat().st_size)
        out["volume_is_slab"] = True
        out["volume_slab_cells"] = slab_cells
        out["volume_slab_box"] = box
        out["volume_why"] = (
            f"{SLAB_WHY}. The whole interior is {size:,} B over {cells:,} cells and stays on disk "
            f"as {vol}; the slab published here is {slab_cells:,} cells and "
            f"{out['volume_bytes']:,} B, cut thin along axis {axis} ({axis_why}) through the "
            "middle of the mesh")
        logger.info("%s: published a %d-cell slab of the coolant (%d B) in place of the whole "
                    "interior (%d B)", WHO, slab_cells, out["volume_bytes"], size)
    except Exception:                        # noqa: BLE001 - a built mesh is never lost to this
        out["volume_why"] = (
            f"the coolant's interior is {size:,} B, past the {budget:,} B a review worker can "
            "open, and cutting a slab out of it here failed - see the run's log. The whole "
            f"interior is still on disk as {vol}")
        logger.warning("%s: the interior slab failed (non-fatal)", WHO, exc_info=True)


def review_aids(workspace, found, *, bashrc: str = "", refused: bool = False, cells: int = 0,
               thin_axis: int | None = None,
                budget_left_s: float | None = None) -> dict:
    """`report["review"]` - the surface and the interior this run published, or why not.

    NON-FATAL IN EVERY BRANCH. A mesh that cost hours is never lost over a picture of it, which is
    the rule the builder itself follows (`build_region_msh` returns `({}, None)` rather than
    raising on anything it cannot convert) and the rule `finalize` depends on: it reads these keys
    and publishes what is there.

    `budget_left_s` is what remains of the run's whole budget, and both passes are bounded by it
    rather than by a ceiling of their own on top of it: the machine's life is derived from that
    same budget, so a pass allowed its own 7,200 s after a chain that had already spent the budget
    is a pass that finishes after the VM has been deleted. It is recomputed between the two,
    because the first may have spent most of it. None means "unbounded by the run", which is what
    every caller outside the pipeline wants.

    `refused` and `cells` are the mesh's own verdict and size, and they decide one thing only: a
    refused mesh over `VOLUME_SKIP_ABOVE_CELLS` does not get an interior export.

    `bashrc` is the OpenFOAM environment the export needs and nothing else here does, so a call
    without one still builds the surface and states NO_BASHRC_WHY for the interior.

    THE CUTS ARE STILL EMPTY, and that is a stated absence rather than an oversight: nothing
    here draws a frame yet, the way the cut-cell route does on the mesher
    (`native._render_cuts`). What used to follow from that was the real defect - at plate size the
    coolant's interior is about 5.15 GiB against a 1.20 GiB read ceiling, so the home side
    declined it, `expand_region_targets` then offered NO region, and a delivery whose walls were
    measured onto the CAD could not be inspected at all. `_slab` closes that: when the whole
    interior is past the ceiling, a slab of it is cut HERE, where the mesh and the memory are, and
    published in its place. `return_scope` still decides whether the whole one comes home.

    `thin_axis` is which axis that slab is thin along, and the caller passes it because the plan
    knows it and this module does not - see `_thin_axis_of`.
    """
    ws = Path(workspace)
    started = time.monotonic()
    out: dict = {"surface": None, "groups": {}, "bbox": None, "volume": None,
                 "cuts": [], "cuts_why": NO_CUTS_WHY}
    found = list(found or ())

    # WHERE THE LONGEST STAGE GOES. `review_aids` is one name in `report["seconds"]` and on job
    # 93e92d71 it was 2,830.7 s - 38.6% of a 7,325.7 s chain, 2.2x the snap and the largest single
    # item in the run. Only one of its three passes could be priced afterwards, and only from a
    # log the pass happens to write: `log.foamToVTK` ends `End: 506.39 s`, which is 18% of the
    # block. The other 82% had no number anywhere, so the biggest thing between a customer's
    # upload and their viewer could not be attacked without paying for another run to measure it.
    #
    # `started` was already here and was spent entirely on the budget. These three numbers cost
    # nothing and are what the next run reports about itself.
    seconds: dict[str, float] = {}
    out["seconds"] = seconds

    _t = time.monotonic()
    _surface(ws, found, budget_left_s=budget_left_s, out=out)
    seconds["surface"] = round(time.monotonic() - _t, 1)

    left = (None if budget_left_s is None
            else max(0.0, float(budget_left_s) - (time.monotonic() - started)))
    _t = time.monotonic()
    _volume(ws, found, bashrc=bashrc, refused=refused, cells=int(cells or 0),
            budget_left_s=left, out=out)
    seconds["volume"] = round(time.monotonic() - _t, 1)

    # AFTER the export and after `_drop_unread_volumes`, because it reads what the export actually
    # landed (`volume` and `volume_bytes`) rather than what it was asked to land.
    _t = time.monotonic()
    _slab(ws, out, thin_axis=thin_axis)
    seconds["slab"] = round(time.monotonic() - _t, 1)

    seconds["total"] = round(time.monotonic() - started, 1)
    logger.info("%s: surface %.1f s, interior %.1f s, slab %.1f s (total %.1f s)", WHO,
                seconds["surface"], seconds["volume"], seconds["slab"], seconds["total"])
    return out


__all__ = ["INTERNAL_BYTES_PER_CELL", "NO_BASHRC_WHY", "NO_CUTS_WHY", "READ_VOLUME_REGION",
           "SLAB_DIR", "SLAB_FILL", "SLAB_WHY", "SURFACE_PHASE", "VOLUME_ARGV", "VOLUME_LOG",
           "WHO", "export_volume", "review_aids", "review_regions", "review_volume"]
