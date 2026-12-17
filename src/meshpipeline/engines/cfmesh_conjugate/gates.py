# Responsibility: Implement the blocking gates a conjugate (coolant + metal) mesh must pass before review.
# Boundaries: each gate states what it proves in the user's words; every number comes from the manifest finalize wrote.
from __future__ import annotations

import json
import re
from pathlib import Path

import meshpipeline.settings.policy as polcfg
from meshpipeline.contracts.failure_cause import FailureCause
from meshpipeline.engines.cfmesh_conjugate.conjugate import FLUID_REGION, SOLID_REGION
from meshpipeline.engines.checkmesh_record import REGION_WORDS, said, shortfall, verdict_of
from meshpipeline.engines.gates import GateCtx, GateSpec, refuse

#: `regions ( fluid ( fluid ) solid ( solid ) );` - the OpenFOAM multi-region declaration.
_REGIONS_BLOCK = re.compile(r"\bregions\s*\((.*?)\)\s*;", re.S)
_REGION_NAME = re.compile(r"\(([^()]*)\)")

#: The two regions a conjugate case is, and nothing else. A split that produced a third is a
#: refusal inside the mesher, not something that reaches a gate.
DECLARED = (FLUID_REGION, SOLID_REGION)


def _q(ctx: GateCtx) -> dict:
    return (ctx.manifest_or_load().get("quality") or {})


def outer_patch_of(ctx: GateCtx) -> str:
    """What THIS RUN called the part's own outside, off the engine's own record of the name.

    THE ENGINE NAMES IT, SO THE ENGINE IS ASKED. `driver._outer_patch_name` settles the name before
    the surface is written - cfMesh takes a patch's name from the STL solid it came in as - the
    plan carries it to the mesher (`plan.ConjugatePlan.outer_patch`), and `finalize` publishes it
    here as `quality.outer_patch`. Nothing is read off the delivered name or the delivered
    OpenFOAM type: a mesh that renamed a declared port to something wall-shaped must still be
    caught, and keying on `wall_*` or on `type wall` is exactly what would forgive it.

    A BLANK OR ABSENT RECORD IS `conjugate.OUTER_PATCH`, which is not a guess. It is the reading
    `conjugate.is_domain_face` and `render_port_patch_dicts` have always taken of a blank
    `outer_patch` (`outer or OUTER_PATCH`), and it is the only reading available for a manifest
    written before this key existed - job 79e1a3e4's among them. The blank is also what the box
    path records, where the outside is the six BLOCK_FACES and nothing carries this name at all:
    harmless, because the exemption is subtractive over DELIVERED names and a name the mesh does
    not carry can never match one.
    """
    from meshpipeline.engines.cfmesh_conjugate.conjugate import OUTER_PATCH
    return str(_q(ctx).get("outer_patch") or "").strip() or OUTER_PATCH


def engine_own_patches(*, planned, outer: str) -> set[str]:
    """The boundary names THIS ENGINE puts on a conjugate mesh whatever the user asked for.

    The block's six faces, the mouths the plan cut, and the one name the part's own outside wears.
    ONE DEFINITION, because two judges read it: the post-mesh gate below, over the names the mesh
    DELIVERED, and `staged_case.staged_patch_types`, over the names the staged case is about to
    write. A launch check that did not know the outside is engine-owned would refuse every shell
    run in milliseconds, which is worse than the bug it was built for.
    """
    from meshpipeline.engines.cfmesh_conjugate.conjugate import BLOCK_FACES
    own = {str(n).strip() for n in (planned or ()) if str(n).strip()}
    own.update(BLOCK_FACES)
    if str(outer or "").strip():
        own.add(str(outer).strip())
    return own


