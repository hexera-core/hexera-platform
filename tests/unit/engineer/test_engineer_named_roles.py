# Responsibility: FEA with faces the user named with a role (a support, a load) goes through Opus like every other FEA
# solid (19 Dec): the routing takes it to the engineer, the talk and the run tell Opus the names, a build that lacks one
# of their groups is caught by the final check, and the delivered files carry each group under the user's name with its
# role - the gmsh contract gate never throws Opus's mesh away over a name.
# Boundaries: recorded model replies; real gmsh builds on a synthetic bracket; an in-memory object store.
# Collaborates with: meshpipeline.engines.fea_engineer, meshpipeline.engines.fea_driver,
# meshpipeline.application.engineer_chat, meshpipeline.engines.gmsh.gates.
from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from meshpipeline.engines import fea_engineer as FE

NAMED = [{"name": "fixed_end", "type": "fixed"}, {"name": "tip load", "type": "load"}]


# --------------------------------------------------------------------------------------------------- the helpers
def test_the_named_faces_are_read_said_and_checked():
    named = FE.named_roles({"intake_patches": [*NAMED, {"name": "fixed_end", "type": "fixed"}, {"type": "load"}, "x"]})
    assert named == [{"name": "fixed_end", "role": "fixed"}, {"name": "tip load", "role": "load"}]
    said = FE.named_said(named)
    assert '"fixed_end" - a support (held fixed)' in said and '"tip load" - a load (in the files as tip_load)' in said
    assert "set_group" in said and "never make up a value" in said
    assert FE.named_said([]) == ""
    # a build with only one of the two groups misses the other; a group with no faces or parts is no group
    controls = [{"op": "group", "name": "fixed_end", "faces": ["F1"]}, {"op": "group", "name": "tip load"}]
    misses = FE.named_misses(named, controls)
    assert [m["what"] for m in misses] == ['the group the user named "tip load" is not in the solver files (set_group)']
    controls[1]["faces"] = ["F2"]
    assert FE.named_misses(named, controls) == []
    # on the shell route a group sits on hole rims or edges too (live pedal, 19 Dec: both groups were in the deck and
    # the check said they were not); when the build says which groups it made, one it could not make is missed
    shell = [{"op": "group", "name": "fixed_end", "holes": ["H2"]}, {"op": "group", "name": "tip load", "edges": ["E9"]}]
    assert FE.named_misses(named, shell) == []
    applied = [{"op": "group", "name": "fixed_end", "done": True}, {"op": "group", "name": "tip load", "done": False}]
    assert [m["what"] for m in FE.named_misses(named, shell, applied)] == [
        'the group the user named "tip load" is not in the solver files (set_group)']


def test_a_named_support_or_load_takes_the_engineer_route(monkeypatch):
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.application import shell_check
    from meshpipeline.engines import fea_driver as FD
    state = {"purpose": "structural", "intake_patches": NAMED}
    assert FD.applies(state) and FD.driver_for(state) is FE.drive
    monkeypatch.setattr(shell_check, "confirmed_choice", lambda sid, notes=(): ("solid", None))
    s = SimpleNamespace(id="s1", purpose="structural", dimensionality="3D", intake_patches=NAMED, user_notes=[],
                        geometry_source=None)
    assert EC.solid_path(s)
    # the talk turn carries the names to the worker (it never reads the database)
    sent = {}
    import meshpipeline.contracts.geometry_check as GC
    monkeypatch.setattr(GC, "enqueue_engineer_talk", lambda **kw: sent.update(kw) or True)
    monkeypatch.setattr(EC, "_write_owed", lambda sid, row: None)
    monkeypatch.setattr(EC, "owed", lambda sid: None)
    assert EC.ask(s, owner_id="u1", text="hello", first=True)
    assert sent["named"] == [{"name": "fixed_end", "role": "fixed"}, {"name": "tip load", "role": "load"}]
    # a session with no named face sends none
    sent.clear()
    assert EC.ask(SimpleNamespace(**{**s.__dict__, "intake_patches": []}), owner_id="u1", text="hi", first=True)
    assert "named" not in sent


