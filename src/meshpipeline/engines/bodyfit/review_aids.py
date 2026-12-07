# Responsibility: Build what a body-fitted review opens, on the machine that still has the mesh.
# Owns: this route's region set for the review surface, and what the report records about it.
# Boundaries: it converts and records. It judges no mesh (gates.py), measures none (measure.py) and renders no frame.
"""The review surface, built out of the boundary index the run has already written.

WHY THIS EXISTS AT ALL, and it is not a nicety. `_shared._RENDER_ARTIFACTS` declares
`mesh_paths.surface` `required=True`, and `engines/manifest._published_surface` publishes
`mesh.msh` or states its absence - so a run that writes no mesh.msh is refused EVIDENCE_MISSING at
the review before any renderer starts, after the hours the mesh cost. Nothing in this package
wrote one. The cut-cell route learned the same thing expensively on job 57b613d7: 283,410,955
cells, every gating criterion passed, and the reviewer refused for "required artifact
'mesh_paths.surface' does not exist".

WHAT IT IS BUILT FROM, and this is the half that matters at plate size. The boundary index is
already written beside the delivered mesh - `runner._run_bodyfit_local` calls
`boundary_index.write_index` once per region, after the mappedWall retype so the stamp matches the
`boundary` file on disk - and `engines/review_surface` reads exactly that. On this route
the index is not a fallback: the chain runs no `foamToVTK` at all, so it is the only source there
is, and that is the right way round. The file it writes is sized by the triangle budget rather
than by the mesh (about 125 MB at 1 M delivered faces and 1.4% SMALLER at 16 M, measured under
`review_surface.REVIEW_MAX_TRIANGLES`), which is what makes a 61.5 M-cell delivery reviewable at
all.

AND IT IS NOT BUILT FROM THE STAGED CAD, which is the trap next door.
`snappy_multiregion/multiregion_runner.py` builds its review msh out of
`constant/triSurface/<region>.stl` - the surfaces the mesher was GIVEN. Here that would be the one
picture a reviewer must not be shown. The whole claim of this route is that the delivered wall
sits ON the CAD, so drawing the CAD and labelling it the delivered boundary makes a body-fitted
mesh and a staircased one identical - and telling those two apart is the entire reason
`finalize.quality_of` publishes a wall position at all.

WHY IT READS A SHARED BUILDER rather than carrying a copy. `engines/review_surface.py` is a
boundary-index reader, a triangle budget, a face ceiling, a price and a gmsh write, and every
number in it was measured on a real plate: REVIEW_MAX_TRIANGLES against a 100.631 um channel comb,
REFUSE_ABOVE_FACES, SURFACE_SECONDS_PER_FACE at 2.0 us a face, INTERFACE_SHARE_OF_BUDGET. Not one
of them is about which engine built the mesh. The only thing in it that WAS - the hardcoded
{fluid, solid} pair - is `review_surface.ReviewRegions`, which now has no default at all, so
every caller states its own set and `cfmesh_conjugate/review_regions.CONJUGATE_PAIR` is where the
cut-cell route states its. That builder sat inside the cut-cell engine's package until this route
needed it and is now a peer beside the bundles, which is the same thing that happened to the two
other modules this package reads: `bodyfit/driver.py` reads `engines/cad_staging` and
`bodyfit/viewer.py` reads `engines/polymesh_surface`.

WHAT IS STILL MISSING AFTER THIS, said here because a reader of `report["review"]` will look for
it: the INTERIOR. `spec.review_requires_the_interior` is True and `_INSPECTION_TARGETS` declares
`region:*` required, so the region obligation stands and `render_adapter.expand_region_targets`
offers a region only when a volume resolved or a cut frame came home that a cell is countable in.
This route exports neither yet, so `volume` and `cuts` below are empty on purpose and with their
reasons attached - an absence that is stated, which is what `manifest._published_volume` and
`_published_cuts` both insist on, rather than a dangling path. A bodyfit review therefore reaches
the renderer and refuses on the interior instead of refusing before it starts. That is a smaller
gap than the one this closes and it is the next one.
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: What the log lines call this pass, so an operator reading a body-fitted run's log does not have
#: to know whose builder ran.
WHO = "bodyfit review"

#: The phase this pass is watched under (`engines/dispatch.PHASE_LOG` writes `<phase>.log` in the
#: workspace). THE SAME STRING the cut-cell route uses for the same pass, deliberately: the name
#: is what an operator and the liveness watch read, the two engines never share a workspace, and
#: declaring it here rather than importing `cfmesh_conjugate.native.SURFACE_PHASE` keeps a 2,500
#: line module out of the import graph for one word.
SURFACE_PHASE = "review_surface"

#: Why there is no interior artifact. Carried in the report rather than left as a bare None,
#: because `finalize` publishes these two keys straight into the manifest and an absence with no
#: reason beside it reads as a bug in the export that was never attempted.
NO_VOLUME_WHY = (
    "this route runs no foamToVTK, so no region's cells were exported: the review surface comes "
    "out of the boundary index instead. The coolant of the delivered plate is 48.7M cells of a "
    "61.5M mesh and sandbox/backend._load_volume reads a volume whole into a worker capped at "
    "16 GiB, so shipping it home was never available - the cut has to be taken where the mesh is")
NO_CUTS_WHY = (
    "no cut was drawn, because drawing one needs the interior this route does not export "
    "(see volume_why). The frames are not published with empty windows either: "
    "manifest._published_cuts drops a frame whose picture is not on disk, and "
    "render_adapter.expand_region_targets offers a region only for a frame a cell is countable in")


def review_regions(found, *, fluid: str = "fluid"):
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


def review_aids(workspace, found, *, budget_left_s: float | None = None) -> dict:
    """`report["review"]` - the surface this run published, and why there is no interior.

    NON-FATAL IN EVERY BRANCH. A mesh that cost hours is never lost over a picture of it, which is
    the rule the builder itself follows (`build_region_msh` returns `({}, None)` rather than
    raising on anything it cannot convert) and the rule `finalize` depends on: it reads these keys
    and publishes what is there.

    `budget_left_s` is what remains of the run's whole budget. The builder prices the conversion
    off the delivered boundary table at `SURFACE_SECONDS_PER_FACE` and does not START a pass it
    cannot finish inside what is left - a pass killed with the machine leaves a part-written msh
    and nothing to say why. None means "unbounded by the run".
    """
    from meshpipeline.engines.review_surface import (
        REVIEW_MSH,
        build_region_msh,
    )

    ws = Path(workspace)
    out: dict = {"surface": None, "groups": {}, "bbox": None,
                 "volume": None, "volume_why": NO_VOLUME_WHY,
                 "cuts": [], "cuts_why": NO_CUTS_WHY}
    regions = review_regions(found)
    out["surface_regions"] = list(regions.names)
    if not regions.names:
        out["surface_why"] = ("the split delivered no region directory, so there is no delivered "
                              "boundary to convert")
        logger.error("%s: %s", WHO, out["surface_why"])
        return out

    # WATCHED, for the same reason the boundary index is. This is an index read followed by a gmsh
    # write and neither prints a line into the workspace, so without this the run goes dark for
    # the length of it and `dispatch` cannot tell a working conversion from a stalled one - which
    # on this route is the difference between a delivered mesh and a lease lost to silence.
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
    return out


__all__ = ["NO_CUTS_WHY", "NO_VOLUME_WHY", "SURFACE_PHASE", "WHO", "review_aids",
           "review_regions"]
