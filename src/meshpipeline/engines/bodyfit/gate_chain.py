# Responsibility: Expose this engine's gate decisions to the pipeline as a GateSpec chain the executor runs.
# Boundaries: it adapts; every threshold and every verdict is engines/bodyfit/gates.py's, and nothing here invents a bar.
# Collaborates with: engines/gates.py for the chain contract, engines/bodyfit/gates.py for the decisions, engines/contract.py for the user's patch contract.
"""The same decisions `gates.py` already makes, wired to where the pipeline runs them.

WHY TWO MODULES AND NOT ONE. `engines/bodyfit/gates.py` takes measurements and returns verdicts: it
is pure, it has no workspace, no manifest and no job, and that is what let every bar in it be set
against a measured run rather than argued. The pipeline needs something else - a tuple of
`GateSpec`, each holding a `(GateCtx) -> (ok, feedback)` callable, a section, a user-facing `proves`
line and a failure cause. This is that adapter and nothing more. If a bar appears here, it is in
the wrong file.

THE ONE GATE THIS FILE OWNS is `patch_contract`, because it is not a judgement about the mesh: it
is the pipeline's own invariant that an engine consuming the user's approved patch names delivers
them unchanged (`base.EngineSpec.user_contract_gate_key`, which a registry-driven test asserts is
present in this chain). It runs the shared `engines/contract.check_contract` like every other
engine's.
"""
from __future__ import annotations

import logging

from meshpipeline.contracts.failure_cause import FailureCause
from meshpipeline.engines.bodyfit import gates as G
from meshpipeline.engines.bodyfit import native as N
from meshpipeline.engines.gates import GateCtx, GateSpec, refuse
from meshpipeline.pipeline.enums import FailureSection

logger = logging.getLogger(__name__)

#: The engine-owned boundaries of this route. `splitMeshRegions` writes the interface pair and
#: `blockMesh` writes the domain box's faces; neither can have been approved at intake, because
#: neither is something intake offers.
BLOCK_PATCH = "domain_box"


def _q(ctx: GateCtx) -> dict:
    return (ctx.manifest_or_load().get("quality") or {})


def _fluid_row(q: dict) -> dict:
    return next((r for r in (q.get("regions") or []) if r.get("type") == "fluid"), {})


def _verdicts(*verdicts) -> tuple[bool, str]:
    """`gates.judge` over the verdicts, as the chain contract's (ok, feedback).

    THE ALL-N/A CASE IS judge'S OWN, and this does not re-answer it. `judge` returns False for a
    roster of nothing but N/A and for an empty roster, in its own words because "a mesh so wrong
    that every gate declined to judge it scored exactly what a good mesh scores". A second bar
    here would be a second answer to that question, and the one that is wrong is the one that
    passes an unjudged mesh.
    """
    ok, lines = G.judge(*verdicts)
    return (True, "") if ok else (False, "; ".join(lines))


def _gate_stages(ctx: GateCtx) -> tuple[bool, str]:
    # ROWS, NOT A MAP. `gates.gate_stage_exits` reads (stage name, argv[0], returncode): the
    # argv[0] is how it knows a stage is a checkMesh (reported, not gated) rather than a builder.
    # A name -> rc dict loses exactly that, and every checkMesh exit would then block delivery.
    exits = [tuple(r) for r in (_q(ctx).get("stage_rows") or []) if len(tuple(r)) == 3]
    if not exits:
        return False, refuse(
            "[MESH] the manifest records no stage exits, so there is no evidence any stage of the "
            "chain ran. A mesh with no build record cannot be delivered",
            FailureCause.ENGINE_CRASHED)
    v = G.gate_stage_exits(exits)
    ok, why = _verdicts(v)
    return ok, ("" if ok else refuse(f"[MESH] {why}", FailureCause.ENGINE_CRASHED))


def _gate_snap(ctx: GateCtx) -> tuple[bool, str]:
    q = _q(ctx)
    ok, why = _verdicts(G.gate_snap(q.get("snap") or {}),
                        G.gate_block_mesh(_block_log(ctx)))
    return ok, ("" if ok else refuse(f"[MESH] {why}", FailureCause.ENGINE_CRASHED))