# ------------------------------------------------------------------------------------------------- the real run
gmsh_needed = pytest.mark.skipif(not __import__("importlib").util.find_spec("gmsh"), reason="gmsh")


def _env(tmp_path, monkeypatch, replies):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes
    from tests.unit.engineer.test_engineer_live import _stage

    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.contracts import narration
    from meshpipeline.engineer import ports
    from meshpipeline.engineer.ports import Recorded
    monkeypatch.setattr(rtcfg, "WORKSPACE_BASE", str(tmp_path / "base"))
    said = []

    async def asay(publish, text, *, op_id="", quoted=()):
        said.append(text)
        return True
    monkeypatch.setattr(narration, "asay", asay)
    eng = Recorded(replies)
    monkeypatch.setattr(ports, "router_engineer", lambda job_id="", user_id="": eng)
    monkeypatch.setattr(ports, "router_checker", lambda job_id="", user_id="": checker_passes())
    ws = tmp_path / "base" / "jobN" / "generation_0" / "attempt_0"
    _stage(SP.bracket_with_holes(tmp_path), ws)
    return ws, eng


def _replies(groups):
    from tests.unit.engineer.recorded import QUALITY, decide, user

    from meshpipeline.engineer.ports import reply
    lines = [{"id": "A1", "says": "about 6 mm", "kind": "asked", "measure": {"what": "element_size", "where": ["all"]},
              "target": 6.0, "tolerance_pct": 40}, *QUALITY]
    first = [("set_size", {"where": ["all"], "size_mm": 6.0, "sources": {"size_mm": user("6 mm")}}),
             *[("set_group", {"name": n, "faces": f}) for n, f in groups],
             ("state_plan", {"message": "6 mm everywhere, the support and the load named.", "acceptance": lines}),
             ("build", {})]
    return [reply(*first), reply(("look_views", {"show": ["iso"]}), decide("deliver")),
            reply(("report", {"message": "Done: 6 mm everywhere."}))]


def _state():
    return {"purpose": "structural", "intake_patches": NAMED,
            "user_notes": [{"text": "Hold the left end fixed, the load goes on the right end. 6 mm.", "source": "chat",
                            "turn": 1}]}


@gmsh_needed
def test_opus_names_the_support_and_the_load_and_every_file_carries_them(tmp_path, monkeypatch):
    from tests.unit.engineer.test_engineer_live import _Run

    from meshpipeline.engines.gates import GateCtx, run_gates
    from meshpipeline.engines.gmsh import gmsh_runner
    from meshpipeline.engines.gmsh.gates import GMSH_GATES
    ws, eng = _env(tmp_path, monkeypatch, _replies([("fixed_end", ["F1"]), ("tip load", ["F2"])]))
    ok, marker, _o = asyncio.run(FE.drive(ws, _state(), job_id="jobN", publish=None, run=_Run()))
    assert ok, marker
    # Opus was told the names with their roles, in the run's own turn
    turn = json.dumps(eng.requests[0][0])
    assert "The user named these places with a role" in turn and "fixed_end" in turn and "tip load" in turn
    inp = (ws / "mesh.inp").read_text()
    for name in ("fixed_end", "tip_load"):
        assert re.search(rf"\*SURFACE, NAME={name}\b", inp, re.I) and re.search(rf"\*NSET, NSET={name}\b", inp, re.I)
        assert f"$ group {name} = " in (ws / "mesh.bdf").read_text()
    q = json.loads((ws / "quality.json").read_text())
    assert q["groups"] == {"free": "free", "fixed_end": "fixed", "tip_load": "load"}
    assert q["fea"]["floor"]["met"], q["fea"]["floor"]
    # the platform's own finish and checks after the run: the contract holds the delivered groups to the user's names
    fin = gmsh_runner.finalize(str(ws), [{"name": "fixed_end", "type": "fixed"}, {"name": "tip_load", "type": "load"}],
                               "gmsh", "structural")
    assert fin["success"], fin
    # the manifest itself meets the contract (the gate stands aside on Opus's mesh; this is what it would read)
    from meshpipeline.engines.contract import check_contract
    m = json.loads((ws / "mesh_manifest.json").read_text())
    assert m["patch_types"] == {"free": "free", "fixed_end": "fixed", "tip_load": "load"}
    assert check_contract(intake_patches=[{"name": "fixed_end", "type": "fixed"}, {"name": "tip_load", "type": "load"}],
                          manifest_patches={n: m["patches"].get(n, []) for n in ("fixed_end", "tip_load")},
                          manifest_patch_types={"fixed_end": "fixed", "tip_load": "load"})[0]
    ctx = GateCtx(workspace=ws, engine="gmsh", domain="structural",
                  intake_patches=[{"name": "fixed_end", "type": "fixed"}, {"name": "tip_load", "type": "load"}],
                  engine_params={})
    gates_ok, key, why = run_gates(tuple(g for g in GMSH_GATES if not g.flow_only), ctx)
    assert gates_ok, (key, why)


