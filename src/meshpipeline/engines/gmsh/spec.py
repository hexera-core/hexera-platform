# Responsibility: Declare what Gmsh is: its capabilities, input contract, deliverable, gates and review requirements.
# Boundaries: the single declaration the pipeline reads for this engine.
# Collaborates with: engines/base.py for the shape, and the modules in this package that fill each hook in.
from __future__ import annotations

import meshpipeline.settings.runtime as rtcfg
from meshpipeline.contracts.review_evidence import (
    TargetKind,
)
from meshpipeline.engines.base import (
    Deliverable,
    DeliveredMesh,
    DownstreamTarget,
    EngineSpec,
    FlowSupport,
    InputContract,
    MeshCapability,
    ParamSpec,
    RunPolicy,
    TurfRow,
)
from meshpipeline.engines.base import (
    DeliverableMember as M,
)
from meshpipeline.engines.base import (
    ValidationAxis as _VA,
)
from meshpipeline.engines.base import (
    ValidationCoverage as _VC,
)
from meshpipeline.engines.gmsh._shared import _INSPECTION_TARGETS, _RENDER_ARTIFACTS
from meshpipeline.engines.gmsh.builder_guidance import BRIEFING


def _prompt() -> str:
    from meshpipeline.engines.gmsh.pack import GMSH_SYSTEM
    return GMSH_SYSTEM


def _tools() -> set[str]:
    from meshpipeline.engines.gmsh.pack import GMSH_TOOL_NAMES
    return GMSH_TOOL_NAMES


def _recommend():
    from meshpipeline.engines.gmsh.authoring import recommend
    return recommend


def _run_driver():
    from meshpipeline.engines.fea_driver import driver_for
    return driver_for


def _gates() -> tuple:
    from meshpipeline.engines.gmsh.gates import GMSH_GATES
    return GMSH_GATES


def _review_renderer():
    from meshpipeline.engines.gmsh.review_renderer import RENDERER
    return RENDERER


# ACTIVE: the gmsh review is hybrid. The composed axes require the iso opening view plus a
# named-group inspection (criteria.REVIEW_AXES), and _target_obligations below holds the
# reviewer to inspecting every declared physical group. Everything required here is served by
# the gmsh render session (open screenshot + toggle_patch group isolation) - and NOTHING more
# may be required: the session exposes no REGION/slice targets, so no axis, obligation or
# manifest promise on this engine may demand interior-slice evidence
# (tests/unit/engines/test_gmsh_review_evidence_contract.py pins this satisfiability).


def _target_obligations(manifest, engine_params, purpose):
    from meshpipeline.contracts.evidence_ledger import TargetObligation
    m = manifest or {}
    declared = m.get("physical_groups") or m.get("patch_types") or m.get("patches") or {}
    n = len(declared) if isinstance(declared, (dict, list, tuple)) else 0
    if n > 0:
        return (TargetObligation(kind=TargetKind.GROUP, min_count=n,
                                 provenance=f"{n} declared physical group(s)"),)
    return ()


def _place_index(resp, mesh, workspace, **kw) -> None:
    """CHAT-llm13: the delivered mesh place by place on the viewer response (engines/place_index). NEVER a reason to
    lose the view or the delivery: anything that goes wrong - the module itself included - leaves the response as it
    was, and the chat then says it holds only the whole-mesh numbers (application/mesh_lookup.NO_INDEX)."""
    try:
        from meshpipeline.engines import place_index
        place_index.attach(resp, mesh, workspace, **kw)
    except Exception as exc:  # noqa: BLE001 - the index is the chat's, never the delivery's
        import logging
        logging.getLogger(__name__).warning("place index not attached: %s", type(exc).__name__)