def patch_contract_verdict(*, intake_patches, patch_types: dict, planned, outer: str,
                           ) -> tuple[bool, str]:
    """Approved == carried, for a patch set in the manifest's own vocabulary: (ok, diagnostic).

    THE SAME JUDGEMENT AT TWO MOMENTS, and it is one function for that reason.
    `_gate_patch_contract` asks it about the mesh that came back; `staged_case.launch_problems`
    asks it about the case that is about to be launched, so a mismatch of this class is refused in
    milliseconds instead of after two hours of meshing. Two copies of this rule would be two ways
    to pass one judge and fail the other, which is a worse product than the bug it was written
    for: the comparator is `contract.check_contract`, already shared by every engine's post-mesh
    gate, and the exemption is `engine_own_patches`.

    THE MOUTHS THIS ENGINE CUT ITSELF, engine-owned exactly as the block's six faces are. A
    mouth is a hole the geometry already has: the engine finds it, names it `mouth_N` by
    position, and delivers it as an unassigned opening (mouths.port_rows). The user cannot have
    approved one, because "opening" is not a role intake offers - and on the job this was
    measured on, the request said in so many words "Do not create inlet or outlet patches".

    READ OFF THE ENGINE'S OWN RECORD OF WHAT IT CUT, never off the delivered type. A cut mouth
    arrives in the manifest as the bare OpenFOAM type `patch`, indistinguishable from a
    declared inlet or outlet, so keying on the type would forgive a port the mesh LOST.
    `quality.port_patches_planned` is the plan's own list of names, so a patch nobody asked for
    and the engine never planned is still an extra and still refused.

    AND NEVER A NAME THE USER ASKED FOR. The exemption is delivered-side and subtractive, so a
    declared name could only ever be hidden BY it; keeping every declared name is what makes it
    unable to lengthen or shorten `missing`. That ordering is ALSO what lets the outer patch wear
    the user's own word for it (driver._outer_patch_name): their word is in `declared`, so it is
    kept and matched rather than exempted, and a mesh that LOST it is still refused.

    ...WHICH IS NOT THE SAME AS COVERING THE SHELL'S OWN NAME, and the gate's own comment used to
    claim it was. When nobody declares a wall, `_outer_patch_name` returns `conjugate.OUTER_PATCH`
    and the part's outside is delivered as `wall_outer` - a name that is neither a BLOCK_FACE nor
    a planned mouth, so nothing here removed it and the gate called the outside of the customer's
    own plate an EXTRA patch they did not ask for.

    MEASURED, job 79e1a3e4 (2026-12-16): the real Corintis cold plate, 7,593.9 s of Celery on an
    n2-highmem-64. Intake approved mouth_1 -> opening and mouth_2 -> opening; the mesh delivered
    BOTH, under exactly those names and types, plus `wall_outer -> wall`. Removing `wall_outer`
    alone makes `check_contract` return True. A correct mesh thrown away over the plate's own
    outside, for the second time (2b72862e was the first, and was read as a naming problem).
    """
    from meshpipeline.engines.contract import check_contract, contract_applicable
    if not contract_applicable(intake_patches):
        return True, ""
    declared = {str(p.get("name") or "").strip() for p in (intake_patches or [])
                if isinstance(p, dict) and p.get("name")}
    own = engine_own_patches(planned=planned, outer=outer)
    kept = {k: v for k, v in (patch_types or {}).items() if k in declared or k not in own}
    return check_contract(intake_patches=intake_patches, manifest_patches=list(kept.keys()),
                          manifest_patch_types=kept)


def region_properties_names(ws: Path) -> list[str] | None:
    p = ws / "constant" / "regionProperties"
    if not p.exists():
        return None
    block = _REGIONS_BLOCK.search(p.read_text(errors="replace"))
    if not block:
        return None
    return [n for group in _REGION_NAME.findall(block.group(1)) for n in group.split()]