def _block_log(ctx: GateCtx) -> str | None:
    p = ctx.workspace / "log.blockMesh"
    try:
        return p.read_text(errors="replace")
    except OSError:
        return None


def _gate_regions(ctx: GateCtx) -> tuple[bool, str]:
    q = _q(ctx)
    found, expected = q.get("regions_found") or [], q.get("regions_expected") or []
    v = [G.gate_regions(found, expected)]
    split = q.get("split") or {}
    if expected:
        v.append(G.gate_split(split, len(expected)))
    ok, why = _verdicts(*v)
    return ok, ("" if ok else refuse(f"[MESH] {why}", FailureCause.REGION_SPLIT))


def _piece_lines(ctx: GateCtx, rows: list) -> list[str]:
    """Each delivered region's piece count, as evidence, on every run and whatever the verdict.

    WHY THE LOG AND NOT THE MANIFEST ROW. The count IS in the row already - inside the prose of
    `checkmesh_why`, where `gate_check_mesh` put it as one of five evidence lines ("Mesh OK:
    cells: 35253389 | *Number of regions: 3 | Max aspect ratio ... "). Parsing a sentence back out
    of a sentence is the fragile half of that: the line survives only while the piece count is one
    of the first five lines that gate keeps, and the per-piece cell counts - which are what say
    which pieces these ARE - never reach the row at all. So this reads `log.checkMesh.<name>`,
    which is beside `log.blockMesh` that `_block_log` already reads from the same workspace.

    A LOG THAT DID NOT COME HOME IS N/A AND NOT A FAIL, for the reason `_gate_checkmesh` gives
    below: the judgement was made on the mesher, and a region that was checked must not be made to
    look unchecked by a file that was not carried back.
    """
    out = []
    for r in rows:
        nm = str(r.get("name") or "")
        try:
            text = (ctx.workspace / f"log.checkMesh.{nm}").read_text(errors="replace")
        except OSError as exc:
            out.append(G.Verdict(f"pieces {nm}", None,
                                 f"log.checkMesh.{nm} is not in the workspace "
                                 f"({exc.strerror or exc}), so how many separate pieces this "
                                 f"region came out in was not read here").line())
            continue
        out.append(G.gate_mesh_pieces(nm, N.mesh_pieces(text),
                                      region_type=str(r.get("type") or "")).line())
    return out


def _gate_checkmesh(ctx: GateCtx) -> tuple[bool, str]:
    """Every delivered region's own checkMesh verdict, read off the manifest rows.

    THE VERDICT IS RE-READ AND NOT RE-DERIVED. `gates.gate_check_mesh` already judged each
    region's log on the mesher, where the log is, and `finalize` carried its answer and its reason
    into the row. Re-running the judgement here against a log that may not have come home would
    make a region that was checked look unchecked.

    AND THE PIECE COUNT RIDES WITH IT, because this is the gate that speaks for each region's own
    checkMesh and the piece count is a line of that same report. `gates.gate_mesh_pieces` can only
    PASS (one connected body) or decline to judge, never refuse - see its docstring for why - so it
    cannot change this gate's answer. What it changes is that the count is on the record for every
    run instead of for none: it is logged whatever the verdict, and it is carried into the refusal
    when this gate refuses. WHAT IT STILL DOES NOT REACH is the customer on a sound mesh:
    `pipeline/executor.py` publishes only `GateSpec.proves` for a gate that passed and discards the
    feedback, so a number cannot be published from here at all. Carrying it to the delivered
    manifest is `finalize`'s to do.
    """
    rows = _q(ctx).get("regions") or []
    if not rows:
        return False, refuse(
            "[MESH] the manifest carries no region rows, so no region of this mesh has been "
            "checked. An unchecked region is not a clean one", FailureCause.ENGINE_CRASHED)
    pieces = _piece_lines(ctx, rows)
    for line in pieces:
        logger.info("bodyfit checkmesh evidence: %s", line)
    # WHICH SKEWNESS, CARRIED INTO THE REFUSAL. `checkmesh_why` quotes checkMesh's one
    # `***Max skewness = ...` line, which on a two-region mesh is usually the interface and reads
    # as if it were the region. `interface_skew_why` is the same number split into internal and
    # interface, with the reading of each FAR SIDE this region names a `<mine>_to_<theirs>` patch
    # for beside it, measured on the mesher by `runner` (gates.gate_interface_skew). On a
    # three-region mesh that is one clause per shared surface and not one "other region": the far
    # side is read off the patch names, because picking it by whose maximum is higher named the
    # wrong region on the real wincht run (gates.interface_partners). It is evidence and never a
    # second verdict: it cannot refuse a mesh this gate would have passed, because
    # `INTERFACE_SKEW_BAR` equals the threshold checkMesh already applied.
    skew = [f"{r.get('name')}: {r.get('interface_skew_why')}"
            for r in rows if r.get("interface_skew_why")]
    for line in skew:
        logger.info("bodyfit skewness evidence: %s", line)
    bad = [f"{r.get('name')}: {r.get('checkmesh_why') or 'no verdict recorded'}"
           for r in rows if r.get("checkmesh_verdict") != "passed"]
    if bad:
        return False, refuse("[MESH] " + "; ".join(bad + skew + pieces),
                             FailureCause.MESH_QUALITY)
    return True, ""


