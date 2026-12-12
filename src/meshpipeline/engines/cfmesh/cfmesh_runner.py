# Responsibility: Drive a cfMesh run end to end: author, mesh, create patches and finalize.
# Owns: the run lifecycle and the runtime surface other layers reach through this module.
# Boundaries: 2D and 3D use different native binaries, chosen here; nothing above this module needs to know which.
from __future__ import annotations

import json
import logging
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any

from meshpipeline.cad.cad_tessellate import (  # noqa: F401
    tessellate_internal,
)
from meshpipeline.cad.cad_tessellate import (
    tessellate_to_stl as _cad_tessellate_to_stl,
)

# The internal-flow staging of a triangle surface (any upload that is not a CAD solid), in the
# record tessellate_internal returns.
from meshpipeline.cad.internal_surface import (  # noqa: F401
    InternalSurfaceError,
    record_staging_stop,
    stage_internal_surface,
)

#: INS-44: how a port-binding refusal opens in the run's closing message
_NOT_MATCHED = "your openings could not be matched to the ones measured on the part: "
from meshpipeline.cad.stl_io import (  # noqa: F401
    _box_triangles,
    _write_solid,
    drop_degenerate,
    inspect_stl,
    mirror_y,
    read_stl_solids,
    read_stl_triangles,
)
from meshpipeline.engines.cfmesh.finalize import finalize  # noqa: F401  (engine-adapter seam)
from meshpipeline.engines.cfmesh.foam_exec import (  # noqa: F401
    _DEFAULT_BASHRC,
    _foam_env,
    check_mesh,
    export_volume_vtk,
    scan_case_dicts,
)
from meshpipeline.engines.cfmesh.native import (  # noqa: F401  (engine-adapter seam)
    run_cartesian_mesh,
)
from meshpipeline.engines.cfmesh.solvability import check_solvability  # noqa: F401  (engine-adapter seam)

# THIS MODULE IS THE ENGINE'S DECLARED NAMESPACE, NOT A COMPATIBILITY LAYER.
# `cfmesh/adapter.py` is nothing but `__getattr__` forwarding to this module, so every name the
# pipeline resolves off the cfMesh engine - `get_engine("cfmesh").finalize`,
# `.check_domain_extents`, `.check_solvability`, and the names `finalize.py` resolves off the
# engine it is handed (`check_mesh`, `write_manifest`, `read_stl_solids`, `inspect_stl`,
# `export_volume_vtk`, `build_review_msh`) - is resolved HERE, at run time, by name.
# None of those reads is a static import, so a static scan reports every one of these imports as
# unused. Deleting them on that evidence breaks cfMesh finalization at run time and nothing else.
# `test_cfmesh_runtime_surface.py` pins the exact set; that test, not this comment, is the guard.
from meshpipeline.engines.domain_extent_gate import (
    extent_gate_for_request as check_domain_extents,  # noqa: F401  (engine-adapter seam; cross-engine-neutral case-level gate)
)
from meshpipeline.engines.manifest import write_manifest  # noqa: F401
from meshpipeline.render.review_artifacts import (  # noqa: F401
    build_review_msh,
)
from meshpipeline.sandbox.safe_exec import (
    run_guarded,
)

logger = logging.getLogger(__name__)

# The review surface (geom.stl) covers only the SURFACE solids (body + far-field
# box/ribbon). Patches the MESHER generates - 2D's merged front/back `empty` patch -
# exist only in the polyMesh boundary, so finalize must declare them from the real
# boundary or the manifest under-reports the mesh and the patch-contract gate
# false-rejects a conformant 2D mesh (live-proven, job 0e123810: boundary was
# airfoil/farfield/empty exactly, manifest listed only airfoil/farfield).
review_surface_is_body_only = True


def tessellate_to_stl(geom_path, out_stl, *, context=None, prepared=None,
                      stage_timeout_s: float | None = None):
    import shutil as _shutil

    from meshpipeline.contracts.intake_formats import is_cad

    geom_path, out_stl = Path(geom_path), Path(out_stl)
    if is_cad(geom_path):
        _shutil.copy2(geom_path, out_stl.parent / "geometry.step")
    return _cad_tessellate_to_stl(geom_path, out_stl, prepared=prepared)


# #
# surface assembly: body + bounding box -> named-patch .fms (cfMesh input)
# #
def prepare_surface(workspace, *, geometry_file: str,
                    domain_min, domain_max, wall_patch: str = "body",
                    farfield_patch: str = "farfield", feature_angle: float = 30.0,
                    mirror_y_half: bool = False, body_walls: list | None = None,
                    bashrc: str = _DEFAULT_BASHRC) -> dict:
    ws = Path(workspace)
    body_stl = ws / geometry_file
    if body_stl.suffix.lower() != ".stl":
        raise ValueError(f"input must be a surface STL, got '{body_stl.suffix}' "
                         f"(export STL from CAD upstream - OpenFOAM has no CAD import)")
    # REGIONS the surface already names. read_stl_triangles dissolves the solid boundaries, which
    # is the right read for a body meshed as one wall and the wrong one for a surface whose parts
    # are named: renameBoundary below maps FMS solids to patch names, so a collapse here is what
    # decides a multi-patch request can never be honoured - not any limit of cfMesh. The
    # DECLARATION decides what they become (declared_boundary.stage_regions): one declared body
    # wall makes them one solid under its name, several keep each part under the declared wall it
    # matches. Written under the file's own spellings, no renameBoundary entry matched them and
    # every part landed in the default patch - "fixedWalls" - while the approved wall had no faces.
    from meshpipeline.engines.declared_boundary import stage_regions
    solids = {n: drop_degenerate(v) for n, v in read_stl_solids(body_stl).items()}
    regions = {n: v for n, v in solids.items() if v} if len(solids) > 1 else {}
    regions = stage_regions(regions, list(body_walls) if body_walls else [wall_patch])
    body = drop_degenerate(read_stl_triangles(body_stl))
    if mirror_y_half:
        body = body + mirror_y(body)
        regions = {n: v + mirror_y(v) for n, v in regions.items()}
    bb_min = [min(v[i] for t in body for v in t) for i in range(3)]
    bb_max = [max(v[i] for t in body for v in t) for i in range(3)]

    stl_path = ws / "geom.stl"
    with stl_path.open("w") as fh:
        if regions:
            for name, tris in regions.items():
                _write_solid(fh, name, tris)
        else:
            _write_solid(fh, wall_patch, body)
        _write_solid(fh, farfield_patch, _box_triangles(domain_min, domain_max))
    # CFDREQ-64: boundary layers typed with faces picked - the walls' triangles on those faces become solids (patches)
    # of their own before the edges are read, folded back into their wall after meshing
    _split_picked_layers(ws, stl_path, walls=list(regions) if regions else [wall_patch],
                         names=[*(list(regions) if regions else [wall_patch]), farfield_patch], box=(bb_min, bb_max))

    # Persist the REQUESTED far-field box corners. The domain-extent gate
    # must measure the box the builder prepared - NOT the octree-padded mesh
    # bounds (cfMesh pads the box, which would false-reject a correctly-sized
    # domain). The executor reads this into the manifest's geometry.domain_box.
    (ws / "geom_box.json").write_text(json.dumps({
        "domain_min": [float(v) for v in domain_min],
        "domain_max": [float(v) for v in domain_max],
    }))

    surface = _to_fms(ws, feature_angle, bashrc)
    # Reported like the internal path's patch_names: the caller learns which patches this surface
    # can actually deliver, rather than inferring it from the wall_patch it passed in.
    return {"surface_file": surface, "body_bbox": [bb_min, bb_max],
            "surface_regions": list(regions)}


#: LAD-cfd-10: the rule that meshes a wrapped skin on cfMesh with no feature edges but its patch borders.
LAD_WRAP_NO_FEATURES = "LAD-cfd-10"


def wrapped_skin(ws: Path) -> bool:
    """Whether this case meshes the wrap rung's skin (the run's wrap request beside it: pipeline/cfd_wrap)."""
    from meshpipeline.cad.surface_wrap import WRAP_REQUEST_FILE
    return (Path(ws) / WRAP_REQUEST_FILE).exists()


def _to_fms(ws: Path, feature_angle: float, bashrc: str) -> str:
    reason = scan_case_dicts(ws)
    if reason:
        raise ValueError(f"case dicts rejected: {reason}")
    if wrapped_skin(ws):
        # LAD-cfd-10: A WRAPPED SKIN HAS NO CAD EDGES. Its folds are the wrap's own creases (61 to 120 degrees at
        # every zero-area face cfMesh left on the cooling pipe, the manifold and abc 00063643); feature edges at
        # 30 degrees pin cfMesh's snapping to them and it collapses faces there. The named STL keeps each patch
        # border (cfMesh keeps the edges between solids), so the openings are kept: on the pipe's skin no feature
        # file gave the same patches, checkMesh OK, non-ortho 65.9 where 30 degrees gave 5 zero-area faces.
        logger.info("cfMesh: the wrapped skin is meshed from its named STL with no feature edges but its "
                    "patch borders (%s)", LAD_WRAP_NO_FEATURES)
        (ws / "geom.fms").unlink(missing_ok=True)
        return "geom.stl"
    fms = ws / "geom.fms"
    from meshpipeline.engines.cfmesh import features as F
    (ws / F.FEATURES_FILE).unlink(missing_ok=True)
    from meshpipeline.engines.cfmesh.budgets import features as _budget
    cmd = (f"source {bashrc} >/dev/null 2>&1 && "
           f"surfaceFeatureEdges -angle {feature_angle} geom.stl geom.fms")
    try:
        with (ws / F.FEATURES_LOG).open("w") as fh:
            rc = run_guarded(["bash", "-lc", cmd], cwd=str(ws), env=_foam_env(), stdout=fh,
                             stderr=subprocess.STDOUT, timeout=float(_budget().budget_s)).returncode
    except subprocess.TimeoutExpired:
        logger.warning("surfaceFeatureEdges ran past its budget - killed; meshing off raw STL")
        rc = -1
    if rc == 0 and fms.exists():
        F.write(ws, angle=float(feature_angle), state="done", rc=0)
        return "geom.fms"
    if F.owed_here(bashrc):
        # LAD-cfd-33: NO OPENFOAM ON THIS MACHINE (the worker's image: meshing runs off the box) - the step could never
        # start here. It is owed to the mesh machine, which runs it before the mesher and points the case at its edge
        # file (engines/cfmesh/features.features_on_the_mesher)
        F.write(ws, angle=float(feature_angle), state="owed")
        logger.info("cfMesh: no OpenFOAM here - the sharp-edge step runs on the mesh machine (%s)", F.FEATURES_RULE)
        return "geom.stl"
    logger.warning("surfaceFeatureEdges failed (rc=%s); meshing off raw STL, told (%s)", rc, F.FEATURES_RULE)
    F.write(ws, angle=float(feature_angle), state="failed", rc=rc, words=F.FAILED_WORDS)
    return "geom.stl"


def _split_picked_layers(ws: Path, stl_path: Path, *, walls: list, names: list, box) -> None:
    """CFDREQ-64 on cfMesh: geom.stl's wall solids cut where they lie on the faces picked for layers (in place: the
    patches come from its solids); the rows are told by render_cfmesh_case from the record. Never raises."""
    from meshpipeline.engines import cfd_layers_here as LH
    from meshpipeline.engines import cfd_requirements as CR
    try:
        ask = CR.Ask.of(ws, "cfmesh")
        if ask is None or not LH.count_entries(ask.req):
            LH.save(ws, None)
            return
        LH.split_surface(ask, ws, stl_path, str(walls[0]), names, box=box, walls=walls, in_place=True)
    except Exception:  # noqa: BLE001 - one bad spot never ends a run: the faces keep the wall's layers, told
        logger.warning("cfMesh: the wall was not split on the faces picked for layers", exc_info=True)
        LH.save(ws, None)


def prepare_surface_internal(workspace, *, surfaces_src: dict, feature_angle: float = 30.0,
                             bashrc: str = _DEFAULT_BASHRC, wall_name: str | None = None) -> dict:
    ws = Path(workspace)
    if not surfaces_src:
        raise ValueError("internal topology needs named boundary surfaces "
                         "(wall/inlet/outlet) from tessellate_internal")

    all_tris: list = []
    stl_path = ws / "geom.stl"
    with stl_path.open("w") as fh:
        for patch, src in surfaces_src.items():
            paths = list(src) if isinstance(src, (list, tuple)) else [src]
            tris = []
            for one in paths:
                tris.extend(drop_degenerate(read_stl_triangles(Path(one))))
            if not tris:
                raise ValueError(f"internal surface '{patch}' tessellated to zero triangles")
            _write_solid(fh, patch, tris)
            all_tris.extend(tris)

    bb_min = [min(v[i] for t in all_tris for v in t) for i in range(3)]
    bb_max = [max(v[i] for t in all_tris for v in t) for i in range(3)]
    if wall_name:
        # CFDREQ-64: the wall's triangles on the faces picked for layers, solids of their own (see prepare_surface)
        _split_picked_layers(ws, stl_path, walls=[wall_name], names=list(surfaces_src), box=(bb_min, bb_max))
    surface = _to_fms(ws, feature_angle, bashrc)
    return {"surface_file": surface, "body_bbox": [bb_min, bb_max],
            "patch_names": list(surfaces_src)}


# #
# DECLARATIVE meshDict rendering - the LLM chooses STRATEGY VALUES; this code
# renders a VALID, budget-clamped meshDict. The model never hand-writes cfMesh
# syntax, so it cannot emit a malformed dict (a dropped keyword silently breaks
# a block), blow the cell budget, or mis-name a patch. Mirrors the snappy path
# (render_snappy_case): the whole "LLM writes raw dict text" failure class is
# gone once every engine is declarative.
# #
_MESHDICT_HDR = ("/*--- cfMesh meshDict - RENDERED from strategy (not hand-written) ---*/\n"
                 "FoamFile { version 2.0; format ascii; class dictionary; object meshDict; }\n\n")

# boundary ROLE (intake vocabulary) -> OpenFOAM patch type in the mesh.
_ROLE_TO_OF_TYPE = {"wall": "wall", "farfield": "patch", "inlet": "patch",
                    "outlet": "patch", "symmetry": "symmetry",
                    "symmetryplane": "symmetryPlane", "empty": "empty",
                    "patch": "patch"}


def domain_from_strategy(body_bbox, L: float, strategy: dict | None = None,
                         request: dict | None = None) -> tuple[list, list]:
    """The far-field box: margins from the strategy, else the approved request's typed extents,
    else the defaults; in the unit the domain-extent gate judges them in (the stated reference
    length, else the body's extent along the flow) and on the declared flow axis
    (engines/far_field.py). `L` - the body's LARGEST extent along a fixed +x - was the ruler
    before, and every body whose largest extent is not streamwise failed that gate: a rotor came
    back with 47.8 lengths downstream where 8 were asked (2026-10-04). It is kept in the signature
    for callers only."""
    from meshpipeline.engines.far_field import chosen_ruler, far_field_box, margins_from
    (bmin, bmax) = body_bbox
    s = strategy or {}
    req = request or {}
    # PLAN-cfd-new2: a body flat across the flow (a rotor) is measured in its largest extent across it; a strategy's
    # own reference length stands as before
    ref_m, flat, ruler_words = chosen_ruler(bmin, bmax, req.get("flow_axis"), req)
    ref_m = s.get("reference_length_m") or ref_m
    flat = flat and not s.get("reference_length_m")
    logger.info("far field sized in %s", ruler_words)
    margins = margins_from(s.get("domain_margin"), req.get("requested_extents"),
                           req.get("request_txt"), flat=flat)
    return far_field_box(bmin, bmax, margins, flow_axis=req.get("flow_axis"),
                         reference_length_m=ref_m, up_axis=req.get("up_axis"))


def _render_object_refinements(features: list, *, cell_floor: float = 0.0) -> str:
    """objectRefinements blocks; no region cuts finer than `cell_floor` (the passage ceiling)."""
    blocks = _object_refinement_blocks(features, cell_floor=cell_floor)
    return "objectRefinements\n{\n" + "\n".join(blocks) + "\n}\n" if blocks else ""


def _object_refinement_blocks(features: list, *, cell_floor: float = 0.0) -> list[str]:
    def _v(p) -> str:
        return f"({float(p[0]):.6g} {float(p[1]):.6g} {float(p[2]):.6g})"
    blocks = []
    for i, f in enumerate(features or []):
        if not isinstance(f, dict):
            continue
        name = str(f.get("name") or f"region{i}").strip() or f"region{i}"
        typ = str(f.get("type", "box")).strip().lower()
        cs = f.get("cellSize")
        if cs is None:
            continue
        try:
            cs = max(float(cs), float(cell_floor or 0.0))
            if typ == "box":
                body = (f"type box; cellSize {cs:.6g}; centre {_v(f['centre'])}; "
                        f"lengthX {float(f['lengthX']):.6g}; lengthY {float(f['lengthY']):.6g}; "
                        f"lengthZ {float(f['lengthZ']):.6g};")
            elif typ == "sphere":
                body = f"type sphere; cellSize {cs:.6g}; centre {_v(f['centre'])}; radius {float(f['radius']):.6g};"
            elif typ == "cone":
                body = (f"type cone; cellSize {cs:.6g}; p0 {_v(f['p0'])}; p1 {_v(f['p1'])}; "
                        f"radius0 {float(f['radius0']):.6g}; radius1 {float(f['radius1']):.6g};")
            elif typ == "line":
                body = f"type line; cellSize {cs:.6g}; p0 {_v(f['p0'])}; p1 {_v(f['p1'])};"
            else:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        blocks.append(f"    {name} {{ {body} }}")
    return blocks


