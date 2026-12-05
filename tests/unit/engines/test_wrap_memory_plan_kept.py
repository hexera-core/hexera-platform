"""WALL-tmp38: a wrap stopped by memory keeps its plan - the run ends as out of memory for the same plan one machine
up; only on the largest product machine is the wall made one wrap size coarser, by count, and said with the numbers."""
from __future__ import annotations

import subprocess
import time

from meshpipeline.engines.bodyfit import wrapped_run as WRP

KW: dict = {"stage": None, "route": None, "keep": None, "restore": None, "prepare": None, "bashrc": "",
            "share_by": 0.0, "threads": 1, "log_lines": []}


def _memory_stop() -> subprocess.TimeoutExpired:
    exc = subprocess.TimeoutExpired(["wrap"], 600.0)
    exc.out_of_memory, exc.used_gib, exc.limit_gib = True, 29.8, 30.0
    return exc


def _once_out_of_memory(calls: list):
    def once(ws, spec, record, **kw):
        calls.append(dict(spec.get("wrap") or {}))
        if len(calls) == 1:
            record["wrap"] = {"alpha_mm": 0.5, "wall_triangles": 0, "refused": "the wrap stage ran out of memory",
                              "out_of_memory": {"used_gib": 29.8, "limit_gib": 30.0}}
            return None
        record["wrap"] = {"alpha_mm": 1.0, "wall_triangles": 100_000}
        return {"route": "P", "mesh_ok": True}
    return once


def test_a_memory_stop_of_the_wrap_stage_is_recorded_with_its_numbers(tmp_path):
    calls: list = []

    def stage(ws, name, *, timeout, threads, extra=()):
        calls.append(name)
        raise _memory_stop()
    record: dict = {}
    got = WRP._run_once(tmp_path, {"wrap": {"allowed": True}}, record, **{**KW, "stage": stage},
                        deadline=time.monotonic() + 3600.0)
    assert got is None and calls == ["wrap"]
    assert record["wrap"]["refused"] == "the wrap stage ran out of memory"
    assert record["wrap"]["out_of_memory"] == {"used_gib": 29.8, "limit_gib": 30.0}


def test_with_a_bigger_machine_left_the_run_ends_out_of_memory_with_the_plan_kept(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WRP, "_run_once", _once_out_of_memory(calls))
    monkeypatch.setattr(WRP, "_bigger_machine", lambda ws: True)
    record: dict = {}
    got = WRP.run(tmp_path, {"wrap": {"allowed": True}, "layers": 8}, record, deadline=time.monotonic() + 3600.0,
                  **KW)
    assert got is None and len(calls) == 1                       # never one size coarser on this box
    oom = record["wrap"]["out_of_memory"]
    assert oom["plan_kept"] and oom["rule"] == "WALL-tmp38" and not oom["largest_machine"]
    said = WRP.refused_output(record)
    assert "29.8 GB" in said and "bigger machine" in said and "coarser" not in said
    assert "retry_coarser" not in record["wrap"]


def test_on_the_largest_machine_the_wall_is_made_one_size_coarser_and_said(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WRP, "_run_once", _once_out_of_memory(calls))
    monkeypatch.setattr(WRP, "_bigger_machine", lambda ws: False)
    record: dict = {}
    got = WRP.run(tmp_path, {"wrap": {"allowed": True}, "layers": 8}, record, deadline=time.monotonic() + 3600.0,
                  **KW)
    assert got and len(calls) == 2 and calls[1]["alpha_min_mm"] == 2 * 0.5      # a fixed step, by count
    rc = record["wrap"]["retry_coarser"]
    assert rc["rule"] == "WALL-tmp38" and rc["delivered"] and rc["for_memory"]["largest_machine"]
    said = WRP.delivered(record)["words"]
    assert "largest machine ran out of memory" in said and "29.8 GB" in said and "one size coarser" in said


def test_the_old_way_retries_coarser_on_any_box_behind_its_switch(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WRP, "_run_once", _once_out_of_memory(calls))
    monkeypatch.setattr(WRP, "_bigger_machine", lambda ws: True)
    monkeypatch.setattr(WRP, "MEMORY_COARSER", [True])
    record: dict = {}
    got = WRP.run(tmp_path, {"wrap": {"allowed": True}, "layers": 8}, record, deadline=time.monotonic() + 3600.0,
                  **KW)
    assert got and len(calls) == 2 and record["wrap"]["retry_coarser"]["rule"] == "WALL-tmp9"


def test_the_same_stop_gives_the_same_record_every_time(tmp_path, monkeypatch):
    monkeypatch.setattr(WRP, "_bigger_machine", lambda ws: True)
    outs = []
    for _ in range(2):
        calls: list = []
        monkeypatch.setattr(WRP, "_run_once", _once_out_of_memory(calls))
        record: dict = {}
        WRP.run(tmp_path, {"wrap": {"allowed": True}}, record, deadline=time.monotonic() + 3600.0, **KW)
        outs.append(record["wrap"])
    assert outs[0] == outs[1]