def _gate_position(ctx: GateCtx) -> tuple[bool, str]:
    """The measurement that says this mesh is body-fitted, and the whole reason for the route.

    A CUT-CELL MESH OF THE SAME PART FAILS THIS AND PASSES EVERYTHING ELSE. Measured on the first
    customer plate: min cell volume exactly equal to max cell volume - the proof nothing was ever
    snapped - with the wetted wall 2.0951 um off the CAD on average and a p99 of 19.5266 um. The
    same part through this route is 0.0023 um median. Outside the channel the two meshes print
    identical patch areas and identical cell counts, so this gate is where they differ.
    """
    row = _fluid_row(_q(ctx))
    pos = row.get("wall_position") or {}
    if not pos or pos.get("faces") in (None, 0):
        return False, refuse(
            "[GEOMETRY] the wetted wall's distance from the CAD was not measured, so nothing here "
            "shows the walls were snapped onto the part rather than left on the cell lattice - "
            "which is the one thing this route delivers that the cut-cell route does not. "
            + str(pos.get("why") or ""), FailureCause.MESH_QUALITY)
    # BOTH MEASUREMENTS, ONE GATE. The angled-wall verdict is NOT its own GateSpec: on a part
    # whose window is axis-parallel `gate_angle` answers N/A, and `gates.judge` returns False for
    # a roster of nothing but N/A, so a lone gate would refuse every such delivery. Beside the
    # distance it is an extra arm that can only refuse a mesh that flattened a real angle.
    #
    # APPENDED ONLY WHEN MEASURED, and said out loud when it was not. Feeding an absent share to
    # `gate_angle` lands in `_unreadable`, which REFUSES, and that would make a CAD this route
    # could not read into a failed delivery on a path no run has exercised. The measurement's own
    # refusal is carried into the feedback instead, so it is visible without being fatal.
    off = row.get("offaxis") or {}
    _v = [G.gate_position(pos, row.get("cell_m"))]
    if off.get("mesh_pct") is not None and off.get("cad_pct") is not None:
        _v.append(G.gate_angle(float(off["mesh_pct"]), float(off["cad_pct"]),
                               axis_tol_deg=float(off.get("axis_tol_deg")
                                                  or G.ANGLE_AXIS_TOL_DEG)))
    ok, why = _verdicts(*_v)
    if not ok and off.get("mesh_pct") is None:
        _no = off.get("why") or "no reason recorded"
        why += ("; the angled wall was not measured here (" + str(_no) + "), so nothing "
                "judged whether a real angle was flattened")
    if ok:
        return True, ""
    # THE CAUSE TRAVELS, AND IT TRAVELS TWICE: to the customer, as facts, and to the operator, as a
    # log line. Neither read it before.
    #
    # The customer got `_quality`'s generic branch - "its cells are too badly shaped to trust: its
    # cells failed a quality bar this engine requires" - and was then offered "a finer mesh near
    # sharp edges, or fewer boundary layers". Both wrong for a staircase: a staircase is a wall in
    # the wrong PLACE, every cell of it a perfect hexahedron, and no amount of refinement moves a
    # wall onto a surface it is not snapped to. `refuse` took **facts and this call passed none, so
    # `failure_cause` had nothing to render from even though the measurement had already read
    # `offaxis.mesh_pct` 0.0 against `cad_pct` 17.7987.
    #
    # The operator got nothing either: `pipeline/executor` logs `_gate_feedback.splitlines()[0]`
    # truncated to 200 characters, and the angled-wall arm is appended AFTER the wall-position arm
    # in one single line, so "A staircase keeps 0%" fell off the end of every log it was ever in.
    # It is logged here in full, where the verdict is made.
    _facts: dict = {}
    if off.get("mesh_pct") is not None and off.get("cad_pct") is not None:
        _mesh, _cad = float(off["mesh_pct"]), float(off["cad_pct"])
        _facts = {"offaxis_mesh_pct": _mesh, "offaxis_cad_pct": _cad,
                  "axis_tol_deg": float(off.get("axis_tol_deg") or G.ANGLE_AXIS_TOL_DEG)}
        # A STAIRCASE AND A BADLY SHAPED CELL ARE DIFFERENT DEFECTS. The flag is set only when the
        # CAD here has a real angle to flatten (`gate_angle`'s own N/A bar) and the mesh kept less
        # of it than the retention floor allows - i.e. exactly the arm that refused.
        _facts["staircase"] = bool(_cad >= G.ANGLE_MEANINGFUL_PCT
                                   and _mesh < G.ANGLE_RETENTION * _cad)
    logger.warning("bodyfit: wall_position REJECTED the mesh - %s", why)
    return False, refuse(f"[GEOMETRY] {why}", FailureCause.MESH_QUALITY, **_facts)


