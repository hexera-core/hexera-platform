"""TIME-tmp1: one clock for a whole flow run - its bound from the plan, each attempt's share, the cut-over, the line
said before the mesher starts. The hull of 4 Dec: the hex core spent 4,830 s (35% of the machine's 13,800 s wall)
before it stepped aside, and the run took 61 minutes."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from meshpipeline.contracts import run_clock as RC


@pytest.fixture
def job(tmp_path, monkeypatch):
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.engines.live_estimate import planned_live_count
    monkeypatch.setattr(rtcfg, "WORKSPACE_BASE", tmp_path)
    RC.set_planned_reader(planned_live_count)

    def attempt(n: int, gen: int = 0, name: str = "job-1"):
        ws = tmp_path / name / f"generation_{gen}" / f"attempt_{n}"
        ws.mkdir(parents=True)
        return ws
    return attempt


def test_the_bound_comes_from_the_plan_under_a_stated_ceiling():
    top = RC.ceiling_s()
    assert RC.bound_s(None) == top                                    # no plan yet: the ceiling
    assert RC.bound_s(100_000) == RC.RUN_FLOOR_S                      # a small plan: the floor
    assert RC.bound_s(50_000_000) == top                              # never past the ceiling
    mid = 1_800_000
    assert RC.bound_s(mid) == int(RC.RUN_FACTOR * RC.planned_seconds(mid))
    fast = {"where": "gce", "machine": "c2d-standard-32", "why": "speed"}
    assert RC.planned_seconds(mid, fast) < RC.planned_seconds(mid)    # the machine counts


def test_the_ceiling_is_a_setting(monkeypatch):
    import meshpipeline.settings.policy as polcfg
    monkeypatch.setattr(polcfg, "CFD_RUN_TIME_CEILING_S", 1500)
    assert RC.bound_s(50_000_000) == 1500 and RC.bound_s(None) == 1500
    monkeypatch.setattr(polcfg, "CFD_RUN_TIME_CEILING_S", 900)
    assert RC.bound_s(100_000) == 900                                 # the ceiling wins over the floor


def test_each_attempt_gets_a_share_and_the_last_keeps_what_is_left():
    assert RC.share_s(3600, first=True) == pytest.approx(RC.FIRST_SHARE * 3600)  # the first engine: 40%
    assert RC.share_s(3000) == pytest.approx(0.75 * 3000)             # the engine moved to: most of the rest
    assert RC.share_s(2000) == 2000                                   # 500 would be left: too little for another
    assert RC.share_s(0) == 0


def test_the_hex_core_can_never_spend_4830_s_before_it_steps_aside(job):
    from meshpipeline.contracts.native_time import CLOUD_RUN_WALL_S, held_short_of_the_wall, wall_for
    from meshpipeline.pipeline.engine_fallback import remaining_seconds
    ws = job(1)
    RC.open_attempt(ws, engine="bodyfit")
    RC.plan(ws, cells=4_000_000)
    cap = wall_for(ws)
    assert cap <= RC.ceiling_s() * RC.FIRST_SHARE + 1 < CLOUD_RUN_WALL_S
    assert held_short_of_the_wall(ws)                                 # stopped there, never re-run on a VM
    # the hex core's deadline is its share's end (TIME-tmp1 amended: told before it plans)
    left = remaining_seconds({"job_id": "job-1"}, now=time.time())
    assert left <= RC.ceiling_s() * RC.FIRST_SHARE + 1
    assert left < 4830 and cap < 4830


def test_a_run_past_its_share_is_cut_over_while_the_next_engine_has_time(job):
    from meshpipeline.pipeline.engine_fallback import run_clock_spent
    t0 = time.time()
    ws1 = job(1)
    RC.open_attempt(ws1, engine="bodyfit", now=t0 - 1700)            # started 1,700 s ago
    RC.plan(ws1, cells=4_000_000)
    assert RC.past_share(ws1)                                         # its 1,600 s share of the ladder is over
    assert not run_clock_spent({"job_id": "job-1"})                   # 2,300 s of the ladder left: the next starts
    ws2 = job(2)
    RC.open_attempt(ws2, engine="snappy")
    assert RC.share_by(ws2) - t0 == pytest.approx(RC.share_s(2300), abs=2)          # most of what is left
    assert "share of this run's time" in RC.share_words(ws1)
    # ...and with less than one engine's least time left, nothing else starts
    rec = json.loads((RC.job_root(ws2) / RC.CLOCK_FILE).read_text())
    rec["start"] = t0 - rec["bound_s"] + RC.NEXT_RUNG_MIN_S - 30
    (RC.job_root(ws2) / RC.CLOCK_FILE).write_text(json.dumps(rec))
    assert run_clock_spent({"job_id": "job-1"})
    assert not run_clock_spent({"job_id": "job-1", "user_dispute": "finer"})   # a dispute is a run of its own


def test_the_first_plan_sets_the_bound_once(job):
    ws = job(1)
    RC.open_attempt(ws, engine="cfmesh")
    first = RC.plan(ws, cells=600_000)["bound_s"]
    assert first == max(RC.RUN_FLOOR_S, int(RC.RUN_FACTOR * RC.planned_seconds(600_000)))
    ws2 = job(2)
    RC.open_attempt(ws2, engine="snappy")
    assert RC.plan(ws2, cells=9_000_000)["bound_s"] == first          # a later plan never stretches the run


def test_the_user_hears_the_bound_once_before_the_mesher_starts(job):
    said = []

    class Pub:
        async def anote(self, text, tone="info", op_id=""):
            said.append(text)
    ws = job(1)
    RC.open_attempt(ws, engine="bodyfit")
    RC.plan(ws, cells=1_200_000)
    assert asyncio.run(RC.asay_plan(Pub(), ws)) is True
    assert asyncio.run(RC.asay_plan(Pub(), ws)) is False
    n = RC.minutes(RC.clock(RC.job_root(ws))["bound_s"])
    assert said == [f"This run takes up to about {n} min. Each engine it tries gets a share of that time and plans "
                    "its mesh to fit it. A last try always runs, even if that takes longer."]


def test_no_clock_outside_a_flow_run(job):
    from meshpipeline.contracts.native_time import wall_for
    ws = job(1)
    assert RC.share_cap(ws) is None and RC.within_share(ws, 999) == 999
    assert wall_for(ws) > 3600


def test_an_attempt_guard_is_its_share_and_a_little_more(job):
    ws = job(1)
    RC.open_attempt(ws, engine="snappy")
    RC.plan(ws, cells=4_000_000)
    g, cut = RC.attempt_guard(ws, 7200)
    assert cut and g <= RC.ceiling_s() * RC.FIRST_SHARE + RC.ATTEMPT_GRACE_S + 1
    assert RC.attempt_guard(ws, 600) == (600, False)


def test_a_run_its_share_stopped_steps_aside_with_its_reason(job):
    from meshpipeline.agents.builder.tools import meshing as M
    ws = job(1)
    RC.open_attempt(ws, engine="snappy", now=time.time() - 4000)
    RC.plan(ws, cells=4_000_000)
    out = M._past_its_share(ws, {"timed_out": True, "log_tail": ""})
    assert out is not None and out["run_clock_share"] and "next engine" in out["guidance"]
    ws2 = job(1, name="job-2")
    RC.open_attempt(ws2, engine="snappy")
    assert M._past_its_share(ws2, {"timed_out": True}) is None        # not the share: the guard trip as before


def test_a_snapped_pass_its_share_stopped_hands_over_and_says_so(job):
    """fb5 lab, 4 Dec: the hull's snapped cube mesh was stopped at its share and recorded as a guard trip - "this
    attempt is run again as it was" - into a spent clock; the run ended with no mesh."""
    from meshpipeline.contracts.work_limits import guard_for
    from meshpipeline.engines.determinism import guard_trips
    from meshpipeline.engines.preflight import read_refusal
    from meshpipeline.engines.snappy import drivers as D
    from meshpipeline.pipeline.executor import refusal_stands_over_mesh
    ws = job(1)
    RC.open_attempt(ws, engine="snappy", now=time.time() - 4000)
    RC.plan(ws, cells=4_000_000)
    D._trip_pass(ws, guard_for("snappy", cells=4_000_000), 1)
    assert guard_trips(ws) == []                                      # no replay
    r = read_refusal(ws)
    assert r is not None and r.facts["stepped_aside"] and refusal_stands_over_mesh(r)
    words = D._shortfall("x", "", timed_out=True, minutes=17, repeat=False, by_clock=D._by_clock(ws))
    assert "share of this run's time" in words and "run again" not in words


def test_the_rate_is_the_one_the_cell_need_says():
    from meshpipeline.engines.cell_need import ROUGH_CELLS_PER_S
    assert RC.ROUGH_CELLS_PER_S == ROUGH_CELLS_PER_S
