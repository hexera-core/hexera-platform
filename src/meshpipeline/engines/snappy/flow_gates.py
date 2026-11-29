# Responsibility: Implement the blocking gates a snappyHexMesh run must pass before review.
# Boundaries: the flow-engine gate set: manifest validity, the patch contract, boundary typing and the quality floor.
from __future__ import annotations

import json
import logging
from pathlib import Path

import meshpipeline.settings.policy as polcfg
from meshpipeline.contracts.failure_cause import FailureCause
from meshpipeline.engines.cad_fidelity import gate_cad_fidelity
from meshpipeline.engines.gates import GateCtx, GateFeedback, GateSpec, refuse
from meshpipeline.engines.passage import PASSAGE_FLOOR_CELLS
from meshpipeline.engines.region_check import gate_port_areas
from meshpipeline.engines.resolution_policy import CELL_LIMIT_PROVES, gate_cell_limit

logger = logging.getLogger(__name__)


#: The files an OpenFOAM polyMesh is MADE of. `owner` alone was checked, so a mesh missing its
#: points or faces - which no solver and no reader can open - passed the deliverable gate.
#: Defined once for the bundle, beside the reconstruction check that also reads it.
from meshpipeline.engines.snappy.parallel_stages import REQUIRED_POLYMESH as _POLYMESH_REQUIRED


def _polymesh_is_complete(pm: Path, engine_label: str) -> tuple[bool, str]:
    if not pm.is_dir():
        return False, (f"constant/polyMesh missing - {engine_label} produced no volume mesh")
    missing = [f for f in _POLYMESH_REQUIRED if not (pm / f).exists()]
    if missing:
        return False, (
            f"constant/polyMesh is incomplete - missing {missing}. An OpenFOAM mesh is the whole "
            f"set {list(_POLYMESH_REQUIRED)}; no solver or reader can open it without them. "
            f"{engine_label} did not finish writing the mesh - run_mesh again.")
    empty = [f for f in _POLYMESH_REQUIRED if (pm / f).stat().st_size == 0]
    if empty:
        return False, (f"constant/polyMesh is incomplete - {empty} are present but EMPTY; "
                       f"{engine_label} was interrupted mid-write. Run run_mesh again.")
    return True, ""


def _validate_manifest(workspace: Path, domain: str = "") -> tuple[bool, str]:
    manifest_path = workspace / "mesh_manifest.json"

    if not manifest_path.exists() or manifest_path.stat().st_size == 0:
        return False, "mesh_manifest.json missing or empty - Builder did not write manifest"

    try:
        with open(manifest_path) as f:
            manifest = json.load(f)
    except json.JSONDecodeError as e:
        return False, f"mesh_manifest.json is malformed JSON: {e}"

    logger.debug("_validate_manifest: top-level keys received: %s", list(manifest.keys()))

    for key in ["schema_version", "geometry", "patches", "validation"]:
        if key not in manifest:
            return False, f"mesh_manifest.json missing required key: {key}"

    _reviewer_fields = {
        "mesh_units":              "reviewer cannot reference physical dimensions",
        "domain":                  "reviewer system prompt domain field will be empty",
    }
    for field, reason in _reviewer_fields.items():
        if not manifest.get(field):
            logger.warning(
                "_validate_manifest: manifest missing '%s' - %s - job will continue - workspace=%s",
                field, reason, workspace,
            )

    v = manifest.get("validation", {})

    if not v.get("has_wall", False):
        return False, refuse("mesh_manifest.json: no patch of TYPE wall - surface classification "
                             "failed", FailureCause.CONTRACT_MISMATCH, missing_roles=["wall"])
    if not (v.get("has_inflow", False) and v.get("has_outflow", False)):
        return False, refuse(
            "mesh_manifest.json: missing inflow/outflow boundary "
            "(need a patch of TYPE inlet + TYPE outlet, or a single TYPE farfield)",
            FailureCause.CONTRACT_MISMATCH, missing_roles=["inflow or outflow"])
    _patch_val = v.get("patch_validation", {})
    _empty = [name for name, has_faces in _patch_val.items() if not has_faces]
    if _empty:
        from meshpipeline.engines.preflight import zero_face_feedback
        return False, zero_face_feedback(
            f"mesh_manifest.json: these patches have zero faces: {_empty}", _empty, workspace)

    # THE CELL LIMIT is its own gate now (resolution_policy.gate_cell_limit, cell_limit below):
    # a note on a sound mesh, never a failure here (LAD-cfd-4).

    # snappyHexMesh writes a native OpenFOAM polyMesh. (The engine label here used to read
    # "cfMesh" - inherited verbatim from the retired shared module, so a snappy user was told
    # another mesher had failed.)
    if not manifest.get("mesh_written", False):
        return False, "mesh_manifest.json: snappyHexMesh reported the mesh was not written"
    ok, why = _polymesh_is_complete(workspace / "constant" / "polyMesh", "snappyHexMesh")
    if not ok:
        return False, why
    return True, ""