def _gate_across(ctx: GateCtx) -> tuple[bool, str]:
    q = _q(ctx)
    row = _fluid_row(q)
    # REBUILT WITH EVERY KEY `gates.gate_across` READS. It was three, so the quantisation arm
    # saw no `modes` and refused every real run, and the `all_gaps_off` arm could not fire at all.
    across = {"across": row.get("cells_across"), "median_m": row.get("width_median_m"),
              "cv": row.get("width_cv"), "modes": row.get("width_modes"),
              "all_gaps_off": bool(row.get("width_all_gaps_off")),
              "why": row.get("width_why") or ""}
    cell = row.get("cell_m")
    plan = q.get("plan") or {}
    axis = plan.get("across_axis")
    across_cell = None
    if isinstance(cell, (list, tuple)) and isinstance(axis, int) and 0 <= axis < len(cell):
        across_cell = cell[axis]
    elif isinstance(cell, (list, tuple)) and cell:
        across_cell = min(float(c) for c in cell if c)
    # ONLY THE CELL IS A PRECONDITION. `gates.gate_across` computes the count itself from the
    # median and the measured pitch (`n = med / across_cell_m`) and never reads `across["across"]`,
    # so requiring that field here refused every run on a figure the gate does not use - and
    # nothing in src/ ever filled it. The pitch it divides by genuinely has to be there.
    #
    # AND THIS BRANCH USED TO BE THE VERDICT ON EVERY BODY-FITTED MESH, which made it a refusal
    # dressed as a measurement. The row's `cell_m` came from `measure.cell_from_patch_areas` alone,
    # a LATTICE ruler: it reads a cell exactly when the snap moved nothing and returns None when the
    # wall is actually on the CAD. So on C4h - 0.0027 um area-weighted from the part, Mesh OK on
    # both regions, zero interface faces over the skew bar - this returned UNDER_RESOLVED without
    # `gates.gate_across` ever running, and the same was true of the 10 Dec delivered plate.
    # `measure.delivered_cell` now falls back to the octree area ladder, so the gate reaches its own
    # logic on all ten measured arms and this branch fires only when BOTH rulers refuse, which is a
    # patch that genuinely carries more than one cell size per axis. The reasons from both travel in
    # `cell_why`; `cell_instrument` on the same row names whichever one answered.
    if across_cell is None:
        return False, refuse(
            "[GEOMETRY] the cells across the channel were not measured, so there is no evidence "
            "the flow in it can be resolved. "
            + str((row.get("cell_why") or "")), FailureCause.UNDER_RESOLVED)
    v = G.gate_across(across, float(across_cell))
    ok, why = _verdicts(v)
    return ok, ("" if ok else refuse(f"[GEOMETRY] {why}", FailureCause.UNDER_RESOLVED))


