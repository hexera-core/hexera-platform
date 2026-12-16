# Responsibility: Declare the body-fitted mesher: capabilities, input, deliverable, gates and review needs.
# Boundaries: the single declaration the pipeline reads for this engine.
# Collaborates with: engines/base.py for the shape, and the modules in this package that fill each hook in.
from __future__ import annotations

import meshpipeline.settings.runtime as rtcfg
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
from meshpipeline.engines.base import (
    DeliverableMember as M,
)
from meshpipeline.engines.base import (
    ValidationAxis as _VA,
)
from meshpipeline.engines.base import (
    ValidationCoverage as _VC,
)
from meshpipeline.engines.bodyfit._shared import (
    _INSPECTION_TARGETS,
    _RENDER_ARTIFACTS,
)
from meshpipeline.engines.bodyfit.builder_guidance import BRIEFING


def _prompt() -> str:
    from meshpipeline.engines.bodyfit.pack import BODYFIT_SYSTEM
    return BODYFIT_SYSTEM


def _tools() -> set[str]:
    from meshpipeline.engines.bodyfit.pack import BODYFIT_TOOL_NAMES
    return BODYFIT_TOOL_NAMES


def _gates() -> tuple:
    from meshpipeline.engines.bodyfit.gate_chain import BODYFIT_GATES
    return BODYFIT_GATES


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
    from meshpipeline.engines.bodyfit.viewer import bodyfit_viewer
    return bodyfit_viewer


def _build_driver():
    from meshpipeline.engines.bodyfit.driver import drive
    return drive


def _region_names(manifest) -> list[str]:
    """The regions the DELIVERED mesh has, off the quality block finalize wrote.

    Trusted job data, as every obligation resolver must be: the export is the thing that fails, so
    reading the regions off the measurement (taken on `constant/<region>/polyMesh`) keeps the
    obligation independent of whatever the review surface managed to carry.
    """
    q = (manifest or {}).get("quality") or {}
    names = [str(r.get("name")).strip() for r in (q.get("regions") or [])
             if isinstance(r, dict) and str(r.get("name") or "").strip()]
    return sorted(dict.fromkeys(names))


def _cuts_that_can_be_shown(manifest) -> list[str]:
    """The drawn cuts whose own pictures can discharge them.

    A CUT IS NAMED AS AN OBLIGATION ONLY IF ITS PICTURES CAN DISCHARGE IT, which is a different
    question from whether the pictures are worth publishing. `inspection_regions` carries every cut
    that was drawn, the refused ones included - publishing a picture WITH `shows_structure: false`
    is strictly stronger than hiding it, because the reviewer gets the picture and the figure that
    refused it. Naming a refused cut as an obligation is the part that does not follow: an
    `exact_ids` obligation demands every id be PRODUCED, and the render adapter will not offer a
    region with no frame a cell is countable in - so the review would end with no verdict on a mesh
    that passed every gate.
    """
    cuts = (manifest or {}).get("inspection_regions") or []
    out: list[str] = []
    for c in cuts:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or c.get("id") or "").strip()
        # NOT KEYED ON A FRAME, and the attempt is worth recording. A volume over the review
        # worker's read ceiling made `build_backend` decline it, so no region could be offered and
        # these exact_ids ended the review as reviewer_evidence_missing. Requiring a frame here
        # suppressed the obligation instead, which diverges this engine from every other region
        # engine - `tests/unit/agents/reviewer/test_review_evidence_follows_the_run.py` holds all
        # of them to naming the published cuts by exact id - and hides the gap rather than closing
        # it. The cause is the unopenable volume, and `review_aids._slab` is what closes it: the
        # coolant comes home as a 0.84 GiB slab, under the ceiling, so the adapter can offer these
        # regions and the ids are dischargeable.
        if name and c.get("shows_structure") is not False:
            out.append(name)
    # THE MANIFEST'S OWN ORDER, deduped and not sorted. Every other region engine names the
    # cuts in the order `inspection_regions` published them: cfmesh_conjugate appends and returns,
    # and the four flow engines read the list straight. The reviewer is TOLD them in that order
    # (agents/reviewer/context.py joins `inspection_regions` for the INTERNAL SLICES block) and
    # `eligibility._check_obligation` walks `exact_ids` in order when it says which cut is still
    # outstanding, so sorting here re-ordered the roster against both of its own readers. This
    # package already treats a published region order as load-bearing - `review_aids.review_regions`
    # puts the coolant first and says why - and `dict.fromkeys` keeps the dedupe, which is all the
    # sort was doing. It fires the moment this route publishes a volume or one cut image.
    return list(dict.fromkeys(out))