def meshed_regions(ws: Path) -> list[str]:
    """The regions that actually have a mesh on disk, by their own polyMesh.

    `constant/<name>/polyMesh/owner` and not the directory: splitMeshRegions makes the directory
    before it writes into it, so a run killed between the two leaves a region that exists and
    holds nothing.

    ...OR a region whose cells are on disk per-rank, which is the same test moved one level
    down. When the chain stays decomposed there is no merged mesh to own an `owner` file, and
    `conjugate._publish_decomposed_boundaries` writes only the patch table - deliberately, since
    describing a mesh is not the same as having one. So the cells are looked for where they
    actually are: EVERY rank must hold `processor*/constant/<name>/polyMesh/owner`.

    EVERY rank, not any. The half-written-region failure this guards against is a run killed
    part way through writing, and a parallel splitMeshRegions writes its ranks independently -
    so "some rank has cells" is exactly the state that must not pass. Requiring all of them
    restores the original guarantee rather than weakening it to fit the new shape.

    ...OR, WHEN THE RANKS ARE NOT HERE, FROM INSIDE THE BUNDLE THAT CARRIES THEM. This gate runs at
    home (pipeline/executor.run_gates) and it was the ONE home-side reader of `processor*`, which is
    why `engines/bundled_delivery` writes a record rather than simply leaving the trees behind: the
    mesher now packs the customer's bundle where the mesh already is, so of job 606af55e's 124 GB
    only about a gigabyte needs to travel. The record is read off the VERIFIED archive's own member
    names, which is a stronger statement than this directory check - a directory holding an `owner`
    file proves the mesher wrote one, while a member inside the bundle proves the customer is
    getting it - and `cells_delivered` answers only while the recorded bundle is still there at its
    recorded size, so a record that outlived its bundle speaks for nothing and this refuses instead.
    """
    base = ws / "constant"
    if not base.is_dir():
        return []
    ranks = sorted((d for d in ws.glob("processor*") if d.is_dir() and d.name[9:].isdigit()),
                   key=lambda d: int(d.name[9:]))
    # THE FILESYSTEM FIRST, ALWAYS. A workspace that still has its own cells is judged on them and
    # nothing about this gate moves; `cells_delivered` is None for every such workspace.
    bundled: dict[str, list[str]] = {}
    every_rank: set[str] = set()
    if not ranks:
        from meshpipeline.engines.bundled_delivery import cells_delivered
        bundled = cells_delivered(ws) or {}
        # EVERY RANK THE BUNDLE KNOWS OF is the union over its regions, computed once. A region
        # listed for some of them and not the others is the half-written state this gate exists to
        # refuse, wherever the cells are read from. A merged delivery records one rank, named "".
        every_rank = {r for names in bundled.values() for r in names}

    def _has_cells(name: str) -> bool:
        if (base / name / "polyMesh" / "owner").is_file():
            return True
        if ranks:
            return all((r / "constant" / name / "polyMesh" / "owner").is_file() for r in ranks)
        return bool(every_rank) and set(bundled.get(name) or ()) == every_rank

    return sorted(d.name for d in base.iterdir()
                  if d.is_dir() and d.name != "polyMesh" and _has_cells(d.name))


def _gate_manifest_valid(ctx: GateCtx) -> tuple[bool, str]:
    ws = Path(ctx.workspace)
    mp = ws / "mesh_manifest.json"
    if not mp.exists() or mp.stat().st_size == 0:
        return False, ("[MANIFEST_VALIDATION_FAILED] mesh_manifest.json missing or empty - the "
                       "conjugate build did not complete")
    try:
        manifest = json.loads(mp.read_text())
    except json.JSONDecodeError as e:
        return False, f"[MANIFEST_VALIDATION_FAILED] mesh_manifest.json is malformed JSON: {e}"
    for key in ("schema_version", "geometry", "patches", "validation"):
        if key not in manifest:
            return False, ("[MANIFEST_VALIDATION_FAILED] mesh_manifest.json missing required "
                           f"key: {key}")
    names = region_properties_names(ws)
    if not names:
        return False, refuse(
            "[MANIFEST_VALIDATION_FAILED] constant/regionProperties is missing or declares no "
            "regions - the case is not a coupled case, whatever else is in it.",
            FailureCause.REGION_SPLIT)
    present = meshed_regions(ws)
    if sorted(names) != present:
        return False, refuse(
            "[MANIFEST_VALIDATION_FAILED] constant/regionProperties does not match the delivered "
            f"region meshes - declared {sorted(names)}, meshed {present}.",
            FailureCause.REGION_SPLIT)
    q = manifest.get("quality") or {}
    if q.get("fatal"):
        return False, refuse(f"[MANIFEST_VALIDATION_FAILED] fatal mesh defects: {q['fatal']}",
                             FailureCause.MESH_QUALITY, fatal=list(q["fatal"]))
    n = int(manifest.get("cell_count") or 0)
    if n and n > polcfg.CELL_HARD_LIMIT:
        return False, refuse(
            f"mesh_manifest.json: total cell_count={n:,} exceeds the compute budget "
            f"({polcfg.CELL_HARD_LIMIT:,}).", FailureCause.CELL_BUDGET,
            cells=n, limit=int(polcfg.CELL_HARD_LIMIT))
    return True, ""


def _gate_quality_floor(ctx: GateCtx) -> tuple[bool, str]:
    # This engine's own declared criteria (engines/cfmesh_conjugate/criteria.py); no new bars here.
    from meshpipeline.engines.quality_criteria import gate_declared_criteria
    return gate_declared_criteria("cfmesh_conjugate", ctx.manifest_or_load())