#: EXTERNAL FLOW, a builder that sets no wall cell: the wall is sized from the measured wetted area
#: so the wall shell, its grading and its layers spend about this share of the cell budget (the
#: way snappy's planner back-solves its surface level from the area). The old default was L/20:
#: twenty cells along the body whatever the budget - an airliner came out with 452 wall faces
#: and 49k cells in a 4M budget, a car with 1,490 (HOME-TURF lab, 2026-10-05), and every gate
#: passed.
#: The wall cell is then snapped DOWN the octree (snap_to_octree): cfMesh refines by halving until
#: a cell is no larger than the size asked, so a size just under a level costs a whole level - 4x
#: the wall cells. Unsnapped, the SAE notchback, the Windsor body and the ONERA M6 came out at
#: 3.8-4.2M cells on a 2M budget at both a half and a quarter share (lab htf2-/htf5-: identical
#: meshes, the same octree level).
EXTERNAL_WALL_BUDGET_SHARE = 0.5
#: cells per wall face through the refined shell and its 2:1 grading out to the background,
#: before the prism layers (each layer adds one more per face)
EXTERNAL_SHELL_DEPTH = 4.0
#: how many halvings below the background cell the wall may sit, external flow (2^8: a far field
#: tens of body lengths across still reaches a wall cell sized for the body)
EXTERNAL_MAX_HALVINGS = 8

#: THE RUN IS PLANNED IN TIME AS WELL AS IN CELLS. The external wall is sized to spend half the
#: 8M-cell budget, which at cfMesh's slower rates is more than its old fixed 20-minute cap could
#: fill: the DrivAer cars came to 4.3M cells in 15-18 minutes, the soccer ball ran out of time in
#: its last step (e2e sweep, 2026-10-17). So the case is timed before it runs and the run is given
#: the time its plan needs, up to a ceiling - and a plan that would not fit even that is made
#: coarser before it runs, never left to time out.
#: cfMesh's fill rate, cautiously: about the tenth percentile of cells per second of the whole
#: native run (cartesianMesh, checkMesh, the export) over the 71 cfMesh meshes above half a million
#: cells in that sweep (median 5,600; a tenth under 2,100).
CELLS_PER_SECOND = 2000.0
#: a plan FITS one run when this many times its estimate is inside the ceiling (a planning rule:
#: a plan that does not fit is made coarser before it runs)
RUN_CAP_HEADROOM = 1.25
#: THE RUN'S GUARD (contracts/work_limits, TIME-2) is set from the planned cells at cfMesh's SLOW
#: rate, and counts the near-edge rescue as planned work: at most this many runs' worth of work in
#: all - the mesher, then an optimiser pass, a protective re-mesh and its optimiser
#: (engines/cfmesh/rescue.py) - so a rescue is never cut short by a clock sized for the mesher
#: alone. Floor: the base cap; ceiling: run_ceiling_s.
RESCUE_RUNS = 3.0
#: the case's own record of its plan, read by the run cap (spec.run_policy.planned_timeout)
RUN_PLAN_FILE = "system/run_plan.json"


def run_ceiling_s() -> int:
    """The longest one cfMesh run may take: the hard wall of the biggest machine it can be sent to
    (a VM, contracts/native_time.VM_WALL_S). NO GUESSED LIMIT (Areen, 25 Oct): it was 50 minutes,
    and a plan over it was made coarser before meshing. Now a plan past the Cloud Run job's wall
    runs on a VM instead (RUN-5, `machine_for_plan`), and only a plan past even a VM's wall is
    coarsened. The run itself is watched for progress (engines/cfmesh/native)."""
    from meshpipeline.contracts.native_time import VM_WALL_S
    return int(VM_WALL_S)


def base_run_cap_s() -> int:
    """The cap of a run with no plan on record (spec.run_policy.run_timeout)."""
    import meshpipeline.settings.runtime as rtcfg
    return int(min(1200, rtcfg.OPENFOAM_COMMAND_TIMEOUT))


def estimate_cells(*, volume: float, max_cell: float, wall_cell: float,
                   wall_area: float | None, n_layers: int,
                   shell_depth: float = EXTERNAL_SHELL_DEPTH) -> int | None:
    """The cells a rendered external case comes to: the background fill, plus the wall's faces
    times the refined shell and its layers (the model external_wall_cell sizes the wall with). On
    nine cfMesh meshes of the e2e sweep it read 0.8-1.0 of the cells they made. None when the
    wall's area is not known."""
    if not wall_area or wall_area <= 0 or wall_cell <= 0 or max_cell <= 0:
        return None
    background = max(float(volume), 0.0) / max_cell ** 3
    wall = float(wall_area) / wall_cell ** 2 * (shell_depth + max(0, int(n_layers)))
    return int(background + wall)


#: Cells deep the wall's own cell reaches when no band thickness is set (cfMesh refines the cells the
#: boundary cuts, then grades 2:1 to the background): the external model's shell depth.
INTERNAL_SHELL_DEPTH = EXTERNAL_SHELL_DEPTH


def internal_estimate(*, max_cell: float, wall_cell: float, thickness: float, n_layers: int,
                      areas=None, radius=None, wall_area: float | None = None,
                      typical_radius: float = 0.0) -> float:
    """The cells an INTERNAL cfMesh case comes to before its narrow-passage boxes (rulebook 75): the
    fluid at the background cell, the wall band at the wall cell, and the layers - on the measured
    passage field (wall area and local half-width per point, gap_sizing.fill_cells: the fluid a wall
    bounds, as a round tube holds it) when there is one, else on the staged wall's area round a tube
    of the typical passage radius. The band is `thickness` deep (the passage caps' refinement
    thickness), or INTERNAL_SHELL_DEPTH wall cells without one. Never the case's box volume: a vessel
    tree's box is a hundred times its fluid."""
    import numpy as np

    from meshpipeline.engines.gap_sizing import fill_cells
    if not (max_cell > 0.0 and wall_cell > 0.0):
        return 0.0
    depth = float(thickness) if thickness and thickness > 0.0 else INTERNAL_SHELL_DEPTH * float(wall_cell)
    if areas is not None and radius is not None:
        a = np.asarray(areas, dtype=float)
        r = np.asarray(radius, dtype=float)
        area = float(np.nansum(a))
        cells = fill_cells(a, r, max_cell) + fill_cells(a, r, wall_cell, depth=depth)
    else:
        area = float(wall_area or 0.0)
        r_t = float(typical_radius or 0.0)
        if area <= 0.0:
            return 0.0
        fluid = area * r_t / 2.0 if r_t > 0.0 else 0.0
        band = area * (min(depth, r_t) if r_t > 0.0 else depth)
        cells = fluid / max_cell ** 3 + band / wall_cell ** 3
    return float(cells + max(0, int(n_layers)) * area / wall_cell ** 2)


def coarser_wall(priced, *, est: float, wall_cell: float, max_cell: float, limit: float,
                 median_radius: float = 0.0, max_levels: int = 8) -> tuple[float, float, float, int]:
    """THE WALL A LEVEL COARSER AT A TIME while the plan's estimate `est` is over `limit` (rulebook 75):
    `priced(wall, background)` is the plan's estimate at a wall and background cell; the background
    follows the wall once the wall reaches it. PLAN-cfd-8: a level is taken only when it cuts the
    estimate by MIN_LEVEL_CUT or more (where the wall does not carry the count, coarsening it buys
    nothing and loses the wall), and never past USABLE_WALL_CELLS_ACROSS across the typical passage
    (its median radius). Returns (wall, background, estimate, levels taken)."""
    w, m, levels = float(wall_cell), float(max_cell), 0
    while est > limit and levels < max_levels:
        w2 = w * 2.0
        if median_radius > 0.0 and 2.0 * median_radius / w2 < USABLE_WALL_CELLS_ACROSS:
            break
        m2 = max(m, w2)
        e2 = float(priced(w2, m2))
        if e2 > (1.0 - MIN_LEVEL_CUT) * est:
            break
        w, m, est, levels = w2, m2, e2, levels + 1
    return w, m, est, levels


def run_guard(estimated_cells: float | None):
    """The planned work and GUARD of a cfMesh run planned to make `estimated_cells` cells
    (contracts/work_limits.PlannedWork): GUARD_FACTOR times its planned time at the slow rate,
    rescue included (RESCUE_RUNS), no less than the base cap, no more than the ceiling."""
    from meshpipeline.contracts.work_limits import guard_for
    return guard_for("cfmesh", cells=estimated_cells, steps=RESCUE_RUNS,
                     floor_s=base_run_cap_s(), ceiling_s=run_ceiling_s())


def run_cap_for(estimated_seconds: float | None) -> int:
    """The guard of a run planned to take `estimated_seconds` at the planning rate
    (CELLS_PER_SECOND): see run_guard. The base cap when nothing was planned."""
    if not estimated_seconds or estimated_seconds <= 0:
        return base_run_cap_s()
    return run_guard(float(estimated_seconds) * CELLS_PER_SECOND).guard_seconds


def fits_one_run(estimated_seconds: float) -> bool:
    return RUN_CAP_HEADROOM * float(estimated_seconds) <= run_ceiling_s()


def machine_for_plan(workspace, plan: dict | None, *, user_cells: int = 0) -> dict:
    """RUN-5 FOR cfMesh: where the case written in `workspace` runs, from its run plan - the Cloud
    Run job, or (its estimated time with the margin past the job's wall) the smallest VM, which has
    no such wall. RUN-9: a cell count the USER asked for (`user_cells`, their budget) past the
    standard machine's runs on the VM whose memory carries it. RUN-13: a plan of at least MM.SPEED_CELLS cells runs on
    the speed machine (more cores), even when it fits the Cloud Run job. Written into the workspace
    (contracts/mesh_machine) and returned."""
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.contracts.native_time import CLOUD_RUN_WALL_S
    # THE FILES IT WILL WRITE, from the plan (RUN-7): the machine's disk - and the Cloud Run job's
    # memory, which holds its files - are sized by the mesh the plan expects, not left at nothing
    try:
        cells = max(0, int((plan or {}).get("estimated_cells") or 0))
    except (TypeError, ValueError):
        cells = 0
    decision = MM.choose(process_gib=0.0, workspace_gib=cells * MM.FLOW_FILE_BYTES_PER_CELL / 2**30,
                         why="cfMesh run plan")
    if int(user_cells or 0) > MM.normal_cells():
        # RUN-9: the user's own count past the standard machine's cells runs on a VM that carries it
        decision = MM.for_cells(max(int(user_cells), cells), why="the cell count asked for")
    elif (plan or {}).get("over_limit") and cells > MM.normal_cells():
        # PLAN-cfd-8: an internal plan still over the standard machine once nothing more could be made coarser runs
        # where its memory fits, never on a machine sized for its files alone (our other plans move for time only)
        decision = MM.for_cells(cells, why="the cells the plan comes to")
    seconds = (plan or {}).get("estimated_seconds")
    # RUN-13: a plan of at least MM.SPEED_CELLS cells (its estimate, or the user's own count) runs on the speed machine
    decision = MM.for_time(decision, planned_s=float(seconds) if seconds else None,
                           wall_s=float(CLOUD_RUN_WALL_S), cells=float(max(cells, int(user_cells or 0))))
    MM.write(workspace, decision)
    if decision.get("where") == "gce":
        logger.warning("cfMesh run plan: %s", decision.get("words"))
    return decision


def planned_run_cap(workspace) -> int | None:
    """The cap for the case written in `workspace`, from its run plan (RUN_PLAN_FILE) - None when
    the case carries no plan, and the base cap stands."""
    try:
        plan = json.loads((Path(workspace) / RUN_PLAN_FILE).read_text())
    except (OSError, ValueError, TypeError):
        return None
    cap = plan.get("run_cap_s") if isinstance(plan, dict) else None
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0:
        return None
    return int(cap)


def external_wall_cell(surface_area_m2: float, cell_budget: int, n_layers: int,
                       L: float) -> float:
    """The default wall cell for external flow (metres): the size at which the wall's faces, times
    the shell depth and the layers, fill EXTERNAL_WALL_BUDGET_SHARE of the budget - never coarser
    than the old L/20."""
    area = max(float(surface_area_m2 or 0.0), 0.0)
    if area <= 0.0 or not cell_budget:
        return L / 20.0
    depth = EXTERNAL_SHELL_DEPTH + max(0, int(n_layers))
    cell = (area * depth / (EXTERNAL_WALL_BUDGET_SHARE * float(cell_budget))) ** 0.5
    return min(cell, L / 20.0)


#: CFDREQ-45: THE BUILDER'S SIZES HAVE A FLOOR. A model-chosen wall cell or background (far) cell on an external body
#: may be finer than the product's own rule (external_wall_cell; the background at its largest extent over
#: BACKGROUND_FACTOR), never coarser than this many times it - two octree levels. Measured on the 123 external board
#: parts (batch 5, testlab-4): the 20 cfMesh meshes landed at 0.7-1.7 x the rule's wall cell (median 1.1), snappy's
#: 225 at median 2.7 x (p90 5.1 x), while the builder's "default L/20" is 20 x the rule at the median (p10 5 x) - a
#: 1.3 m aircraft came out at 35 mm wall cells and 29 k cells in all
EXTERNAL_SIZE_FLOOR_MULTIPLE = 4.0
#: the background's own rule: the domain's largest extent over this many cells (the strategy's max_cell_factor default)
BACKGROUND_FACTOR = 40.0
RULE_SIZE_FLOOR = "CFDREQ-45"


def external_size_floor(ask, strategy: dict, *, rule_wall: float, largest_extent: float) -> tuple[dict, str]:
    """CFDREQ-45: the builder's `strategy` with its wall_cell no coarser than EXTERNAL_SIZE_FLOOR_MULTIPLE x
    `rule_wall` and its background no coarser than that multiple of the rule's (max_cell_factor no lower than
    BACKGROUND_FACTOR / the multiple), and one plain sentence when the floor acted ("" when it did not). A size or a
    cell count the user typed wins: nothing is changed then (their words are told by CFDREQ-1)."""
    from meshpipeline.engines.thin_body import sizes_typed
    if ask is not None and (sizes_typed(ask) or ask.user_budget()):
        return strategy, ""
    out = dict(strategy or {})
    said: list[str] = []
    w = out.get("wall_cell")
    top = EXTERNAL_SIZE_FLOOR_MULTIPLE * float(rule_wall or 0.0)
    if w is not None and top > 0.0 and float(w) > top * (1.0 + 1e-9):
        out["wall_cell"] = top
        said.append(f"the cells on your model are {_mm_words(top)}, not the {_mm_words(float(w))} first planned")
    f = out.get("max_cell_factor")
    f_min = BACKGROUND_FACTOR / EXTERNAL_SIZE_FLOOR_MULTIPLE
    if f is not None and float(f) < f_min and largest_extent > 0.0:
        out["max_cell_factor"] = f_min
        said.append(f"the cells far from it are {_mm_words(largest_extent / f_min)}, not "
                    f"{_mm_words(largest_extent / max(float(f), 4.0))}")
    if not said:
        return out, ""
    logger.warning("cfMesh: %s - the builder's sizes held to %g x the rule's (wall rule %.4g m): %s",
                   RULE_SIZE_FLOOR, EXTERNAL_SIZE_FLOOR_MULTIPLE, float(rule_wall), "; ".join(said))
    text = " and ".join(said) + ": that is the coarsest our sizing rule allows for a model this size"
    return out, text[0].upper() + text[1:]


def _mm_words(m: float) -> str:
    return f"{m:.3g} m" if m >= 1.0 else f"{m * 1e3:.3g} mm"


def snap_to_octree(max_cell: float, wall_cell: float) -> float:
    """The octree cell (max_cell / 2^n) no finer than `wall_cell`, nudged up so cfMesh stops at that
    level: it refines a cell while it is larger than the size asked."""
    import math
    if not (max_cell > 0.0 and wall_cell > 0.0) or wall_cell >= max_cell:
        return wall_cell
    n = int(math.floor(math.log2(max_cell / wall_cell) + 1e-9))
    return max_cell / (2 ** n) * 1.001


def _plan_run(*, volume: float, max_cell: float, wall_cell: float, wall_area: float | None,
              n_layers: int, coarsest: float, fit: bool) -> dict | None:
    """The run plan of a case: its estimated cells and time, the cap that gives it, whether it fits
    one run - and, with `fit`, the wall cell made one octree level coarser at a time (each level
    a quarter of the wall's cells) while it would not, never past `coarsest`. None when the cells
    cannot be estimated."""
    est = estimate_cells(volume=volume, max_cell=max_cell, wall_cell=wall_cell,
                         wall_area=wall_area, n_layers=n_layers)
    if est is None:
        return None
    asked, levels = est, 0
    while (fit and not fits_one_run(est / CELLS_PER_SECOND)
           and wall_cell * 2.0 <= coarsest * (1.0 + 1e-6)):
        wall_cell *= 2.0
        levels += 1
        est = estimate_cells(volume=volume, max_cell=max_cell, wall_cell=wall_cell,
                             wall_area=wall_area, n_layers=n_layers) or est
    seconds = est / CELLS_PER_SECOND
    plan: dict[str, Any] = {"estimated_cells": int(est), "cells_per_second": CELLS_PER_SECOND,
            "estimated_seconds": round(seconds, 1), "run_cap_s": run_cap_for(seconds),
            "fits": fits_one_run(seconds), "wall_cell": wall_cell,
            "guard": run_guard(est).as_dict()}
    if levels:
        plan.update(coarsened_levels=levels, cells_before=int(asked), note=(
            f"The wall cells were made {levels} level{'s' if levels != 1 else ''} coarser "
            f"({int(asked):,} -> {int(est):,} cells) so the run fits the "
            f"{run_ceiling_s() // 60}-minute limit of one cfMesh run."))
    if not plan["fits"]:
        plan["note"] = (f"About {int(est):,} cells, about {seconds / 60:.0f} minutes of cfMesh: more "
                        f"than one run may take ({run_ceiling_s() // 60} minutes), even with the "
                        "coarsest wall this body allows.")
    if levels or not plan["fits"]:
        logger.warning("cfMesh run plan: %s", plan.get("note"))
    return plan


