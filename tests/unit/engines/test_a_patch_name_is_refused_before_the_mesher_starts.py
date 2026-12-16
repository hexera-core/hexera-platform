# Responsibility: Verify the pre-flight reads a STAGED conjugate case into the boundary it will deliver, and reaches the same verdict the post-mesh gate reaches on the mesh that case produces.
# Boundaries: the prediction and the agreement. What the part's outside is CALLED belongs to
# test_the_parts_outside_wears_the_name_the_user_gave_it.py; the delivered-side exemption belongs
# to test_the_plates_own_outside_is_not_an_extra_patch.py.
#
# THE RUN THIS FILE EXISTS FOR. Job 79e1a3e4-c6d2-4aa6-b6e5-bd9403126d4a, engine cfmesh_conjugate,
# the real Corintis cold plate (ColdPlateAssembly_CLEAN.step) driven end to end as a customer on
# 2026-12-16. Upload 12:33:05Z, the mesher 7,344.6 s, upload to verdict 8,070.9 s - and the verdict
# was a REFUSAL by the post-mesh `patch_contract` gate, over `wall_outer`, the plate's own skin.
#
# `case_contract.launch_check` runs before EVERY native mesher launch and exists for exactly that
# class of defect. It never judged this engine: `_READERS` held snappy, cfmesh, gmsh and vmtk, and
# the note beside it said a multi-region case's "user boundaries cannot be read from the dicts
# beforehand". They can. `constant/triSurface/block.stl` IS the surface cfMesh fills and cfMesh
# takes a patch's name from the STL solid it came in as; `conjugate_plan.json` carries the
# renameBoundary rows, the mouths to cut and the outer patch's name. Both are written by the host
# before the run and both are in this engine's own RunPolicy.required_files.
#
# MEASURED ON THAT JOB'S OWN STAGED CASE, read in place out of the worker's workspace volume
# (7,100,532 bytes of block.stl, the plan byte for byte), both judges on six perturbations:
#   as staged / as delivered                   launch PASS                       post-mesh PASS
#   intake names 'wall', plan records none     launch REFUSE (MISSING wall)      post-mesh REFUSE
#   ...and the engine carries it to the STL    launch PASS                       post-mesh PASS
#   engine_own_patches drops the outside       launch REFUSE (EXTRA wall_outer)  post-mesh REFUSE
#   the plan renames mouth_2 -> mouth_two      launch REFUSE (MISSING mouth_2)   post-mesh REFUSE
#   the plan cuts no mouth_2 at all            launch REFUSE (MISSING mouth_2)   post-mesh REFUSE
# No row disagrees, and the launch verdict took 28-34 ms against 7,344.6 s of mesher.
from __future__ import annotations

import json

import pytest

from meshpipeline.engines import case_contract as CC
from meshpipeline.engines.cfmesh_conjugate import gates as G
from meshpipeline.engines.cfmesh_conjugate import plan as PL
from meshpipeline.engines.cfmesh_conjugate import staged_case as SC
from meshpipeline.engines.cfmesh_conjugate.conjugate import BLOCK_FACES, OUTER_PATCH
from meshpipeline.engines.gates import GateCtx

#: chat_sessions.intake_patches for session 77172cfa, and port_declaration.json byte for byte.
JOB_INTAKE = [{"name": "mouth_1", "type": "opening"}, {"name": "mouth_2", "type": "opening"}]

#: conjugate_plan.json's own port_patches, in the plan's order. mouth_3 is the 11.8 mm lid port,
#: which is blind: the plan cuts it and createPatch drops it.
JOB_PORTS = [
    {"name": "mouth_3", "type": "wall", "face": OUTER_PATCH, "declared": True,
     "diameter_m": 0.0118, "centre_m": [0.065923414495, 0.033446178113, 0.07540532726]},
    {"name": "mouth_1", "type": "opening", "face": OUTER_PATCH, "declared": True,
     "diameter_m": 0.008, "centre_m": [0.099881949608, 0.054681178113, 0.043305688999]},
    {"name": "mouth_2", "type": "opening", "face": OUTER_PATCH, "declared": True,
     "diameter_m": 0.008, "centre_m": [0.089339605589, 0.054681178113, 0.077388253039]},
]

#: mesh_manifest.patch_types as the delivered mesh carried it. The polyMesh behind it is
#: fluid = fluid_to_solid(mappedWall) + mouth_1(patch) + mouth_2(patch),
#: solid = wall_outer(wall) + solid_to_fluid(mappedWall).
JOB_DELIVERED = {"mouth_1": "opening", "mouth_2": "opening", "wall_outer": "wall"}


