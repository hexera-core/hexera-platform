"""INT-tmp42 (the plan holds no clock) and INT-tmp43 as amended by INT-tmp48 (the ladder planned once from counts; a
route tried for its counted reason and stopped only on a stall or a crawl), on synthetic inputs."""
from __future__ import annotations

import time

import pytest
from tests.unit.engines.test_bodyfit_internal import _internal_case, _ok

from meshpipeline.engines.bodyfit import internal_plan as IP
from meshpipeline.engines.bodyfit import ladder_clock as LC

# ---------------------------------------------------------------- INT-tmp42: no clock in the plan


def test_the_ladder_module_holds_no_clock():
    for gone in ("job_clock_s", "whole", "marks", "later_until", "FIRST_ROUTE_MARGIN", "EXTERNAL_WEIGHTS"):
        assert not hasattr(LC, gone), gone
    assert not hasattr(IP, "cells_for_time")
    assert LC.RULE_PLAN_CLOCK == "INT-tmp42" and LC.RULE_SLICES == "INT-tmp43" and LC.RULE_WATCH == "INT-tmp48"


def test_the_counted_time_is_said_from_the_cells_alone():
    rate = IP.first_mesh_rate(16)
    assert LC.planned_seconds(2_000_000, rate) == LC.planned_seconds(2_000_000, rate)
    big, small = LC.planned_seconds(4_000_000, rate), LC.planned_seconds(2_000_000, rate)
    assert all(big[k] >= small[k] for k in small) and any(big[k] > small[k] for k in small)


# ---------------------------------------------------------------- INT-tmp43: the ladder planned once, from counts


def test_the_order_comes_from_the_counts():
    assert LC.internal_order(5) == ("iP", "iP1", "iB", "iA")
    assert LC.internal_order(5, hxt_fills=False) == ("iP1", "iB", "iA")
    assert LC.internal_order(0) == ("iB",)
    assert LC.EXTERNAL_ORDER == ("A", "P", "P1", "A2", "B")


def test_a_slow_first_route_never_costs_the_later_routes_their_turn(tmp_path, monkeypatch):
    # iP takes its (real) time and comes back with nothing: iP1, iB and iA are still tried, in their planned order,
    # each for its counted reason - no slice, no mark, no "time ran out"
    def slow():
        time.sleep(0.3)
        return {"why": "the layer stack stopped"}
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": slow, "iP1": {"why": "stack stopped"},
                                                               "iA": _ok(), "iB": _ok(failed=2)})
    out = IR.run(tmp_path, spec, bashrc="")
    assert started == ["iP", "iP1", "iB", "iA"] and out["rc"] == 0
    assert out["bodyfit"]["pick"]["route"] == "iA"
    assert out["bodyfit"]["ladder"]["rule"] == LC.RULE_SLICES and out["bodyfit"]["ladder"]["stop_rule"] == LC.RULE_WATCH
    assert not any("time ran out" in str(r.get("why")) for r in out["bodyfit"]["routes"])


@pytest.mark.parametrize("wall_s", [0.0, 0.3])
def test_two_runs_with_different_earlier_steps_plan_the_same_ladder(tmp_path, monkeypatch, wall_s):
    from meshpipeline.engines import determinism as det
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": _ok(), "iP1": _ok(), "iA": _ok(), "iB": _ok()},
                                       estimated_cells=2_000_000)

    def wall(ws, stage, **kw):
        time.sleep(wall_s)                                              # the wall step slower on one run
        return 0, {"seconds": wall_s}
    monkeypatch.setattr(IR, "_stage", wall)
    out = IR.run(tmp_path, spec, bashrc="")
    ladder = out["bodyfit"]["ladder"]
    assert ladder["order"] == ["iP", "iP1", "iB", "iA"]
    assert ladder["planned_s"] == LC.planned_seconds(2_000_000, IP.first_mesh_rate(det.job_cpus()))
    assert started == ["iP"]


def test_an_external_slow_first_route_is_followed_by_route_p(tmp_path, monkeypatch):
    from tests.unit.engines.test_bodyfit_plan import _runner_case, _sound

    def slow_a():
        time.sleep(0.3)
        return {"why": "gmsh stopped"}
    R, started = _runner_case(tmp_path, monkeypatch, {"A": slow_a, "P": _sound(0, 99.0), "P1": _sound(0, 99.0),
                                                      "B": _sound(0, 99.0)})
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": True, "why": None, "seconds": 0.0})
    out = R._run_bodyfit_local(tmp_path, timeout=1)       # the platform's wall: never a stop of a route here
    assert started[:2] == ["A", "P"] and out["rc"] == 0
    assert out["bodyfit"]["ladder"]["rule"] == LC.RULE_SLICES