#: INTERNAL FLOW: the cells cfMesh is asked to put across the passage - the wall band at its
#: radius, the background at the typical one, each narrow passage at its own. The resolution
#: floor counts 12 at the narrowest wall, on the delivered mesh's own boundary edges and chords,
#: and those scatter round the size planned on the staged wall. Sized for 13 - the shared target,
#: half a cell over the floor - every dev-side cfMesh mesh refused at the floor in the verify-5fix
#: sweep (bar one that had meshed the wall's metal) read just under it at its 5th percentile:
#: 11.0, 11.2, 11.6, 11.6, 11.6 (the mitral phantom's atrium cover and four venturi orifice
#: parts). 15 gives the reading two cells of room (about 1.5x the background cells of 13; the
#: ceiling of 40 is untouched, and internal_band_cells below takes much of the cost back).
CFMESH_CELLS_ACROSS = 15.0
#: ...and the fewest a wall point may get before it is refined: the wall band once it is put on the
#: octree, and the narrow-passage detection. cfMesh refines a cell by halving while it is larger
#: than the size asked, so a band asked for 0.1% under the background cell costs a whole level -
#: twice the cells across, eight times the cells in the band. annular_006 asked 1.55269 mm under a
#: 1.55492 mm background and came out at 6.3 M cells in 1,237 s of a 1,200 s cap; annular_010 at
#: 6.0 M in 1,335 s (verify-5fix). So the band is put on the octree by what it must hold
#: (internal_band_cells), not by a size a hair off. Half a cell under the 15 asked: at 15 itself,
#: the reading's own scatter along a plain pipe (14.98 here, 15.02 there) boxed whole walls one
#: level finer - 16 to 31 times the cells on five dev bends, reducers and transitions, offline.
CFMESH_MIN_CELLS_ACROSS = CFMESH_CELLS_ACROSS - 0.5
COARSER_PLAN_RULE = "PLAN-cfd-8"
#: PLAN-cfd-8: a level coarser at the wall is taken only when it cuts the plan's estimate by at least this share.
#: Where the wall carries the count a level cuts it four to eight times; abc 00063401's 210 M cells were 209.3 M
#: of narrow-gap boxes priced at their own cells, and eight levels (0.85 mm to 218 mm) cut 0.3% of it.
MIN_LEVEL_CUT = 0.25
#: ...and never past this many cells across the typical passage (its median diameter over the wall cell): a
#: passage with fewer has no flow profile left in it (63401's eighth level left 0.06 across).
USABLE_WALL_CELLS_ACROSS = 2.0
#: When the background cell is at most this much coarser than the band needs, the whole background
#: is made that little finer (at most twice its cells) rather than the band a whole level finer
#: (eight times the cells over a band that, in a tube, is most of the fluid).
BAND_BACKGROUND_SHRINK = 2.0 ** (1.0 / 3.0)
#: Narrow passages are detected this far under CFMESH_MIN_CELLS_ACROSS (see the call).
NARROW_DETECT_FACTOR = 0.99


def internal_band_cells(max_cell: float, wall_cell: float, band_radius: float, *,
                        min_across: float = CFMESH_MIN_CELLS_ACROSS,
                        shrink: float = BAND_BACKGROUND_SHRINK) -> tuple[float, float]:
    """(background cell, wall band cell) for an internal band of `band_radius`, on the octree:
      * the background already puts `min_across` across the band - the band IS the background
        (no refinement at all, the wall asks for exactly maxCellSize);
      * it is short by no more than `shrink` - the background is made just fine enough instead;
      * else the coarsest level (max_cell / 2^n) holding `min_across`, nudged 0.1% up so cfMesh
        stops there - or `wall_cell` when that is coarser than the level (between two levels;
        cfMesh's halving lands on the finer one either way)."""
    if not (max_cell > 0.0 and wall_cell > 0.0 and band_radius > 0.0):
        return max_cell, wall_cell
    need = 2.0 * band_radius / float(min_across)
    if max_cell <= need * (1.0 + 1e-9):
        return max_cell, max_cell
    if max_cell <= shrink * need:
        return need, need
    n = 0
    while n < 12 and max_cell / 2 ** n > need * (1.0 + 1e-9):
        n += 1
    level = max_cell / 2 ** n
    if level < wall_cell:
        return max_cell, wall_cell
    return max_cell, level * 1.001


def _feature_volume(f: dict) -> float:
    """The volume (m^3) one builder refinement (objectRefinements) covers; 0 for a line or a
    feature that does not read."""
    import math
    try:
        typ = str(f.get("type", "box")).strip().lower()
        if typ == "box":
            return abs(float(f["lengthX"]) * float(f["lengthY"]) * float(f["lengthZ"]))
        if typ == "sphere":
            return 4.0 / 3.0 * math.pi * abs(float(f["radius"])) ** 3
        if typ == "cone":
            h = math.dist([float(v) for v in f["p0"]], [float(v) for v in f["p1"]])
            r0, r1 = abs(float(f["radius0"])), abs(float(f["radius1"]))
            return math.pi * h * (r0 * r0 + r0 * r1 + r1 * r1) / 3.0
    except (KeyError, TypeError, ValueError):
        return 0.0
    return 0.0


def octree_cell(max_cell: float, cell: float) -> float:
    """The cell cfMesh actually makes where `cell` is asked: it halves the background (max_cell)
    while a cell is larger than the size asked, so it lands on the first level at or under it. A
    wall asked at 0.121 mm under a 0.543 mm background is meshed at 0.068 mm - 5.6 times the cells
    of the size asked (the carotid tube of the aiguard lab, 32.7 M cells)."""
    import math
    if not (max_cell > 0.0 and cell > 0.0) or cell >= max_cell:
        return cell
    return max_cell / 2.0 ** math.ceil(math.log2(max_cell / cell) - 1e-9)


def _add_to_plan(plan: dict | None, cells: float) -> None:
    """`cells` more in a run plan's estimate, its time, cap and fit following."""
    if plan is None or not plan.get("estimated_cells") or not cells or cells <= 0.0:
        return
    plan["estimated_cells"] = int(float(plan["estimated_cells"]) + float(cells))
    secs = plan["estimated_cells"] / CELLS_PER_SECOND
    plan.update(estimated_seconds=round(secs, 1), run_cap_s=run_cap_for(secs), fits=fits_one_run(secs))


def _planned_total(*, base: float | None, narrow: list, wall_cell: float, max_cell: float,
                   features: list, cell_floor: float = 0.0) -> float | None:
    """The cells a rendered case plans: `base` (the background, the wall band and the layers, at
    the octree levels cfMesh lands on) plus the narrow-passage boxes and the builder's own
    refinements, each at its whole volume over its cell (gap_sizing.box_cost(whole_box=True): cfMesh
    refines every cell inside an objectRefinement). None when there is no base to add to."""
    if base is None or not (base == base) or base < 0.0:
        return None
    from meshpipeline.engines.gap_sizing import box_cost
    total = float(base) + box_cost(narrow or [], wall_cell, whole_box=True)
    for f in features or []:
        if not isinstance(f, dict) or f.get("cellSize") is None:
            continue
        try:
            c = octree_cell(max_cell, max(float(f["cellSize"]), float(cell_floor or 0.0)))
        except (TypeError, ValueError):
            continue
        if c > 0.0:
            total += _feature_volume(f) / c ** 3
    return total


def planned_cells_on_record(workspace) -> int | None:
    """EngineSpec.planned_cells_on_record for cfMesh: the cells the case written in `workspace`
    was planned at, from the run plan render_cfmesh_case wrote beside it (RUN_PLAN_FILE,
    `estimated_cells`). None when the case carries no plan - nothing is estimated from meshDict."""
    try:
        plan = json.loads((Path(workspace) / RUN_PLAN_FILE).read_text())
    except (OSError, ValueError, TypeError):
        return None
    v = plan.get("estimated_cells") if isinstance(plan, dict) else None
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def planned_cells_of(configured: dict) -> int | None:
    """EngineSpec.planned_cells for cfMesh: the planned cells a configure_mesh result carries."""
    v = (configured or {}).get("planned_cells") if isinstance(configured, dict) else None
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def wall_function_bore(passage_d: float, patches, port_widths: dict | None) -> float:
    """CFDREQ-20: the bore a wall-function wall cell is chosen on (CFDREQ-18): the passage measured (twice its median
    radius), else the inlets' widths (each lid's hydraulic diameter, the widest inlet - snappyHexMesh's bore is its
    inlet's too), else the widest opening's. 0.0 when the case has neither."""
    if passage_d and float(passage_d) > 0.0:
        return float(passage_d)
    widths: dict[str, float] = {}
    for name, w in (port_widths or {}).items():
        try:
            if float(w) > 0.0:
                widths[str(name)] = float(w)
        except (TypeError, ValueError):
            continue
    inlets = [widths[str(p.get("name"))] for p in patches or []
              if isinstance(p, dict) and str(p.get("type") or "") == "inlet" and str(p.get("name")) in widths]
    return max(inlets or list(widths.values()) or [0.0])