def _gate_manifest_valid(ctx: GateCtx) -> tuple[bool, str]:
    ok, err = _validate_manifest(Path(ctx.workspace), domain=ctx.domain)
    if ok:
        return True, ""
    if isinstance(err, GateFeedback):
        return False, err.prefixed("[MANIFEST_VALIDATION_FAILED] ")
    return False, f"[MANIFEST_VALIDATION_FAILED] {err}"


def _gate_patch_contract(ctx: GateCtx) -> tuple[bool, str]:
    manifest = ctx.manifest_or_load()
    if not (manifest and ctx.intake_patches):
        return True, ""
    from meshpipeline.engines.contract import check_contract
    ok, diag = check_contract(
        intake_patches=ctx.intake_patches,
        manifest_patches=manifest.get("patches", []),
        manifest_patch_types=manifest.get("patch_types", {}),
    )
    return ok, ("" if ok else diag)


def _gate_boundary_types(ctx: GateCtx) -> tuple[bool, str]:
    from meshpipeline.engines.snappy.finalize import reconcile_boundary_types
    reason = reconcile_boundary_types(ctx.workspace, ctx.intake_patches or [])
    return (False, reason) if reason else (True, "")


def _gate_resolution_floor(ctx: GateCtx) -> tuple[bool, str]:
    """The fill must span the passage where it matters: cells across the local passage at the
    narrowest wall (5th percentile of the boundary points, measured beside the mesh for
    internal flow), with the side passages the flow can go round set aside
    (engines/passage_flow.judge_resolution). A mesh without the measure (external flow, an older
    image) is not judged. A run whose approval accepted fewer cells across its narrowest spots
    (engines/gap_sizing: the cell limit could not hold the rule) is judged against what was
    accepted."""
    from meshpipeline.engines.gap_sizing import accepted_floor
    from meshpipeline.engines.passage_flow import judge_resolution, refuse_under_resolved
    manifest = ctx.manifest_or_load()
    verdict = judge_resolution(manifest.get("quality") or {},
                               accepted_floor(ctx.workspace, ctx.engine_params)
                               or PASSAGE_FLOOR_CELLS)
    if verdict.ok:
        return True, ""
    x = float(verdict.cells_across or 0.0)
    # THE LEVER THAT MOVES IT. The internal wall cell is bore / cells_across_diameter whatever the
    # surface level (drivers.py: base = wall cell x 2^level). The old advice - "refine the wall
    # surface level" - sent job 02ed0d14's re-plan to raise the level expecting twice the cells
    # across, and only its 24 -> 28 across moved anything: 8.3 -> 9.8, a 27-minute attempt spent.
    factor = (PASSAGE_FLOOR_CELLS + 1) / x if x > 0 else 2.0
    # WHAT THAT REBUILD COSTS, at the least: every cell near the wall shrinks by the factor, so the
    # count grows by at least its square. Over the job's cell limit, no rebuild can reach the floor
    # and the retry policy does not start one (failure_cause.retry_can_help).
    cells = manifest.get("cell_count")
    facts: dict = {}
    if isinstance(cells, (int, float)) and not isinstance(cells, bool) and cells > 0 and x > 0:
        facts = {"cells": int(cells), "cell_limit": int(polcfg.CELL_HARD_LIMIT),
                 "rebuild_cells": int(cells * (PASSAGE_FLOOR_CELLS / x) ** 2)}
    return False, refuse_under_resolved(
        verdict,
        f"Raise cells_across_diameter by at least x{factor:.2g} so {PASSAGE_FLOOR_CELLS + 1} "
        "cells span it: the internal wall cell is the bore over cells_across_diameter, and "
        "surface_level alone does not change it. Then run_mesh again.",
        **facts)