def _link_rows(resp: dict, mesh) -> None:
    """RESULT-4: each row of the result's check that a heatmap measure reads at the same limit names it, and a
    model's solid-element rows carry where their elements past the limit are (engines/solid_shape.places, measured on
    the mesh's own hexahedra, wedges, pyramids and tetrahedra) - so the result screen can take the user to them. Never
    a reason to lose the view."""
    try:
        import time
        from types import SimpleNamespace

        import numpy as np

        from meshpipeline.render.quality_spread import WORST_CAP, link_rows
        rows = (((resp.get("fea") or {}).get("check") or {}).get("rows")) or []
        if not rows:
            return
        metrics = (resp.get("quality_fields") or {}).get("metrics") or {}
        places = None
        cells = [np.asarray(c) for c in ((mesh or {}).get("cells") or ()) if len(c)]
        if cells and any(str((r or {}).get("key") or "").startswith("solid_") for r in rows):
            from meshpipeline.engines.solid_shape import places as solid_places
            kinds = {8: "CHEXA", 6: "CPENTA", 5: "CPYRAM", 4: "CTETRA"}
            t0 = time.monotonic()
            places = solid_places(SimpleNamespace(nodes=np.asarray(mesh["points"], float), blocks=[
                SimpleNamespace(kind=kinds[c.shape[1]], conn=c + 1) for c in cells if c.shape[1] in kinds]),
                cap=WORST_CAP)
            import logging
            logging.getLogger(__name__).info("solid element places: %.2fs (RESULT-4)", time.monotonic() - t0)
        # an analysis model's view measured its solid elements itself (engines/fea_view_quality.model_fields): the
        # places of the rows no measure reads come with it, in the view's lengths
        places = places or (resp.get("quality_fields") or {}).get("row_places")
        link_rows(rows, metrics, places, (resp.get("quality_fields") or {}).get("asks"))
    except Exception as exc:  # noqa: BLE001 - a link is a convenience; the view stands without it
        import logging
        logging.getLogger(__name__).warning("result rows not linked: %s", type(exc).__name__)


def _viewer_surface():
    from meshpipeline.engines.gmsh.viewer_surface import read_msh, surface_patches_of
    from meshpipeline.render.viewer_pack import stl_response
    from meshpipeline.render.volume_quality import attach_volume_quality

    def _hook(workspace, *, roles, units, skip_names=()):
        from pathlib import Path

        from meshpipeline.engines.fea_engineer import is_engineer_workspace
        if (Path(workspace) / "fea_plan.json").exists() or is_engineer_workspace(workspace):
            # AN FEA MESH (FEA build step 5): every CAD face its own clickable part, Face_k as the
            # deck names it, and the FEA result block. Its heatmap is the FEA's own measures (the
            # verdict's figures and limits, engines/fea_view_quality) - never a flow mesh's
            from meshpipeline.engines.fea_results import results, viewer_face_names
            from meshpipeline.engines.fea_view_quality import attach as attach_fea_quality
            from meshpipeline.engines.shell_delivery import is_shell_workspace
            from meshpipeline.render.viewer_pack import polygon_response
            mesh = None
            try:
                mesh = read_msh(workspace, by_face=True, face_names=viewer_face_names(workspace))
                # A DELIVERED SHELL IS QUADS: drawn as its real elements, so "Solid + edges" shows the
                # quads it is - a triangle soup drew every quad with its diagonal, a triangle mesh to an
                # engineer. A solid's surface is triangles and is served exactly as before.
                shell = is_shell_workspace(workspace)
                from meshpipeline.engines.gmsh.viewer_surface import thinned_for_view
                shown = mesh if shell else thinned_for_view(mesh)
                resp = (polygon_response(mesh, roles, units, skip_names) if shell
                        else stl_response(surface_patches_of(shown), roles, units, skip_names))
                kept: dict = {}
                if shown is mesh:
                    attach_fea_quality(resp, mesh, workspace, shell=shell, keep=kept)
                    # CHAT-llm13: the mesh place by place, for the chat - built here, where the mesh is (a shell or
                    # bricks by smooth region, engines/place_index_polys: stage 3)
                    _place_index(resp, mesh, workspace, units=units)
                else:
                    # RUN-7's view cap on a mesh read whole: the heatmap measured on the full surface, carried onto
                    # the thinned one (every drawn triangle the worst near it), as a bucket mesh's stand-in is
                    from meshpipeline.engines.fea_view_quality import remap
                    full = {"patches": [{"name": str(n)} for n, _p in mesh.get("patches") or []]}
                    attach_fea_quality(full, mesh, workspace, shell=False, keep=kept)
                    if resp is not None and full.get("quality_fields"):
                        resp["quality_fields"] = remap(full["quality_fields"], mesh, shown)
                    # CHAT-llm13: indexed on the full mesh (the view is thinned, the numbers are not)
                    _place_index(resp, mesh, workspace, units=units, quality_fields=full.get("quality_fields"))
                    if resp is not None:
                        resp["downsampled"] = dict(shown.get("downsampled") or {})
                # THE INSIDE FOR SECTION (Areen, 15 Dec): a solid's tetrahedra packed beside the payload, so the view's
                # cut shows whole elements; the payload says it is there (engines/fea_section)
                if resp is not None and not shell and mesh and mesh.get("tets"):
                    from meshpipeline.engines import fea_section
                    if fea_section.write(workspace, mesh, kept.get("values")):
                        resp["section"] = {"volume": True, "tets": int(sum(len(b) for b in mesh["tets"]))}
            except Exception as exc:  # noqa: BLE001 - a valid FEA mesh is delivered without its view
                import logging

                from meshpipeline.engines.fea_results import FEA_VIEW_MISSING
                logging.getLogger(__name__).warning("FEA view not built: %s", exc)
                resp = {"kind": "stl", "mesh_units": units, "patches": [], "view_note": FEA_VIEW_MISSING}
            if resp:
                fea = results(workspace)
                if fea:
                    resp["fea"] = {**fea, "view_note": resp["view_note"]} if resp.get("view_note") else fea
                    _link_rows(resp, mesh)
            return resp
        # named boundary groups from mesh.msh → the shared kind=stl payload, coloured by the
        # quality of the cells behind each face - the same measurement an OpenFOAM mesh gets
        mesh = read_msh(workspace)
        resp = stl_response(surface_patches_of(mesh), roles, units, skip_names)
        if resp and mesh:
            attach_volume_quality(resp, mesh["points"], mesh["cells"], mesh["patches"])
        return resp
    return _hook


