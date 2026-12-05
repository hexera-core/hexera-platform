# Responsibility: Verify that a flow run's time limits never leave it with no mesh where the last rung could still make one (docs/RULES.md TIME-24..26).
# Boundaries: agents/builder/agent.attempt_guard_s, agents/builder/invoke (the rules plan after a timeout), agents/builder/executor's
# tool-work marker and pipeline/graph's routing after a guard trip on the wrap rung; nothing native runs and no clock decides.
from __future__ import annotations

import asyncio
import threading
import time
import types

import pytest

import meshpipeline.agents.builder.agent as agent
import meshpipeline.agents.builder.attempt_capture as attempt_capture
import meshpipeline.agents.builder.executor as executor
import meshpipeline.agents.builder.invoke as invoke
import meshpipeline.agents.builder.settings as bcfg
import meshpipeline.settings.policy as pol
from meshpipeline.agents.builder.budget import AttemptBudget
from meshpipeline.contracts import work_limits as W
from meshpipeline.contracts.failure_cause import FailureCause
from meshpipeline.engines import determinism as det
from meshpipeline.pipeline import cfd_wrap as cw
from meshpipeline.pipeline import graph as G

# #
# TIME-24: the wrap rung's own time is the guard of its attempts
# #


def _budget(remaining: int, attempt: int = 3600) -> AttemptBudget:
    return AttemptBudget(deadline_epoch=0.0, remaining_s=remaining, attempt_timeout_s=min(attempt, remaining))


def test_a_wrap_step_is_guarded_by_the_rung_s_own_time_not_the_builder_s_hour(monkeypatch):
    monkeypatch.setattr(pol, "CFD_WRAP_TIME_S", 7200)
    on_rung = {"cfd_wrap": {"tried": True, "steps": ["cfmesh", "snappy"], "step": 0}}
    # off the rung: the builder's hour per attempt, as before (TIME-5)
    assert agent.attempt_guard_s(_budget(9000), {}) == 3600
    # on the rung: the two hours LAD-cfd-5 promises each step
    assert agent.attempt_guard_s(_budget(9000), on_rung) == 7200
    # ...never more than what the builder has left, and never less than the hour it had before
    assert agent.attempt_guard_s(_budget(5000), on_rung) == 5000
    assert agent.attempt_guard_s(_budget(1000), on_rung) == 1000


# #
# TIME-25: a wrap step its guard stopped hands the skin to the rung's next engine
# #


def _tripped(**over) -> dict:
    state = {"job_id": "j", "engine": "cfmesh", "retry_count": 3, "executor_success": False,
             "purpose": "internal_flow", "executor_failed_gate": "finalize",
             "executor_failure_cause": FailureCause.ENGINE_TIMED_OUT.value,
             "executor_failure_facts": {"engine": "cfMesh",
                                        "guard": {"where": "builder.attempt", "guard_s": 7200.0}},
             "cfd_wrap": {"tried": True, "engine": "cfmesh", "steps": ["cfmesh", "snappy"], "step": 0,
                          "attempt": 3}}
    state.update(over)
    return state


def test_a_wrap_step_stopped_by_its_guard_moves_to_the_rung_s_next_engine():
    # abc 00136432 (board, 28 Nov): cfMesh's wrap step ran out of time twice, snappyHexMesh never got the skin
    assert G.route_after_executor(_tripped()) == "node_cfd_wrap"
    # ...after a replay too: the rung's next engine is still owed its turn
    assert G.route_after_executor(_tripped(guard_replay_count=1)) == "node_cfd_wrap"


def test_the_rung_s_last_step_stopped_by_its_guard_routes_as_before():
    last = {"tried": True, "engine": "snappy", "steps": ["cfmesh", "snappy"], "step": 1, "attempt": 4}
    assert G.route_after_executor(_tripped(cfd_wrap=last)) == "node_guard_replay"
    assert G.route_after_executor(_tripped(cfd_wrap=last, guard_replay_count=1)) == G.END
    # off the rung a trip is replayed as it always was (TIME-3)
    assert G.route_after_executor(_tripped(cfd_wrap={})) == "node_guard_replay"
    # and a dispute rebuild keeps its own path
    assert G.route_after_executor(_tripped(user_dispute={"why": "x"})) == "node_guard_replay"


