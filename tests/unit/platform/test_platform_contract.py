# Responsibility: Verify a build skew between the API, the worker and the mesh job makes a job WAIT, never fail.
# Boundaries: the contract fingerprint, the Celery header guard, and the mesh job's refusal + the worker's resubmission.
"""25 Oct, dev-areen: the API and the mesh job moved to a new build while the worker fleet stayed on
the old one. Merges to main always leave the fleet behind (deploy.yml), so the two sides must
agree on what passes between them - and when they do not, the job waits for a side that matches."""
from __future__ import annotations

import pytest

from meshpipeline.application import platform_contract as pc

# --- the run contract (API -> worker) ------------------------------------------------------------


def test_the_run_contract_is_a_short_stable_fingerprint():
    c = pc.run_contract()
    assert len(c) == 12 and int(c, 16) >= 0
    pc.run_contract.cache_clear()
    assert pc.run_contract() == c


def test_a_new_run_argument_changes_the_contract(monkeypatch):
    # an argument the API adds is a TypeError in an old worker: exactly what the contract must catch
    from meshpipeline.application import dispatch_contract
    before = pc.run_contract()
    real = dispatch_contract.accepted_keys
    monkeypatch.setattr(dispatch_contract, "accepted_keys", lambda: real() | {"a_new_argument"})
    pc.run_contract.cache_clear()
    try:
        assert pc.run_contract() != before
    finally:
        monkeypatch.undo()
        pc.run_contract.cache_clear()


def test_the_contract_is_never_the_build():
    # merges deploy the API without the fleet: keying on the build would stall every job after a merge
    import inspect
    src = inspect.getsource(pc.run_contract)
    assert "sha" not in src.lower().replace("sha256", "") and "BUILD" not in src


class _Req:
    def __init__(self, **kw):
        self.headers = kw.pop("headers", None)
        self.__dict__.update(kw)


def test_the_header_is_read_from_the_request_or_its_headers():
    assert pc.message_contract(_Req(hexera_contract="abc")) == "abc"
    assert pc.message_contract(_Req(headers={"hexera_contract": "def"})) == "def"
    assert pc.message_contract(_Req()) == ""
    assert pc.message_contract(None) == ""


def test_no_stamp_or_the_same_stamp_runs_another_stamp_waits():
    assert not pc.mismatch("")                       # an API from before this: runs as always
    assert not pc.mismatch(pc.run_contract())
    assert pc.mismatch("0123456789ab")


def _waiting(_job_id):
    return pc.WAITING


def test_holding_tells_the_user_and_requeues_with_a_countdown_never_a_sleep(monkeypatch):
    notes, requeued = [], []

    class _Pub:
        def note(self, text, op_id=""):
            notes.append((text, op_id))

    import meshpipeline.contracts.event_stream as es
    monkeypatch.setattr(es, "publisher", lambda job_id, agent=None: _Pub())
    import time as _time
    monkeypatch.setattr(_time, "sleep", lambda s: pytest.fail("the hold must not sleep in the task"))
    out = pc.hold_for_update("job-1", seen="0123456789ab", standing=_waiting, now=lambda: 1000.0,
                             requeue=lambda countdown, headers: requeued.append((countdown, headers)))
    assert out["status"] == "waiting_for_platform_update"
    assert notes and "platform is updating" in notes[0][0].lower()
    assert notes[0][1] == f"platform_updating:0123456789ab:{pc.run_contract()}"  # repeats dedupe
    # the wait is the broker's countdown; the stamp and the first hold's time travel with it
    assert requeued == [(pc.HOLD_S, {pc.HEADER: "0123456789ab", pc.HELD_SINCE_HEADER: "1000"})]


@pytest.fixture
def _quiet(monkeypatch):
    import meshpipeline.contracts.event_stream as es
    monkeypatch.setattr(es, "publisher", lambda job_id, agent=None: None)


def test_a_later_hold_keeps_the_first_hold_time(_quiet):
    requeued = []
    pc.hold_for_update("job-1", seen="x" * 12, standing=_waiting, first_held=500.0, now=lambda: 900.0,
                       requeue=lambda countdown, headers: requeued.append(headers))
    assert requeued[0][pc.HELD_SINCE_HEADER] == "500"


def test_the_first_hold_time_is_read_back_from_the_message():
    assert pc.held_since(_Req(hexera_contract_held_since="1234")) == 1234.0
    assert pc.held_since(_Req(headers={"hexera_contract_held_since": "99"})) == 99.0
    assert pc.held_since(_Req()) is None
    assert pc.held_since(_Req(hexera_contract_held_since="garbage")) is None