def _gate_wall_function_layer(ctx: GateCtx) -> tuple[bool, str]:
    """CFDREQ-27: a planned wall-function layer that sits under a cell more than twice thinner on more of the wall
    than the y+ row can leave out is refused here, with no lever on this engine (engine_fallback.GATE_LEVERS): the
    ladder moves the run to the next engine, and this sound mesh is kept as the fallback (DELIVERABLE_GATES). A plan
    with no wall-function layer, or a wall that cannot be measured, is not judged."""
    from meshpipeline.engines.cfd_requirements import WALL_FUNCTION_JUMP_SWITCH_PCT, wall_function_jump
    got = wall_function_jump(ctx.workspace, ctx.manifest_or_load().get("quality") or {})
    if not got:
        return True, ""
    ratio = got.get("next_over_first")
    above = f" (the cell above it is {ratio:.2f} of its height)" if isinstance(ratio, float) else ""
    return False, refuse(
        f"The wall-function first layer ({got['first_m'] * 1e3:.2f} mm) sits under a cell more than twice thinner "
        f"on {got['under_jump_pct']:.1f}% of the wall{above}, more than the {WALL_FUNCTION_JUMP_SWITCH_PCT:.0f}% "
        "the y+ row can leave out: snappyHexMesh lays the layer on its snapped wall cells and has no setting that "
        "lifts them; an engine that splits the wall cell builds this layer instead.",
        FailureCause.MESH_QUALITY.value, **got)


def _gate_layer_stack(ctx: GateCtx) -> tuple[bool, str]:
    """CFDREQ-28: a planned layer stack snappyHexMesh kept on less of the wall than the layer row needs is refused
    here, with no lever on this engine (engine_fallback.GATE_LEVERS): the ladder moves the run to an engine that
    splits its wall cell into the layers, and this sound mesh is kept as the fallback (DELIVERABLE_GATES), chosen
    over the other engine's mesh when its wall is the nearer the bar (gate_distance). A plan with no stack, or a
    wall that was not measured, is not judged."""
    from meshpipeline.engines.cfd_requirements import STACK_KEPT_PCT, relative_on_retry, stack_lost
    got = stack_lost(ctx.workspace, ctx.manifest_or_load().get("quality") or {})
    if not got:
        return True, ""
    if relative_on_retry(ctx.workspace):
        # CFDREQ-33 amended (rulebook 113): a stack written in metres that may be written on each face's own cells is
        # answered on this engine first - the next attempt writes it so (engine_fallback.lever_bears)
        from meshpipeline.engines.cfd_requirements import edges_finer_than_wall
        # CFDREQ-40: the faces finer than the wall cell are blamed only when the dictionary refines any (its edges)
        where = ("on wall faces finer than the wall cell" if edges_finer_than_wall(ctx.workspace)
                 else "round wall faces where a layer would fold a cell")
        return False, refuse(
            f"The {got['layers']}-layer stack was kept on {got['coverage_pct']:.1f}% of the wall, under the "
            f"{STACK_KEPT_PCT:.0f}% the layer row needs: snappyHexMesh dropped the stack {where}; the next attempt "
            "sizes the same stack on each face's own cells.",
            FailureCause.MESH_QUALITY.value, **got, relative_next=True)
    return False, refuse(
        f"The {got['layers']}-layer stack was kept on {got['coverage_pct']:.1f}% of the wall, under the "
        f"{STACK_KEPT_PCT:.0f}% the layer row needs: snappyHexMesh drops layers wherever one would fold a cell, and "
        "no setting of its layer stage kept this stack; an engine that splits the wall cell into the layers builds it "
        "instead.",
        FailureCause.MESH_QUALITY.value, **got)


