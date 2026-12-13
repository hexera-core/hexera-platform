# Responsibility: Verify a running mesher's stage is read from its own logs in plain words - and
# carried from the remote mesher to the run's stream: the beacon writes it beside the result, the
# waiting worker relays each new stage once, and the relay publishes it on the loop it belongs to.
# Boundaries: logs written in a temp workspace, a stood-in bucket and publisher; no mesher, no GCS.
from __future__ import annotations

import asyncio
import json
import os
import threading
import time

from meshpipeline.contracts import mesh_progress
from meshpipeline.engines.mesher_stage import read_stage


def _log(ws, name, text, age=0.0):
    p = ws / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    t = time.time() - age
    os.utime(p, (t, t))
    return p


def test_no_log_yet_is_no_stage(tmp_path):
    assert read_stage(tmp_path) is None


def test_the_newest_log_names_the_tool_at_work(tmp_path):
    _log(tmp_path, "blockMesh.log", "done", age=60)
    _log(tmp_path, "surfaceFeatureExtract.log", "reading", age=1)
    assert read_stage(tmp_path) == {"key": "features", "label": "finding the sharp edges",
                                    "tool": "surfaceFeatureExtract"}


def test_snappy_is_read_by_the_last_phase_header_it_printed(tmp_path):
    log = _log(tmp_path, "snappyHexMesh.log", "Refinement phase\n----------------\nFeature refinement iteration 0\n")
    assert read_stage(tmp_path)["key"] == "castellating"
    log.write_text(log.read_text() + "Morphing phase\n--------------\nMorph iteration 0\n")
    assert read_stage(tmp_path)["label"] == "snapping the cells to the surface"
    log.write_text(log.read_text() + "Shrinking and layer addition phase\n----------------------------------\n")
    assert read_stage(tmp_path) == {"key": "layers", "label": "adding wall layers", "tool": "snappyHexMesh"}


def test_cfmesh_is_read_from_a_log_in_a_sub_case_too(tmp_path):
    _log(tmp_path, "p1/cartesianMesh.log", "Creating octree\nCreating polyMesh from octree\n")
    assert read_stage(tmp_path)["label"] == "making the cells"


def test_a_log_nobody_knows_is_no_stage(tmp_path):
    _log(tmp_path, "something_else.log", "x")
    assert read_stage(tmp_path) is None


def test_the_worker_relays_each_new_stage_once(monkeypatch):
    from meshpipeline.adapters.mesh_execution import cloud_run_client as crc

    class _Blob:
        def __init__(self, gen, doc):
            self.generation, self._doc = gen, doc

        def download_as_bytes(self):
            return json.dumps(self._doc).encode()

    class _Bucket:
        blob_ = None

        def get_blob(self, key):
            return self.blob_

    got: list[dict] = []
    bucket, seen = _Bucket(), {}
    with mesh_progress.relaying(got.append):
        crc._relay_progress(bucket, "p", seen)                    # nothing written yet
        bucket.blob_ = _Blob(1, {"key": "castellating", "label": "refining"})
        crc._relay_progress(bucket, "p", seen)
        crc._relay_progress(bucket, "p", seen)                    # same generation: said once
        bucket.blob_ = _Blob(2, {"key": "layers", "label": "adding wall layers"})
        crc._relay_progress(bucket, "p", seen)
    assert [g["key"] for g in got] == ["castellating", "layers"]
    crc._relay_progress(object(), "p", {})                        # a broken bucket: never raises


def test_the_beacon_writes_the_stage_as_it_moves_on(tmp_path, monkeypatch):
    from meshpipeline.adapters.mesh_execution import gcs_exchange
    from meshpipeline.runtime import mesh_runner

    written: list[dict] = []
    monkeypatch.setattr(gcs_exchange, "upload_progress", lambda uri, stage: written.append(stage))
    monkeypatch.setattr(mesh_runner, "BEACON_EVERY_S", 0.02)
    _log(tmp_path, "snappyHexMesh.log", "Refinement phase\n")
    stop = threading.Event()
    t = threading.Thread(target=mesh_runner._beacon, args=(str(tmp_path), "gs://b/k/out.tar.gz", stop))
    t.start()
    time.sleep(0.15)
    _log(tmp_path, "snappyHexMesh.log", "Refinement phase\nMorphing phase\n")
    time.sleep(0.15)
    stop.set()
    t.join(2)
    assert [w["key"] for w in written] == ["castellating", "snapping"]


