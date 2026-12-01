# Responsibility: Resolve and prepare the directories a builder attempt works in.
# Boundaries: layout only; it decides nothing about content.
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import meshpipeline.settings.runtime as rtcfg
from meshpipeline.pipeline.enums import Dimensionality

logger = logging.getLogger(__name__)


def write_leak_closing(workspace: Path, leak_closing: dict | None) -> None:
    """THE LEAK SIZE THE USER CONFIRMED (INS-8), beside the run's surface: every route's internal
    staging reads it there (engines/workspace_facts.read_leak_closing) and closes the leaks up to
    it for the mesh - never in the customer's file. None or 0 removes a carried-forward one."""
    from meshpipeline.engines.workspace_facts import LEAK_CLOSING_FILE
    rec = leak_closing if isinstance(leak_closing, dict) else {}
    try:
        size = float(rec.get("close_up_to_m") or 0.0)
    except (TypeError, ValueError):
        size = 0.0
    path = Path(workspace) / LEAK_CLOSING_FILE
    if size > 0:
        path.write_text(json.dumps(rec), encoding="utf-8")
    elif path.exists():
        path.unlink()


def write_closed_holes(workspace: Path, holes: list | None) -> None:
    """THE HOLES THE USER MARKED NOT AN OPENING (INS-54), beside the run's surface: the inside wrap reads them there
    (engines/workspace_facts.read_closed_holes) and closes the ones that open into the fluid. None or [] removes a
    carried-forward file."""
    from meshpipeline.engines.workspace_facts import CLOSED_HOLES_FILE
    path = Path(workspace) / CLOSED_HOLES_FILE
    rows = [h for h in (holes or []) if isinstance(h, dict) and h.get("near_mm")]
    if rows:
        path.write_text(json.dumps(rows), encoding="utf-8")
    elif path.exists():
        path.unlink()