def test_the_next_wrap_step_says_in_plain_words_why_and_has_its_own_time(monkeypatch):
    import meshpipeline.pipeline.engine_select as es
    said: list[str] = []

    async def _say(job_id, note, op_id):
        said.append(note)
    monkeypatch.setattr(es, "_publish", _say)
    monkeypatch.setattr(pol, "CFD_WRAP_TIME_S", 7200)
    st = _tripped(pipeline_deadline_epoch=time.time() + 5, builder_deadline_epoch=time.time() + 5)
    out = asyncio.run(cw.node_cfd_wrap(st))
    assert out["engine"] == "snappy" and out["cfd_wrap"]["step"] == 1
    assert out["pipeline_deadline_epoch"] >= time.time() + 7200 - 60
    assert said and "ran out of time" in said[-1] and "Trying a snapped cube mesh" in said[-1], said


# #
# TIME-26: no second copy of the work beside an attempt whose own work outlived its guard
# #


@pytest.fixture
def _node(monkeypatch):
    from tests.execution_publisher_double import install
    install(monkeypatch, agent)
    monkeypatch.setattr(attempt_capture, "TrainingLogger",
                        lambda job_id, *a, **k: types.SimpleNamespace(log=lambda kind, **kw: None))

    def run(tmp_path, loop):
        import meshpipeline.agents.builder.loop as builder_loop
        monkeypatch.setattr(builder_loop, "_run_tool_loop", loop)
        monkeypatch.setattr(invoke, "get_spec", lambda *_a, **_k: types.SimpleNamespace(build_driver=None),
                            raising=False)
        state = {"job_id": "job-t26", "engine": "cfmesh", "retry_count": 0, "builder_mode": "initial",
                 "geometry": {}, "request_txt": "author a mesh", "review_brief_txt": "criteria",
                 "intake_patches": [{"name": "wall", "type": "wall"}], "openfoam_workspace": str(tmp_path),
                 "dimensionality": "3D", "purpose": "internal_flow", "engine_params": {}}
        return asyncio.run(agent.node_builder(state))
    return run


def test_an_attempt_whose_own_work_outlived_its_guard_is_the_guard_s_trip_not_a_rules_plan_copy(tmp_path, _node):
    calls: list[bool] = []
    release = threading.Event()
    workers: list[threading.Thread] = []

    async def _loop(messages, workspace, **kw):
        calls.append(kw.get("provider_call") is not None)
        if kw.get("provider_call") is not None:
            return "Submitted by the rules plan.", list(messages)
        # the attempt's staging is still working in its thread when the loop's guard runs out
        started = threading.Event()

        def _work():
            started.set()
            release.wait(30)
        t = threading.Thread(target=executor._working, args=(workspace, _work), daemon=True)
        t.start()
        workers.append(t)
        started.wait(5)
        raise TimeoutError()
    try:
        out = _node(tmp_path, _loop)
    finally:
        release.set()
        for t in workers:
            t.join(5)
    assert calls == [False], "the rules plan started a second copy beside the work still running"
    trips = det.guard_trips(out["openfoam_workspace"])
    assert trips and trips[-1]["where"] == "builder.attempt", trips
    assert not executor.tool_work_running(out["openfoam_workspace"]), "the marker outlived the work"


def test_an_ai_builder_that_ran_out_of_time_on_its_own_is_still_built_by_the_rules_plan(tmp_path, _node):
    # AIG-1 is unchanged when no tool work is still running: the model's own time ran out
    calls: list[bool] = []

    async def _loop(messages, workspace, **kw):
        calls.append(kw.get("provider_call") is not None)
        if kw.get("provider_call") is not None:
            return "Submitted by the rules plan.", list(messages)
        raise TimeoutError()
    _node(tmp_path, _loop)
    assert calls == [False, True]


def test_the_tool_work_marker_counts_each_call_until_its_thread_really_ends(tmp_path):
    go = threading.Event()
    t = threading.Thread(target=executor._working, args=(tmp_path, go.wait, 10), daemon=True)
    t.start()
    for _ in range(100):
        if executor.tool_work_running(tmp_path):
            break
        time.sleep(0.01)
    assert executor.tool_work_running(tmp_path)
    go.set()
    t.join(5)
    assert not executor.tool_work_running(tmp_path)
    # an error in the work still clears it
    with pytest.raises(ValueError):
        executor._working(tmp_path, int, "x")
    assert not executor.tool_work_running(tmp_path)


def test_the_rules_are_listed_with_the_time_rules():
    assert {"TIME-24", "TIME-25", "TIME-26"} <= set(W.TIME_RULES)
    assert bcfg.BUILDER_LOOP_TIMEOUT > 0


# #
# LAD-cfd-16: the wrapped skin of a flow through a part bounds the fluid alone
# #