def render_cfmesh_case(workspace, *, surface_file: str, wall_patch: str,
                       patches: list, body_bbox, L: float,
                       domain_min, domain_max, strategy: dict | None = None,
                       cell_budget: int | None = None,
                       default_boundary: bool = True,
                       passage_radius: dict | None = None,
                       passage_field: tuple | None = None,
                       max_halvings: int = 4, snap_wall: bool = False,
                       wall_area: float | None = None, fit_run: bool = False,
                       wall_ceiling: float | None = None,
                       accept_fewer: bool = False,
                       port_widths: dict | None = None,
                       internal_wall_area: float | None = None,
                       wake: Any = None, internal: bool = False,
                       thin_surface: Path | None = None) -> dict:
    ws = Path(workspace)
    strategy = strategy or {}
    ext = [float(domain_max[i] - domain_min[i]) for i in range(3)]
    vol = max(ext[0] * ext[1] * ext[2], 1e-30)
    # CFDREQ-1: THE USER'S REQUIREMENTS from their notes (engines/cfd_requirements) - the one seam. None: every line
    # below writes exactly the case it always has
    from meshpipeline.engines import cfd_requirements as CR
    _ask = CR.Ask.of(ws, "cfmesh")
    if _ask is not None:
        strategy = CR.cfmesh_strategy(_ask, strategy, length_m=L)
        if _ask.user_budget() or _ask.floor is not None:
            import meshpipeline.settings.policy as _polr
            from meshpipeline.contracts import mesh_machine as _MM
            # CFDREQ-3 x RUN-9: the user's count up to the largest machine - a plan past the standard machine's
            # cells runs on a bigger one (machine_for_plan)
            cell_budget = _ask.budget(int(cell_budget or _polr.CELL_HARD_LIMIT), hard=_MM.ceiling_cells())
    # RUN-18: what the plan may GROW to for what the part needs (its thin parts, narrow passages, a finer wall) - the
    # user's own count, else the size built without asking; `cell_budget` stays the base plan's sizing budget
    # (a budget under the standard machine's - a pass cut coarser, a caller's own - stays the limit it set)
    import meshpipeline.settings.policy as _pol_n
    from meshpipeline.engines import cell_need as _CN
    # TIME-tmp1: the base plan fits what is left of the attempt's share of the run's time (engines/cell_need.time_fit)
    _fit = _CN.time_fit()
    if _fit is not None and int(cell_budget or _pol_n.CELL_HARD_LIMIT) > _fit:
        logger.info("cfMesh: budget %s -> %d cells to fit this attempt's share of the run's time (%s)",
                    cell_budget, _fit, _CN.RULE_FIT)
        cell_budget = int(_fit)
    _theirs = _ask is not None and (_ask.user_budget() or _ask.floor is not None)
    _grow_lim = (int(cell_budget) if cell_budget and (_theirs or int(cell_budget) < int(_pol_n.CELL_HARD_LIMIT))
                 else int(_CN.job_limit(_ask)))

    # maxCellSize = COARSE background cell. factor is (largest extent / cell);
    # higher factor = finer background. cfMesh refines DOWN from this, so a
    # coarse background keeps even a large far-field cheap.
    factor = max(4.0, float(strategy.get("max_cell_factor", BACKGROUND_FACTOR)))
    max_cell = max(ext) / factor
    # BUDGET CLAMP: keep the background grid under 40% of the cell budget so the
    # wall shell + any objectRefinements have headroom. Coarsen (raise) max_cell
    # if the strategy asked for a background finer than the budget allows.
    if cell_budget:
        floor_cell = (vol / (0.4 * cell_budget)) ** (1.0 / 3.0)
        if max_cell < floor_cell:
            max_cell = floor_cell
    if _ask is not None:
        max_cell = CR.cfmesh_max_cell(_ask, max_cell, vol)
    # wall refinement cell (absolute m): default L/20, never finer than
    # max_cell/16 (cfMesh halves - an unreachable size just wastes the run).
    wall_cell = float(strategy.get("wall_cell", L / 20.0))
    # PASSAGE CAPS (internal flow): whatever the strategy asked for, the wall band is no
    # coarser than CFMESH_CELLS_ACROSS (15) across its passage and the background no coarser
    # than 15 across the typical one, with the band one radius thick so a narrow passage is
    # filled at the wall size end to end - then put on the coarsest octree level that still holds
    # CFMESH_MIN_CELLS_ACROSS (internal_band_cells). L/20 put 2.7 cells across a 173 mm bore on
    # a 1.26 m reducer.
    _caps: dict = {}
    _band_r = 0.0               # the band radius the caps sized the wall for, when they did
    if passage_radius and passage_radius.get("p05") and passage_radius.get("median"):
        from meshpipeline.engines.passage import size_caps
        _caps = size_caps(passage_radius, target=CFMESH_CELLS_ACROSS)
        max_cell = min(max_cell, _caps["max_cell"])
        _asked = strategy.get("wall_cell")
        # the wall size is the caps' own unless the builder asked for a finer one (a retry
        # answering the resolution floor), which stands as asked
        if _asked is None or float(_asked) >= _caps["wall_cell"]:
            _band_r = float(passage_radius.get("band") or passage_radius["p05"])
        wall_cell = min(wall_cell, _caps["wall_cell"])
    # NOTE-13: THE CONTROLS the user's words set - cells across the passage is the wall band's cell (its typical
    # width / N), the one seam (control_appliers.cfmesh_cells_across); what the octree builds is said below
    _passage_d = 2.0 * float((passage_radius or {}).get("median") or 0.0)
    _asked_across = None
    if _ask is not None:
        # a flow through a passage: the case measured its passage, or it has openings of its own
        _knobs = _ask.controls({"internal": bool(passage_radius) or bool(port_widths), "passage_d": _passage_d,
                                "wall_cell": wall_cell})
        if float(_knobs["wall_cell"]) != wall_cell:
            wall_cell, _band_r = float(_knobs["wall_cell"]), 0.0
            _asked_across = (_ask.req.get("controls") or {}).get("cells_across")
            max_halvings = max(int(max_halvings), math.ceil(math.log2(max(max_cell / wall_cell, 1.0))))
        elif (_bore := wall_function_bore(_passage_d, patches, port_widths)) > 0.0 and wall_cell > 0.0:
            # CFDREQ-18: in wall-function mode the wall cell is chosen with the first layer the y+ gives (its
            # stack is half the wall cell here); the band's finer cells would squash it, so there is none.
            # CFDREQ-20: on the passage measured, else on the openings' bore - a case whose passage reading did not
            # close (no passage_radius) kept the builder's 0.7 mm wall cells and a y+ 0.5 wall
            _n0 = max(1, int(round(_bore / wall_cell)))
            _n_wf = CR.wall_function_bore_cells(_ask, bore_D=_bore, cells_across=_n0,
                                                cap_rel=CR.CFMESH_STACK_REL)
            if _n_wf < _n0:
                wall_cell, _band_r = min(max_cell, _bore / _n_wf), 0.0
            # CFDREQ-31: cfMesh builds its one wall-function layer at about half the cell it stands on, whatever the
            # cap says - where the y+ layer is thinner than that the wall cell is refined to it and the background
            # moved so the halvings land on it (a layer planned at 0.37 of a 5.87 mm cell came out 1.37 x the plan,
            # 00134075); never coarsened (the gap plan refines a coarser wall back: 00185618 102k -> 503k cells)
            _one = CR.cfmesh_one_layer_cells(
                _ask, bore_D=_bore, max_cell=max_cell, wall_cell=wall_cell,
                growth=float(strategy.get("thickness_ratio", 1.2)), min_background=((vol / (0.4 * cell_budget)) ** (1.0 / 3.0) if cell_budget else 0.0))
            if _one is not None:
                wall_cell, max_cell, _band_r = _one[0], _one[1], 0.0
    wall_cell = max(wall_cell, max_cell / float(2 ** max(1, int(max_halvings))))
    if snap_wall:
        # a wall size the engine chose from the budget: the octree level at or above it
        wall_cell = snap_to_octree(max_cell, wall_cell)
    elif _band_r > 0.0:
        # ...and the internal band the same way, by the cells it must put across the band
        max_cell, wall_cell = internal_band_cells(max_cell, wall_cell, _band_r)
    # PASSAGE CEILING: neither the wall band nor a refinement box may cut finer than 40 cells
    # across the narrowest passage (the top of industry practice). A builder that asked for
    # 79 across turned a tee into 16.4 M hexes, an 886 MB deliverable and a 161-minute run.
    _floor = float(_caps.get("wall_cell_floor") or 0.0)
    wall_cell = max(wall_cell, _floor)
    _ask_local, _ask_boxes = "", []
    if _ask is not None:
        wall_cell, _floor, _fit, max_cell = CR.cfmesh_wall(_ask, wall_cell, max_cell, _floor)
        fit_run = fit_run and _fit
        _ask_local, _ask_boxes, wall_cell = CR.cfmesh_local(
            _ask, patches, wall_patch, max_cell=max_cell, wall_cell=wall_cell, floor=_floor,
            body_bbox=body_bbox, domain=(domain_min, domain_max), budget=cell_budget, roles=CR.port_roles(ws),
            internal=internal)
    _thick = (f" refinementThickness {_caps['refinement_thickness']:.6g};" if _caps else "")

    # THE RUN, TIMED BEFORE IT RUNS (CELLS_PER_SECOND): the cap it gets, and - for a wall the
    # engine sized itself (fit_run) - one octree level coarser at a time, while the plan would not
    # fit the longest run allowed, never coarser than `wall_ceiling` (the old L/20 by default)
    plan = _plan_run(volume=vol, max_cell=max_cell, wall_cell=wall_cell, wall_area=wall_area,
                     n_layers=max(0, int(strategy.get("n_layers", 0))),
                     coarsest=(wall_ceiling if wall_ceiling else L / 20.0), fit=fit_run)
    if plan is not None:
        wall_cell = plan["wall_cell"]
    if _ask is not None:
        wall_cell = CR.cfmesh_fit_count(_ask, volume=vol, max_cell=max_cell, wall_cell=wall_cell,
                                        wall_area=wall_area, n_layers=max(0, int(strategy.get("n_layers", 0))))
        # CFDREQ-13: the wall treatment's first layer fitted to the wall cell cfMesh lands on
        # CFDREQ-16: a grown stack only where the passage has room for it (its cells across the narrowest 5%) - the
        # wall band refined to that first when the cell budget affords it, else the plan's short stack, said
        _p05 = float((passage_radius or {}).get("p05") or 0.0)
        _across = (2.0 * _p05 / wall_cell) if _p05 > 0 and wall_cell > 0 else None
        if _across is not None and _ask.treatment == "resolved" and _ask.n_layers is None \
                and _across < CR.GROW_MIN_CELLS_ACROSS:
            _fine = 2.0 * _p05 / CR.GROW_MIN_CELLS_ACROSS
            _wall_a = float(internal_wall_area or wall_area or 0.0)
            _r_t = float((passage_radius or {}).get("median") or _p05)
            _n_grow = CR.MAX_BRIDGE_LAYERS
            _cost = internal_estimate(max_cell=max_cell, wall_cell=octree_cell(max_cell, _fine), thickness=0.0,
                                      n_layers=_n_grow, wall_area=_wall_a, typical_radius=_r_t)
            _lim = _grow_lim                    # RUN-18
            if _wall_a > 0.0 and 0.0 < _cost <= _lim:
                strategy = dict(strategy, wall_cell=_fine)
                _ask.layer_note = (f"the passage is {_across:.1f} wall cells across at its narrowest: 12 are needed "
                                   f"for a full layer stack - the wall cells were refined to "
                                   f"{_fine * 1e3:.3g} mm for it (about {int(_cost):,} cells)")
                logger.info("cfMesh: CFDREQ-16 - the wall band refined from %.4g to %.4g m so the passage holds %d "
                            "cells across for the grown stack (about %d cells)", wall_cell, _fine,
                            CR.GROW_MIN_CELLS_ACROSS, int(_cost))
                wall_cell, _across = _fine, float(CR.GROW_MIN_CELLS_ACROSS)
            elif _wall_a > 0.0 and _cost > _lim:
                _ask.layer_note = (f"the passage is {_across:.1f} wall cells across at its narrowest: 12 are needed "
                                   f"for a full layer stack - the short stack is kept: a finer mesh would need about "
                                   f"{int(_cost):,} cells, over the {_lim:,} this run may build")
        strategy = CR.cfmesh_layer_fit(_ask, strategy, wall_cell, cells_across=_across)
        if _asked_across:
            # the cells across the passage the octree really builds (cfMesh lands on max / 2^n), against the ask
            CR.cfmesh_cells_built(_ask, _asked_across, passage_d=_passage_d,
                                  wall_cell=octree_cell(max_cell, wall_cell))

    # EVERY OPENING, ITS OWN CELLS ACROSS (PLAN-cfd-2): a port narrower than PORT_CELLS_ACROSS wall
    # cells gets its own finer cell, on the port's surface only - an outlet smaller than a cell came
    # back with no faces (a hot-end nozzle's 5 outlets at 19 k cells, census bucket 1b)
    from meshpipeline.engines.resolution_policy import PORT_CELLS_ACROSS
    _port_cells: dict[str, float] = {}
    # LAD-cfd-8: an opening the port-area gate refused on the attempt before gets half its cell
    from meshpipeline.engines.gate_facts import missed_ports
    _missed = missed_ports(ws)
    for _pn, _pw in sorted((port_widths or {}).items()):
        try:
            _c = float(_pw) / float(PORT_CELLS_ACROSS)
        except (TypeError, ValueError):
            continue
        if str(_pn) in _missed:
            _c = 0.5 * min(_c, wall_cell)
        if 0.0 < _c < wall_cell and _pn != wall_patch:
            _port_cells[str(_pn)] = max(_c, _floor, max_cell / float(2 ** 12))
    _local = "".join(f"    {_pn} {{ cellSize {_c:.6g}; }}\n" for _pn, _c in _port_cells.items())
    _picked = ""
    if _ask is not None:
        _local += _ask_local
        # CFDREQ-34: a size typed with faces picked on the model - each picked place's own surface refined to it
        _picked = CR.cfmesh_picked(_ask, ws, max_cell=max_cell, wall_cell=wall_cell, floor=_floor,
                                   layers=max(0, int(strategy.get("n_layers", 0))),
                                   box=body_bbox if body_bbox is not None else (
                                       (domain_min, domain_max) if domain_min is not None else None))
    dict_parts = [
        _MESHDICT_HDR,
        f'surfaceFile "{surface_file}";\n',
        f"maxCellSize {max_cell:.6g};\n",
        f"localRefinement\n{{\n    {wall_patch} {{ cellSize {wall_cell:.6g};{_thick} }}\n{_local}}}\n",
    ]
    if _picked:
        dict_parts.append(f"surfaceMeshRefinement\n{{\n{_picked}}}\n")
    # NARROW PASSAGES, LOCALLY. The band above is sized for the passage most of the wall bounds;
    # where a passage is narrower than that cell carries at the floor, a box refines it to 13
    # across its own narrowest point - and only there (engines/passage.narrow_passage_regions).
    # Sized from the narrowest passage everywhere, the Fluent aorta's 20 mm trunk was cut at its
    # 3 mm branches' cell and cartesianMesh had made no mesh after 47 minutes; sized from the
    # typical one, a tee came in at 11.5 across where the floor is 12 (2026-10-04).
    # passage_field: (points, radius, wall area per point) of the staged wall.
    # SIZED FROM THE MEASURED NARROWEST GAP (engines/gap_sizing): every narrow spot gets its box
    # at the full count, and what that costs - with the background, the wall band and the layers
    # it comes on top of - is checked against the cell budget BEFORE cfMesh runs. The boxes used
    # to be held to half the budget and the rest dropped, to be refused at the floor after the run.
    _narrow: list = []
    _necks: list = []                    # INS-32: the narrow spots an opening depends on
    (Path(ws) / NECK_SPOTS_FILE).unlink(missing_ok=True)       # INS-36: this plan's spots only
    _neck_stop = ""
    _narrow_note = ""
    _gap = None
    _base: float | None = None           # the internal fill without the boxes, when costed
    _planned_base: float | None = None   # ...and at the octree levels cfMesh lands on (AIG-2)
    if passage_field is not None and _caps:
        from meshpipeline.engines import gap_sizing as GS
        from meshpipeline.engines.passage import narrow_passage_regions
        _areas = passage_field[2] if len(passage_field) > 2 else None
        # 1% under the band's own minimum: a band put on an octree level is nudged 0.1% up
        # (internal_band_cells), and its own walls must not read as narrow and be boxed one level
        # finer - the very level the band just saved
        # THE RESOLUTION LADDER'S RUNG (engines/resolution_policy, LAD-cfd-1): a retry after a
        # sound mesh short of the floor detects and sizes the narrow spots `factor` times finer -
        # locally, in their boxes; the band and the background keep their cells (PLAN-cfd-1)
        from meshpipeline.engines.resolution_policy import factor_of
        _rung = factor_of(ws)
        _detect = NARROW_DETECT_FACTOR * CFMESH_MIN_CELLS_ACROSS * _rung

        _n_layers = max(0, int(strategy.get("n_layers", 0)))

        def _regions_at(t: float) -> list:
            boxes = list(narrow_passage_regions(
                passage_field[0], passage_field[1], cell_m=wall_cell, areas=_areas,
                target=t, detect=_detect, budget_cells=None) or [])
            if _areas is not None and _n_layers > 0:
                # a box's finer wall carries its own wall layers, added after refinement
                for b in boxes:
                    ids, c = b.get("point_ids"), float(b.get("cell_needed_m") or 0.0)
                    if ids is not None and len(ids) and 0.0 < c < wall_cell:
                        wall = float(sum(float(_areas[i]) for i in ids))
                        b["layer_cells"] = _n_layers * wall * (1.0 / c ** 2 - 1.0 / wall_cell ** 2)
            return boxes
        _limit = _grow_lim                     # RUN-18: the narrow passages grow the plan up to it
        if _areas is not None:
            _thick_m = float(_caps.get("refinement_thickness") or 0.0)
            _base = (GS.fill_cells(_areas, passage_field[1], max_cell)
                     + GS.fill_cells(_areas, passage_field[1], wall_cell,
                                     depth=_thick_m or None)
                     + _n_layers * float(sum(_areas)) / wall_cell ** 2)
            _eff = octree_cell(max_cell, wall_cell)
            _planned_base = (GS.fill_cells(_areas, passage_field[1], max_cell)
                             + GS.fill_cells(_areas, passage_field[1], _eff,
                                             depth=_thick_m or None)
                             + _n_layers * float(sum(_areas)) / _eff ** 2)
        # costed as cfMesh refines a box: EVERY cell inside it (objectRefinements), never only
        # the passage the wall points bound - priced at its fluid, a valve cage adapter's boxes
        # read 2.3 M and cartesianMesh made 20.2 M cells (lab, 2026-10-21)
        _gap = GS.plan_gaps(_regions_at, cell_m=wall_cell, budget=_limit, limit=_limit,
                            base_cells=_base, target=CFMESH_CELLS_ACROSS * _rung,
                            accept_fewer=accept_fewer, whole_box=True)
        _gap.write(ws)
        _narrow = list(_gap.regions)
        if _gap.status == GS.OVER_LIMIT:
            # not even the fewest cells across fit beside the rest of the mesh (the plain mesh
            # nearly fills the limit): meshed as before gap sizing - the boxes held to half the
            # budget - and never stopped before meshing; the gate measures the mesh.
            # INS-32: but first the spots an opening (or a passage piece) reaches the rest of its
            # passage only through get cells across them - at half the base, abc 63401's 0.25 mm
            # slit got 0.425 mm cells, cfMesh kept the larger region and two outlets came back with
            # no faces. What is left of the limit goes to the other spots, as before.
            _left = 0.5 * float(cell_budget or _limit)
            _spots = list(_regions_at(CFMESH_CELLS_ACROSS * _rung))
            if _spots:
                _necks, _neck_stop = neck_plan(
                    passage_surfaces(ws, surface_file), wall_patch, _spots, wall_cell=wall_cell,
                    base=float(_base or 0.0), limit=_limit)
            if _necks:
                write_neck_spots(ws, _necks)       # INS-36: a mesh that still loses the opening says them
                _left = min(_left, float(_limit) - float(_base or 0.0)
                            - GS.box_cost(_necks, wall_cell, whole_box=True))
                logger.warning("cfMesh internal plan (INS-32): %d narrow spot(s) an opening depends on, "
                               "sized first: %s%s", len(_necks),
                               ", ".join(f"{1e3 * b['width_m']:.3g} mm" for b in _necks),
                               f" - STOP: {_neck_stop}" if _neck_stop else "")
            _narrow = list(_necks) + (list(narrow_passage_regions(
                passage_field[0], passage_field[1], cell_m=wall_cell, areas=_areas,
                target=CFMESH_CELLS_ACROSS * _rung, detect=_detect,
                budget_cells=_left, whole_box=True) or []) if _left > 0.0 else [])
        _narrow_note = (_gap.words(wall_cell) + (". Options: " + " ".join(
            f"({i}) {o}" for i, o in enumerate(_gap.options(), 1))
            if _gap.status in (GS.LIMITED, GS.OVER_LIMIT) else "")
            if _gap.resolution_short else "")
    # CFDREQ-43/44: AN EXTERNAL BODY'S THIN PARTS (a wing, a fin, a trailing edge) get cells of their own size, in a
    # band round their own faces - about 4 across each region's own thickness, within what one job builds
    # (engines/thin_body). A size the user typed wins: theirs stands, and the thin parts' cells across are said
    _thin_text = ""
    _thin_cells = 0.0
    _thin_note = ""
    # RUN-19: a need record left by an earlier pass never speaks for this one
    (ws / _CN.FILE).unlink(missing_ok=True)
    if thin_surface is not None and not internal and not passage_radius:
        from meshpipeline.engines import thin_body as _TB
        _w_eff = octree_cell(max_cell, wall_cell)
        if _TB.sizes_typed(_ask):
            _thin_note = _TB.typed_words(_ask, _w_eff, thin_surface)
        else:
            _t_lim = float(_grow_lim)          # RUN-18: the thin parts grow the plan up to it
            _t_lay = max(0, int(strategy.get("n_layers", 0)))
            _t_base = float((plan or {}).get("estimated_cells") or estimate_cells(
                volume=vol, max_cell=max_cell, wall_cell=_w_eff, wall_area=wall_area, n_layers=_t_lay) or 0.0)
            # CFDREQ-51: every re-plan is budgeted on at least what the attempt before really built without its bands
            # (abc 00116175's third cfMesh attempt was planned at 3.06 M besides its bands and came to 10.9 M)
            _t_base = _TB.retry_base(ws, _t_base)
            # CFDREQ-46: the attempt after one whose wall missed the thin parts while their plan was held back plans
            # them at their full rule, within the one-job limit
            _t_full = _TB.full_rule_asked(ws, "cfmesh")
            # RUN-18: the full rule in the FIRST plan - all the room the limit leaves over the base
            _thin = _TB.for_stl(thin_surface, wall_cell=_w_eff,
                                budget_cells=_TB.full_budget(_t_base, _t_lim), n_layers=_t_lay,
                                cost_scale=_TB.CFMESH_BAND_SCALE)   # CFDREQ-47: cfMesh's bands, as measured
            if _thin is not None:
                _thin_text = _TB.cfmesh_surfaces(_thin, max_cell=max_cell, tri_dir=ws / "constant" / "triSurface")
                _thin_cells = _thin.cells if _thin_text else 0.0
                _add_to_plan(plan, _thin_cells)
                if _thin_text:
                    _at = next((i for i, d in enumerate(dict_parts) if d.startswith("surfaceMeshRefinement")), None)
                    if _at is None:
                        dict_parts.append(f"surfaceMeshRefinement\n{{\n{_thin_text}}}\n")
                    else:
                        dict_parts[_at] = dict_parts[_at][:-2] + _thin_text + "}\n"

                _thin_note = _thin.note(base_cells=_t_base, limit=_t_lim)
                _thin.write(ws, engine="cfmesh", max_cell_m=max_cell, base_cells=int(_t_base), limit=int(_t_lim),
                            full_rule=bool(_t_full))
                # RUN-18: what this part needs, said plainly; held under it, what is short and what to type
                _thin_note = _CN.write_need(ws, base_cells=_t_base, thin=_thin, limit=_t_lim,
                                            theirs=_CN.user_count(_ask) is not None) or _thin_note
            else:
                # RUN-19: no thin parts - the plan's need is its base, carried to the delivered record all the same
                _CN.write_need(ws, base_cells=_t_base, thin=None, limit=_t_lim,
                               theirs=_CN.user_count(_ask) is not None)
        if not _thin_note:
            (ws / _TB.FILE).unlink(missing_ok=True)
    # the builder's own regions stop at the ceiling; a narrow passage's box is sized for it
    _blocks = (_object_refinement_blocks([*(strategy.get("features") or []), *(_ask_boxes if _ask else [])],
                                         cell_floor=_floor)
               + _object_refinement_blocks(
                   [{"name": f"narrowPassage{i}", "type": "box", "cellSize": b["cell_needed_m"],
                     "centre": [0.5 * (b["min"][k] + b["max"][k]) for k in range(3)],
                     "lengthX": b["max"][0] - b["min"][0], "lengthY": b["max"][1] - b["min"][1],
                     "lengthZ": b["max"][2] - b["min"][2]} for i, b in enumerate(_narrow)]))
    if _ask is not None and _narrow:
        # CFDREQ-31: narrow passages meshed finer than the wall cell under the one wall-function layer - the y+ row
        # says the layer there (and cfMesh's evened layer) is about half their cell, the nearest they allow
        CR.cfmesh_thin_spot_layer(_ask, [octree_cell(max_cell, float(b["cell_needed_m"])) for b in _narrow
                                         if b.get("cell_needed_m")])
    _wake_boxes: list[dict] = []
    _wake_rec = None
    if wake is not None and max_cell > wall_cell > 0:
        # CFDREQ-28 x PLAN-cfd-7: AN EXTERNAL CASE REFINES ITS WAKE, as snappyHexMesh's does - the shared wake plan
        # (engines/wake_region) on cfMesh's own background cell and wall level, its boxes as objectRefinements and
        # costed with the case. Before, cfMesh's external case had none, so it was never the same mesh as an external
        # snappyHexMesh plan and the ladder could not move a lost layer stack to it
        import meshpipeline.settings.policy as _polw
        from meshpipeline.engines.ground_plane import ground_patch_name
        from meshpipeline.engines.wake_region import plan_wake
        _body_est = estimate_cells(volume=vol, max_cell=max_cell, wall_cell=octree_cell(max_cell, wall_cell),
                                   wall_area=wall_area, n_layers=max(0, int(strategy.get("n_layers", 0)))) \
            if wall_area else None
        _wp = plan_wake(body_min=body_bbox[0], body_max=body_bbox[1], domain_min=domain_min, domain_max=domain_max,
                        flow_axis=wake.flow_axis, base_cell=max_cell,
                        surface_level=int(round(math.log2(max_cell / wall_cell))),
                        budget_cells=float(cell_budget or _polw.CELL_HARD_LIMIT), knobs=wake.knobs,
                        ruler_m=wake.ruler_m, grounded=bool(ground_patch_name(patches or [])),
                        body_cells=float(_body_est) if _body_est else None)
        _wake_rec = _wp.record()
        # the same record snappyHexMesh's case leaves (its finalize reads it into the quality record)
        (ws / "wake_refinement.json").write_text(json.dumps(_wake_rec, indent=2))
        # each box on its octree level nudged up, as the wall's is (snap_to_octree): cfMesh refines a cell while it is
        # larger than the size asked, so an exact max_cell / 2^n went one level finer - 8x the box's cells, the
        # octree at 1.85 M on a 0.42 M plan and the size brake stopping v0.2.11's native metre-scale runs
        _wake_boxes = [{"name": f"wake{i}", "type": "box", "cellSize": snap_to_octree(max_cell, t.cell_m),
                        "centre": [0.5 * (t.box_min[k] + t.box_max[k]) for k in range(3)],
                        "lengthX": t.box_max[0] - t.box_min[0], "lengthY": t.box_max[1] - t.box_min[1],
                        "lengthZ": t.box_max[2] - t.box_min[2]} for i, t in enumerate(_wp.tiers)]
        _blocks += _object_refinement_blocks(_wake_boxes)
        logger.warning("cfMesh external wake (PLAN-cfd-7): %s", _wp.summary())
        # the wake's boxes are in the cells the run is planned at, so the machine is chosen for them and the size
        # brake measures the octree against what the case really makes (a protected near wake can cost past the body)
        _add_to_plan(plan, _wp.cells)
    if _blocks:
        dict_parts.append("objectRefinements\n{\n" + "\n".join(_blocks) + "\n}\n")

    # THE CELLS THIS CASE PLANS (AIG-2: an AI plan is compared with the rules plan on it): the
    # external run plan's model, or the internal fill the gap plan costs (background + wall band +
    # layers), each at the octree level cfMesh lands on, plus every refinement box at its whole
    # volume, as cfMesh refines one
    if plan is not None:
        _planned_base = estimate_cells(volume=vol, max_cell=max_cell,
                                       wall_cell=octree_cell(max_cell, wall_cell),
                                       wall_area=wall_area,
                                       n_layers=max(0, int(strategy.get("n_layers", 0))))
    _planned = _planned_total(
        base=_planned_base, narrow=_narrow, wall_cell=wall_cell, max_cell=max_cell,
        features=[*(strategy.get("features") or []), *(_ask_boxes if _ask else []), *_wake_boxes],
        cell_floor=_floor)
    if _planned and _thin_cells:
        _planned = int(float(_planned) + _thin_cells)
    if _ask is not None and _planned:
        # CFDREQ-3: the user's count over the case's own estimate - the wall a level coarser at a time to fit it
        _w2 = CR.cfmesh_fit_planned(_ask, wall_cell=wall_cell, max_cell=max_cell, planned=_planned)
        if _w2 > wall_cell:
            dict_parts[3] = dict_parts[3].replace(f"{wall_patch} {{ cellSize {wall_cell:.6g};",
                                                  f"{wall_patch} {{ cellSize {_w2:.6g};", 1)
            _planned = int(_planned * (wall_cell / _w2) ** 2)
            wall_cell = _w2

    # THE INTERNAL PLAN, PRICED BEFORE IT RUNS (rulebook 75): every flow through a part gets its cells
    # estimated, and a plan over the run's cell budget is made coarser at the wall - one octree level
    # at a time - before cartesianMesh starts, never found out of memory after it. A coronary tree
    # banded at its smallest outlet asked for about 85 M cells and ran out of memory on seven machines
    # in a row (the CFD board's failure hunt, 21 Nov). The user's own count is CFDREQ-3's, above.
    _budget_note = ""
    _field_areas = (passage_field[2] if passage_field is not None and len(passage_field) > 2 else None)
    if plan is None and (bool(passage_radius) or bool(port_widths)) and (
            internal_wall_area or _field_areas is not None):
        from meshpipeline.engines.gap_sizing import box_cost
        _user_count = _ask is not None and (_ask.user_budget() or _ask.floor is not None)
        _thick_m = float(_caps.get("refinement_thickness") or 0.0) if _caps else 0.0
        _n_lay = max(0, int(strategy.get("n_layers", 0)))
        _limit = _grow_lim                     # RUN-18
        _field_r = passage_field[1] if (passage_field is not None and _field_areas is not None) else None

        def _priced(w: float, m: float) -> float:
            return (internal_estimate(max_cell=m, wall_cell=octree_cell(m, w),
                                      thickness=_thick_m, n_layers=_n_lay,
                                      areas=_field_areas, radius=_field_r,
                                      wall_area=internal_wall_area,
                                      typical_radius=float((passage_radius or {}).get("median") or 0.0))
                    + box_cost(_narrow, w, whole_box=True))
        _asked = max(float(_planned or 0.0), _priced(wall_cell, max_cell))
        # a level coarser at a time: the wall first, then - once the wall is the background, as in a
        # passage the band fills - the background with it
        _med = float((passage_radius or {}).get("median") or 0.0)
        w, m, est, levels = ((wall_cell, max_cell, _asked, 0) if _user_count else
                             coarser_wall(_priced, est=_asked, wall_cell=wall_cell, max_cell=max_cell,
                                          limit=_limit, median_radius=_med))
        _box_cells = box_cost(_narrow, w, whole_box=True)
        if est > _limit:
            # what the plan still comes to, and what carries it, said plainly (the machine that carries it is
            # chosen from this count: machine_for_plan)
            _carry = (f"{_box_cells / 1e6:.3g} M of them in the {len(_narrow)} narrow-gap refinement"
                      f"{'s' if len(_narrow) != 1 else ''}, refined whole at their own cells"
                      if _box_cells >= 0.5 * est else
                      f"the wall at {w * 1e3:.3g} mm carries most of them")
            _over_note = (f"As planned the mesh comes to about {est / 1e6:.3g} M cells, more than the "
                          f"{_limit / 1e6:.3g} M one standard job builds: {_carry}.")
            logger.warning("cfMesh internal plan: %s", _over_note)
        else:
            _over_note = ""
        if levels:
            if m > max_cell:
                dict_parts[2] = f"maxCellSize {m:.6g};\n"
                max_cell = m
            # every opening keeps its own cells across at the coarser wall (PLAN-cfd-2): a port the
            # old wall cell carried may need its own cell now
            for _pn, _pw in sorted((port_widths or {}).items()):
                try:
                    _c = float(_pw) / float(PORT_CELLS_ACROSS)
                except (TypeError, ValueError):
                    continue
                if 0.0 < _c < w and _pn != wall_patch and str(_pn) not in _port_cells:
                    _port_cells[str(_pn)] = max(_c, _floor, max_cell / float(2 ** 12))
            _local = "".join(f"    {_pn} {{ cellSize {_c:.6g}; }}\n" for _pn, _c in _port_cells.items())
            if _ask is not None:
                _local += _ask_local
            dict_parts[3] = f"localRefinement\n{{\n    {wall_patch} {{ cellSize {w:.6g};{_thick} }}\n{_local}}}\n"
            _budget_note = (
                f"The wall cells were made {levels} level{'s' if levels != 1 else ''} coarser "
                f"({wall_cell * 1e3:.3g} mm -> {w * 1e3:.3g} mm) " + ("so the mesh fits" if est <= _limit else "to bring the mesh nearer") + f" the {_limit / 1e6:.3g} M "
                f"cells one job builds: as planned it came to about {_asked / 1e6:.3g} M cells"
                + (f"; about {2.0 * _med / w:.0f} cells now cross the typical passage"
                   if _med > 0 and 2.0 * _med / w >= 1.0 else "")
                + (f", and it is still about {est / 1e6:.3g} M" if est > _limit else "")
                + ". To keep the finer wall, ask for a cell count in your notes.")
            logger.warning("cfMesh internal plan: %s", _budget_note)
            wall_cell = w
        if _over_note:
            _budget_note = (_budget_note + " " + _over_note).strip()
        _planned = est
        seconds = est / CELLS_PER_SECOND
        plan = {"estimated_cells": int(est), "cells_per_second": CELLS_PER_SECOND,
                "estimated_seconds": round(seconds, 1), "run_cap_s": run_cap_for(seconds),
                "fits": fits_one_run(seconds), "wall_cell": wall_cell, "guard": run_guard(est).as_dict(),
                "priced": "internal",
                **({"coarsened_levels": levels, "cells_before": int(_asked)} if levels else {}),
                **({"note": _budget_note} if _budget_note else {}),
                **({"box_cells": int(_box_cells)} if _box_cells else {}),
                **({"over_limit": True} if est > _limit else {})}

    n_layers = max(0, int(strategy.get("n_layers", 0)))
    # CFDREQ-64: the walls' patches cut on the faces picked for layers (prepare_surface), each with its own count
    from meshpipeline.engines import cfd_layers_here as _LH
    _lh_split = _LH.from_record(ws) if _ask is not None else None
    _lh_n: dict = {}
    if _ask is not None:
        _LH.tell_heights(_ask)
        if _lh_split is not None:
            _lh_n = _LH.counts(_ask, _lh_split, {}, default=n_layers)
        else:
            _LH.tell_unsplit(_ask, ws)
    if n_layers > 0 or any(int(v) > 0 for v in _lh_n.values()):
        ratio = float(strategy.get("thickness_ratio", 1.2))
        first = strategy.get("first_layer_thickness")
        first_line = (f" maxFirstLayerThickness {float(first):.6g};" if first else "")
        # cfMesh's keyword is allowedDiscontinuity: the old "allowDiscontinuity" was silently
        # ignored. 0 keeps the wall's count on the layers it shares with the inlet/outlet caps,
        # so a stack does not end in a step at a port. untangleLayers lets cfMesh shrink, not
        # drop, a stack that would fold in a tight bend or a narrow branch.
        # EVERY declared wall gets the layers, not only the first: a multi-wall body (a car and
        # its wheels, a wing and its flap) is staged as one surface region per wall, and a region
        # the dict did not name kept cfMesh's single default boundary cell
        from meshpipeline.engines.ground_plane import is_ground
        _walls = [wall_patch] + [str(p.get("name")) for p in (patches or [])
                                 if str(p.get("type") or "").lower() == "wall" and p.get("name")
                                 and str(p.get("name")) != wall_patch
                                 and not is_ground(str(p.get("name")), "wall")]
        _entries = "".join(
            f"        {w}\n        {{ nLayers {_lh_n.get(w, n_layers)}; thicknessRatio {ratio:g};"
            f"{first_line} allowedDiscontinuity 0; }}\n" for w in dict.fromkeys(_walls)
            if int(_lh_n.get(w, n_layers)) > 0)
        if _lh_split is not None:
            _entries += _LH.cfmesh_entries(_lh_split, _lh_n, ratio=ratio, first_line=first_line)
        # CFDREQ-30: the layer optimiser's parameters in full - its relThicknessTol is what holds a layer to
        # the height asked (one layer is otherwise ~0.63 of the wall cell, whatever maxFirstLayerThickness says)
        from meshpipeline.engines.cfd_requirements import CFMESH_LAYER_OPTIMISATION
        _opt = " ".join(f"{k} {v:g};" for k, v in CFMESH_LAYER_OPTIMISATION.items())
        dict_parts.append(
            "boundaryLayers\n{\n    patchBoundaryLayers\n    {\n" + _entries
            + "    }\n    optimiseLayer 1;\n    optimisationParameters { " + _opt + " }\n"
            + "    untangleLayers 1;\n}\n")

    # renameBoundary: every contract patch → its OpenFOAM type. The solids in
    # geom.fms are named for the contract (prepare_surface), so the mesh's final
    # patch NAMES equal the contract - what the executor's patch-contract gate
    # checks. Unknown roles fall back to 'patch'.
    entries = []
    for p in (patches or []):
        nm = str(p.get("name") or "").strip()
        role = str(p.get("type") or "").strip().lower()
        if not nm:
            continue
        of_type = _ROLE_TO_OF_TYPE.get(role, "patch")
        entries.append(f"        {nm} {{ newName {nm}; type {of_type}; }}")
    if _lh_split is not None:
        # CFDREQ-64: the picked patches keep their names (and are walls) until createPatch folds them back
        entries += [f"        {r} {{ newName {r}; type wall; }}" for r in _lh_split.source]
    # 2D (default_boundary=False): NO defaultName/defaultType. cartesian2DMesh's
    # generated front/back planes do NOT match newPatchNames entries (live-proven:
    # even identity entries missed them and defaultName absorbed all 34k faces into
    # fixedWalls type patch, breaking the empty merge) - they only survive with
    # their native names when renameBoundary has no default to swallow them.
    _default = ("    defaultName fixedWalls;\n    defaultType patch;\n"
                if default_boundary else "")
    dict_parts.append(
        "renameBoundary\n{\n" + _default
        + "    newPatchNames\n    {\n" + "\n".join(entries) + "\n    }\n}\n")

    (ws / "system").mkdir(parents=True, exist_ok=True)
    (ws / "system" / "meshDict").write_text("".join(dict_parts))
    if _lh_split is not None:
        # CFDREQ-64: folded back into the wall after meshing (engines/cfmesh/native runs createPatch on it)
        _LH.write_create_patch(ws, _LH.fold_patches(_lh_split),
                               "FoamFile { version 2.0; format ascii; class dictionary; object createPatchDict; }\n")
        _LH.told(_ask, _lh_split, {**{w: n_layers for w in _lh_split.names if w not in _lh_split.source}, **_lh_n}, ws)
    if _ask is not None:
        _ask.write(ws)
        CR.say_sync(ws, _ask.lines())
    _plan_path = ws / RUN_PLAN_FILE
    # WHERE IT RUNS (RUN-5): a plan whose time passes the Cloud Run job's wall goes to a VM before
    # anything is made coarser - and (RUN-9) a count the user asked for past the standard machine's
    # cells runs on a VM that carries them
    machine_for_plan(ws, plan, user_cells=int(cell_budget or 0) if _ask is not None and (
        _ask.user_budget() or _ask.floor is not None) else 0)
    # CFDREQ-36: a picked place's refinement (cfd_requirements.cfmesh_picked) is in the cells the run is planned
    # at, so the size brake measures the octree against what the entry really makes
    _pk_cells = float(getattr(_ask, "picked_cells", 0.0) or 0.0) if _ask is not None else 0.0
    if _pk_cells > 0.0:
        if _planned:
            _planned = int(float(_planned) + _pk_cells)
        _add_to_plan(plan, _pk_cells)
    if plan is not None:
        _plan_path.write_text(json.dumps({k: v for k, v in plan.items() if k != "wall_cell"}))
    else:
        # a case with no plan runs on the base cap: never on a plan written for another case
        _plan_path.unlink(missing_ok=True)

    est_bg = int(vol / max(max_cell, 1e-30) ** 3)
    return {"max_cell_size": round(max_cell, 6), "wall_cell_size": round(wall_cell, 6),
            "n_layers": n_layers, "features": len(strategy.get("features") or []),
            "est_background_cells": est_bg,
            **({"wake_refinement": _wake_rec} if _wake_rec is not None else {}),
            **({"planned_cells": int(_planned)} if _planned else {}),
            **({"run_plan": {k: v for k, v in plan.items() if k != "wall_cell"}} if plan else {}),
            "passage_caps": {k: round(v, 6) for k, v in _caps.items()} or None,
            "narrow_regions": [{"cell_size": round(b["cell_needed_m"], 6),
                                "radius": round(b["radius_m"], 6)} for b in _narrow] or None,
            **({"narrow_note": _narrow_note} if _narrow_note else {}),
            **({"budget_note": _budget_note} if _budget_note else {}),
            **({"thin_note": _thin_note} if _thin_note else {}),
            **({"port_cells": {k: round(v, 6) for k, v in _port_cells.items()}}
               if _port_cells else {}),
            **({"gap_plan": _gap.record()} if _gap is not None and _gap.spots else {}),
            **({"neck_spots": [{"width_mm": round(1e3 * float(b["width_m"]), 4),
                                "cell_size": round(b["cell_needed_m"], 7),
                                "openings": [n or "passage piece" for n in b["neck_of"]],
                                "rule": NECK_RULE} for b in _necks]}
               if _necks else {}),
            **({"neck_stop": _neck_stop} if _neck_stop else {})}