def test_a_note_that_cannot_be_sent_still_requeues(monkeypatch):
    import meshpipeline.contracts.event_stream as es

    def boom(*_a, **_k):
        raise RuntimeError("no stream")
    monkeypatch.setattr(es, "publisher", boom)
    requeued = []
    pc.hold_for_update("job-1", seen="x" * 12, standing=_waiting,
                       requeue=lambda countdown, headers: requeued.append(1))
    assert requeued == [1]


# --- a message for a job that is not waiting ----------------------------------------------------------


@pytest.mark.parametrize("standing", [pc.TERMINAL, pc.MISSING, pc.OWNED])
def test_a_message_for_a_job_that_is_not_waiting_is_dropped_never_requeued(monkeypatch, caplog, standing):
    # 3 Dec, shared dev: a job that succeeded on 11 Nov came round every 30 s on two workers
    notes, requeued, failed = [], [], []
    import meshpipeline.contracts.event_stream as es
    monkeypatch.setattr(es, "publisher", lambda job_id, agent=None: notes.append(job_id))
    with caplog.at_level("WARNING", logger=pc.logger.name):
        out = pc.hold_for_update("job-1", seen="0123456789ab", standing=lambda _j: standing,
                                 fail=failed.append,
                                 requeue=lambda countdown, headers: requeued.append(1))
    assert out["status"] == "dropped_stale_message" and out["job"] == standing
    assert requeued == [] and notes == [] and failed == []         # not held, nobody told, nothing written
    assert len([r for r in caplog.records if "dropped" in r.getMessage()]) == 1


def test_an_unreadable_job_is_held_as_before(monkeypatch):
    monkeypatch.setattr(pc, "_job_standing", lambda job_id: (_ for _ in ()).throw(OSError("db down")))
    assert pc.job_standing("job-1") == pc.UNKNOWN
    requeued = []
    import meshpipeline.contracts.event_stream as es
    monkeypatch.setattr(es, "publisher", lambda job_id, agent=None: None)
    out = pc.hold_for_update("job-1", seen="x" * 12, standing=lambda _j: pc.UNKNOWN,
                             requeue=lambda countdown, headers: requeued.append(1))
    assert out["status"] == "waiting_for_platform_update" and requeued == [1]


# --- the hold limit -----------------------------------------------------------------------------------


def test_a_job_held_past_the_limit_is_failed_as_never_started_not_requeued(monkeypatch):
    requeued, failed = [], []
    limit = pc.hold_limit_s()
    out = pc.hold_for_update("job-1", seen="x" * 12, standing=_waiting, first_held=100.0,
                             now=lambda: 100.0 + limit, fail=lambda j: failed.append(j) or True,
                             requeue=lambda countdown, headers: requeued.append(1))
    assert out["status"] == "failed" and out["reason"] == "platform_update_wait_limit"
    assert failed == ["job-1"] and requeued == []


def test_a_job_that_moved_on_at_the_limit_is_left_alone_and_the_message_dropped():
    out = pc.hold_for_update("job-1", seen="x" * 12, standing=_waiting, first_held=0.0,
                             now=lambda: pc.hold_limit_s() + 1, fail=lambda j: False,
                             requeue=lambda countdown, headers: pytest.fail("not requeued"))
    assert out["status"] == "dropped_stale_message"


def test_just_under_the_limit_it_still_waits(_quiet):
    requeued = []
    pc.hold_for_update("job-1", seen="x" * 12, standing=_waiting, first_held=0.0,
                       now=lambda: pc.hold_limit_s() - 1, fail=lambda j: pytest.fail("not yet"),
                       requeue=lambda countdown, headers: requeued.append(1))
    assert requeued == [1]


def test_the_limit_is_the_reapers_never_started_ceiling(monkeypatch):
    import meshpipeline.settings.policy as polcfg
    monkeypatch.setattr(polcfg, "STALLED_JOB_TIMEOUT_HOURS", 3)
    assert pc.hold_limit_s() == 3 * 3600.0


def test_the_never_started_failure_is_a_compare_and_set_on_an_unheld_waiting_job():
    import inspect
    src = inspect.getsource(pc._fail_never_started)
    assert "status.in_([JobStatus.pending, JobStatus.queued])" in src
    assert "active_worker_token.is_(None)" in src
    assert "never_started_result" in src


# --- the Celery seam ------------------------------------------------------------------------------


