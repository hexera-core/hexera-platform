# Responsibility: Implement the blocking gates a Gmsh run must pass before review.
# Boundaries: each gate states what it proves in the user's words.
from __future__ import annotations

import json
import logging
from pathlib import Path

from meshpipeline.contracts.failure_cause import FailureCause
from meshpipeline.engines.cad_fidelity import gate_cad_fidelity
from meshpipeline.engines.gates import GateCtx, GateSpec, refuse
from meshpipeline.engines.gmsh.gmsh_runner import quality_shortfalls
from meshpipeline.engines.region_check import gate_port_areas
from meshpipeline.engines.resolution_policy import CELL_LIMIT_PROVES, gate_cell_limit

logger = logging.getLogger(__name__)

#: Minimum elements that must span the NARROWEST bounding-box dimension. gmsh sizes
#: from a factor of the part DIAGONAL, so a long thin duct (diagonal = length) can end
#: up with an element bigger than its bore - a handful of cells across the flow that
#: still passes every shape-quality gate. The baseline corpus shipped 14 such "passes"
#: at 0.3-5% of budget (transition_006_fluid at 6,455 cells, s_duct_001_fluid 132x
#: coarser than its solid twin) - silent under-resolution and training-label poison.
#: 6 is the floor; the driver aims for 8 with margin.
RESOLUTION_FLOOR_CELLS = 6

#: The floor for a FLUID DOMAIN measured where it matters: cells across the local passage at
#: the narrowest wall (5th percentile over the boundary points). The same bar VMTK fills to
#: (engines/vmtk/criteria.py PASSAGE_MIN_CELLS_ACROSS); industry practice is 20-40.
PASSAGE_FLOOR_CELLS = 12

#: The floor for a mesh built from an FEA plan: elements through the thinnest wall, read the way
#: engines/fea_checks.py reads it (wall thickness over the element size on its face). The plan asks
#: for 2 (PLAN-fea-3); the 10% under it is the scatter of that reading (checks.TOLERANCE).
FEA_WALL_FLOOR = 1.8


def _gate_gmsh_manifest_valid(ctx: GateCtx) -> tuple[bool, str]:
    ws = Path(ctx.workspace)
    mp = ws / "mesh_manifest.json"
    if not mp.exists() or mp.stat().st_size == 0:
        return False, ("[MANIFEST_VALIDATION_FAILED] mesh_manifest.json missing "
                       "or empty - Builder did not write manifest")
    try:
        manifest = json.loads(mp.read_text())
    except json.JSONDecodeError as e:
        return False, f"[MANIFEST_VALIDATION_FAILED] mesh_manifest.json is malformed JSON: {e}"
    for key in ["schema_version", "geometry", "patches", "validation"]:
        if key not in manifest:
            return False, f"[MANIFEST_VALIDATION_FAILED] mesh_manifest.json missing required key: {key}"
    from meshpipeline.engines.bucket_files import present
    if not present(ws, "mesh.inp"):     # a big deck kept in the bucket is there (RUN-7)
        return False, ("[MANIFEST_VALIDATION_FAILED] mesh.inp missing - the FEA "
                       "deck (the deliverable) was not written; run_mesh again")
    q = manifest.get("quality", {}) or {}
    if q.get("fatal"):
        return False, refuse(f"[MANIFEST_VALIDATION_FAILED] fatal mesh defects: {q['fatal']} - "
                             "coarsen or repair the geometry approach and run_mesh again",
                             FailureCause.MESH_QUALITY, fatal=list(q["fatal"]))
    # THE CELL LIMIT is its own gate (resolution_policy.gate_cell_limit): a note on a sound
    # mesh, never a failure here (LAD-cfd-4)
    return True, ""


def _gate_sicn_floor(ctx: GateCtx) -> tuple[bool, str]:
    q = (ctx.manifest_or_load().get("quality") or {})
    sicn = q.get("min_sicn")
    if (q.get("fea") or {}).get("shell"):
        # A DELIVERED SHELL is judged by its own validity (plates have no SICN: engines/shell_delivery)
        shell_misses = quality_shortfalls(q)
        if not shell_misses:
            return True, ""
        return False, refuse(f"[QUALITY] {shell_misses[0]['measured']} shell elements are folded or flat - no solver "
                             "can use them", FailureCause.MESH_QUALITY, checks=shell_misses)
    if sicn is None:
        return False, refuse("[QUALITY] min_sicn missing from quality report - the mesh "
                             "was not quality-checked; run_mesh again",
                             FailureCause.MESH_QUALITY, unmeasured=["element quality (SICN)"])
    misses = quality_shortfalls(q)
    if not misses:
        return True, ""
    cfd = str(q.get("quality_bar") or "") == "cfd"
    said = "; ".join(
        f"{m['label']} {m['measured']:g} must be {m['op']} {m['threshold']:g}" for m in misses)
    what = ("a flow mesh is judged as a CFD solver sees it: no near-flat cells and no face "
            "beyond the non-orthogonality a solver can correct" if cfd else
            "near-degenerate elements corrupt FEA conditioning")
    return False, refuse(
        f"[QUALITY] {said} - {what}. These cells sit where two CAD faces meet at a sharp edge "
        "with too few elements across it. Fix in gmsh_spec.json: reduce size.value near small "
        "features (or lower curvature_nodes), keep optimize=true, and consider element_order 1 "
        "to isolate whether high-order snapping is the cause; then run_mesh again.",
        FailureCause.MESH_QUALITY, checks=misses)


