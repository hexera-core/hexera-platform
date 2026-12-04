# Responsibility: Verify a shell run is made on the mesh machine when one is bound - the job file the worker writes,
#                 the run the mesh machine starts from it, the steps and frames on the way home - and on this machine,
#                 said, when the mesh machine cannot run it.
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from meshpipeline.contracts import mesh_execution as ME
from meshpipeline.contracts import mesh_machine as MM
from meshpipeline.contracts import mesh_progress
from meshpipeline.engines import shell_machine as SM
from meshpipeline.engines.gmsh import shell_adapter as sa

ARGV_HEAD = [sys.executable, "-m", "meshpipeline.engines.shell_run"]


@pytest.fixture(autouse=True)
def _no_executor():
    ME.set_mesh_executor(None)
    yield
    ME.set_mesh_executor(None)


def _ws(tmp_path) -> Path:
    ws = tmp_path / "attempt_1"
    ws.mkdir()
    (ws / "geometry.step").write_text("solid")
    return ws


def test_with_no_mesh_machine_the_run_is_made_here(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    ran: list = []
    monkeypatch.setattr(sa, "run_following", lambda argv, **k: ran.append((argv, k)) or ("proc", 9.0))
    argv = [*ARGV_HEAD, str(ws), str(ws / "geometry.step"), "staged"]
    assert SM.run(argv, base_s=60, cap_s=90, folder=ws, env={}) == ("proc", 9.0)
    assert ran[0][0] == argv and ran[0][1]["base_s"] == 60
    assert SM.machine_words() is None
    assert not (ws / SM.SHELL_JOB_FILE).exists()


class _Engine:
    """The gmsh engine's native road, standing in for the executor: what the mesh machine would see."""

    def __init__(self, ws: Path, result: dict | None, *, raises: bool = False):
        self.ws, self.result, self.raises, self.seen = ws, result, raises, {}

    def run_cartesian_mesh(self, ws, *, timeout):
        self.seen = {"job": json.loads((Path(ws) / SM.SHELL_JOB_FILE).read_text()),
                     "machine": MM.read(ws), "timeout": timeout}
        if self.raises:
            raise RuntimeError("no route")
        return self.result


def _bound(monkeypatch, engine: _Engine) -> None:
    from meshpipeline.engines import runtime

    ME.set_mesh_executor(object())
    monkeypatch.setattr(runtime, "get_engine", lambda name: engine)


def test_the_worker_sends_the_run_as_a_job_and_reads_its_result(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    MM.write(ws, {"where": "gce", "machine": "n2-highmem-16"})       # a solid pass's decision, put back after
    eng = _Engine(ws, {"rc": 0, "timed_out": False, "log_tail": "ok", "shell_job": {"allowed_s": 2400.0}})
    _bound(monkeypatch, eng)
    monkeypatch.setattr(sa, "run_following", lambda *a, **k: pytest.fail("the worker ran it itself"))
    argv = [*ARGV_HEAD, str(ws), str(ws / "geometry.step"), "staged", '{"elements": 9000}']

    proc, allowed = SM.run(argv, base_s=2400, cap_s=3000, folder=ws, env={})

    assert proc.returncode == 0 and allowed == 2400.0
    job = eng.seen["job"]
    assert job["module"] == "meshpipeline.engines.shell_run"
    # the workspace is the mesh machine's own there: no path of this machine travels
    assert job["args"] == ["@ws", "@ws/geometry.step", "staged", '{"elements": 9000}']
    assert (job["base_s"], job["cap_s"]) == (2400.0, 3000.0)
    assert eng.seen["machine"]["where"] == "cloud_run"
    assert eng.seen["timeout"] == 3000 + SM.JOB_MARGIN_S
    assert not (ws / SM.SHELL_JOB_FILE).exists(), "a job file left behind would turn a solid pass into a shell run"
    assert MM.read(ws) == {"where": "gce", "machine": "n2-highmem-16"}
    assert SM.machine_words() == "Meshing on the standard machine"


def test_a_run_stopped_there_is_stopped_here(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    _bound(monkeypatch, _Engine(ws, {"rc": -1, "timed_out": True, "shell_job": {"allowed_s": 1800.0}}))
    with pytest.raises(subprocess.TimeoutExpired) as got:
        SM.run([*ARGV_HEAD, str(ws), str(ws / "geometry.step"), "staged"], base_s=1800, cap_s=1800, folder=ws)
    assert got.value.timeout == 1800.0


@pytest.mark.parametrize("result,raises", [
    ({"rc": ME.RC_INFRASTRUCTURE, "timed_out": False, "log_tail": "[CLOUD_RUN_FAILED] refused"}, False),
    ({"rc": ME.RC_INFRASTRUCTURE, "timed_out": False, "too_big_for_worker": {"need_bytes": 1}}, False),
    (None, True),
])
def test_a_run_the_mesh_machine_did_not_make_is_made_here_and_said(tmp_path, monkeypatch, result, raises):
    ws = _ws(tmp_path)
    _bound(monkeypatch, _Engine(ws, result, raises=raises))
    ran: list = []
    monkeypatch.setattr(sa, "run_following", lambda argv, **k: ran.append(argv) or ("proc", 5.0))
    said: list[dict] = []
    with mesh_progress.relaying(said.append):
        assert SM.run([*ARGV_HEAD, str(ws), str(ws / "geometry.step"), "staged"], base_s=60, cap_s=60,
                      folder=ws) == ("proc", 5.0)
    assert len(ran) == 1
    assert said and said[-1]["key"] == "shell_local"
    assert said[-1]["words"].startswith("The mesh machine could not be reached, so it meshes on this machine")
    assert not (ws / SM.SHELL_JOB_FILE).exists()


def test_only_a_shell_surface_or_mixed_run_is_ever_sent(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    _bound(monkeypatch, _Engine(ws, {"rc": 0}))
    monkeypatch.setattr(sa, "run_following", lambda argv, **k: ("here", 1.0))
    assert SM.run([sys.executable, "-m", "os", str(ws)], base_s=1, cap_s=1, folder=ws) == ("here", 1.0)


# # the mesh machine's side

def _job(ws: Path, **over) -> None:
    job = {"module": "meshpipeline.engines.shell_run", "args": ["@ws", "@ws/geometry.step", "1.0"],
           "base_s": 2400.0, "cap_s": 3000.0, "sent_at": time.time() - 30.0, **over}
    (ws / SM.SHELL_JOB_FILE).write_text(json.dumps(job))


def test_the_mesh_machine_runs_the_job_here_under_its_stops_less_the_trip(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    _job(ws)
    got: dict = {}

    def _following(argv, *, base_s, cap_s, folder, env):
        got.update(argv=argv, base_s=base_s, cap_s=cap_s, folder=folder, job_left=(ws / SM.SHELL_JOB_FILE).exists())
        return subprocess.CompletedProcess(argv, 0, "", "done"), cap_s

    monkeypatch.setattr(sa, "run_following", _following)
    out = SM.run_job(ws, timeout=3300)
    assert out["rc"] == 0 and not out["timed_out"]
    assert got["argv"][1:] == ["-m", "meshpipeline.engines.shell_run", str(ws), str(ws / "geometry.step"), "1.0"]
    assert 2365 <= got["base_s"] <= 2371 and got["cap_s"] <= 3300 - SM.JOB_MARGIN_S / 2
    assert not got["job_left"], "the job file does not ride home"
    assert out["shell_job"]["module"] == "meshpipeline.engines.shell_run"


def test_a_job_stopped_at_its_stop_says_so(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    _job(ws)

    def _following(argv, **k):
        raise subprocess.TimeoutExpired(argv, 1234.0)

    monkeypatch.setattr(sa, "run_following", _following)
    out = SM.run_job(ws, timeout=4000)
    assert out["timed_out"] and out["shell_job"]["allowed_s"] == 1234.0


@pytest.mark.parametrize("bad", [{"module": "os"}, {"args": ["@ws/../etc/passwd"]}, {"args": "x"}])
def test_a_job_that_is_not_a_shell_run_is_refused(tmp_path, monkeypatch, bad):
    ws = _ws(tmp_path)
    _job(ws, **bad)
    monkeypatch.setattr(sa, "run_following", lambda *a, **k: pytest.fail("started"))
    out = SM.run_job(ws, timeout=600)
    assert out["rc"] == 2 and "[SHELL_JOB]" in out["log_tail"]


def test_a_gmsh_native_run_with_a_job_file_is_the_shell_run(tmp_path, monkeypatch):
    from meshpipeline.engines.gmsh import gmsh_runner

    ws = _ws(tmp_path)
    _job(ws)
    (ws / "fea_plan.json").write_text("{}")          # an earlier solid plan in the same workspace
    monkeypatch.setattr(SM, "run_job", lambda w, *, timeout: {"rc": 0, "shell": True})
    monkeypatch.setattr(gmsh_runner, "_run_fea_watched", lambda *a, **k: pytest.fail("the solid mesher ran"))
    assert gmsh_runner._run_gmsh_local(ws, timeout=60) == {"rc": 0, "shell": True}


# # the steps and frames on the way home

def test_the_beacon_carries_every_step_noted_numbered(tmp_path, monkeypatch):
    from meshpipeline.adapters.mesh_execution import gcs_exchange
    from meshpipeline.engines import mesher_stage
    from meshpipeline.runtime import mesh_runner

    written: list[dict] = []
    monkeypatch.setattr(gcs_exchange, "upload_progress", lambda uri, doc: written.append(doc))
    stop = threading.Event()
    t = threading.Thread(target=mesh_runner._beacon, args=(str(tmp_path), "gs://b/jobs/x/out.tar.gz", stop),
                         kwargs={"every_s": 0.02})
    t.start()
    try:
        mesher_stage.note(tmp_path, "midsurface")
        mesher_stage.note(tmp_path, "shell_faces", n=12, of=93, unit="faces")
        mesher_stage.note(tmp_path, "shell_first", words="First mesh done: 9,412 elements, 96% quads")
        deadline = time.time() + 5
        while time.time() < deadline and not any(len(w.get("steps") or []) >= 3 for w in written):
            time.sleep(0.02)
    finally:
        stop.set()
        t.join(2)
    last = [w for w in written if w.get("steps")][-1]
    assert [(s["seq"], s["key"]) for s in last["steps"]] == [(1, "midsurface"), (2, "shell_faces"),
                                                             (3, "shell_first")]


def test_the_worker_says_each_step_of_the_beacon_once_in_order(monkeypatch):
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

    def step(seq, key, **more):
        return {"seq": seq, "key": key, "label": key, "tool": "noted", **more}

    got: list[dict] = []
    bucket, seen = _Bucket(), {}
    with mesh_progress.relaying(got.append):
        bucket.blob_ = _Blob(1, {**step(2, "shell_faces", n=40), "steps": [step(1, "midsurface"),
                                                                            step(2, "shell_faces", n=40)]})
        crc._relay_progress(bucket, "p", seen)
        bucket.blob_ = _Blob(2, {**step(5, "shell_first"), "partial_key": "jobs/k/partial-shell-1.json",
                                 "partial_stage": "shell",
                                 "steps": [step(1, "midsurface"), step(2, "shell_faces", n=40),
                                           step(3, "shell_faces", n=80), step(4, "shell_faces", n=93),
                                           step(5, "shell_first")]})
        crc._relay_progress(bucket, "p", seen)
    keys = [(g.get("key"), g.get("n")) for g in got if g.get("key")]
    assert keys == [("midsurface", None), ("shell_faces", 40), ("shell_faces", 93), ("shell_first", None)]
    # the frame's pointer is carried on its own, the stage beside it already said as a step
    assert got[-1] == {"partial_key": "jobs/k/partial-shell-1.json", "partial_stage": "shell"}


def test_the_steps_on_the_last_beacon_are_said_before_the_result_and_waited_for(monkeypatch):
    # dev-areen job 735f7acb (4 Dec): a 23-second shell run noted the mid-surface, the sizes and the faces; the worker
    # looked once (the mid-surface), and at its next look the result was there - the other two were never said
    import asyncio

    from meshpipeline.adapters.mesh_execution import cloud_run_client as crc

    def step(seq, key, **more):
        return {"seq": seq, "key": key, "label": key, "tool": "noted", **more}

    class _Blob:
        def __init__(self, gen, doc, exists=True):
            self.generation, self._doc, self._exists = gen, doc, exists

        def exists(self):
            return self._exists

        def download_as_bytes(self):
            return json.dumps(self._doc).encode()

    class _Bucket:
        def __init__(self):
            self.beacon = _Blob(1, {"key": "midsurface", "tool": "noted", "steps": [step(1, "midsurface")]})
            self.result = _Blob(0, {"rc": 0}, exists=False)

        def blob(self, key):
            return self.result

        def get_blob(self, key):
            return self.beacon

    bucket = _Bucket()
    looks = {"n": 0}

    def tick(_s):
        # between two looks the run notes two more steps and finishes
        looks["n"] += 1
        bucket.beacon = _Blob(2, {"key": "shell_faces", "tool": "noted", "steps": [
            step(1, "midsurface"), step(2, "sizing", words="Setting the element sizes: about 1,194 elements planned"),
            step(3, "shell_faces", n=0, of=5, unit="faces")]})
        bucket.result._exists = True

    monkeypatch.setattr(crc.time, "sleep", tick)
    monkeypatch.setattr(crc, "abandonment_reason", lambda: "")
    said: list[str] = []

    class _Rec:
        async def anarrate(self, kind, text, *, n=None, of=None, unit="", op_id=""):
            await asyncio.sleep(0.05)       # a publish that takes a moment: still on the stream before the result
            said.append(text)

        async def amesh_stage(self, key, label, op_id=""):
            pass

    async def go():
        sink = mesh_progress.publishing_sink(_Rec(), asyncio.get_running_loop(), op_prefix="p")

        def wait():
            with mesh_progress.relaying(sink):
                got = crc._poll_gcs_json(bucket, "r", deadline_s=60, progress_key="p")
                return got, list(said)
        return await asyncio.to_thread(wait)

    got, by_then = asyncio.run(go())
    assert got == {"rc": 0} and looks["n"] == 1
    assert by_then == ["Getting the mesher ready", "Making the mid-surface",
                       "Setting the element sizes: about 1,194 elements planned", "Meshing the faces"], by_then


def test_the_shell_frames_watcher_publishes_each_new_frame_and_tidies(tmp_path, monkeypatch):
    from meshpipeline.adapters.mesh_execution import gcs_exchange
    from meshpipeline.artifact_keys import is_shell_frame_key
    from meshpipeline.engines.shell_progress import PREVIEW_FILE
    from meshpipeline.runtime import mesh_runner

    up: list[tuple] = []
    gone: list[str] = []
    monkeypatch.setattr(gcs_exchange, "upload_shell_frame",
                        lambda uri, k, data: up.append((k, data)) or gcs_exchange.shell_frame_beside(uri, k)[1])
    monkeypatch.setattr(gcs_exchange, "delete_exchange_object", lambda key, bucket="": gone.append(key))
    partial: dict = {}
    stop = threading.Event()
    uri = "gs://bkt/jobs/" + "e" * 64 + "/output.tar.gz"
    t = threading.Thread(target=mesh_runner._shell_frames_watch, args=(str(tmp_path), uri, stop, partial),
                         kwargs={"every_s": 0.02})
    t.start()
    try:
        (tmp_path / PREVIEW_FILE).write_text('{"n": 1}')
        deadline = time.time() + 5
        while time.time() < deadline and len(up) < 1:
            time.sleep(0.02)
        time.sleep(0.05)
        (tmp_path / PREVIEW_FILE).write_text('{"n": 2, "more": true}')
        while time.time() < deadline and len(up) < 2:
            time.sleep(0.02)
    finally:
        stop.set()
        t.join(2)
    assert [k for k, _d in up] == [1, 2]
    assert is_shell_frame_key(partial["partial_key"]) and partial["partial_stage"] == "shell"
    assert partial["partial_key"].endswith("/partial-shell-2.json") and ("e" * 64) in partial["partial_key"]
    # the first frame dropped when the second landed, the second when the run was done
    assert gone == [partial["partial_key"].replace("-2.json", "-1.json"), partial["partial_key"]]