def _gate_conformal(ctx: GateCtx) -> tuple[bool, str]:
    conf = _q(ctx).get("conformal") or {}
    if not conf or conf.get("conformal") is None:
        return False, refuse(
            "[GEOMETRY] the interface between the coolant and the metal was not measured, so "
            "nothing shows heat can cross it. " + str(conf.get("why") or ""),
            FailureCause.REGION_SPLIT)
    v = G.gate_conformal(conf)
    ok, why = _verdicts(v)
    return ok, ("" if ok else refuse(f"[GEOMETRY] {why}", FailureCause.REGION_SPLIT))


def _gate_layers(ctx: GateCtx) -> tuple[bool, str]:
    """Layers, only where they were asked for.

    NOT A GATE ON A RUN THAT ASKED FOR NONE. `gates.gate_layers` takes `requested` and answers N/A
    when it is false, which is the common case: a die is a conduction problem with no boundary
    layer to resolve, and most runs of this route extrude nothing.
    """
    lay = _q(ctx).get("layers") or {}
    requested = int(lay.get("requested") or 0)
    if not requested:
        return True, ""
    zones = list(lay.get("zones") or []) or [""]
    vs = [G.gate_layers(z, bool(lay.get("added")), str(lay.get("why") or ""), requested=True)
          for z in zones]
    ok, why = _verdicts(*vs)
    return ok, ("" if ok else refuse(f"[LAYERS] {why}", FailureCause.MESH_QUALITY))


def _gate_coupled(ctx: GateCtx) -> tuple[bool, str]:
    """The delivered directory is a multi-region OpenFOAM case, not just two meshes in folders.

    `constant/regionProperties` is this engine's deliverable marker AND what makes the case
    openable at all: without it `chtMultiRegionSimpleFoam` has nothing to read, and the customer
    receives two valid meshes they cannot couple. The interface patches have to be `mappedWall`
    with each side naming the other's patch, or the solver treats the coupling as an ordinary wall
    and solves two independent problems that happen to share a surface.
    """
    coupled = _q(ctx).get("coupled") or {}
    marker = ctx.workspace / "constant" / "regionProperties"
    if not marker.exists():
        return False, refuse(
            "[MANIFEST] constant/regionProperties was not written, so the delivered directory is "
            "not a multi-region OpenFOAM case - a solver opening it finds no regions. "
            + str(coupled.get("why") or ""), FailureCause.DELIVERY_FAILED)
    found = list(_q(ctx).get("regions_found") or [])
    mapped = list(coupled.get("mapped_patches") or [])
    # one interface patch per ORDERED pair of regions that share one: with two regions that is two
    want = max(0, len(found) - 1) * 2 if len(found) > 1 else 0
    if want and len(mapped) < want:
        return False, refuse(
            f"[MANIFEST] {len(mapped)} of the {want} interface patches were retyped to mappedWall "
            f"({mapped}), so at least one side of a region interface is still an ordinary wall and "
            f"a solver would treat it as insulated. " + str(coupled.get("why") or ""),
            FailureCause.DELIVERY_FAILED)
    return True, ""


def _gate_named_patches(ctx: GateCtx) -> tuple[bool, str]:
    from meshpipeline.engines.bodyfit.finalize import unreadable_boundaries

    blank = _q(ctx).get("empty_patches") or []
    unread = unreadable_boundaries(blank)
    if unread:
        return False, refuse(
            "[FIDELITY] " + "; ".join(unread) + ". Nothing was asked of the boundary names in that "
            "region, so nothing here proves the inlet, the outlet or any wall the mesh was "
            "supposed to deliver has a surface behind it.", FailureCause.ENGINE_CRASHED)
    if not blank:
        return True, ""
    return False, refuse("[FIDELITY] " + "; ".join(str(x) for x in blank[:6])
                         + ". A name with no faces behind it is not a delivered boundary.",
                         FailureCause.PATCH_NOT_CAPTURED)


