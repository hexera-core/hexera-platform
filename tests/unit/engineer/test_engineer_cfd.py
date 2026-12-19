# Responsibility: Verify CFD is hooked to the AI mesh engineer: every CFD run is the engineer's, the hex core route planning from the run's own staged body and state, each build sent to the mesh machine as its own pass, the CFD final check, the delivered case read as the engineer's, the chat path and the intake's after-plan question.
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


def test_every_cfd_run_on_the_hex_core_is_the_engineers():
    from meshpipeline.engines.registry import get_spec

    spec = get_spec("bodyfit")
    for state in ({"purpose": "external_cfd"}, {"purpose": "internal_cfd"}, {"purpose": "cfd", "flow_topology": "internal"},
                  {"purpose": "cfd", "flow_topology": "external"}, {}):
        assert spec.build_driver_for(state) is CE.drive
    assert spec.build_driver is CE.drive
    assert isinstance(CE.job_for({"purpose": "internal_cfd"}), CE.InternalCfdJob)
    assert isinstance(CE.job_for({"purpose": "cfd", "flow_topology": "internal"}), CE.InternalCfdJob)
    assert type(CE.job_for({"purpose": "external_cfd"})) is CE.CfdJob
    assert CE.internal_flow({"purpose": "internal_cfd"}) and not CE.internal_flow({"purpose": "external_cfd"})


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


def test_a_triangle_file_is_the_engineers_body_in_metres(tmp_path):
    (tmp_path / "input.stl").write_text("solid x\nendsolid x\n")
    assert CE.staged_cad(tmp_path) is None
    assert CE.staged_body(tmp_path) == tmp_path / "input.stl"
    assert CE.staged_to_metres(tmp_path) == 1.0
    assert CE.CfdJob().staged(tmp_path) == tmp_path / "input.stl"
    assert CE.staged_body(tmp_path / "nothing") is None


def _session(name: str, purpose: str = "external_cfd", plan: bool = True):
    return SimpleNamespace(id="s1", purpose=purpose, dimensionality="3D", intake_patches=[], user_notes=[],
                           geometry_source=SimpleNamespace(original_filename=name, suffix_hint=""),
                           intake_gate={"approval": {"payload": {"plan": 1}}} if plan else {})


def test_every_cfd_session_talks_to_the_engineer_at_the_plan_step():
    from meshpipeline.application import engineer_chat as EC

    for name, purpose in (("body.step", "external_cfd"), ("body.stl", "external_cfd"), ("duct.step", "internal_cfd"),
                          ("duct.obj", "internal_cfd"), ("missile.glb", "external_cfd")):
        assert EC.cfd_path(_session(name, purpose=purpose)) and EC.applies(_session(name, purpose=purpose))
        assert EC.purpose_of(_session(name, purpose=purpose)) == "cfd"
    assert not EC.applies(_session("body.step", plan=False))               # the stage's questions still run
    assert not EC.cfd_path(_session("bracket.step", purpose="structural"))


def test_a_flow_through_a_part_carries_its_kind_and_openings_to_the_talk():
    from meshpipeline.application import engineer_chat as EC

    s = _session("duct.step", purpose="internal_cfd")
    s.intake_patches = [{"name": "inlet", "role": "inlet"}, "junk"]
    assert EC.flow_of(s) == {"flow_topology": "internal", "intake_patches": [{"name": "inlet", "role": "inlet"}]}
    assert EC.flow_of(_session("body.step")) == {} and EC.flow_of(None) == {}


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
    assert _engineer_cfd(st("external_cfd", "car.stl"))
    assert _engineer_cfd(st("internal_cfd", "duct.step"))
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


# ------------------------------------------------------------------------------- layers on chosen faces (CFDREQ-64)
_WING_SCENE = {"parts": [{"id": "P1"}], "faces": [{"id": f"F{i}", "parts": ["P1"]} for i in range(1, 6)]}