def _gate_resolution_floor(ctx: GateCtx) -> tuple[bool, str]:
    """The mesh must resolve the NARROWEST dimension of the part, not just have
    well-shaped cells. Reads the element size and the bbox the driver already
    recorded, and rejects a mesh whose largest element spans the thin direction
    in fewer than RESOLUTION_FLOOR_CELLS cells. Self-contained: needs only fields
    quality.json already carries (size_h, bounds), so no mesh-image change is
    required for it to take effect."""
    q = (ctx.manifest_or_load().get("quality") or {})
    # AN FEA PLAN'S MESH (engines/fea_*.py): the solid's own rule is judged - at least
    # FEA_WALL_FLOOR elements through every wall (PLAN-fea-3), measured on the mesh - not a flow
    # cross-section's count across the narrowest box side
    from meshpipeline.contracts.mesh_purpose import is_fea_mesh
    if is_fea_mesh(q):   # NODE-4: every FEA mesh, whichever route built it
        # A VALID MESH IS THE ONLY BLOCKER (Areen, 21 Oct): the elements through each wall are a note
        # on the delivery (engines/fea_results, the VER-2 rows), never a failure
        return True, ""
    # THE MEASURED PASSAGE GATES when the driver could measure it: an under-resolved branch
    # or scroll cannot hide behind a well-resolved main run or a wide bounding box.
    local = q.get("passage_cells_across_local") or {}
    p05 = local.get("p05")
    if p05 is not None and float(p05) < PASSAGE_FLOOR_CELLS:
        return False, refuse(
            f"[RESOLUTION] undermeshed: {float(p05):g} cells across the passage at the "
            f"narrowest wall (5th percentile; median {local.get('median')}) - a CFD mesh needs "
            f"at least {PASSAGE_FLOOR_CELLS} everywhere (industry practice is 20-40). Fix in "
            "gmsh_spec.json: lower size.value (the passage field only tightens gmsh's own "
            "size, it cannot refine past size.mode='absolute' values that are too large), and "
            "run_mesh again.",
            FailureCause.UNDER_RESOLVED, cells_across=float(p05), needed=PASSAGE_FLOOR_CELLS)
    h = q.get("size_h")
    bounds = q.get("bounds")
    # An older deck without these fields is not judged here (the manifest/sicn
    # gates still apply); a floor cannot be enforced on data that is not present.
    if not h or not bounds or len(bounds) != 6:
        return True, ""
    extents = [bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2]]
    min_ext = min(e for e in extents if e > 0) if any(e > 0 for e in extents) else 0.0
    if min_ext <= 0 or float(h) <= 0:
        return True, ""
    cells_across = min_ext / float(h)
    # prefer the driver's own count when present (it knows the meshed extent exactly, and
    # whether the limiting width is the box or a declared port the flow must cross)
    cells_across = float(q.get("cells_across_min", cells_across))
    basis = str(q.get("min_extent_basis", "bbox"))
    if basis.startswith("port:"):
        min_ext = float(q.get("min_extent", min_ext))
        what = f"the flow width of its declared port {basis[5:]}"
    else:
        what = "the part's narrowest dimension"
    if cells_across < RESOLUTION_FLOOR_CELLS:
        return False, refuse(
            f"[RESOLUTION] the mesh spans {what} "
            f"({min_ext * 1000:.1f} mm) in only ~{cells_across:.1f} elements "
            f"(element size {float(h) * 1000:.1f} mm) - below the "
            f"{RESOLUTION_FLOOR_CELLS}-cell floor, so the flow cross-section is "
            "under-resolved even though the cells are well-shaped. Fix in "
            "gmsh_spec.json: set size.mode='absolute' with a value near "
            f"{min_ext / (RESOLUTION_FLOOR_CELLS + 2) * 1000:.1f} mm (or smaller), "
            "and run_mesh again. gmsh's default factor-of-diagonal sizing under-"
            "resolves long thin parts because the diagonal is the length, not the bore.",
            FailureCause.UNDER_RESOLVED, cells_across=float(cells_across),
            needed=RESOLUTION_FLOOR_CELLS)
    return True, ""


