# Responsibility: The engineer wired into the live FEA job (engines/fea_engineer.py): the switch picks it, a job's notes become its turn, the plan line and the report reach the chat, the best mesh is written as the gmsh route's own files in metres, and a change carries the engineer's thread on.
# Boundaries: real gmsh builds on a synthetic part staged the way the product stages one (a metre .brep); the models are recorded replies; no graph, no object store.
# Collaborates with: meshpipeline.engines.fea_engineer, meshpipeline.engines.fea_driver, tests/unit/engineer/recorded.py.
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import synthetic_parts as SP  # noqa: E402
from tests.unit.engineer.recorded import QUALITY, checker_passes, decide, result, user  # noqa: E402

from meshpipeline.engineer.ports import Recorded, reply  # noqa: E402

FIRST = "Mesh it at 4 mm everywhere."
CHANGE = "Make it 2 mm instead."


def _stage(src, ws):
    """The part as the product stages it: geometry.brep in metres."""
    import gmsh
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("stage")
        gmsh.model.occ.importShapes(str(src))
        gmsh.model.occ.dilate(gmsh.model.occ.getEntities(), 0, 0, 0, 1e-3, 1e-3, 1e-3)
        gmsh.model.occ.synchronize()
        ws.mkdir(parents=True, exist_ok=True)
        gmsh.write(str(ws / "geometry.brep"))
    finally:
        gmsh.finalize()


class _Run:
    def __init__(self):
        self.fenced = []

    async def fence(self, what):
        self.fenced.append(what)

    def outcome(self, produced_deliverable, exhausted=False, failure_marker=""):
        return SimpleNamespace(produced_deliverable=produced_deliverable, exhausted=exhausted,
                               failure_marker=failure_marker, terminal_value="")


def _replies(size, quote, plan, *, seen=None):
    lines = [{"id": "A1", "says": f"about {size:g} mm", "kind": "asked",
              "measure": {"what": "element_size", "where": ["all"]}, "target": size, "tolerance_pct": 40}, *QUALITY]

    def first(messages):
        if seen is not None:
            seen.append(list(messages))
        return reply(("set_size", {"where": ["all"], "size_mm": size, "sources": {"size_mm": user(quote)}}),
                     ("state_plan", {"message": plan, "acceptance": lines}), ("build", {}))
    def report(messages):
        if seen is not None:
            seen.append({"decide": result(messages, "decide")})
        return reply(("report", {"message": f"Done: {size:g} mm everywhere."}))
    return [first, reply(("look_views", {"show": ["iso"]}), decide("deliver")), report]


@pytest.fixture
def wired(monkeypatch):
    from meshpipeline.contracts import narration
    from meshpipeline.engineer import ports
    said: list[tuple[str, str]] = []

    async def asay(publish, text, *, op_id="", quoted=()):
        said.append((op_id, text))
        return True
    monkeypatch.setattr(narration, "asay", asay)
    box: dict = {}
    monkeypatch.setattr(ports, "router_engineer", lambda job_id="", user_id="": box["eng"])
    monkeypatch.setattr(ports, "router_checker", lambda job_id="", user_id="": checker_passes())
    return box, said


def _nodes(path):
    import gmsh
    import numpy as np
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(path))
        _t, xyz, _p = gmsh.model.mesh.getNodes()
        return np.asarray(xyz, float).reshape(-1, 3)
    finally:
        gmsh.finalize()


def test_every_fea_solid_goes_to_the_engineer():
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_engineer as FE
    st = {"purpose": "structural"}
    assert FD.driver_for(st) is FE.drive
    # a shell asked for keeps the shell route; a CFD job is not this driver's
    assert FD.driver_for({**st, "fea_mesh_as": "shell"}) is FD.drive
    assert FD.driver_for({"purpose": "flow"}) is None


