# Responsibility: Declare what the body-fitted route is: its capabilities, input contract, deliverable, gates, ladder place and review requirements.
# Boundaries: the single declaration the pipeline reads for this engine.
# Collaborates with: engines/base.py for the shape, and the modules in this package that fill each hook in.
from __future__ import annotations

import meshpipeline.settings.runtime as rtcfg
from meshpipeline.cad.fluid_passages import MAX_PASSAGES
from meshpipeline.contracts.review_evidence import TargetKind
from meshpipeline.engines.base import (
    Deliverable,
    DeliveredMesh,
    DownstreamTarget,
    EngineSpec,
    FlowSupport,
    InputContract,
    MeshCapability,
    RunPolicy,
    TurfRow,
)
from meshpipeline.engines.base import DeliverableMember as M
from meshpipeline.engines.base import ValidationAxis as _VA
from meshpipeline.engines.base import ValidationCoverage as _VC
from meshpipeline.engines.bodyfit._shared import _INSPECTION_TARGETS, _RENDER_ARTIFACTS
from meshpipeline.engines.bodyfit.builder_guidance import BRIEFING

#: ENG-11: the rule that places this route on the external ladder (its turf rows below)
RULE_LADDER = "ENG-11"


def _prompt() -> str:
    from meshpipeline.engines.bodyfit.pack import BODYFIT_SYSTEM
    return BODYFIT_SYSTEM


def _tools() -> set[str]:
    from meshpipeline.engines.bodyfit.pack import BODYFIT_TOOL_NAMES
    return BODYFIT_TOOL_NAMES


def _gates() -> tuple:
    from meshpipeline.engines.bodyfit.gates import BODYFIT_GATES
    return BODYFIT_GATES


def _build_driver():
    from meshpipeline.engines.bodyfit.driver import drive
    return drive


def _run_driver():
    # EXTERNAL CFD ON A CAD BODY IS THE AI MESH ENGINEER'S (engines/cfd_engineer): it plans the hex core's case from
    # the user's words and sends each build to the mesh machine; any other run keeps the driver above
    from meshpipeline.engines.cfd_engineer import driver_for
    return driver_for


def _review_rubric():
    from meshpipeline.engines.bodyfit.criteria import REVIEW_AXES
    return REVIEW_AXES


def _criteria():
    from meshpipeline.engines.bodyfit.criteria import CRITERIA_ROWS
    return CRITERIA_ROWS


def _workspace_scaffold():
    from meshpipeline.engines.bodyfit.case_scaffold import write_case_skeleton
    return write_case_skeleton


def _review_renderer():
    from meshpipeline.engines.bodyfit.review_renderer import RENDERER
    return RENDERER


def _viewer_surface():
    from meshpipeline.engines.bodyfit.viewer import polymesh_viewer
    return polymesh_viewer


def _target_obligations(manifest, engine_params, purpose):
    from meshpipeline.contracts.evidence_ledger import TargetObligation
    obs = [TargetObligation(kind=TargetKind.PATCH, provenance="every renderable boundary patch")]
    regions = (manifest or {}).get("inspection_regions") or []
    names = [r.get("name") for r in regions if isinstance(r, dict) and r.get("name")]
    if names:
        obs.append(TargetObligation(kind=TargetKind.REGION,
                                    exact_ids=tuple(f"region:{n}" for n in names),
                                    provenance="authored inspection regions"))
    return tuple(obs)


# WHERE THE BODY-FITTED ROUTE IS AT HOME (engines/home_turf.py reads these; ENG-11). It meshes the CAD's own
# faces, so a thin edge, a fin or a blade keeps its shape where a hex-dominant mesher's cubes stair-step it; it
# needs one CLOSED solid to do it. A body on the ground stands on the box's floor, laid as the snappy route lays it.
HOME_TURF = (
    # INTERNAL (bodyfit-internal): a flow through a part is meshed on the fluid built as one closed CAD solid
    # (engines/bodyfit/fluid_solid.py, INS-50); where that cannot be built it steps aside (INS-51)
    TurfRow("flow", "not in", ("external", "internal"), "outside",
            "It meshes the flow around a body or through a part; it builds no solid regions."),
    # INT-tmp1: a triangle file in internal flow is taken (its staged wall re-meshed); weak, not outside: its wall
    # follows the triangles, not CAD faces
    TurfRow("form", "!=", "cad", "weak",
            "A file of triangles has no CAD faces: the wall is re-meshed from its triangles.", flow="internal"),
    TurfRow("ports", "<", 2, "outside",
            "It builds the fluid between an inlet and an outlet; with fewer there is no way through.",
            flow="internal"),
    # LAD-cfd-30: a file that is not one closed solid is wrapped into one clean wall first (cad/alpha_wrap), its layers
    # and cube fill grown on the wrap; the hex-dominant meshers follow on the file as drawn when the wrap is refused
    TurfRow("closed", "is", False, "home",
            "The file is not one closed solid (loose faces, open edges): it is wrapped into one clean closed wall first, "
            "and the layers and the cube fill are grown on the wrap.", flow="external"),
    TurfRow("thin_wall_fraction", ">", 0.05, "home",
            "Much of the body is thin (fins, blades, sharp edges): its wall is meshed on the CAD's own faces, so "
            "thin parts keep their shape instead of being stair-stepped by cubes.", flow="external"),
)