#: INS-32: cells across a narrow spot an opening (or a passage piece) reaches the rest of its passage
#: only through - its own width / 3: enough for cfMesh to keep the two sides one region
NECK_CELLS_ACROSS = 3.0
#: INS-33: when the needed spots do not fit the limit at NECK_CELLS_ACROSS, they are coarsened in
#: steps of NECK_COARSEN_STEP cells across, never to fewer than NECK_CELLS_ACROSS_MIN across the gap
NECK_CELLS_ACROSS_MIN = 2.0
NECK_COARSEN_STEP = 0.25
NECK_TIGHT_RULE = "INS-33"
NECK_RULE = "INS-32"
#: INS-38: two needed spots the walk read as touching get a box across the hole their boxes leave (_neck_bridges)
NECK_RULE_WALKED = "INS-38"
#: INS-32: the three ways out of a plan stopped at a gap it cannot afford (the user's result says them)
NECK_WAYS_OUT = "Widen or close that gap in the CAD, allow more cells, or drop that opening."
#: INS-36: a mesh built that still lost an opening is refused in the plan-time stop's own words (neck_words)
NECK_AFTER_BUILD_RULE = "INS-36"
#: INS-36: the plan's needed narrow spots, beside the case: width, where, and the openings that hang on each
NECK_SPOTS_FILE = "system/neck_spots.json"


def neck_words(named: list, width_m: float, where_m=None) -> str:
    """THE ONE SENTENCE for an opening that hangs on a narrow gap (INS-32 at plan time, INS-36 after a build): who,
    the gap's width and, when measured, where it is."""
    named = [str(n) for n in named or () if n]
    who = " and ".join(named) if named else "A piece of the passage"
    at = ""
    if where_m is not None:
        at = " (near x {:.1f}, y {:.1f}, z {:.1f} mm)".format(*(1e3 * float(v) for v in where_m))
    return (f"{who} {'reach' if len(named) > 1 else 'reaches'} the rest of its passage only through a gap about "
            f"{float(width_m) * 1e3:.2g} mm wide{at}")


def _centre(box: dict):
    try:
        return [0.5 * (float(box["min"][k]) + float(box["max"][k])) for k in range(3)]
    except (KeyError, TypeError, ValueError, IndexError):
        return None


