# Responsibility: Turn what a body-fitted run wrote into the manifest the pipeline and the reviewer read.
# Owns: the quality dict for this route, the delivered boundary types, and the executor's finalize contract.
# Boundaries: it reports; it judges nothing (engines/bodyfit/gate_chain.py and gates.py do), and it measures nothing the run did not already measure.
"""The manifest, built only from numbers the run measured.

NOTHING HERE IS RE-DERIVED. Every figure comes out of `bodyfit_report.json`, which the runner wrote
on the machine that had the mesh. That is not tidiness: an unmeasured non-orthogonality carried as
0.0 reads as a perfect mesh to every gate that compares it against a bar, and a wall position
re-measured at home would need the 61.5M-cell mesh to have come home, which it has not and will
not.

WHAT THIS ROUTE PUBLISHES THAT THE CUT-CELL ROUTE CANNOT. Three numbers, and they are the reason
the route exists at all:

    quality.wall_position   how far the wetted wall sits from the CAD, area-weighted, per axis
    quality.cells_across    the measured count across the channel, by chord scan
    quality.conformal       whether the two sides of the interface SHARE their faces

A cut-cell mesh of the same part answers the first with half a cell by construction. Publishing
them is what lets a reviewer and a customer tell the two apart, because outside the channel the two
meshes print identical patch areas and identical cell counts.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

#: The sentence a region whose boundary file could not be opened contributes to `empty_patches`.
#: Its own sentence, and not an absence, for the reason cfmesh_conjugate's gate gives: an
#: unreadable boundary file and a patch with no faces are both "this name has no surface behind
#: it", and the reader's next move is different for each.
BOUNDARY_UNREADABLE = "the boundary file of region {region} could not be read: {why}"

_PATCH_BLOCK = re.compile(r"([^\s(){};]+)\s*\{([^{}]*)\}")


def _strip_header(text: str) -> str:
    i = text.find("FoamFile")
    if i < 0:
        return text
    j = text.find("}", i)
    return text[j + 1:] if j > 0 else text


def region_patch_types(polymesh: Path) -> dict[str, str]:
    """Patch name -> the type the DELIVERED boundary file gives it, for one region.

    `measure.read_boundary` answers (nFaces, startFace) and deliberately says nothing about type;
    this is the other question. Both read the same file and neither is the other's fallback.
    """
    p = Path(polymesh) / "boundary"
    out: dict[str, str] = {}
    for m in _PATCH_BLOCK.finditer(_strip_header(p.read_text(errors="replace"))):
        t = re.search(r"\btype\s+(\w+);", m.group(2))
        if t:
            out[m.group(1)] = t.group(1)
    return out


def delivered_boundary_types(ws: Path, intake_patches: list | None = None) -> dict[str, str]:
    """Every patch the delivered mesh carries, across every region, with its type.

    ONE MAP ACROSS REGIONS, which is what the pipeline's `patch_types` is. The interface patches
    appear under both their names (`fluid_to_solid` and `solid_to_fluid`) because they are two
    patches on two meshes, and collapsing them would hide the case where only one side was
    retyped.
    """
    out: dict[str, str] = {}
    root = ws / "constant"
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not (d / "polyMesh" / "boundary").exists():
            continue
        try:
            out.update(region_patch_types(d / "polyMesh"))
        except OSError as exc:
            logger.warning("bodyfit: region %s boundary not readable: %s", d.name, exc)
    return out


def _empty_patches(report: dict) -> list[str]:
    """The named patches the delivered mesh has no faces behind, region-prefixed.

    READ PER REGION, never off a merged table. The pre-split mesh survives the split at the root
    with every patch carrying the regions' faces added together, so a check there sees every patch
    populated even when the coolant never reaches the face the customer named as its inlet.
    """
    out: list[str] = []
    for name, r in sorted((report.get("regions") or {}).items()):
        if not isinstance(r, dict):
            continue
        if r.get("why") and not r.get("patches"):
            out.append(BOUNDARY_UNREADABLE.format(region=name, why=r["why"]))
            continue
        for patch, faces in sorted((r.get("patches") or {}).items()):
            if int(faces or 0) <= 0:
                out.append(f"{name}:{patch} has no faces")
    return out


def unreadable_boundaries(empty: list) -> list[str]:
    """The entries of `empty_patches` that are an unreadable region rather than an empty patch."""
    head = BOUNDARY_UNREADABLE.split("{", 1)[0]
    return [str(x) for x in (empty or []) if str(x).startswith(head)]


def quality_of(ws: Path, report: dict) -> dict:
    """The manifest's quality dict for a body-fitted case."""
    regions = report.get("regions") or {}
    rows: list[dict] = []
    fatal: list[str] = []
    cm_judged = cm_failed = 0
    for name in sorted(regions):
        r = regions[name]
        if not isinstance(r, dict):
            continue
        if r.get("checkmesh_ok") is not None:
            cm_judged += 1
            if not r.get("checkmesh_ok"):
                cm_failed += 1
                fatal.append(f"{name}:{r.get('checkmesh_why') or 'checkMesh refused this region'}")
        cell = r.get("cell") or {}
        across = r.get("across") or {}
        pos = r.get("position") or {}
        rows.append({
            "name": name,
            "type": r.get("type") or "solid",
            # CELLS AND FACES COME OFF THE PATCH TABLE AND THE SPLIT, never off a guess. A region
            # this run could not measure reports None here rather than 0: zero cells is a claim.
            "cells": report.get("zones", {}).get(name),
            "mesh_ok": bool(r.get("checkmesh_ok")),
            "checkmesh_verdict": ("passed" if r.get("checkmesh_ok") else
                                  ("failed" if r.get("checkmesh_ok") is False else "")),
            "checkmesh_why": r.get("checkmesh_why") or "",
            # WHICH SKEWNESS checkMesh's one number WAS, split internal from interface with each
            # far side's reading of its own matching patch beside it. Carried per region because
            # the gate chain reads these rows and not the mesher's report, so a split measured on
            # the mesher and left there is a split nothing can say (gates.gate_interface_skew).
            #
            # `interface_skew_ok` IS None FOR ONE CASE AND ONE ONLY: checkMesh REFUSED this region
            # and the skewness check is not what it refused on. That absence is the point: `true`
            # next to `checkmesh_verdict: failed` read as "the interface is fine, so the refusal is
            # somebody else's", about a region this gate had formed no verdict on.
            #
            # THE REFUSAL THAT CASE IS, MEASURED, IS A HIGH ASPECT RATIO AND NOT NON-ORTHOGONALITY.
            # This comment used to name non-orthogonality alone, which cannot happen as stated:
            # checkMesh's `>70 degrees` branch prints a one-star WARNING and still says `Mesh OK.`
            # (/home/rehaan/cust/nonortho, a block sheared to 80 degrees: `Max: 80.0000000003` and
            # `*Number of severely non-orthogonal (> 70 degrees) faces: 896.`, then `Mesh OK.` on
            # both regions), so only the `>90` branch fails and a mesh in that state is
            # geometrically invalid anyway. The clean one-check refusal with skewness at 1e-15 is
            # the high-aspect-ratio substitute in `runner._write_interface_skew`.
            #
            # AND A REGION THAT PASSED PUBLISHES `true`, not `null`. The gate judges a clean
            # interface too - no skew faces is a verdict, not a silence - so nulling every region
            # with no `***Max skewness` line took the key off the delivered plate, which passed.
            # `mesh_ok` and `checkmesh_verdict` above are the verdict keys; this is not one.
            "interface_skew_ok": r.get("interface_skew_ok"),
            "interface_skew_why": r.get("interface_skew_why") or "",
            "skew_split": dict(r.get("skew_split") or {}),
            "patches": dict(r.get("patches") or {}),
            "wall_patch": r.get("wall_patch") or "",
            "wall_faces": r.get("wall_faces"),
            # THE THREE THIS ROUTE EXISTS FOR, per region, because only the fluid has them
            "cell_m": cell.get("cell_m"),
            "cell_why": cell.get("why") or "",
            # WHICH RULER READ IT, because the two answer on different preconditions and a
            # reader comparing two deliveries has to be able to tell them apart. "modal_area"
            # is `measure.cell_from_patch_areas`, exact on a lattice; "rung_median" is
            # `measure.cell_from_face_rungs`, which is what a snapped wall needs; "" is both
            # refusing, and then `cell_m` is null and `cell_why` carries both reasons.
            "cell_instrument": cell.get("instrument") or "",
            "cell_lattice_why": cell.get("lattice_why") or "",
            "cells_across": across.get("across"),
            "width_median_m": across.get("median_m"),
            "width_cv": across.get("cv"),
            # THE POPULATIONS AND THE MEASUREMENT'S OWN REFUSALS, which stopped here.
            # `gates.gate_across` has a quantisation arm that was deliberately made to FAIL on a
            # missing `modes` key, and an `all_gaps_off` arm that refuses a mesh whose every gap
            # is wrong rather than letting it escape to N/A. Neither could ever see its input.
            "width_modes": across.get("modes"),
            "width_all_gaps_off": bool(across.get("all_gaps_off")),
            "width_why": across.get("why") or "",
            # EVERY KEY HERE IS ONE `measure.wall_position_error` ACTUALLY RETURNS. It
            # named "mean_m" and "p50_m", which that function has never published - the only
            # `mean_m` it writes is inside each `per_axis` sub-dict - so the block reached
            # `gates.gate_position` with `area_weighted_mean_m` absent and the gate refused at
            # `_unreadable` before comparing any bar. A flawless 0.0004 um area-weighted wall
            # was thrown away at this line, which is the one boundary no test crossed.
            # `area_share_over` has to come through too: the tail arm is the only one that can
            # refuse a coarse axis whose lattice missed a plane the part has.
            # THE ANGLE, beside the distance, because one gate judges both and a reader
            # comparing two shares needs the box and the tolerance they were measured in.
            "offaxis": dict(r.get("offaxis") or {}),
            "wall_position": {k: pos.get(k) for k in
                              ("faces", "area_weighted_mean_m", "median_m", "p95_m", "p99_m",
                               "max_m", "area_share", "area_share_over", "per_axis",
                               "why")} if pos else {},
        })
    q: dict = {
        "regions": rows,
        "fatal": fatal,
        "mesh_ok": bool(report.get("mesh_ok")),
        "checkmesh_regions_judged": cm_judged,
        "checkmesh_regions_failed": cm_failed,
        "empty_patches": _empty_patches(report),
        # THE CHAIN'S OWN RECORD, carried so the gates read one source
        "stage_exits": dict(report.get("exits") or {}),
        # THE ROWS `gates.gate_stage_exits` ACTUALLY READS: (stage name, argv[0], returncode). The
        # map above is for a human reading the manifest; the gate needs argv[0], because that is
        # how it tells a checkMesh (reported, not gated) from a stage that built the mesh.
        "stage_rows": [[str(s.get("name")), str((s.get("argv") or [""])[0]), int(s.get("rc", -1))]
                       for s in (report.get("stages") or []) if isinstance(s, dict)],
        "snap": dict(report.get("snap") or {}),
        "split": dict(report.get("split") or {}),
        "zones": dict(report.get("zones") or {}),
        "layers": dict(report.get("layers") or {}),
        "conformal": dict(report.get("conformal") or {}),
        "coupled": dict(report.get("coupled") or {}),
        "regions_found": list(report.get("regions_found") or []),
        "regions_expected": list(report.get("regions_expected") or []),
        "plan": dict((report.get("plan") or {}).get("facts") or {}),
        "geometry": dict(report.get("geometry") or {}),
    }
    fluid = next((r for r in rows if r["type"] == "fluid"), None)
    if fluid:
        # THE HEADLINE NUMBERS, hoisted so a consumer that reads only the top of the quality dict
        # still sees what this route delivered. The per-region rows above stay authoritative.
        q["cells_across"] = fluid.get("cells_across")
        # `area_weighted_mean_m`, not `mean_m`: area weighting is the whole point, since a
        # million tiny faces on one feature would otherwise outvote the channel wall. This read
        # the phantom key, so `criteria.py`'s non-gating `wall_position_mean_m` published None on
        # every run and the number this route exists for never reached a manifest.
        q["wall_position_mean_m"] = (fluid.get("wall_position")
                                     or {}).get("area_weighted_mean_m")
        q["wall_position_p99_m"] = (fluid.get("wall_position") or {}).get("p99_m")
        q["channel_width_cv"] = fluid.get("width_cv")
    cells = [r["cells"] for r in rows if isinstance(r.get("cells"), int)]
    # THE DELIVERED TOTAL UNDER THE NAME EVERY CONSUMER READS. `engines/manifest` line 417 writes
    # the manifest's top-level `cell_count` from `quality["cells"]`, and
    # `render/mesh_facts._INT_METRICS` names `cells` too - so published as `cell_count` alone this
    # number reached NOTHING: the manifest said 0 cells and the panel said none. `cell_count`
    # inside quality has no reader anywhere in src/, and is kept only so a manifest already
    # written still parses. NOT to be confused with `plan.facts["cells"]`, which travels under
    # `quality["plan"]` and is the estimate, not the delivery.
    q["cells"] = q["cell_count"] = sum(cells) if cells else None
    return q


