# Responsibility: Drive the chat's real worker for test_talk_threads.py: fifty chats at once, then two messages of one chat.
# Boundaries: run as a process of its own (the unit tier stands in for celery itself). A real celery worker with a thread
#   pool on an in-memory broker, real talk turns on an in-memory store; the model takes SLOW_S to answer; Redis is a
#   small double. Prints one JSON line.
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

SLOW_S = 2.5
CHATS = 50


class Redis:
    """The few commands the marks and the line use, on one dict."""

    def __init__(self):
        self.keys, self.lists, self.lock = {}, {}, threading.Lock()

    def set(self, key, value, ex=None):
        self.keys[key] = value

    def exists(self, key):
        return int(key in self.keys)

    def delete(self, key):
        self.keys.pop(key, None)

    def rpush(self, key, value):
        with self.lock:
            self.lists.setdefault(key, []).append(value)

    def expire(self, key, seconds):
        pass

    def lrange(self, key, a, b):
        with self.lock:
            return [v.encode() for v in self.lists.get(key, [])]

    def lrem(self, key, count, value):
        with self.lock:
            self.lists[key] = [v for v in self.lists.get(key, []) if v != value]


def main() -> dict:
    from celery.contrib.testing.worker import start_worker
    from tests.object_store_double import InMemoryObjectStore

    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.adapters.pipeline_execution import celery as tasks
    from meshpipeline.adapters.pipeline_execution import geometry_running as gr
    from meshpipeline.adapters.pipeline_execution import talk_order
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.application import engineer_part as EP
    from meshpipeline.contracts import object_storage
    from meshpipeline.engineer import ports
    from meshpipeline.engineer.ports import Recorded, reply
    from meshpipeline.runtime import celery_worker

    client, store = Redis(), InMemoryObjectStore()
    gr._default_client = talk_order._default_client = lambda: client
    object_storage.set_object_store(store)
    rtcfg.JOBS_DIR = tempfile.mkdtemp()
    EP._sha = lambda source: "a" * 64
    EP.bound_unit = EP._stored_check = EP._understanding = lambda sid: None
    asked: list[tuple[str, float, str]] = []

    class Slow(Recorded):
        def __init__(self, sid):
            super().__init__([reply(("reply", {"message": "Yes. The part is still being read."}))])
            self.sid = sid

        async def __call__(self, messages, tools, effort=""):
            asked.append((self.sid, time.monotonic(), json.dumps(messages)))
            await asyncio.sleep(SLOW_S)
            return await super().__call__(messages, tools, effort)
    ports.router_engineer = lambda job_id="", user_id="": Slow(job_id)
    ports.router_checker = lambda job_id="", user_id="": None
    composed: list[int] = []
    # (counted from the moment the worker has the messages: the in-memory broker is looked at once a second, Redis hands
    # them over at once)
    taken: list[float] = []
    run_talk = EC.run_talk
    EC.run_talk = lambda **kw: (taken.append(time.monotonic()), run_talk(**kw))[1]
    celery_worker._compose_thread_worker = lambda: (composed.append(1), celery_worker._load_chat())

    def send(sid, key, text="what would you do with it?"):
        # (a worker is reading every one of these parts, and goes on reading)
        EP._put_marker(store, sid, {"sha": "a" * 64, "state": "reading", "since": time.time(), "beat": time.time()})
        EC._write_owed(sid, {"key": key, "status": "thinking", "since": time.time()})     # (as EC.ask does)
        talk_order.join(sid, key)
        tasks.engineer_talk.apply_async(
            kwargs={"session_id": sid, "owner_id": "u1", "key": key, "text": text, "source": {"source_id": sid}},
            task_id=talk_order.talk_task_id(sid, key))

    def until(done, seconds=60.0):
        end = time.monotonic() + seconds
        while not done() and time.monotonic() < end:
            time.sleep(0.02)
        return done()

    def answered(sid):
        return (EC.owed(sid) or {}).get("status") == "done"
    app = celery_worker.celery_app
    app.conf.update(broker_url="memory://", result_backend="cache+memory://", broker_transport_options={},
                    result_backend_transport_options={})
    out: dict = {}
    with start_worker(app, pool="threads", concurrency=128, perform_ping_check=False, queues=["engineer_talk"],
                      shutdown_timeout=60):
        out["composed"] = composed
        t0 = time.monotonic()
        for i in range(CHATS):
            send(f"s{i}", f"k{i}")
        until(lambda: len(asked) == CHATS)
        out["asked"] = len(asked)
        out["last_began_s"] = round(max(t for _s, t, _m in asked) - min(taken), 2)
        out["answered"] = until(lambda: all(answered(f"s{i}") for i in range(CHATS)))
        out["all_answered_s"] = round(time.monotonic() - t0, 2)
        out["said_still_reading"] = sum("STILL BEING READ" in m for _s, _t, m in asked)
        asked.clear()
        for sid, key, text in (("p1", "a", "first words"), ("p1", "b", "second words"), ("p2", "c", "somebody else")):
            send(sid, key, text)
        until(lambda: len(asked) == 3)
        mine = [(t, m) for s, t, m in asked if s == "p1"]
        other = next(t for s, t, _m in asked if s == "p2")
        out["in_order"] = "first words" in mine[0][1] and "second words" not in mine[0][1] and "second words" in mine[1][1]
        out["second_after_first_s"] = round(mine[1][0] - mine[0][0], 2)
        out["other_after_first_s"] = round(other - mine[0][0], 2)
        out["last_answered"] = until(lambda: (EC.owed("p1") or {}).get("key") in (None, "b") and answered("p1"))
    return out


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    print("DRIVEN " + json.dumps(main()))