def test_layers_on_chosen_faces_are_groups_with_their_own_count_and_first_layer_and_none_elsewhere():
    applied: list = []
    plan = HC.plan_overrides(
        {"layers": 4, "layer_growth": 1.2, "first_m": 3e-4},
        [{"id": "C2", "op": "layers", "where": ["F1"], "count": 5, "first_mm": 0.1, "growth": 1.2},
         {"id": "C3", "op": "layers", "where": ["F3"], "count": 3, "first_mm": 0.2, "growth": 1.3}],
        _WING_SCENE, applied)
    # the stack grows at the steepest rate asked; each group keeps its own under it (16 Dec, growth per group)
    assert plan["layers"] == 5 and plan["layer_growth"] == 1.3 and plan["layers_rest"] == 0
    assert abs(plan["first_m"] - 2e-4) < 1e-12                       # the tallest first layer asked
    assert [(g["id"], g["faces"], g["count"]) for g in plan["layer_groups"]] == [("C2", ["F1"], 5), ("C3", ["F3"], 3)]
    assert abs(plan["layer_groups"][0]["first_m"] - 1e-4) < 1e-12
    assert [g["growth"] for g in plan["layer_groups"]] == [1.2, 1.3]
    assert all(a["done"] for a in applied), applied
    assert "none on the rest of the wall" in plan["layer_words"]


def test_a_later_command_on_a_face_replaces_the_earlier_one_and_a_whole_wall_stack_is_the_rest():
    applied: list = []
    plan = HC.plan_overrides(
        {"layers": 0, "first_m": 3e-4},
        [{"id": "W", "op": "layers", "where": ["all"], "count": 2, "first_mm": 0.3, "growth": 1.2},
         {"id": "C2", "op": "layers", "where": ["F1", "F3"], "count": 5, "first_mm": 0.1, "growth": 1.2},
         {"id": "C3", "op": "layers", "where": ["F3"], "count": 0}],
        _WING_SCENE, applied)
    assert [(g["id"], g["faces"], g["count"]) for g in plan["layer_groups"]] == [("C2", ["F1"], 5), ("C3", ["F3"], 0)]
    assert plan["layers_rest"] == 2 and abs(plan["layers_rest_first_m"] - 3e-4) < 1e-12
    assert plan["layers"] == 5


def test_a_part_named_for_layers_means_its_faces_and_an_edge_is_no_wall():
    scene = {"parts": [{"id": "P1"}, {"id": "P2"}],
             "faces": [{"id": "F1", "parts": ["P1"]}, {"id": "F2", "parts": ["P1"]}, {"id": "F3", "parts": ["P2"]}]}
    assert HC._faces_of(["P1"], scene) == ["F1", "F2"]
    assert HC._faces_of(["F3", "P2", "E4"], scene) == ["F3"]
    applied: list = []
    HC.plan_overrides({}, [{"id": "C9", "op": "layers", "where": ["E4"], "count": 3, "first_mm": 0.1}], scene, applied)
    assert applied and not applied[0]["done"] and "no face" in applied[0]["note"], applied


def _cube(size_mm: float = 10.0):
    import numpy as np
    s = size_mm
    V = np.array([[0, 0, 0], [s, 0, 0], [s, s, 0], [0, s, 0], [0, 0, s], [s, 0, s], [s, s, s], [0, s, s]], float)
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    T = np.array([t for a, b, c, d in quads for t in ((a, b, c), (a, c, d))], dtype=np.int64)
    return V, T