def _gate_patch_contract(ctx: GateCtx) -> tuple[bool, str]:
    """The boundaries the user named, delivered under those names.

    THE ENGINE'S OWN BOUNDARIES ARE NOT PART OF IT, and the list of them is short and derivable.
    `blockMesh` writes the domain box as one patch (`dicts.block_mesh`'s `patch` argument,
    `domain_box`), and `splitMeshRegions` writes the interface pair `<a>_to_<b>`. The user cannot
    have approved either: intake offers no role for them. Measured on the cut-cell engine, this
    exact gate refused a correct 279,281,786-cell mesh because intake had approved `wall` and the
    mesh delivered `wall_outer` - 91 minutes of meshing thrown away over a name - so what counts as
    engine-owned here is read off the engine's own record rather than guessed from the name.
    """
    from meshpipeline.engines.contract import check_contract, contract_applicable

    if not contract_applicable(ctx.intake_patches):
        return True, ""
    manifest = ctx.manifest_or_load()
    delivered = manifest.get("patch_types", {}) if isinstance(manifest, dict) else {}
    delivered = {k: v for k, v in delivered.items() if isinstance(k, str) and isinstance(v, str)}
    found = list((manifest.get("quality") or {}).get("regions_found") or [])
    engine_owned = {BLOCK_PATCH}
    for a in found:
        for b in found:
            if a != b:
                engine_owned.add(f"{a}_to_{b}")
    kept = {k: v for k, v in delivered.items() if k not in engine_owned}
    ok, feedback = check_contract(intake_patches=ctx.intake_patches,
                                  manifest_patches=list(kept.keys()),
                                  manifest_patch_types=kept)
    if ok:
        return True, ""
    from meshpipeline.engines.gates import facts_of
    return False, refuse(f"[GROUPS] {feedback}", FailureCause.CONTRACT_MISMATCH,
                         **facts_of(feedback))