def test_the_launch_stamps_the_contract(monkeypatch):
    import asyncio

    import meshpipeline.adapters.pipeline_execution.celery as cel
    task = _Task()
    monkeypatch.setattr(cel, "run_simulation", task)
    import meshpipeline.application.dispatch_contract as dc
    monkeypatch.setattr(dc, "to_run_kwargs", lambda payload, where="": {"job_id": "j1"})
    asyncio.run(cel.launch(None, "j1", {"schema_version": 2}))
    assert task.sent[0]["task_id"] == "j1"
    assert task.sent[0]["headers"] == {pc.HEADER: pc.run_contract()}


class _Task:
    """Stands in for the Celery task object (the unit tier's Celery decorator returns the bare function)."""

    def __init__(self):
        self.sent = []

    def apply_async(self, **k):
        self.sent.append(k)


def _call_task(monkeypatch, *, stamp):
    import meshpipeline.adapters.pipeline_execution.celery as cel
    ran, held = [], []
    monkeypatch.setattr(cel, "run_pipeline", lambda **k: ran.append(k) or {"status": "completed"})
    task = _Task()

    def fake_hold(job_id, *, seen, requeue, first_held=None):
        held.append((job_id, seen))
        monkeypatch.setattr(cel, "run_simulation", task)   # the re-publish goes through the task
        requeue(pc.HOLD_S, {pc.HEADER: seen, pc.HELD_SINCE_HEADER: "1"})
        return {"status": "waiting_for_platform_update"}
    monkeypatch.setattr(pc, "hold_for_update", fake_hold)
    request = _Req(id="j1", **({pc.HEADER: stamp} if stamp is not None else {}))
    kwargs = {"job_id": "j1", "owner_id": "o"}
    out = cel.held_for_update(request, kwargs)
    if out is None:
        out = cel.run_pipeline(**kwargs)
    return out, ran, held, task.sent


def test_the_task_checks_the_contract_before_it_runs():
    import inspect

    import meshpipeline.adapters.pipeline_execution.celery as cel
    src = inspect.getsource(cel.run_simulation)
    assert src.index("held_for_update(") < src.index("run_pipeline(**kwargs)")


def test_a_job_stamped_with_another_contract_is_held_and_put_back(monkeypatch):
    out, ran, held, requeued = _call_task(monkeypatch, stamp="0123456789ab")
    assert ran == []                                       # never run into code that cannot read it
    assert held == [("j1", "0123456789ab")]
    assert requeued == [{"kwargs": {"job_id": "j1", "owner_id": "o"}, "task_id": "j1",
                         "headers": {pc.HEADER: "0123456789ab", pc.HELD_SINCE_HEADER: "1"},
                         "countdown": pc.HOLD_S}]
    assert out["status"] == "waiting_for_platform_update"


@pytest.mark.parametrize("stamp", [None, "same"])
def test_an_unstamped_or_matching_job_runs(monkeypatch, stamp):
    out, ran, held, _ = _call_task(monkeypatch, stamp=pc.run_contract() if stamp == "same" else None)
    assert ran == [{"job_id": "j1", "owner_id": "o"}] and held == []


# --- the worker <-> mesh job half --------------------------------------------------------------------


def test_the_mesh_job_refuses_another_exchange_contract_without_meshing():
    from meshpipeline.contracts.mesh_execution import (
        MESH_EXCHANGE_VERSION,
        PLATFORM_UPDATING_KEY,
        PLATFORM_UPDATING_TAG,
        RC_INFRASTRUCTURE,
    )
    from meshpipeline.runtime.mesh_runner import contract_refusal
    assert contract_refusal("") is None                      # a worker from before: meshes as always
    assert contract_refusal(str(MESH_EXCHANGE_VERSION)) is None
    r = contract_refusal(str(MESH_EXCHANGE_VERSION + 1))
    assert r["rc"] == RC_INFRASTRUCTURE and r[PLATFORM_UPDATING_KEY]
    assert r["log_tail"].startswith(PLATFORM_UPDATING_TAG)


def test_the_invocation_carries_the_contract():
    from meshpipeline.runtime.mesh_invocation import from_environment
    inv = from_environment({"INPUT_URI": "gs://b/i", "OUTPUT_URI": "gs://b/o", "HEXERA_MESH_CONTRACT": "7"})
    assert inv.contract == "7"
    assert from_environment({"INPUT_URI": "gs://b/i", "OUTPUT_URI": "gs://b/o"}).contract == ""