def _pipe(r=0.02, length=0.3, n=48):
    import numpy as np
    th = np.linspace(0, 2 * np.pi, n, endpoint=False)
    ring = np.stack([r * np.cos(th), r * np.sin(th)], axis=1)
    z0, z1 = -length / 2, length / 2
    T, L = [], []
    for i in range(n):
        p, q = ring[i], ring[(i + 1) % n]
        a, b = np.r_[p, z0], np.r_[q, z0]
        c, d = np.r_[q, z1], np.r_[p, z1]
        T += [(a, b, c), (a, c, d)]
        L += ["wall", "wall"]
        T.append((np.r_[0, 0, z0], b, a))
        L.append("inlet")
        T.append((np.r_[0, 0, z1], d, c))
        L.append("outlet")
    return np.asarray(T, dtype=np.float64), np.asarray(L, dtype=object)


def test_a_wrapped_fluid_boundary_is_recorded_as_bounding_the_fluid_alone(tmp_path, monkeypatch):
    import json

    from meshpipeline.cad import surface_wrap as sw
    from meshpipeline.cad.stl_io import write_stl_binary
    monkeypatch.setattr(sw, "WRAP_GRID_CUBES", 400_000)
    T, L = _pipe()
    out = tmp_path / "_internal_stls"
    out.mkdir()
    stls = {}
    for key in ("wall", "inlet", "outlet"):
        stls[key] = str(out / f"{key}.stl")
        write_stl_binary(stls[key], T[L == key])
    (tmp_path / sw.WRAP_REQUEST_FILE).write_text(json.dumps({"flow": "internal"}))
    # the staging read the part as a hollow wall (its metal and its bore in one skin): before, the wrap kept that
    # mark and cfMesh cut a bore out of the wrapped skin again (abc 00136432: three hours of rays)
    rec = {"stls": stls, "interior_point": [0.0, 0.0, 0.0], "wall_bounds_fluid": False,
           "openings": {"inlet": {}, "outlet": {}}}
    got = sw.wrap_staged_if_asked(rec, out)
    assert got["wrapped"] is True
    assert got["wall_bounds_fluid"] is True, "the wrap is the fluid's own boundary (LAD-cfd-16)"
    assert sw.RULE_WRAP_BOUNDS_FLUID == "LAD-cfd-16"
    # nothing changes where the run asked for no wrap
    (tmp_path / sw.WRAP_REQUEST_FILE).unlink()
    plain = {"stls": stls, "wall_bounds_fluid": False}
    assert sw.wrap_staged_if_asked(plain, out) is plain and plain["wall_bounds_fluid"] is False


# #
# TIME-27: with a kept mesh in hand, the whole attempt ends by the hand-back time
# #


def test_a_guard_is_held_to_the_kept_mesh_s_hand_back_time(tmp_path):
    from meshpipeline.contracts import native_time as NT
    assert NT.within_handback(tmp_path, 3600) == 3600          # no kept mesh: as before
    NT.hold_for_handback(tmp_path, time.time() + 500)
    assert 490 <= NT.within_handback(tmp_path, 3600) <= 500
    assert NT.within_handback(tmp_path, 100) == 100
    NT.hold_for_handback(tmp_path, time.time() - 10)            # past it: the least a held run is given
    assert NT.within_handback(tmp_path, 3600) == NT.HANDBACK_MIN_S


def test_an_attempt_after_a_kept_mesh_is_guarded_by_the_hand_back_time_not_the_builder_s_hour(tmp_path, _node,
                                                                                              monkeypatch):
    # abc 00025560 (board, 28 Nov): snappyHexMesh's sound mesh was kept, cfMesh's attempt then ran on until the
    # board's own limit stopped the whole run; its native runs were held to the hand-back time, the rest was not
    from meshpipeline.contracts import native_time as NT
    from meshpipeline.engines import resolution_policy as rp
    monkeypatch.setattr(rp, "deliverable_sound", lambda state: {"attempt": 1})
    seen: list[int] = []

    async def _loop(messages, workspace, **kw):
        seen.append(int(kw.get("loop_timeout") or 0))
        return "done", list(messages)
    deadline = time.time() + NT.HANDBACK_RESERVE_S + 300
    import meshpipeline.agents.builder.loop as builder_loop
    monkeypatch.setattr(builder_loop, "_run_tool_loop", _loop)
    monkeypatch.setattr(invoke, "get_spec", lambda *_a, **_k: types.SimpleNamespace(build_driver=None),
                        raising=False)
    state = {"job_id": "job-t27", "engine": "cfmesh", "retry_count": 1, "builder_mode": "retry",
             "geometry": {}, "request_txt": "author a mesh", "review_brief_txt": "criteria",
             "intake_patches": [{"name": "wall", "type": "wall"}], "openfoam_workspace": str(tmp_path),
             "dimensionality": "3D", "purpose": "external_cfd", "engine_params": {},
             "pipeline_deadline_epoch": deadline}
    asyncio.run(agent.node_builder(state))
    assert seen and 0 < seen[0] <= 300, seen
    # ...and with no kept mesh the builder's hour stands
    monkeypatch.setattr(rp, "deliverable_sound", lambda state: None)
    seen.clear()
    asyncio.run(agent.node_builder({**state, "pipeline_deadline_epoch": time.time() + 6 * 3600}))
    assert seen and 300 < seen[0] <= bcfg.BUILDER_LOOP_TIMEOUT, seen