def _gate_quality_floor(ctx: GateCtx) -> tuple[bool, str]:
    # This engine's OWN declared gating criteria, enforced before the reviewer can see the mesh.
    # The bars and thresholds are the engine's (engines/snappy/criteria.py); this gate adds none.
    # gmsh and vmtk have always had the equivalent boundary (sicn_floor / quality_floor); snappy
    # declared its bars, published them in the manifest, and nothing consumed them.
    from meshpipeline.engines.quality_criteria import gate_declared_criteria
    return gate_declared_criteria("snappy", ctx.manifest_or_load())


FLOW_GATES: tuple[GateSpec, ...] = (
    GateSpec(key="manifest_valid", check=_gate_manifest_valid, section="MANIFEST",
             proves="The mesh is structurally sound - no negative-volume, open or mis-oriented cells",
             cause=FailureCause.ENGINE_CRASHED),
    # Soundness BEFORE naming: run_gates stops at the first blocking failure, so with the
    # floor last a patch-name mismatch refused the run while leaving its quality unmeasured.
    # Deliverability, then is-it-sound, then is-it-what-was-asked-for.
    GateSpec(key="quality_floor",  check=_gate_quality_floor,       section="MESH",
             proves="The mesh clears every quality bar snappyHexMesh requires - skewness is localized and the body is captured on the wall",
             cause=FailureCause.MESH_QUALITY),
    # A NOTE ON A SOUND MESH, NOT A FAILURE (engines/resolution_policy, LAD-cfd-1/3): every
    # gate after it still runs, the executor records the shortfall, the router climbs the
    # resolution ladder while a rung is left, and a sound mesh is delivered with the note after.
    GateSpec(key="cell_limit", check=gate_cell_limit, blocking=False, section="MESH",
             proves=CELL_LIMIT_PROVES, cause=FailureCause.CELL_BUDGET),
    GateSpec(key="resolution_floor", check=_gate_resolution_floor, blocking=False, section="MESH",
             proves="Every passage the flow must go through is spanned by enough cells to carry it (12 at the narrowest wall)",
             cause=FailureCause.UNDER_RESOLVED),
    GateSpec(key="patch_contract", check=_gate_patch_contract, section="GROUPS",
             proves="Every boundary you named exists in the mesh, and carries real faces",
             cause=FailureCause.CONTRACT_MISMATCH),
    # SHARED with every engine (engines/region_check.py): each declared inlet/outlet delivered at
    # about the size declared - a port that swept in the wall round it, or a mesh of another
    # region, is refused here though every other gate passes
    GateSpec(key="port_areas", check=gate_port_areas, section="GROUPS",
             proves="Every inlet and outlet is the opening you declared, at its size",
             cause=FailureCause.PATCH_NOT_CAPTURED),
    GateSpec(key="boundary_types", check=_gate_boundary_types, section="GROUPS",
             proves="Each boundary is typed as the solver needs it (wall / symmetry / empty)",
             cause=FailureCause.BOUNDARY_TYPE),
    # CFDREQ-27: a wall-function layer under a jump on more of the wall than the y+ row can leave out - no lever
    # on this engine, so the ladder's next engine builds it and this mesh is the fallback
    GateSpec(key="wall_function_layer", check=_gate_wall_function_layer, section="MESH",
             proves="The wall-function first layer sits on cells that suit it - no cell more than twice thinner above it over the wall the y+ row counts",
             cause=FailureCause.MESH_QUALITY),
    # CFDREQ-28: the planned stack kept on under the layer row's share of the wall - no lever on this engine, so the
    # ladder's next engine builds it and this mesh is the fallback
    GateSpec(key="layer_stack", check=_gate_layer_stack, section="MESH",
             proves="The planned boundary-layer stack stands on the share of the wall the layer row needs (80%)",
             cause=FailureCause.MESH_QUALITY),
    # SHARED with every flow engine (engines/cad_fidelity.py), and LAST: a sound, correctly named mesh
    # is held to the CAD it was built from - its boundary on the surface, none of the surface
    # missing, the fluid volume the CAD's. The numbers are recorded either way; only a mesh that is
    # not the part is refused (a smaller miss is said beside the delivered mesh)
    GateSpec(key="cad_fidelity", check=gate_cad_fidelity, section="GEOMETRY",
             proves="The mesh follows your CAD - its boundary lies on the surface, none of the surface is missing, and the volume matches",
             cause=FailureCause.PATCH_NOT_CAPTURED),
)
