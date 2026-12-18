# Responsibility: Write the mesh manifest that records what a completed run produced and in what units.
# Boundaries: it serialises facts the engine already established; it measures nothing and never guesses a unit.
# Collaborates with: contracts/mesh_units.py and each engine's finalize seam.
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from meshpipeline.contracts.geometry_units import LengthUnit
from meshpipeline.contracts.mesh_units import validate_completed_mesh_unit

logger = logging.getLogger(__name__)


def _patch_face_counts(workspace: Path) -> dict:
    bnd = workspace / "constant" / "polyMesh" / "boundary"
    counts: dict[str, int] = {}
    if bnd.exists():
        for m in re.finditer(r"(\w+)\s*\{[^}]*?nFaces\s+(\d+)",
                             bnd.read_text(errors="replace"), re.DOTALL):
            counts[m.group(1)] = int(m.group(2))
    return counts


def _inspection_regions(body_bbox) -> list[dict]:
    (x0, y0, z0), (x1, y1, z1) = body_bbox
    c = [(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2]
    L = [x1 - x0, y1 - y0, z1 - z0]
    box = [[x0, x1], [y0, y1], [z0, z1]]
    m = 1.5 * (max(L) or 1.0)                                  # frame slices on the body + near-field
    body_frame = [x0 - m, x1 + m, y0 - m, y1 + m, z0 - m, z1 + m]
    regions: list[dict] = []
    for i, tag in enumerate("xyz"):                           # 3 orthogonal slices through the body
        n = [0, 0, 0]; n[i] = 1
        regions.append({"name": f"slice_{tag}_centre", "kind": "slice",
                        "normal": n, "origin": c, "clip_box": body_frame})
    for i in sorted(range(3), key=lambda k: L[k])[:2]:        # near-wall on the two thinnest (flat) faces
        others = [k for k in range(3) if k != i]
        sn = min(others, key=lambda k: L[k])                  # slice plane CONTAINS the wall axis i
        n = [0, 0, 0]; n[sn] = 1
        b = [list(p) for p in box]
        pad_i = (L[i] or 0.01) * 0.8
        b[i] = [box[i][1] - pad_i, box[i][1] + pad_i]         # straddle the body's +face (the wall)
        for k in others:                                      # keep the long axes to a readable strip
            ck = (box[k][0] + box[k][1]) / 2; hk = (box[k][1] - box[k][0]) * 0.35
            b[k] = [ck - hk, ck + hk]
        regions.append({"name": f"nearwall_{'xyz'[i]}", "kind": "nearwall", "normal": n,
                        "origin": c,
                        "clip_box": [b[0][0], b[0][1], b[1][0], b[1][1], b[2][0], b[2][1]]})
    return regions



def _delivered_mesh_exists(ws: Path, mesh_mode: str) -> bool:
    # The engine's own declared marker, never a path guessed here. An unknown engine falls back to
    # the OpenFOAM layout rather than claiming a mesh exists.
    try:
        from meshpipeline.engines.registry import get_spec

        deliverable = get_spec(mesh_mode).deliverable
        marker = deliverable.marker if deliverable is not None else "constant/polyMesh/owner"
    except Exception:  # noqa: BLE001 - an unregistered engine must not crash manifest writing
        marker = "constant/polyMesh/owner"
    # a big deck kept in the bucket is still this result's deck (engines/bucket_files, RUN-7)
    from meshpipeline.engines.bucket_files import present
    return (ws / marker).exists() or present(ws, marker)


def _review_surface(ws: Path) -> str:
    """The surface the reviewer walks: mesh.msh, or - when a big FEA mesh stayed in the bucket -
    the surface-only copy the mesher wrote of it (engines/bucket_files, RUN-7)."""
    from meshpipeline.engines.bucket_files import REVIEW_SURFACE_FILE
    msh, stand_in = ws / "mesh.msh", ws / REVIEW_SURFACE_FILE
    return str((stand_in if not msh.exists() and stand_in.is_file() else msh).resolve())


def _engine_serves_region_slices(mesh_mode: str) -> bool:
    """Whether this engine's declared review surface can REDEEM an interior-slice promise.

    `inspection_regions` is a promise to the reviewer: the review context renders it as
    "call inspect_region(<name>)". The runtime kind-gates that tool on the session's
    REGION inspection targets, so on an engine that declares none (gmsh, vmtk) every call
    is refused - and a reviewer sent to a tool that never produces evidence stalls the
    review into a no-progress non-verdict (job 63ff3d42: 8 rounds, 0 submissions,
    reviewer_evidence_missing). The promise is published ONLY when the engine's own spec
    declares a REGION target. Fail closed: an unknown engine promises nothing.
    """
    try:
        from meshpipeline.contracts.review_evidence import TargetKind
        from meshpipeline.engines.registry import get_spec

        return any(t.kind is TargetKind.REGION
                   for t in get_spec(mesh_mode).inspection_targets)
    except Exception:  # noqa: BLE001 - an unregistered engine must not crash manifest writing
        return False


def _published_volume(ws: Path, volume_path: str | None) -> str | None:
    """The volume the manifest may publish: a FILE a reader can open, or None.

    `mesh_paths.volume` is a file artifact for every engine (a VTU/VTP the review slices, the
    deliverable deck for gmsh, the lumen mesh for vmtk). A directory published there (an
    OpenFOAM `constant/`) is no volume any renderer reads: the review dropped it as absent while
    the manifest still promised slices through it, so every such review ended before the model
    was asked (EXPECTED_TARGET_MISSING). Absence is a real, stated state; a stand-in path is not.
    """
    if not volume_path:
        return None
    p = Path(volume_path)
    if (p if p.is_absolute() else ws / p).is_dir():
        logger.warning("manifest: volume %r is a directory, not a volume file - none published",
                       p.name)
        return None
    return volume_path


def _validation_block(types: set, owner: bool, fc: dict, roles: dict) -> dict:
    return {
        "has_wall": "wall" in types,
        "has_inflow": ("inlet" in types) or ("farfield" in types),
        "has_outflow": ("outlet" in types) or ("farfield" in types),
        "patch_validation": {p: fc.get(p, 0) > 0 for p in roles},
        "body_has_faces": any(fc.get(p, 0) > 0 for p, r in roles.items() if r == "wall"),
        "volume_exists": owner,
        "warnings": [],
    }


def write_manifest(workspace, *, patch_types: dict, patch_entities: dict,
                   bbox: tuple, quality: dict, domain: str = "",
                   body_bbox=None, mesh_bounds=None, volume_path: str | None = None,
                   requested_box=None, mesh_units: str,
                   mesh_mode: str = "cfmesh",
                   engine_params: dict | None = None, flow_topology: str = "",
                   reference_length=None, symmetry_faces: list | None = None,
                   inspection_regions: list | None = None) -> dict:
    # STATED, NOT DEFAULTED. `mesh_units` is keyword-only and has no default, so an engine that
    # forgets it fails here - before any deliverable is announced - rather than writing a manifest
    # whose unit each consumer then guessed differently. Validated at the point of writing because
    # this is where the artifact becomes durable.
    mesh_units = validate_completed_mesh_unit(
        mesh_units.value if isinstance(mesh_units, LengthUnit) else mesh_units).value
    ws = Path(workspace)
    volume_path = _published_volume(ws, volume_path)
    fc = _patch_face_counts(ws)
    roles = dict(patch_types)
    # INS-40: the openings the staging left unmeshed (a cavity no inlet opens into) are not this mesh's patches -
    # they were told before meshing, and the verdict holds the mesh to them as told (VER-13), never as met
    from meshpipeline.cad.fluid_passages import openings_not_meshed, passages_side_by_side
    told = openings_not_meshed(ws)
    if told:
        roles = {p: r for p, r in roles.items() if p not in told}
        if isinstance(patch_entities, dict):
            patch_entities = {p: e for p, e in patch_entities.items() if p not in told}
        quality = {**quality, "openings_not_meshed": sorted(told),
                   "openings_not_meshed_words": list(dict.fromkeys(told[n] for n in sorted(told)))}
        # INT-tmp9: an opening left as wall that the problems-to-fix record carries is not said twice on the verdict
        from meshpipeline.cad.internal_surface import openings_as_problems
        as_problem = openings_as_problems(ws)
        if as_problem:
            quality["openings_as_problems"] = as_problem
    # VER-13: how many separate passages the mesh holds side by side - the regions it is meant to have
    side = passages_side_by_side(ws)
    if side > 1:
        quality = {**quality, "passages_side_by_side": side}
    # VER-25: the fluid built from the part's own faces against the staged inside, when the run has both
    from meshpipeline.engines.workspace_facts import fluid_volumes
    quality = {**quality, **fluid_volumes(ws)}
    # INT-tmp41: a fluid region that is plainly not the part's inside, as the hex core read it before meshing
    from meshpipeline.engines.workspace_facts import region_problems
    quality = {**quality, **region_problems(ws)}
    if not isinstance(quality.get("wrap"), dict):
        # WRAP-8 (INS-54): a mesh built on the inside wrap's fluid wall says so, with the part's own numbers
        from meshpipeline.cad.alpha_wrap.inside_stage import delivered_quality
        quality = {**quality, **delivered_quality(ws)}
    types = set(roles.values())
    # "the mesh physically exists" - asked of THE ARTIFACT THIS ENGINE DELIVERS, which each spec
    # already declares as its Deliverable marker. This used to be a hardcoded
    # constant/polyMesh/owner probe: true for the three OpenFOAM engines and structurally false for
    # gmsh (mesh.inp) and vmtk (mesh.vtu), so a 35,994-tetrahedron vmtk mesh published
    # mesh_written: false. Two engines were publishing a fact about themselves that was never true.
    owner = _delivered_mesh_exists(ws, mesh_mode)
    # box_* keys = the ACTUAL meshed extent (octree-padded) for INFO/reference.
    gb = list(mesh_bounds) if (mesh_bounds and len(mesh_bounds) == 6) else list(bbox)
    x0, y0, z0, x1, y1, z1 = gb
    geometry = {"box_xmin": x0, "box_xmax": x1, "box_ymin": y0,
                "box_ymax": y1, "box_zmin": z0, "box_zmax": z1}
    # domain_box = the REQUESTED far-field box (what the builder prepared). This is
    # what the A1 domain-extent gate measures. Falls back to the meshed bounds only
    # if the prepared box is unavailable (octree padding then adds tolerance noise).
    if requested_box and len(requested_box) == 2:
        (dmnx, dmny, dmnz), (dmxx, dmxy, dmxz) = requested_box
        geometry["domain_box"] = {"xmin": float(dmnx), "xmax": float(dmxx),
                                  "ymin": float(dmny), "ymax": float(dmxy),
                                  "zmin": float(dmnz), "zmax": float(dmxz)}
    else:
        geometry["domain_box"] = {"xmin": x0, "xmax": x1, "ymin": y0,
                                  "ymax": y1, "zmin": z0, "zmax": z1}
    # the box faces that are symmetry planes ([{patch, axis, side}], as the builder placed them):
    # they lie on the body by design, so the extent gate owes them no margin. Empty for a box
    # whose every face is far field (or floor).
    geometry["symmetry_faces"] = [dict(f) for f in (symmetry_faces or []) if isinstance(f, dict)]
    if body_bbox:
        (bx0, by0, bz0), (bx1, by1, bz1) = body_bbox
        geometry["body_box"] = {"xmin": bx0, "xmax": bx1, "ymin": by0,
                                "ymax": by1, "zmin": bz0, "zmax": bz1}
        # chord = streamwise (x) body extent - the unit the planner's margins are natively
        # in (flow is along +x here). The user's "Nc" requests are in THEIR unit, which is
        # reference_length when they stated one: a CRM brief quotes MACs, and judging those
        # against body lengths rejected a correct domain twice.
        geometry["chord"] = max(float(bx1) - float(bx0), 1e-9)
        geometry["reference_length"] = (float(reference_length) if reference_length
                                        else geometry["chord"])
        geometry["reference_length_source"] = ("user_stated" if reference_length
                                               else "body_streamwise_extent")
    # Evidence-backed production-grade report card (engines.quality_criteria):
    # per-criterion threshold vs measured vs verdict, each with rationale + a
    # curated citation - so the reviewer/intake can JUSTIFY quality to the
    # user instead of asserting it. Build-time-only keys (rc/timed_out) are absent
    # at manifest time and show as not-evaluated; the build judge already gated them.
    # CFDREQ-6: on a flow mesh, the user's requirements from their notes, asked against delivered (the result's rows
    # and the verdict's read them). No reading in the workspace: the quality record is exactly what it was
    from meshpipeline.contracts.mesh_purpose import is_fea_mesh
    from meshpipeline.engines.quality_criteria import evaluate as _qc_evaluate
    from meshpipeline.engines.quality_criteria import measurements_from_manifest
    if not is_fea_mesh(quality):   # NODE-4: by purpose, never by which route built the mesh
        from meshpipeline.engines.cfd_requirements import attach as _asked
        quality = _asked(ws, quality, mesh_mode)
        # VER-26: how evenly the cell size changes, measured on the delivered polyMesh for every flow mesher (a ground
        # plane left out: a floor graded away from the body is not the part's wall); none for a mesh with no polyMesh
        from meshpipeline.engines import size_smoothness as _SS
        if _SS.QUALITY_KEY not in quality:
            from meshpipeline.engines.ground_plane import ground_patch_name
            _ground = ground_patch_name([{"name": n, "type": r} for n, r in roles.items()])
            _smooth = _SS.measure(ws, skip=(_ground,) if _ground else ())
            if _smooth:
                quality = {**quality, _SS.QUALITY_KEY: _smooth}
    # The engine's WHOLE quality dict feeds the criteria (each engine's rows pick their own keys;
    # absent keys read as not-evaluated) + wall_faces, which is manifest-derived rather than
    # engine-reported. The mapping lives in quality_criteria so the pre-review quality gate judges
    # the SAME measurements this report card is built from - a manifest cannot publish a grade its
    # own numbers contradict.
    _qc_rows = _qc_evaluate(mesh_mode, measurements_from_manifest(
        {"quality": quality, "patch_face_counts": fc, "patch_types": roles,
         "flow_topology": flow_topology or ""}))
    _gating = [r for r in _qc_rows if r["gating"] and r["passed"] is not None]
    manifest = {
        "schema_version": "2.1", "mesh_mode": mesh_mode, "mesh_written": owner,
        "engine_params": dict(engine_params or {}),
        "flow_topology": flow_topology or "",   # neutral flow-regime fact (NOT an engine_param)
        "cell_count": quality.get("cells", 0), "mesh_units": mesh_units,
        "domain": domain,
        "quality_criteria": {
            "engine": mesh_mode,
            "production_grade": bool(all(r["passed"] for r in _gating)) if _gating else None,
            "criteria": _qc_rows,
        },
        "geometry": geometry,
        "patches": patch_entities or {p: [] for p in roles},
        "patch_types": roles,
        "patch_face_counts": fc, "quality": quality,
        "mesh_paths": {"surface": _review_surface(ws), "volume": volume_path},
        # the engine's own slices when it names them (a thermal model's: across the board and
        # through the hottest parts), else the generic ones through the body. Every slice is a
        # cut through the VOLUME: with none published there is nothing to cut, so none is promised.
        "inspection_regions": (([dict(r) for r in inspection_regions] if inspection_regions
                                else _inspection_regions(body_bbox) if body_bbox else [])
                               if volume_path and _engine_serves_region_slices(mesh_mode)
                               else []),
        "validation": _validation_block(types, owner, fc, roles),
    }
    (ws / "mesh_manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
    return manifest