def test_each_wall_node_holds_its_groups_count_and_first_layer_and_the_rest_is_bare(tmp_path):
    import numpy as np

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import prism_layers as PL
    V, T = _cube()
    top = V[T[2:4]] * 1e-3                                    # the top face's two triangles, in metres
    HC._ascii_stl(tmp_path / "layer_group_1.stl", top.tolist())
    spec = {"layer_groups": [{"id": "C2", "faces": ["F2"], "count": 3, "first_m": 1e-4, "file": "layer_group_1.stl"}],
            "layers_rest": 0}
    rec: dict = {}
    got = BM.group_layers(tmp_path, spec, V, T, first=0.2, growth=1.2, n=5, rec=rec)
    assert got is not None
    scale, own, bare, tri_group = got
    assert tri_group[2:4].tolist() == [0, 0] and (tri_group[:2] == -1).all()
    H = PL.stack_heights(0.2, 1.2, 5)
    on_top = V[:, 2] > 5.0
    assert np.allclose(scale[on_top], H[3] / H[-1]) and np.allclose(scale[~on_top], 0.0)
    assert bare.tolist() == (~on_top).tolist()
    # 3 layers from 0.1 mm at 1.2 (the wall's growth, the group gives none), under the stack planned from 0.2 mm
    assert np.allclose(own[on_top], [1e-1, 1.2]) and np.allclose(own[~on_top, 0], 0.0)
    st = PL.LayerStack(V=V, T=T, D=np.zeros_like(V), s=scale, H=H, layered=np.ones(len(T), bool), record={},
                       stepped=True, own=own)
    col = st.heights(np.flatnonzero(on_top))
    assert np.allclose(col[:, :4], PL.stack_heights(0.1, 1.2, 3)) and np.allclose(col[:, 4:], col[:, 3:4])
    assert rec["layer_groups"]["groups"][0]["wall_triangles"] == 2 and rec["layer_groups"]["bare_nodes"] == 4
    assert BM.group_layers(tmp_path, {}, V, T, first=0.2, growth=1.2, n=5, rec={}) is None


def test_the_stack_is_weighed_where_it_was_asked_each_group_against_its_own_count(tmp_path, monkeypatch):
    from meshpipeline.engines import cfd_layers_here as LH
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    for name in ("g1.stl", "g2.stl", "rest.stl"):
        (tmp_path / name).write_text("solid g\nendsolid g\n")
    got = {"g1": {"faces": 100, "median": 5, "full_share": 0.8, "any_share": 1.0, "area_m2": 3.0},
           "g2": {"faces": 100, "median": 3, "full_share": 0.9, "any_share": 1.0, "area_m2": 1.0},
           "rest": {"faces": 40, "median": 0, "full_share": 0.3, "any_share": 0.3, "area_m2": 4.0}}
    asked: list = []
    monkeypatch.setattr(LH, "measure", lambda case, stem, n: asked.append((stem, n)) or got[stem])
    spec = {"layer_groups": [{"id": "C2", "faces": ["F1"], "count": 5, "file": "g1.stl"},
                             {"id": "C3", "faces": ["F3"], "count": 3, "file": "g2.stl"}],
            "layers_rest": 0, "layers_rest_faces": ["F2"], "layers_rest_file": "rest.stl"}
    out = BM.group_cover(tmp_path, spec)
    assert asked == [("g1", 5), ("g2", 3), ("rest", 1)]
    # the rest asked for none is never counted short of a stack; the groups weigh by their own area
    assert out["layer_area_full_pct"] == 82.5 and out["layer_area_any_pct"] == 100.0
    rows = {r["group"]: r for r in out["layer_group_cover"]}
    assert rows["C2"]["median"] == 5 and rows["C2"]["full_pct"] == 80.0
    assert rows["rest"]["asked"] == 0 and rows["rest"]["full_pct"] is None and rows["rest"]["any_pct"] == 30.0
    assert (tmp_path / "constant" / "triSurface" / "g1.stl").is_file()
    assert BM.group_cover(tmp_path, {}) == {}


def test_layer_coverage_reads_the_least_covered_face_named():
    from meshpipeline.engineer import acceptance as ACC
    mesh = SimpleNamespace(facts={"layer_cover": {"F1": 100.0, "F3": 92.5}})
    line = {"id": "A3", "measure": {"what": "layer_coverage", "where": ["F1", "F3"]}, "at_least": 90}
    assert ACC.measure(line, mesh, "bodyfit") == 92.5
    assert ACC.measure({**line, "measure": {"what": "layer_coverage", "where": ["F9"]}}, mesh, "bodyfit") is None