def _review_rubric():
    from meshpipeline.engines.gmsh.criteria import REVIEW_AXES
    return REVIEW_AXES


def _criteria():
    from meshpipeline.engines.gmsh.criteria import CRITERIA_ROWS
    return CRITERIA_ROWS



# WHERE Gmsh IS AT HOME (engines/home_turf.py reads these; thresholds from the HOME-TURF lab
# sweep, 2026-10-05). A Delaunay/frontal tetrahedral mesher of a CLOSED volume, conformal to the
# CAD faces, with no prism layers on this path: structural solids, prepared fluid domains for
# internal flow, and simple bodies in low-Re external flow. High-Re external aerodynamics needs
# near-wall prism layers it does not make, and very large scale ratios cost it time on one thread.
HOME_TURF = (
    TurfRow("flow", "==", "structural", "home",
            "Its native job: second-order tetrahedra of a solid, with named groups for the loads "
            "and supports."),
    TurfRow("input_kind", "==", "fluid-domain", "home",
            "A prepared fluid volume is meshed exactly as it is, conformal to its CAD faces.",
            flow="internal"),
    TurfRow("layers_requested", "is", True, "outside",
            "It makes tetrahedra without near-wall prism layers, and external flow at speed needs "
            "them; use a hex-dominant engine with layers.", flow="external"),
    TurfRow("layers_requested", "is", True, "weak",
            "It makes tetrahedra without near-wall prism layers: fine for laminar or low-Reynolds "
            "flow, not for a wall-function or y+ 1 layer stack.", flow="internal"),
    TurfRow("cells_across_at_budget", "<", 24.0, "weak",
            "The passages are narrow for the part's size: tetrahedra need about twice the cells of "
            "hexahedra for the same resolution, and one-thread meshing may run out of time (a tube "
            "bank, a pump volute with its suction pipe and two aortas did, at 7-24 here).",
            flow="internal"),
    TurfRow("thin_wall_fraction", ">", 0.3, "weak",
            "Much of the body is thin sheet or blade: tetrahedra pinned across its sharp edges come "
            "out as flat slivers (rotors, propellers, high-lift wings).", flow="external"),
    TurfRow("sharp_edges", ">", 6.0, "weak",
            "Many sharp edges: tetrahedra pinned between two faces at a sharp edge come out as flat "
            "slivers (blade-row passages at 6.5-9.7: worst face 86-88 degrees; rotors, high-lift "
            "aircraft)."),
)


