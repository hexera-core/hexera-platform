# Responsibility: Verify the CFD simplification in shadow (application/cfd_simplify_shadow): which runs it follows (an external CFD run that delivered, only where the deployment asks), each candidate judged against the original (cells saved, flow changes, the verdict), and its start and its watch - sent away, looked at, collected and recorded, the machine released whatever the end - never raising and never touching the run.
# Boundaries: the remote route, the queue and the case building are faked; nothing is meshed, solved or sent.
from __future__ import annotations

import pytest

import meshpipeline.settings.cad_simplify as scfg
from meshpipeline.application import cfd_simplify_shadow as S
from meshpipeline.contracts import cfd_check_remote as seam
from meshpipeline.contracts import cfd_simplify_shadow as queue


@pytest.fixture
def shadow(monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "shadow")
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD_BUDGET", 0.005)
    records: list = []
    monkeypatch.setattr(S, "_record", lambda job_id, rec: records.append((job_id, rec)))
    return records


def test_the_shadow_follows_only_an_external_cfd_run_and_only_where_the_deployment_asks(monkeypatch):
    run = {"flow_topology": "external", "geometry": {"ref": {}}}
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "off")
    assert S.unwanted(run) == "off"
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "shadow")
    assert S.unwanted(run) == ""
    assert S.unwanted({**run, "flow_topology": "internal"}) == "not an external flow"
    assert S.unwanted({"flow_topology": "external"}) == "no geometry"


def test_a_runs_flow_axis_is_a_direction_and_none_when_it_named_none():
    assert S.flow_direction("+x") == (1.0, 0.0, 0.0) and S.flow_direction("-y") == (0.0, -1.0, 0.0)
    assert S.flow_direction("z") == (0.0, 0.0, 1.0)
    assert S.flow_direction(None) is None and S.flow_direction("up") is None


def _flow(drag, lift=0.0, side=0.0):
    return {"ok": True, "drag": drag, "lift": lift, "side": side}


def test_each_candidate_is_kept_only_when_it_saves_cells_and_moves_no_flow_quantity_past_the_budget(shadow):
    plan = {"candidates": {"package": {"kind": "brep"}, "relax1": {"kind": "mesh"}, "relax2": {"kind": "mesh"}},
            "skipped": {}}
    result = {"cases": {
        "original": {"ok": True, "cells": 1_000_000, "flow": _flow(0.020)},
        "package": {"ok": True, "cells": 750_000, "flow": _flow(0.0204)},       # saves 25%, drag +2%: refused
        "relax1": {"ok": True, "cells": 500_000, "flow": _flow(0.02005)},       # saves 50%, drag +0.25%: kept
        "relax2": {"ok": False, "why": "the case did not mesh", "cells": None},
    }}
    j = S.judge(result, plan)["candidates"]
    assert j["package"]["verdict"] == "refuse" and j["package"]["cells_saved"] == pytest.approx(0.25)
    assert j["relax1"]["verdict"] == "keep" and j["relax1"]["worst"] == pytest.approx(0.0025)
    assert "verdict" not in j["relax2"] and j["relax2"]["why"] == "the case did not mesh"


def test_a_candidate_that_saves_no_cells_is_never_kept_however_little_it_moves_the_flow(shadow):
    plan = {"candidates": {"package": {"kind": "brep"}}, "skipped": {}}
    result = {"cases": {"original": {"ok": True, "cells": 1_000_000, "flow": _flow(0.02)},
                        "package": {"ok": True, "cells": 1_100_000, "flow": _flow(0.02)}}}
    assert S.judge(result, plan)["candidates"]["package"]["verdict"] == "refuse"


class _Remote:
    def __init__(self, state="running"):
        self.state, self.started, self.released = state, [], []

    def start(self, ws, *, key, timeout_s):
        self.started.append((key, sorted(p.name for p in (ws / "cases").iterdir())))
        return {"op": "x", "vm": "vm-1", "machine": "c2d", "started_at": 0.0}

    def look(self, handle):
        return {"state": self.state, "why": "gone" if self.state == "lost" else ""}

    def collect(self, handle, dest):
        return {"rc": 0, "cases": {"original": {"ok": True, "cells": 10, "flow": _flow(1.0)},
                                   "relax1": {"ok": True, "cells": 5, "flow": _flow(1.001)}}}

    def release(self, handle, *, why):
        self.released.append(why)