def test_a_part_that_cannot_be_meshed_ends_with_the_reason_never_the_old_pipeline(tmp_path, wired, monkeypatch):
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_engineer as FE
    _box, said = wired

    async def old(*_a, **_k):
        raise AssertionError("the old FEA pipeline must never run")
    monkeypatch.setattr(FD, "drive", old)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "geometry.step").write_text("not a STEP file")
    ok, marker, _outcome = asyncio.run(FE.drive(ws, {"purpose": "structural", "user_notes": []}, job_id="j0",
                                                publish=None, run=_Run()))
    assert not ok and marker == FD.BUILD_FAILED
    assert said and said[-1][0] == FE.OP_STOPPED and "could not read this part" in said[-1][1]


@pytest.mark.parametrize(("kinds", "meaning", "name", "why"), [
    ([], "", "Tetrahedral mesh", "it meshes any solid or thin-walled part and keeps its curved surfaces"),
    (["tetrahedra", "hexahedra"], "The part is made of plain blocks.", "Hex mesh (hexahedra where the part is made "
     "of blocks)", "The part is made of plain blocks"),
    # a reason that names a tool is not said: what the engine is good at is
    ([], "gmsh run_mesh() is the default", "Tetrahedral mesh",
     "it meshes any solid or thin-walled part and keeps its curved surfaces")])
def test_the_engine_row_names_what_was_chosen_and_why(kinds, meaning, name, why):
    from meshpipeline.engines.fea_engineer import engine_chosen
    s = SimpleNamespace(s={"engine": "gmsh", "controls": [{"op": "elements", "kind": k} for k in kinds]},
                        t={"engine_meaning": meaning})
    assert engine_chosen(s) == (name, why)


def test_no_engine_is_named_before_there_is_one():
    from meshpipeline.engines import cfd_engineer as CE
    from meshpipeline.pipeline.engine_select import chosen_while_designing
    # an FEA solid: Opus picks as it designs, so the run starts naming none; a shell's engine is settled
    assert chosen_while_designing({"purpose": "structural"})
    assert not chosen_while_designing({"purpose": "structural", "fea_mesh_as": "shell"})
    # external CFD starts on its engine: that engine is named, never "chosen by Opus"
    assert CE.ENGINE_LINE == ("Mesh engine: Hex core (wall layers + cube core) - its cells follow your CAD closely, "
                              "with wall layers on every wall")


@pytest.mark.parametrize(("state", "opened"), [
    ({"purpose": "structural", "job_id": "j1"}, [("engine_select", "choosing")]),
    ({"purpose": "structural", "job_id": "j1", "fea_mesh_as": "shell"}, []),      # its engine was settled and said
    ({"purpose": "external_cfd", "job_id": "j1", "engine": "bodyfit"}, [])])
def test_the_engines_step_opens_when_the_choice_begins(monkeypatch, state, opened):
    # (dev, 18 Dec: it opened as the run started, and its clock ran beside the CAD repair's for 11 minutes)
    from meshpipeline.application import execution_publisher as EP
    from meshpipeline.pipeline.engine_select import open_choosing
    got: list = []

    class Pub:
        def __init__(self, agent):
            self.agent = agent

        async def astage(self, *, op_id):
            got.append((self.agent, op_id))
    monkeypatch.setattr(EP, "execution_publisher", lambda job_id, agent=None: Pub(agent))
    asyncio.run(open_choosing(state))
    assert got == opened


def test_notes_become_the_turn():
    from meshpipeline.engines.fea_engineer import turn_input
    st = {"user_notes": [{"text": FIRST, "turn": 1},
                         {"text": "this face 1 mm", "turn": 2, "faces": [{"id": "Face_7", "label": "top"}]},
                         {"text": CHANGE, "turn": 3, "change_of": "jobA",
                          "mark": {"center_m": [0.01, 0.02, 0.0], "radius_m": 0.005, "ask": "finer"}}]}
    words, picks = turn_input(st, [FIRST])
    assert words.splitlines() == ["this face 1 mm", CHANGE]
    assert picks[0]["face"] == "F7"
    assert picks[1]["point"] == pytest.approx([10.0, 20.0, 0.0]) and picks[1]["radius_mm"] == pytest.approx(5.0)