def _gate_regions(ctx: GateCtx) -> tuple[bool, str]:
    q = _q(ctx)
    missing = q.get("regions_missing") or []
    if missing:
        return False, refuse(
            f"[REGION_SPLIT_FAILED] the case has no {missing} region. A conjugate mesh is the "
            "coolant and the metal, each as its own mesh; one of them is not there.",
            FailureCause.REGION_SPLIT)
    undeclared = q.get("regions_undeclared") or []
    if undeclared:
        return False, refuse(
            f"[REGION_SPLIT_FAILED] the split produced {undeclared} as well as the coolant and "
            "the metal. More than two regions means the coolant was cut into disconnected pieces "
            "or the metal was, and neither is the part that was sent.",
            FailureCause.REGION_SPLIT)
    rows = q.get("regions") or []
    empty = [r.get("name") for r in rows if not int(r.get("cells") or 0) > 0]
    if empty:
        return False, refuse(f"[REGION_SPLIT_FAILED] the {empty} region holds no cells.",
                             FailureCause.REGION_SPLIT)
    return True, ""


def _gate_interface(ctx: GateCtx) -> tuple[bool, str]:
    """The coupling, which is the whole point of a conjugate mesh.

    BOTH SIDES MUST BE THE SAME NUMBER. The split cuts along faces that already existed in one
    mesh, so the coolant's side of the interface and the metal's side are the same surface -
    measured at 93,600 faces each on the unit cell. If they differ, the solver has nowhere to map
    the heat across and the two regions are solved as if they never touched.
    """
    q = _q(ctx)
    fluid = int(q.get("interface_faces_fluid") or 0)
    solid = int(q.get("interface_faces_solid") or 0)
    if fluid > 0 and fluid == solid:
        return True, ""
    if fluid == 0 and solid == 0:
        return False, refuse(
            "[INTERFACE_NON_CONFORMAL] the coolant and the metal share no faces at all: there is "
            "no surface for heat to cross, so nothing couples them.", FailureCause.REGION_SPLIT)
    return False, refuse(
        f"[INTERFACE_NON_CONFORMAL] the coolant's side of the interface has {fluid:,} faces and "
        f"the metal's has {solid:,}. They are the same surface and must carry the same faces.",
        FailureCause.REGION_SPLIT)


def _gate_coolant_volume(ctx: GateCtx) -> tuple[bool, str]:
    """The meshed coolant against the CAD it was cut out of.

    THIS IS THE GATE THIS ENGINE STANDS ON. The mesh is cut out of a block by tagging cells, so
    the one way it can be wrong without being broken is tagging the wrong ones - and a mesh that
    tagged the wrong cells is a perfectly valid mesh of the wrong part. checkMesh passes it.
    `splitMeshRegions` passes it. Measured on purpose: the unit cell meshed with its coolant
    surface wound inside-out came out 95.16% wrong by volume with checkMesh reporting "Mesh OK".

    The bar is the staircase error for the resolution used, with a margin (plan._tolerance),
    because a cut-cell mesh genuinely does not enclose the CAD's volume exactly and the expected
    disagreement is measured (engines/staircase_error). What is not expected is a part-sized
    disagreement.
    """
    q = _q(ctx)
    expected = float(q.get("coolant_expected_m3") or 0.0)
    if expected <= 0.0:
        return False, refuse(
            "[FIDELITY] the case carries no coolant volume from the CAD to compare the mesh "
            "against, so nothing proves the mesh enclosed the coolant rather than the metal.",
            FailureCause.ENGINE_CRASHED)
    err = q.get("coolant_error_pct")
    tol = float(q.get("coolant_tol_pct") or 0.0)
    if err is None:
        return False, refuse("[FIDELITY] the coolant's meshed volume was not measured.",
                             FailureCause.ENGINE_CRASHED)
    if float(err) <= tol:
        return True, ""
    meshed = float(q.get("coolant_volume_m3") or 0.0)
    return False, refuse(
        f"[FIDELITY] the meshed coolant is {meshed * 1e9:.5g} mm3 against the CAD's "
        f"{expected * 1e9:.5g} mm3, which is {float(err):.2f}% out where this resolution allows "
        f"{tol:.2f}%. A mesh this far from the part's own coolant has taken in metal or left out "
        "passage, and it is a valid mesh of something that was not sent.",
        FailureCause.MESH_QUALITY)