@gmsh_needed
def test_a_build_without_a_named_group_is_caught_and_never_ends_the_run(tmp_path, monkeypatch):
    from tests.unit.engineer.test_engineer_live import _Run

    from meshpipeline.engines.gates import GateCtx
    from meshpipeline.engines.gmsh.gates import _gate_gmsh_region_contract
    ws, eng = _env(tmp_path, monkeypatch, _replies([("fixed_end", ["F1"])]))
    ok, marker, _o = asyncio.run(FE.drive(ws, _state(), job_id="jobN", publish=None, run=_Run()))
    # the build's final check names the group it lacks (Opus reads it in its loop)
    rec = json.loads((ws / FE.ENGINEER_DIR / "session.json").read_text())
    checks = [m["what"] for b in rec["builds"].values() for m in b.get("final_check") or []]
    assert any('"tip load" is not in the solver files' in w for w in checks), checks
    # a mesh is still delivered, the miss said - never a refused run over one name
    assert ok, marker
    q = json.loads((ws / "quality.json").read_text())
    assert not q["fea"]["floor"]["met"]
    ctx = GateCtx(workspace=ws, engine="gmsh", domain="structural", intake_patches=NAMED, engine_params={})
    ctx.manifest = {"patch_types": {"free": "free", "fixed_end": "fixed"}, "patches": {"free": [], "fixed_end": []}}
    assert _gate_gmsh_region_contract(ctx) == (True, "")


@gmsh_needed
def test_opus_asking_before_it_builds_says_its_question_not_a_cad_defect(tmp_path, monkeypatch):
    # a mark Opus could not place (it fell in a bore): it asks, builds nothing, and the run says the question - never
    # "gmsh could not mesh this part ... the CAD has a defect" over a part nobody tried to mesh
    from tests.unit.engineer.test_engineer_live import _Run

    from meshpipeline.contracts.user_notes import read_remarks
    from meshpipeline.engineer.ports import reply
    ask = reply(("ask_user", {"question": "Did you mean the bore wall or the flat face around it?",
                              "readings": ["The bore wall, finer than now", "The flat face around the bore"]}))
    ws, eng = _env(tmp_path, monkeypatch, [ask])
    ok, marker, _o = asyncio.run(FE.drive(ws, _state(), job_id="jobN", publish=None, run=_Run()))
    assert not ok
    said = [str(r.get("text") or "") for r in read_remarks(ws, raw=True) if r.get("by") == "mesh_engineer"]
    assert said and "Did you mean the bore wall" in said[-1] and "- The flat face around the bore" in said[-1]
    assert "Answer here" in said[-1] and "defect" not in said[-1]
