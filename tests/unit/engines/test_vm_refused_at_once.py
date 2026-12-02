# Responsibility: Verify RUN-16: a VM insert Compute Engine accepts and then refuses in its operation (QUOTA_EXCEEDED) is seen within seconds, never waited for as a VM that will come; a region-wide refusal is not tried zone by zone, a zone's own stock-out moves to the next zone; the run falls back (the next fast VM, then the standard machine) or, when nothing below holds the plan, is told as never started with one plain sentence - the snappy passes stop on it.
# Boundaries: gce_vm._insert / trigger_vm with Compute Engine's HTTP answers faked; cloud_run_client._start_or_fall_back and _exchange with the exchange faked. No cloud.
from __future__ import annotations

import hashlib

import pytest

from meshpipeline.adapters.mesh_execution import cloud_run_client as C
from meshpipeline.adapters.mesh_execution import gce_vm as G
from meshpipeline.contracts import mesh_machine as MM

QUOTA = {"code": "QUOTA_EXCEEDED", "message": "Quota 'C2D_CPUS' exceeded.  Limit: 100.0 in region us-central1."}
STOCK = {"code": "ZONE_RESOURCE_POOL_EXHAUSTED", "message": "The zone does not have enough resources available."}


class _Resp:
    def __init__(self, code=200, body=None, text=""):
        self.status_code, self._body, self.text = code, body, text

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


@pytest.fixture
def gce(monkeypatch):
    state = {"posted": [], "got": [], "answers": {}}
    monkeypatch.setattr(C, "_access_token", lambda: "tok")
    monkeypatch.setattr(G, "_job_container", lambda: ("img", "sa@p"))
    monkeypatch.setattr(G, "INSERT_POLL_S", 0.0)
    monkeypatch.setattr(G.time, "sleep", lambda s: None)
    monkeypatch.setattr(G.provcfg, "GCP_PROJECT_ID", "p", raising=False)
    monkeypatch.setattr(G.provcfg, "GCP_REGION", "us-central1", raising=False)
    import requests

    def post(url, json, headers, timeout):
        zone = url.split("/zones/")[1].split("/")[0]
        state["posted"].append((json["machineType"].rsplit("/", 1)[-1], zone))
        err = state["answers"].get((json["machineType"].rsplit("/", 1)[-1], zone)) or state.get("all")
        link = f"https://compute/{zone}/operations/op-{len(state['posted'])}"
        state[link] = err
        return _Resp(200, {"status": "RUNNING", "selfLink": link})

    def get(url, headers, timeout):
        state["got"].append(url)
        err = state.get(url)
        return _Resp(200, {"status": "DONE", "selfLink": url, **({"error": {"errors": [err]}} if err else {})})

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    return state


def _trigger(machine):
    return G.trigger_vm(input_uri="gs://b/in", output_uri="gs://b/k/out", engine="snappy", timeout=1000,
                        operation_key="op-1", decision={"machine": machine})


def test_a_quota_refusal_in_the_operation_is_seen_at_once_and_not_tried_zone_by_zone(gce):
    gce["answers"] = {("c2d-standard-32", f"us-central1-{z}"): QUOTA for z in G.ZONE_SUFFIXES}
    with pytest.raises(G.MachineRefused) as got:
        _trigger("c2d-standard-32")
    assert "C2D_CPUS" in str(got.value)
    assert gce["posted"] == [("c2d-standard-32", "us-central1-a")], "a region's quota is the same in every zone"


def test_a_zone_stock_out_moves_to_the_next_zone(gce):
    gce["answers"] = {("n2-highmem-16", "us-central1-a"): STOCK}
    ref = _trigger("n2-highmem-16")
    assert "/zones/us-central1-b/" in ref.instance_name
    assert gce["posted"] == [("n2-highmem-16", "us-central1-a"), ("n2-highmem-16", "us-central1-b")]


def test_an_insert_that_goes_on_is_the_vm_as_before(gce):
    ref = _trigger("n2-highmem-16")
    assert "/zones/us-central1-a/" in ref.instance_name and len(gce["posted"]) == 1


def test_the_refused_speed_machine_falls_back_to_the_next_fast_vm_said_in_plain_words(gce, monkeypatch):
    gce["answers"] = {("c2d-standard-32", f"us-central1-{z}"): QUOTA for z in G.ZONE_SUFFIXES}
    said = []
    from meshpipeline.contracts import mesh_progress
    monkeypatch.setattr(mesh_progress, "report", lambda d: said.append(d))
    decision = {**MM.for_time(MM.for_cells(2_000_000), planned_s=600.0, wall_s=3600.0, cells=2_000_000)}
    assert decision.get("machine") == MM.SPEED_MACHINE_NAME
    _op, fell, _t = C._start_or_fall_back(True, "b", "in", "out", engine="snappy", timeout=1000,
                                         operation_key="op-1", machine=decision)
    assert fell is not None and fell["machine"] == MM.SPEED_FALLBACK_NAME
    assert [m for m, _z in gce["posted"]] == ["c2d-standard-32", "n2-highmem-16"]
    assert said and "could not be started just now" in said[-1]["label"]


def test_with_nothing_below_to_hold_it_the_run_is_told_never_started_in_seconds(gce, monkeypatch, tmp_path):
    # a plan that needs the VM's memory (no rung below holds it): every zone refused - no 30-minute wait
    from tests.unit.engines.test_mesh_on_a_vm import _Bucket
    gce["all"] = QUOTA
    bucket = _Bucket()
    monkeypatch.setattr(C, "require_cloudrun_config", lambda: None)
    monkeypatch.setattr(C.provcfg, "GCP_MESH_BUCKET", "b", raising=False)
    from meshpipeline.adapters.mesh_execution import gcs_exchange
    monkeypatch.setattr(gcs_exchange, "storage_client", lambda: type("S", (), {"bucket": lambda self, n: bucket})())
    monkeypatch.setattr(C, "worker_room", lambda *a, **k: None)
    waited = []
    monkeypatch.setattr(C, "_poll_gcs_json", lambda *a, **k: waited.append(1))
    decision = MM.for_cells(40_000_000, why="the cells the plan comes to")
    assert decision.get("where") == "gce" and MM.fallback(decision) is None
    MM.write(tmp_path, decision)
    out = C._exchange(tmp_path, engine="snappy", timeout=1000, operation_key=hashlib.sha256(b"op-9").hexdigest(), submit=True)
    assert out["rc"] != 0 and out["machine_refused"] == "RUN-16" and not waited
    assert out["launch_failed"].startswith("the larger machine this mesh needs is not available right now")