SPEC = EngineSpec(

        name="gmsh",
        # an FEA rework remeshes an area of the solid mesh already built (engineer/routes/gmsh_fea)
        reworks_kept_base_for=("fea",),
        validation_notes=(
            "solid-body→solid-volume (structural): full-pipeline e2e on the real elbow90 STEP "
            "(13,985 order-2 tets delivered, 2026-07-10). Fluid domain→fluid-volume (CFD on a "
            "prepared fluid domain): full-pipeline e2e 2026-07-11 - elbow90 supplied AS the "
            "fluid domain, delivered with contract-exact inlet/outlet/wall groups. "
            "planar-domain→surface-mesh (2D plane FEA): full-pipeline e2e on the "
            "committed plate-with-hole fixture (see docs/engines/overview.md + engines/validation_evidence.json)."),
        descriptor=(
            "Closed-volume tetrahedralization. Gmsh: the canonical open-source "
            "volume mesher (the mesher inside FreeCAD FEM; .msh is the interchange "
            "for Elmer/SU2/dolfinx). Meshes a closed CAD volume into quality "
            "second-order tetrahedra; artifact = re-runnable gmsh_spec.json. The "
            "meshed volume depends on the workflow: for STRUCTURAL it is the solid "
            "body; for CFD it must be an already-prepared closed fluid domain - this "
            "system does not generate the surrounding fluid domain from a bare body, "
            "so a CFD run requires a Fluid domain geometry as input. Exports Abaqus "
            ".inp NATIVELY (drives Abaqus and CalculiX) plus Nastran .bdf and .unv. "
            "Also the 2D FE engine: a planar face/sheet body meshes into plane-"
            "stress/strain triangles (CPS elements), boundary conditions on its "
            "edges. Needs a valid closed volume (3D) or flat face (2D); not a hex "
            "mesher."
        ),
        _load_prompt=_prompt,
        _load_tools=_tools,
        _load_recommend=_recommend,
        export_formats=("abaqus_inp", "nastran_bdf", "gmsh_msh", "unv"),
        intake_guidance=(
            "A structural (FEA) part follows THE FEA PATH: only the analysis type is "
            "asked; the element order is quadratic (element_order 2) and every face "
            "is a named group, so never ask the order, a size factor or supports and "
            "loads. For a fluid domain the user prepared, ask roughly how fine (a size "
            "factor of the domain's diagonal)."
        ),
        intake_advisories=(
            "Delaunay tetrahedral meshing can leave sliver elements (thin, poorly-shaped "
            "tets) at sharp corners and in high-aspect or very thin regions; the optimizer "
            "removes most but does not guarantee every element meets the quality target, so "
            "such geometry may need local sizing.",
            "A dirty or non-watertight CAD import (gaps, slivers, tiny faces) can make the "
            "volume fail to mesh cleanly - a repair pass on the geometry may be needed "
            "first.",
        ),
        intake_params=(
            ParamSpec(
                key="element_order", values=("1", "2"), default="2",
                ask="First-order (linear) or second-order (quadratic) "
                    "tetrahedra? Second-order is the stress-accuracy default; "
                    "first-order gives smaller, faster decks.",
            ),
        ),
        # gmsh meshes ANY closed CAD volume → it serves structural (mesh the solid
        # body) AND CFD (mesh a supplied fluid domain). Two capabilities, not a
        # domain lock.
        capabilities=(
            MeshCapability("solid-body", "solid-volume"),   # topologies N/A: a solid mesh
            # the user PREPARED the closed fluid domain; gmsh meshes whatever it is,
            # so it serves either flow topology.
            MeshCapability("fluid-domain", "fluid-volume",
                           topologies=("internal", "external")),
            # A BODY in EXTERNAL flow: the driver builds the fluid itself - a far-field box minus
            # the body (an OpenCASCADE cut of the CAD solid, or two surface loops around a
            # triangulated body), sized in the unit the domain-extent gate judges
            # (engines/far_field.py). Before this every external case was refused for gmsh.
            MeshCapability("body-surface", "fluid-volume", topologies=("external",),
                           dimensionalities=("3D",)),
            # 2D plane-stress/strain FEA: a FLAT face/sheet body meshed into
            # triangles (CPS3/CPS6 in the .inp) with boundary groups on curves.
            MeshCapability("planar-domain", "surface-mesh"),
        ),
        # WHAT FILE IT TAKES, per flow. A CAD B-rep is staged as geometry.step and gmsh meshes the
        # volume it bounds, for every flow. A surface upload has no B-rep: for EXTERNAL flow the
        # driver classifies its triangles into faces and cuts the body out of a far-field box
        # (engines/gmsh/surface_volume.py); for INTERNAL flow it is taken through the staged fluid
        # boundary, declared once below as input_contract.internal_from_surface. Structural FEA takes
        # a CLOSED triangle file too (18 Dec, the live grid's bracket as STL/OBJ/GLB/3DM): the run
        # closes it and builds its solid (cad/triangle_solid), and the engineer meshes the volume its
        # triangles bound, its faces split where the surface folds.
        accepts=(FlowSupport("structural", ("cad", "surface")),
                 FlowSupport("external", ("cad", "surface")),
                 FlowSupport("internal", ("cad",))),
        # a tetrahedral mesher of a prepared volume: last on the flow ladders
        ladder_rank=40,
        home_turf=HOME_TURF,
        input_contract=InputContract(
            # internal flow from an STL/OBJ/PLY upload: cad/internal_surface closes it at the
            # confirmed openings (snappy/cfMesh/gmsh/vmtk internal paths read that record)
            internal_from_surface=True,
            dimensionalities=("2D", "3D"),
            input_kind="solid",
            min_thickness_ratio=0.0,
            rationale="3D: a valid closed CAD solid → second-order tetrahedra. "
                      "2D: a FLAT (planar) face/sheet body → plane-stress/strain "
                      "triangles with boundary groups on the curves. Element sizing "
                      "adapts to thin solids, so no hard thin-feature floor is set.",
        ),
        # PROVEN: the STEP is imported into gmsh's own kernel and each volume's boundary is
        # named as its own physical surface group; both groups survive 3D mesh generation
        # (cht_concentric_pipe.step -> 2 volumes -> wall_1, wall_2). The B-rep is staged, so
        # CAD topology reaches the groups rather than a flattened surface.
        supports_multiple_wall_patches=True,
        validation_coverage=(
            _VC(_VA.INTEGRITY, "gmsh element validity - no inverted / degenerate tets (fatal in check_mesh)",
                "an inverted or zero-volume element is universally invalid for FE assembly"),
            _VC(_VA.QUALITY, "min SICN floor + low-SICN fraction",
                "SICN (scaled signed Jacobian) is the standard element-quality metric for 2nd-order tets; the sicn_floor gate blocks poorly-conditioned elements"),
            _VC(_VA.SOLVABILITY, "positive-Jacobian element-validity guarantee (FE stiffness assembly)",
                "FEA solvability reduces to element validity: a valid positive-Jacobian tet mesh assembles a well-posed stiffness matrix. FE assembly is robust where the FV pressure operator is fragile, so no separate linear solve is run - the SICN>0 guarantee IS this engine's solvability check"),
            _VC(_VA.CONFORMANCE, "named-group region contract + case-level far-field extent",
                "the deck must expose the contracted named groups (structural: fixed/load/contact/free; a supplied fluid domain: wall/farfield); the far-field domain-extent check is CASE-level - it runs only when the case declares far-field extents AND the manifest records a domain box, so a solid-body mesh (which records none) simply no-ops. Applicability is decided by the case/artifact, never by the engine name.", ),
        ),
        review_rationale=(
            "metrics + group views: element quality is INTERIOR and numeric (SICN / "
            "low-SICN fraction) and is judged directly from the measured report - there "
            "are no interior slice views on this engine, so do not look for them. The "
            "render lane answers the one question numbers cannot: whether each named "
            "physical group landed on the intended geometry, checked from the overview "
            "and by isolating groups (toggle_patch)."
        ),
        _load_gates=_gates,
        # FEA BUILD STEP 4: a 3D structural solid is meshed by the deterministic FEA driver from a
        # computed plan (engines/fea_*.py); every other gmsh run keeps the builder loop
        _load_run_driver=_run_driver,
        _load_viewer_surface=_viewer_surface,
        _load_review_renderer=_review_renderer,
        render_artifacts=_RENDER_ARTIFACTS,
        inspection_targets=_INSPECTION_TARGETS,
        _load_target_obligations=lambda: _target_obligations,
        _load_review_rubric=_review_rubric,
        _load_criteria=_criteria,
        briefing=BRIEFING,
        deliverable=Deliverable(
            marker="mesh.inp",
            bundle="gmsh_case.tar.gz", prefix="gmsh_case",
            # the whole case: the .inp deck and every solver file written beside it (an FEA mesh's
            # Nastran .bdf and Ansys .cdb; a .unv only when a flow export asked for one)
            label="Everything: .inp deck + solver files",
            members=(
                M("mesh.inp"),
                M("gmsh_spec.json"),
                # the FEA plan the deck was meshed from (engines/fea_*.py), when there is one
                M("fea_plan.json", required=False),
                # the CAD the deck was built from, and the alternate decks: gmsh writes these
                # only when the corresponding export is requested, so they are conditional.
                M("geometry.step", required=False),
                # ...or, for a triangle-surface upload, the closed fluid boundary it was filled from
                M("fluid_boundary.stl", required=False),
                M("mesh.bdf", required=False),
                # an FEA mesh's Ansys MAPDL archive (engines/fea_writers.py; the .bdf above is its
                # Nastran file on that path)
                M("mesh.cdb", required=False),
                # SHSTAGE-6/7: a part the user asked to mesh as a shell - its shell files and how they were made
                # (engines/shell_run); written only on that path, where the shell is the delivered mesh (mesh.inp is
                # then its shell.inp and mesh.msh its plates: engines/shell_delivery)
                M("shell.bdf", required=False),
                M("shell.inp", required=False),
                M("shell_abaqus.inp", required=False),
                M("shell.cdb", required=False),
                M("shell_run.json", required=False),
                # NOTE-spec4: the analysis model's decks (engines/model_route); written only on that path
                M("model_sol103_modal.bdf", required=False),
                M("model_sol101_static.bdf", required=False),
                M("model_modal.inp", required=False),
                M("model_static.inp", required=False),
                M("model_abaqus_modal.inp", required=False),
                M("model_abaqus_static.inp", required=False),
                M("model_spec_outcome.json", required=False),
                # MIXED-5: a part Auto settled as shell + solid (engines/mixed_run); written only on that path
                M("mixed.bdf", required=False),
                M("mixed.inp", required=False),
                M("mixed_abaqus.inp", required=False),
                M("mixed.cdb", required=False),
                M("mixed_run.json", required=False),
                M("mesh.unv", required=False),
            ),
        ),
        downstream=DownstreamTarget(
            # a tet mesh feeds structural, CFD AND multiphysics solvers alike -
            # capability, not a domain claim (its .inp/.msh/.bdf/.unv exports)
            solvers=("CalculiX", "Abaqus", "Nastran", "SU2", "Elmer", "FEniCS/dolfinx"),
        ),
        # a conformal tetrahedral deck; no prism-layer inflation on this path
        # ELEMENTS, not cells: what gmsh hands over is an FEA deck (mesh.inp/.bdf/.cdb), and the
        # solvers and the engineers who read it count elements. Every other engine here delivers a
        # polyMesh or a VTK volume mesh, which count cells.
        delivered_mesh=DeliveredMesh(cells="tetrahedral", walls="body-fitted", prism_layers=False,
                                     counted_as="elements"),
        run_policy=RunPolicy(
            required_files=("gmsh_spec.json",),
            # AN ESTIMATE of a long CFD run now (the fallback ladder's "does another engine still
            # fit"): at industry density the passage field (driver.PASSAGE_CELLS_ACROSS) fills a
            # volute in 7-8 min of single-threaded gmsh (volute_scroll_007: 2.57M tets in 442 s).
            # The run itself is WATCHED (watched=True, contracts/native_time): stopped only after
            # the stall window with no sign of life, or at the machine's wall - it was a fixed
            # 25 minutes. (An FEA mesh is the FEA driver's, watched the same way, PLAN-fea-13.)
            run_timeout=lambda: min(1500, rtcfg.OPENFOAM_COMMAND_TIMEOUT),
            watched=True,
            timeout_hint=("The passage field holds ~13 cells across every passage; a fill that "
                          "makes no progress for the stall window is stuck, not slow: raise "
                          "size.value only if the brief allows a coarser mesh, otherwise report "
                          "the limit; then run_mesh again."),
            ok_guidance="Valid mesh (no fatal defects) - call submit_mesh.",
            fail_label="gmsh driver failed",
            fail_hint=("Adjust gmsh_spec.json (raise size.value to coarsen; keep "
                       "optimize=true) and run_mesh again."),
            submit_marker="mesh.inp",
            submit_ok_key="deck",
            submit_hint=("No FEA deck built yet. Write gmsh_spec.json, then call run_mesh; "
                         "only submit once it reports mesh_ok."),
        ),
)