def _fake_build(facts, ws):
    for name in ("original", "relax1"):
        (ws / "cases" / name).mkdir(parents=True)
    return {"cases": [{"name": "original", "solve": True, "flow": [1, 0, 0], "length_m": 0.1},
                      {"name": "relax1", "solve": True, "flow": [1, 0, 0], "length_m": 0.1}],
            "candidates": {"relax1": {"kind": "mesh", "feature_offset": 1}}, "skipped": {}, "rendered": {},
            "flow": [1, 0, 0], "length_m": 0.1, "budget": 1_000_000}


def test_a_start_sends_the_check_away_and_queues_its_watch(shadow, monkeypatch):
    remote, watches = _Remote(), []
    monkeypatch.setattr(seam, "_remote", remote)
    monkeypatch.setattr(queue, "_watch", lambda **k: watches.append(k))
    monkeypatch.setattr(S, "build", _fake_build)
    assert S.start({"job_id": "j1"}) == "started"
    assert remote.started == [("j1", ["original", "relax1"])] and watches[0]["countdown"] == S.WATCH_EVERY_S
    assert watches[0]["plan"]["candidates"] == {"relax1": {"kind": "mesh", "feature_offset": 1}}


def test_a_start_with_no_route_or_no_machine_records_why_and_leaves_nothing_running(shadow, monkeypatch):
    monkeypatch.setattr(seam, "_remote", None)
    assert S.start({"job_id": "j1"}) == "no route" and shadow[-1][1]["outcome"] == "no_route"

    class _NoMachine(_Remote):
        def start(self, ws, *, key, timeout_s):
            raise seam.CheckNotStarted("QUOTA_EXCEEDED")
    monkeypatch.setattr(seam, "_remote", _NoMachine())
    monkeypatch.setattr(S, "build", _fake_build)
    assert S.start({"job_id": "j1"}) == "not started" and shadow[-1][1]["outcome"] == "not_started"


def test_a_running_check_is_looked_at_again_a_done_one_judged_and_recorded_and_released(shadow, monkeypatch):
    watches: list = []
    monkeypatch.setattr(queue, "_watch", lambda **k: watches.append(k))
    plan = {"candidates": {"relax1": {"kind": "mesh", "feature_offset": 1}}, "skipped": {}, "started_at": 0.0}
    running = _Remote("running")
    monkeypatch.setattr(seam, "_remote", running)
    assert S.watch("j1", {"vm": "vm-1"}, plan, now=60.0) == "waiting" and len(watches) == 1 and not running.released
    done = _Remote("done")
    monkeypatch.setattr(seam, "_remote", done)
    assert S.watch("j1", {"vm": "vm-1"}, plan, now=60.0) == "judged" and done.released == ["collected"]
    rec = shadow[-1][1]
    assert rec["outcome"] == "judged" and rec["candidates"]["relax1"]["verdict"] == "keep"
    assert rec["candidates"]["relax1"]["cells_saved"] == pytest.approx(0.5)


def test_a_lost_or_overdue_check_is_released_and_said_so(shadow, monkeypatch):
    lost = _Remote("lost")
    monkeypatch.setattr(seam, "_remote", lost)
    assert S.watch("j1", {"vm": "vm-1"}, {"started_at": 0.0}, now=60.0) == "lost" and lost.released == ["gone"]
    overdue = _Remote("running")
    monkeypatch.setattr(seam, "_remote", overdue)
    assert S.watch("j1", {"vm": "vm-1"}, {"started_at": 0.0}, now=S.GIVE_UP_S + 1) == "out of time"
    assert overdue.released and shadow[-1][1]["outcome"] == "out_of_time"


def test_the_shadow_is_queued_after_a_run_only_when_it_delivered_and_is_wanted(monkeypatch):
    import logging

    from meshpipeline.application import post_terminal as pt
    started: list = []
    monkeypatch.setattr(queue, "_start", lambda **k: started.append(k))
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "shadow")
    run = {"flow_topology": "external", "geometry": {"ref": {}}, "flow_axis": "+x", "engine": "snappy"}
    log = logging.getLogger("test")
    pt.enqueue_cfd_simplify_shadow("j1", run, delivered=False, jlog=log)
    assert started == []
    pt.enqueue_cfd_simplify_shadow("j1", run, delivered=True, jlog=log)
    assert started[0]["facts"]["job_id"] == "j1" and started[0]["facts"]["flow_axis"] == "+x"
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "off")
    pt.enqueue_cfd_simplify_shadow("j2", run, delivered=True, jlog=log)
    assert len(started) == 1
