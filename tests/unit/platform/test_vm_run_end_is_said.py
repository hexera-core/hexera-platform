# Responsibility: Pin RUN-4's end of a big-machine run: when the VM's mesh container ends with no result of its own, the
# VM says how (out of memory, stopped at the machine's wall, an exit code), the worker reads that at once - an out of
# memory end runs the same case one machine up - and the stop says it as a mesher that RAN and stopped part way.
# Boundaries: the exchange and the VM are stood in for; nothing runs in the cloud.
from __future__ import annotations

from meshpipeline.adapters.mesh_execution import cloud_run_client as C
from meshpipeline.adapters.mesh_execution import gce_vm as G
from meshpipeline.contracts import mesh_execution as ME
from meshpipeline.contracts.failure_cause import FailureCause, describe
from meshpipeline.pipeline import executor as X

# dev-areen job 4ee9e54f (10 Dec): a true-size propeller's hex core worked 55 minutes on a c2d-standard-32, its
# beacon then stopped with no result; the worker waited 20 minutes of silence and the stop read "the service that
# runs the mesher failed to take the job or to return its result" - for a mesher that had worked an hour.
VM = {"where": "gce", "machine": "c2d-standard-32"}


def test_an_out_of_memory_end_runs_the_same_case_one_machine_up():
    out = C._vm_ended("bodyfit", {"why": G.END_OUT_OF_MEMORY, "exit_code": "137"}, VM)
    assert out["out_of_memory"] is True                       # contracts/native_time.run_off_the_wall steps up (RUN-3)
    assert out["rc"] == ME.RC_INFRASTRUCTURE and C.GONE_MARKER in out["log_tail"]
    assert "ran out of memory part way through the mesh" in out["log_tail"]


def test_an_end_at_the_wall_or_an_exit_is_a_run_that_ran_and_stopped():
    wall = C._vm_ended("bodyfit", {"why": G.END_DEADLINE, "exit_code": "143"}, VM)
    assert "still working" in wall["log_tail"] and not wall.get("out_of_memory")
    crash = C._vm_ended("bodyfit", {"why": G.END_EXIT, "exit_code": "1"}, None)
    assert "exit code 1" in crash["log_tail"] and "the mesh VM" in crash["log_tail"]


def test_the_stop_says_which_outage_it_was_off_the_run_record(tmp_path, monkeypatch):
    from meshpipeline.contracts import mesh_machine as MM
    monkeypatch.setattr(MM, "read", lambda ws: VM)
    ME.open_native_record(tmp_path)
    ME._note_native_run(tmp_path, C._vm_ended("bodyfit", {"why": G.END_EXIT, "exit_code": "137"}, VM))
    cause, facts = X._no_mesh_cause({"engine": "bodyfit"}, tmp_path, FailureCause.ENGINE_CRASHED.value,
                                    {"engine": "hex core"})
    assert cause == FailureCause.RUN_INFRASTRUCTURE.value
    assert facts["not_run"]["where"] == "gce" and C.GONE_MARKER in facts["not_run"]["error"]
    what, nxt = describe(cause, facts)
    assert what.startswith("The mesher was building your mesh when its machine stopped part way through")
    assert "failed to take the job" not in what and "run it again" in nxt


def test_a_run_never_heard_from_keeps_its_own_words(tmp_path, monkeypatch):
    from meshpipeline.contracts import mesh_machine as MM
    monkeypatch.setattr(MM, "read", lambda ws: VM)
    ME.open_native_record(tmp_path)
    ME._note_native_run(tmp_path, C._fail("bodyfit", f"{C.NEVER_HEARD_MARKER} a c2d-standard-32 VM was started but "
                                                      "its mesher never reported in 30 minutes"))
    cause, facts = X._no_mesh_cause({"engine": "bodyfit"}, tmp_path, FailureCause.ENGINE_CRASHED.value, {})
    what, _ = describe(cause, facts)
    assert "never began" in what