def _write_workspace_context_files(
    workspace: Path,
    source_path: str,
    request_txt: str = "",
    review_brief_txt: str = "",
    intake_patches: list | None = None,
    dimensionality: str = "",
    engine_params: dict | None = None,
    flow_topology: str = "",
    purpose: str = "",
    far_field: dict | None = None,
    input_kind: str = "",
    user_notes: list | None = None,
    leak_closing: dict | None = None,
) -> tuple[str, str]:
    if not request_txt:
        step_basename = os.path.basename(source_path) if source_path else "input.stl"
        request_txt = (
            f"Geometry: {step_basename}\n"
            f"Objective: Generate a simulation-ready mesh for the uploaded geometry."
        )

    try:
        (workspace / "request.txt").write_text(request_txt, encoding="utf-8")
        if review_brief_txt:
            (workspace / "review_brief.txt").write_text(review_brief_txt, encoding="utf-8")
        if intake_patches:
            _lines: list[str] = [
                "PATCH CONTRACT (USER-CONFIRMED AT INTAKE - ENFORCED BY THE PIPELINE)",
                "",
                "The mesh you produce must declare EXACTLY these patches by name AND",
                "by type. Deviations are detected automatically and bounce the mesh",
                "back to you for a rebuild. Do not invent new patches, do not split",
                "or merge them, do not rename them, do not change their types.",
                "",
                "Patches:",
            ]
            for _p in intake_patches:
                _n = (_p.get("name") or "").strip()
                _t = (_p.get("type") or "").strip()
                if _n and _t:
                    _lines.append(f"  • {_n}  →  type {_t}")
            if dimensionality:
                _lines += [
                    "",
                    f"Dimensionality: {dimensionality}",
                ]
                if dimensionality == Dimensionality.TWO_D:
                    _lines += [
                        "  • True 2D - the front/back faces of the thin spanwise slab MUST",
                        "    be a single physical group whose entry above has type=empty.",
                        "    Do not list them as symmetry. Do not produce two separate front",
                        "    and back patches.",
                    ]
                elif dimensionality == Dimensionality.THREE_D:
                    _lines += [
                        "  • Fully 3D - no spanwise reduction. Do not introduce 'empty' patches.",
                    ]
            (workspace / "patches_contract.txt").write_text("\n".join(_lines), encoding="utf-8")
            # The text contract above keeps only name/type - the DECLARATION (sizes, locations,
            # interchangeability) must survive for workspace-only runners (cfMesh's internal
            # path binds from it), so it travels verbatim as JSON beside the contract.
            (workspace / "port_declaration.json").write_text(
                json.dumps(intake_patches), encoding="utf-8")
        # The user's DECLARED engine params, verbatim (engine-native knobs ONLY). Same class
        # as the patch contract: a user declaration the engine must obey, not something to
        # re-derive.
        if engine_params:
            (workspace / "engine_params.json").write_text(
                json.dumps(engine_params, indent=2), encoding="utf-8")
        # The flow REGIME (internal/external) is a DERIVED FACT of the purpose, not an engine
        # param - it travels on its own neutral file so a workspace-only runner (cfMesh's
        # configure_mesh) reads it without inferring internal-vs-external from patch names,
        # and engine_params.json stays engine-native.
        if flow_topology:
            (workspace / "flow_topology").write_text(flow_topology, encoding="utf-8")
        # Dimensionality is likewise a USER-DECLARED intake fact (2D/3D) - same
        # neutral-file treatment, so a runner (cfMesh's cartesian2DMesh branch) reads the
        # declaration instead of trusting the model to pass it along.
        if dimensionality:
            (workspace / "dimensionality").write_text(str(dimensionality), encoding="utf-8")
        # The user-declared PURPOSE (external_cfd / internal_cfd / structural …). Written
        # as a neutral fact so run_mesh can key the DURATION HISTORY on engine+purpose -
        # a full-aircraft external run and a pipe internal run are not the same population.
        if purpose:
            (workspace / "purpose").write_text(str(purpose), encoding="utf-8")
        # The approved FAR-FIELD request (typed extents, the reference length they are quoted
        # in, the flow axis): what the domain-extent gate will judge the box against. Same
        # neutral-file treatment, so an engine that builds its own box (cfMesh) sizes it in the
        # unit it is judged in instead of re-deriving one.
        # What the user CONFIRMED the file is (a fluid domain, a body, a solid): an engine that
        # builds its own fluid (gmsh's box around a body) must not build one around a file
        # that already IS the fluid.
        if input_kind:
            (workspace / "input_kind").write_text(str(input_kind), encoding="utf-8")
        ff = {k: v for k, v in (far_field or {}).items() if v not in (None, "", {})}
        if ff:
            (workspace / "far_field_request.json").write_text(json.dumps(ff), encoding="utf-8")
        write_leak_closing(workspace, leak_closing)
        # THE USER'S OWN NOTES, word for word (contracts/user_notes, NOTE-2): in EVERY attempt's
        # workspace - model loop or deterministic driver - beside the request they qualify, so no
        # route can build without them in reach.
        from meshpipeline.contracts.user_notes import write_file as _write_notes
        _write_notes(workspace, user_notes or [], consumer="builder_workspace")
    except Exception as exc:
        logger.warning("Builder: failed to write workspace context files - %s", exc)

    return request_txt, review_brief_txt


# The READ side of these files lives in engines.workspace_facts (the neutral layer,
# so engine bundles never import meshpipeline.agents.*); re-exported here for this package's callers.
from meshpipeline.engines.workspace_facts import (  # noqa: F401
    read_dimensionality,
    read_engine_params,
    read_flow_topology,
)


def _setup_workspace(job_id: str, attempt_num: int, engine: str = "",
                     generation: int = 0) -> Path:
    workspace = rtcfg.WORKSPACE_BASE / job_id / f"generation_{int(generation)}" / f"attempt_{attempt_num}"
    workspace.mkdir(parents=True, exist_ok=True)
    from meshpipeline.engines.registry import get_spec
    get_spec(engine).scaffold_workspace(workspace)
    return workspace

