# Responsibility: Verify the per-job run log: record shape, never-raise, the Redis store's seq paging and cap,
#                 the CRS relay (engine events -> run log, in this process and read back from the v5 child), the
#                 graph node wrapper and the mesh-run lines.
from __future__ import annotations

import asyncio

import pytest

from meshpipeline.adapters.run_log import redis as R
from meshpipeline.contracts import run_log


class _FakeRedis:
    """The few list/string commands the store uses, in memory."""

    def __init__(self):
        self.lists: dict[str, list[str]] = {}
        self.vals: dict[str, int] = {}
        self.expiries: dict[str, int] = {}

    def incrby(self, key, n):
        self.vals[key] = self.vals.get(key, 0) + n
        return self.vals[key]

    def get(self, key):
        return self.vals.get(key)

    def llen(self, key):
        return len(self.lists.get(key, []))

    def rpush(self, key, *items):
        self.lists.setdefault(key, []).extend(items)

    def ltrim(self, key, start, end):
        items = self.lists.get(key, [])
        n = len(items)
        s = start if start >= 0 else max(0, n + start)
        e = end if end >= 0 else n + end
        self.lists[key] = items[s:e + 1]

    def expire(self, key, ttl):
        self.expiries[key] = ttl

    def lrange(self, key, start, end):
        items = self.lists.get(key, [])
        return items[start:end + 1] if end >= 0 else items[start:]

    def pipeline(self):
        return _Pipe(self)

    def eval(self, script, nkeys, *args):
        """The append script, as Redis would run it (atomically)."""
        assert script is R._APPEND_LUA and nkeys == 2
        key, seq_key, keep, ttl, *bodies = args
        last = self.incrby(seq_key, len(bodies))
        first = last - len(bodies) + 1
        for i, body in enumerate(bodies):
            rest = body[1:]
            self.rpush(key, '{"seq":' + str(first + i) + ("" if rest == "}" else ",") + rest)
        self.ltrim(key, -int(keep), -1)
        self.expire(key, int(ttl))
        self.expire(seq_key, int(ttl))
        return last


class _Pipe:
    def __init__(self, r):
        self.r, self.calls = r, []

    def __getattr__(self, name):
        def call(*a):
            self.calls.append((name, a))
            return self
        return call

    def execute(self):
        return [getattr(self.r, n)(*a) for n, a in self.calls]


class _MemStore:
    def __init__(self):
        self.rows: list[dict] = []

    def append(self, job_id, records):
        for rec in records:
            self.rows.append({**rec, "seq": len(self.rows) + 1})

    def read(self, job_id, *, after=0, limit=1000):
        return [r for r in self.rows if r["job_id"] == job_id and r["seq"] > after][:limit]


@pytest.fixture
def store(monkeypatch):
    mem = _MemStore()
    monkeypatch.setattr(run_log, "_store", mem)
    monkeypatch.setattr(run_log, "_inline", True)
    return mem


def test_records_are_written_off_the_callers_thread(monkeypatch):
    import threading

    gate = threading.Event()
    mem = _MemStore()

    class _Slow:
        def append(self, job_id, records):
            gate.wait(5)                                                  # a Redis that hangs
            mem.append(job_id, records)

    monkeypatch.setattr(run_log, "_store", _Slow())
    monkeypatch.setattr(run_log, "_inline", False)
    run_log.record("job-q", "node", "node_start")                         # returns at once
    run_log.record("job-q", "node", "node_end")
    assert mem.rows == []
    gate.set()
    assert run_log.flush(5.0)
    assert [r["event"] for r in mem.rows] == ["node_start", "node_end"]


def test_a_record_is_tagged_with_the_job_source_and_machine(store):
    run_log.record("job-1", "job", "worker_start", queue="simulation_jobs", event="clash")
    (rec,) = store.rows
    assert rec["job_id"] == "job-1" and rec["source"] == "job" and rec["event"] == "worker_start"
    assert rec["severity"] == "INFO" and rec["host"] and rec["pid"] and rec["ts"].endswith("Z")
    assert rec["queue"] == "simulation_jobs"
    assert rec["x_event"] == "clash"           # a field never overwrites a core key


def test_no_job_or_no_store_or_a_broken_store_is_a_dropped_line(monkeypatch, store):
    run_log.record(None, "job", "x")
    run_log.record("", "job", "x")
    assert store.rows == []

    class _Broken:
        def append(self, job_id, records):
            raise ConnectionError("redis is gone")

    monkeypatch.setattr(run_log, "_store", _Broken())
    run_log.record("job-1", "job", "x")         # never raises
    monkeypatch.setattr(run_log, "_store", None)
    run_log.record("job-1", "job", "x")
    assert run_log.read("job-1") == []


def test_a_huge_record_is_cut_to_fit_and_an_exception_keeps_its_traceback(store):
    try:
        raise ValueError("boom")
    except ValueError as exc:
        run_log.record("j", "crs", "v5_failed", severity="ERROR", blob="x" * 200_000,
                       many=list(range(5000)), **run_log.exception_fields(exc))
    (rec,) = store.rows
    assert rec["exc_type"] == "ValueError" and "boom" in rec["traceback"]
    import json
    assert len(json.dumps(rec)) <= run_log.MAX_RECORD + 200