def _stl(path, solids) -> None:
    """An ASCII STL of one degenerate facet per named solid - the shape `stl_solid_names` reads.

    The real `block.stl` is 7,100,532 bytes of the plate's own skin under one `solid wall_outer`;
    what the reader takes off it is the solid names and nothing else.
    """
    out = []
    for name in solids:
        out.append(f"solid {name}\n  facet normal 0 0 0\n    outer loop\n")
        out += [f"      vertex {k} 0 0\n" for k in range(3)]
        out.append(f"    endloop\n  endfacet\nendsolid {name}\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(out), encoding="utf-8")


def stage(tmp_path, *, solids=(OUTER_PATCH,), ports=JOB_PORTS, outer="", patch_names=None,
          contract=JOB_INTAKE):
    """Job 79e1a3e4's staged case, in the three files the launch check reads."""
    plan = PL.ConjugatePlan(
        background_cell_m=0.0004025248, levels=1, expect_fluid_volume_m3=5.3661786893e-05,
        expect_fluid_pieces=2, volume_tol=0.05, narrowest_m=9.82422e-05, cells_across=10,
        cells_across_passage_m=0.002112337225, ranks=8, layers=3, merge_regions=False,
        outer_patch=outer, patch_names=patch_names,
        port_patches=tuple(dict(p) for p in ports))
    PL.write_plan(tmp_path, plan)
    _stl(tmp_path / PL.BLOCK_STL, solids)
    if contract is not None:
        (tmp_path / "patches_contract.txt").write_text(
            "Patches:\n" + "\n".join(f"  • {p['name']}  →  type {p['type']}"
                                     for p in contract), encoding="utf-8")
    return tmp_path


def post_mesh(tmp_path, delivered, contract, *, planned=None, outer=None) -> tuple[bool, str]:
    """`gates._gate_patch_contract`, on the mesh a staged case produced."""
    quality: dict = {"port_patches_planned":
                     [p["name"] for p in JOB_PORTS] if planned is None else list(planned)}
    if outer is not None:
        quality["outer_patch"] = outer
    spec = next(g for g in G.CONJUGATE_GATES if g.key == "patch_contract")
    ok, said = spec.check(GateCtx(workspace=tmp_path, engine="cfmesh_conjugate",
                                  intake_patches=list(contract),
                                  manifest={"schema_version": "2.1",
                                            "patch_types": dict(delivered), "quality": quality}))
    return ok, str(said)


# ---- the pre-flight covers this engine at all ------------------------------------------------

def test_the_preflight_judges_this_engine(tmp_path):
    """IT DID NOT, AND THAT IS THE WHOLE DEFECT. A reader that returns None is an engine waved
    through: `check` answers ([], None) and `launch_check` lets any case run."""
    assert "cfmesh_conjugate" in CC._READERS
    case = CC.read_case_boundary(stage(tmp_path), "cfmesh_conjugate")
    assert case is not None, "the conjugate case is readable before the mesher starts"
    assert case.judge is not None, "and it is judged by the engine's own gate, not by `compare`"


def test_the_engine_name_is_the_one_the_run_seam_passes(tmp_path):
    """The reader is keyed on the string `contracts/mesh_execution.run_mesh` is actually given.
    A reader filed under any other spelling is a reader nothing calls."""
    from meshpipeline.engines.cfmesh_conjugate.adapter import ENGINE

    assert ENGINE.name in CC._READERS
    assert CC.read_case_boundary(stage(tmp_path), ENGINE.name) is not None


# ---- what the staged case will deliver ---------------------------------------------------------

def test_the_reader_predicts_the_patch_set_the_mesh_came_back_with(tmp_path):
    """THE PREDICTION AGAINST THE ARTIFACT. Job 79e1a3e4 delivered mouth_1, mouth_2 and
    wall_outer; the staged case predicts those three plus mouth_3, the blind lid port the plan cut
    and createPatch dropped. Over-predicting a dropped mouth is safe - it is engine-owned either
    way - and under-predicting a name would be a false MISSING against the customer's own CAD."""
    types, planned, outer = SC.staged_patch_types(stage(tmp_path), JOB_INTAKE)
    assert types == {**JOB_DELIVERED, "mouth_3": "wall"}
    assert set(JOB_DELIVERED) <= set(types)
    assert planned == ["mouth_3", "mouth_1", "mouth_2"]
    assert outer == OUTER_PATCH


def test_an_opening_is_predicted_as_an_opening_and_not_as_a_bare_patch(tmp_path):
    """THE TWO VOCABULARIES HAVE TO MEET THE SAME WAY ON BOTH SIDES. A cut mouth is written as
    OpenFOAM `type patch` and the delivered manifest reports it under the DECLARED role
    (`finalize.role_of`: an inlet and an outlet are both `patch`, so the role is echoed). A
    prediction that mapped `patch` to "patch" would refuse every run with a named opening for a
    TYPE MISMATCH that is not there - measured while building this, on this job's own case."""
    types, _planned, _outer = SC.staged_patch_types(stage(tmp_path), JOB_INTAKE)
    assert types["mouth_1"] == "opening" and types["mouth_2"] == "opening"
    # ...and the declaration is an ARGUMENT for exactly that reason: read it twice and the two
    # readings can differ
    bare, _p, _o = SC.staged_patch_types(stage(tmp_path), [])
    assert bare["mouth_1"] == "patch", "with no declaration a cut mouth is a bare patch"


def test_the_outside_is_predicted_as_a_wall(tmp_path):
    """cfMesh gives a patch nothing renamed `type wall`, measured on this job's own chain
    (createPatch.log: "Removed zero-sized patch wall_outer type wall at position 0", on the fluid
    region, after the split and before any layer pass). It matters because a customer who NAMES
    the outside has that name compared on its type as well."""
    types, _planned, _outer = SC.staged_patch_types(stage(tmp_path), JOB_INTAKE)
    assert types[OUTER_PATCH] == "wall"
    assert SC.CFMESH_DEFAULT_TYPE == "wall"


# ---- the job as it ran -------------------------------------------------------------------------

def test_the_case_job_79e1a3e4_staged_is_let_through(tmp_path):
    """THE FALSE-REFUSAL CHECK, AND IT COMES FIRST. A launch reader that does not know the
    plate's own outside is engine-owned refuses every shell run in milliseconds, which is worse
    than the two hours it was built to save."""
    ws = stage(tmp_path)
    assert SC.launch_problems(ws, JOB_INTAKE) == []
    assert CC.check(ws, "cfmesh_conjugate")[0] == []
    assert CC.launch_check(ws, "cfmesh_conjugate") is None
    assert not (ws / CC.REFUSAL_FACT).exists()
    # ...and the mesh that case produced passes the post-mesh gate too
    assert post_mesh(ws, JOB_DELIVERED, JOB_INTAKE, outer=OUTER_PATCH)[0]


# ---- and the mismatches, refused at launch AND after the mesh -----------------------------------

@pytest.mark.parametrize("label, ports, delivered, planned, says", [
    ("renamed in the plan",
     [{**p, "name": ("mouth_two" if p["name"] == "mouth_2" else p["name"])} for p in JOB_PORTS],
     {"mouth_1": "opening", "mouth_two": "opening", OUTER_PATCH: "wall"},
     ["mouth_3", "mouth_1", "mouth_two"], "mouth_2"),
    ("not cut at all",
     [p for p in JOB_PORTS if p["name"] != "mouth_2"],
     {"mouth_1": "opening", OUTER_PATCH: "wall"},
     ["mouth_3", "mouth_1"], "mouth_2"),
])
def test_a_declared_port_the_case_will_not_write_is_refused_at_launch(
        tmp_path, label, ports, delivered, planned, says):
    """THE 2 h CLASS, CAUGHT IN MILLISECONDS. Both judges are asked: the staged case, and the mesh
    that staged case would have come back with two hours later. They must agree, or the product has
    gained a way to pass one and fail the other."""
    ws = stage(tmp_path, ports=ports)
    said = SC.launch_problems(ws, JOB_INTAKE)
    assert said and says in said[0] and "MISSING" in said[0], said
    gate_ok, gate_said = post_mesh(ws, delivered, JOB_INTAKE, planned=planned, outer=OUTER_PATCH)
    assert not gate_ok and says in gate_said and "MISSING" in gate_said


def test_the_outside_the_customer_named_is_refused_when_the_plan_does_not_carry_it(tmp_path):
    """JOB 2b72862e'S OWN SHAPE: intake approved exactly `wall -> type wall`, the plan recorded no
    name for the outside, and the mesh came back carrying `wall_outer`. 91 minutes of meshing
    thrown away over a name - and this is the reading that costs milliseconds instead."""
    intake = [*JOB_INTAKE, {"name": "wall", "type": "wall"}]
    ws = stage(tmp_path, contract=intake)
    said = SC.launch_problems(ws, intake)
    assert said and "MISSING" in said[0] and "wall" in said[0], said
    assert not post_mesh(ws, JOB_DELIVERED, intake, outer=OUTER_PATCH)[0]


def test_and_is_let_through_once_the_engine_carries_it_to_the_surface(tmp_path):
    """THE OTHER HALF, and without it the check above is just a louder outage. `_outer_patch_name`
    settles on the user's word, `write_domain` writes the STL under it and the plan records it -
    so the name is in `declared` and is MATCHED rather than exempted, on both sides."""
    intake = [*JOB_INTAKE, {"name": "wall", "type": "wall"}]
    ws = stage(tmp_path, solids=("wall",), outer="wall", contract=intake)
    assert SC.launch_problems(ws, intake) == []
    delivered = {"mouth_1": "opening", "mouth_2": "opening", "wall": "wall"}
    assert post_mesh(ws, delivered, intake, outer="wall")[0]


def test_both_judges_read_the_exemption_out_of_one_function(tmp_path, monkeypatch):
    """WHAT MAKES THEM AGREE BY CONSTRUCTION RATHER THAN BY COINCIDENCE. Taking the outside out of
    `engine_own_patches` - the only place either judge gets it from - turns the identical case AND
    the identical mesh into a refusal. A second copy of the rule would leave one of them passing."""
    ws = stage(tmp_path)
    real = G.engine_own_patches
    monkeypatch.setattr(G, "engine_own_patches",
                        lambda *, planned, outer: real(planned=planned, outer=""))
    said = SC.launch_problems(ws, JOB_INTAKE)
    assert said and "EXTRA" in said[0] and OUTER_PATCH in said[0], said
    gate_ok, gate_said = post_mesh(ws, JOB_DELIVERED, JOB_INTAKE, outer=OUTER_PATCH)
    assert not gate_ok and "EXTRA" in gate_said and OUTER_PATCH in gate_said


def test_the_comparator_is_the_shared_one(tmp_path):
    """`contract.check_contract` is what every engine's post-mesh gate compares with, and the
    launch verdict goes through it too. Breaking it must break the launch check."""
    import meshpipeline.engines.contract as CO

    calls: list = []
    real = CO.check_contract

    def spy(**kw):
        calls.append(sorted(kw["manifest_patch_types"]))
        return real(**kw)

    CO.check_contract = spy
    try:
        assert SC.launch_problems(stage(tmp_path), JOB_INTAKE) == []
    finally:
        CO.check_contract = real
    assert calls == [["mouth_1", "mouth_2"]], (
        "the launch check did not reach check_contract with the engine's own names subtracted")


# ---- the box path, which is six faces rather than one -------------------------------------------

def test_the_box_paths_six_faces_are_read_and_exempt(tmp_path):
    """The control. A box-path case fills the cuboid: its surface is `block_surface_stl`'s six
    named solids, the plan records no outer name, and none of the six is a patch the user asked
    for."""
    ws = stage(tmp_path, solids=BLOCK_FACES, ports=JOB_PORTS)
    types, _planned, outer = SC.staged_patch_types(ws, JOB_INTAKE)
    assert set(BLOCK_FACES) <= set(types)
    assert outer == OUTER_PATCH, "a blank record is the engine's own name on both paths"
    assert SC.launch_problems(ws, JOB_INTAKE) == []


def test_a_renamed_block_face_carries_the_users_name_and_role(tmp_path):
    """renameBoundary binds a declared port to a block face before the split
    (`render_meshdict`'s patch_names), and the reader reads those rows: the face is delivered under
    the user's name, as the role they approved."""
    intake = [{"name": "coolant_in", "type": "inlet"}, {"name": "coolant_out", "type": "outlet"}]
    ws = stage(tmp_path, solids=BLOCK_FACES, ports=[], contract=intake,
               patch_names={"ymin": ["coolant_in", "inlet"], "ymax": ["coolant_out", "outlet"]})
    types, _planned, _outer = SC.staged_patch_types(ws, intake)
    assert types["coolant_in"] == "inlet" and types["coolant_out"] == "outlet"
    assert "ymin" not in types and "ymax" not in types, "a renamed face is gone under its own name"
    assert SC.launch_problems(ws, intake) == []


def test_a_declared_port_no_face_was_bound_to_is_refused_at_launch(tmp_path):
    """The run that reaches the mesher with nothing named. `declared_port_names` binds a port to a
    face only when exactly one of that role was declared; where it cannot, the block keeps its own
    six names and the declared inlet is in no dictionary anywhere. The post-mesh gate already
    refuses that mesh - this refuses the same run before it is paid for.

    WITH EVERY ENGINE-OWNED NAME SUBTRACTED THERE IS NOTHING LEFT, which is `check_contract`'s
    "the user DID declare boundaries, so absent delivered evidence is a FAILURE" branch rather
    than its missing/extra one. Both judges land in it, and the sentence names the two patches the
    customer approved."""
    intake = [{"name": "coolant_in", "type": "inlet"}, {"name": "coolant_out", "type": "outlet"}]
    ws = stage(tmp_path, solids=BLOCK_FACES, ports=[], contract=intake, patch_names=None)
    said = SC.launch_problems(ws, intake)
    assert said and "coolant_in" in said[0] and "no patches declared" in said[0], said
    delivered = dict.fromkeys(BLOCK_FACES, "wall")
    gate_ok, gate_said = post_mesh(ws, delivered, intake, planned=[], outer=OUTER_PATCH)
    assert not gate_ok and "coolant_in" in gate_said and "no patches declared" in gate_said


# ---- the two judges, row by row, on the facts and not on the prose ------------------------------

def _verdict_facts(ok, diag) -> dict:
    if ok:
        return {}
    facts = getattr(diag, "facts", None) or {}
    return {"missing": sorted(facts.get("missing") or ()),
            "extra": sorted(facts.get("extra") or ()),
            "mistyped": sorted((m["name"], m["declared"], m["got"])
                               for m in (facts.get("mistyped") or ()))}


AGREEMENT = [
    # label, staged kwargs, the mesh that case comes back with, its planned list, its outer record
    ("as staged, as delivered", {}, JOB_DELIVERED, None, OUTER_PATCH),
    ("intake names 'wall', plan records none",
     {"contract": [*JOB_INTAKE, {"name": "wall", "type": "wall"}]}, JOB_DELIVERED, None,
     OUTER_PATCH),
    ("...and the engine carries it to the STL",
     {"solids": ("wall",), "outer": "wall",
      "contract": [*JOB_INTAKE, {"name": "wall", "type": "wall"}]},
     {"mouth_1": "opening", "mouth_2": "opening", "wall": "wall"}, None, "wall"),
    ("a declared port renamed in the plan",
     {"ports": [{**p, "name": ("mouth_two" if p["name"] == "mouth_2" else p["name"])}
                for p in JOB_PORTS]},
     {"mouth_1": "opening", "mouth_two": "opening", OUTER_PATCH: "wall"},
     ["mouth_3", "mouth_1", "mouth_two"], OUTER_PATCH),
    ("a declared port delivered as a wall",
     {"ports": [{**p, "type": ("wall" if p["name"] == "mouth_2" else p["type"])}
                for p in JOB_PORTS]},
     {"mouth_1": "opening", "mouth_2": "wall", OUTER_PATCH: "wall"}, None, OUTER_PATCH),
    ("a patch nobody asked for and nothing planned",
     {"solids": (OUTER_PATCH, "lid")},
     {**JOB_DELIVERED, "lid": "wall"}, None, OUTER_PATCH),
]


@pytest.mark.parametrize("label, staged, delivered, planned, outer",
                         AGREEMENT, ids=[r[0] for r in AGREEMENT])
def test_the_two_judges_reach_the_same_verdict(tmp_path, label, staged, delivered, planned, outer):
    """THE WHOLE POINT OF (c), AS A GUARD. The launch reader and the post-mesh gate are asked about
    the same run - one from the case it is about to launch, one from the mesh it came back with -
    and they must agree on the verdict AND on which names are missing, extra or mistyped. Measured
    on job 79e1a3e4's own staged case and own manifest: six rows, no disagreement."""
    contract = staged.get("contract") or JOB_INTAKE
    ws = stage(tmp_path, **staged)
    types, planned_read, outer_read = SC.staged_patch_types(ws, contract)
    lok, ldiag = G.patch_contract_verdict(intake_patches=contract, patch_types=types,
                                         planned=planned_read, outer=outer_read)
    gok, gdiag = G.patch_contract_verdict(
        intake_patches=contract, patch_types=delivered,
        planned=[p["name"] for p in JOB_PORTS] if planned is None else planned, outer=outer)
    assert lok == gok, f"{label}: launch says {lok}, the post-mesh gate says {gok}"
    assert _verdict_facts(lok, ldiag) == _verdict_facts(gok, gdiag), label
    # and the gate the pipeline actually runs says the same as the verdict it is made of
    assert post_mesh(ws, delivered, contract, planned=planned, outer=outer)[0] == gok


# ---- a case that cannot be read is refused, never waved through ---------------------------------

def test_a_case_with_no_plan_is_refused_rather_than_passed(tmp_path):
    _stl(tmp_path / PL.BLOCK_STL, (OUTER_PATCH,))
    (tmp_path / "patches_contract.txt").write_text(
        "Patches:\n  • mouth_1  →  type opening", encoding="utf-8")
    with pytest.raises(CC.CaseUnreadable, match=PL.PLAN_NAME):
        CC.read_case_boundary(tmp_path, "cfmesh_conjugate")
    problems, case = CC.check(tmp_path, "cfmesh_conjugate")
    assert problems and "could not be read" in problems[0]
    assert case is not None and case.authored_by == CC.RENDERER


@pytest.mark.parametrize("write", [
    pytest.param(lambda p: None, id="absent"),
    pytest.param(lambda p: p.write_bytes(b"\0" * 200), id="binary"),
    pytest.param(lambda p: p.write_text("solid\n", encoding="utf-8"), id="no-facets"),
])
def test_a_surface_whose_solids_cannot_be_read_is_refused(tmp_path, write):
    """The names of the patches this mesh will carry come off this file. A reading nobody could
    take is refused with the reason, not turned into an empty prediction - an empty prediction
    reads as "the case writes nothing", which accuses the customer's CAD of losing every patch."""
    ws = stage(tmp_path)
    (ws / PL.BLOCK_STL).unlink()
    write(ws / PL.BLOCK_STL)
    with pytest.raises(SC.StagedCaseUnreadable, match="block.stl"):
        SC.staged_patch_types(ws, JOB_INTAKE)
    with pytest.raises(CC.CaseUnreadable):
        CC.read_case_boundary(ws, "cfmesh_conjugate")


# ---- and what the refusal looks like to the run ------------------------------------------------

def test_the_refusal_is_shaped_like_a_native_result_and_is_recorded(tmp_path):
    """`launch_check` has to come back as a failed native run, marked, so the executor ends the job
    as the internal defect it is. The case is OURS - the renderer wrote it - so the refusal is
    recorded in the workspace for the executor to read."""
    from meshpipeline.contracts.mesh_execution import RC_CASE_CONTRACT

    ws = stage(tmp_path, ports=[p for p in JOB_PORTS if p["name"] != "mouth_2"])
    out = CC.launch_check(ws, "cfmesh_conjugate")
    assert out is not None and out["rc"] == RC_CASE_CONTRACT
    assert out["internal_defect"] is True and out["timed_out"] is False
    assert "[CASE_CONTRACT_MISMATCH]" in out["log_tail"] and "mouth_2" in out["log_tail"]
    rec = CC.refusal_of(ws)
    assert rec and rec["engine"] == "cfmesh_conjugate"
    assert "mouth_1" in rec["written"] and OUTER_PATCH in rec["written"], (
        "the record says what the case WAS going to write, exemptions and all")
    # ...and it is cleared the moment a case passes, so a later attempt is not judged by an old one
    assert CC.launch_check(stage(tmp_path), "cfmesh_conjugate") is None
    assert CC.refusal_of(ws) is None


def test_no_contract_is_not_this_checks_business(tmp_path):
    """A direct dispatch with nothing approved has no contract to hold anything to, and inventing
    one is how a pre-flight becomes an outage."""
    ws = stage(tmp_path, contract=None)
    assert not (ws / "patches_contract.txt").exists()
    assert CC.check(ws, "cfmesh_conjugate") == ([], None)
    assert CC.launch_check(ws, "cfmesh_conjugate") is None


def test_the_plan_the_reader_reads_is_the_one_the_mesher_reads(tmp_path):
    """Not a copy of it. `native._run_conjugate_local` reads `PL.read_plan(ws)` and so does this,
    off the same file in the same workspace - which is why the prediction cannot drift from what
    the container is handed."""
    ws = stage(tmp_path)
    raw = json.loads((ws / PL.PLAN_NAME).read_text())
    assert [p["name"] for p in raw["port_patches"]] == ["mouth_3", "mouth_1", "mouth_2"]
    assert PL.read_plan(ws).port_patches[0]["name"] == "mouth_3"
    assert SC.staged_patch_types(ws, JOB_INTAKE)[1] == ["mouth_3", "mouth_1", "mouth_2"]
