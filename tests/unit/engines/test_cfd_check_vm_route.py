# Responsibility: Verify the CFD simplification check's VM route (adapters/mesh_execution/cfd_check_vm on the shared vm_job route): the packed check sent to an unheld VM of its own under the cfd_check engine, an exchange identity of its own (never a sizing's), the fallback machine, the result collected, and the VM and exchange released.
# Boundaries: the bucket and the VM API are faked (the FEA sizing route's fixture); nothing leaves the process.
from __future__ import annotations

import io
import json
import tarfile

import pytest
from tests.unit.engines.test_fea_sizing_vm_route import cloud  # noqa: F401 - the shared fake cloud

from meshpipeline.adapters.mesh_execution import cfd_check_vm as C
from meshpipeline.adapters.mesh_execution import fea_sizing_vm as V
from meshpipeline.adapters.mesh_execution.exchange_coordinates import coordinates_for
from meshpipeline.contracts import mesh_machine as MM
from meshpipeline.contracts.cfd_check_remote import CFD_CHECK_ENGINE, CheckNotStarted


def _ws(tmp_path):
    (tmp_path / "cases" / "orig" / "system").mkdir(parents=True)
    (tmp_path / "cases" / "orig" / "system" / "controlDict").write_text("application snappyHexMesh;\n")
    (tmp_path / "cfd_check.json").write_text(json.dumps({"cases": [{"name": "orig", "solve": False}]}))
    return tmp_path


def test_a_check_goes_to_an_unheld_vm_of_its_own_under_its_own_engine_and_exchange(cloud, tmp_path):  # noqa: F811
    handle = C.VmCfdCheck().start(_ws(tmp_path), key="job1|gen1", timeout_s=7200)
    (call,) = [c for c in cloud["calls"] if c[0] == "trigger"]
    assert call == ("trigger", MM.SPEED_MACHINE_NAME, CFD_CHECK_ENGINE, 7200, "")
    sent = cloud["bucket"].objects[coordinates_for(handle["op"]).input_object_key]
    with tarfile.open(fileobj=io.BytesIO(sent), mode="r:gz") as tf:
        assert "cfd_check.json" in tf.getnames() and "cases/orig/system/controlDict" in tf.getnames()
    # the same key is never a sizing's exchange
    assert handle["op"] == C.VmCfdCheck().operation_key("job1|gen1") != V.operation_key("job1|gen1")


def test_no_machine_is_a_check_not_started_with_nothing_left_behind(cloud, tmp_path):  # noqa: F811
    for m in C.VmCfdCheck().machines():
        cloud["refuse"][m["machine"]] = RuntimeError("QUOTA_EXCEEDED")
    with pytest.raises(CheckNotStarted):
        C.VmCfdCheck().start(_ws(tmp_path), key="job1|gen1", timeout_s=7200)
    assert cloud["vms"] == {} and not cloud["bucket"].objects


def test_a_done_check_is_collected_and_its_vm_and_exchange_released(cloud, tmp_path):  # noqa: F811
    vm = C.VmCfdCheck()
    handle = vm.start(_ws(tmp_path), key="job1|gen1", timeout_s=7200)
    c = coordinates_for(handle["op"])
    assert vm.look(handle)["state"] == "running"
    back = io.BytesIO()
    with tarfile.open(fileobj=back, mode="w:gz") as tf:
        data = b'{"rc": 0}'
        info = tarfile.TarInfo("cases/orig/log.snappyHexMesh")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    cloud["bucket"].objects[c.output_object_key] = back.getvalue()
    cloud["bucket"].objects[c.result_object_key] = json.dumps({"rc": 0, "cases": {"orig": {"ok": True}}}).encode()
    assert vm.look(handle)["state"] == "done"
    got = vm.collect(handle, tmp_path / "back")
    assert got["cases"] == {"orig": {"ok": True}} and (tmp_path / "back" / "cases" / "orig" / "log.snappyHexMesh").exists()
    vm.release(handle, why="collected")
    assert cloud["vms"] == {} and c.result_object_key not in cloud["bucket"].objects