def test_the_relay_publishes_new_stages_on_the_runs_loop_from_the_meshers_thread():
    published: list[tuple] = []

    class _Pub:
        async def amesh_stage(self, key, label, op_id=""):
            published.append((key, label, op_id))

    async def _run():
        loop = asyncio.get_running_loop()
        sink = mesh_progress.publishing_sink(_Pub(), loop, op_prefix="mesh_stage:g0/a1:1")

        def _mesher():
            for key in ("castellating", "castellating", "layers"):
                mesh_progress.report({"key": key, "label": key})

        with mesh_progress.relaying(sink):
            await asyncio.to_thread(_mesher)      # the context travels into the thread
        await asyncio.sleep(0.05)

    asyncio.run(_run())
    assert published == [("castellating", "castellating", "mesh_stage:g0/a1:1:1"),
                         ("layers", "layers", "mesh_stage:g0/a1:1:2")]
    mesh_progress.report({"key": "x", "label": "y"})             # nothing installed: a no-op


def test_each_attempt_has_its_own_stage_identity(tmp_path):
    a = mesh_progress.stage_op_prefix(tmp_path / "generation_0" / "attempt_1", 1)
    b = mesh_progress.stage_op_prefix(tmp_path / "generation_0" / "attempt_2", 1)
    assert a == "mesh_stage:generation_0/attempt_1:1" and a != b


# THE BODY-FITTED CHAIN'S OWN LOG NAMES. Measured on the delivered 69,313,632-cell run by mapping
# each of its 31 logs onto report["seconds"] - the keys differ from the log names, so the mapping
# is the measurement: `log.split` is `splitMeshRegions` (903.6 s), `log.refineMesh.8.fine.z` is
# `refine8` (637.5 s), `log.topoSet.zones` is `zones` (598.2 s). Those three families plus
# `redistributePar` (492.4 s) and `topoSet1..8` (133.1 s) are 3,374.3 s of the 7,625.5 s the stages
# account for: 44.3% of the chain, 56 minutes, during which a run that was working perfectly showed
# the customer a clock and no words at all.
#: log name -> (key, label, tool), each taken from a log the delivered run actually wrote.
BODYFIT_LOGS = [
    ("log.split", "regions", "separating the metal from the coolant", "split"),
    ("log.refineMesh.8.fine.z", "refining", "refining the cells around the passages", "refineMesh"),
    ("log.topoSet.zones", "selecting", "selecting the cells to work on", "topoSet"),
    ("log.topoSet.1", "selecting", "selecting the cells to work on", "topoSet"),
    ("log.redistributePar", "balancing", "spreading the mesh across the processors", "redistributePar"),
    ("log.foamToVTK", "exporting", "exporting the mesh for the viewer", "foamToVTK"),
    ("bodyfit_measure.log", "measuring", "measuring the mesh", "bodyfit"),
    ("boundary_index.log", "indexing", "indexing the surfaces for the viewer", "boundary"),
    ("review_surface.log", "surface", "building the surface the viewer draws", "review"),
    ("return_home.log", "returning", "sending the mesh back", "return"),
]


def test_every_stage_the_body_fitted_chain_writes_a_log_for_has_words(tmp_path):
    """Each log the delivered run wrote, read one at a time so the newest is the one under test."""
    for name, key, label, tool in BODYFIT_LOGS:
        ws = tmp_path / name.replace("/", "_").replace(".", "_")
        ws.mkdir()
        _log(ws, name, "Time = 1\n")
        assert read_stage(ws) == {"key": key, "label": label, "tool": tool}, name


def test_the_three_longest_unnamed_stages_are_no_longer_a_bare_clock(tmp_path):
    """THE 44.3%, as one assertion. splitMeshRegions, the refinement ladder and the zones pass are
    903.6 + 1,247.0 + 598.2 s of the delivered run and every one of them returned None."""
    for name in ("log.split", "log.refineMesh.1.fine.x", "log.topoSet.zones"):
        ws = tmp_path / name.replace(".", "_")
        ws.mkdir()
        _log(ws, name, "x")
        got = read_stage(ws)
        assert got is not None, f"{name} still shows a clock and no words"
        assert got["label"] and not got["label"].startswith("starting"), got


def test_snappy_still_wins_over_the_table_and_an_unknown_tool_still_has_no_stage(tmp_path):
    """The additions must not have turned the fall-through off: snappyHexMesh is still read by its
    PHASE and not by its name, and a tool nobody knows is still None rather than a wrong line."""
    _log(tmp_path, "log.snappyHexMesh", "Refinement phase\n")
    assert read_stage(tmp_path)["key"] == "castellating"
    other = tmp_path / "other"
    other.mkdir()
    _log(other, "log.transformPoints", "x")
    assert read_stage(other) is None
