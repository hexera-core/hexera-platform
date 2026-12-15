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

THE SLAB IS CUT BY THE MESHER AND NOT BY pyvista, AND THAT IS WHERE THIS PASS'S TIME WENT.
`review_aids` is one name in `report["seconds"]` and on job 93e92d71 it was 2,830.7 s - 38.6% of a
7,325.7 s chain and the largest single item between a customer's upload and their viewer. Timed
per pass on that run: `_surface` 34.1 s, `log.foamToVTK` ends `End: 506.39 s, 51334720 kB (peak)`,
and the remaining ~2,290 s was `_slab` - one `pv.read` of a 2,564,845,486 B `internal.vtu`
followed by one `clip_box(..., crinkle=True)` over 23,766,801 cells, to publish 701,467,124 B.
That is 2,564,845,486 B written so 701,467,124 B of it could be kept.

AND IT IS NOT THE SAME EXPORT AS THE `End: 681.11 s` ONE quoted under `VOLUME_ARGV` below. This
file prices two foamToVTK runs of the same 69,313,632-cell geometry and they ARE two runs, not one
log read twice: the 681.11 s one is what `-region` was measured from and its own logs carry BOTH
regions (the solid's 2,696,249,210 B of 5,261,094,696 B - and 5,261,094,696 - 2,696,249,210 is
exactly the 2,564,845,486 B fluid file above), while the 506.39 s one is the pass
`report["seconds"]` was introduced from, whose log carries the coolant's file alone. WHICH JOB EACH CAME OFF IS
NOT ESTABLISHED, and the generations are not the answer: job 93e92d71 did mesh its payload twice
(generation 1 ran 2 h 32 min and the worker collecting it died on a SIGSEGV, generation 2 ran
another 2 h 32 min - `persistence/repositories/native_submission_repository`), but two generations
of one submission run the SAME argv, and this file records that `VOLUME_ARGV` used to be
`-allRegions`, so the both-regions log has to predate the `-region` change rather than be a sibling
generation of the other. Neither number needs the other: on either of them the export is the
smaller half of the pass and the clip is the larger.