def _gate_coolant_pieces(ctx: GateCtx) -> tuple[bool, str]:
    """As many pieces of coolant as the part has passages.

    A SECOND, INDEPENDENT READING of the same question the volume gate asks, and it catches what
    the volume cannot: a mesh that found the right total volume in the wrong number of places. One
    network meshed as two disconnected halves has lost the slot that joins them.

    AND IT NAMES NO CAUSE. This sentence - the one a customer actually reads - used to end
    "Passages that should join have been cut apart by the mesh.", which the gate never measures
    and which was false on the part it was written against: the four extra pieces were 247.998 mm3
    of bulk METAL the inside/outside test had tagged as coolant, not a severed passage, and three
    of them were a single cell. The sizes say which of the two to look at first, so the sizes are
    what it hands over. [[project-corintis-island-diagnosis]]

    AN UNDECLARED EXPECTATION IS NOT A PASS, and until this it was: `want <= 0` returned True, so
    this gate published its own `proves` line - "The coolant is in as many connected pieces as
    your part has passages - nothing joined that should not be, nothing cut that should not be" -
    as a tick on the customer's list of checks their mesh survived, on a run where no count had
    been compared with anything. `_gate_coolant_volume` above already refuses the same absence of
    the same part's figures, and that gate and this one are the two readings of one question.
    `finalize.pieces_unjudged` is the single spelling of the test, shared with the manifest's
    `coolant_pieces_unjudged` row so the refusal and the report card cannot drift apart.
    """
    from meshpipeline.engines.cfmesh_conjugate.conjugate import piece_sizes_said
    from meshpipeline.engines.cfmesh_conjugate.finalize import pieces_unjudged

    q = _q(ctx)
    unjudged = pieces_unjudged(q)
    if unjudged:
        return False, refuse(
            "[FIDELITY] nothing in this case says how many passages the part has, so the coolant's "
            f"{int(q.get('coolant_pieces') or 0)} piece(s) were compared against nothing: the one "
            "defect this reading exists to catch - the right total volume found in the wrong "
            f"number of places - was not looked for. Not judged: {unjudged[0]}.",
            FailureCause.ENGINE_CRASHED)
    want = int(q.get("coolant_pieces_expected") or 0)
    got = int(q.get("coolant_pieces") or 0)
    if got == want:
        return True, ""
    more = ("Two different things arrive here looking the same and the count cannot separate "
            "them: passages that should join and were cut apart, or cells tagged as coolant that "
            "are not coolant."
            if got > want else
            "Passages that are separate in the part have been merged.")
    return False, refuse(
        f"[REGION_SPLIT_FAILED] the coolant came out as {got} separate piece(s) where the part's "
        f"own geometry has {want}. {piece_sizes_said(q.get('coolant_piece_cells'))} {more}",
        FailureCause.REGION_SPLIT)


def _gate_named_patches(ctx: GateCtx) -> tuple[bool, str]:
    """Every named boundary has faces in the region that owns it.

    READ PER REGION, never off constant/polyMesh. The pre-split mesh survives the split at the
    root with every patch carrying the two regions' faces added together - ymin has 532 at the
    root, which is the coolant's 128 plus the metal's 404 - so a check there sees every patch
    populated even when the coolant never reaches the face the customer named as its inlet.

    AND A REGION NOBODY COULD READ IS NOT "EVERY NAME HAS A SURFACE", which is what this gate used
    to make of it. `finalize._region_boundary` returned [] for a missing or unparseable boundary
    file exactly as it did for a clean one, `empty_patches` therefore came back [], and `not blank`
    passed - so the one thing this gate exists to prove was reported as proved on a region whose
    patch table had never been opened. Those cases now arrive as their own sentence in the same
    list (`finalize.BOUNDARY_UNREADABLE`), and they get their own refusal here because the
    reader's next move is different: a patch with no faces is a geometry or naming question, and
    an unreadable boundary file is a delivery question.
    """
    from meshpipeline.engines.cfmesh_conjugate.finalize import unreadable_boundaries

    blank = _q(ctx).get("empty_patches") or []
    # THE ABSENCES FIRST. A case with both - a region that could not be read AND a named patch
    # with no faces in the region that could - must say the unreadable one, because the other
    # list is then a verdict on one region out of two.
    unread = unreadable_boundaries(blank)
    if unread:
        return False, refuse(
            "[FIDELITY] " + "; ".join(unread) + ". Nothing was asked of the boundary names in "
            "that region, so nothing here proves the inlet, the outlet or any wall the mesh was "
            "supposed to deliver has a surface behind it.", FailureCause.ENGINE_CRASHED)
    if not blank:
        return True, ""
    return False, refuse(
        f"[CONTRACT_MISMATCH] {blank} came out of the split with no faces. The name is there and "
        "there is no surface behind it, so nothing can be applied to it: the coolant does not "
        "reach the face it was named on.", FailureCause.CONTRACT_MISMATCH)