def write_neck_spots(ws: Path, boxes: list) -> None:
    """INS-36: the plan's needed narrow spots beside the case (never raises)."""
    try:
        (Path(ws) / NECK_SPOTS_FILE).write_text(json.dumps(
            [{"width_m": float(b["width_m"]), "where_m": _centre(b),
              "openings": [n for n in b.get("neck_of") or [] if n]} for b in boxes]))
    except (OSError, KeyError, TypeError, ValueError):
        logger.warning("cfMesh internal: INS-36 neck spots not recorded", exc_info=True)


def after_build_refusal(ws: Path):
    """INS-36: A MESH WAS BUILT AND AN OPENING HAS NO FACES. The refusal the run ends with, in the plan-time stop's
    words (neck_words, NECK_WAYS_OUT, neck_stop_refusal): the opening, the narrowest gap on its way (width and where,
    from the plan's measured spots), what WAS built (the openings in the mesh with faces) and the ways out. None when
    the case has no declared passages' openings to read, or every opening has faces."""
    from meshpipeline.cad.fluid_passages import PASSAGES_FILE
    from meshpipeline.engines.cfmesh.rescue import faced_patches
    ws = Path(ws)
    try:
        spec = json.loads((ws / PASSAGES_FILE).read_text())
        ports = [str(p) for group in spec.get("ports") or [] for p in group or []]
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    faced = faced_patches(ws / "constant" / "polyMesh")
    if not ports or faced is None:
        return None
    lost = [p for p in ports if p not in faced]
    built = [p for p in ports if p in faced]
    if not lost:
        return None
    why, ways = lost_opening_words(ws, lost, built)
    return neck_stop_refusal(why, after_build=True, ways_out=ways)


#: INS-37: the ways out of a lost opening where no narrow spot on its way was measured (no gap is named)
LOST_OPENING_WAYS_OUT = "Allow more cells, check that opening on the geometry stage, or drop that opening."
#: INS-37: a single-passage cfMesh mesh that lost an opening is told in INS-36's words (lost_opening_words)
LOST_OPENING_RULE = "INS-37"


def lost_opening_words(ws: Path, lost: list, built: list) -> tuple[str, str]:
    """INS-36 / INS-37: (the sentence, the ways out) for a mesh that was built with the openings `lost` at no faces and
    `built` with faces. The narrowest gap the plan measured on their way (NECK_SPOTS_FILE: neck_words, width and where)
    when there is one; else the openings and what is in the mesh, with no gap named."""
    lost, built = [str(n) for n in lost if n], [str(n) for n in built if n]
    try:
        spots = json.loads((Path(ws) / NECK_SPOTS_FILE).read_text())
    except (OSError, ValueError):
        spots = []
    mine = [s for s in spots if isinstance(s, dict) and set(s.get("openings") or ()) & set(lost)]
    tight = min(mine, key=lambda s: float(s.get("width_m") or 1e9)) if mine else None
    held = f" In the mesh with its faces: {', '.join(built)}." if built else ""
    if tight is None:
        return (f"the mesh was built, but {' and '.join(lost)} came out with no faces: the mesher kept no cells where "
                f"{'they open' if len(lost) > 1 else 'it opens'}.{held}", LOST_OPENING_WAYS_OUT)
    named = [n for n in lost if n in (tight.get("openings") or ())]
    rest = [n for n in lost if n not in named]
    head = neck_words(named, float(tight["width_m"]), tight.get("where_m"))
    return (f"{head}; the mesh was built, but the mesher kept no cells across that gap, so "
            f"{' and '.join(named)} came out with no faces."
            + (f" Also without faces: {', '.join(rest)}." if rest else "") + held, NECK_WAYS_OUT)


def lost_opening_facts(ws: Path, lost: list, built: list) -> dict:
    """INS-37: the facts a manifest refusal of a single-passage mesh that lost an opening carries, so the user's result
    says INS-36's words (failure_cause: plan_stop, after_build, ways_out). No port_region_dropped: the retry that
    refines a missed opening (LAD-cfd-8, gate_facts.missed_ports) and the wrap rung still follow as before."""
    why, ways = lost_opening_words(ws, lost, built)
    return {"plan_stop": why, "ways_out": ways, "after_build": True, "rule": LOST_OPENING_RULE}


def passage_surfaces(ws: Path, surface_file: str) -> list[dict]:
    """Each passage's closed surface, {patch: triangles}: the case's own STL and every further passage's
    (`_passages/p<k>/geom.stl`, listed in PASSAGES_FILE). A surface that does not read is left out."""
    from meshpipeline.cad.fluid_passages import PASSAGES_FILE
    first = Path(ws) / surface_file
    # a surface cartesianMesh reads as .fms was staged as geom.stl first (_to_fms)
    paths = [first if first.suffix.lower() == ".stl" else Path(ws) / "geom.stl"]
    try:
        paths += [Path(ws) / str(r) / "geom.stl"
                  for r in json.loads((Path(ws) / PASSAGES_FILE).read_text()).get("runs") or []]
    except (OSError, ValueError, AttributeError):
        pass
    out = []
    for p in paths:
        if p.suffix.lower() != ".stl" or not p.is_file():
            continue
        try:
            out.append(read_stl_solids(p))
        except Exception:  # noqa: BLE001 - a sizing aid, never a failure
            logger.warning("cfMesh internal: passage surface %s not read for INS-32", p, exc_info=True)
    return out


def neck_plan(surfaces: list, wall_patch: str, spots: list, *, wall_cell: float, base: float,
              limit: float) -> tuple[list, str]:
    """INS-32: THE NARROW SPOTS AN OPENING CANNOT LOSE, sized first. Of the measured narrow spots
    `spots` (gap sizing's boxes at the full count), the ones an opening - or a sizeable piece of its
    passage - reaches the rest of its passage only through (cad/inside_space.opening_necks, on each
    passage's surface in `surfaces`), each boxed at its own width / NECK_CELLS_ACROSS, the box padded
    by two of its own cells on every side so a cell lies across the gap.

    Each box is held tight round the gap itself (_neck_boxes). When they do not fit the cell `limit`
    on top of the `base` fill they are coarsened NECK_COARSEN_STEP cells across at a time, never to
    fewer than NECK_CELLS_ACROSS_MIN across. Returns (those boxes, "") when they fit, or (them at the
    fewest cells across, the plain sentence that stops the plan) when not even they do: the opening,
    the gap's width, the cells it needs, and what the user can change. ([], "") when no opening
    depends on a spot."""
    from meshpipeline.cad.inside_space import opening_necks
    from meshpipeline.engines.gap_sizing import box_cost
    need = NECK_CELLS_ACROSS * float(wall_cell)
    found: dict[int, dict] = {}
    for solids in surfaces or ():
        try:
            recs = opening_necks(solids, wall_patch, spots, need_m=need)
        except Exception:  # noqa: BLE001 - a sizing aid: the plan stands as before
            logger.warning("cfMesh internal: INS-32 neck reading failed", exc_info=True)
            continue
        for r in recs:
            got = found.setdefault(int(r["box"]), {**r, "openings": []})
            got["openings"] += [n for n in r["openings"] if n not in got["openings"]]
            for key, pick in (("walk_min", min), ("walk_max", max)):   # INS-38: what each passage's walk meshed
                if r.get(key) is not None and got.get(key) is not None:
                    got[key] = [pick(float(a), float(b)) for a, b in zip(got[key], r[key], strict=True)]
    if not found:
        return [], ""
    across = NECK_CELLS_ACROSS
    while True:
        boxes = _neck_boxes(found, spots, wall_cell, across)
        if not boxes:
            return [], ""
        total = float(base or 0.0) + box_cost(boxes, wall_cell, whole_box=True)
        if total <= float(limit):
            return boxes, ""
        if across - NECK_COARSEN_STEP < NECK_CELLS_ACROSS_MIN - 1e-9:
            break
        across -= NECK_COARSEN_STEP
    tight = min(boxes, key=lambda b: b["width_m"])
    return boxes, (f"{neck_words(tight['neck_of'], tight['width_m'], _centre(tight))}; meshing across it needs about "
                   f"{total / 1e6:.3g} M cells even at {across:g} cells across the gap, over the "
                   f"{float(limit) / 1e6:.3g} M limit. {NECK_WAYS_OUT}")


def neck_stop_refusal(why: str, *, after_build: bool = False, ways_out: str = NECK_WAYS_OUT):
    """INS-32's plan-time stop as the refusal the run records: a dropped opening (PATCH_NOT_CAPTURED
    with port_region_dropped, so no wrap rung follows: LAD-cfd-12), decided before any mesher
    started. Its facts carry the stop's own sentence and its ways out, which the user's result says
    (failure_cause.describe) - never a boundary that "came out with no faces" from a mesher that
    never started. `after_build` (INS-36): the same refusal for a mesh that was built and still lost the
    opening - it stands over that mesh (pipeline/executor), never a manifest error."""
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.preflight import PreflightRefusal
    stop = why.replace(ways_out, "").strip()
    return PreflightRefusal(
        gate="finalize", cause=FailureCause.PATCH_NOT_CAPTURED.value,
        builder_text=f"[PORT_REGION_DROPPED] {stop} {ways_out}",
        facts={"port_region_dropped": True, "deterministic": True, "ladder_exhausted": True,
               "before_meshing": not after_build, "meshers_started": 1 if after_build else 0,
               **({"after_build": True, "rule": NECK_AFTER_BUILD_RULE} if after_build else {}),
               "plan_stop": stop, "ways_out": ways_out})


def wrap_opening_lost(ws: Path, t: dict, declaration: list) -> dict | None:
    """LAD-cfd-14: THE WRAPPED SKIN CANNOT HOLD AN OPENING WHERE THE USER SAID IT IS. Of the openings the wrap
    rung had to place on a wall (LAD-cfd-6, the staged record's facts["wrap"]), those placed farther than their
    own size from where they are drawn (surface_wrap.moved_beyond_own_size) whose drawn place a declared
    location lies within that size of: the declared ports could never bind there (port_binding's location
    rule), so the attempt ends now - recorded once as its staging refusal, the opening named - never a
    configure the builder repeats. None when every opening stands (a placement with no stated location is
    delivered with LAD-cfd-6's concern, as before)."""
    import numpy as np

    from meshpipeline.cad.internal_surface import STAGING_GATE
    from meshpipeline.cad.surface_wrap import RULE_OPENING_LOST, moved_beyond_own_size, opening_lost_words
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.preflight import PreflightRefusal
    if not t.get("wrapped"):
        return None
    words: list[str] = []
    for q in moved_beyond_own_size((t.get("facts") or {}).get("wrap") or {}):
        c = np.asarray(q["drawn_centre_m"], dtype=float)
        named = [(float(np.linalg.norm(np.asarray(p["near_mm"], dtype=float) / 1e3 - c)), str(p.get("name") or ""))
                 for p in declaration or [] if isinstance(p, dict) and p.get("near_mm") is not None]
        near = [n for d, n in sorted(named) if d <= float(q["size_m"])]
        if near:
            words.append(opening_lost_words(q, near[0]))
    if not words:
        return None
    reason = "The surface could not be wrapped: " + "; ".join(words) + "."
    PreflightRefusal(
        gate=STAGING_GATE, cause=FailureCause.NOT_BUILT.value,
        builder_text=f"[STAGING_FAILED] cfmesh: {reason}",
        facts={"engine": "cfMesh", "stage": "staging", "reason": reason, "deterministic": True, "ours": False,
               "before_meshing": True, "rule": RULE_OPENING_LOST}).write(ws)
    logger.warning("cfMesh internal (%s): %s", RULE_OPENING_LOST, reason)
    return _opening_lost_reply(reason)


def _opening_lost_reply(reason: str) -> dict:
    return {"success": False, "error": reason,
            "next": "Do NOT run_mesh and do NOT reconfigure: the wrapped surface cannot hold this opening. "
                    "Relay this to the user verbatim and end your turn."}


def opening_lost_said(ws: Path) -> dict | None:
    """LAD-cfd-14: this attempt already recorded that the wrap cannot hold a declared opening: a configure
    called again says it again without wrapping the same fluid a second time (abc 99768: 2.7 min each)."""
    from meshpipeline.cad.internal_surface import STAGING_GATE
    from meshpipeline.cad.surface_wrap import RULE_OPENING_LOST
    from meshpipeline.engines.preflight import read_refusal
    ref = read_refusal(ws)
    if ref is None or ref.gate != STAGING_GATE or (ref.facts or {}).get("rule") != RULE_OPENING_LOST:
        return None
    return _opening_lost_reply(str((ref.facts or {}).get("reason") or ""))


def _neck_boxes(found: dict, spots: list, wall_cell: float, across: float) -> list[dict]:
    """INS-33: INS-32's boxes at `across` cells across each needed gap: held tight round the gap itself (its
    own extent along the way through it, `gap_min` / `gap_max` from opening_necks, inside the spot's
    box) - not the whole box gap sizing grouped it in - padded by two of its own cells on every side
    so a cell lies across the gap. A gap whose extent did not read keeps its spot's box. Two spots the
    walk read as touching whose boxes do not meet get a box across the hole between them (INS-38,
    _neck_bridges)."""
    boxes = []
    for i, r in sorted(found.items()):
        w = float(r["width_m"])
        # never held to the passage floor (40 across the measured narrowest passage, not 3 across
        # this gap), as no narrow-passage box is
        c = w / across
        if not 0.0 < c < float(wall_cell):
            continue
        s = spots[i]
        lo = [float(s["min"][k]) for k in range(3)]
        hi = [float(s["max"][k]) for k in range(3)]
        tight = False
        if r.get("gap_min") is not None and r.get("gap_max") is not None:
            g_lo = [max(lo[k], float(r["gap_min"][k])) for k in range(3)]
            g_hi = [min(hi[k], float(r["gap_max"][k])) for k in range(3)]
            if all(g_lo[k] < g_hi[k] for k in range(3)):
                lo, hi, tight = g_lo, g_hi, True
        boxes.append({"min": [lo[k] - 2.0 * c for k in range(3)],
                      "max": [hi[k] + 2.0 * c for k in range(3)],
                      "radius_m": float(s["radius_m"]), "cell_m": c, "cell_needed_m": c, "level_bump": 0,
                      "width_m": w, "cells_across": across, "tight": tight, "rule": NECK_TIGHT_RULE,
                      "neck_of": list(r["openings"]), "layer_cells": s.get("layer_cells"),
                      # the cubes it stands for: a tight box its gap's own cubes, else the spot's whole cubes
                      "_walk": ((r.get("gap_min"), r.get("gap_max")) if tight else
                                (r.get("walk_min"), r.get("walk_max")))})
    return [{k: v for k, v in b.items() if k != "_walk"} for b in boxes + _neck_bridges(boxes)]


def _touch(a_lo, a_hi, b_lo, b_hi) -> bool:
    return all(float(a_lo[k]) <= float(b_hi[k]) + 1e-12 and float(b_lo[k]) <= float(a_hi[k]) + 1e-12
               for k in range(3))


def _neck_bridges(boxes: list) -> list[dict]:
    """INS-38: A BOX ACROSS EACH HOLE THE WALK DID NOT SEE. opening_necks reads a spot as the whole cubes its
    box touches (`_walk`: walk_min / walk_max), so two needed spots whose cubes touch read as one chain
    even where their boxes stop short of each other inside a cube (a measured spot ends at its last
    surface point, a point's spacing short of the next spot along the same gap). For each such pair
    whose mesh boxes do not meet, the box between them (each side's overlap where they overlap, the
    hole where they do not), padded by two of the finer cell into both, at the finer of the two."""
    out = []
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            (wa_lo, wa_hi), (wb_lo, wb_hi) = a.get("_walk") or (None, None), b.get("_walk") or (None, None)
            if None in (wa_lo, wa_hi, wb_lo, wb_hi) or not _touch(wa_lo, wa_hi, wb_lo, wb_hi):
                continue
            if _touch(a["min"], a["max"], b["min"], b["max"]):
                continue
            fine = a if a["cell_m"] <= b["cell_m"] else b
            c = float(fine["cell_m"])
            lo = [min(max(a["min"][k], b["min"][k]), min(a["max"][k], b["max"][k])) - 2.0 * c for k in range(3)]
            hi = [max(max(a["min"][k], b["min"][k]), min(a["max"][k], b["max"][k])) + 2.0 * c for k in range(3)]
            out.append({**{k: v for k, v in fine.items() if k != "_walk"}, "min": lo, "max": hi, "tight": False,
                        "rule": NECK_RULE_WALKED, "bridge": True,
                        "neck_of": list(dict.fromkeys([*a["neck_of"], *b["neck_of"]]))})
    return out


def _bind_intake_shared(t: dict, declaration: list, *, bore: bool = True):
    # INS-54: openings measured elsewhere than the confirmed ones -> the inside wrap from the confirmed ones
    from meshpipeline.cad.alpha_wrap.inside_stage import bind_or_wrap
    return bind_or_wrap(t, declaration, bore=bore)


def _opening_widths(srcs: dict, wall_key: str, declaration: list, *, names) -> dict:
    """Each staged opening's narrowest flow width (metres): its lid's hydraulic diameter, or the
    declared short side / gap where stated - the width PLAN-cfd-2 puts cells across. {} when none
    reads (the band's own cell then stands at the ports, as before)."""
    try:
        from meshpipeline.engines.passage import declared_port_half_width, lid_hydraulic_diameters
        widths = {str(k): float(v) for k, v in dict(lid_hydraulic_diameters(srcs, wall_key)).items()
                  if v}
        for p in declaration or []:
            hw = declared_port_half_width([p]) if isinstance(p, dict) else None
            if hw and p.get("name"):
                n = str(p["name"])
                widths[n] = min(float(widths.get(n) or float("inf")), 2.0 * hw)
    except Exception:  # noqa: BLE001 - a sizing aid, never a failure
        logger.warning("cfMesh internal: opening widths not read", exc_info=True)
        return {}
    keep = {str(n) for n in names or ()}
    return {n: w for n, w in widths.items() if n != wall_key and (not keep or n in keep)
            and w > 0.0 and w != float("inf")}


