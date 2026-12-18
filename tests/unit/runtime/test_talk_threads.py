# Responsibility: NO LINE FOR CHAT (18 Dec): the chat's worker answers everybody at once, keeps one chat's messages in
#   order, and draws pictures in processes of their own.
# Boundaries: the worker itself is driven in a process of its own (talk_worker_drive.py); Redis is a small double.
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.unit.runtime.talk_worker_drive import Redis

from meshpipeline.adapters.pipeline_execution import geometry_running as gr
from meshpipeline.adapters.pipeline_execution import talk_order
from meshpipeline.runtime import drawing_child

REPO = Path(__file__).resolve().parents[3]

@pytest.fixture
def redis(monkeypatch):
    client = Redis()
    monkeypatch.setattr(gr, "_default_client", lambda: client)
    monkeypatch.setattr(talk_order, "_default_client", lambda: client)
    return client


@pytest.fixture(scope="module")
def driven():
    got = subprocess.run([sys.executable, str(Path(__file__).with_name("talk_worker_drive.py"))], cwd=REPO, text=True,
                         capture_output=True, timeout=300, env={**os.environ, "PYTHONPATH": str(REPO / "src")})
    line = next((ln for ln in got.stdout.splitlines() if ln.startswith("DRIVEN ")), None)
    assert line, got.stdout[-3000:] + got.stderr[-6000:]
    return json.loads(line[len("DRIVEN "):])


def test_fifty_chats_at_once_all_start_and_nobody_waits_for_the_part(driven):
    """Dev, 18 Dec: a message waited 60 to 388 s for one of two slots, then up to 300 s for its part to be read. Here
    fifty people write at once, every part is still being read, and the model takes 2.5 s for each."""
    assert driven["composed"] == [1], "a thread pool has no fork: the main process is composed"
    assert driven["asked"] == 50 and driven["last_began_s"] < 5.0, driven      # (0.4 s on the fleet's four cores)
    assert driven["answered"] and driven["all_answered_s"] < 15.0, driven
    assert driven["said_still_reading"] == 50, driven


def test_one_chats_own_messages_are_answered_one_after_the_other(driven):
    assert driven["in_order"] and driven["last_answered"], driven
    assert driven["second_after_first_s"] >= 2.5 and driven["other_after_first_s"] < 1.0, driven


def test_a_message_whose_worker_is_gone_holds_the_next_one_only_briefly(redis, monkeypatch):
    monkeypatch.setattr(talk_order, "GONE_S", 0.5)
    for key in ("lost", "next"):
        talk_order.join("s1", key)
    t0 = time.monotonic()
    with talk_order.in_order("s1", "next"):
        assert 0.4 < time.monotonic() - t0 < 2.0
    assert redis.lists == {talk_order._line("s1"): []}


def test_redis_out_of_reach_never_holds_a_message(monkeypatch):
    def no_redis():
        raise ConnectionError("no redis")
    monkeypatch.setattr(talk_order, "_default_client", no_redis)
    talk_order.join("s1", "a")
    t0 = time.monotonic()
    with talk_order.in_order("s1", "a"):
        assert time.monotonic() - t0 < 0.5


# -------------------------------------------------------------------------------------- pictures in their own process
def _pid(n):
    return os.getpid(), n


def _dies():
    os._exit(9)


def _raises():
    raise ValueError("no such face")


def test_a_picture_is_drawn_outside_the_chats_process_and_its_crash_is_its_own():
    pid, n = drawing_child.in_child(_pid, (3,), {})
    assert n == 3 and pid != os.getpid()
    with pytest.raises(drawing_child.PictureFailed, match="code 9"):
        drawing_child.in_child(_dies, (), {})
    with pytest.raises(drawing_child.PictureFailed, match="no such face"):
        drawing_child.in_child(_raises, (), {})
    assert drawing_child.in_child(_pid, (4,), {})[1] == 4


def test_a_picture_drawn_by_the_child_is_the_same_picture():
    from tests.unit.engineer.test_engineer_pictures import _set_scene

    from meshpipeline.engineer import drawing
    from meshpipeline.engineer import pictures as PIC
    from meshpipeline.engineer.scene import named_camera, view_basis
    scene, _mesh, _lines = _set_scene()
    basis = view_basis(named_camera("iso", scene.box), scene.box)
    here = PIC.render(scene, basis, label="parts")
    drawing.set_runner(drawing_child.in_child)
    try:
        assert drawing.drawn(PIC.render, scene, basis, label="parts") == here
    finally:
        drawing.set_runner(None)


# ------------------------------------------------------------------------------------------- the model's SDK
def test_the_first_model_call_never_stops_the_event_loop(monkeypatch):
    """18 Dec: a new API process imported the model's SDK on its one event loop; nothing was served for 19 to 22 s on
    four starts out of four, and an answer due in that time was late."""
    import asyncio

    from meshpipeline.adapters.model_inference import anthropic_api, providers

    def slow_import():
        time.sleep(0.6)
        anthropic_api._loaded.set()
    monkeypatch.setattr(anthropic_api, "_loaded", threading.Event())
    monkeypatch.setattr(anthropic_api, "load", slow_import)

    async def serve():
        worst, last, call = 0.0, time.monotonic(), asyncio.create_task(
            providers.ready(SimpleNamespace(provider="anthropic")))
        while not call.done():
            await asyncio.sleep(0.01)
            worst, last = max(worst, time.monotonic() - last), time.monotonic()
        return worst
    assert asyncio.run(serve()) < 0.3
    assert anthropic_api._loaded.is_set()