def _block(ws: Path, report: dict) -> tuple[tuple, tuple]:
    """The domain the mesh was built in, off the plan the run was given."""
    dom = ((report.get("plan") or {}).get("domain") or {})
    lo, hi = dom.get("lo"), dom.get("hi")
    if lo and hi:
        return tuple(float(v) for v in lo), tuple(float(v) for v in hi)
    raise ValueError("the report carries no domain box, so the manifest has no bounds to publish")


def _said(q: dict) -> str:
    """What the builder is told, in the numbers this route is judged on."""
    bits = [f"{len(q['regions'])} region(s): "
            + ", ".join(f"{r['name']} {r['cells']:,}" if isinstance(r.get("cells"), int)
                        else f"{r['name']} (cells not measured)" for r in q["regions"])]
    if q.get("cells_across") is not None:
        bits.append(f"{q['cells_across']:.2f} cells across the channel")
    p99 = q.get("wall_position_p99_m")
    if p99 is not None:
        bits.append(f"wall p99 {float(p99) * 1e6:.4f} um from the CAD")
    conf = q.get("conformal") or {}
    if conf.get("conformal") is not None:
        bits.append("interface conformal" if conf.get("conformal") else "interface NOT conformal")
    if q.get("fatal"):
        bits.append("checkMesh refused: " + "; ".join(q["fatal"][:2]))
    return "[BODYFIT] " + " | ".join(bits)