def test_a_live_fea_job_is_meshed_by_the_engineer(tmp_path, wired, monkeypatch):
    from meshpipeline.engineer.routes.gmsh_fea import GmshFea
    from meshpipeline.engines import fea_engineer as FE
    from meshpipeline.pipeline import engine_select as ES
    box, said = wired
    order: list = []

    async def say_chosen(job_id, name, why, *, op_id):
        order.append((job_id, name, why))
    build = GmshFea.build

    def built(self, *a, **k):
        order.append("build")
        return build(self, *a, **k)
    monkeypatch.setattr(ES, "say_chosen", say_chosen)
    monkeypatch.setattr(GmshFea, "build", built)
    ws = tmp_path / "ws"
    _stage(SP.bracket_with_holes(tmp_path), ws)
    seen: list = []
    box["eng"] = Recorded(_replies(4.0, "4 mm", "4 mm everywhere. Engine: gmsh.", seen=seen))
    state = {"purpose": "structural", "user_notes": [{"text": FIRST, "source": "chat", "turn": 1}]}
    ok, _marker, _outcome = asyncio.run(FE.drive(ws, state, job_id="j1", publish=SimpleNamespace(), run=_Run()))
    assert ok
    # the plan line before the build, the report after, in the live chat
    assert said == [(FE.OP_PLAN, "4 mm everywhere. Engine: gmsh."), (FE.OP_REPORT, "Done: 4 mm everywhere.")]
    # the run box's engine row: named once, with its reason, as the first build starts - not before the plan
    assert order == [("j1", "Tetrahedral mesh",
                      "it meshes any solid or thin-walled part and keeps its curved surfaces"), "build"]
    # the route's own files, in metres (the bracket is 80 x 40 x 10 mm)
    for name in ("mesh.msh", "mesh.inp", "quality.json", "gmsh_spec.json"):
        assert (ws / name).is_file(), name
    q = json.loads((ws / "quality.json").read_text())
    assert q["cells"] > 0 and q["fatal"] == [] and q["engineer"]["report"] == "Done: 4 mm everywhere."
    # held to the product's strict bar, which the engineer ran inside its loop (no relaxation: addendum 1, section 7)
    assert "plan" not in q["fea"] and q["fea"]["made_by"] == "engineer"
    assert q["fea"]["floor"]["checked_in_loop"] and q["fea"]["floor"]["met"]
    # the right panel's numbers, from the record
    assert q["engineer"]["panel"]["elements"] == q["cells"] and q["engineer"]["panel"]["under_floor"] == 0
    # the engineer was told, before writing its report, exactly which mesh the user gets and its numbers
    told = seen[-1]["decide"]["delivering"]
    assert told["elements"] == q["cells"] and told["element_order"] == 2   # quadratic unless asked (16 Dec)
    xyz = _nodes(ws / "mesh.msh")
    assert (xyz.max(0) - xyz.min(0)) == pytest.approx([0.08, 0.04, 0.01], rel=1e-3)
    spec = json.loads((ws / "gmsh_spec.json").read_text())
    assert spec["size"]["value"] == pytest.approx(0.004, rel=0.45)
    from meshpipeline.contracts.user_notes import read_remarks
    assert any(r.get("by") == "mesh_engineer" for r in read_remarks(ws, raw=True))
    # the product takes it as its own: gmsh's finalize writes the manifest, and every gmsh gate passes
    from meshpipeline.engines.gates import GateCtx, run_gates
    from meshpipeline.engines.gmsh import gmsh_runner
    from meshpipeline.engines.gmsh.gates import GMSH_GATES
    fin = gmsh_runner.finalize(str(ws), [], "gmsh", domain="structural FEA")
    assert fin["success"], fin["output"]
    assert (ws / "mesh_manifest.json").is_file()
    ok, gate, feedback = run_gates(GMSH_GATES, GateCtx(workspace=ws, engine="gmsh", domain="structural FEA"))
    assert ok, (gate, str(feedback))