def test_both_routes_send_the_mesh_contract(monkeypatch):
    import meshpipeline.adapters.mesh_execution.cloud_run_client as crc
    import meshpipeline.adapters.mesh_execution.gce_vm as vm
    from meshpipeline.contracts.mesh_execution import MESH_CONTRACT_ENV, MESH_EXCHANGE_VERSION
    body = vm.instance_body(name="n", zone="z", machine="m", image="i", account="", input_uri="a",
                            output_uri="b", engine="gmsh", timeout=60, disk_gb=200)
    meta = {i["key"]: i["value"] for i in body["metadata"]["items"]}
    assert meta["mesh-contract"] == str(MESH_EXCHANGE_VERSION)
    assert meta["mesh-run"].split("|")[5] == str(MESH_EXCHANGE_VERSION)
    assert '-e HEXERA_MESH_CONTRACT="$CON"' in vm.STARTUP_SCRIPT
    assert "read -r ID IN OUT ENG T CON SNAP RANKS IMG" in vm.STARTUP_SCRIPT

    sent = {}

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            pass

    import requests
    monkeypatch.setattr(requests, "post", lambda url, json=None, **k: sent.update(json) or _Resp())
    monkeypatch.setattr(crc, "_access_token", lambda: "t")
    monkeypatch.setattr(crc, "_operation_reference", lambda resp, engine: "op")
    crc._trigger_job(input_uri="a", output_uri="b", engine="gmsh", timeout=60)
    env = {e["name"]: e["value"] for e in sent["overrides"]["containerOverrides"][0]["env"]}
    assert env[MESH_CONTRACT_ENV] == str(MESH_EXCHANGE_VERSION)


class _Blob:
    def __init__(self, bucket, key):
        self.b, self.key = bucket, key

    def upload_from_string(self, *_a, **_k):
        self.b.uploaded.append(self.key)

    def delete(self):
        self.b.deleted.append(self.key)


class _Bucket:
    def __init__(self):
        self.uploaded, self.deleted = [], []

    def blob(self, key, **_k):
        return _Blob(self, key)


def _exchange_with(monkeypatch, results, *, total_s=None):
    import meshpipeline.adapters.mesh_execution.cloud_run_client as crc
    import meshpipeline.adapters.mesh_execution.gcs_exchange as gx
    import meshpipeline.settings.providers as provcfg
    for k, v in {"GCP_PROJECT_ID": "p", "GCP_MESH_BUCKET": "bkt", "CLOUDRUN_JOB": "job",
                 "GCP_REGION": "us-central1"}.items():
        monkeypatch.setattr(provcfg, k, v, raising=False)
    bucket = _Bucket()
    starts, slept = [], []

    class _Client:
        def bucket(self, name):
            return bucket
    monkeypatch.setattr(gx, "storage_client", lambda: _Client())
    monkeypatch.setattr(crc, "_tar_dir", lambda ws: b"tar")
    monkeypatch.setattr(crc, "_start", lambda *a, **k: starts.append(1) or None)
    seq = list(results)
    monkeypatch.setattr(crc, "_poll_gcs_json", lambda *a, **k: seq.pop(0))
    monkeypatch.setattr(crc.time, "sleep", slept.append)
    monkeypatch.setattr(crc, "abandonment_reason", lambda: None)
    if total_s is not None:
        monkeypatch.setattr(crc, "UPDATING_TOTAL_S", total_s)
    out = crc.run_mesh_remote("/nonexistent-ws", engine="gmsh", timeout=60, operation_key="a" * 64)
    return out, bucket, starts, slept


def _updating():
    from meshpipeline.runtime.mesh_runner import contract_refusal
    return contract_refusal("999")


def test_the_worker_clears_the_refusal_and_submits_again(monkeypatch):
    from meshpipeline.adapters.mesh_execution.exchange_coordinates import coordinates_for
    from meshpipeline.contracts.mesh_execution import RC_TIMED_OUT
    out, bucket, starts, slept = _exchange_with(monkeypatch, [_updating(), None])
    c = coordinates_for("a" * 64)
    assert len(starts) == 2                                   # the same input, submitted again
    assert {c.result_object_key, c.output_object_key} <= set(bucket.deleted)
    assert c.input_object_key not in bucket.deleted
    assert slept == [60]
    assert out["rc"] == RC_TIMED_OUT                           # the second run's own outcome stands


def test_a_long_update_is_given_up_in_words_that_say_so(monkeypatch):
    from meshpipeline.contracts.mesh_execution import PLATFORM_UPDATING_TAG, RC_INFRASTRUCTURE
    out, _bucket, starts, slept = _exchange_with(monkeypatch, [_updating()] * 3, total_s=120)
    assert out["rc"] == RC_INFRASTRUCTURE
    assert out["log_tail"].startswith(PLATFORM_UPDATING_TAG) and "platform is updating" in out["log_tail"]
    assert len(starts) == 3 and slept == [60, 60]
