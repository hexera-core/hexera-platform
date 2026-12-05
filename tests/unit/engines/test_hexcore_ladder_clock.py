"""INT-tmp42 (the plan is made on the job's clock, not on the time the steps before it left) and INT-tmp43 (the ladder
planned once, in slices; a route tried for a counted reason, the clock only stopping a step), on synthetic inputs."""
from __future__ import annotations

import json
import time

import pytest
from tests.unit.engines.test_bodyfit_internal import _field, _internal_case, _ok

from meshpipeline.engines.bodyfit import internal_plan as IP
from meshpipeline.engines.bodyfit import ladder_clock as LC

# ---------------------------------------------------------------- INT-tmp42: one clock for one job


def test_the_clock_is_read_in_whole_steps_whatever_ran_before():
    # a 45-minute job: what ran before the driver took 48 s on one run and 62 s on the next
    assert LC.job_clock_s(2700.0 - 48.0, 2700.0 - 48.0 - 258.0) == LC.job_clock_s(2700.0 - 62.0, 2700.0 - 62.0 - 273.0)
    assert LC.job_clock_s(2652.0, 2400.0) == 2400.0                      # rounded down: never more than the job has
    assert LC.job_clock_s(None, None) is None and LC.job_clock_s(0.0, None) is None
    assert LC.whole(100.0) == 100.0                                      # under one step: itself


def test_a_staging_that_overran_its_share_plans_on_the_time_left():
    # 25 of 27 minutes spent staging: the 100 s left are the clock, as before
    assert LC.job_clock_s(1620.0, 100.0) == 100.0
    assert LC.job_clock_s(1620.0, 0.6 * 1500.0) == 1500.0                # within the staging's share: the job's clock


def _clock_file(ws, budget_s):
    from meshpipeline.cad.alpha_wrap.inside_stage import CLOCK_FILE
    (ws / CLOCK_FILE).write_text(json.dumps({"budget_s": budget_s, "until_epoch": 0.0, "job_until_epoch": 0.0}))


@pytest.mark.parametrize("staging_s", [258.0, 273.0])
def test_two_runs_with_different_staging_times_plan_the_same_cells(tmp_path, monkeypatch, staging_s):
    from meshpipeline.engines.bodyfit import driver as D
    from meshpipeline.engines.bodyfit import internal as I
    _clock_file(tmp_path, 1613.0)
    monkeypatch.setattr(D, "_time_budget", lambda state: 1613.0 - staging_s)
    assert I.plan_clock_s(tmp_path, {}) == 1500.0
    assert IP.cells_for_time(I.plan_clock_s(tmp_path, {}), 16) == IP.cells_for_time(1500.0, 16)


def test_one_clock_gives_one_set_of_sizes():
    # the same field held to the cells of two runs' clocks: before, 1354 s and 1367 s left; now one clock
    P, F, R = _field()
    kw = {"points": P, "faces": F, "radius": R, "port_diameters": [0.05, 0.05], "volume_m3": 3e-5,
          "wall_area_m2": 6e-3, "layers": 10}
    free = IP.make_sizes(cell_limit=10 ** 12, soft_budget=10 ** 12, **kw)
    plans = []
    for left_after_staging in (1354.0, 1367.2):
        clock = LC.job_clock_s(1613.0, left_after_staging)
        limit = min(int(0.5 * free["estimated_cells"]), IP.cells_for_time(clock, 16) or 10 ** 12)
        s = IP.make_sizes(cell_limit=limit, soft_budget=limit, **kw)
        plans.append((s["estimated_cells"], float(s["h_narrow_m"]), list(map(float, s["sizes"]))))
    assert plans[0] == plans[1]


def test_the_plan_is_held_with_the_first_routes_margin():
    n = IP.cells_for_time(2400.0, 16)
    assert n == int(0.35 * 2400.0 * IP.FIRST_MESH_CELLS_PER_S / LC.FIRST_ROUTE_MARGIN)


# ---------------------------------------------------------------- INT-tmp43: the ladder in slices


def test_the_marks_are_the_clocks_and_nothing_else():
    m = LC.marks(1500.0, 0.35, LC.internal_weights())
    assert m[0] == pytest.approx(525.0) and m[-1] == pytest.approx(900.0)
    wb, wa = LC.internal_weights()
    assert m[1] - m[0] == pytest.approx(375.0 * wb / (wb + wa))
    assert LC.marks(1500.0, 0.35, LC.internal_weights()) == m          # planned once: the same every time