#: ENG-12: THE SYSTEM'S FIRST PICK for a clean external CAD solid - a CAD file whose surface is one closed skin, air
#: round it (on the ground too: it lays the ground as the box's floor, LAD-cfd-20). Where it cannot mesh it, it steps
#: aside in seconds and the hex-dominant meshers follow on the CAD as drawn (SW-16).
RULE_FIRST_PICK = "ENG-12"
#: ENG-16: ...AND FOR FLOW THROUGH A CAD PART - a CAD upload of the part's body (input kind body-surface) with its
#: openings confirmed (an inlet and an outlet at least). It builds the fluid from the CAD (INS-50) - or, where that
#: cannot be built, from the inside wrap (INS-54) - and grows its layers on the fluid's wall; where it cannot mesh it,
#: it steps aside and today's meshers follow in their measured order. The founder's call (1 Dec 2026): on the hard
#: internal set its record is level with today's meshers, not ahead. A fluid-domain upload stays with today's
#: meshers (this mesher does not take one yet); a user's typed engine still wins (ENG-6).
RULE_FIRST_PICK_INTERNAL = "ENG-16"
FIRST_PICK = (
    TurfRow("form", "==", "cad", "home", "The file is CAD, so the wall is meshed on its own faces.", flow="external"),
    TurfRow("closed", "is", True, "home", "The part is one closed solid, which is what this mesher wraps.",
            flow="external"),
    TurfRow("form", "==", "cad", "home", "The file is CAD, so the fluid is built from the part's own faces.",
            flow="internal"),
    TurfRow("input_kind", "==", "body-surface", "home", "The file is the part's body, its fluid the space inside it.",
            flow="internal"),
    TurfRow("ports", ">=", 2, "home", "The part's openings are confirmed, an inlet and an outlet at least.",
            flow="internal"),
)
#: ENG-13: ...AND FOR A MESSY EXTERNAL FILE - one that is not a clean closed solid: open edges or loose faces (CAD or
#: triangles), or a triangle file of several overlapping shells. The file is wrapped into one clean closed wall
#: (cad/alpha_wrap, WRAP-1..6) and meshed with route P's layers and the cube fill (LAD-cfd-30); when the wrap is
#: refused or its mesh is not sound the hex-dominant meshers follow on the file as drawn (LAD-cfd-31). A user's typed
#: engine still wins (ENG-6). Internal flow: ENG-16 above.
RULE_FIRST_PICK_WRAP = "ENG-13"
FIRST_PICK_WRAP = (
    (TurfRow("closed", "is", False, "home", "The file is not one closed solid, so it is wrapped into one clean wall "
             "first and meshed on the wrap.", flow="external"),),
    (TurfRow("form", "==", "surface", "home", "The file is triangles.", flow="external"),
     TurfRow("n_solids", ">", 1, "home", "Its surface is several shells, so it is wrapped into one clean wall first "
             "and meshed on the wrap.", flow="external")),
)