def _gate_flowable(ctx: GateCtx) -> tuple[bool, str]:
    """A DECLARED inlet and outlet have faces behind them, and nothing is asked when none was.

    TWO WAYS TO PASS AND ONLY ONE OF THEM MEASURES ANYTHING, which is why `_says_flowable`
    and not a fixed sentence says what a pass here proved. This summary line read "The
    coolant has a way in and a way out, with faces behind both", which is the measured
    branch only - and was published as a tick on a part that declared no port at all.

    THE FIRST THING A SOLVE NEEDS, and nothing in this row measured it. `ConjugateReport.flowable`
    has existed since the engine was written and no gate read it, so a sealed coolant cleared all
    eight mesh gates and was then refused for a patch-name contract mismatch - a true statement
    that sends the reader to the wrong lever. With no inlet and no outlet nothing fixes the
    pressure, the matrix is singular, and the solve dies in the preconditioner; the sealed Murray
    tree is the part that demonstrated it.

    A SEALED PART IS STILL A LEGAL PLAN, which is why this turns on whether ports were DECLARED.
    `murray.py` builds a tree sealed inside the metal on purpose and it is the hardest topology in
    the corpus; refusing it would throw away a good test article. What is refused is a part that
    asked for an inlet and an outlet and did not get them - the name is there and there is no
    surface behind it.
    """
    q = _q(ctx)
    if not q.get("coolant_ports_declared"):
        return True, ""
    if q.get("coolant_flowable"):
        return True, ""
    missing = [n for n, k in (("inlet", "coolant_inlet_faces"),
                              ("outlet", "coolant_outlet_faces"))
               if not int(q.get(k) or 0)]
    return False, refuse(
        f"[REGION_SPLIT] the coolant has no {' and no '.join(missing)}: "
        f"inlet {int(q.get('coolant_inlet_faces') or 0)} faces, "
        f"outlet {int(q.get('coolant_outlet_faces') or 0)} faces. Nothing fixes the pressure in a "
        "sealed region, so this mesh cannot be solved whatever its quality.",
        FailureCause.REGION_SPLIT)


def _gate_patch_contract(ctx: GateCtx) -> tuple[bool, str]:
    """The boundaries the user named, delivered under those names.

    THE PART'S OWN OUTSIDE IS NOT PART OF IT, and this is the one place in the row where that had
    to be decided. A conjugate mesh fills ONE manifold volume and cuts the regions out of it
    afterwards, so the metal comes back wearing its own exterior whatever the user asked for - it
    is the outside of their plate, and it is a real boundary that a solve will put ambient
    convection on. What the user names at intake is the PORTS: where the coolant goes in and comes
    out. Measured on the manifold plate: the contract was coolant_in and coolant_out, the mesh
    delivered those two plus xmin, xmax, zmin and zmax, and the contract gate refused a mesh that
    had done exactly what was asked.

    A face the user named carries THEIR name, because renameBoundary put it there before the
    split (cfmesh_conjugate/conjugate.render_meshdict). A face still called xmin is one the engine
    named, and it is engine-owned in the same way the fluid_to_solid interface is.

    THE OUTSIDE IS ONE FACE OR SIX, AND BOTH HAVE TO BE EXEMPT. BLOCK_FACES is the box path, where
    the engine fills the cuboid round the part and the exterior arrives as the six named solids of
    `conjugate.block_surface_stl`. On the SHELL path (`conjugate.use_shell_domain`, taken whenever
    the part is worth less than BOX_WORTH_KEEPING of its own box - which the customer cold plate
    is) the mesher fills the part itself, its exterior is ONE surface, and it arrives under the one
    name `driver._outer_patch_name` chose. This function listed only the six, and this docstring
    claimed the subtractive filter covered the shell's one as well - it does not, and
    `patch_contract_verdict` has the run that proved it. `outer_patch_of` is now asked, so the
    exemption follows the name the engine recorded instead of a list that never had it.

    THE RULE ITSELF IS NOT HERE, and this function is now only the manifest's reader. It lives in
    `patch_contract_verdict`, which `staged_case.launch_problems` asks the same question of before
    the mesher starts: one comparator, two moments, so there is no way to pass one and fail the
    other.
    """
    manifest = ctx.manifest_or_load()
    delivered = manifest.get("patch_types", {}) if isinstance(manifest, dict) else {}
    delivered = {k: v for k, v in delivered.items() if isinstance(k, str) and isinstance(v, str)}
    ok, diag = patch_contract_verdict(
        intake_patches=ctx.intake_patches, patch_types=delivered,
        planned=_q(ctx).get("port_patches_planned") or (), outer=outer_patch_of(ctx))
    if ok:
        return True, ""
    from meshpipeline.engines.gates import facts_of
    return False, refuse(str(diag), FailureCause.CONTRACT_MISMATCH, **facts_of(diag))