def _passage_sizing(t: dict, srcs: dict, wall_key: str, declaration: list):
    """(radius statistics for the size caps, (points, radius, wall area per point) for local
    refinement, or None) of the staged cavity. The field is read on the staged wall and held
    near each declared port to that port's half flow-width (engines/passage.staged_passage_field)
    - the flow crosses the port, so the passage there is no wider (a reading off a hollow part's
    outer skin, or along a rectangular duct's long side, sized cells for a passage the flow
    never sees: 20 of 72 corpus walls read 8-173% wide, 2026-10-04) - and its band is never
    wider than the widest declared port. The ports vouch for the reading; one they do not vouch
    for is replaced by the port radii, with no local refinement (the gate still measures the
    delivered mesh)."""
    from meshpipeline.engines.passage import (
        GLOBAL_BAND_MAX_CELLS,
        band_shell_cells,
        choose_passage_radius,
        declared_port_half_width,
        field_radius_stats,
        lid_hydraulic_diameters,
        point_areas,
        port_radius_stats,
        staged_passage_field,
    )
    # read along each side of a sharp edge too: a short orifice or throat has no other points
    raw = staged_passage_field(t, srcs, wall_key, declaration, corrected=False,
                               read_sharp_edges=True)
    # the ports vouch for the RAW reading: held to the port widths first, a reading off a hollow
    # part's outer skin (straight_reducer_015: 210-336 mm on an 82-165 mm bore) passed the check
    # at the ports and sized the whole wall from the skin (5.3 cells across, lab 2026-10-04).
    # Each port is read by its lid's hydraulic diameter: an annulus is its gap, not its bore.
    chord = field_radius_stats(*raw) if raw is not None else {}
    # each port at its narrowest flow width: the lid's hydraulic diameter, and the declared
    # short side of a rectangle or gap of an annulus where stated (a 140 x 384 mm duct's
    # hydraulic diameter is 205 mm; the floor counts cells across its 140 mm side)
    widths = dict(lid_hydraulic_diameters(srcs, wall_key))
    for p in declaration or []:
        hw = declared_port_half_width([p]) if isinstance(p, dict) else None
        if hw and p.get("name"):
            name = str(p["name"])
            widths[name] = min(float(widths.get(name) or float("inf")), 2.0 * hw)
    _ports = port_radius_stats(t.get("openings"), widths)
    chosen = choose_passage_radius(chord, _ports, fluid_boundary=bool(t.get("wall_bounds_fluid")))
    if not chosen or not str(chosen.get("source", "")).startswith("chord") or raw is None:
        logger.info("cfMesh passage: sized from the ports, not the staged wall's reading (read p05 %s m, "
                    "median %s m; ports %s-%s m, p05 %s m; fluid boundary %s)", chord.get("p05"),
                    chord.get("median"), _ports.get("min"), _ports.get("max"), _ports.get("p05"),
                    bool(t.get("wall_bounds_fluid")))
        return chosen, None
    field = staged_passage_field(t, srcs, wall_key, declaration, field=raw)
    chosen = {**field_radius_stats(*field), "source": chosen["source"]}
    # the band at the NARROWEST passage while that is affordable (a one-width part meshes as it
    # always did); the typical passage, with the narrow ones refined locally, when it is not
    if band_shell_cells(field[0], field[1], field[2], float(chosen["p05"]),
                        target=CFMESH_CELLS_ACROSS) <= GLOBAL_BAND_MAX_CELLS:
        chosen = {**chosen, "band": chosen["p05"], "band_from": "narrowest"}
    else:
        chosen = {**chosen, "band_from": "typical"}
    widest = max((declared_port_half_width([p]) or 0.0 for p in declaration or []), default=0.0)
    if widest and chosen.get("band") and float(chosen["band"]) > widest:
        chosen = {**chosen, "band": widest, "band_capped_at_declared_port": True}
    return chosen, (field[0], field[2], point_areas(field[0], field[1]))


def _stage_passages(ws: Path, srcs: dict, wall_key: str, declaration: list | None, *,
                    feature_angle: float = 30.0) -> dict:
    """The staged surface split into the passages the mesh fills (cad/fluid_passages.plan_passages):
    {"srcs": the first passage's patch surfaces (cartesianMesh meshes it in the case itself),
    "sizing": every meshed passage's surfaces (what the passage measure sizes the cells from),
    "bbox": their joint box, or None when nothing changed} - or {"error", "next"}: a declared
    opening that opens into nothing a mesher can fill, said before any run. Each further passage
    is its own surface in `_passages/p<k>/geom.stl`, listed in PASSAGES_FILE for the native run
    (engines/cfmesh/native.mesh_passages) to mesh beside the first and merge. A surface whose
    passages cannot be read is meshed as it was staged."""
    from meshpipeline.cad.fluid_passages import PASSAGES_FILE, plan_staged, write_passage

    (ws / PASSAGES_FILE).unlink(missing_ok=True)
    unchanged = {"srcs": srcs, "sizing": srcs, "bbox": None}
    plan = plan_staged(ws, srcs, wall_key, declaration)
    if plan is None or not plan.reading.read or not plan.meshed:
        return unchanged
    why = plan.refusal()
    if why:
        return {"error": why[0].upper() + why[1:],
                "next": "Relay this to the user verbatim - only they can say which openings are "
                        "real. Do NOT retry with a different strategy."}
    if not plan.left_out and not plan.several and not plan.no_inlet:
        # (INS-40: a passage left unmeshed for having no inlet is taken off the staged surface here too)
        return unchanged
    from meshpipeline.cad.fluid_passages import passage_surfaces
    from meshpipeline.cad.stl_io import _write_solid
    groups = passage_surfaces(plan)
    root = ws / "_passages"
    shutil.rmtree(root, ignore_errors=True)
    first = write_passage(groups[0], root / "p0")
    sizing: dict = {}
    for k, g in enumerate(groups):
        for name, path in write_passage(g, root / "all", prefix=f"p{k}_").items():
            sizing.setdefault(name, []).append(path)
    runs = []
    for k, g in enumerate(groups[1:], start=1):
        d = root / f"p{k}"
        d.mkdir(parents=True, exist_ok=True)
        with (d / "geom.stl").open("w") as fh:
            for name, tris in g.items():
                _write_solid(fh, name, tris)
        runs.append(f"_passages/p{k}")
    if runs:
        (ws / PASSAGES_FILE).write_text(json.dumps({
            "runs": runs, "feature_angle": feature_angle,
            "ports": [p.ports for p in plan.meshed], "notes": plan.notes()}, indent=1))
    lo = [min(p.bbox[0][i] for p in plan.meshed) for i in range(3)]
    hi = [max(p.bbox[1][i] for p in plan.meshed) for i in range(3)]
    logger.info("cfMesh internal: %d passage(s) meshed, %d piece(s) left out - %s",
                len(plan.meshed), len(plan.left_out), "; ".join(plan.notes()))
    return {"srcs": first, "sizing": sizing, "bbox": [lo, hi], "notes": plan.notes()}


def _configure_internal(workspace, *, strategy: dict, wall_patch: str,
                        contract_patches: list, args: dict, cell_budget: int,
                        surface=None) -> dict:
    from meshpipeline.cad.prepared_surface import require_metre_surface

    ws = Path(workspace)
    staged = require_metre_surface(surface, ws, "geometry.step")
    prepared_state = staged.consumed
    solid = ws / "geometry.step"

    from meshpipeline.engines.port_binding import BindError, declaration_targets
    from meshpipeline.engines.workspace_facts import port_declaration
    _decl = port_declaration(workspace)

    def _surface_way() -> dict:
        # THE UPLOAD IS A SURFACE (STL, OBJ, PLY, ...): the staged metre surface, closed at the
        # openings the user confirmed on it - lids on open ends, the capped faces of a fluid body
        return stage_internal_surface(staged.path, ws / "_internal_stls", intake_patches=_decl)

    _said = opening_lost_said(ws)
    if _said is not None:
        return _said
    if not solid.exists() and not Path(staged.path).exists():
        return {"success": False,
                "error": f"the staged surface ({Path(staged.path).name}) is missing from the "
                         "workspace, so the fluid cannot be closed off - nothing was meshed.",
                "next": "This is a staging fault, not the user's geometry: report it. Do NOT "
                        "retry with a different strategy."}
    try:
        if solid.exists():
            try:
                from meshpipeline.engines.workspace_facts import fluid_solid_of
                from meshpipeline.engines.workspace_facts import read_input_kind as _kind
                t = tessellate_internal(solid, ws / "_internal_stls", prepared=prepared_state,
                                        opening_faces=args.get("opening_faces") or None,
                                        declared_ports=declaration_targets(_decl),
                                        # a DECLARED fluid domain: its touching solids are one
                                        # fluid (cad_tessellate._fluid_union); anything else is a
                                        # body, read as snappy reads it (workspace_facts.fluid_solid_of)
                                        fluid_solid=fluid_solid_of(_kind(workspace)))
            except BindError:
                raise
            except Exception as exc:  # noqa: BLE001 - the solid's own surface is tried next
                if not Path(staged.path).exists():
                    raise
                logger.warning("cfMesh internal: the B-rep could not be separated (%s: %s) - "
                               "staging its surface with the confirmed openings instead",
                               type(exc).__name__, exc)
                t = _surface_way()
        else:
            t = _surface_way()
        if solid.exists() and t.get("source") != "inside_wrap":
            # VER-25 before meshing (INS-54): the fluid from the part's own faces holds the staged wall to them; a
            # staged wall that is not the part's fluid is replaced by the inside wrap's (this tool step has no live
            # line of its own; its log says the wait)
            from meshpipeline.engines import cad_fluid_check
            from meshpipeline.engines.workspace_facts import read_input_kind as _kind_of
            logger.info("cfMesh internal: %s", cad_fluid_check.CHECKING_WORDS)
            t = cad_fluid_check.hold(ws, t, cad_path=solid, to_metres=getattr(prepared_state, "to_metres", None),
                                     fluid_domain=_kind_of(workspace) == "fluid-domain", intake_patches=_decl,
                                     input_kind=_kind_of(workspace), out_dir=ws / "_internal_stls")
    except InternalSurfaceError as exc:
        record_staging_stop(ws, "cfMesh", str(exc))          # INS-44: the closing message says it
        return {"success": False,
                "error": f"The fluid could not be closed off from this surface: {exc}",
                "next": "Relay this to the user verbatim - the openings on the picture need "
                        "changing, which only they can do. Do NOT retry with a different strategy."}
    except BindError as exc:
        record_staging_stop(ws, "cfMesh", _NOT_MATCHED + str(exc))
        return {"success": False,
                "error": f"Your declared ports could not be matched to the openings measured "
                         f"on the geometry. {exc}",
                "next": "Relay this to the user verbatim - the declaration needs a size, "
                        "location or interchangeability answer only they can give. Do NOT "
                        "retry with invented values."}
    _lost = wrap_opening_lost(ws, t, _decl)        # LAD-cfd-14: before the ports are bound to the wrap
    if _lost is not None:
        return _lost
    # the fluid is the solid itself only for a confirmed fluid domain; anything else is a body
    # whose fluid is the bore it closes (which measure of a ring port the flow crosses)
    from meshpipeline.engines.workspace_facts import read_input_kind
    _bore = read_input_kind(ws) != "fluid-domain"
    try:
        t, _wall_key, _bound_note = _bind_intake_shared(t, _decl, bore=_bore)
        from meshpipeline.cad.internal_surface import bound_patches as _bound_patches
        _decl = _bound_patches(ws, _decl)   # INT-tmp28: less any opening left as wall (staging or binding)
        from meshpipeline.engines.region_check import record_port_openings, trusted_declaration
        # sized from the measured opening where the typed size disagrees (as the gate judges it)
        _sizing_decl = trusted_declaration(
            _decl, record_port_openings(workspace, t.get("openings"), bore=_bore,
                                        intake_patches=_decl))
    except BindError as exc:
        # a refusal, not a failure: the declaration and the measured geometry disagree, and
        # only the user can settle it
        record_staging_stop(ws, "cfMesh", _NOT_MATCHED + str(exc))
        return {"success": False,
                "error": f"Your declared ports could not be matched to the openings measured "
                         f"on the geometry. {exc}",
                "next": "Relay this to the user verbatim - the declaration needs a size, "
                        "location or interchangeability answer only they can give. Do NOT "
                        "retry with invented values."}
    _srcs = dict(t["stls"])
    if t.get("folded_stls"):
        # blind plugs are wall, physically: their triangles join the wall surface
        _srcs[_wall_key] = [_srcs[_wall_key], *t["folded_stls"].values()]
    from meshpipeline.engines.workspace_facts import read_input_kind
    _fluid_declared = read_input_kind(workspace) == "fluid-domain"
    if not t.get("wall_bounds_fluid") and not _fluid_declared and t.get("source") != "surface":
        # ONE REGION. A hollow wall is staged for a carve: the metal's whole skin and caps over the
        # whole mouths close the metal AND the cavity, and cartesianMesh - no seed point - fills
        # either (the rocket nozzle: its metal). Cut to the bore skin and the bore's part of each
        # cap, the surface closes the fluid alone (cad/bore_staging.py); when that cannot be built
        # closed, the staging stands as it was.
        from meshpipeline.cad.bore_staging import bore_only_surfaces
        _bore_surfaces: dict | None
        try:
            _bore_surfaces = bore_only_surfaces(_srcs, _wall_key, ws / "_internal_bore")
        except Exception:  # noqa: BLE001 - the whole-mouth staging is the fallback
            logger.warning("cfMesh internal: bore-only staging failed - keeping the whole-mouth "
                           "staging", exc_info=True)
            _bore_surfaces = None
        if _bore_surfaces:
            _srcs = {**_srcs, **_bore_surfaces}
            t = {**t, "wall_bounds_fluid": True}
    # THE PASSAGES THE MESH FILLS, read before it runs (cad/fluid_passages): cartesianMesh has no
    # seed point and keeps the LARGEST closed region, so a declared port on any other region came
    # back with no faces at all - one carotid of two, one tube of a sixteen-tube bundle, every port
    # of a nozzle whose port-less solid was the larger. Every passage that carries a declared
    # opening is meshed (side by side, one cartesianMesh run each, merged); a closed piece no
    # opening touches is left out; a declared opening into nothing meshable is said now, not
    # found as a zero-face patch after the run.
    _staged = _stage_passages(ws, _srcs, _wall_key, _decl,
                              feature_angle=float(args.get("feature_angle", 30.0)))
    if "error" in _staged:
        return {"success": False, "error": _staged["error"], "next": _staged["next"]}
    _srcs = _staged["srcs"]
    prep = prepare_surface_internal(
        workspace, surfaces_src=_srcs,
        feature_angle=float(args.get("feature_angle", 30.0)), wall_name=str(_wall_key))
    if _staged.get("bbox"):
        prep["body_bbox"] = _staged["bbox"]          # the domain is every passage's
    # the local passage radius of the staged boundary (wall + port caps close it) sizes the
    # wall band and the background; {} when the surfaces do not close, and the strategy stands
    # a solid DECLARED the fluid domain is the fluid's own boundary, whatever its ports look like
    # (this path stages a CAD solid without the declaration, so the record cannot know it)
    if _fluid_declared:
        t = {**t, "wall_bounds_fluid": True}
    passage_radius, _field = _passage_sizing(t, _staged["sizing"], _wall_key, _sizing_decl)
    # every staged passage's openings: the further passages are meshed with this same meshDict
    # (native.mesh_passages copies it), so their ports need their refinement in it too
    _port_widths = _opening_widths(_staged["sizing"], _wall_key, _sizing_decl,
                                   names=list(_staged["sizing"]))
    for _done in ("all", "p0"):
        # read into geom.stl and the passage field: only the further passages' surfaces travel
        shutil.rmtree(ws / "_passages" / _done, ignore_errors=True)

    _patches = list(contract_patches or [])
    if not _patches:
        _patches = [{"name": n, "type": ("wall" if n == "wall" else n)} for n in t["stls"]]

    bb_min, bb_max = prep["body_bbox"]
    L = max(bb_max[i] - bb_min[i] for i in range(3))
    from meshpipeline.engines.gap_sizing import accepted_fewer
    from meshpipeline.engines.workspace_facts import read_engine_params
    summary = render_cfmesh_case(
        workspace, surface_file=prep["surface_file"], wall_patch=wall_patch,
        patches=_patches, body_bbox=prep["body_bbox"], L=L,
        domain_min=bb_min, domain_max=bb_max, strategy=strategy, cell_budget=cell_budget,
        passage_radius=passage_radius, passage_field=_field,
        accept_fewer=accepted_fewer(read_engine_params(workspace)),
        port_widths=_port_widths, internal_wall_area=_wall_area_of(_staged["sizing"], _wall_key), internal=True)
    if summary.get("neck_stop"):
        # INS-32: an opening reaches its passage only through a gap whose cells do not fit the limit -
        # said at plan time, with what the user can change, never found as a zero-face patch after an
        # hour; recorded as the dropped-opening refusal, so no wrap rung follows (LAD-cfd-12)
        _why = str(summary["neck_stop"])
        neck_stop_refusal(_why).write(workspace)
        return {"success": False, "error": _why, **summary,
                "next": "Do NOT run_mesh and do NOT reconfigure: no setting of this plan fits that gap. Relay "
                        "this to the user verbatim and end your turn."}
    _sizes = list((t.get("binding") or {}).get("size_notes") or [])
    _budget = summary.get("budget_note")
    return {"success": True, "wrote": ["system/meshDict"], "topology": "internal",
            "openings": t.get("openings"), "passage_radius": passage_radius, **summary,
            **({"port_sizes": _sizes} if _sizes else {}),
            **({"passages": _staged["notes"]} if _staged.get("notes") else {}),
            "next": ("meshDict written for the enclosed cavity (valid + budget-clamped). "
                     + ("Tell the user, in these words: " + " ".join(n[0].upper() + n[1:] + "." for n in _staged["notes"]) + " "
                        if _staged.get("notes") else "")
                     + ("Tell the user, in these words, that a declared port size disagrees with "
                        "the geometry and the measured opening is used: " + " ".join(_sizes) + " "
                        if _sizes else "")
                     + (f"Tell the user, in these words: {_budget} " if _budget else "")
                     + "Call run_mesh NOW. Reconfigure ONLY on a concrete run_mesh failure.")}


