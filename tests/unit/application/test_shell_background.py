# Responsibility: Verify THE BACKGROUND MID-SURFACE's quiet stop (application/shell_check): a check still measuring
# stops when the part goes CFD or solid - its worker's extraction is ended, its status says cancelled, nothing is
# said - and a shell said later starts it again.
# Boundaries: an object store in memory; a child that sleeps stands in for the extraction.
from __future__ import annotations

import json
import subprocess
import time

from meshpipeline.application import shell_check


class _Store:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, content_type=None, metadata=None):
        self.objects[object_key] = open(local_path, "rb").read()

    def get_bytes(self, *, object_key):
        if object_key not in self.objects:
            raise KeyError(object_key)
        return self.objects[object_key]


def _status(store, session):
    return json.loads(store.get_bytes(object_key=shell_check.key(session, shell_check.STATUS_FILE)))


def test_a_measuring_check_stops_quietly_and_a_shell_said_later_starts_it_again(monkeypatch):
    from meshpipeline.contracts import geometry_check as seam
    from meshpipeline.contracts import object_storage

    store = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(seam, "enqueue_shell_check", lambda **_k: True)
    facts = {"source_format": "step"}
    assert shell_check.start("s1", "o1", facts=facts, interpretation=None)
    run = _status(store, "s1")["run"]
    assert _status(store, "s1")["status"] == shell_check.MEASURING and run
    assert not shell_check._cancelled("s1", run)
    assert shell_check.cancel_quietly("s1")
    assert _status(store, "s1")["status"] == shell_check.CANCELLED
    assert shell_check._cancelled("s1", run)
    assert not shell_check.cancel_quietly("s1")             # (nothing measuring now)
    # a shell said later: started again (a cancelled check counts as never started), under a new run token
    from meshpipeline.application.geometry_check import MESH_AS_KEY

    monkeypatch.setattr(shell_check, "wants_shell", lambda *_a, **_k: True)
    assert shell_check.start_if_asked("s1", "o1", facts={**facts, MESH_AS_KEY: {}})
    assert _status(store, "s1")["status"] == shell_check.MEASURING and _status(store, "s1")["run"] != run
    assert not shell_check._cancelled("s1", _status(store, "s1")["run"])
    assert not shell_check.start_if_asked("s1", "o1", facts={**facts, MESH_AS_KEY: {}})    # (once)


def test_the_workers_extraction_is_ended_when_the_check_is_cancelled(monkeypatch, tmp_path):
    real = subprocess.Popen
    made = []

    def popen(_args, **kw):
        made.append(real(["sleep", "60"], **kw))
        return made[-1]

    monkeypatch.setattr(shell_check.subprocess, "Popen", popen)
    monkeypatch.setattr(shell_check, "CANCEL_POLL_S", 0.1)
    monkeypatch.setattr(shell_check, "_cancelled", lambda *_a: True)
    t = time.monotonic()
    assert shell_check._preview(tmp_path / "p.step", tmp_path / "out", 1.0, "s1", "run-1") is None
    assert time.monotonic() - t < 10 and made[0].poll() is not None