SPEC = EngineSpec(
        name="bodyfit",
        validation_notes=(
            "body-surface -> fluid-volume EXTERNAL from a closed CAD solid: gmsh surface on the CAD's faces, "
            "prism layers (gmsh, else snappyHexMesh layers-only) and tetrahedra to the far field, delivered as an "
            "OpenFOAM polyMesh through gmshToFoam; lab proof on seven public bodies (bodyfit lab, 29 Nov 2026)."),
        descriptor=(
            "Hex core: external-flow meshing on the CAD's own faces (gmsh + OpenFOAM). From a CLOSED CAD solid it meshes the wall on "
            "the CAD's own faces - so thin edges, fins and blades keep their shape - grows prism layers on it "
            "(gmsh's own layers; where they would collide, snappyHexMesh adds them on the tetrahedra instead) and "
            "fills the far-field box with tetrahedra that grow away from the body. PRODUCES an OpenFOAM polyMesh "
            "(tetrahedra + wall prisms) with the body as its wall patch and the box as the far field; a body on the "
            "ground stands on the box's floor, a wall patch named ground. A file that is not one clean closed solid "
            "(loose faces, open edges, faces that cross, overlapping shells, a broken triangle file) is first wrapped "
            "into one clean closed wall in external flow and meshed on the wrap with its own layers and a cube fill; "
            "the result says how far the wrap sits from the file. "
            # INTERNAL (bodyfit-internal)
            "For flow THROUGH a CAD part it builds the fluid as one closed CAD solid between the confirmed "
            "openings (caps on the part's own rims, every other hole sealed as wall), sizes each CAD face from its "
            "own passage, grows the layers on the wall only and names each opening as declared; where that solid "
            "cannot be built it steps aside and the standard meshers run."
        ),
        _load_prompt=_prompt,
        _load_tools=_tools,
        implemented=True,
        export_formats=("openfoam_polymesh",),
        intake_guidance=(
            "Hex core users think in wall cells and layers: ask whether near-wall prism layers are needed "
            "(and how many) and the flow direction. The cell size follows the body itself; there is no size "
            "factor to ask."
        ),
        intake_advisories=(
            "Tetrahedra need about twice the cells hexahedra do for the same resolution, so the far field costs "
            "more cells than on a hex-dominant mesher.",
            "Where the layers grown on the wall would meet (a fin root, a knife edge) the stack is made thinner "
            "there, or added by the second route; the census on the delivered mesh says how much of the wall got "
            "every layer.",
        ),
        intake_params=(),
        capabilities=(MeshCapability("body-surface", "fluid-volume", topologies=("external",),
                                     dimensionalities=("3D",)),
                      # INTERNAL (bodyfit-internal): the fluid built as one closed CAD solid (INS-50)
                      MeshCapability("body-surface", "fluid-volume", topologies=("internal",),
                                     dimensionalities=("3D",)),
                      # INT-tmp8: a CAD file that IS the fluid is meshed directly: its solid is the fluid, its port
                      # faces the openings (fluid_solid.py, fluid_domain)
                      MeshCapability("fluid-domain", "fluid-volume", topologies=("internal",),
                                     dimensionalities=("3D",))),
        # LAD-cfd-30: triangles in external flow are wrapped into one clean wall first
        accepts=(FlowSupport("external", ("cad", "surface"),
                             designed_for="closed CAD bodies in external flow, above all thin ones: wings, "
                                          "blades, fins, rotors; messy files (open edges, loose faces, overlapping "
                                          "shells, broken triangle files) are wrapped into one clean wall first"),
                 # INS-53 / LAD-cfd-25: separate spaces that each hold an inlet and an outlet are each meshed and
                 # put side by side in one mesh (internal_run.run_spaces) - up to the MAX_PASSAGES one mesh holds
                 FlowSupport("internal", ("cad",),
                             designed_for="CAD parts whose inside is one passage between their openings, or several "
                                          "separate ones each with its own inlet and outlet: narrow passages, valves, "
                                          "nozzles, manifolds, drilled blocks",
                             max_passages=MAX_PASSAGES)),
        # after the hex-dominant engines when the record ranks (ENG-4); first on a closed external CAD solid (ENG-12),
        # a messy external file (ENG-13) and flow through a CAD part with its openings confirmed (ENG-16)
        ladder_rank=25,
        home_turf=HOME_TURF,
        home_classes=(),
        first_pick=FIRST_PICK,
        first_pick_also=FIRST_PICK_WRAP,
        # ENG-17: a CAD part in flow around it whose closedness is not measured yet is first either way (ENG-12 or
        # ENG-13): said without claiming which
        first_pick_unmeasured_words=("first for a CAD part in flow around it; whether it is wrapped first is decided "
                                     "when the part is measured at the start of the run"),
        input_contract=InputContract(
            dimensionalities=("3D",),
            input_kind="solid",
            min_thickness_ratio=0.0,
            rationale="It meshes the faces of a CLOSED CAD solid (tested before any cell is made), or for internal "
                      "flow the staged wall of a triangle file; its wall cells follow the body's thin parts, so no "
                      "hard thin-feature floor is set.",
            # INT-tmp1: internal flow from a triangle file - the shared internal staging's wall (lids on the
            # confirmed openings, the fluid's side of a thick wall) re-meshed to the plan's sizes
            internal_from_surface=True,
        ),
        supports_multiple_wall_patches=False,
        # ENG-11: the floor of its box is the ground under a body standing on it (the product's floor rules,
        # engines/ground_plane + engines/ground_contact; no layers on the ground, as the snappy route)
        supports_ground_plane=True,
        single_wall_patch_reason=("this route meshes the body as one wall surface (its layers are grown over the "
                                  "whole of it at once), so it delivers one wall patch"),
        boundary_limits=(("external", (("wall", 1), ("symmetry", 0), ("empty", 0))),
                         ("internal", (("wall", 1), ("symmetry", 0), ("empty", 0)))),
        validation_coverage=(
            _VC(_VA.INTEGRITY, "checkMesh fatal-topology (negative-volume / open / mis-oriented cells)",
                "a fatal topological defect is universally invalid - blocked by the manifest_valid gate; a route "
                "whose mesh has one is never delivered"),
            _VC(_VA.QUALITY, "max non-orthogonality + skewness (checkMesh) + layer census",
                "the measured OpenFOAM criteria the reviewer weighs, and the layers counted on the delivered mesh "
                "against the plan"),
            _VC(_VA.SOLVABILITY, "FV pressure-Poisson operator assembled from owner/neighbour and solved (PCG+AMG)",
                "a checkMesh-valid FV mesh can still be numerically unsolvable; the actual solve is the "
                "ground-truth usability check"),
            _VC(_VA.CONFORMANCE, "patch-role contract + case-level far-field extent + CAD fidelity",
                "the mesh must expose the declared wall and far field, typed as the solver needs, its box the size "
                "asked, and its wall on the CAD"),
        ),
        review_rationale=(
            "metrics + patch views: a tetrahedral fill's quality is numeric (checkMesh, the layer census); the "
            "render answers whether the wall meshed on the CAD's faces still follows the part."
        ),
        _load_gates=_gates,
        _load_build_driver=_build_driver,
        _load_run_driver=_run_driver,
        _load_review_rubric=_review_rubric,
        _load_criteria=_criteria,
        _load_workspace_scaffold=_workspace_scaffold,
        _load_viewer_surface=_viewer_surface,
        _load_review_renderer=_review_renderer,
        render_artifacts=_RENDER_ARTIFACTS,
        inspection_targets=_INSPECTION_TARGETS,
        _load_target_obligations=lambda: _target_obligations,
        briefing=BRIEFING,
        deliverable=Deliverable(
            marker="constant/polyMesh/owner",
            bundle="bodyfit_case.tar.gz", prefix="bodyfit_case",
            label="OpenFOAM case",
            members=(
                M("constant/polyMesh", kind="dir"),
                M("bodyfit_spec.json"),
                M("bodyfit_report.json", required=False),
                M("bodyfit_fluid.json", required=False),
                M("fluid_boundary.stl", required=False),
                M("system/controlDict", required=False),
                M("system/snappyHexMeshDict", required=False),
                M("export_fluent.zip", required=False),
                M("export_ensight.zip", required=False),
            ),
        ),
        downstream=DownstreamTarget(solvers=("OpenFOAM",)),
        delivered_mesh=DeliveredMesh(cells="tetrahedral", walls="body-fitted", prism_layers=True),
        run_policy=RunPolicy(
            required_files=("bodyfit_spec.json",),
            run_timeout=lambda: min(3600, rtcfg.OPENFOAM_COMMAND_TIMEOUT * 3),
            watched=True,
            timeout_hint=("A mesh that makes no progress for the stall window is stuck, not slow; the next engine "
                          "on the ladder comes next."),
            ok_guidance="Valid mesh (no fatal defects) - call submit_mesh.",
            fail_label="Hex core meshing failed",
            fail_hint="Neither route produced a valid polyMesh.",
            submit_marker="constant/polyMesh/owner",
            submit_ok_key="polymesh",
            submit_hint="No mesh built yet: the hex core driver runs the plan before submitting.",
        ),
)