def test_the_redis_store_numbers_pages_caps_and_expires(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(R, "k", lambda name: f"pfx:{name}")
    monkeypatch.setattr(R, "JOB_KEEP", 50)
    s = R.RedisRunLogStore(fake)
    for i in range(12):
        s.append("j", [run_log.entry("j", "crs", "step", i=i * 10 + n) for n in range(10)])
    assert len(fake.lists["pfx:job:j:run_log"]) == 50                     # the newest 50 of 120
    assert fake.expiries["pfx:job:j:run_log"] == R.JOB_TTL_S
    assert [r["seq"] for r in s.read("j", after=0, limit=3)] == [71, 72, 73]
    assert [r["seq"] for r in s.read("j", after=100, limit=5)] == [101, 102, 103, 104, 105]
    assert [r["seq"] for r in s.read("j", after=118)] == [119, 120]
    assert s.read("j", after=120) == []
    assert s.read("other") == []


def test_the_redis_store_keeps_the_bytes_and_reads_past_a_trimmed_head(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(R, "k", lambda name: name)
    s = R.RedisRunLogStore(fake)
    s.append("j", [run_log.entry("j", "job", "a", empty=[], none={}), run_log.entry("j", "job", "b")])
    first = s.read("j")[0]
    assert first["seq"] == 1 and first["empty"] == [] and first["none"] == {}
    fake.lists["job:j:run_log"].pop(0)                                    # trimmed meanwhile
    assert [r["event"] for r in s.read("j", after=0)] == ["b"]


def test_the_crs_relay_batches_engine_events_and_skips_the_noise(store):
    relay = run_log.CrsRelay("job-9", every_s=60).start()
    relay.push({"event": "phase", "severity": "INFO", "ts": "t", "phase": "heal", "file_sha256": "ab",
                "file_name": "p.step", "round": 1})
    relay.push({"event": "diagnosed_keys", "keys": ["a"]})
    relay.push({"event": "heat", "severity": "WARNING", "op": "split_turn", "result": "died"})
    assert store.rows == []                                               # nothing written on the repair's thread
    relay.stop()
    assert [r["event"] for r in store.rows] == ["phase", "heat"]
    assert store.rows[0]["source"] == "crs" and store.rows[0]["phase"] == "heal"
    assert store.rows[0]["crs_ts"] == "t" and store.rows[1]["severity"] == "WARNING"
    assert relay.count == 2


def test_the_crs_engine_events_reach_the_job_log_in_process_and_from_the_child(store):
    from meshpipeline.cad.repair_v5 import events as EV
    from meshpipeline.pipeline import crs_run_log

    stop = crs_run_log.start("job-c")
    try:
        EV.emit("op_tried", op="close_faces", result="kept")             # this process (listener)
        EV.forward({"event": "wall_stop", "severity": "WARNING", "pid": 4242})  # read back from the child
    finally:
        stop()
    events = [r["event"] for r in store.rows]
    assert events[0] == "crs_relay_start" and events[-1] == "crs_relay_end"
    assert "op_tried" in events and "wall_stop" in events
    EV.emit("after_stop")
    assert "after_stop" not in [r["event"] for r in store.rows]           # the listener is gone


def test_every_graph_node_says_its_start_end_and_crash(store):
    from meshpipeline.pipeline import graph

    async def ok(state):
        assert run_log.current_job() == "job-g"                           # a mesh call inside knows the job
        return {"executor_success": True, "retry_count": 1, "big": {"no": "dicts"}}

    async def bad(state):
        raise RuntimeError("node broke")

    asyncio.run(graph._logged_node("node_executor", ok, {"job_id": "job-g"}))
    with pytest.raises(RuntimeError):
        asyncio.run(graph._logged_node("node_builder", bad, {"job_id": "job-g"}))
    rows = [(r["event"], r["node"]) for r in store.rows]
    assert rows == [("node_start", "node_executor"), ("node_end", "node_executor"),
                    ("node_start", "node_builder"), ("node_error", "node_builder")]
    end = store.rows[1]
    assert end["executor_success"] is True and "big" not in end and end["wall_s"] >= 0
    assert store.rows[3]["exc_message"] == "node broke" and store.rows[3]["severity"] == "ERROR"
    assert run_log.current_job() == ""


def test_a_mesh_run_end_flags_a_timeout_and_a_suspected_oom(store):
    with run_log.bound("job-m"):
        run_log.mesh_launched(engine="gmsh", timeout=600, run_no=1)
        run_log.mesh_ended({"rc": 0, "timed_out": False, "ran_on": "vm-a", "log_tail": "ok"}, engine="gmsh",
                           wall_s=12.3)
        run_log.mesh_ended({"rc": 137, "timed_out": False, "log_tail": "Killed"}, engine="gmsh", wall_s=3)
        run_log.mesh_ended(None, engine="gmsh", wall_s=1, error=TimeoutError("no answer"))
    run_log.mesh_ended({"rc": 0}, engine="gmsh", wall_s=1)                # no job bound: nothing
    launch, good, oom, err = store.rows
    assert launch["event"] == "mesh_launch" and launch["timeout_s"] == 600
    assert good["severity"] == "INFO" and good["ran_on"] == "vm-a" and good["suspected_oom"] is False
    assert oom["severity"] == "WARNING" and oom["suspected_oom"] is True
    assert err["event"] == "mesh_error" and err["exc_type"] == "TimeoutError"
    assert len(store.rows) == 4