def test_a_later_route_keeps_its_slice_after_a_slow_first_one():
    m = LC.marks(1000.0, 0.35, (1.0, 1.0))                              # 350 | 475 | 600
    # on time: its own mark
    assert LC.later_until(0.0, m, 1, now=300.0, followed=True) == pytest.approx(475.0)
    # the route before it came back late (its stop overran by 50 s): its whole slice from now, inside the end
    assert LC.later_until(0.0, m, 1, now=400.0, followed=True) == pytest.approx(525.0)
    assert LC.later_until(0.0, m, 1, now=590.0, followed=True) == pytest.approx(600.0)
    # nothing can follow it: the ladder's end
    assert LC.later_until(0.0, m, 1, now=300.0, followed=False) == pytest.approx(600.0)


def _deadlines(monkeypatch):
    """The routes' deadlines as handed to each internal route, with the time each started."""
    from meshpipeline.engines.bodyfit import internal_run as IR
    seen: dict[str, tuple[float, float]] = {}
    real = IR._route_once

    def spy(ws, route, spec, **kw):
        seen[route] = (time.monotonic(), float(kw["deadline"]))
        return real(ws, route, spec, **kw)
    monkeypatch.setattr(IR, "_route_once", spy)
    return seen


def test_a_slow_first_route_leaves_the_later_route_its_slice(tmp_path, monkeypatch):
    # a 2-second job: iP takes 1 s - past its first share (0.7 s) - and comes back stopped by its clock; route iB is
    # tried for its counted reason (no mesh yet) and gets at least its own slice, iA too
    def slow():
        time.sleep(1.0)
        return {"why": "stopped at its time limit", "stopped": "time"}
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": slow, "iP1": _ok(), "iA": _ok(),
                                                               "iB": _ok(failed=2)}, time_budget_s=2.0)
    seen = _deadlines(monkeypatch)
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert started == ["iP", "iB", "iA"]                              # iP1 is not tried after iP's clock stopped it
    m = IR.ladder_marks(spec, 2.0)
    t_b, until_b = seen["iB"]
    assert until_b - t_b >= (m[1] - m[0]) - 0.01                       # iB's own slice, though iP ran late
    t_a, until_a = seen["iA"]
    assert until_a - t_a > 0
    assert out["rc"] == 0 and out["bodyfit"]["pick"]["route"] in ("iA", "iB")
    assert out["bodyfit"]["clock"]["ladder"]["rule"] == LC.RULE_SLICES


@pytest.mark.parametrize("wall_s", [0.0, 0.3])
def test_two_runs_with_different_earlier_steps_plan_the_same_ladder(tmp_path, monkeypatch, wall_s):
    from meshpipeline.engines import determinism as det
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": _ok(), "iP1": _ok(), "iA": _ok(), "iB": _ok()},
                                       time_budget_s=1500.0, estimated_cells=2_000_000)

    def wall(ws, stage, **kw):
        time.sleep(wall_s)                                              # the wall step slower on one run
        return 0, {"seconds": wall_s}
    monkeypatch.setattr(IR, "_stage", wall)
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    ladder = out["bodyfit"]["clock"]["ladder"]
    assert ladder["iP_by_s"] == pytest.approx(525.0) and ladder["iA_by_s"] == pytest.approx(900.0)
    assert ladder["planned_s"] == LC.planned_seconds(2_000_000, IP.first_mesh_rate(det.job_cpus()))
    assert started == ["iP"]


def test_a_route_with_its_time_spent_is_passed_and_the_next_step_taken(tmp_path, monkeypatch):
    # the job's own deadline came while iP ran: iB and iA are passed, said - never started with time already gone
    def slow():
        time.sleep(0.3)
        return {"why": "the layer stack stopped"}
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": slow, "iP1": _ok(), "iA": _ok(), "iB": _ok()},
                                       time_budget_s=100.0)
    out = IR.run(tmp_path, spec, timeout=0.2, bashrc="")
    assert started == ["iP"]
    said = {r["route"]: r for r in out["bodyfit"]["routes"]}
    assert said["iB"]["rule"] == LC.RULE_SLICES and "time ran out" in said["iB"]["why"]


def test_an_external_slow_first_route_leaves_route_p_its_slice(tmp_path, monkeypatch):
    from tests.unit.engines.test_bodyfit_plan import _runner_case, _sound

    def slow_a():
        time.sleep(0.5)
        return {"why": "gmsh stopped"}
    # a 1-second job: route A comes back with nothing past the first share; P is tried in its own slice and delivers
    R, started = _runner_case(tmp_path, monkeypatch, {"A": slow_a, "P": _sound(0, 99.0), "P1": _sound(0, 99.0),
                                                      "B": _sound(0, 99.0)}, time_budget_s=1.0)
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": True, "why": None, "seconds": 0.0})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert started[:2] == ["A", "P"] and out["rc"] == 0
    assert out["bodyfit"]["clock"]["ladder"]["rule"] == LC.RULE_SLICES