def checkmesh_shortfall(ctx: GateCtx) -> dict | None:
    """What checkMesh held against the delivered mesh, or None when it held nothing it published.

    ONE READER AND ONE WORDING, SHARED WITH THE DELIVERED RECORD. `engines/checkmesh_record` is
    also what `application/final_result` reads to author the delivery's caveat, and `REGION_WORDS`
    is imported from there rather than copied - so the tick on the page and the caveat on the
    record can neither disagree about one mesh nor rename its regions two different ways.
    """
    return shortfall(_q(ctx), words=REGION_WORDS)


#: What `quality_floor` ACTUALLY establishes, said in the engineer's words. The bars are this
#: engine's own declared gating criteria (cfmesh_conjugate/criteria.py) and the only HARD one over
#: mesh quality is FATAL_TOPOLOGY: non-orthogonality, skewness, interpolation weight and volume
#: ratio are all declared `gating=False`, and checkMesh's own verdict is not a criterion at all.
_FLOOR_CHECKED = ("neither the coolant nor the metal has a fatal topology defect, and every bar "
                  "this engine gates on - the coolant's volume and piece count, the interface, "
                  "the regions and the named boundaries - is clear")


def _says_quality_floor(ctx: GateCtx) -> str:
    """What this gate's PASS means on THIS mesh, which is not what one fixed sentence can say.

    THE SENTENCE IT REPLACES CLAIMED THE WHOLE OF MESH QUALITY. "Both the coolant and the metal
    clear the quality bars this engine requires" went on the page for job 79e1a3e4's 279,286,964-
    cell Corintis plate - eight rows above that run's refusal - over a manifest of its own carrying
    `checkmesh_verdict: "failed"`, `mesh_ok: false` and ten named failed checks: 1,339,131 concave
    cells, 71,529 of small determinant and 82,041 faces of small interpolation weight in the
    coolant, 401 concave and 16,464 of small determinant in the metal. Every one of those is under
    an ADVISORY criterion here, so the gate was right to pass and the sentence was wrong to be
    affirmative. [[project-corintis-delivered-20261204]]

    NO BAR IS ADDED AND NONE IS MOVED. Nobody has measured a mesh-quality production limit for
    this engine, and a bar drawn today would refuse meshes already delivered - so the verdict is
    REPORTED. This function changes what the tick says and nothing about what the gate decides.
    """
    verdict = verdict_of(_q(ctx))
    record = checkmesh_shortfall(ctx)
    if record is not None:
        # THE SHORTFALL FIRST, because a reader skims the first clause. What passed is said after
        # it, and what passed is real.
        # ...AND IT IS A SENTENCE EVEN WHEN NOTHING NAMED THE CHECKS. `said` is "" for a failed
        # verdict with no *** lines behind it, which `conjugate.checkmesh_verdict` reaches from the
        # failed-check COUNT alone (the count and the lines are two independent readings of one
        # log, and that file says so where it parses them). That published "checkMesh failed , and
        # no bar this engine gates on refuses that"; `final_result._mesh_quality_lines` already
        # spells the same case out, and the tick must not read worse than the record.
        what = said(record)
        return (f"checkMesh failed {what if what else 'checks of its own on this mesh'}, and no "
                f"bar this engine gates on refuses that - what is established here is that "
                f"{_FLOOR_CHECKED}")
    if verdict is None:
        return (f"On this mesh {_FLOOR_CHECKED} - but checkMesh published no verdict on at least "
                "one region, so nothing here says it passed its own checks")
    return (f"On this mesh {_FLOOR_CHECKED}, and checkMesh reported Mesh OK on both regions"
            if verdict == "ok" else
            f"On this mesh {_FLOOR_CHECKED}, and checkMesh reported {verdict!r} on it")