def _gate_gmsh_region_contract(ctx: GateCtx) -> tuple[bool, str]:
    manifest = ctx.manifest_or_load()
    if not (manifest and ctx.intake_patches):
        return True, ""
    from meshpipeline.engines.fea_engineer import is_engineer_workspace
    if is_engineer_workspace(ctx.workspace):
        # OPUS'S MESH (19 Dec, every mesh goes through Opus): the user's named groups are held to its build inside its
        # own loop (engines/fea_engineer.named_misses) and a name it could not place is said in its report - one missing
        # group never throws the delivered mesh away (local fix, never fatal)
        return True, ""
    # EVERY approved group is held to the deck, a `free` one included: a surface group the user
    # named must exist whatever its role. What is let through is only an UNDECLARED free group -
    # the leftover surfaces gmsh gathers into its default group - which no one approved or named.
    declared = {str(p.get("name") or "").strip() for p in ctx.intake_patches}
    types = {n: r for n, r in (manifest.get("patch_types") or {}).items()
             if r != "free" or n in declared}
    contracted = list(ctx.intake_patches)
    from meshpipeline.engines.contract import check_contract
    from meshpipeline.engines.gates import facts_of
    ok, diag = check_contract(
        intake_patches=contracted,
        manifest_patches={n: (manifest.get("patches") or {}).get(n, [])
                          for n in types},
        manifest_patch_types=types,
    )
    if ok:
        return True, ""
    # gmsh's groups are named in gmsh_spec.json, which the BUILDER writes - it reads this
    # diagnostic and can rename them, so unlike a deterministic case this mismatch keeps its
    # retries (contracts.failure_cause.retry_can_help)
    return False, refuse(str(diag), FailureCause.CONTRACT_MISMATCH,
                         **{**facts_of(diag), "retry_may_fix": True})


GMSH_GATES: tuple[GateSpec, ...] = (
    GateSpec(key="manifest_valid", check=_gate_gmsh_manifest_valid, section="MANIFEST",
             proves="The element deck was written and parses back - no fatal defects",
             cause=FailureCause.ENGINE_CRASHED),
    # Soundness BEFORE naming: run_gates stops at the first blocking failure, so with the
    # floor last a patch-name mismatch refused the run while leaving its quality unmeasured.
    # Deliverability, then is-it-sound, then is-it-what-was-asked-for.
    GateSpec(key="sicn_floor",     check=_gate_sicn_floor,          section="MESH",
             proves="No degenerate elements - every element clears the quality floor for FE assembly",
             cause=FailureCause.MESH_QUALITY),
    # Well-shaped is not the same as adequately resolved: this catches a mesh whose
    # cells are clean but too big to resolve the flow cross-section (the corpus's
    # silent under-spend). After sicn (a degenerate mesh is the worse news) and
    # before naming (an under-resolved mesh is not worth patch-checking).
    GateSpec(key="cell_limit", check=gate_cell_limit, blocking=False, section="MESH",
             proves=CELL_LIMIT_PROVES, cause=FailureCause.CELL_BUDGET),
    # A NOTE ON A SOUND MESH, NOT A FAILURE (engines/resolution_policy, LAD-cfd-1/3)
    GateSpec(key="resolution_floor", check=_gate_resolution_floor, blocking=False, section="MESH",
             proves="The narrowest dimension of the part is resolved in enough cells to carry the flow",
             cause=FailureCause.UNDER_RESOLVED, flow_only=True),
    GateSpec(key="patch_contract", check=_gate_gmsh_region_contract, section="GROUPS",
             proves="Every named group you asked for exists in the deck",
             cause=FailureCause.CONTRACT_MISMATCH),
    # SHARED with every engine (engines/region_check.py): each declared inlet/outlet delivered at
    # about the size declared - a port that swept in the wall round it, or a mesh of another
    # region, is refused here though every other gate passes
    GateSpec(key="port_areas", check=gate_port_areas, section="GROUPS",
             proves="Every inlet and outlet is the opening you declared, at its size",
             cause=FailureCause.PATCH_NOT_CAPTURED, flow_only=True),
    # SHARED with every flow engine (engines/cad_fidelity.py), and LAST: a sound, correctly named mesh
    # is held to the CAD it was built from - its boundary on the surface, none of the surface
    # missing, the fluid volume the CAD's. The numbers are recorded either way; only a mesh that is
    # not the part is refused (a smaller miss is said beside the delivered mesh)
    GateSpec(key="cad_fidelity", check=gate_cad_fidelity, section="GEOMETRY",
             proves="The mesh follows your CAD - its boundary lies on the surface, none of the surface is missing, and the volume matches",
             cause=FailureCause.PATCH_NOT_CAPTURED),
)