def _wall_area_of(sizing: dict, wall_key: str) -> float | None:
    """The staged wall's area (m2), every passage's wall included: what the internal plan prices its
    wall band and layers on when no passage field reads. None when it cannot be read."""
    try:
        import numpy as np

        from meshpipeline.cad.stl_io import read_stl_triangles
        src = (sizing or {}).get(wall_key)
        paths = src if isinstance(src, (list, tuple)) else [src]
        total = 0.0
        for p in paths:
            if p and Path(str(p)).exists():
                tri = np.asarray(read_stl_triangles(Path(str(p))), dtype=float).reshape(-1, 3, 3)
                total += 0.5 * float(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0],
                                                             tri[:, 2] - tri[:, 0]), axis=1).sum())
        return total or None
    except Exception:  # noqa: BLE001 - an estimate we cannot make leaves the case as planned
        logger.warning("cfMesh internal: the staged wall's area was not read", exc_info=True)
        return None


def _clear_run_too_long(workspace) -> None:
    """A case re-planned to fit drops the refusal an earlier, too-long plan of it recorded."""
    from meshpipeline.engines.preflight import PREFLIGHT_RECORD, read_refusal
    rec = read_refusal(workspace)
    if rec is not None and rec.builder_text.startswith("[PREFLIGHT_RUN_TOO_LONG]"):
        (Path(workspace) / PREFLIGHT_RECORD).unlink(missing_ok=True)


def configure_mesh(workspace, *, geometry_file: str, strategy: dict, wall_patch: str,
                   contract_patches: list, args: dict, cell_budget: int,
                   surface=None) -> dict:
    from meshpipeline.engines.workspace_facts import read_dimensionality, read_flow_topology
    topology = read_flow_topology(workspace) or "external"
    # A GROUND PLANE is refused at intake for this engine (supports_ground_plane is False): its
    # far field is one closed box surface around the body, and standing the body on that box's
    # floor would need the two surfaces merged into one - which this path does not do. A case that
    # got here anyway is stopped before a build whose ground patch would come back with no faces.
    from meshpipeline.engines.ground_plane import ground_patch_name
    _ground = ground_patch_name(contract_patches) if topology != "internal" else None
    if _ground:
        return {"success": False, "error": (
            f"the patch contract declares a ground plane ('{_ground}'), and cfMesh's far field "
            "here is a closed box around the body - it cannot lay the body on the box's floor."),
            "next": (f"Relay this to the user: mesh the body free in the flow (drop '{_ground}'), "
                     "or use an engine that builds a ground plane. Do NOT retry with a different "
                     "strategy - no strategy value changes this.")}
    # the INTAKE-DECLARED dimensionality decides (neutral workspace file, same
    # treatment as flow_topology); an explicit arg only fills in when none was declared
    _dim = read_dimensionality(workspace) or str(args.get("dimensionality") or "3D").upper()
    if _dim == "2D":
        # REAL 2D: cfMesh's native cartesian2DMesh - not an extrusion trick.
        # Recipe locked by an in-container run on the real NACA ribbon.
        if topology == "internal":
            # the supported 2D envelope is EXTERNAL only (profile ribbon in a far-field);
            # refuse cleanly instead of wrapping an internal profile in a bogus far-field.
            return {"success": False, "error": (
                "2D internal flow is not supported - cfmesh supports the declared 2D "
                "(external profile-in-far-field) and 3D Cartesian envelopes only. "
                "Declare the case 3D, or external.")}
        return _configure_external_2d(workspace, geometry_file=geometry_file,
                                      strategy=strategy, wall_patch=wall_patch,
                                      contract_patches=contract_patches, args=args,
                                      cell_budget=cell_budget, surface=surface)
    strategy, _layer_note = with_requested_layers(workspace, strategy)
    if topology == "internal":
        out = _configure_internal(workspace, strategy=strategy, wall_patch=wall_patch,
                                  contract_patches=contract_patches, args=args,
                                  cell_budget=cell_budget, surface=surface)
        return {**out, **_layer_note} if out.get("success") else out
    out = _configure_external_3d(workspace, geometry_file=geometry_file, strategy=strategy,
                                 wall_patch=wall_patch, contract_patches=contract_patches,
                                 args=args, cell_budget=cell_budget, surface=surface)
    return {**out, **_layer_note} if out.get("success") else out


def with_requested_layers(workspace, strategy: dict | None) -> tuple[dict, dict]:
    """The strategy with the layer count the REQUEST states ("5 prism layers") when the builder
    gave none or 0 - a strategy without layers rendered no boundaryLayers at all - and a note for the
    builder when it asked for fewer than the request: the delivered mesh is measured against the
    request's count (engines/layer_census), so 2 where 5 were asked reads as 2 of 5."""
    from meshpipeline.engines.layer_census import stated_layers
    from meshpipeline.engines.workspace_facts import read_request_txt

    strategy = dict(strategy or {})
    stated = stated_layers(read_request_txt(workspace))
    if not stated:
        return strategy, {}
    if "n_layers" not in strategy:
        strategy["n_layers"] = stated
        return strategy, {"layers_requested": stated,
                          "layers_note": f"n_layers {stated}: the count the request states"}
    asked = int(strategy.get("n_layers") or 0)
    if asked <= 0:
        # NO LAYERS where the request states some is never the mesh asked for: the review
        # rejects it and the attempt is spent (a valid run is submitted as it stands). Fewer
        # than stated stays the builder's call - a concrete run_mesh failure can make a
        # thinner stack necessary.
        strategy["n_layers"] = stated
        return strategy, {"layers_requested": stated, "layers_note": (
            f"n_layers {stated}: the count the request states (the strategy asked for none)")}
    if asked < stated:
        return strategy, {"layers_requested": stated, "layers_note": (
            f"the request asks for {stated} prism layers and this strategy for {asked}: the "
            f"delivered mesh is measured against {stated}, so it will read short unless a "
            "concrete run_mesh failure made fewer layers necessary")}
    return strategy, {"layers_requested": stated}


def _external_wake_request(workspace, strategy: dict):
    """CFDREQ-28 x PLAN-cfd-7: the wake this external case refines - the plan's wake knobs, the declared flow axis and
    reference length, as snappyHexMesh's case reads them (engines/wake_region.WakeRequest)."""
    from meshpipeline.engines.wake_region import WakeRequest
    from meshpipeline.engines.workspace_facts import read_far_field_request
    req = read_far_field_request(workspace) or {}
    return WakeRequest(knobs=(strategy or {}).get("wake"), flow_axis=req.get("flow_axis"),
                       ruler_m=(strategy or {}).get("reference_length_m") or req.get("reference_length_m"))


def _configure_external_3d(workspace, *, geometry_file: str, strategy: dict, wall_patch: str,
                           contract_patches: list, args: dict, cell_budget: int,
                           surface=None) -> dict:
    from meshpipeline.cad.analysis import analyze_surface
    from meshpipeline.cad.prepared_surface import require_metre_surface
    _metre = require_metre_surface(surface, workspace, geometry_file)
    analysis = analyze_surface(_metre)
    body_bbox = (analysis["bbox_min"], analysis["bbox_max"])
    if args.get("domain_min") and args.get("domain_max"):
        dmin, dmax = args["domain_min"], args["domain_max"]
    else:
        from meshpipeline.engines.workspace_facts import read_far_field_request, read_request_txt
        _req = {**read_far_field_request(workspace), "request_txt": read_request_txt(workspace)}
        dmin, dmax = domain_from_strategy(body_bbox, analysis["L"], strategy, request=_req)
        from meshpipeline.engines.ground_plane import ground_patch_name
        if not (ground_patch_name(contract_patches or []) or any(
                str((p or {}).get("type") or "").lower() in ("symmetry", "symmetryplane")
                for p in (contract_patches or []))):
            # PLAN-cfd-6: the cross-section widened until the body blocks at most 3% of it (a free body only: a
            # floor or a symmetry plane stays where it is declared, so such a box is left as planned)
            from meshpipeline.engines.far_field import (
                blockage_words,
                flow_axis_of,
                grow_for_blockage,
                projected_areas_of,
                ruler_of,
            )
            _areas = projected_areas_of(Path(workspace) / geometry_file)
            _ax, _ = flow_axis_of(_req.get("flow_axis"))
            if _areas:
                dmin, dmax = list(dmin), list(dmax)
                from meshpipeline.engines.far_field import chosen_ruler
                _rec = grow_for_blockage(dmin, dmax, _ax, _areas[_ax], ruler_m=ruler_of(
                    body_bbox[0], body_bbox[1], _req.get("flow_axis"),
                    strategy.get("reference_length_m") or chosen_ruler(body_bbox[0], body_bbox[1],
                                                                       _req.get("flow_axis"), _req)[0]))
                if _rec is not None:
                    logger.warning("far field: %s", blockage_words(_rec))
    from meshpipeline.engines.declared_boundary import body_walls, farfield_name
    _patches = list(contract_patches or [])
    _farfield = farfield_name(_patches)
    if not _patches:
        _patches = [{"name": wall_patch, "type": "wall"},
                    {"name": _farfield, "type": "farfield"}]
    prep = prepare_surface(
        workspace, geometry_file=geometry_file, domain_min=dmin, domain_max=dmax,
        wall_patch=wall_patch, farfield_patch=_farfield,
        feature_angle=float(args.get("feature_angle", 30.0)),
        mirror_y_half=bool(args.get("mirror_y_half", False)),
        body_walls=body_walls(_patches) or None)
    strategy = dict(strategy or {})
    _sized_here = strategy.get("wall_cell") is None
    _rule_wall = external_wall_cell(analysis.get("surface_area") or 0.0, cell_budget,
                                    int(strategy.get("n_layers", 0) or 0), float(analysis["L"]))
    if _sized_here:
        # no size from the builder: spend the budget on the wall, measured from its area
        strategy = {**strategy, "wall_cell": _rule_wall}
    # CFDREQ-45: the builder's own sizes may go finer than the rule, never more than a few times coarser
    from meshpipeline.engines import cfd_requirements as _CRf
    strategy, _floor_said = external_size_floor(
        _CRf.Ask.of(workspace, "cfmesh"), strategy, rule_wall=_rule_wall,
        largest_extent=max(float(dmax[i]) - float(dmin[i]) for i in range(3)))
    summary = render_cfmesh_case(
        workspace, surface_file=prep["surface_file"], wall_patch=wall_patch,
        patches=_patches, body_bbox=prep["body_bbox"], L=analysis["L"],
        domain_min=dmin, domain_max=dmax, strategy=strategy, cell_budget=cell_budget,
        max_halvings=EXTERNAL_MAX_HALVINGS, snap_wall=_sized_here,
        wall_area=float(analysis.get("surface_area") or 0.0) or None, fit_run=_sized_here,
        wake=_external_wake_request(workspace, strategy), thin_surface=getattr(_metre, "path", None))
    plan = summary.get("run_plan") or {}
    if plan and not plan.get("fits"):
        # A RUN THAT WOULD CLEARLY NOT FINISH is not started: it is refused here, in seconds, with
        # the numbers - and recorded for the executor, so the run ends on what was decided (and the
        # fallback ladder offers the next engine) instead of on a time-out 50 minutes later.
        from meshpipeline.contracts.failure_cause import FailureCause
        from meshpipeline.engines.preflight import PreflightRefusal
        _why = str(plan.get("note") or "the planned mesh is too big for one cfMesh run")
        PreflightRefusal(
            gate="finalize", cause=FailureCause.NOT_BUILT.value,
            builder_text=f"[PREFLIGHT_RUN_TOO_LONG] {_why}",
            facts={"engine": "cfMesh", "reason": _why, "before_meshing": True,
                   "deterministic": not _sized_here, "meshers_started": 0,
                   "estimated_cells": plan.get("estimated_cells"),
                   "estimated_seconds": plan.get("estimated_seconds")}).write(workspace)
        return {"success": False, "too_long_for_one_run": True, "error": _why, **summary,
                "next": ("Do NOT run_mesh: this plan cannot finish in one run. "
                         + ("Raise wall_cell (coarser wall cells) or drop objectRefinements, then "
                            "configure_mesh again." if not _sized_here else
                            "No setting of this engine makes it fit - STOP and end your turn."))}
    _clear_run_too_long(workspace)
    _thin_said = summary.get("thin_note")
    if _floor_said:
        summary["size_floor_note"] = _floor_said
    return {"success": True, "wrote": ["system/meshDict"], "topology": "external", **summary,
            "next": "meshDict written (valid + budget-clamped). "
                    + (f"Tell the user, in these words: {_floor_said}. " if _floor_said else "")
                    + (f"Tell the user, in these words: {_thin_said[0].upper() + _thin_said[1:]}. " if _thin_said else "")
                    + "Call run_mesh NOW. Reconfigure ONLY in response to a concrete run_mesh failure."}


def _configure_external_2d(workspace, *, geometry_file: str, strategy: dict, surface=None,
                           wall_patch: str, contract_patches: list, args: dict,
                           cell_budget: int) -> dict:
    from meshpipeline.cad.analysis import analyze_surface
    ws = Path(workspace)
    strategy = strategy or {}
    _patches = list(contract_patches or [])
    _empties = [p["name"] for p in _patches
                if str(p.get("type") or "").lower() == "empty"]
    if len(_empties) != 1:
        return {"success": False, "error": (
            "a 2D case needs EXACTLY ONE contracted patch of type 'empty' (the merged "
            f"front/back plane faces); the contract declares {_empties or 'none'}. Fix "
            "the patch contract at intake before configuring.")}
    _inplane = [p for p in _patches if str(p.get("type") or "").lower() != "empty"]
    _farfield = next((p["name"] for p in _inplane
                      if str(p.get("type") or "").lower() != "wall"), "farfield")
    if not _inplane:
        _inplane = [{"name": wall_patch, "type": "wall"},
                    {"name": _farfield, "type": "farfield"}]

    body = drop_degenerate(read_stl_triangles(ws / geometry_file))
    # the profile's NAMED PARTS, staged under the declared walls exactly as the 3D path does
    # (declared_boundary.stage_regions): written as one solid under the first wall, every other
    # approved wall of a multi-element section came back with zero faces after the run
    from meshpipeline.engines.declared_boundary import body_walls, stage_regions
    _solids = {n: drop_degenerate(v) for n, v in read_stl_solids(ws / geometry_file).items()}
    _regions = stage_regions({n: v for n, v in _solids.items() if v} if len(_solids) > 1 else {},
                             body_walls(_inplane) or [wall_patch])
    zs = [v[2] for t in body for v in t]
    z0, z1 = min(zs), max(zs)
    if not (z1 - z0) > 0:
        return {"success": False, "error": (
            "the uploaded geometry is perfectly flat in z - cartesian2DMesh needs a "
            "profile RIBBON (the 2D section extruded through any nonzero span).")}
    from meshpipeline.cad.prepared_surface import require_metre_surface
    analysis = analyze_surface(require_metre_surface(surface, ws, geometry_file))
    body_bbox = (analysis["bbox_min"], analysis["bbox_max"])
    if args.get("domain_min") and args.get("domain_max"):
        dmin, dmax = list(args["domain_min"]), list(args["domain_max"])
    else:
        from meshpipeline.engines.workspace_facts import read_far_field_request, read_request_txt
        dmin, dmax = domain_from_strategy(body_bbox, analysis["L"], strategy,
                                          request={**read_far_field_request(workspace),
                                                   "request_txt": read_request_txt(workspace)})
    # 2D: the far-field is a SIDE RIBBON over the body's exact z span (cartesian2DMesh
    # meshes one cell through the thickness; a z-padded or capped box breaks it).
    dmin[2], dmax[2] = z0, z1
    (x0, y0), (x1, y1) = (dmin[0], dmin[1]), (dmax[0], dmax[1])

    def _side(p1, p2):
        (xa, ya), (xb, yb) = p1, p2
        return [((xa, ya, z0), (xb, yb, z0), (xb, yb, z1)),
                ((xa, ya, z0), (xb, yb, z1), (xa, ya, z1))]
    ff = (_side((x0, y0), (x1, y0)) + _side((x1, y0), (x1, y1))
          + _side((x1, y1), (x0, y1)) + _side((x0, y1), (x0, y0)))
    with (ws / "geom.stl").open("w") as fh:
        if _regions:
            for _name, _tris in _regions.items():
                _write_solid(fh, _name, _tris)
        else:
            _write_solid(fh, wall_patch, body)
        _write_solid(fh, _farfield, ff)
    (ws / "geom_box.json").write_text(json.dumps({
        "domain_min": [float(v) for v in dmin],
        "domain_max": [float(v) for v in dmax],
    }))
    surface = _to_fms(ws, float(args.get("feature_angle", 30.0)), _DEFAULT_BASHRC)

    # renameBoundary carries ONLY the in-plane contract patches and NO default
    # block: the tool's generated bottomEmptyFaces/topEmptyFaces don't match
    # newPatchNames entries (live-proven - identity entries missed; a defaultName
    # absorbed them into fixedWalls/patch) and must pass through untouched for the
    # createPatch merge to find them.
    summary = render_cfmesh_case(
        workspace, surface_file=surface, wall_patch=wall_patch,
        patches=_inplane, body_bbox=body_bbox, L=analysis["L"],
        domain_min=dmin, domain_max=dmax, strategy=strategy,
        cell_budget=cell_budget, default_boundary=False)
    # post-mesh merge of the tool's native top/bottom empties into the contract name
    (ws / "system").mkdir(parents=True, exist_ok=True)
    (ws / "system" / "createPatchDict").write_text(
        "FoamFile { version 2.0; format ascii; class dictionary; "
        "object createPatchDict; }\n"
        "pointSync false;\n"
        f"patches ( {{ name {_empties[0]}; patchInfo {{ type empty; }} "
        "constructFrom patches; patches (bottomEmptyFaces topEmptyFaces); } );\n")
    (ws / ".cartesian2d").write_text("cartesian2DMesh\n")
    return {"success": True, "wrote": ["system/meshDict", "system/createPatchDict"],
            "topology": "external", "dimensionality": "2D", **summary,
            "next": "2D case written (cartesian2DMesh + front/back merge). Call "
                    "run_mesh NOW. Reconfigure ONLY on a concrete run_mesh failure."}