def _says_flowable(ctx: GateCtx) -> str:
    """Which of the two ways this gate passes, because they are not the same statement.

    IT PASSES WITHOUT MEASURING WHENEVER NOBODY DECLARED A PORT, and that branch published "The
    coolant has a way in and a way out, with faces behind both" - on job 79e1a3e4, whose manifest
    records `coolant_flowable: false`, `coolant_inlet_faces: 0` and `coolant_outlet_faces: 0`.

    AND `coolant_flowable: false` THERE DOES NOT MEAN SEALED. Its producer
    (`finalize.quality_of`) counts the faces behind the inlet and outlet the PORT PLAN named, and
    that plan named neither: `report["ports"]` is None because the customer declared both of their
    openings as `opening` and `mouths.port_rows` names no end when no role was declared. The
    coolant is in fact open - `patch_face_counts` gives mouth_1 1,365 faces and mouth_2 1,394, and
    constant/fluid/polyMesh/boundary carries both - so the flag was a conjunction over an absent
    input, published as a definite False. `finalize` now leaves it ABSENT in that case, which is
    this codebase's own standing rule for a reading nobody took, and this says which case it was.
    """
    q = _q(ctx)
    if not q.get("coolant_ports_declared"):
        return ("Nothing declared an inlet or an outlet for this coolant, so no way in and no way "
                "out was looked for - the openings this engine cut are delivered as named, "
                "unassigned patches for a solver setup to take up")
    return (f"The coolant has a way in and a way out, with faces behind both - "
            f"{int(q.get('coolant_inlet_faces') or 0):,} on the inlet and "
            f"{int(q.get('coolant_outlet_faces') or 0):,} on the outlet")


CONJUGATE_GATES: tuple[GateSpec, ...] = (
    GateSpec(key="manifest_valid", check=_gate_manifest_valid, section="MANIFEST",
             proves="The coupled case is sound - both regions declared and meshed, no fatal "
                    "defects, inside the cell budget",
             cause=FailureCause.ENGINE_CRASHED),
    GateSpec(key="quality_floor", check=_gate_quality_floor, section="MESH",
             # NOT "both regions clear the quality bars": the bars it gates on are this engine's
             # own declared gating criteria, and over mesh quality that is FATAL_TOPOLOGY alone.
             # What the run's own checkMesh said rides in `says` (_says_quality_floor), because it
             # is a different sentence on a mesh that failed five checks per region.
             proves="Neither the coolant nor the metal has a fatal topology defect, and every bar "
                    "this engine gates on is clear - with checkMesh's own verdict said beside it",
             says=_says_quality_floor,
             cause=FailureCause.MESH_QUALITY),
    GateSpec(key="coolant_volume", check=_gate_coolant_volume, section="GEOMETRY",
             proves="The meshed coolant is the coolant in your CAD, to the accuracy this "
                    "resolution buys",
             cause=FailureCause.MESH_QUALITY),
    GateSpec(key="coolant_pieces", check=_gate_coolant_pieces, section="GEOMETRY",
             proves="The coolant is in as many connected pieces as your part has passages - "
                    "nothing joined that should not be, nothing cut that should not be",
             cause=FailureCause.REGION_SPLIT),
    GateSpec(key="regions_split", check=_gate_regions, section="MESH",
             proves="The coolant and the metal each have their own mesh, and there is no third "
                    "region",
             cause=FailureCause.REGION_SPLIT),
    GateSpec(key="interface", check=_gate_interface, section="GEOMETRY",
             proves="Heat can cross between the coolant and the metal - the two sides of their "
                    "shared surface carry the same faces",
             cause=FailureCause.REGION_SPLIT),
    GateSpec(key="flowable", check=_gate_flowable, section="GEOMETRY",
             # TWO WAYS TO PASS AND ONLY ONE OF THEM MEASURED ANYTHING (_says_flowable): this
             # sentence is the measured one, and a part that declared no port gets its own.
             proves="The coolant has a way in and a way out, with faces behind both - without "
                    "them nothing fixes the pressure and no solver will run",
             says=_says_flowable,
             cause=FailureCause.REGION_SPLIT),
    GateSpec(key="named_patches", check=_gate_named_patches, section="GROUPS",
             proves="Every boundary you named has a surface behind it in the region that owns it",
             cause=FailureCause.CONTRACT_MISMATCH),
    GateSpec(key="patch_contract", check=_gate_patch_contract, section="GROUPS",
             proves="The delivered mesh carries exactly the boundaries you approved at intake",
             cause=FailureCause.CONTRACT_MISMATCH),
)

__all__ = ["CONJUGATE_GATES", "DECLARED", "REGION_WORDS", "checkmesh_shortfall",
           "engine_own_patches", "meshed_regions", "outer_patch_of", "patch_contract_verdict",
           "region_properties_names"]