# #
# TIME-27, enforced: the hand-back time stops the attempt's own work, by the wall clock
# #


def test_the_hand_back_time_stops_a_deterministic_driver_by_the_wall_clock(tmp_path, monkeypatch):
    # code review of #556: the driver was awaited with no timer, so its staging and measuring could run past the
    # hand-back time (the model-led loop's clock also stands still while a mesher runs)
    from tests.execution_publisher_double import install

    from meshpipeline.contracts import native_time as NT
    from meshpipeline.engines import resolution_policy as rp
    install(monkeypatch, agent)
    monkeypatch.setattr(attempt_capture, "TrainingLogger",
                        lambda job_id, *a, **k: types.SimpleNamespace(log=lambda kind, **kw: None))
    monkeypatch.setattr(rp, "deliverable_sound", lambda state: {"attempt": 1})
    monkeypatch.setattr(NT, "HANDBACK_MIN_S", 0)
    monkeypatch.setattr(NT, "HANDBACK_RESERVE_S", 0)
    ran: list[str] = []

    async def _slow_driver(workspace, st, *, job_id, publish, source_path, run):
        ran.append("started")
        await asyncio.sleep(30)
        ran.append("finished")
        return True, "authored", run.outcome(produced_deliverable=True)
    monkeypatch.setattr(invoke, "get_spec", lambda *_a, **_k: types.SimpleNamespace(build_driver=_slow_driver),
                        raising=False)
    state = {"job_id": "job-t27b", "engine": "snappy", "retry_count": 1, "builder_mode": "retry",
             "geometry": {}, "request_txt": "author a mesh", "review_brief_txt": "criteria",
             "intake_patches": [{"name": "wall", "type": "wall"}], "openfoam_workspace": str(tmp_path),
             "dimensionality": "3D", "purpose": "internal_flow", "engine_params": {},
             "pipeline_deadline_epoch": time.time() + 3.0}
    t0 = time.monotonic()
    out = asyncio.run(agent.node_builder(state))
    assert time.monotonic() - t0 < 15, "the driver ran on past the hand-back time"
    assert ran == ["started"]
    trips = det.guard_trips(out["openfoam_workspace"])
    assert trips and trips[-1]["rule"] == W.TIME_HELD_ATTEMPT, trips
    # the trip ends the attempt (never one of the optional steps that keep it going), so the route delivers the kept mesh
    assert W.ends_attempt(trips[-1])


def test_no_hold_no_wall_clock(tmp_path):
    async def _work():
        await asyncio.sleep(0.05)
        return "done"
    assert asyncio.run(agent._held_to_handback(_work(), tmp_path, job_id="j")) == ("done", False)


def test_a_thread_of_a_stopped_attempt_starts_no_native_run_after_the_hand_back_time(tmp_path, monkeypatch):
    from meshpipeline.contracts import mesh_execution as ME
    from meshpipeline.contracts import native_time as NT
    calls: list[str] = []

    class _Exec:
        def run(self, workspace, *, engine, timeout):
            calls.append(engine)
            return {"rc": 0, "timed_out": False}
    monkeypatch.setattr(ME, "_executor", _Exec())
    monkeypatch.setattr(ME, "_launch_check", None)
    NT.hold_for_handback(tmp_path, time.time() - 5)
    token = NT.IN_HELD_ATTEMPT.set(True)
    try:
        res = ME.run_mesh(tmp_path, engine="snappy", timeout=60)
    finally:
        NT.IN_HELD_ATTEMPT.reset(token)
    assert res.get("handback_passed") and res.get("timed_out") and calls == []
    # outside the held attempt (the executor's own runs afterwards) nothing is refused
    assert ME.run_mesh(tmp_path, engine="snappy", timeout=60)["rc"] == 0 and calls == ["snappy"]
