# Responsibility: Verify external CFD is hooked to the AI mesh engineer: which runs are the engineer's, the hex core route planning from the run's own staged body and state, each build sent to the mesh machine as its own pass, the CFD final check, the delivered case read as the engineer's, the chat path and the intake's after-plan question.
# Boundaries: synthetic bodies only (tests/unit/engineer/synthetic_parts); no OpenFOAM run - the mesh machine is a stand-in.
# Collaborates with: engines/cfd_engineer.py, engineer/routes/hexcore.py, engines/bodyfit/spec.py, application/engineer_chat.py, agents/intake/agent.py, pipeline/graph.py.
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import synthetic_parts as SP  # noqa: E402

from meshpipeline.engineer.routes import hexcore as HC  # noqa: E402
from meshpipeline.engines import cfd_engineer as CE  # noqa: E402


def test_external_cfd_on_the_hex_core_is_the_engineers_and_internal_keeps_its_driver(monkeypatch):
    from meshpipeline.engines.bodyfit.driver import drive as platform
    from meshpipeline.engines.registry import get_spec

    spec = get_spec("bodyfit")
    assert spec.build_driver_for({"purpose": "external_cfd"}) is CE.drive
    assert spec.build_driver_for({"purpose": "internal_cfd"}) is platform
    assert spec.build_driver_for({"purpose": "structural"}) is platform
    monkeypatch.setattr(CE, "ENABLED", False)
    assert spec.build_driver_for({"purpose": "external_cfd"}) is platform


def _surface_in_metres(cad: Path, stl: Path) -> None:
    """The staged body's triangles, in metres, as the platform's staging writes input.stl."""
    import gmsh
    import numpy as np

    from meshpipeline.cad.stl_io import write_stl_binary
    if not gmsh.isInitialized():
        gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.clear()
    gmsh.model.occ.importShapes(str(cad))
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 5.0)
    gmsh.model.mesh.generate(2)
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    at = {int(t): i for i, t in enumerate(tags)}
    xyz = np.asarray(xyz).reshape(-1, 3) * 1e-3
    _, _, nodes = gmsh.model.mesh.getElements(2)
    tri = np.asarray(nodes[0], dtype=np.int64).reshape(-1, 3)
    gmsh.finalize()
    write_stl_binary(stl, xyz[np.vectorize(at.get)(tri)])


def _staged(tmp_path: Path) -> Path:
    """A run's staged workspace as the platform leaves it for the hex core: the CAD, its record, a far-field request."""
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    base = tmp_path / "attempt_1"
    base.mkdir()
    wing = SP.wing(tmp_path, chord=100, span=200)
    (base / "bodyfit_input.brep").write_bytes(wing.read_bytes())
    (base / CAD_RECORD).write_text(json.dumps({"file": "bodyfit_input.brep", "to_metres": 0.001}))
    _surface_in_metres(wing, base / "input.stl")
    (base / "far_field_request.json").write_text(json.dumps({"upstream_lengths": 4}))
    (base / "mesh_quality.json").write_text("{}")          # an earlier run's output: never an input
    return base


def test_the_hex_core_plans_from_the_runs_staged_body_its_state_and_the_commands(tmp_path):
    base = _staged(tmp_path)
    route = HC.HexCore(base / "bodyfit_input.brep", 1.0, base=base,
                       state={"flow_topology": "external", "up_axis": "+z", "engine": object()}, job_id="j1")
    assert route.state == {"flow_topology": "external", "up_axis": "+z"}       # plain data the child reads
    run = tmp_path / "run"
    route.scene(run)
    out = run / "builds" / "b1"
    controls = [{"id": "C1", "op": "size", "where": ["all"], "size_mm": 6.0},
                {"id": "C2", "op": "flow", "direction": "+x"}]
    HC.write_json(out / "job.json", {"cad": route.cad, "unit_to_mm": 1.0, "out": str(out), "controls": controls,
                                     "scene": str(run / "scene" / "scene.json"), "base": str(base),
                                     "state": route.state})
    assert HC.main(["hexcore", "plan", str(out / "job.json")]) == 0
    res = json.loads((out / "result.json").read_text())
    assert res["planned"], res
    case = out / "case"
    assert (case / "bodyfit_spec.json").exists() and (case / "bodyfit_input.brep").exists()
    assert not (case / "mesh_quality.json").exists()                        # the run's outputs stay behind
    ff = json.loads((case / "far_field_request.json").read_text())
    assert ff["flow_axis"] == "+x" and ff["upstream_lengths"] == 4          # the command joins the run's request
    plan = json.loads((out / "plan.json").read_text())
    assert abs(float(plan["wall_m"]) - 0.006) < 1e-9
    assert any(a["id"] == "C1" and a["done"] for a in res["applied"])


