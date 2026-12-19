# Responsibility: Prove the snappy rank pin REACHES the process that reads it, on both routes.
# Boundaries: the dispatch bodies only - it runs no mesh and talks to no cloud.
#
# The mesh container carries no env of its own (deploy/gcp/cloud-run/mesh-job.yaml declares none, and the
# big VM runs the same image), so a setting the mesher reads arrives only as a per-execution override.
from __future__ import annotations

import pytest


def _env_of(body: dict) -> dict[str, str]:
    """The container override env, as a plain mapping."""
    containers = body["overrides"]["containerOverrides"]
    return {e["name"]: e["value"] for e in containers[0]["env"]}


@pytest.fixture
def _trigger(monkeypatch):
    """`_trigger_job`'s request body, without reaching Cloud Run."""
    from meshpipeline.adapters.mesh_execution import cloud_run_client as crc

    captured: dict = {}

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"name": "projects/p/locations/r/operations/o", "metadata": {}}

    def _post(url, json=None, headers=None, timeout=None):  # noqa: A002
        captured["body"] = json
        return _Resp()

    monkeypatch.setattr(crc, "_access_token", lambda: "t")
    monkeypatch.setattr(crc, "_operation_reference", lambda resp, engine: engine)
    import requests

    monkeypatch.setattr(requests, "post", _post)

    def run():
        crc._trigger_job(input_uri="gs://b/in", output_uri="gs://b/out",
                         engine="snappy", timeout=600)
        return _env_of(captured["body"])

    return run


@pytest.mark.parametrize("pin", ["1", "4", ""])
def test_the_cloud_run_route_carries_the_rank_pin(monkeypatch, _trigger, pin):
    import meshpipeline.engines.determinism as dcfg

    monkeypatch.setattr(dcfg, "MESH_SNAPPY_RANKS", pin, raising=False)
    assert _trigger()["MESH_SNAPPY_RANKS"] == pin


@pytest.mark.parametrize("pin", ["1", "4", ""])
def test_the_big_vm_route_carries_the_same_rank_pin(monkeypatch, pin):
    import meshpipeline.engines.determinism as dcfg
    from meshpipeline.adapters.mesh_execution import gce_vm

    monkeypatch.setattr(dcfg, "MESH_SNAPPY_RANKS", pin, raising=False)
    body = gce_vm.instance_body(
        name="m-1", zone="us-central1-a", machine="n2-highmem-16",
        image="img@sha256:abc", account="mesh@p.iam.gserviceaccount.com",
        input_uri="gs://b/in", output_uri="gs://b/out", engine="snappy",
        timeout=600, disk_gb=100)
    meta = {i["key"]: i["value"] for i in body["metadata"]["items"]}
    assert meta["mesh-snappy-ranks"] == pin
    # and the startup script must hand it to the container, or the attribute is decoration
    assert meta["mesh-run"].split("|")[7] == pin
    assert '-e MESH_SNAPPY_RANKS="$RANKS"' in meta["startup-script"]
    assert "read -r ID IN OUT ENG T CON _OLD RANKS IMG" in meta["startup-script"]


def test_an_unreadable_rank_setting_does_not_stop_a_dispatch(monkeypatch, _trigger):
    """Sizing is a hint. If reading it raises, the mesh still goes and the mesher sizes itself."""
    import builtins

    real = builtins.__import__

    def _boom(name, *a, **k):
        if name == "meshpipeline.engines.determinism":
            raise RuntimeError("settings are unreadable")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", _boom)
    assert _trigger()["MESH_SNAPPY_RANKS"] == ""