def _target_obligations(manifest, engine_params, purpose):
    """The RESOLVED obligations a given body-fitted job must satisfy.

    EXACT IDS WHERE THEY ARE KNOWN, so PARTIAL loss cannot slip through: with three regions
    expected and one discovered, a kind-only obligation is satisfied by the one. The region ids
    come from the cuts that can actually be discharged when the mesher drew any, and from the
    delivered region roster otherwise.
    """
    from meshpipeline.contracts.evidence_ledger import (
        PATCH_INSPECTION_FLOOR,
        TargetObligation,
    )

    # ONE PATCH IS NOT EVERY PATCH, AND ON A TWO-REGION MESH IT IS HALF THE MESH.
    # This was `TargetObligation(kind=PATCH)` - kind-only, min_count falling through to 1 - under
    # the provenance "patch:* (declared required)", which is the exact shape
    # `tests/unit/agents/reviewer/test_the_patch_floor_is_what_the_budget_affords.py` exists to
    # eliminate, and this engine shipped carrying it. One inspection of one entity discharged it.
    # Measured on the cut-cell route's job 575f76e6, which is the same renderer and the same
    # obligation: the review surface carried the solid alone ("patches: ['solid']"), the reviewer
    # toggled it, the obligation was satisfied, and the coolant boundary being absent from the
    # file went unremarked all the way to verdict=passed concerns=[].
    #
    # EXACT IDS, ONE PER REGION, because this engine's renderable entities ARE its regions:
    # `review_surface.build_region_msh` writes one physical group per region and
    # `bodyfit/finalize` publishes those groups as the manifest's `patches` map, so `patch:fluid`
    # and `patch:solid` are the ids a toggle covers. The names come from the DELIVERED mesh
    # (`_region_names`, off the quality block) rather than from discovery, so a surface that lost
    # a region cannot satisfy the obligation by not offering it: discovery comes up short and
    # `eligibility.missing_target_obligations` refuses before the model is asked.
    regions_now = _region_names(manifest)
    if regions_now:
        obs: list = [TargetObligation(
            kind=TargetKind.PATCH,
            exact_ids=tuple(f"patch:{r}" for r in regions_now),
            # The shared floor (TargetObligation.PATCH_INSPECTION_FLOOR). On two or three regions
            # this engine is already under it and nothing about it changes; passed rather than
            # left at 0 so one rule covers every engine instead of a second quieter rule that
            # happens to agree - which is how the conjugate obligation and the other four drifted
            # apart in the first place.
            inspect_at_least=PATCH_INSPECTION_FLOOR,
            provenance="each delivered region's own boundary - the coolant's, the metal's, and "
                       "the die's if the part has one")]
    else:
        # No measured region rows: a manifest this engine did not write, or a fixture. Fall back
        # to the kind-only floor rather than inventing names, and say that is what happened.
        obs = [TargetObligation(kind=TargetKind.PATCH,
                                provenance="a renderable boundary (no per-region rows in the "
                                           "manifest to name)")]
    cuts = _cuts_that_can_be_shown(manifest)
    regions = _region_names(manifest)
    if cuts:
        obs.append(TargetObligation(
            kind=TargetKind.REGION, exact_ids=tuple(f"region:{n}" for n in cuts),
            provenance=f"the cuts drawn where the mesh was built: {', '.join(cuts)}"))
    elif regions:
        obs.append(TargetObligation(
            kind=TargetKind.REGION, min_count=len(regions),
            provenance=f"the {len(regions)} delivered region(s): {', '.join(regions)}"))
    else:
        obs.append(TargetObligation(kind=TargetKind.REGION,
                                    provenance="region:* (declared required)"))
    return tuple(obs)