def test_a_change_carries_the_engineers_thread(tmp_path, wired, monkeypatch):
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.engines import fea_engineer as FE
    from meshpipeline.pipeline import engine_select as ES
    box, said = wired
    monkeypatch.setattr(rtcfg, "WORKSPACE_BASE", str(tmp_path / "base"))
    part = SP.bracket_with_holes(tmp_path)
    first_ws = tmp_path / "base" / "jobA" / "generation_0" / "attempt_0"
    _stage(part, first_ws)
    note1 = {"text": FIRST, "source": "chat", "turn": 1}
    box["eng"] = Recorded(_replies(4.0, "4 mm", "4 mm everywhere. Engine: gmsh."))
    assert asyncio.run(FE.drive(first_ws, {"purpose": "structural", "user_notes": [note1]}, job_id="jobA",
                                publish=None, run=_Run()))[0]
    cells_before = json.loads((first_ws / "quality.json").read_text())["cells"]

    change_ws = tmp_path / "base" / "jobB" / "generation_0" / "attempt_0"
    _stage(part, change_ws)
    seen: list = []
    box["eng"] = Recorded(_replies(2.0, "2 mm", "Now 2 mm everywhere. Engine: gmsh.", seen=seen))
    state = {"purpose": "structural",
             "user_notes": [note1, {"text": CHANGE, "source": "change", "turn": 2, "change_of": "jobA"}]}
    # the plan it carries has its engine: named before Opus's first word of this run, and once
    named: list = []

    async def say_chosen(job_id, name, why, *, op_id):
        named.append((job_id, name, len(seen)))
    monkeypatch.setattr(ES, "say_chosen", say_chosen)
    assert asyncio.run(FE.drive(change_ws, state, job_id="jobB", publish=SimpleNamespace(), run=_Run()))[0]
    assert named == [("jobB", "Tetrahedral mesh", 0)]
    s = json.loads((change_ws / FE.ENGINEER_DIR / "session.json").read_text())
    # one thread: the first turn's words and the change's, each given once
    assert s["said"] == [FIRST, CHANGE] and len(s["turns"]) == 2
    # the engineer saw its own first turn when the change came in
    assert any(FIRST in json.dumps(m) for m in seen[0])
    # every build's files are this run's copy
    for b in s["builds"].values():
        assert not b.get("mesh_path") or b["mesh_path"].startswith(str(change_ws))
    assert json.loads((change_ws / "quality.json").read_text())["cells"] > 3 * cells_before
    # the result's row for the change's words says what the engineer did, measured before and after - never
    # "nothing in this run acted on these words" (dev trial, 14 Dec)
    from meshpipeline.application import mark_results
    rows = mark_results.rows({**state, "openfoam_workspace": str(change_ws)}, remarks=[])
    assert len(rows) == 1 and rows[0]["status"] == "done", rows
    assert "about 2 mm" in rows[0]["said"] and "->" in rows[0]["said"]


def test_a_change_on_another_worker_restores_the_thread_from_the_seed(tmp_path, monkeypatch):
    """The parent's workspace is not on this worker: the engineer folder comes back from the job's review seed."""
    import io
    import tarfile

    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.contracts import object_storage
    from meshpipeline.engines import fea_engineer as FE
    monkeypatch.setattr(rtcfg, "WORKSPACE_BASE", str(tmp_path / "base"))
    seed = tmp_path / "seed.tar.gz"
    body = json.dumps({"said": [FIRST], "builds": {}}).encode()
    with tarfile.open(seed, "w:gz") as tar:
        info = tarfile.TarInfo(f"attempt/{FE.ENGINEER_DIR}/session.json")
        info.size = len(body)
        tar.addfile(info, io.BytesIO(body))
    asked: list[str] = []

    class _Store:
        def download_file(self, *, object_key, destination):
            asked.append(object_key)
            Path(destination).write_bytes(seed.read_bytes())
    monkeypatch.setattr(object_storage, "get_object_store", lambda: _Store())
    got = FE._parent_folder("jobA")
    assert got is not None and json.loads((got / "session.json").read_text())["said"] == [FIRST]
    assert asked and "jobA" in asked[0]