def finalize(workspace_dir, intake_patches: list, engine: str, domain: str = "",
             internal_flow: bool = False, engine_params: dict | None = None,
             flow_topology: str = "") -> dict:
    """The manifest for a delivered body-fitted case, or a failure the executor can read.

    The seven positional arguments and the `success` key are the executor's contract, not this
    engine's.

    SUCCESS IS "A MESH CAME OUT", NOT "THE MESH IS GOOD". `pipeline/executor.py` wraps the declared
    gates in `if executor_success:`, so returning `mesh_ok` here would answer the gates' question
    before it was asked - and on the cut-cell engine that is exactly what happened: a 99M-cell mesh
    whose coolant came out in 367 pieces set mesh_ok False and NOT ONE of its eight gates ran. They
    did not fail; they never executed. Every conjunct of mesh_ok has its own gate in
    `engines/bodyfit/gate_chain.py`, so this loses nothing.
    """
    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT
    from meshpipeline.engines.bodyfit.runner import REPORT_NAME, read_report
    from meshpipeline.engines.manifest import write_manifest

    ws = Path(workspace_dir)
    report = read_report(ws)
    if not report:
        return {"success": False, "stdout": "", "stderr": "",
                "output": f"[BODYFIT] no readable {REPORT_NAME} - the mesher did not finish"}
    if report.get("failed_stage"):
        return {"success": False, "stdout": "", "stderr": "",
                "output": f"[BODYFIT] the chain stopped at {report['failed_stage']} "
                          f"(exit {report.get('exits', {}).get(report['failed_stage'])})"}
    if not report.get("regions"):
        return {"success": False, "stdout": "", "stderr": "",
                "output": "[BODYFIT] the report carries no region measurements - checkMesh never "
                          "read this mesh, and it cannot be delivered unchecked"}

    q = quality_of(ws, report)
    patch_types = delivered_boundary_types(ws, intake_patches)
    # THE REVIEW SURFACE'S OWN GROUPS, AND WITHOUT THEM NOTHING COULD BE SHOWN AT ALL.
    # `manifest.renderable_entities` returns the names whose tag list is NON-EMPTY - "a name with
    # an empty one is a boundary the mesh HAS that this engine's review surface does not carry" -
    # and this call passed `{n: [] for n in patch_types}`, every list empty. So the manifest said
    # the mesh had thirteen boundaries and that none of them could be drawn, the patch obligation
    # had nothing to discharge against, and discovery came up empty. The groups are one per REGION
    # (`review_surface.build_region_msh` writes one physical group per region, not per patch),
    # which is the same shape the cut-cell route publishes and the reason the comment in
    # `renderable_entities` singles the region engines out: they have checkMesh's per-region rows
    # as an independent count to compare against.
    entities = {str(k): list(v) for k, v in
                ((report.get("review") or {}).get("groups") or {}).items()}
    lo, hi = _block(ws, report)
    write_manifest(
        ws,
        patch_types=patch_types,
        patch_entities={**{n: [] for n in patch_types}, **entities},
        bbox=(lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]),
        quality=q,
        domain=domain or "conjugate heat transfer with body-fitted channel walls",
        body_bbox=(tuple(lo), tuple(hi)),
        mesh_bounds=(lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]),
        # THE COOLANT'S CELLS, never the merged block: that export is the one thing a review of
        # this route has to tell a real split apart from. Absent when the cut was taken on the
        # mesher instead, which at production size it is.
        volume_path=(report.get("review") or {}).get("volume") or None,
        mesh_units=COMPLETED_MESH_UNIT.value,
        mesh_mode="bodyfit",
        flow_topology=flow_topology,
        engine_params={**(engine_params or {}),
                       "_regions": [{"name": r["name"], "type": r["type"]} for r in q["regions"]]},
        inspection_regions=(report.get("review") or {}).get("cuts") or None,
    )
    return {"success": True, "stdout": "", "stderr": "", "output": _said(q)}


__all__ = ["BOUNDARY_UNREADABLE", "delivered_boundary_types", "finalize", "quality_of",
           "region_patch_types", "unreadable_boundaries"]