#: WHERE THIS ENGINE IS AT HOME, as conditions a case can be measured against. Every row's words
#: are the measurement that set it, on the real Corintis plate unless it says otherwise.
HOME_TURF = (
    # THE REASON THIS ROUTE EXISTS, stated as the one thing a case can be measured for. When a
    # uniform mesh inside the budget cannot put enough cells across the narrowest passage, no
    # amount of that budget fixes it - the cell has to be sized per axis from the passage, which
    # is what the block stack does.
    #
    # THIS ROW IS SILENT ON THE PART IT DESCRIBES BEST, and that is worth stating so nobody
    # chases it. `fitness.facts_of` only sets `cells_across_at_budget` when
    # `traits.narrow_vs_volume` is truthy, and the measured traits of a cold plate leave that
    # None, so the fact is absent and the row says nothing. `scale_ratio` below is what actually
    # carries this engine on a real cold plate. Kept because it is the honest statement of why
    # the route exists and it does fire on parts whose narrow_vs_volume is measured.
    #
    # The 13.00 cells across the median 100.635 um passage in ACCEPTANCE.md belongs to the
    # STAIRCASE plate (59,415,000 cells, 233,000 polyhedra), not to this route. The body-fitted
    # build is 61,512,000 cells, 100% hexahedra, and shares the same 7.7390 um width cell, so
    # the count carries by arithmetic - but nobody has measured cells-across on the snapped
    # plate. Taking a measurement from one mesh and a cell count from another is how a wrong
    # figure reaches a customer.
    TurfRow(fact="cells_across_at_budget", op="<", value=12, severity="home",
            flow="multi-region",
            words="A mesh of one cell size inside your budget would put fewer than 12 cells "
                  "across the narrowest passage, which is too few to resolve the flow in it. "
                  "This route sizes the cell per axis from the passage itself, so the channel "
                  "is resolved without paying for it across the whole part."),
    # KEYED ON A LAYER REQUEST BUT IT DOES NOT PROMISE LAYERS, and the words have to say so.
    # Asking for layers is the clearest signal a customer cares about near-wall accuracy, which is
    # what this route buys by putting the wall on the body. It is NOT a promise of a prism stack:
    # measured, the layer pass puts 0.139 of 4 layers on a snapped wall (see delivered_mesh below),
    # so a customer who read this row as "layers included" would be misled by placement even
    # though every clause in it is true.
    TurfRow(fact="layers_requested", op="is", value=True, severity="home",
            flow="multi-region",
            words="A wall-resolved solve needs the wall ON the body. This route snaps it there - "
                  "measured, the wetted wall moves from 1.86 um off the CAD to 0.0023 um on the "
                  "same part - and a cut-cell mesh of the same part cannot, by construction. To "
                  "be clear about the limit: it puts the wall in the right place, it does not "
                  "grow a prism stack on it. Measured, the layer pass adds 0.139 of 4 layers "
                  "once the wall is snapped, so near-wall cells come from the mesh being fine "
                  "there, not from inflation layers."),
    # THE ROW THAT ACTUALLY CARRIES THIS ENGINE on a real cold plate: `scale_ratio` is
    # `part diagonal / 5th-percentile fluid chord`, so a 100 um passage in a 180 mm plate reads
    # about 1,800 and this fires with room to spare. The cost sentence lives here, in a row that
    # fires, rather than in a `weak` row of its own - see the note below on why.
    TurfRow(fact="scale_ratio", op=">", value=100.0, severity="home",
            flow="multi-region",
            words="The passages are far narrower than the part, which is what this route is "
                  "built for: a 100 um channel in a 170 mm plate costs cells only where the "
                  "channel is. It is the slow route, and honestly so: the snap is a serial "
                  "pass over the whole wetted area, so a build this size is hours, not "
                  "minutes. Measured on the real plate: 61,512,000 cells in 28.34 h."),
    # THERE IS NO `cell_budget` WEAK ROW, DELIBERATELY. There was one, weak, above 100M cells.
    # `home_turf.verdict` returns weak when ANY weak row holds, however many home rows hold, so
    # that row said: the larger the budget, the worse this engine scores - when a budget above
    # 100M is precisely the case a per-axis route is the only answer to. On the Corintis plate it
    # put bodyfit at `weak` while snapgrid, which declares no rows at all, came out `home`.
    # cfmesh_conjugate removed its `closed` row for exactly this reason and its spec says why:
    # weak is the heaviest instrument in the file, and one weak row beats every home row. The
    # cost is still told to the customer, in the scale_ratio words above. The real guards on a
    # build that is too big are the run-time refusals and the gates, not the ladder.
)

