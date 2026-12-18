# Responsibility: Verify the study engine with a fake runner and an in-memory ledger: the budget is never passed, a failed
#   worker is recorded and its round goes on, Stop ends the study once running builds finish or are cancelled, two
#   studies share the pool fairly, study_round_done runs exactly once per round, the cell ceiling holds, the estimate
#   is facts only, and the pushes arrive in time order.
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("meshpipeline.contracts.workspace")

from meshpipeline.application import study_service as SS  # noqa: E402
from meshpipeline.application import study_workers as SW  # noqa: E402

SID = "11111111-1111-4111-8111-111111111111"
SID2 = "22222222-2222-4222-8222-222222222222"


class FakeLedger:
    """An in-memory build ledger with the seam's calls."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, int], dict[str, Any]] = {}

    def reserve_build(self, session_id, *, parent, study_id, round, started_by, worker_mode, engine):
        n = 1 + max([k[1] for k in self.rows if k[0] == session_id] or [0])
        self.rows[(session_id, n)] = {"number": n, "id": f"b_{n}", "job_id": "", "parent": parent,
                                      "study_id": study_id, "round": round, "status": "building",
                                      "status_words": "Building", "engine": engine or "", "started_by": started_by,
                                      "worker_mode": worker_mode, "facts": {}, "summary": ""}
        return n

    def finish_build(self, session_id, number, **fields):
        self.rows[(session_id, int(number))].update(fields)

    def get_build(self, session_id, number):
        return self.rows.get((session_id, int(number)))

    def list_builds(self, session_id, *, study_id=None):
        return [r for (s, _n), r in sorted(self.rows.items()) if s == session_id
                and (study_id is None or r["study_id"] == study_id)]


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 17, 14, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.t += timedelta(seconds=1)
        return self.t


@pytest.fixture
def eng():
    """The engine on fakes. `started` lists the workers handed to the queue; `run(b)` runs one with the fake runner."""
    SS.reset()
    ledger, pushes, hooks, started = FakeLedger(), [], [], []
    outcomes: dict[int, Any] = {}

    def runner(*, study, build, round_n, brief, doing):
        doing("Building the mesh", step=2, of=4)
        got = outcomes.get(build, {"status": "passed", "facts": {"cells": 1000 * build, "worst_shape": 0.2}})
        if isinstance(got, Exception):
            raise got
        if callable(got):
            return got()
        return dict(got)
    store = SS.use_memory()
    SS.configure(ledger=ledger, pusher=lambda sid, status, body: pushes.append((sid, status, body)),
                 hooks=lambda name, *a: hooks.append((name, *a)),
                 starter=lambda study_id, build: started.append((study_id, build)),
                 owner=lambda sid: ("u1", None), history=lambda engine, purpose: None, pool=16, clock=Clock())
    old = SW.use_runner(runner)

    class E:
        pass
    e = E()
    e.ledger, e.pushes, e.hooks, e.started, e.outcomes, e.store = ledger, pushes, hooks, started, outcomes, store

    def run(build: int, study_id: str | None = None) -> dict:
        sid = study_id or next(s for s, b in started if b == build)
        return SW.run_worker(sid, build)
    e.run = run
    yield e
    SW.use_runner(old)
    SS.reset()


def _study(budget: int = 8, sid: str = SID, **kw: Any):
    return SS.create_study(sid, kind="study", name="Best shape under 20 M",
                           aim={"field": "worst_shape", "better": "high", "tolerance": 0.01},
                           limits=[{"field": "cells", "op": "<=", "value": 20_000_000}],
                           vary=[{"field": "base_size_mm", "from": 2, "to": 8}], worker_mode="fix",
                           plan="A map of 8.", budget_builds=budget, card_numbers=["cells", "worst_shape"], **kw)


def _briefs(n: int, **kw: Any) -> list[dict]:
    return [{"commands": [{"op": "size", "where": "all", "size_mm": 2 + i}], "mode": "fix", "report": ["cells"],
             "parent": None, "rework_of": None, "note": "", **kw} for i in range(n)]


# ------------------------------------------------------------------------------------------------------------ budget
def test_a_new_study_waits_for_proceed_and_starts_running_with_its_first_round(eng):
    st = _study()
    assert st.status == "waiting_proceed" and st.budget.builds == 8 and st.budget.used == 0
    assert eng.started == []
    rnd = SS.start_round(st.id, why="A map of 4.", briefs=_briefs(4))
    assert rnd.n == 1 and [w.state for w in rnd.workers] == ["waiting"] * 4
    got = SS.get_study(st.id)
    assert got.status == "running" and got.budget.used == 4 and got.started_at
    assert len(eng.started) == 4


def test_the_budget_is_never_passed(eng):
    st = _study(budget=5)
    SS.start_round(st.id, why="map", briefs=_briefs(4))
    r2 = SS.start_round(st.id, why="near the best", briefs=_briefs(3))
    assert len(r2.workers) == 1                      # only the one build the budget had left
    with pytest.raises(SS.StudyError, match="budget of 5 builds is used"):
        SS.start_round(st.id, why="more", briefs=_briefs(2))
    assert len(eng.ledger.rows) == 5
    assert SS.get_study(st.id).budget.used == 5


def test_rounds_record_study_round_and_mode_on_every_build(eng):
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(2) + _briefs(1, mode="as_set"))
    rows = eng.ledger.list_builds(SID, study_id=st.id)
    assert [(r["study_id"], r["round"], r["worker_mode"], r["started_by"]) for r in rows] == [
        (st.id, 1, "fix", "opus"), (st.id, 1, "fix", "opus"), (st.id, 1, "as_set", "opus")]


# ------------------------------------------------------------------------------------------------------------ failures
def test_a_failed_worker_is_recorded_and_the_round_goes_on(eng):
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(3))
    eng.outcomes[2] = RuntimeError("gmsh died")
    for b in (1, 2, 3):
        eng.run(b)
    got = SS.get_study(st.id)
    states = {w.build: (w.state, w.status) for w in got.rounds[0].workers}
    assert states == {1: ("done", "passed"), 2: ("failed", "not_delivered"), 3: ("done", "passed")}
    bad = eng.ledger.get_build(SID, 2)
    assert bad["status"] == "not_delivered"
    assert bad["summary"].startswith("Not delivered: Its engineer stopped on an error (RuntimeError).")
    assert "Traceback" not in bad["summary"]
    assert eng.hooks.count(("study_round_done", st.id, 1)) == 1
    assert got.status == "running"


def test_a_worker_that_cannot_be_started_is_not_delivered_and_the_round_still_ends(eng):
    def refuse(study_id, build):
        raise ConnectionError("broker down")
    SS.configure(starter=refuse)
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(2))
    got = SS.get_study(st.id)
    assert {w.state for w in got.rounds[0].workers} == {"failed"}
    assert all("could not be started" in w.doing for w in got.rounds[0].workers)
    assert {r["status"] for r in eng.ledger.rows.values()} == {"not_delivered"}
    assert eng.hooks.count(("study_round_done", st.id, 1)) == 1


def test_study_round_done_runs_exactly_once_per_round(eng):
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(2))
    eng.run(1)
    assert ("study_round_done", st.id, 1) not in eng.hooks
    eng.run(2)
    SS.worker_finished(st.id, 2, ok=True, status="passed")      # a late second report changes nothing
    SW.run_worker(st.id, 2)
    SS.start_round(st.id, why="near #1", briefs=_briefs(1))
    eng.run(3)
    assert [h for h in eng.hooks if h[0] == "study_round_done"] == [("study_round_done", st.id, 1),
                                                                    ("study_round_done", st.id, 2)]


def test_the_numbers_are_the_card_numbers_measured(eng):
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(1))
    eng.outcomes[1] = {"status": "passed", "facts": {"cells": 3_400_000, "worst_shape": 0.23, "nodes": 9}}
    eng.run(1)
    w = SS.get_study(st.id).rounds[0].workers[0]
    assert w.numbers == {"cells": 3_400_000, "worst_shape": 0.23}
    assert w.step == 4 and w.of == 4


# ------------------------------------------------------------------------------------------------------------ stop
def test_stop_ends_the_study_once_running_builds_finish_or_are_cancelled(eng):
    SS.configure(pool=2)
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(4))
    assert [b for _s, b in eng.started] == [1, 2]
    # build 1 is working when Stop comes; build 2 was sent but has not begun
    assert SS.worker_started(st.id, 1)
    SS.stop_study(st.id)
    got = SS.get_study(st.id)
    assert got.status == "stopped" and got.ended_at
    by = {w.build: (w.state, w.status) for w in got.rounds[0].workers}
    assert by[3] == ("done", "stopped") and by[4] == ("done", "stopped")
    assert eng.ledger.get_build(SID, 3)["status"] == "stopped"
    assert ("study_ended", st.id) not in eng.hooks                # two builds are still out
    assert SS.stopping(st.id)                                     # the working one ends at its next Opus call
    assert SW.run_worker(st.id, 2) == {"status": "stopped"}       # the sent one never builds
    assert ("study_ended", st.id) not in eng.hooks
    eng.outcomes[1] = {"status": "stopped", "reason": "Stopped by the user."}
    SS.worker_finished(st.id, 1, ok=True, status="stopped")
    assert eng.hooks.count(("study_ended", st.id)) == 1
    assert eng.hooks.count(("study_round_done", st.id, 1)) == 1
    assert len(eng.started) == 2                                  # nothing new started after Stop
    SS.stop_study(st.id)                                          # a second Stop is harmless
    assert eng.hooks.count(("study_ended", st.id)) == 1


def test_stop_with_nothing_out_ends_at_once(eng):
    st = _study()
    SS.stop_study(st.id)
    assert SS.get_study(st.id).status == "stopped"
    assert eng.hooks == [("study_ended", st.id)]
    with pytest.raises(SS.StudyError, match="has ended"):
        SS.start_round(st.id, why="x", briefs=_briefs(1))


def test_end_study_keeps_the_best_and_runs_study_ended_once(eng):
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(2))
    eng.run(1)
    eng.run(2)
    got = SS.end_study(st.id, best={"build": 2, "value": 0.2, "why": "Highest worst shape that passes."})
    assert got.status == "ended" and got.best.build == 2
    assert eng.hooks.count(("study_ended", st.id)) == 1


# ------------------------------------------------------------------------------------------------------------ the pool
def test_two_studies_share_the_pool_fairly(eng):
    SS.configure(pool=4)
    a = _study(budget=12)
    SS.start_round(a.id, why="map", briefs=_briefs(6))
    b = _study(budget=12, sid=SID2)
    SS.start_round(b.id, why="map", briefs=_briefs(6))
    first = list(eng.started)
    assert [s for s, _ in first] == [a.id] * 4                    # the pool was free when A started
    for s, n in first[:2]:
        eng.run(n, s)
    nxt = eng.started[4:]
    assert [s for s, _ in nxt] == [b.id, b.id]                    # the places that free up go to B
    out = {a.id: 0, b.id: 0}
    for s, n in eng.started:
        st = SS.get_study(s)
        w = next(w for r in st.rounds for w in r.workers if w.build == n)
        out[s] += w.state in ("waiting", "working")
    assert out == {a.id: 2, b.id: 2}


def test_the_fair_share_is_pure_and_never_passes_the_pool():
    act = [{"id": "A", "status": "running", "started_at": "1"}, {"id": "B", "status": "running", "started_at": "2"},
           {"id": "C", "status": "stopped", "started_at": "0"}]

    def w(b, **k):
        return {"build": b, "state": "waiting", "dispatched": False, **k}
    rounds = [{"study_id": "A", "n": 1, "workers": [w(1, dispatched=True, state="working"), w(2), w(3)]},
              {"study_id": "B", "n": 1, "workers": [w(4), w(5)]},
              {"study_id": "C", "n": 1, "workers": [w(6, dispatched=True, state="working"), w(7)]}]
    got = SS.pick(act, rounds, pool=4)
    assert got == [("B", 1, 4), ("A", 1, 2)]   # 2 out (A's and the stopped C's), 2 free: B first (0 out), then the
    #                                            tie at 1 each goes to A, started first
    got = SS.pick(act, rounds, pool=5)
    assert got == [("B", 1, 4), ("A", 1, 2), ("B", 1, 5)]
    assert SS.pick(act, rounds, pool=2) == []


# ------------------------------------------------------------------------------------------------------------ caps
def test_a_count_past_the_ceiling_is_held_and_a_mesh_past_it_is_delivered_with_a_note(eng):
    st = _study()
    SS.start_round(st.id, why="map", briefs=[{"commands": [{"op": "count_target", "elements": 50_000_000}],
                                              "mode": "free", "report": [], "parent": None, "rework_of": None,
                                              "note": ""}])
    brief = SS.worker_brief(st.id, 1)["brief"]
    assert brief["commands"][0]["elements"] == 20_000_000 and brief["held"]
    eng.outcomes[1] = {"status": "passed", "facts": {"cells": 25_000_000}}
    eng.run(1)
    row = eng.ledger.get_build(SID, 1)
    assert row["status"] == "notes" and "25,000,000 cells" in row["summary"]
    assert "Not delivered" not in row["summary"] and "type a count" in row["summary"]


def test_a_count_the_user_typed_lifts_the_ceiling(eng):
    st = _study(user_cells=30_000_000)
    SS.start_round(st.id, why="map", briefs=_briefs(1))
    eng.outcomes[1] = {"status": "passed", "facts": {"cells": 25_000_000}}
    eng.run(1)
    assert eng.ledger.get_build(SID, 1)["status"] == "passed"


# ------------------------------------------------------------------------------------------------------------ estimate
def test_the_estimate_is_facts_from_the_engine_history(eng):
    SS.configure(history=lambda engine, purpose: {"n": 12, "typical_s": 300, "p10_s": 200, "p90_s": 600}, pool=8)
    got = SS.estimate(SID, builds=24, engine="gmsh")
    assert got["at_once"] == 8 and got["rounds"] == 3
    assert got["seconds"] == round(3 * (600 + SW.cfg.WORKER_TALK_S) + 3 * SW.cfg.LEAD_TURN_S)
    assert "12 past builds" in got["basis"]


def test_with_no_timing_the_estimate_gives_no_time(eng):
    got = SS.estimate(SID, builds=6, engine="gmsh")
    assert "seconds" not in got and got["at_once"] == 6 and "no time can be given" in got["basis"]
    assert _study().estimate is None


def test_the_part_s_own_builds_time_the_estimate_when_the_engine_has_none(eng):
    eng.ledger.rows[(SID, 1)] = {"number": 1, "engine": "gmsh", "seconds": 120, "study_id": None}
    got = SS.estimate(SID, builds=2, engine=None)
    assert got["per_build_s"] == 120 and got["seconds"] > 120


# ------------------------------------------------------------------------------------------------------------ pushes
def test_pushes_arrive_in_time_order(eng):
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(2))
    eng.run(1)
    eng.run(2)
    studies = [b["study"]["status"] for _s, k, b in eng.pushes if k == "study"]
    assert studies[0] == "waiting_proceed" and "running" in studies
    for build in (1, 2):
        seq = [b["worker"]["state"] for _s, k, b in eng.pushes if k == "worker" and b["worker"]["build"] == build]
        firsts = [s for i, s in enumerate(seq) if i == 0 or seq[i - 1] != s]
        assert firsts == ["waiting", "working", "done"]
        sinces = [b["worker"]["since"] for _s, k, b in eng.pushes if k == "worker" and b["worker"]["build"] == build]
        assert sinces == sorted(sinces)
    assert all(s == SID for s, _k, _b in eng.pushes)
    assert all(set(b) == {"study_id", "worker"} for _s, k, b in eng.pushes if k == "worker")


def test_a_study_dumps_as_the_contract_with_from(eng):
    st = _study()
    d = SS.dump(SS.get_study(st.id))
    assert d["vary"] == [{"field": "base_size_mm", "from": 2, "to": 8}]
    assert set(d) == {"id", "kind", "name", "status", "aim", "limits", "vary", "worker_mode", "plan", "budget",
                      "estimate", "card_numbers", "best", "rounds", "started_at", "ended_at"}
    assert SS.list_studies(SID2) == []


def test_a_silent_worker_is_taken_as_stalled_and_its_round_ends(eng):
    clock = Clock()
    SS.configure(clock=clock)
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(1))
    SS.worker_started(st.id, 1)
    clock.t += timedelta(seconds=SW.cfg.WORKER_SILENT_S + 60)
    got = SS.get_study(st.id)
    w = got.rounds[0].workers[0]
    assert w.state == "failed" and "stalled" in w.doing
    assert eng.ledger.get_build(SID, 1)["status"] == "not_delivered"
    assert eng.hooks.count(("study_round_done", st.id, 1)) == 1


def test_round_results_are_the_round_s_builds_from_the_ledger(eng):
    st = _study()
    SS.start_round(st.id, why="map", briefs=_briefs(2))
    eng.run(2)
    eng.run(1)
    got = SS.round_results(st.id, 1)
    assert [b["number"] for b in got] == [1, 2] and got[0]["status"] == "passed"
    assert got[0]["summary"] == "Passed at 1000 cells; worst shape 0.20."
    with pytest.raises(SS.StudyNotFound):
        SS.round_results(st.id, 9)
    with pytest.raises(SS.StudyNotFound):
        SS.get_study("st_nope")