BODYFIT_GATES: tuple[GateSpec, ...] = (
    GateSpec(key="stage_exits", check=_gate_stages, section=FailureSection.MESH,
             proves="Every stage of the build ran to completion - nothing was skipped and nothing "
                    "exited on an error",
             cause=FailureCause.ENGINE_CRASHED),
    # THIS SENTENCE IS PUBLISHED AS A PASSED CHECK, which is why it may not say "no illegal
    # faces". `pipeline/executor.py` publishes `proves` with `acheck(..., ok=True)` for every gate
    # that passes and throws the gate's own feedback away, so this string is the WHOLE of what a
    # customer is told about the snap on a sound mesh. It used to read "The snap finished and left
    # no illegal faces behind it" and was published, ticked, on job 743e489f - a mesh snappy's own
    # final block says carries 4,381,369 faces in error. What `gates.gate_snap` actually proves is
    # the attribution: every flagged face accounted for to the check that flagged it, and none in
    # the inverted-cell test or in any other check this gate blocks on.
    #
    # AND IT MAY NOT NAME WHO JUDGES THE REST, because that differs per check and this string is
    # fixed. The first correction of it said the remainder sits "only in a conditioning bar
    # OpenFOAM itself declares advisory", and that was untrue twice over on the branches it
    # covers. `gate_snap` also passes on `skewness` and `non_orthogonality`, which are JUDGED by
    # this mesh's own checkMesh and which the verdict line says so of - the opposite of advisory;
    # `grep -rn skew src/meshpipeline/engines/openfoam_criteria.py` has no match at all, so
    # nothing on this route declares skewness advisory. And "OpenFOAM itself declares" attributed
    # this repo's own call to OpenFOAM: `MIN_FACE_WEIGHT.rationale` ends "Advisory - the FV
    # solvability gate is the hard check", which is Hexera's judgement, not the solver's.
    # Which judge applies to which remaining check is in `gate_snap`'s own verdict line, where it
    # is computed per check (`SNAP_DEFERRED_JUDGES`); this string says only what is true of every
    # pass, and points at that line for the rest.
    GateSpec(key="snapped", check=_gate_snap, section=FailureSection.MESH,
             proves="Every face snappyHexMesh flagged on the finished mesh is accounted for to "
                    "the check that flagged it, and none of them are in the inverted-cell test or "
                    "in any other check this gate refuses a mesh for. Its verdict line names each "
                    "remaining check, its count and who judges it - which is not a claim that it "
                    "flagged none",
             cause=FailureCause.ENGINE_CRASHED),
    GateSpec(key="regions_split", check=_gate_regions, section=FailureSection.MESH,
             proves="Every region your case is made of has its own mesh, and there is no extra one",
             cause=FailureCause.REGION_SPLIT),
    GateSpec(key="checkmesh", check=_gate_checkmesh, section=FailureSection.MESH,
             # WHAT THAT CHECK DOES AND DOES NOT SETTLE. checkMesh counts the separate,
             # face-disconnected pieces a region came out in and flags the count with an asterisk,
             # but it does not fail on it and says nothing about how many there should be - so
             # `Mesh OK.` is printed over a coolant in three pieces (job 743e489f). The count is
             # read here (`_piece_lines`) and reported; the clause below is so that passing this
             # gate is not read as a claim that each region is one connected body.
             proves="OpenFOAM's own mesh checker passed every delivered region, checked by name "
                    "rather than as one merged block - which is its verdict on each region's "
                    "validity, not a count of how many separate pieces that region is in",
             cause=FailureCause.MESH_QUALITY),
    # THIS SENTENCE IS PUBLISHED AS A PASSED CHECK, so it may not name a fit this engine does not
    # declare. It read "which is what makes this mesh body-fitted rather than staircased", and the
    # route delivers a wall on the cell lattice (`spec.delivered_mesh.walls`): a part this gate
    # passes is one whose own walls LIE ON that lattice, which is a wall in the right place and is
    # not a snap. The claim is now the measurement, which is what the gate actually made.
    GateSpec(key="wall_position", check=_gate_position, section=FailureSection.GEOMETRY,
             proves="Your channel walls sit where your CAD surface is, measured as the exact "
                    "distance from each wall face to the part and reported per axis - not assumed "
                    "from the cell size, and not an average that a million tiny faces could carry",
             cause=FailureCause.MESH_QUALITY),
    GateSpec(key="cells_across", check=_gate_across, section=FailureSection.GEOMETRY,
             proves="There are enough cells across your narrowest channel to resolve the flow in "
                    "it, counted by scanning the delivered mesh rather than by dividing a width "
                    "by an edge length",
             cause=FailureCause.UNDER_RESOLVED),
    GateSpec(key="interface", check=_gate_conformal, section=FailureSection.GEOMETRY,
             proves="Heat can cross between the coolant and the metal - the two sides of their "
                    "shared surface are the same faces, by count, by area and by position",
             cause=FailureCause.REGION_SPLIT),
    GateSpec(key="layers", check=_gate_layers, section=FailureSection.LAYERS,
             proves="Where boundary layers were asked for, they were actually extruded",
             cause=FailureCause.MESH_QUALITY),
    GateSpec(key="coupled_case", check=_gate_coupled, section=FailureSection.MANIFEST,
             proves="What you receive is a coupled OpenFOAM case a solver can open, not two "
                    "meshes in separate folders",
             cause=FailureCause.DELIVERY_FAILED),
    GateSpec(key="named_patches", check=_gate_named_patches, section=FailureSection.GROUPS,
             proves="Every boundary you named has a surface behind it in the region that owns it",
             cause=FailureCause.PATCH_NOT_CAPTURED),
    GateSpec(key="patch_contract", check=_gate_patch_contract, section=FailureSection.GROUPS,
             proves="The delivered mesh carries exactly the boundaries you approved at intake",
             cause=FailureCause.CONTRACT_MISMATCH),
)

__all__ = ["BLOCK_PATCH", "BODYFIT_GATES"]