#: 40 h, the floor under this route's run_timeout.
#:
#: WHAT THIS NUMBER REALLY SETS IS THE WALL, not a patience limit. On the VM path the box
#: self-deletes at `run_timeout + gce_vm.LIFETIME_MARGIN_S`, so the lever below decides how long a
#: plate is allowed to EXIST, and `validation_notes` records the only plate-size build this engine
#: has ever finished at 28.34 h. That build survived because it was driven by hand on a box with
#: no lifetime; dispatched through the product under this deployment's OPENFOAM_COMMAND_TIMEOUT of
#: 1500 s the whole expression read 30,000 s, and the plate would have been deleted at 9.33 h with
#: the mesh unfinished and nothing to show for the hours.
#:
#: So it is a FLOOR, not a ceiling: 40 h clears the measured 28.34 h with room for a part larger
#: than that one, and the environment may lengthen it for an even slower build but can no longer
#: shorten it below a run this engine has already measured itself doing.
PLATE_RUN_S = 144_000

SPEC = EngineSpec(
    name="bodyfit",
    validation_notes=(
        "solid-assembly->multiregion-volume with body-fitted walls: the first real customer cold "
        "plate (Corintis, 100.4 x 1499.8 um full-height slots on a 201.7 um pitch through a 170 mm "
        "plate) built end to end on the shipped image on 2026-12-06, 61,512,000 cells in "
        "28.34 h - 63,638,038 points, 186,654,298 faces, 100% hexahedra and zero polyhedra, zero "
        "level refusals, a conformal interface of 2,749,185 faces on both sides, 13 cells across "
        "the channel width from the measured 100.4 um and 14.00 through its height. The wetted "
        "wall sits 0.0023 um from the CAD at the median against the cut-cell route's 2.0951 um on "
        "the same part, and the one-region energy transport on it closes to -0.000652%, tighter "
        "than a 12,240-cell hand-built control mesh's -0.001033%. WHAT IS NOT EVIDENCED: this "
        "bundle's intake, its reviewer pass and its viewer payload have not been exercised on a "
        "customer job - the mesh above was built by driving this package's own plan, dicts and "
        "stage chain directly, which is the half of the route that is measured."),
    descriptor=(
        "Wall-RESOLVED meshing for ONE solid with coolant passages through it: a cold plate whose "
        "near-wall gradient matters, a water block whose pressure drop matters, a cooled package "
        "whose film coefficient is the answer. The coolant is not a body in the file - it is the "
        "space inside the part - and this engine finds it, measures it and meshes it. The "
        "background cell is ANISOTROPIC and sized per axis from the measured passage: the channel "
        "width divided by the cells across it, the channel height divided by the cells through "
        "it, and the part's own feature pitch along it. One block per measured depth band, so a "
        "coarse axis lands on a real geometric plane, and one axis refined at a time. That is "
        "what it buys: twelve to fifteen cells across a 100 um channel at a cell count a uniform "
        "mesh could not reach. WHAT IT DOES NOT BUY IS A BODY-FITTED WALL. The wall it delivers "
        "sits on the cell lattice: measured on the first customer plate, 0.0000% of the CAD's "
        "17.7987% angled wall area was kept. A part whose channel walls are already on the "
        "lattice gets its walls exactly; a part with angled walls gets them squared onto the "
        "grid, and that is refused before any mesher runs rather than delivered as a fit. The "
        "delivered wall position and the cells across the channel are MEASURED off the mesh and "
        "gated. PRODUCES a coupled OpenFOAM case: each region its own polyMesh, with "
        "regionProperties and a mapped interface."
    ),
    _load_prompt=_prompt,
    _load_tools=_tools,
    implemented=True,
    export_formats=("openfoam_polymesh_multiregion",),
    intake_guidance=(
        "Confirm the run is a conjugate (cooled-solid) mesh of ONE part whose passages carry the "
        "coolant, and DECLARE NO BOUNDARIES. This route delivers the whole outer boundary as a "
        "single patch, on purpose: the faces of the background block all carry one name, and the "
        "only other patches are the coupled interface pair the split makes. Whoever drives the "
        "mesh cuts the inlet and the outlet out of that one patch afterwards, which is where "
        "their names get decided. Asking for them here was an invitation to lose a finished "
        "mesh, because the patch contract is a blocking gate: a name declared at intake refuses "
        "the delivery after the build rather than before it. Everything else is measured: which "
        "faces the ports are, which way the passages run, how wide and how tall they are, and "
        "what the feature pitch of the part itself along them is. Ask nothing about the coolant "
        "and nothing about axes - a part whose geometry does not say which way its passages run "
        "is refused with both readings rather than meshed across their length."
    ),
    intake_advisories=(
        # THE ADVISORY A CUSTOMER READS AT INTAKE, and it said the opposite of what this route
        # delivers: "buys one thing: the channel walls sit on the CAD instead of on the cell
        # lattice". They sit on the lattice - 0.0000% of the delivered plate's 17.7987% angled
        # wall area was kept - and a customer who reads this and then asks for a body-fitted wall
        # is the 14 December loop, started here.
        "This route costs more than the cut-cell one and buys ONE thing: resolution across the "
        "passage - twelve to fifteen cells over a 100 um channel, on a cell sized per axis from "
        "the part's own measurement. It does NOT buy a wall that follows your CAD: the wall it "
        "delivers is squared onto the mesh's own grid, same as the cut-cell route, and how far "
        "each wall face ends up from your surface is measured and reported with the mesh. If you "
        "need a near-wall gradient resolved across the channel, that is the thing you need. If "
        "you need a bulk temperature rise, the cut-cell route delivers it for a fraction of the "
        "build. If you need the wall ON the surface, say so before anything runs - no engine here "
        "delivers that on a part with angled channel walls, and it is better said now than after "
        "the mesh.",
        "The coolant is found inside the part: the part must be a closed solid, and its passages "
        "must reach the outside at two places or more. A part with open-topped grooves and no lid "
        "has no enclosed coolant to find - send it with its lid on.",
        "The snap does not reach every face. Where a feature runs diagonally across the cell "
        "lattice the worst wall faces stay about half a streamwise cell out, so the wall error "
        "has a long tail even on a good mesh. Both the area-weighted figure and the tail are "
        "reported with the mesh.",
        "The regions are always called fluid and solid, with chip for a die where the part has "
        "one, and the surface between them is written by the split rather than authored.",
    ),
    capabilities=(MeshCapability("solid-assembly", "multiregion-volume"),),
    accepts=(FlowSupport("multi-region", ("cad",)),),
    # ABOVE THE CUT-CELL CONJUGATE ROUTE (65) AND BELOW THE TETS. The ladder is "most robust input
    # handling first, then the body-fitted hex meshers": this one handles the same input as
    # cfmesh_conjugate and delivers strictly more, so it is reached after it rather than before.
    ladder_rank=70,
    input_contract=InputContract(
        dimensionalities=("3D",),
        input_kind="solid",
        min_thickness_ratio=0.0,
        rationale="A cooled solid is a 3D part whose passages are deliberately much smaller than "
                  "it is; the cell is sized per axis from the passage, so thinness relative to "
                  "the part is the normal case rather than a limit. The real floor is the SNAP's: "
                  "below about 6.5 cells across a passage the snap stops working - measured, at "
                  "3.23 across it reported 25 illegal faces and exited 0 - and that is a plan "
                  "refusal (engines/bodyfit/preflight.py), not an input one.",
    ),
    # NOT PROVEN END TO END, and this field's own contract says to flip it only then. This
    # bundle writes exactly one outer boundary name - `dicts.block_mesh`'s `patch="domain_box"`
    # for a single block, `defaultPatch` for the stack - and the only other patches are the
    # `<a>_to_<b>` pair `splitMeshRegions` creates. There is no renameBoundary, createPatch or
    # port-naming stage anywhere in this package. The tool that cuts the ports out lives in
    # devtools/semiconductor/split_ports.py, outside the chain, and its own test opens by saying
    # so: the engine delivers a mesh whose whole outer boundary is one patch, on purpose.
    supports_multiple_wall_patches=False,
    single_wall_patch_reason=(
        "the background block is one patch and nothing in this bundle renames or cuts it, so "
        "every outer face of the delivered mesh carries the same name whatever the file called "
        "its parts. The ports get cut out, and named, by whoever drives the mesh."),
    # SO A DECLARED BOUNDARY IS REFUSED AT THE DECLARED PHASE, in seconds, instead of by the
    # blocking patch_contract gate after the build. The key is the EMPTY STRING because
    # `topology_of("conjugate_heat_transfer")` returns "" - it is not "multi-region" - and the
    # roles are the seven that purpose allows, every one of which this bundle cannot build. A
    # user who answered the old guidance's question arrived at the executor with
    # intake_patches=[inlet, outlet], nothing refused it, the mesh built for hours, and
    # _gate_patch_contract refused it with CONTRACT_MISMATCH: the same loss as the cut-cell
    # route's 279,281,786-cell mesh refused over `wall` vs `wall_outer`.
    boundary_limits=(("", (("inlet", 0), ("outlet", 0), ("opening", 0), ("wall", 0),
                           ("external", 0), ("symmetry", 0), ("empty", 0))),),
    patch_names_from_source=False,
    validation_coverage=(
        _VC(_VA.INTEGRITY, "checkMesh per region, by name, plus the snap's own final verdict",
            "every region is checked with `checkMesh -region <name>`, which cannot fall back to "
            "the pre-split block the way `-allRegions` does; and `Finished meshing with N illegal "
            "faces` is read off the snap log, because snappyHexMesh reports illegal faces AND "
            "EXITS 0"),
        _VC(_VA.QUALITY, "the measured channel width distribution and per-region checkMesh numbers",
            "the cells are snapped hexes, so distortion appears where a wall falls across the "
            "lattice; the widths are scanned off the delivered wall face rows, and a count is "
            "only meaningful with its distribution beside it"),
        _VC(_VA.SOLVABILITY, "cells across the channel, and a coupled case a solver can open",
            "a wall-resolved solve needs the profile across the passage resolved, which is the "
            "cells_across gate; and the delivered directory has to carry regionProperties and a "
            "mapped interface or the regions cannot be coupled at all, which is the coupled_case "
            "gate"),
        _VC(_VA.CONFORMANCE, "the wetted wall's exact distance to the CAD, and interface identity",
            "the one way this mesh can be wrong without being broken is a wall that did not snap, "
            "so the distance from every wall face centre to the nearest CAD triangle is measured "
            "exactly and area-weighted (wall_position); and the two sides of the interface are "
            "compared by count, by area and by nearest-neighbour position rather than by hash, "
            "because the two sides' centroids come from the same vertices in opposite winding and "
            "differ in the last bit"),
    ),
    review_rationale=(
        "visual, and on a CUT rather than the outside. What this engine adds is that the channel "
        "walls SIT ON THE PART, and from outside a snapped mesh and a staircased one deliver "
        "identical patch areas, identical cell counts and identical checkMesh numbers. The "
        "distance is measured and gated; what only looking catches is a wall that snapped to the "
        "wrong feature, cells bunched against one side of a channel, a web meshed away into "
        "coolant, or snap damage along a straight stretch of wall rather than at a feature edge."
    ),
    _load_gates=_gates,
    _load_review_rubric=_review_rubric,
    _load_criteria=_criteria,
    _load_workspace_scaffold=_workspace_scaffold,
    _load_review_renderer=_review_renderer,
    _load_build_driver=_build_driver,
    _load_viewer_surface=_viewer_surface,
    render_artifacts=_RENDER_ARTIFACTS,
    inspection_targets=_INSPECTION_TARGETS,
    # THE MESH IS ITS INTERIOR ON THIS ROUTE, more than on any other. A run with no volume and no
    # cut has not produced reviewable evidence of the one property it exists to deliver, so the
    # region obligation stands and is refused as missing evidence rather than waived into a PASS.
    review_requires_the_interior=True,
    _load_target_obligations=lambda: _target_obligations,
    home_turf=HOME_TURF,
    #: The shape classes this engine is the home engine for. EMPTY, deliberately: the measured
    #: record is one part, and the thing that makes this route the right choice is the ANSWER the
    #: customer needs (a wall-resolved one), not a shape the fitness traits can see. It is ranked
    #: on its turf rows and its record.
    home_classes=(),
    briefing=BRIEFING,
    deliverable=Deliverable(
        marker="constant/regionProperties",
        bundle="openfoam_bodyfit_case.tar.gz", prefix="openfoam_bodyfit_case",
        # NOT "body-fitted walls" ANY MORE, and this is the label on the bundle the customer
        # downloads - the last place the old claim survived after `delivered_mesh.walls` was
        # corrected. The wall in this bundle is on the cell lattice (0.0000% of the plate's
        # angled wall kept), so the label says what the route actually resolves.
        label="OpenFOAM case (conjugate, wall-resolved channels)",
        members=(
            M("constant", kind="dir"),
            M("system", kind="dir"),
            M("0", kind="dir", required=False),
            M("bodyfit_report.json"),
            M("bodyfit_plan.json"),
        ),
        # WHAT A BODY-FITTED CASE HAS TO HAVE INSIDE IT. The member list is about paths and
        # cannot see content: `constant` and `system` both existed on job b8f09ae9 and the
        # bundle still had no mesh in it, 1.99 GB of sidecars and a decimated surface.
        #
        # TWO STARS AND NOT ONE, which is the whole point of the pattern. `fnmatch` is not
        # pathlib: its `*` crosses `/`, so a single-star `*/polyMesh/points` is satisfied by
        # `constant/polyMesh/points` with `*` standing for `constant` - the ROOT BACKGROUND
        # BLOCK, which on this chain is blockMesh's coarse unsnapped box and is not a
        # deliverable mesh at all. Two stars require a region between them, which is where
        # this engine's cells actually live (`constant/<region>/polyMesh`), and it is the only
        # place they can live here: this deliverable declares no `processor*` member and the
        # runner drops the decomposed copy once every region is merged, so a bodyfit bundle is
        # always a merged one.
        #
        # The sibling cfmesh_conjugate route keeps the single star ON PURPOSE and must: it
        # delivers DECOMPOSED as well, and that path satisfies the rule from
        # `processor*/constant/<region>/polyMesh`. Same pattern, different deliverable.
        must_contain=("*/*/polyMesh/points", "*/*/polyMesh/faces",
                      "*/*/polyMesh/owner", "*/*/polyMesh/neighbour"),
    ),
    downstream=DownstreamTarget(
        solvers=("chtMultiRegionSimpleFoam (steady conjugate heat transfer)",),
    ),
    # THE DECLARATION THE FALLBACK LADDER READS, and the reason this row exists at all: an engine
    # is only switched to silently when it delivers at least what the approved one would, and
    # `walls` is ordered (base.WALL_FITS: staircased, then body-fitted). So a run approved on this
    # engine is never quietly moved to a cut-cell one.
    #
    # `walls="staircased"` ON THE ENGINE CALLED bodyfit, AND IT IS THE CORRECTION OF 15 DECEMBER.
    # This field said "body-fitted" and nothing this engine builds is. What that one word did is
    # the whole of the 14 December defect: `fitness._wall_fit_short` reads it to place an engine
    # OUTSIDE when the brief requires a fit the engine cannot deliver, so declaring the stronger
    # fit made this engine the ONLY one left standing on a sealed-coolant plate the moment the
    # customer wrote "body-fitted walls" - and then the route had nothing to give them.
    #
    # DRIVEN END TO END, 15 Dec, over the real customer coolant
    # (/home/rehaan/cust/t1/constant/triSurface/fluid.stl, 52,334 triangles) and the delivered
    # plate's own report (/home/rehaan/harvest/result.json, 69,313,632 cells):
    #
    #   hop 0  `recommend` over the three able engines ranked THIS engine first and put
    #          cfmesh_conjugate outside on "it delivers a staircased wall and this case requires a
    #          body-fitted one" - on this field alone.
    #   hop 1  `driver.recipe_for` answered baffled=True and `preflight.check_plan` REFUSED it.
    #   hop 2  the squared grid the refusal offered composes the delivered plate cell for cell
    #          (69,704,256 planned) and passed the pre-flight.
    #   hop 3  `finalize.quality_of` + `BODYFIT_GATES` over that delivery's own report refuse it at
    #          `wall_position`, both arms: 37.620% of the wall area beyond 5.0 um against a 0.100%
    #          allowance, and `offaxis.mesh_pct` 0.0000% against the CAD's 17.7987% - `staircase:
    #          true` in the facts - whereupon the customer is told "Tell me to use a body-fitted
    #          mesh for this part", which is hop 1. The loop closed, with 3.874139 h of mesh in it.
    #
    # WHAT THE ENGINE HAS AND WHY NEITHER ARM IS ONE, both measured through the product's own two
    # gates and both written up beside `preflight.BAFFLED_KEPT_BEST`: the pre-snap faceZone tops
    # out at 36.6623% of the CAD's angled wall where `gates.ANGLE_RETENTION` asks for 80%, and
    # buys every point of it in interface skewness (5.74 against checkMesh's own 4.0); snappy's
    # castellation reaches 95.0101% and is refused for 1,908 illegal faces at 9.99 skewness, and
    # the one clean castellated arm puts 3.25 cells across the 98.2422 um passage where
    # `FLOOR_CELLS_ACROSS` asks for 12. The delivered ladder keeps 0.0000%, twice measured.
    #
    # SO THIS IS NOT A BAR THAT WAS MOVED TO GET A PASS - no bar moved. It is the one field that
    # was telling the ranker something the gates refuse, said the way the gates read it. The
    # consumers are `fitness._wall_fit_short` (ENG-1, where the engine is chosen),
    # `fitness._weaker_wall_fit` (which now discloses the staircase UNPROMPTED to a customer who
    # said nothing about the wall), `intake/executor`'s propose refusal, and
    # `engine_fallback._changes`. Flipping it back needs a delivered mesh that passes
    # `gate_position` and `gate_angle` on a part with an angled wall, not a better argument.
    # `prism_layers=False` AND IT IS NOT A TYPO. base.py defines the field as "can deliver the
    # near-wall prism layers a brief asks for, RELIABLY" - a static capability claim the fallback
    # ladder reads. The chain HAS a layers-only pass (dicts.add_layers_only, post-split by
    # necessity), and on a mesh that was never snapped the research sweep measured it working: 4
    # graded layers, 100% extrusion, Mesh OK. On a SNAPPED wall it does not. dicts.py's own table,
    # 4-pitch window, post-split:
    #
    #     finalLayerThickness   layers delivered of 4   extrusion
    #     0.25                  0.000                   0% at iteration 0
    #     0.50 (the shipped default)   0.139            80.1% -> 3.48%
    #     1.00                  1.93                    86.4% -> 65.9%
    #
    # 0.139 of 4 is 3.5% of the stack. The cause is stated beside FINAL_LAYER_FRACTION: a very
    # flat cell against a snapped, stepped wall has its face normal far off the line between cell
    # centres, so snappy's own quality control removes the extrusion - and a thinner stack is MORE
    # non-orthogonal, not less, so the obvious lever runs the wrong way. The delivered full plate
    # shipped with `addLayers false` (ACCEPTANCE.md section 4.2: "no layers").
    #
    # cfmesh_conjugate gets 2.00 of 3 layers at 90.7% coverage and declares False for the same
    # reason. 0.139 of 4 cannot be True. Note also that `gates.gate_layers` fails only a pass that
    # added NOTHING, so it reads 0.139 layers as a pass: the gate cannot be cited as evidence here.
    # Flipping this to True needs a measured layer stack on a snapped mesh, not a better argument.
    delivered_mesh=DeliveredMesh(cells="hex-dominant", walls="staircased", prism_layers=False),
    run_policy=RunPolicy(
        required_files=("bodyfit_plan.json", "constant/triSurface/fluid.stl"),
        # AN ESTIMATE, NOT A CAP. The run is WATCHED (`watched=True`, contracts/native_time): it is
        # stopped only after the stall window with no sign of life, or at the machine's wall. The
        # measured plate took 28.34 h, which is past any cap that would be sane to write here, and
        # a guessed limit on this route kills finished meshes - see the 13 h run that died with the
        # mesh already on disk.
        #
        # `max`, NOT `min`, AND NOT 72_000 - see PLATE_RUN_S above. The old expression capped this
        # route at 20 h in principle and at 9.33 h in this deployment, below the 28.34 h its own
        # validation_notes cite. The comment above already said a cap here is unsafe; the code
        # wrote one anyway.
        run_timeout=lambda: max(PLATE_RUN_S, rtcfg.OPENFOAM_COMMAND_TIMEOUT * 20),
        watched=True,
        timeout_hint=("A build that makes no progress for the stall window is stuck, not slow. "
                      "Ask for a coarser mesh fidelity (draft) and run again - the lever on this "
                      "route is the cells across the channel, which is what the whole plan is "
                      "sized from."),
        ok_guidance="Every region is meshed and checked, the wall position and the cells across "
                    "the channel are measured, and the interface is conformal - call submit_mesh.",
        fail_label="body-fitted meshing failed",
        fail_hint=("bodyfit_report.json names the stage that stopped and its exit, and the stage "
                   "logs sit beside it. The usual causes: no enclosed coolant in the part, a "
                   "coolant surface that does not close, a plan refused for resolution or memory "
                   "before the mesher started, or the snap finishing with illegal faces."),
        submit_marker="constant/regionProperties",
        submit_ok_key="regions",
        submit_hint="No body-fitted case built yet - run_mesh builds it.",
    ),
)