# ------------------------------------------------- the hex core's own paths for sizes on faces, grading, curvature
def test_a_size_on_faces_is_a_face_mark_and_an_edge_alone_is_told(tmp_path):
    import numpy as np
    applied: list = []
    plan = HC.plan_overrides(
        {"wall_m": 0.006, "min_m": 0.003},
        [{"id": "S1", "op": "size", "where": ["F1", "F3"], "size_mm": 2.0},
         {"id": "S2", "op": "size", "where": ["F3"], "size_mm": 1.0},
         {"id": "S3", "op": "size", "where": ["E7"], "size_mm": 1.0}], _WING_SCENE, applied)
    assert [a["done"] for a in applied] == [True, True, False]
    V, T = _cube()
    np.savez(tmp_path / "scene.npz", X=V, T=T, F=np.repeat(np.arange(1, 7), 2))
    HC._write_marks(plan, tmp_path / "scene.npz")
    marks = plan["marks"]
    # a later size on a face replaces the earlier one there; points in metres on the faces
    assert [(m["id"], m["faces"], m["mm"]) for m in marks] == [("S1", ["F1"], 2.0), ("S2", ["F3"], 1.0)]
    pts = np.asarray(marks[0]["pts_m"])
    assert len(pts) > 3 and np.allclose(pts[:, 2], 0.0) and pts.max() <= 0.010 + 1e-9
    assert abs(plan["min_m"] - 0.001) < 1e-12 and "_face_sizes" not in plan


def test_a_graded_size_from_the_wall_is_the_fills_own_grading_and_curved_refinement_can_be_set():
    applied: list = []
    plan = HC.plan_overrides(
        {"wall_m": 0.006, "min_m": 0.003, "far_m": 0.2, "growth_rate": 0.15, "curvature_points": 48},
        [{"id": "G1", "op": "graded_size", "from": ["all"], "near_mm": 2.0, "far_mm": 50.0, "over_mm": 200.0},
         {"id": "R1", "op": "auto_refinement", "on": True, "points_per_circle": 24}], _WING_SCENE, applied)
    assert abs(plan["wall_m"] - 0.002) < 1e-12 and abs(plan["far_m"] - 0.05) < 1e-12
    assert abs(plan["growth_rate"] - 0.24) < 1e-12 and plan["curvature_points"] == 24
    assert all(a["done"] for a in applied), applied
    off: list = []
    plan = HC.plan_overrides({"curvature_points": 48}, [{"id": "R2", "op": "auto_refinement", "on": False},
                                                        {"id": "X1", "op": "expression_size", "expression": "1+x"}],
                             _WING_SCENE, off)
    assert plan["curvature_points"] == 0
    assert "sharp edges, thin edges" in off[0]["note"]
    assert off[1]["done"] and "sampled" in off[1]["note"], off[1]     # a formula is sampled, and said (16 Dec)


def test_an_ecxml_thermal_model_and_a_session_with_no_upload_stay_off_the_engineers_cfd():
    # ECXML keeps its own electronics-thermal pipeline (it is read as CAD, so the CAD test alone would take it)
    from types import SimpleNamespace

    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.engines import cfd_engineer as CE
    ref = lambda name: SimpleNamespace(suffix_hint="", original_filename=name)  # noqa: E731
    assert CE.engineer_upload(ref("part.step")) and CE.engineer_upload(ref("part.stl"))
    assert CE.engineer_upload(ref("part.glb")) and CE.engineer_upload(ref("part.3dm"))
    assert not CE.engineer_upload(ref("board.ecxml")) and not CE.engineer_upload(ref("board_ec.xml"))
    assert not CE.engineer_upload(None) and not CE.engineer_upload(ref("notes.txt"))
    session = SimpleNamespace(id="s", purpose="internal_cfd", geometry_source=ref("board.ecxml"))
    assert not EC.cfd_path(session) and EC.purpose_of(session) == "fea"