WHAT REPLACES IT. `topoSet` cuts the slab as a `cellSet` with a `boxToCell` source and
`foamToVTK -cellSet` exports that set alone, so the whole interior is never written, never read
back and never clipped. Probed in the deployed image (mesh@sha256:bd444ec2fa19, OpenFOAM v2412
patch 260127) on a two-region case built and split inside it:

  - `foamToVTK -help-full` lists `-cellSet <name>  Convert mesh subset corresponding to specified
    cellSet` and `-cellZone <name>`. The SHORT `-help` lists neither, which is what made this look
    unavailable for as long as it did.
  - `foamToVTK -constant -noZero -noFaceZones -region fluid -cellSet coolant_slab` exits 0 and
    writes `VTK/fluid/coolant_slab_0/internal.vtu` - `-region` keeps the `VTK/<region>/` level and
    `-cellSet` names the time directory after the SET rather than after the case, so
    `review_volume` is told the set's name rather than left to resolve a `<case>_<n>` that is not
    there.
  - The set must be `constant/<region>/polyMesh/sets/<name>`: with the same set under
    `constant/polyMesh/sets/` the export FOAM-FATALs on `cannot find file ".../constant/fluid/
    polyMesh/sets/coolant_slab"`, having already created two empty directories. So the set is
    written by `topoSet -region fluid`, and that the file is there is checked before the export.
  - The .vtu's cell count IS the cellSet's size, exactly (1,200 in the probe, by the file header
    and by pyvista), every cell a whole mesh cell with the bounds snapped to the box. A cellSet is
    crinkle semantics BY CONSTRUCTION, which is why `volume_slab_cells` can still be narrated to a
    reviewer as cells - the reason `crinkle=True` was chosen for the clip in the first place.
  - BUT IT IS NOT THE SAME SET OF CELLS, AND THE DIFFERENCE RUNS BOTH WAYS. Measured 2026-12-15 in
    this image on a two-region 123,768-cell case (the 24-arm sweep's arm A, coolant 55,132 cells),
    cutting one box with this module's own `_slab_box` and `dicts.box_to_cell_set` and the same box
    with `clip_box(invert=False, crinkle=True)` over the full export: 11,676 cells from the cellSet
    against 11,688 from the clip, 11,664 of them shared.
      * THE CRINKLE CLIP DROPS EVERY POLYHEDRON. The full export holds 226 VTK_POLYHEDRON cells
        among 54,906 hexahedra; the clip's slab holds ZERO of them, and the 12 polyhedra inside the
        box are exactly the 12 cells the cellSet has and the clip has not. They are the refine
        ladder's own hanging-node cells at the fine box's wall - the 256:1 jump a reviewer opens a
        cut to look at. So the clip route publishes a slab with the ladder interface deleted out of
        it, and counts what is left.
      * The clip keeps 24 cells whose CENTRES are outside the box, 12 below its floor and 12 above
        its ceiling and none inside, because a crinkle clip takes a cell the box touches where
        `boxToCell` takes a cell whose centre it holds. That is a one-cell straddle on the two cut
        planes and nothing else.
    0.21% of the slab either way, and the direct route is the faithful one. Close, but the two
    counts are not interchangeable: a `volume_slab_cells` from one route is not a number to compare
    with one from the other as though the same rule had produced it.
  - The output scales with the subset: 1,200 of 4,000 cells (30.0%) gave 31.2% of the internal
    bytes.

WHAT IT COSTS, AND IT IS NOT FREE. foamToVTK writes UNCOMPRESSED binary and has no compression
option in this image; `pyvista.save` compresses by default. The same 1,200-cell slab is 86,078 B
out of foamToVTK and 21,869 B out of pyvista, and the delivered run says the same thing at scale:
2,564,845,486/35,253,389 = 72.75 B a cell for the full export against 701,467,124/23,766,801 =
29.51 B a cell for the published clip. So a direct export of the SAME slab would be about 1.73 GB,
over the 902,089,932 B this publishes under - and the slab is therefore sized in CELLS against the
export's own measured bytes a cell, not in bytes against a file that no longer exists.

WHAT THAT TRADE COSTS, said as a number rather than as "fewer cells", AND IT IS A PROJECTION AND
NOT A MEASUREMENT: nothing has been exported at 23.8 M cells, so every cell count below is a
budget divided by a bytes-a-cell figure measured somewhere else. AGAINST ONE BUDGET AT A TIME, and
the one that decides anything is the 1,288,699,904 B a review worker can actually open (what both
of this route's gates are read against):

                                  at 72.75 B/cell   at 77.7 B/cell   at 81.57 B/cell
    1,288,699,904 B, the ceiling     17.714 M          16.586 M          15.799 M
       as a share of 23,766,801       74.5%             69.8%             66.5%
      902,089,932 B, the AIM          12.400 M          11.610 M          11.059 M
       as a share of 23,766,801       52.2%             48.8%             46.5%

so AT THE CEILING the slab carries two thirds to three quarters of the 23,766,801 the clip route's
compressed save fitted, and at the AIM about half - against 2,290 s of a customer's wait and none
of the 2.56 GB peak. THIS CORRECTS "between half and seven tenths of the cells", which read as one
bracket and was two: the "half" is the AIM's 48.8% and the "seven tenths" is the CEILING's 69.8%,
at one bytes-a-cell figure across two budgets, which is not a range of anything. The bracket above
is one budget across the measured bytes-a-cell figures instead - 72.75 off the plate's own
`internal.vtu` (`EXPORT_BYTES_PER_CELL`) and 81.57 off arm A's cellSet, the two real exports this
module has - with the shipped 77.7 estimate in the middle of them.

The slab is still a cross-section of the WHOLE channel array - the two axes it is not thin along
span the part, and only the streamwise thickness comes down - which is the one thing this route
exists to show: whether the channel wall was snapped onto the CAD or left on the cell lattice.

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
#:                 the literal `<<HEXERA_FILL_THIS_IN>>` this product writes there - that string IS
#:                 the value, `solver_case.BLANK`, and not an unfilled slot in this comment - and
#:                 leaves a time directory with no .vtm beside it (foam_exec.NO_FIELD_TIME has the
#:                 four-row measurement).
#:   -noFaceZones  INERT IN THIS IMAGE, AND KEPT ANYWAY. What was written here is that this
#:                 chain tags cell zones to split on and the zones are not evidence. The first half
#:                 is true and the flag is not what acts on it: bd444ec2fa19 answers this argv with
#:                 `Ignoring [v1806] '-noFaceZones' option` and carries on, and the probed output
#:                 tree holds no face-zone file either way - so whatever this image's default is,
#:                 it is the default and not this word that produced it. It stays rather than
#:                 going, because deleting it changes the argv of the route that already runs for
#:                 a behaviour change of nothing, and because `SLAB_EXPORT_ARGV` is built on this
#:                 tuple - what the slab export inherits is one word the binary throws away.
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
#:                 AND THIS IS NOT THE `End: 506.39 s` EXPORT the module docstring prices. The two
#:                 are not reconciled into one figure because they are two runs of the same
#:                 geometry: THIS one wrote both regions (its own logs carry the solid's
#:                 2,696,249,210 B), THAT one wrote the coolant's 2,564,845,486 B alone. The
#:                 docstring's own paragraph says which is which and that which run is which
#:                 generation of job 93e92d71 is unmeasured.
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

#: The cellSet the slab is cut as, and the name foamToVTK then puts on its time directory - so this
#: one string is the set, the export's output path and the thing `review_volume` is asked for. It
#: is the same word as `SLAB_DIR`'s last element on purpose: whichever route ran, a reader looking
#: for the coolant's slab looks for `coolant_slab`.
SLAB_SET = "coolant_slab"

#: Cutting the set, and exporting it. Both logs follow this package's `log.<stage>` convention so
#: they sit beside the chain's own, and they are the only record of why a route that landed
#: nothing landed nothing.
#:
#: `topoSet -region fluid` AND NO `-dict`. The dict goes to `system/<region>/topoSetDict`, which is
#: where `-region` resolves it - measured twice over. In this image `topoSet -region fluid` with
#: the dict at `system/topoSetDict` FOAM-FATALs on `cannot find file ".../system/fluid/
#: topoSetDict"`, and `native.py` already states the same redirect for snappy's layer pass
#: ("A region's dicts live in `system/<region>/`, so putting it there needs no flag at all"). A
#: bare relative `-dict system/topoSetDict` is itself region-redirected and fails the same way;
#: `-dict ./system/topoSetDict` and an absolute path are taken literally and work, and neither is
#: worth the exception.
#:
#: `fvSchemes`/`fvSolution` ARE NEEDED, BY THE EXPORT AND NOT BY topoSet, so this route DOES
#: depend on `runner._lift_region_dicts` having lifted them. What was written here was that
#: neither is needed "proved by deleting both from `system/fluid` and running it again, rc 0", and
#: the rc 0 is topoSet's alone. Probed again in bd444ec2fa19, on a split two-region case with
#: `system/fluid/fvSchemes` and `system/fluid/fvSolution` removed: `topoSet -region fluid` exits 0
#: and cuts the set (`cellSet coolant_slab now size 1200`), and `SLAB_EXPORT_ARGV` on that same
#: case then exits 1 with `FOAM FATAL ERROR ... cannot find file "<case>/system/fluid/fvSchemes"`.
#: So the CUT needs no field dictionaries and the EXPORT cannot run without them - which is the
#: same dependency `native.SPLIT_STAGE` records for the whole-interior export, and the reason
#: `_lift_region_dicts` exists at all. What that helper does NOT do is clobber a file already at
#: the root, so the dict written below is safe from it.
#:
#: AND IT WORKS ON A CASE SHAPED LIKE THIS ONE, which is not the shape it was first probed in.
#: `runner.drop_root_block` deletes `constant/polyMesh` once every region is merged and proved, so
#: by the time this runs the only meshes on the disk are the regions'. Probed on exactly that:
#: `rm -rf constant/polyMesh constant/cellToRegion` and then `topoSet -region fluid` rc 0, and the
#: export off the resulting set rc 0.
#:
#: NO TIME FLAG, because the chain's own `topoSet` stages carry none and land in `constant`: the
#: set the refinement ladder reads is `constant/polyMesh/sets/<box>` and the probe's
#: `topoSet -region fluid` wrote `constant/fluid/polyMesh/sets/coolant_slab`, which is exactly
#: where the export demands it. An unmeasured `-constant` on a utility that may not take one is a
#: FOAM FATAL in place of a working command.
SLAB_SET_DICT = "topoSetDict"
SLAB_SET_ARGV = ("topoSet", "-region", READ_VOLUME_REGION)
SLAB_SET_LOG = f"log.topoSet.{SLAB_SET}"

#: The export of that set, which is `VOLUME_ARGV` with two flags added - composition probed in
#: this image, rc 0, with `-cellSet` accepted in any position.
#:
#: `-no-boundary` FOR A MEASURED REASON AND A COST WORTH NAMING. A `-cellSet` export writes the
#: REGION's OWN PATCHES, TRUNCATED to the subset - and not the set's own cut faces. This said "the
#: slab's two cut faces arrive as `oldInternalFaces`"; they do not arrive at all. Probed on the
#: slab, `boundary.vtm` lists exactly `domain_box` and `fluid_to_solid` and there is no
#: `oldInternalFaces` anywhere in the tree. THE TRUNCATION IS REAL and is the whole reason for the
#: flag: the same `domain_box.vtp` is 12,324 B off the slab against 52,662 B off the whole region.
#: `review_surface._region_patches` reads `boundary/*.vtp` under `newest_time(VTK/<region>)` and
#: `build_region_msh` prefers that tree over the boundary index whenever it is there ("THE EXPORT
#: STILL WINS WHEN IT IS THERE"), so a second pass over the same workspace would publish a slab's
#: truncated copy of the delivered boundary as `mesh.msh` - the REQUIRED artifact - and the
#: builder's own "half a surface is not the surface" guard compares GROUPS against the delivered
#: regions, not face counts, so a whole-but-truncated fluid group gets through it. With no
#: boundary tree written at all the index stays the only source, which is what this route's
#: surface is built from anyway. It also drops ~24% of the pass's output - measured on
#: the probe case, 130,199 B of VTK with the boundary tree against 98,869 B without it - while
#: leaving `internal.vtu` byte-identical at 86,078 B either way, so it costs the file this
#: publishes nothing at all. WHAT IT DOES COST is `fluid_to_solid.vtp`,
#: the coupled interface patch - which this route publishes out of the boundary index, and which
#: the clip route never had either (`clip_box` returns cells, not patches).
SLAB_EXPORT_ARGV = VOLUME_ARGV + ("-no-boundary", "-cellSet", SLAB_SET)
SLAB_EXPORT_LOG = f"log.foamToVTK.{SLAB_SET}"

#: Which of the two routes published the slab, recorded so the next run says which it used rather
#: than leaving a reader to infer it from a path shape.
SLAB_ROUTE_SET = "cellset"
SLAB_ROUTE_CLIP = "clip"

#: What `topoSet` prints when it has cut the set, and the only place the slab's cell count comes
#: from before anything is exported. The chain already depends on this exact line shape from the
#: other end: a three-region deliverable once left `cellSet chipCells now size 1` in a log nothing
#: read as the only trace of a region that came out as a single cell.
SLAB_SET_SIZE_RE = r"cellSet\s+{name}\s+now size\s+(\d+)"

#: How a written `.vtu` states its own cell count - AND THE TWO WRITERS QUOTE IT DIFFERENTLY, so
#: this takes either. Probed in bd444ec2fa19: foamToVTK writes `NumberOfCells='1200'`, so the
#: obvious `NumberOfCells="..."` matches nothing IT writes and would read every finished export as
#: a file that does not say what it holds. MEASURED IN THIS REPO'S OWN VENV on 2026-12-14, the
#: pyvista/VTK XML writer the CLIP route saves with writes `NumberOfCells="4800"` - double - so a
#: single-quoted pattern read every clip-route slab as a file that states nothing, which is why
#: that route published the cutter's number instead of the file's. Both routes publish a `.vtu`
#: that a reviewer opens and both narrate its cell count, so one pattern reads both: the closing
#: quote is a back-reference to the opening one, and the count is the named group.
#: This is where the PUBLISHED count comes from on BOTH routes - see `_vtu_cells` for why it is
#: not `SLAB_SET_SIZE_RE`'s number.
SLAB_VTU_CELLS_RE = rb"NumberOfCells=(?P<q>['\"])(?P<n>\d+)(?P=q)"

#: How much of a `.vtu` is read to find that header. It sits in the opening `<Piece>` element,
#: inside the first few hundred bytes of everything foamToVTK writes; 64 KiB is two orders of
#: margin on that, and is nothing beside a file this route sizes in hundreds of megabytes. Reading
#: the HEAD is the point: the whole file is what this route exists not to read.
SLAB_VTU_HEAD_BYTES = 65536

#: Bytes one exported interior cell takes in THIS route's `internal.vtu`, and it is not
#: `INTERNAL_BYTES_PER_CELL`. That figure, 113.52, is the cut-cell route's FIELDED export
#: (10,366,611,525 B over 91,323,244 cells); this export carries no fields at all - `-noZero`
#: excludes the blank field time and the mesh time holds no volField - and the sibling route
#: measured the same gap from the other side ("83 bytes a cell without them against the 113.5 the
#: plate's own fielded export carried"). THE FIGURE HERE IS THIS ROUTE'S OWN, off the delivered
#: 69,313,632-cell run: the fluid's `internal.vtu` was 2,564,845,486 B over 35,253,389 cells.
#:
#: Sized with 113.52 instead, the slab the clip route actually published - 23,766,801 cells - would
#: have been priced at 2.70 GB against a 902,089,932 B budget and refused as impossible, when it
#: weighed 0.70 GB. An estimate that refuses a slab that fits by 3.8x is the defect this whole
#: slab exists to fix, reached from the other direction.
EXPORT_BYTES_PER_CELL = 72.75

#: ...and what a SLAB's cells cost, which is more. A subset's cells touch the outside of the set on
#: both faces of the cut, so it carries more points per cell than the region it came out of. The
#: premium is the pair measured TOGETHER, on one probe case with the product's own argv:
#:
#:     cellSet export (1,200 cells)      88,431-88,432 B    73.69 B a cell
#:     full region export (4,000 cells)  275,955-275,956 B  68.99 B a cell   premium 1.068
#:
#: so 72.75 x 1.068 = 77.7. THIS CORRECTS 75.6, which was 72.75 x 1.039 off an earlier probe of
#: the same case that put the same 1,200-cell file at 86,078 B (71.73 B a cell) - the figure the
#: module docstring and the `-no-boundary` note still quote, and the one the 98,869 B / 130,199 B
#: tree sizes beside it are consistent with. The two probes disagree by 2.7% on the SUBSET's bytes
#: and agree to the byte on the full region's, and WHICH OF THE TWO THIS IMAGE WRITES IS
#: UNRESOLVED HERE. The larger is taken deliberately: an over-estimate costs a slab some cells it
#: could have carried, an under-estimate costs a whole export that lands over the ceiling and is
#: thrown away.
#:
#: IT IS AN ESTIMATE AND IT IS TREATED AS ONE: the premium is measured on a 1,200-cell toy and
#: nothing has been exported at 23.8 M cells, so what the export actually weighed is read off the
#: disk afterwards and checked against the ceiling before it is published.
#:
#: A THIRD MEASUREMENT, ON A REAL MESH INSTEAD OF A TOY, PUTS THE PREMIUM BELOW 1. Measured
#: 2026-12-15 in this image on the 24-arm sweep's arm A - refined, split, two regions, and with
#: hanging-node polyhedra in the coolant that a 20x20x20 cube has none of - with this module's own
#: argv:
#:
#:     cellSet export (11,676 cells)      952,485 B   81.57 B a cell
#:     full region export (55,132 cells) 4,603,697 B  83.50 B a cell   premium 0.977
#:
#: So a subset is CHEAPER a cell than the region it came out of once there is a refinement
#: interface in the mesh, and the 1.068 above is not a property of a cellSet export but of a
#: 1,200-cell cube. Both figures also sit 12-15% above the plate's own 72.75, which is what a
#: different cell mix costs and is the reason the plate's number is read off the plate.
#:
#: THE VALUE IS LEFT AT 77.7 ON THE STRENGTH OF THAT, DELIBERATELY. One more case does not settle a
#: constant that only SIZES the first box, and the post-export gate reads the finished file off the
#: disk before anything is published, so what this buys is the DIRECTION of the error and not a new
#: figure. What would settle it is the plate's own cellSet export, which no run has written yet.
SLAB_BYTES_PER_CELL = 77.7

#: How many times the box may be re-cut before the route gives up. The first box is sized as if
#: the cells were spread evenly along the thin axis, and ON THE DELIVERED RUN THEY ARE NOT: 35.17%
#: of the streamwise span held 67.4% of the fluid's cells (23,766,801 of 35,253,389). So the first
#: `topoSet` is a measurement, not a result - it answers exactly how many cells that box holds -
#: and the box is re-aimed from it. Three is two corrections, which is one more than the delivered
#: run's own numbers need; each costs a `boxToCell` walk over every cell centre of the region,
#: whose wall-clock at 35 M cells is UNMEASURED.
SLAB_SET_ATTEMPTS = 3

#: How much the box is grown on the two axes it is NOT thin along. The bounds it is built from are
#: the coolant's boundary-face CENTROIDS (`render/boundary_index` writes them), so they fall half a
#: cell short of the real extent at each end, and the review surface's gmsh bounds - the fallback -
#: are of a DECIMATED triangle budget. Either way a box laid exactly on them loses the outermost
#: cells of the array on both sides, and `boxToCell` takes a cell when its CENTRE is inside, so
#: growing the box cannot reach a cell that is not there. The floor keeps a flat axis from
#: producing a zero-extent box, which `plan.Box` refuses on construction.
SLAB_BOX_PAD = 0.01
SLAB_BOX_PAD_FLOOR_M = 1e-9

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

#: Where the CLIP route's slab goes - the pyvista fallback, not the direct export. NOT under
#: `VTK/<region>/`: `review_volume` resolves that tree through `foam_export_times.newest_time`,
#: which expects foamToVTK's own `<case>_<n>` naming, and a HAND-MADE directory in it would either
#: be picked over a real export or ignored. This path is published directly instead.
#:
#: THE DIRECT ROUTE IS NOT AN EXCEPTION TO THAT, it is the other side of it: what it writes is
#: foamToVTK's own `<SLAB_SET>_<n>` directory inside `VTK/<region>/`, made by the tool whose naming
#: that resolver exists to read, and `review_volume` is handed the set's name so it picks that
#: directory because it was asked for it rather than because `coolant_slab_0` happens to sort after
#: `case_0`. The two routes never both leave a tree: a direct attempt that fails takes its own
#: output off the disk before the full export runs, exactly so that tie cannot be reached.
SLAB_DIR = "VTK/coolant_slab"

#: WHERE THE FALLBACK CLIP RUNS - IN A CHILD - AND WHY IT NO LONGER HAS A CEILING IN CELLS.
#:
#: WHAT HAPPENED, measured on this route on 2026-12-14 and not inferred: job 743e489f, the real
#: cold plate, 69,313,632 cells in two regions (`report["zones"]`: fluid 35,253,389 and solid
#: 34,060,243) over an 8,311.8 s chain, reached `_slab` with the coolant's whole 35,253,389-cell
#: interior on disk, `clip_box(crinkle=True)` took the interpreter for the 2,273.7 s it needed to
#: keep 23,766,801 of those cells, and the beacon stopped at 12:01:41Z on a box that was working
#: perfectly. The 69,704,256 and the "23,766,801-cell coolant" this used to say are both wrong:
#: that run's own logs say cells:69313632 at `Initial mesh` and at `Snapped mesh`, and 23,766,801
#: is what the slab KEPT, not what the coolant HELD.
#:
#: AND THE MESH WAS NOT LOST. The worker gives a silent remote 1,200 s
#: (`cloud_run_client.WAIT_STALL_S` = 900 + 300) and at 12:21:51Z it printed "mesh bodyfit went
#: quiet for 20 min but the machine is still RUNNING - NOT deleting it" and went back to polling:
#: `cloud_run_client` asks `gce_vm.vm_state` for a second opinion before destroying anything,
#: treats an unanswerable question as "do not destroy", sets `heard["quiet_not_gone"]` so the
#: timeout branch cannot stop the box either, and then loops. The three 279,286,964-cell meshes
#: deleted on 2026-11-29 predate that guard.
#:
#: WHAT IT STILL COST: about 38 min in which the customer's line read "exporting the mesh for the
#: viewer", frozen - `mesher_stage.read_stage` picks the newest log by mtime and a clip made in
#: this process writes no log, so the label was stale AND wrong, the export having finished before
#: the clip began. On an upload-to-viewer target of one hour that is more than half the budget
#: spent on a picture, with nothing truthful said about it.
#:
#: SO THE FIX IS WHERE THE CLIP RUNS, NOT HOW BIG IT MAY BE. `_clip_in_child` runs it as
#: `[sys.executable, "-m", "meshpipeline.engines.bodyfit.review_aids", <task>, <answer>]` under
#: `subprocess.run(timeout=)` - the shape `cad/fluid_volume.run_bounded` and
#: `cad/shape_traits.measure_file_bounded` already use for OpenCASCADE, for this same reason in
#: their own words ("a split that takes too long (thread on thread) ... leaves the caller
#: standing"). The parent then spends the whole call inside `subprocess.wait`, which releases the
#: GIL, so the beacon thread runs; and the child appends to SLAB_CLIP_LOG as it goes, so
#: `mesh_runner._output_mark` sees the output MOVE and `read_stage` can name the stage.
#:
#: WHY A CEILING IN CELLS IS REMOVED RATHER THAN RE-DERIVED, and this is the arithmetic that
#: killed the 2,400,000 that stood here for a day:
#:   - `_slab` returns early unless `volume_bytes` is over `_slab_budget_bytes()`, 902,089,932 B;
#:   - the measured whole-interior cost is `EXPORT_BYTES_PER_CELL`, 72.75 B a cell;
#:   - so the SMALLEST interior that reaches the clip at all is about 12.4 M cells;
#:   - and 12.4 M x 96.4 us (`SLAB_CLIP_US_PER_CELL`) is about 1,195 s, which IS the whole 1,200 s
#:     window the number was derived to stay inside.
#: The trigger threshold and any ceiling derived from that window therefore CROSS: anything big
#: enough to need a slab was already too big to clip inside it. A ceiling there is a kill switch
#: dressed as a guard - it refused every input the route can ever be handed, and took six of this
#: route's own tests with it. `cfmesh_conjugate/native.py` says the same thing at its own
#: `SLAB_CLIP_CEILING_CELLS`: "Restoring interior evidence on a mesh this large needs the clip
#: moved OUT of the mesher's process, not a bigger number here." It is out of the process now.
#:
#: AND A PREDICTION IN ITS PLACE WOULD BE A GUESS. The parent cannot count the cells without
#: reading the file, which is the work being moved out, and predicting them from the bytes on disk
#: needs a bytes-a-cell figure this module measures TWICE, 1.56x apart: 72.75 for this route's own
#: unfielded export against `INTERNAL_BYTES_PER_CELL` 113.52 for a fielded one. A refusal computed
#: from it would be wrong by half in whichever direction the file it was handed was written.
#:
#: WHAT BOUNDS THE CLIP INSTEAD IS A CLOCK ON THE CHILD, which measures rather than predicts:
#: `_slab_clip_allow` gives it `min(EXPORT_TIMEOUT_S, what is left of the run)`, exactly the pair
#: `_volume` already gives the export in this same pass for this same artifact, stated once in
#: `foam_export_times.EXPORT_TIMEOUT_S` ("A CEILING AND NOT A BUDGET"). A clip that runs past it
#: is killed, its part-written output is taken off the disk, the whole interior stays named and
#: the report says so.
#:
#: AND THE CLOCK DOES NOT SHORTEN THE PICTURE. What stood here was that "a picture that would cost
#: forty minutes is refused exactly when forty minutes is more than the run has left", and job
#: 743e489f - the run this whole change was made for - refutes it: `EXPORT_TIMEOUT_S` is 7,200 s
#: and that clip took 2,273.7 s (`report["review"]["seconds"]["slab"]`, measured in its workspace),
#: so under any allowance over about 2,300 s this clip RUNS TO COMPLETION and the clock never
#: fires. The 38 minutes are not refused, not shortened and not bought back. What the child buys
#: is that they are SAFE AND VISIBLE - the beacon pulses through them, `SLAB_CLIP_LOG` moves the
#: output mark, and the live line names the stage instead of a finished export - so this clock
#: stops a clip OUTLIVING THE VM and does nothing else. On Rehaan's upload-to-viewer target of
#: about an hour, the route that takes those 2,273.7 s off the clock is `_slab_direct`, which
#: never writes the file this one reads back; reading this comment as time recovered is the one
#: wrong reading that would stop that route being finished.
#:
#: THE RATE IS KEPT because the refusal above quotes it: it is what `allow` buys, in cells, and it
#: is this route's own measurement (2,290 s over 23,766,801 cells on job 93e92d71 - 3.7x the
#: sibling's 26.1 us, which is three planes of a different mesh on a different box). JOB 743e489f
#: SAYS THE SAME THING on a second run: 2,273.7 s over the same 23,766,801 published cells is
#: 95.7 us, 0.7% off this figure, so the rate is two runs now and not one. It carries
#: the `pv.read` and the 701,467,124 B `save` around the clip, so it is an UPPER bound on the rate.
#:
#: UNMEASURED: what allowance job 743e489f's clip would have been given. It FINISHED, so at least
#: 2,273.7 s of budget was there to be had, but `bodyfit_report.json` carries no budget key and
#: `native_time.wall_for`'s answer for that machine was not recorded, so the number the clock
#: would have been set to is not known - only that it did not bind.
SLAB_CLIP_US_PER_CELL = 96.4

#: The two files the child speaks through, and the log it writes while it works.
#:
#: THE LOG IS NAMED `log.<stage>` BECAUSE THAT IS THIS CHAIN'S CONVENTION - `native.Stage.log_name`
#: writes OpenFOAM's own `log.<stage>` for every stage of it - AND FOR NO STRONGER REASON THAN
#: THAT. What stood here was that a file "named the other way round would be read as a tool called
#: log and would name no stage at all", and the code it cites refutes it: `read_stage` is
#: `named = newest.name.split(".", 2)[1] if newest.name.startswith("log.") else newest.stem`, so
#: `log.reviewSlabClip` resolves to `reviewSlabClip` through the first branch and
#: `reviewSlabClip.log` resolves to `reviewSlabClip` through the second - the same tool either
#: way - and `mesh_runner._output_mark` globs both spellings (`*.log`, `*/*.log`, `log.*`,
#: `*/log.*`). The trap that claim half-remembered is the one `read_stage` already handles and
#: names: the STEM of `log.reviewSlabClip` is "log", which is exactly why that branch does not use
#: the stem. So this name is consistency with the chain's other logs and nothing turns on it.
#: WHAT DOES TURN ON SOMETHING is that the stage is registered in `mesher_stage._TOOLS`, under
#: whichever of the two spellings the file carries: without that entry `read_stage` returns None
#: and the live line keeps the clock it had.
SLAB_CLIP_LOG = "log.reviewSlabClip"
SLAB_CLIP_TASK = "review_slab_clip_task.json"
SLAB_CLIP_ANSWER = "review_slab_clip_answer.json"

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


def review_volume(workspace, *, region: str = READ_VOLUME_REGION,
                  cell_set: str | None = None) -> str | None:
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

    `cell_set` IS THE ONE THING foamToVTK'S LAYOUT DOES NOT ANSWER ON ITS OWN. With `-cellSet
    <name>` the tool names the time directory after the SET - `VTK/fluid/coolant_slab_0` where a
    full export leaves `VTK/fluid/<case>_0` - so both shapes are `<stem>_<n>` and `newest_time`
    reads either. What it CANNOT do is tell them apart: `time_index` ties both at 0 and the
    tie-break is ASCII name order, which is the "alphabetical luck" its own peer complains about.
    Naming the set makes the answer a question of what was asked for. The default stays "whatever
    the newest finished export is", which is every other caller.
    """
    from meshpipeline.engines.foam_export_times import (
        newest_time,
        prefer_finished,
        time_index,
    )

    ws = Path(workspace)
    region_dir = ws / "VTK" / region
    if not region_dir.is_dir():
        return None
    if cell_set:
        named = [p for p in region_dir.iterdir()
                 if p.is_dir() and p.name.startswith(f"{cell_set}_")]
        times = prefer_finished(named)
        latest = max(times, key=lambda d: (time_index(d.name), d.name)) if times else None
    else:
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
            budget_left_s: float | None, out: dict, fluid_cells: int = 0,
            thin_axis: int | None = None, seconds: dict | None = None) -> None:
    """The coolant's cells, so the region obligation this engine never waives can be met.

    AS A SLAB WHEN THE WHOLE OF IT COULD NEVER BE PUBLISHED, and the decision is made HERE rather
    than after the export because that is the only place it saves anything. `_slab_direct` returns
    False for every reason including "the whole interior fits", and then this exports the whole
    interior exactly as it always did.
    """
    from meshpipeline.engines.foam_export_times import (
        EXPORT_TIMEOUT_S,
        VOLUME_SKIP_ABOVE_CELLS,
        VTM_SUFFIX,
        finished_export,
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

    # THE SLAB FIRST, because a slab cut from a cellSet is the whole interior NOT being written.
    # Everything above this line still applies to it: it is the same region, the same budget and
    # the same disk, and it runs the same two tools under the same guarded child process.
    t_direct = time.monotonic()
    try:
        if _slab_direct(ws, out, bashrc=bashrc, fluid_cells=int(fluid_cells or 0),
                        thin_axis=thin_axis, allow=allow, seconds=seconds):
            _drop_unread_volumes(ws, found, out)
            return
    except Exception:                        # noqa: BLE001 - a built mesh is never lost to this
        out["volume_slab_route_why"] = (
            "cutting the slab as a cellSet raised, so the whole interior was exported and cut "
            "afterwards instead - see the run's log")
        logger.warning("%s: the direct slab export failed (non-fatal)", WHO, exc_info=True)
        _drop_slab_set_file(ws)
        # ...but NEVER the export itself once it has been PUBLISHED, and the run is finished with
        # it either way. Unlinking a path the report still carries is job 0ff6f9e5 exactly:
        # `manifest._published_volume` then publishes None over it and the review refuses for want
        # of an artifact that was written and then deleted. The publication is the last thing
        # `_slab_direct` does, so a raise after it is a raise about a slab that is on the disk.
        if out.get("volume_is_slab"):
            _drop_unread_volumes(ws, found, out)
            return
        _drop_slab_set_export(ws)
    allow = max(0.0, allow - (time.monotonic() - t_direct))
    if allow <= 0.0:
        out["volume_why"] = (
            "the run's budget was spent before the whole interior could be exported, so it was "
            "not attempted (see volume_slab_route_why for what the slab route spent it on)")
        logger.error("%s: %s", WHO, out["volume_why"])
        _drop_unread_volumes(ws, found, out)
        return

    try:
        out["volume"] = export_volume(ws, bashrc=bashrc, timeout=allow)
    except Exception:                        # noqa: BLE001 - a built mesh is never lost to this
        logger.warning("%s: the interior export failed (non-fatal)", WHO, exc_info=True)
    if out.get("volume"):
        # THE ONE FILE THE RESOLVER ANSWERED WITH, not a sum over the region tree. This used to be
        # `sum(... glob(f"*/{_INTERNAL}"))`, which on any workspace holding two time directories -
        # a re-run, an export that died partway, a fixture - priced the published artifact as the
        # two of them added together, and `_slab`'s whole trigger is that number against a ceiling.
        #
        # GUARDED, because NOTHING wraps this pass: `review_aids` has no try around `_volume` and
        # `runner._run_bodyfit_local` has none around `review_aids`, and `write_report` runs after
        # both - so an OSError between the resolver's `is_file()` and this `stat()` would lose the
        # report of a finished mesh for a number about a picture of it.
        try:
            out["volume_bytes"] = int((ws / out["volume"]).stat().st_size)
        except OSError:
            logger.warning("%s: could not size %s after the export", WHO, out["volume"],
                           exc_info=True)
        # SAY SO WHEN THE EXPORT NEVER FINISHED WRITING, because this route publishes it anyway.
        #
        # `review_volume` -> `foam_export_times.prefer_finished` prefers a finished time directory
        # and FALLS BACK to an unfinished one, by its own argued design: there is nothing after
        # this export to fall back to, so refusing an unmarked file would cost the interior itself
        # rather than cost time. The branch below has the full reading. What was missing is that
        # the report said nothing either way, so a truncated `internal.vtu` and a complete one
        # arrived in it looking identical - and the half-written case is the one that is on
        # record: a run whose last .vtp stopped mid-base64 was read as the newest time, came back
        # unparseable, and the job terminated "delivered with the review inconclusive" on a mesh
        # that had passed every gate (`foam_exec.NO_FIELD_TIME`'s four-row measurement).
        #
        # ADDITIVE AND GUARDED. It names a state, it does not refuse one: every reader of this
        # path is already inside a try/except, so a reviewer gets the same artifact they get
        # today and the report now carries why it may not open.
        try:
            if not finished_export((ws / out["volume"]).parent):
                out["volume_unfinished"] = True
                out["volume_unfinished_why"] = (
                    f"{out['volume']} has no {VTM_SUFFIX} beside it, so foamToVTK did not finish "
                    f"writing it - it is published because there is no second copy of the "
                    f"interior to publish instead, and it may not open")
                logger.warning("%s: %s", WHO, out["volume_unfinished_why"])
        except OSError:
            logger.warning("%s: could not check whether %s finished writing", WHO, out["volume"],
                           exc_info=True)
    else:
        # OUTSIDE THE `if`, like the drop below.
        #
        # WHAT THIS BRANCH IS, CORRECTED. It used to say "`review_volume` rejects a time directory
        # with no `.vtm` beside it (`foam_export_times.prefer_finished`), so a falsy answer is
        # EXACTLY the case where foamToVTK was killed partway". That is the opposite of what
        # `prefer_finished` does - `return finished or list(time_dirs)` - and it was driven:
        # with only `VTK/fluid/case_0/internal.vtu` and no marker beside it, `review_volume(ws)`
        # answers that path. So a falsy answer here is NO time directory at all, and a half-written
        # export reaches the `if` above rather than this branch.
        #
        # AND THAT FALLBACK IS DELIBERATE ON THIS ROUTE, unlike the slab's. `prefer_finished`'s own
        # docstring argues it: made a precondition, a readable `internal.vtu` whose marker went
        # missing for any other reason leaves the review with no interior where today it has one.
        # The difference is what refusing costs. The slab route has somewhere to fall back TO - the
        # whole interior, exported the old way - so there a missing marker costs time; here there
        # is nothing after it, so refusing would cost the interior itself. What this pass adds
        # instead is that an unmarked file is PUBLISHED AND SAID SO (`volume_unfinished` above),
        # because every reader of it is already inside a try/except and a truncated picture of a
        # mesh is never the mesh.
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

    BOTH SHAPES OF `bbox`, because the one the product writes was the one this could not read.
    `_surface` stores `out["bbox"]` as `list(gmsh.model.getBoundingBox(-1, -1))` - a 6-element
    LIST in `(xmin, ymin, zmin, xmax, ymax, zmax)` order - and this asked it for `.get("lo")`,
    which on a list raises AttributeError. The call is OUTSIDE `_slab`'s try, nothing wraps
    `review_aids` in `runner._run_bodyfit_local`, and `write_report` comes after it, so that
    AttributeError would have lost the report of a finished mesh. It was unreachable only because
    the caller always passes an int. The dict shape is kept because it is the one this function's
    own tests use, and reading both costs three lines.
    """
    if thin_axis in (0, 1, 2):
        return int(thin_axis), "the plan's streamwise axis (the one across_axis and depth_axis leave)"
    lo: list | None
    hi: list | None
    if isinstance(bbox, (list, tuple)) and len(bbox) == 6:
        lo, hi = list(bbox[:3]), list(bbox[3:])
    else:
        _d = bbox if isinstance(bbox, dict) else {}
        lo, hi = _d.get("lo"), _d.get("hi")
    if lo and hi and len(lo) == 3 and len(hi) == 3:
        spans = [float(hi[k]) - float(lo[k]) for k in range(3)]
        return int(max(range(3), key=lambda k: spans[k])), (
            "the longest extent of the mesh, because no streamwise axis was passed in")
    return 0, "x, because neither an axis nor a bounding box was available"


def _slab_ceiling_bytes() -> int:
    """The home side's HARD refusal, which is not the same number as the budget.

    `build_backend` sets `volume = None` above `VOLUME_READ_CEILING_BYTES` and says so in a log
    nobody on the mesher reads - that silent None is the original defect. `_slab_budget_bytes` is
    70% of it, aimed well under rather than at it because the figure the aim is made with is an
    estimate. A file whose size has been READ OFF THE DISK is not an estimate, so the band between
    the two is the one place a measured overshoot is published rather than thrown away: the worker
    can open it, and the report carries the number and the log carries a warning.
    """
    from meshpipeline.sandbox.render_adapter import VOLUME_READ_CEILING_BYTES

    return int(VOLUME_READ_CEILING_BYTES)


def _slab_clip_allow(budget_left_s: float | None) -> float:
    """How long the clip child may run - the ONE bound on it, now that it is a child.

    THE SAME PAIR `_volume` GIVES THE EXPORT, in this same pass, for this same artifact:
    `min(EXPORT_TIMEOUT_S, what is left of the run)`. That ceiling is stated once, in
    `foam_export_times.EXPORT_TIMEOUT_S`, and its own note says why it is taken this way - "A
    CEILING AND NOT A BUDGET ... the machine's own life is derived from the run's budget
    (adapters/mesh_execution/gce_vm.lifetime_seconds) and an export allowed its own 7,200 s after
    a chain that had already spent the budget is an export that finishes after the VM is deleted".
    A clip of the file that export wrote is the same transaction with the same deadline.

    None IS UNBOUNDED BY THE RUN AND NOT UNBOUNDED, which is the whole point of returning a float.
    Every caller outside the pipeline - the tests, a reader of a finished workspace - has no run to
    be bounded by, and still gets the ceiling; the pipeline passes what `review_aids` has left.
    """
    from meshpipeline.engines.foam_export_times import EXPORT_TIMEOUT_S

    if budget_left_s is None:
        return float(EXPORT_TIMEOUT_S)
    return min(float(EXPORT_TIMEOUT_S), max(0.0, float(budget_left_s)))


def _set_size_from(text: str, name: str) -> int | None:
    """How many cells `topoSet` put in the set, off its own log, or None if it never said.

    THE LAST ONE, because a dict with several actions prints one line each and only the final
    state of this set is its size. Read rather than estimated: it is the exact count of the cells
    the export will write, before anything is written, which is the whole reason the box can be
    aimed at a byte budget at all.
    """
    import re

    hits = re.findall(SLAB_SET_SIZE_RE.format(name=re.escape(name)), text or "")
    return int(hits[-1]) if hits else None


def _vtu_cells(path: Path) -> int | None:
    """How many cells the WRITTEN file says it holds, off its own header, or None if it does not.

    THE PUBLISHED COUNT COMES FROM HERE AND NOT FROM `topoSet`'S LOG, and the difference is a count
    against a claim. `_set_size_from` reads how many cells were put in the SET - true when topoSet
    printed it, and still printed in a log sitting beside a file that was killed at 60% of its
    bytes. `volume_slab_cells` is narrated to a reviewer as the cells they are looking at, so it
    is read off the artifact the reviewer opens: a number that cannot outlive the bytes it
    describes. It is NOT what offers the region - `grep -rn volume_slab_cells src/` is this module
    and nothing else, and `render_adapter.expand_region_targets` decides on `volume_available`,
    which `build_backend` derives from the file's own existence and size.

    THE TWO AGREE WHEN NOTHING IS WRONG - probed, the .vtu's cell count IS the cellSet's size,
    exactly - which is what makes reading the file cheap rather than redundant: it costs one
    64 KiB read and it is the only check that the export finished with the cells in it.

    AND BOTH ROUTES READ IT, since 2026-12-14. `_slab` used to publish the clip child's in-memory
    count, which is the one number a part-written save cannot contradict; it reads the written
    file here too now, for the same reason stated the same way. The two writers quote the header
    differently and `SLAB_VTU_CELLS_RE` carries that measurement.
    """
    import re

    try:
        with open(path, "rb") as fh:
            head = fh.read(SLAB_VTU_HEAD_BYTES)
    except OSError:
        logger.warning("%s: could not read %s to count the cells it holds", WHO, path,
                       exc_info=True)
        return None
    m = re.search(SLAB_VTU_CELLS_RE, head)
    return int(m.group("n")) if m else None


def _slab_bounds(ws: Path, out: dict) -> tuple[list[float], list[float], str] | None:
    """The coolant's extent in metres, which is what the slab's box is cut out of.

    THE CLIP ROUTE READ THIS OFF THE FILE IT WAS CLIPPING (`pv.read(...).bounds`) and the whole
    point here is that no such file exists, so it comes from the mesh instead. Two sources, in
    order, and the report says which was used:

    THE COOLANT'S OWN, from the boundary index `runner` writes beside every delivered region
    before this pass runs. Its `meta.json` carries the min/max of that region's boundary-face
    CENTROIDS, so it falls half a cell short of the true extent at each end - 8.2 um on this
    route's 16.43 um floor cell, 0.015% of the plate's 55 mm streamwise span, which is finer than
    the thickness arithmetic's own resolution and is padded over on the other two axes anyway.
    Reading one small JSON is the whole cost; `measure.py`'s readers would re-read the region's
    entire points file to answer the same question.

    THE REVIEW SURFACE'S, second, which is EVERY region's and not the coolant's. `_surface` stores
    `gmsh.model.getBoundingBox(-1, -1)` over the whole model, so on a cold plate it is the METAL's
    box: the slab stays sized by the measured cell count either way, but it is centred on the
    plate rather than on the channels, and how far apart those two centres are is UNMEASURED on
    the real part. It is also the bbox of a DECIMATED triangle budget. Said in the report, not
    hidden.
    """
    import json

    pm = ws / "constant" / READ_VOLUME_REGION / "polyMesh"
    try:
        from meshpipeline.render.boundary_index import index_dir

        meta = index_dir(pm) / "meta.json"
        if meta.is_file():
            got = (json.loads(meta.read_text(encoding="utf-8")) or {}).get("bbox") or {}
            lo, hi = got.get("min"), got.get("max")
            if lo and hi and len(lo) == 3 and len(hi) == 3:
                return ([float(v) for v in lo], [float(v) for v in hi],
                        f"the {READ_VOLUME_REGION} region's own boundary index "
                        "(constant/<region>/polyMesh/boundaryIndex/meta.json), which is the "
                        "min/max of its boundary-face centroids")
    except Exception:                        # noqa: BLE001 - the surface's bbox is the fallback
        logger.warning("%s: the %s region's boundary index gave no bounds for the slab box", WHO,
                       READ_VOLUME_REGION, exc_info=True)

    bbox = out.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 6:
        return ([float(v) for v in bbox[:3]], [float(v) for v in bbox[3:]],
                "the review surface's gmsh bounding box, which covers EVERY delivered region and "
                "not the coolant alone, so the slab is centred on the whole part")
    return None


def _slab_box(lo, hi, *, axis: int, keep: float) -> tuple[list[float], list[float]]:
    """The box for a slab that keeps `keep` of the thin axis's span, through the middle.

    THE SAME GEOMETRY THE CLIP ROUTE CUT, which is why the keys it records mean the same thing:
    the two axes it is not thin along span the whole part, so the cut crosses every channel and
    the fin between them, and the thin one is centred so it crosses the part rather than taking an
    end off it. What differs is only that this box is handed to `boxToCell` instead of to
    `clip_box`, and `boxToCell` takes a cell when its CENTRE is inside - which is the same whole-
    cell semantics `crinkle=True` was asked for, got for nothing this way round.
    """
    box_lo, box_hi = [float(v) for v in lo], [float(v) for v in hi]
    for k in (0, 1, 2):
        if k == axis:
            continue
        pad = max((box_hi[k] - box_lo[k]) * SLAB_BOX_PAD, SLAB_BOX_PAD_FLOOR_M)
        box_lo[k] -= pad
        box_hi[k] += pad
    span = float(hi[axis]) - float(lo[axis])
    half = max(span * float(keep), span * 1e-6, SLAB_BOX_PAD_FLOOR_M) / 2.0
    mid = (float(lo[axis]) + float(hi[axis])) / 2.0
    box_lo[axis], box_hi[axis] = mid - half, mid + half
    return box_lo, box_hi


def _write_slab_set(ws: Path, box_lo, box_hi, *, bashrc: str,
                    timeout: float | None) -> int | None:
    """Cut the cellSet with topoSet and answer with its size, or None if it is not usable.

    CHECKED ON DISK AND NOT ON THE EXIT CODE, in both directions. The size comes off the log
    because that is the only place it is stated before an export; the FILE is then checked where
    `foamToVTK -region fluid -cellSet` demands it, because the one way this route fails
    catastrophically is a set written to `constant/polyMesh/sets/` instead of
    `constant/<region>/polyMesh/sets/` - probed: the export FOAM-FATALs on `cannot find file`
    after creating two empty directories, which a glob for what landed then reads as an export
    that died.

    `dicts.box_to_cell_set` IS REUSED AS IT STANDS, including the `location "system"` its FoamFile
    header carries while the file goes to `system/<region>/`. That mismatch is already proven
    harmless in this image by the layer pass: `dicts.add_layers_only` writes the same header to
    `system/<region>/snappyHexMeshDict` and the sweep that measured 4 graded layers at 100%
    extrusion ran off it. OpenFOAM reads `location` as a note, not as a path.
    """
    from meshpipeline.engines.bodyfit import dicts
    from meshpipeline.engines.bodyfit.plan import Box
    from meshpipeline.engines.bodyfit.runner import _run

    try:
        body = dicts.box_to_cell_set(Box(name=SLAB_SET, lo=tuple(box_lo), hi=tuple(box_hi)))
    except ValueError:
        logger.warning("%s: the slab box %s..%s is not an ordered box, so no set was cut", WHO,
                       box_lo, box_hi, exc_info=True)
        return None
    dict_path = ws / "system" / READ_VOLUME_REGION / SLAB_SET_DICT
    dict_path.parent.mkdir(parents=True, exist_ok=True)
    dict_path.write_text(body, encoding="utf-8")

    rc, text = _run(ws, SLAB_SET_ARGV, SLAB_SET_LOG, bashrc=bashrc,
                    timeout=None if timeout is None else int(timeout))
    size = _set_size_from(text, SLAB_SET)
    if rc != 0 or size is None:
        logger.warning("%s: %s exited %d and said %s about %s; %s has what it printed", WHO,
                       SLAB_SET_ARGV[0], rc, "no size" if size is None else f"size {size}",
                       SLAB_SET, SLAB_SET_LOG)
        return None
    on_disk = ws / "constant" / READ_VOLUME_REGION / "polyMesh" / "sets" / SLAB_SET
    if not on_disk.is_file():
        logger.warning("%s: %s said %s is %d cells but wrote no %s, which is where "
                       "foamToVTK -region %s -cellSet reads it from", WHO, SLAB_SET_ARGV[0],
                       SLAB_SET, size, on_disk, READ_VOLUME_REGION)
        return None
    return size


def _export_slab_set(ws: Path, *, bashrc: str, timeout: float | None) -> str | None:
    """Export the cellSet alone, and answer with the FINISHED file it landed, or None.

    STILL NEVER READS THE EXIT CODE TO DECIDE WHAT IT GOT, exactly like `export_volume`: it globs
    for what landed, under the set's own name so the answer cannot be another export's tree.

    BUT THE `.vtm` FINISHED MARKER IS A PRECONDITION HERE, WHICH IS NOT WHAT IT IS ANYWHERE ELSE.
    `foam_export_times.prefer_finished` prefers the finished time directories and FALLS BACK to the
    unfinished ones, deliberately - "a readable internal.vtu whose marker is missing for any reason
    at all would leave the review with no surface where today it has one" - and that is right for a
    caller whose alternative is nothing at all. THIS caller's alternative is a route that measures
    instead of predicting. Without the precondition, an export stopped partway (rc -9 on the stall
    watch, a part-written `internal.vtu`, no `<SET>_0.vtm` beside it) resolves, gets PUBLISHED as
    the review's interior, and is narrated with topoSet's cell count - a number about a file that
    was never finished - while both the clip route and the whole-interior export are skipped. The
    marker IS written by a successful run of this argv (probed: `<SET>_0.vtm` and
    `<SET>.vtm.series` both land), so requiring it costs a working export nothing.

    `prefer_finished` IS LEFT ALONE. The precondition belongs to this route and is applied here,
    not in the resolver every other caller shares.
    """
    from meshpipeline.engines.bodyfit.runner import _run
    from meshpipeline.engines.foam_export_times import VTM_SUFFIX, finished_export

    rc, _text = _run(ws, SLAB_EXPORT_ARGV, SLAB_EXPORT_LOG, bashrc=bashrc,
                     timeout=None if timeout is None else int(timeout))
    if rc != 0:
        logger.warning("%s: %s -cellSet %s exited %d; %s has what it printed", WHO,
                       SLAB_EXPORT_ARGV[0], SLAB_SET, rc, SLAB_EXPORT_LOG)
    hit = review_volume(ws, cell_set=SLAB_SET)
    if hit is not None and not finished_export((ws / hit).parent):
        logger.warning("%s: %s -cellSet %s left %s with no %s%s beside it, so it never finished "
                       "writing; it is not published", WHO, SLAB_EXPORT_ARGV[0], SLAB_SET, hit,
                       (ws / hit).parent.name, VTM_SUFFIX)
        return None
    return hit


def _drop_slab_set_file(ws: Path) -> int:
    """Take the cellSet's own labelList off the disk. Returns the bytes freed.

    IT IS NOT SMALL AND NOTHING READS IT AGAIN. topoSet writes the set as an ascii labelList of
    every selected cell under `constant/<region>/polyMesh/sets/` - order 8-11 B a cell, so about
    0.2-0.3 GB at the 23.8 M cells of the delivered run's slab.

    AND IT IS THE BUNDLE'S `members` THAT WOULD CARRY IT HOME, not `must_contain`. This said
    `must_contain` is "a two-star pattern over the region's polyMesh, so every byte of it would be
    archived", and that is the wrong mechanism twice over: `must_contain` is
    ("*/*/polyMesh/points", "*/*/polyMesh/faces", "*/*/polyMesh/owner", "*/*/polyMesh/neighbour") -
    four specific files - and `bundled_delivery.verify_archive` (:397-403) uses it for ONE thing,
    refusing an archive that carries none of them. It decides nothing about what goes in. What
    does is `spec.deliverable.members`, whose first entry is `M("constant", kind="dir")`:
    `build_bundle` calls `tarfile.add` on that directory and `add` recurses by default, so
    everything under `constant/<region>/polyMesh/sets/` is in the customer's archive, uploaded and
    handed to them as part of their mesh. This engine declares no `packed_only`, so nothing drops
    it afterwards either. The export has already read it by the time this runs, and nothing after
    this pass opens a mesh.

    BY NAME AND NEVER THE DIRECTORY, because `sets/` is not this pass's to empty.
    """
    p = ws / "constant" / READ_VOLUME_REGION / "polyMesh" / "sets" / SLAB_SET
    try:
        if p.is_file():
            freed = p.stat().st_size
            p.unlink()
            return int(freed)
    except OSError:
        logger.warning("%s: could not drop %s after the slab export", WHO, p, exc_info=True)
    return 0


def _drop_slab_set_export(ws: Path) -> int:
    """Take a FAILED direct slab's output off the disk, so the full export runs on a clean tree.

    THE TIE IS WHY. `newest_time` scores a time directory by the trailing `_<n>` and breaks a tie
    on ASCII name order, and a direct attempt leaves `VTK/fluid/coolant_slab_0` while the full
    export writes `VTK/fluid/<case>_0` - both index 0, and "coolant_slab_0" sorts after any case
    name beginning with a..b. So a part-written slab left beside a good full export would BE the
    published volume, and `_volume`'s own size reading would be of the wrong file. It is cheaper to
    delete a failed attempt than to teach every reader which one to prefer.
    """
    import shutil

    freed = 0
    region_dir = ws / "VTK" / READ_VOLUME_REGION
    if region_dir.is_dir():
        for p in sorted(region_dir.glob(f"{SLAB_SET}_*")):
            try:
                if p.is_dir():
                    freed += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                    shutil.rmtree(p, ignore_errors=True)
                elif p.is_file():
                    freed += p.stat().st_size
                    p.unlink()
            except OSError:
                logger.warning("%s: could not drop %s after a failed slab export", WHO, p,
                               exc_info=True)
    for stray in (region_dir / f"{SLAB_SET}.vtm.series",):
        try:
            if stray.is_file():
                freed += stray.stat().st_size
                stray.unlink()
        except OSError:
            logger.warning("%s: could not drop %s", WHO, stray, exc_info=True)
    return int(freed)


def _drop_clip_slab(ws: Path) -> int:
    """Take a part-written CLIP slab off the disk. Returns the bytes freed.

    A CHILD THAT WAS KILLED MID-`save` LEAVES BYTES, and that is the one thing a child adds that
    an in-process clip did not have: `subprocess.run(timeout=)` kills the clip wherever it had got
    to, and pyvista's `save` is not atomic. Nothing RESOLVES this path - it is published by name
    and only once the child has said it finished, and `SLAB_DIR` is deliberately outside
    `VTK/<region>/` so `foam_export_times.newest_time` cannot reach it - so this is not about a
    resolver picking up a truncated file. It is about what the truncated file costs anyway:
    `return_scope.OPTIONAL_GLOBS` is ("VTK/**/internal.vtu",) and matches it, so it is a candidate
    for the customer's archive, and on a plate-sized interior it is hundreds of megabytes of the
    disk a run can still die on.

    THE DIRECTORY GOES WITH IT, unlike `_drop_slab_set_file`'s named unlink: `VTK/coolant_slab` is
    this function's own, made by the clip and holding nothing else.
    """
    import shutil

    d = ws / SLAB_DIR
    freed = 0
    try:
        if d.is_dir():
            freed = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            shutil.rmtree(d, ignore_errors=True)
    except OSError:
        logger.warning("%s: could not drop %s after a failed clip", WHO, d, exc_info=True)
        return 0
    return int(freed)


def _slab_direct(ws: Path, out: dict, *, bashrc: str, fluid_cells: int, thin_axis: int | None,
                 allow: float | None, seconds: dict | None = None) -> bool:
    """Export the slab as a cellSet instead of exporting the whole interior and clipping it.

    True when a slab was PUBLISHED. False means "the whole interior still has to be exported", and
    every False says why in `volume_slab_route_why` - a review artifact is never worth failing a
    finished mesh over, so the clip route behind this is the fallback and not the dead branch.

    THE ARITHMETIC IS THE CLIP ROUTE'S, WITH ONE SUBSTITUTION. There `keep` is
    `budget / size`, where `size` is the bytes of a file already on the disk. Here the file does
    not exist, so `size` is `fluid_cells * EXPORT_BYTES_PER_CELL`. On the delivered 69,313,632-cell
    run the two agree to four digits - 902,089,932 / (35,253,389 x 72.75) = 0.351735 against the
    0.351713 the clip route computed from the measured 2,564,845,486 B - because the constant IS
    that run's bytes over that run's cells. The cube-root floor below it is the clip route's too,
    and on that run it never binds (0.0061).

    AND THEN IT IS MEASURED, which the clip route could not do. `topoSet` prints the set's size,
    so how many cells that box actually holds is known before a byte is exported - and on the
    delivered run that number is 1.9x what an even spread predicts (67.4% of the fluid's cells in
    35.17% of the streamwise span). So the first box is a probe, the size it reports re-aims it,
    and nothing is exported until the count times the measured bytes a cell fits what a review
    worker can open - the same number the file is measured against after the export, for the reason
    the loop below gives.
    """
    budget = _slab_budget_bytes()
    cells = int(fluid_cells or 0)
    if cells <= 0:
        # NOT A FAILURE AND NOT A GUESS EITHER. `report["zones"]` is read off the `cellZones` FILE
        # and can come back as `{"why": ...}`, and the caller's summed `cells` is every region's -
        # on a cold plate about 2x the coolant's, which would size a slab for a mesh twice the
        # size of the one being cut. With no per-region count there is nothing to aim with, so the
        # whole interior is exported and the clip route measures it, as it always did.
        out["volume_slab_route_why"] = (
            "the coolant's own cell count was not passed in (report['zones'] carries it per zone), "
            "and the slab's box is sized from it, so the whole interior was exported and cut "
            "afterwards instead")
        return False
    full = float(cells) * EXPORT_BYTES_PER_CELL
    if full <= budget:
        # THE WHOLE INTERIOR FITS, so publishing a slab of it would throw away cells for nothing.
        # Predicted with the FULL export's measured bytes a cell and not the slab's, because that
        # is the file this is a prediction about.
        #
        # AND THIS IS THE ONE BRANCH A COUNT THAT IS TOO LOW CAN REACH WRONGLY. `fluid_cells` is
        # the coolant's own count as the caller read it, and `runner._run_bodyfit_local` says
        # where it can be a FLOOR rather than a count (a plan with layers: `report["zones"]` is
        # read before the split and the layer pass extrudes into the fluid afterwards). Taken
        # here, this exports the whole interior - and `_slab` then sizes THAT FILE, off the disk,
        # and cuts a slab out of it if it does not fit, which is exactly what this engine did
        # before the direct route existed. So the cost of an under-count is the old route's cost
        # and never a wrong publication; everywhere else in this function the count is a starting
        # box that `topoSet` then measures.
        out["volume_slab_route_why"] = (
            f"the coolant's whole interior is about {full:,.0f} B over {cells:,} cells, inside the "
            f"{budget:,} B a review worker can open, so all of it is exported rather than a slab "
            "of it")
        return False
    if not bashrc:
        out["volume_slab_route_why"] = NO_BASHRC_WHY
        return False

    bounds = _slab_bounds(ws, out)
    if bounds is None:
        out["volume_slab_route_why"] = (
            "neither the coolant's boundary index nor the review surface gave a bounding box, and "
            "a cellSet is cut with a box in metres, so the whole interior was exported and cut "
            "afterwards instead")
        logger.warning("%s: %s", WHO, out["volume_slab_route_why"])
        return False
    lo, hi, bounds_why = bounds
    # THE BOUNDS THE BOX IS CUT FROM, not `out["bbox"]`, so that when no axis was passed in the
    # longest-extent fallback measures the same thing the box does. They are the same object on
    # the fallback path and the COOLANT's rather than the whole part's on the first one.
    axis, axis_why = _thin_axis_of(list(lo) + list(hi), thin_axis)

    started = time.monotonic()

    def _left() -> float | None:
        return None if allow is None else max(0.0, float(allow) - (time.monotonic() - started))

    # THE AIM AND THE CEILING, AND A SLAB IS JUDGED AGAINST THE CEILING AT BOTH ENDS. `budget` is
    # where the box is AIMED - 70% of the ceiling, because the only thing there is to aim with
    # before anything is written is `SLAB_BYTES_PER_CELL`, an estimate off a 1,200-cell probe.
    # `ceiling` is the home side's HARD refusal (`render_adapter.build_backend` sets
    # `volume = None` above it), and it is the one question that decides whether a reviewer can
    # open the file at all - so it is what a slab is accepted or refused against, before the cut
    # and after it.
    #
    # THEY USED TO DISAGREE, and the asymmetry threw publishable slabs away. This loop accepted
    # only `want <= budget`, with no slack whatever, while the post-export gate below publishes
    # anything up to the ceiling - 1.43x the aim - and records the overshoot in
    # `volume_over_budget_bytes`. So a slab PREDICTED one byte over the aim was abandoned, after
    # paying for up to three full-region `boxToCell` walks, where an identical slab MEASURED at
    # 1.42x the aim was published. On the delivered run's own cell distribution that is the
    # ordinary case rather than a corner: the first box comes back about 1.9x as full as an even
    # spread predicts, each re-aim converges FROM ABOVE (it assumes the cells it is dropping are
    # spread evenly inside the box, when they are bunched at the middle), and three attempts of a
    # loop with zero slack end in a fallback that pays the 506.4 s whole-region export and the
    # ~2,290 s clip on top of the walks it just paid for. That turns the saving into a loss.
    #
    # Both ends now read `_slab_ceiling_bytes()`, so a slab the post-export gate would publish is
    # never refused before it is cut. The aim is still what the box is SIZED from, so an accepted
    # first cut normally lands well under the ceiling; only a prediction past the ceiling is
    # re-aimed, and it is re-aimed at the aim rather than at the ceiling so the next attempt has
    # the estimate's own error margin under it.
    ceiling = _slab_ceiling_bytes()
    floor = 2.0 / max(1.0, float(cells)) ** (1.0 / 3.0)
    keep = min(1.0, max(budget / full, floor))
    tries: list[dict] = []
    size: int | None = None
    took: tuple[list[float], list[float]] | None = None
    set_t = time.monotonic()
    for _attempt in range(SLAB_SET_ATTEMPTS):
        spare = _left()
        if spare is not None and spare <= 0.0:
            break
        box_lo, box_hi = _slab_box(lo, hi, axis=axis, keep=keep)
        size = _write_slab_set(ws, box_lo, box_hi, bashrc=bashrc, timeout=spare)
        took = (box_lo, box_hi)
        tries.append({"keep": round(keep, 6), "cells": size,
                      "predicted_bytes": None if not size else int(size * SLAB_BYTES_PER_CELL)})
        if not size:
            size = None
            break
        want = float(size) * SLAB_BYTES_PER_CELL
        if want <= ceiling:
            break
        # RE-AIMED FROM THE MEASUREMENT, not from a model of the mesh, and re-aimed at the AIM and
        # not at the threshold it just failed: a box cut to land exactly on the ceiling has the
        # estimate's error either side of it. `budget / want` is the factor this set has to come
        # down by; applied to the span it assumes the cells are spread evenly WITHIN the box, which
        # over-states how many a thinner box loses when they are bunched at the middle - so this
        # converges from above and may need the third attempt.
        keep = max(keep * (budget / want), floor)
        size = None
    if seconds is not None:
        seconds["slab_set"] = round(time.monotonic() - set_t, 1)
    out["volume_slab_tries"] = tries
    if not size or took is None:
        _drop_slab_set_file(ws)
        out["volume_slab_route_why"] = (
            f"topoSet could not cut a slab of the coolant that fits the {ceiling:,} B a review "
            f"worker can open in {SLAB_SET_ATTEMPTS} attempts ({tries}, aimed at {budget:,} B), so "
            "the whole interior was exported and cut afterwards instead")
        logger.warning("%s: %s", WHO, out["volume_slab_route_why"])
        return False

    spare = _left()
    if spare is not None and spare <= 0.0:
        _drop_slab_set_file(ws)
        out["volume_slab_route_why"] = (
            "the run's budget was spent cutting the slab's cellSet, so nothing was exported from "
            "it - the budget is the WALL of the machine this run was given (native_time.wall_for)")
        logger.error("%s: %s", WHO, out["volume_slab_route_why"])
        return False
    export_t = time.monotonic()
    hit = _export_slab_set(ws, bashrc=bashrc, timeout=spare)
    if seconds is not None:
        seconds["slab_export"] = round(time.monotonic() - export_t, 1)
    freed = _drop_slab_set_file(ws)
    if freed:
        out["volume_slab_set_bytes"] = freed
    if not hit:
        _drop_slab_set_export(ws)
        out["volume_slab_route_why"] = (
            f"foamToVTK -cellSet {SLAB_SET} landed no readable interior - see {SLAB_EXPORT_LOG} "
            "beside the mesh - so the whole interior was exported and cut afterwards instead")
        logger.warning("%s: %s", WHO, out["volume_slab_route_why"])
        return False

    got = int((ws / hit).stat().st_size)
    wrote = _vtu_cells(ws / hit)
    if wrote is None:
        # THE FILE DOES NOT SAY WHAT IT HOLDS, so nothing here can say it either. Every finished
        # export does say (`NumberOfCells='<n>'` in its opening `<Piece>`), so a file that does not
        # was cut off before its header was complete or is not the file this route wrote -
        # and publishing it would mean narrating topoSet's number over bytes nothing has counted.
        _drop_slab_set_export(ws)
        out["volume_slab_route_why"] = (
            f"the slab exported to {got:,} B but the file does not state its own cell count, which "
            "every finished export does in its opening <Piece> element, so what it holds is "
            "unknown and it was not published; the whole interior was exported and cut afterwards "
            "instead")
        logger.warning("%s: %s", WHO, out["volume_slab_route_why"])
        return False
    if wrote != size:
        # TOPOSET SAID ONE NUMBER AND THE FILE SAYS ANOTHER, which the probe says cannot happen -
        # the .vtu's cell count IS the cellSet's size, exactly. Worth a line when it does; the
        # FILE's number is what is published either way.
        logger.warning("%s: %s said the slab is %d cells and the exported file says %d; the "
                       "file's own number is what is published", WHO, SLAB_SET_ARGV[0], size,
                       wrote)
    if got > ceiling:
        # THE ESTIMATE WAS WRONG THE ONE WAY THAT COSTS SOMETHING. Published, this is the original
        # defect verbatim: `build_backend` would decline it and `expand_region_targets` would then
        # offer no region at all. So it goes, and the clip route - which measures instead of
        # predicting - gets the mesh. How wrong it had to be is whatever was left between the
        # prediction and the ceiling: the loop above accepts up to the ceiling, so a box accepted
        # near it needs only a small error to land past it, and that is the price of not refusing
        # slabs that fit. It is paid at most once a run, against the whole-region export and the
        # ~2,290 s clip the route exists to avoid.
        _drop_slab_set_export(ws)
        out["volume_slab_route_why"] = (
            f"the {wrote:,}-cell slab exported to {got:,} B, over the {ceiling:,} B a review "
            f"worker can open at all ({SLAB_BYTES_PER_CELL} B a cell predicted "
            f"{size * SLAB_BYTES_PER_CELL:,.0f} B for the {size:,} cells topoSet cut), so it was "
            "given up and the whole interior was exported and cut afterwards instead")
        logger.warning("%s: %s", WHO, out["volume_slab_route_why"])
        return False

    # PUBLISHED AT THE PATH foamToVTK WROTE, which every consumer of `mesh_paths.volume` already
    # follows: `finalize` lifts this key, `manifest._published_volume` asks only that it is a FILE
    # under the workspace, and `render_adapter.build_backend` stats it against its own ceiling.
    # Nothing downstream parses the shape of it - not the viewer, which draws regions out of
    # `render/boundary_index` and never opens this at all.
    #
    # AND ONE THING THAT IS NOT BETTER THAN BEFORE, said rather than left for the next reader:
    # `return_scope.OPTIONAL_GLOBS` is ("VTK/**/internal.vtu",) and matches this path as it matched
    # the clip route's. It gives files up LARGEST FIRST, so until now the 2.56 GB whole interior was
    # always given up before the slab. There is no larger candidate any more, so if the archive
    # ever does exceed its ceiling, the one interior is what goes - and `_published_volume` then
    # publishes None over it (job 0ff6f9e5's failure mode, written up in that guard). What makes
    # that rarer rather than worse is that the archive is now about 2.5 GB smaller to begin with,
    # which is most of why a prune would have fired at all.
    out["volume"] = hit
    out["volume_bytes"] = got
    out["volume_is_slab"] = True
    out["volume_slab_route"] = SLAB_ROUTE_SET
    # THE FILE'S OWN COUNT AND NOT topoSet'S, so this number cannot outlive the bytes it describes
    # - see `_vtu_cells`. `volume_slab_tries` above still carries what topoSet said each attempt.
    out["volume_slab_cells"] = int(wrote)
    out["volume_slab_set"] = SLAB_SET
    out["volume_slab_axis"] = axis
    out["volume_slab_axis_why"] = axis_why
    out["volume_slab_bounds_why"] = bounds_why
    # A SEPARATE KEY FROM `volume_full_bytes`, and the name says why: the clip route's figure is
    # the measured size of a file that is still on the disk and still named in `volume_full`.
    # There is no such file here - not writing it is the point - so this is the prediction the box
    # was aimed with, and calling it the same thing would make the report say a 2.5 GB file exists.
    out["volume_full_bytes_predicted"] = int(full)
    box_lo, box_hi = took
    # Recorded in `clip_box` order - (xlo, xhi, ylo, yhi, zlo, zhi) - because that is what the
    # clip route's `volume_slab_box` has always been, and one key that means two orders depending
    # on which route ran is a key nobody can read.
    out["volume_slab_box"] = [box_lo[0], box_hi[0], box_lo[1], box_hi[1], box_lo[2], box_hi[2]]
    out["volume_slab_route_why"] = (
        f"the slab was cut as a cellSet and exported on its own, so the coolant's whole interior - "
        f"about {full:,.0f} B over {cells:,} cells - was never written, never read back and never "
        "clipped. On job 93e92d71 writing it cost 506.4 s and reading it back to clip 23,766,801 "
        "of its cells cost about 2,290 s more, 38.6% of that chain between a customer's upload "
        "and their viewer")
    if got > budget:
        # MEASURED, SO IT IS NOT A GUESS ANY MORE. The budget is 70% of the ceiling because the
        # AIM is made with an estimate; this file's size was read off the disk, and the home side
        # refuses at the ceiling and not here. Said out loud in both places rather than published
        # quietly.
        out["volume_over_budget_bytes"] = got
        logger.warning("%s: the %d-cell slab exported to %d B, over the %d B it was aimed at but "
                       "inside the %d B a review worker can open", WHO, wrote, got, budget,
                       ceiling)
    out["volume_why"] = (
        f"{SLAB_WHY}. The whole interior would be about {full:,.0f} B over {cells:,} cells and was "
        f"NOT written; the slab published here is {wrote:,} cells and {got:,} B, cut as the "
        f"cellSet {SLAB_SET} thin along axis {axis} ({axis_why}) through the middle of "
        f"{bounds_why}")
    logger.info("%s: exported a %d-cell slab of the coolant directly (%d B, %d topoSet pass(es)), "
                "so the whole interior was never written", WHO, wrote, got, len(tries))
    return True


def _clip_child(task: dict) -> dict:
    """THE CLIP, in the process `_clip_in_child` starts for it. Never raises.

    WHY THERE IS A CHILD AT ALL is written at `SLAB_CLIP_US_PER_CELL`: one `clip_box` over
    23,766,801 cells held this interpreter for about 2,290 s, and the beacon that tells the
    waiting worker the machine is alive is a Python THREAD in that same interpreter
    (`runtime/mesh_runner._beacon`, started at mesh_runner.py:185, pulsing every
    `BEACON_EVERY_S` = 15 s and at least every `BEACON_PULSE_S` = 60 s). A VTK call holds the GIL
    for its whole length, so for 38 minutes nothing went out.

    THE BOX IS COMPUTED HERE AND NOT PASSED IN, which is the one place this departs from
    `cad/fluid_volume.run_bounded`'s shape, and it is forced: the box is cut from the file's own
    `bounds` and from the cell count, and BOTH are only known after `pv.read` - the call being
    moved out. The parent passes what the parent knows (the axis, the budget, the file's size on
    disk) and the arithmetic is unchanged from when it stood in `_slab`; the box it reaches comes
    back in the answer, so `volume_slab_box` still records what was actually cut.

    IT WRITES A LOG AS IT GOES, and that is not decoration. `mesh_runner._output_mark` reads the
    size and mtime of every `log.*` under the workspace and `_beacon` publishes `progress_at` from
    it, which `contracts/progress_clock` makes the job's PROGRESS as distinct from its pulse - so
    a line here is the difference between a worker that is told "alive" and one that is told
    "alive and moving". It is written BEFORE each long call rather than after it, so the mark moves
    at the start of the read, the start of the clip and the start of the save; nothing can move it
    from INSIDE a VTK call, and the pulse is what covers those gaps.
    """
    from pathlib import Path as _P

    log = _P(str(task["log"])) if task.get("log") else None

    def say(line: str) -> None:
        if log is None:
            return
        try:
            with log.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
        except OSError:
            pass                             # a log that cannot be written is never the failure

    try:
        from meshpipeline.sandbox.backend import pv

        src, dest = str(task["src"]), str(task["dest"])
        axis = int(task["axis"])
        budget, size = float(task["budget"]), float(task["size"])
        say(f"cutting a review slab out of {src} ({size:,.0f} B), thin along axis {axis}")
        got = pv.read(src)
        cells = int(getattr(got, "n_cells", 0) or 0)
        if cells <= 0:
            say("the interior read as no cells, so there is nothing to cut")
            return {"cells": 0, "slab_cells": 0}
        # HOW THICK, from the bytes rather than from a cell count: the file's own size over the
        # budget is the exact factor it has to come down by, and it needs no estimate at all.
        # The floor is what keeps the cut from being thinner than the cells it is cutting - a
        # clip narrower than one cell returns an empty mesh, which is a picture of nothing.
        keep = max(budget / size, 2.0 / max(1.0, float(cells)) ** (1.0 / 3.0))
        b = [float(v) for v in got.bounds]
        lo, hi = b[2 * axis], b[2 * axis + 1]
        span = hi - lo
        half = max(span * keep, span * 1e-6) / 2.0
        mid = (lo + hi) / 2.0
        box = list(b)
        box[2 * axis], box[2 * axis + 1] = mid - half, mid + half
        say(f"read {cells:,} cells; clipping to {box} (keeping {keep:.6f} of axis {axis})")
        # `crinkle=True` BECAUSE THE COUNT THE PARENT PUBLISHES IS NARRATED AS CELLS. A plain clip
        # cuts the cells it crosses and tetrahedralises them, so `volume_slab_cells` would be a
        # count of clip fragments. RE-MEASURED in this repo's own venv on 2026-12-14, on a
        # 40x40x40 (64,000-voxel) grid clipped to 1/20 of its z span: plain clip 54,400 cells,
        # every one VTK_TETRA; crinkled 4,800 cells, every one VTK_VOXEL; saved, 382,298 B against
        # 108,382 B, so whole cells store 3.53x smaller and the byte budget above is met with room
        # to spare.
        #
        # THE 19,200 AND 3,200 THIS USED TO QUOTE ARE NOT THAT MEASUREMENT, and nor is the
        # cross-reference they leaned on: `cfmesh_conjugate/native.py:1553` says a 1/20 slab of a
        # 64,000-cell grid "came back with 64,000 cells and the same mesh crinkled came back with
        # 6,400", which agrees with neither pair and is three merged planes of a different mesh.
        # Three figures for one measurement is no measurement, so the cross-reference is struck
        # and the numbers above are this route's own, on this box, re-runnable in one script.
        slab = got.clip_box(box, invert=False, crinkle=True)
        slab_cells = int(getattr(slab, "n_cells", 0) or 0)
        if slab_cells <= 0:
            say("the slab came back empty")
            return {"cells": cells, "slab_cells": 0, "box": box, "keep": keep}
        say(f"clipped {slab_cells:,} whole cells; saving them to {dest}")
        _P(dest).parent.mkdir(parents=True, exist_ok=True)
        slab.save(dest)
        wrote = int(_P(dest).stat().st_size)
        say(f"saved {wrote:,} B")
        return {"cells": cells, "slab_cells": slab_cells, "bytes": wrote, "box": box,
                "keep": keep}
    except Exception as exc:                 # noqa: BLE001 - the reason travels, not the crash
        why = f"{type(exc).__name__}: {exc}"[:300]
        say(f"the clip failed: {why}")
        return {"error": why}


def _clip_in_child(ws: Path, *, vol: str, size: int, budget: int, axis: int,
                   allow: float) -> dict:
    """Run `_clip_child` in a process of its own, and answer with what it did or why it did not.

    `cad/fluid_volume.run_bounded`'S SHAPE, down to the names: a task JSON in, our own interpreter
    with `-m`, `subprocess.run(timeout=)`, an answer JSON out, and `{"error": why}` rather than a
    raise on every way it can fail. That function argues the pattern for OpenCASCADE and
    `cad/shape_traits.measure_file_bounded` argues it again for a read that "does not release the
    GIL while it works, so the whole interpreter stops for as long as the read takes"; VTK is the
    same shape of dependency with the same consequence, and `application/lease_keeper` is the same
    bug solved for the database lease with an interpreter of its own.

    NEVER RAISES INTO THE CALLER, which is `_slab`'s contract and this module's: a child that dies,
    times out, is OOM-killed, cannot be spawned or writes nothing all come back as a reason, and
    the whole interior stays named on disk. `subprocess.run` can raise `TimeoutExpired`, `OSError`
    (no interpreter, no fork, no memory to fork with) and `ValueError`; all three are answers here.

    THE TASK AND THE ANSWER ARE LEFT ON THE DISK beside the log, deliberately. They are a few
    hundred bytes and they are the only record of what the child was asked for, which is what a
    reader of a finished workspace needs when the answer is a reason rather than a slab.
    """
    import json
    import subprocess  # noqa: S404 - our own module, run with our own interpreter
    import sys

    spec, answer = ws / SLAB_CLIP_TASK, ws / SLAB_CLIP_ANSWER
    task = {"src": str(ws / vol), "dest": str(ws / SLAB_DIR / _INTERNAL),
            "log": str(ws / SLAB_CLIP_LOG), "axis": int(axis), "budget": int(budget),
            "size": int(size)}
    try:
        answer.unlink(missing_ok=True)
        spec.write_text(json.dumps(task), encoding="utf-8")
    except OSError as exc:
        return {"error": f"the clip task could not be written to {SLAB_CLIP_TASK} "
                         f"({type(exc).__name__})"}
    try:
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "meshpipeline.engines.bodyfit.review_aids",
             str(spec), str(answer)],
            timeout=float(allow), capture_output=True, check=False)
    except subprocess.TimeoutExpired as exc:
        _log_clip_child(exc.stdout, exc.stderr, f"ran past the {float(allow):,.0f} s it was given")
        return {"error": f"it ran past the {float(allow):,.0f} s this run had left to give it, so "
                         f"it was stopped (at the {SLAB_CLIP_US_PER_CELL} us a cell this route "
                         f"measured, that is about {allow / (SLAB_CLIP_US_PER_CELL * 1e-6):,.0f} "
                         f"cells of clipping)"}
    except (OSError, ValueError) as exc:
        # IT COULD NOT BE STARTED AT ALL - no memory to fork with, no interpreter, a bad argv.
        # Said as itself rather than as a clip that failed, because the two are fixed in different
        # places and only one of them is about the mesh.
        logger.warning("%s: the clip child could not be started", WHO, exc_info=True)
        return {"error": f"the clip child could not be started ({type(exc).__name__}: "
                         f"{str(exc)[:200]})"}
    if not answer.is_file():
        _log_clip_child(done.stdout, done.stderr, f"exited {done.returncode} with no answer")
        return {"error": f"the clip child exited {done.returncode} without writing an answer, so "
                         f"what it did is not known - see {SLAB_CLIP_LOG} beside the mesh"}
    try:
        got = json.loads(answer.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("%s: the clip child's answer could not be read", WHO, exc_info=True)
        return {"error": f"the clip child wrote an answer to {SLAB_CLIP_ANSWER} that could not be "
                         f"read"}
    if not isinstance(got, dict):
        return {"error": f"the clip child's answer is a {type(got).__name__} and not a record of "
                         f"what it cut"}
    # AND THE ANSWER IS COERCED HERE, INSIDE THE ONE FUNCTION THAT PROMISES NOT TO RAISE. `_slab`
    # has no try around it, `review_aids` has none around `_slab` and `write_report` runs after
    # both, so an `int()` or a `float()` over whatever a damaged answer file put in these keys
    # would lose the report of a finished mesh for a number about a picture of it. That is
    # `_thin_axis_of`'s lesson on this same path, where `out["bbox"]` arrived as a list and was
    # asked for `.get("lo")`. A number that cannot be read is no number, which every branch of
    # `_slab` already handles.
    clean: dict = {}
    if got.get("error"):
        clean["error"] = str(got["error"])[:400]
    for key in ("cells", "slab_cells", "bytes"):
        try:
            clean[key] = int(got.get(key) or 0)
        except (TypeError, ValueError):
            clean[key] = 0
    try:
        clean["box"] = [float(v) for v in (got.get("box") or ())]
    except (TypeError, ValueError):
        clean["box"] = []
    return clean


def _log_clip_child(out, err, why: str) -> None:
    """What the clip child said, when the clip did not come back.

    ONLY ON THE FAILING PATHS: a child that answers has its answer and its own log, and this is the
    only account of one that does not. The same decision `cad/fluid_volume._log_child` records, in
    its own words: the child's output went "to a pipe that was being read and thrown away, so the
    one run anybody wanted to explain was also the one run that left no trace".
    """
    def _tail(b) -> str:
        if not b:
            return ""
        got = b.decode("utf-8", "replace") if isinstance(b, bytes) else str(b)
        return got.strip()[-1500:]

    logger.warning("%s: the interior slab's clip child %s%s%s", WHO, why,
                   f"; stderr: {_tail(err)}" if _tail(err) else "",
                   f"; stdout: {_tail(out)}" if _tail(out) else "")


def _slab(ws: Path, out: dict, *, thin_axis: int | None,
          budget_left_s: float | None = None) -> None:
    """Publish a slab of the coolant's interior when the whole of it cannot be opened at home.

    NON-FATAL IN EVERY BRANCH, like everything else here: a mesh that cost hours is never lost
    over a picture of it, and the full interior stays on disk and stays named either way.

    THE FALLBACK AND NOT THE ROUTE, since `_slab_direct` went in. It runs when the whole interior
    was exported anyway: because it fits, because the coolant's own cell count was not known,
    because there was no bounding box to cut a box out of, or because the cellSet route failed -
    `volume_slab_route_why` says which. It is kept rather than deleted for the reason everything
    here is non-fatal: a mesh that cost hours is never lost over a picture of it, and a clip of a
    file that is already on the disk cannot fail for want of a tool on PATH.

    THE CLIP RUNS IN A CHILD AND NOT IN THIS PROCESS, which is the whole of what changed on
    2026-12-14 and is argued at `SLAB_CLIP_US_PER_CELL`. What it cost here, measured on job
    93e92d71: `pv.read` of 2,564,845,486 B and then one `clip_box` over 23,766,801 cells, about
    2,290 s of a 2,830.7 s pass - and every second of it inside ONE VTK call, which holds the GIL,
    so `runtime/mesh_runner._beacon` could not pulse and the live line froze on the stage before.
    `_clip_in_child` moves that call behind `subprocess.run`, where the parent waits in a call
    that RELEASES the GIL, so the beacon thread runs and the child's own log moves the output mark
    the worker reads as progress. The mesh was never at risk on the VM route - `cloud_run_client`
    asks the VM whether it is still RUNNING before destroying anything and waits the silence out -
    but 38 min of an hour-long target with nothing truthful said is cost enough.

    AND IT IS NOT FASTER. Job 743e489f's clip took 2,273.7 s and a child takes the same 2,273.7 s;
    what changed is that they are survivable and named, not that they are fewer. The route that
    takes them off the customer's clock is `_slab_direct` above, which never writes the file this
    one reads back.

    AND THE CEILING THAT STOOD HERE FOR A DAY IS GONE, with the arithmetic that killed it at
    `SLAB_CLIP_US_PER_CELL`: this function cannot be reached below about 12.4 M cells, 12.4 M
    cells is about 1,195 s of clipping, and the window a ceiling was derived to stay inside is
    1,200 s - so the trigger and the guard crossed and a ceiling refused every input the route can
    ever be handed. What bounds the clip now is `_slab_clip_allow`: a clock on the child, which
    measures rather than predicts.

    THE CUT IS STILL MADE WITH pyvista AND NOT WITH subsetMesh, deliberately - but NOT for the
    reason this used to give. It said `foamToVTK`'s serial form "takes no `-region` on this route
    ... a flag this bundle has measured as unavailable", and VOLUME_ARGV now records the probe that
    refutes that: the flag is there in the deployed image and the engine uses it. The reason it is
    still pyvista HERE is that this branch is reached with the file already written: the read runs
    at about 250 MB/s (manifest._published_cuts has the measurement) and a clip is one call, where
    re-cutting it as a cellSet would be a second export of what is already on the disk.
    """
    vol = out.get("volume")
    size = out.get("volume_bytes")
    if not vol or not isinstance(size, int) or size <= 0:
        return
    if out.get("volume_is_slab"):
        # ALREADY A SLAB, and clipping a slab is how the direct route's one measured overshoot
        # turns back into the 2,290 s read this exists to avoid. `_slab_direct` publishes above
        # the aim only when the file's READ size is still inside the home side's hard ceiling, so
        # there is nothing left for this to fix.
        return
    budget = _slab_budget_bytes()
    if size <= budget:
        return

    out["volume_full"] = vol
    out["volume_full_bytes"] = size
    axis, axis_why = _thin_axis_of(out.get("bbox"), thin_axis)
    out["volume_slab_axis"] = axis
    out["volume_slab_axis_why"] = axis_why

    allow = _slab_clip_allow(budget_left_s)
    if allow <= 0.0:
        # THE BUDGET WAS ALREADY SPENT, said as the resource it is and not as a clip that failed -
        # the same distinction `_volume` draws one branch up, for the same reason: the mesh is on
        # the disk and what ran out is the run's time.
        out["volume_why"] = (
            f"the coolant's interior is {size:,} B, past the {budget:,} B a review worker can "
            f"open, and the run's budget was spent before a slab could be cut out of it, so it "
            f"was not attempted and the whole interior stays on disk as {vol} (the budget is the "
            "WALL of the machine this run was given, read by native_time.wall_for)")
        logger.error("%s: %s", WHO, out["volume_why"])
        return

    started = time.monotonic()
    # GUARDED, THOUGH `_clip_in_child` PROMISES NOT TO RAISE, because believing it costs nothing
    # and not believing it costs a report. NOTHING WRAPS THIS PASS: `review_aids` has no try
    # around `_slab`, `runner._run_bodyfit_local` has none around `review_aids`, and
    # `write_report` runs after both - so one unexpected exception on this line loses the report
    # of a finished mesh for a picture of it. `_volume` draws the same guard twice around the two
    # calls on its own path, for the same stated reason.
    try:
        answer = _clip_in_child(ws, vol=vol, size=size, budget=budget, axis=axis, allow=allow)
    except Exception as exc:                 # noqa: BLE001 - a built mesh is never lost to this
        answer = {"error": f"the clip could not be run at all ({type(exc).__name__}: "
                           f"{str(exc)[:200]})"}
        logger.warning("%s: the interior slab's clip raised (non-fatal)", WHO, exc_info=True)
    # MEASURED AND RECORDED, because the 2,290 s this route is argued from was never measured
    # directly - it is a subtraction of two logged passes from a block total. The next run states
    # its own clip.
    out["volume_slab_clip_seconds"] = round(time.monotonic() - started, 1)

    # EVERY ONE OF THESE IS ALREADY A NUMBER OR A STRING - `_clip_in_child` coerces the answer
    # before it hands it over, and says there why that is its job and not this one's.
    why = answer.get("error")
    cells = int(answer.get("cells") or 0)
    slab_cells = int(answer.get("slab_cells") or 0)
    tail = f"The whole interior is still on disk as {vol}"
    if why:
        _drop_clip_slab(ws)
        out["volume_why"] = (
            f"the coolant's interior is {size:,} B, past the {budget:,} B a review worker can "
            f"open, and cutting a slab out of it failed - {why}. {tail}")
        logger.warning("%s: the interior slab failed (non-fatal): %s", WHO, why)
        return
    if cells <= 0:
        _drop_clip_slab(ws)
        out["volume_why"] = (
            f"the coolant's interior is {size:,} B, past the {budget:,} B a review worker can "
            f"open, and it could not be re-read here to cut a slab out of it ({vol} read as "
            "no cells), so nothing was published in its place")
        logger.error("%s: %s", WHO, out["volume_why"])
        return
    if slab_cells <= 0:
        _drop_clip_slab(ws)
        out["volume_why"] = (
            f"the coolant's interior is {size:,} B, past the {budget:,} B a review worker can "
            f"open, and the slab cut out of it along axis {axis} came back empty, so nothing "
            "was published in its place")
        logger.error("%s: %s", WHO, out["volume_why"])
        return

    # THE SIZE IS READ HERE AND NOT TAKEN FROM THE ANSWER, because this process is the one that
    # publishes the path and a reviewer opens the FILE. The child's figure is its own `stat` of
    # the same file and the two agree when nothing is wrong; what this catches is the case where
    # they cannot - a child that said it saved and left nothing, which on the old in-process route
    # was not a state that existed.
    dest = ws / SLAB_DIR / _INTERNAL
    try:
        wrote = int(dest.stat().st_size)
    except OSError:
        wrote = 0
    if wrote <= 0:
        _drop_clip_slab(ws)
        out["volume_why"] = (
            f"the coolant's interior is {size:,} B, past the {budget:,} B a review worker can "
            f"open, and the clip said it had saved a {slab_cells:,}-cell slab of it but "
            f"{SLAB_DIR}/{_INTERNAL} is not a file, so nothing was published in its place. {tail}")
        logger.error("%s: %s", WHO, out["volume_why"])
        return

    # THE FILE'S OWN COUNT HERE TOO, AND NOT THE CHILD'S, which is `_slab_direct`'s rule reached
    # from the other side: `volume_slab_cells` is narrated to a reviewer as the cells they are
    # looking at, so it is read off the artifact they open. The child's `slab_cells` is its
    # in-memory count from BEFORE the save, and a save that was killed at 60% of its bytes leaves
    # that number true and the file it describes short - the one state a child adds that the
    # in-process clip never had.
    #
    # NOT A REFUSAL, unlike `_slab_direct`'s, and the difference is what refusing costs. There a
    # file that states no count falls back to the whole interior, which the home side can open;
    # here the fallback IS the whole interior and it is the file that cannot be opened, so a
    # header that says nothing leaves the child's number published with a key saying it is the
    # child's.
    counted = _vtu_cells(dest)
    if counted is not None and counted != slab_cells:
        logger.warning("%s: the clip child said the slab is %d cells and %s says %d; the file's "
                       "own number is what is published", WHO, slab_cells, SLAB_DIR, counted)
    published = int(counted) if counted is not None else int(slab_cells)
    out["volume"] = dest.relative_to(ws).as_posix()
    out["volume_bytes"] = wrote
    out["volume_is_slab"] = True
    out["volume_slab_route"] = SLAB_ROUTE_CLIP
    out["volume_slab_cells"] = published
    if counted is None:
        out["volume_slab_cells_why"] = (
            f"{SLAB_DIR}/{_INTERNAL} does not state its own cell count in its opening <Piece> "
            "element, so this count is the one the clip child reported before it saved and not "
            "one read off the published file")
        logger.warning("%s: %s", WHO, out["volume_slab_cells_why"])
    if answer.get("box"):
        out["volume_slab_box"] = list(answer["box"])
    out["volume_why"] = (
        f"{SLAB_WHY}. The whole interior is {size:,} B over {cells:,} cells and stays on disk "
        f"as {vol}; the slab published here is {published:,} cells and "
        f"{wrote:,} B, cut thin along axis {axis} ({axis_why}) through the "
        "middle of the mesh")
    logger.info("%s: published a %d-cell slab of the coolant (%d B) in place of the whole "
                "interior (%d B), cut in a child in %.1f s", WHO, published, wrote, size,
                out["volume_slab_clip_seconds"])


def review_aids(workspace, found, *, bashrc: str = "", refused: bool = False, cells: int = 0,
               thin_axis: int | None = None, fluid_cells: int = 0,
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

    `fluid_cells` is the COOLANT's own cell count and `cells` is every region's added together, so
    they are two arguments and not one. On a cold plate the metal is 49-51% of the mesh by four
    independent bases, so the sum is about twice the number the slab's box has to be sized from -
    and a box sized for twice the cells is a slab half as thick as it could be. The caller reads
    both off `report["zones"]`, which is parsed from the `cellZones` FILE; with no per-region count
    there the slab route stands down and the clip route measures the export instead.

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
    #
    # THE THREE NAMES STAY WHICHEVER ROUTE RUNS, which is what makes two runs comparable. On the
    # cellSet route the slab is cut inside the interior pass, so `slab` is the time the pyvista
    # FALLBACK took - zero when it did not run - and `slab_set` and `slab_export` price the two
    # commands that replaced it. `report["review"]["volume_slab_route"]` says which pass to read.
    seconds: dict[str, float] = {}
    out["seconds"] = seconds

    _t = time.monotonic()
    _surface(ws, found, budget_left_s=budget_left_s, out=out)
    seconds["surface"] = round(time.monotonic() - _t, 1)

    left = (None if budget_left_s is None
            else max(0.0, float(budget_left_s) - (time.monotonic() - started)))
    _t = time.monotonic()
    _volume(ws, found, bashrc=bashrc, refused=refused, cells=int(cells or 0),
            fluid_cells=int(fluid_cells or 0), thin_axis=thin_axis,
            budget_left_s=left, out=out, seconds=seconds)
    seconds["volume"] = round(time.monotonic() - _t, 1)

    # AFTER the export and after `_drop_unread_volumes`, because it reads what the export actually
    # landed (`volume` and `volume_bytes`) rather than what it was asked to land.
    # AND THE BUDGET IS RECOMPUTED AGAIN, for the same reason it is recomputed above: the
    # export may have spent most of it, and the clip now runs in a child whose ONLY bound is this
    # clock (`_slab_clip_allow`). A clip allowed its own 7,200 s after a chain that had already
    # spent the budget is a clip that finishes after the machine is gone.
    left = (None if budget_left_s is None
            else max(0.0, float(budget_left_s) - (time.monotonic() - started)))
    _t = time.monotonic()
    _slab(ws, out, thin_axis=thin_axis, budget_left_s=left)
    seconds["slab"] = round(time.monotonic() - _t, 1)

    seconds["total"] = round(time.monotonic() - started, 1)
    logger.info("%s: surface %.1f s, interior %.1f s, slab %.1f s (total %.1f s)", WHO,
                seconds["surface"], seconds["volume"], seconds["slab"], seconds["total"])
    return out


def main(argv: list[str]) -> int:
    """The review slab's clip, as its own process: `<task.json> <answer.json>`.

    RUN BY `_clip_in_child` AND BY NOBODY ELSE, as
    `python -m meshpipeline.engines.bodyfit.review_aids <task> <answer>`. The same entry-point
    shape as `cad/fluid_volume.main` and `cad/shape_traits.main`, and for the same reason they
    give: the work that has to be in a process of its own lives in the module that owns it, so
    there is one place to read and no second copy of the arithmetic.

    IT NEVER RAISES ON THE WORK: `_clip_child` answers with `{"error": why}` instead, and the
    answer file is the whole contract. A failure to read the task or write the answer DOES raise,
    which is right - the parent reads a missing answer as a child that said nothing and says so.
    """
    import json

    task = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    Path(argv[1]).write_text(json.dumps(_clip_child(task), default=str), encoding="utf-8")
    return 0


__all__ = ["EXPORT_BYTES_PER_CELL", "INTERNAL_BYTES_PER_CELL", "NO_BASHRC_WHY", "NO_CUTS_WHY",
           "READ_VOLUME_REGION", "SLAB_BYTES_PER_CELL", "SLAB_CLIP_ANSWER", "SLAB_CLIP_LOG",
           "SLAB_CLIP_TASK", "SLAB_CLIP_US_PER_CELL", "SLAB_DIR", "SLAB_EXPORT_ARGV",
           "SLAB_EXPORT_LOG", "SLAB_FILL", "SLAB_ROUTE_CLIP", "SLAB_ROUTE_SET", "SLAB_SET",
           "SLAB_SET_ARGV", "SLAB_SET_ATTEMPTS", "SLAB_SET_DICT", "SLAB_SET_LOG", "SLAB_WHY",
           "SURFACE_PHASE", "VOLUME_ARGV", "VOLUME_LOG", "WHO", "export_volume", "main",
           "review_aids", "review_regions", "review_volume"]


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv[1:]))