def test_no_staged_run_folder_never_copies_the_current_folder(tmp_path, monkeypatch):
    """A route with no run folder (the chat's talk) stages from the scene: '' is never read as '.'."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "stray.txt").write_text("not an input")
    staged: list = []
    monkeypatch.setattr(HC, "_stage", lambda job, ws, scene: staged.append(ws))
    monkeypatch.setattr(HC, "_from_base", lambda base, ws: pytest.fail("copied from " + str(base)))
    out = tmp_path / "b1"
    HC.write_json(out / "job.json", {"cad": "", "out": str(out), "controls": [], "base": "",
                                     "scene": str(tmp_path / "scene.json"), "state": {}})
    (tmp_path / "scene.json").write_text("{}")
    HC.main(["hexcore", "plan", str(out / "job.json")])
    assert staged == [out / "case"] and not (out / "case" / "stray.txt").exists()


def test_each_build_is_its_own_pass_on_the_mesh_machine_and_a_no_mesh_is_said_plainly(tmp_path, monkeypatch):
    route = HC.HexCore(tmp_path / "body.step", 1.0, base=tmp_path, job_id="j1")
    passes: list[int] = []

    def child(module, args, **kw):
        out = Path(args[1]).parent
        if args[0] == "plan":
            (out / "case").mkdir(parents=True, exist_ok=True)
            HC.write_json(out / "result.json", {"planned": True, "applied": [], "notes": ["Hex core plan: ..."]})
        return 0, 0.1, ""

    def ran(ws, *, job_id="", pass_no=1):
        passes.append(pass_no)
        assert job_id == "j1"
        return {"rc": 1, "bodyfit": {"not_closed": {"open_edges": 12, "loose_faces": 0}}}

    monkeypatch.setattr(HC, "run_child", child)
    monkeypatch.setattr(HC, "run_case", ran)
    r1 = route.build(tmp_path / "run", "b1", [])
    r2 = route.build(tmp_path / "run", "b2", [])
    assert passes == [HC.PASS_BASE + 1, HC.PASS_BASE + 2]
    assert not r1.ok and "not closed (12 open edges" in r1.error and r1.notes == ["Hex core plan: ..."]
    assert not r2.ok and r2.engine == "bodyfit"


def test_a_build_runs_on_the_mesh_machine_when_the_run_has_one(tmp_path, monkeypatch):
    from meshpipeline.contracts import mesh_execution as ME

    seen: dict = {}

    class Machine:
        def run(self, workspace, *, engine, timeout):
            seen.update(ws=Path(workspace), engine=engine, pass_no=ME.read_native_pass(workspace))
            return {"rc": 0, "bodyfit": {"pick": {"route": "A"}}}

    ws = tmp_path / "case"
    ws.mkdir()
    monkeypatch.setattr(ME, "_executor", Machine())
    monkeypatch.setattr(ME, "_launch_check", None)
    got = HC.run_case(ws, job_id="j1", pass_no=HC.PASS_BASE + 3)
    assert got["rc"] == 0 and seen == {"ws": ws, "engine": "bodyfit", "pass_no": HC.PASS_BASE + 3}


def test_the_cfd_final_check_gates_only_a_fatal_checkmesh_fault():
    assert CE.final_check({}, {"quality": {"inverted": 0, "mesh_ok": True, "max_non_ortho": 78.0}}) == []
    assert CE.final_check({}, {"quality": {"inverted": 2, "mesh_ok": False}})[0]["measured"] == 2
    assert CE.final_check({}, {"quality": {"inverted": 0, "mesh_ok": False}})[0]["what"] == "checkMesh faults"


def test_the_delivered_case_is_laid_in_the_run_as_the_hex_cores_and_read_as_the_engineers(tmp_path):
    from meshpipeline.pipeline.graph import engineer_delivered

    out = tmp_path / "run" / "builds" / "b2"
    case = out / "case"
    (case / "constant" / "polyMesh").mkdir(parents=True)
    (case / "constant" / "polyMesh" / "owner").write_text("x")
    (case / "mesh_quality.json").write_text(json.dumps({"cells": 1000, "mesh_ok": True}))
    (case / ".native_pass").write_text("1002")
    HC.write_json(out / "native.json", {"rc": 0, "bodyfit": {"pick": {"route": "A", "why": "clean layers"}}})
    ws = tmp_path / "attempt_1"
    ws.mkdir()
    assert not CE.is_engineer_cfd(ws)
    CE.CfdJob().deliver(ws, case / "constant" / "polyMesh", build={"controls": [{"op": "size"}]},
                        report="Done: 1,000 cells.", floor={"met": True}, delivered="b2")
    q = json.loads((ws / "mesh_quality.json").read_text())
    assert q["cells"] == 1000 and q["engineer"]["made_by"] == "engineer" and q["engineer"]["build"] == "b2"
    assert (ws / "constant" / "polyMesh" / "owner").exists() and not (ws / ".native_pass").exists()
    assert json.loads((ws / "bodyfit_outcome.json").read_text())["why"] == "clean layers"
    assert CE.is_engineer_cfd(ws) and engineer_delivered({"openfoam_workspace": str(ws)})


def test_a_body_with_no_cad_goes_on_with_the_platforms_hex_core_driver(tmp_path, monkeypatch):
    import meshpipeline.engines.bodyfit.driver as BD

    async def platform(workspace, state, **kw):
        return "platform", kw["job_id"]

    monkeypatch.setattr(BD, "drive", platform)
    (tmp_path / "input.stl").write_text("solid x\nendsolid x\n")
    got = asyncio.run(CE.drive(tmp_path, {"purpose": "external_cfd"}, job_id="j9", publish=None, run=None))
    assert got == ("platform", "j9")


def _session(name: str, purpose: str = "external_cfd", plan: bool = True):
    return SimpleNamespace(id="s1", purpose=purpose, dimensionality="3D", intake_patches=[], user_notes=[],
                           geometry_source=SimpleNamespace(original_filename=name, suffix_hint=""),
                           intake_gate={"approval": {"payload": {"plan": 1}}} if plan else {})


def test_an_external_cfd_session_on_a_cad_body_talks_to_the_engineer_at_the_plan_step():
    from meshpipeline.application import engineer_chat as EC

    assert EC.cfd_path(_session("body.step")) and EC.applies(_session("body.step"))
    assert EC.purpose_of(_session("body.stp")) == "cfd"
    assert not EC.applies(_session("body.step", plan=False))               # the stage's questions still run
    assert not EC.cfd_path(_session("body.stl"))                            # a triangle file keeps its route
    assert not EC.cfd_path(_session("duct.step", purpose="internal_cfd"))


def test_the_talk_turn_is_queued_with_the_cfd_job(monkeypatch):
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.contracts import geometry_check as GCC

    sent: dict = {}
    monkeypatch.setattr(EC, "_write_owed", lambda sid, row: None)
    monkeypatch.setattr(EC, "owed", lambda sid: {})
    monkeypatch.setattr(GCC, "enqueue_engineer_talk", lambda **kw: sent.update(kw) or True)
    s = _session("body.step")
    s.geometry_source = None
    monkeypatch.setattr(EC, "cfd_path", lambda session: True)
    assert EC.ask(s, owner_id="u1", text="air at 30 m/s")
    assert sent["purpose"] == "cfd" and sent["text"] == "air at 30 m/s"


def test_the_intake_asks_no_flow_conditions_under_the_engineers_cfd_plan():
    from meshpipeline.agents.intake.agent import _engineer_cfd

    def st(purpose, name):
        return SimpleNamespace(declared_case=(purpose, "solid-body"),
                               source_ref=SimpleNamespace(suffix_hint="", original_filename=name))
    assert _engineer_cfd(st("external_cfd", "car.step"))
    assert not _engineer_cfd(st("external_cfd", "car.stl"))
    assert not _engineer_cfd(st("internal_cfd", "duct.step"))
    assert not _engineer_cfd(st("structural", "bracket.step"))


def test_the_staged_cad_keeps_its_own_unit_and_the_run_reads_it(tmp_path):
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    from meshpipeline.engines.fea_engineer import EngineerJob

    assert CE.CfdJob().to_metres(tmp_path) == 1.0 and EngineerJob().to_metres(tmp_path) == 1.0
    (tmp_path / CAD_RECORD).write_text(json.dumps({"file": "bodyfit_input.brep", "to_metres": 0.001}))
    assert CE.CfdJob().to_metres(tmp_path) == 0.001


def test_an_engineer_that_cannot_be_reached_still_hands_over_a_plain_mesh_and_says_so(tmp_path):
    from tests.unit.engineer.recorded import checker_passes

    from meshpipeline.engineer.ports import Recorded
    from meshpipeline.engineer.routes.gmsh_fea import GmshFea
    from meshpipeline.engineer.session import EngineerSession

    cad = SP.two_blocks(tmp_path)
    s = EngineerSession(tmp_path / "run", purpose="fea", routes={"gmsh": GmshFea(cad)}, engineer=Recorded([]),
                        checker=checker_passes())
    out = asyncio.run(s.turn("mesh it"))
    assert out.delivered and s.s["builds"][out.delivered]["safety"]
    said = " ".join(out.messages)
    assert "Nothing was delivered" not in said and "plain mesh of the whole part" in said
