"""CRS v5 HARD PHASE LIMITS (2026-11-30): every phase ends by its deadline, in-flight checks included, and the
delivery always keeps its reserve of the file wall.

Measured on #575's paired runs: the fallback's wall only stopped it STARTING work, so its last checks ran 50-400 s past
its window (4ef8e443ffa2: 582 s on a 532 s window, the delivery panel had 48.7 s and refused to start; fa37bbd5673b:
1,213 s on 820 s). The class loop's round-end full checks had no deadline either (Greptile P1 on #575).

The kernel calls here are the worker pool's test-only functions (HEXERA_TEST_KERNEL_FNS=1): a real process that never
answers stands in for a slow mesher or layer-1 check."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from tests.unit.cad.repair_v4.test_b24_seq_arm import _Judge, _local, _patched, _site
from tests.unit.cad.repair_v5.test_loop import _WSI, _pair_facts, _recording  # noqa: F401  (autouse fixture)

from meshpipeline.cad.repair_v4 import limits
from meshpipeline.cad.repair_v4.verdict import wall
from meshpipeline.cad.repair_v4.worker_pool import WorkerPool
from meshpipeline.cad.repair_v5 import loop
from meshpipeline.cad.repair_v5.tournament import Guarded

#: a fake slow check asks for far more than any phase has: only the phase can stop it in time
SLOW_TIMEOUT_S = 600.0
#: how late past its deadline a cut call may come back (the kill, the reap, a loaded CI host)
SLACK_S = 3.0


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> Iterator[WorkerPool]:
    monkeypatch.setenv("HEXERA_TEST_KERNEL_FNS", "1")
    p = WorkerPool(1)
    try:
        yield p
    finally:
        p.close()


@pytest.fixture(autouse=True)
def _no_wall_leaks() -> Iterator[None]:
    # both ways: a file deadline another test left in this process (already past) would stop the loop on "the
    # file's wall" before the round-end check these tests are about
    wall.set_file_deadline(None)
    yield
    wall.set_file_deadline(None)


def test_a_slow_check_in_flight_is_cut_at_its_phase_deadline_and_the_pool_recovers(pool: WorkerPool) -> None:
    t0 = time.monotonic()
    with wall.phase(t0 + 1.0):
        got = pool.call("sleep_forever", {}, timeout_s=SLOW_TIMEOUT_S)
    took = time.monotonic() - t0
    assert got.status == "timeout" and not got.ok
    assert "phase's deadline" in (got.error or "")
    assert took < 1.0 + SLACK_S                 # not the 600 s the call asked for
    assert wall.phase_deadline() is None        # leaving the phase restores "no phase"
    assert pool.call("echo", {}, timeout_s=20).ok   # the killed worker was replaced


def test_no_check_is_started_after_its_phase_ended(pool: WorkerPool) -> None:
    before = pool.call("echo", {}, timeout_s=20)
    with wall.phase(time.monotonic() - 1.0):
        got = pool.call("echo", {}, timeout_s=20)
    assert got.status == "timeout" and "not started" in (got.error or "")
    after = pool.call("echo", {}, timeout_s=20)
    assert before.value and after.value and after.value["pid"] == before.value["pid"]   # no worker was killed


def test_a_panel_inside_a_phase_clips_its_members_to_the_phase_not_the_file_wall() -> None:
    now = time.monotonic()
    wall.set_file_deadline(now + 10_000.0)
    with wall.phase(now + 100.0):
        timeout, clipped = wall.clip_member_timeout(4, 300.0, threads=4)
        assert clipped and timeout <= (100.0 - wall.PANEL_OVERHEAD_S) / 3
    with wall.phase(now + 50.0), pytest.raises(wall.TooLateToStart, match="this phase's wall"):
        wall.clip_member_timeout(4, 300.0, threads=4)
    assert wall.clip_member_timeout(4, 300.0, threads=4) == (300.0, False)   # outside the phase: the file wall


def test_phases_nest_to_the_earlier_end_and_restore_the_outer_one() -> None:
    now = time.monotonic()
    with wall.phase(now + 100.0):
        with wall.phase(now + 500.0):
            assert wall.phase_deadline() == now + 100.0   # an inner phase never extends the outer one
        with wall.phase(now + 20.0):
            assert wall.phase_deadline() == now + 20.0
        assert wall.phase_deadline() == now + 100.0
    assert wall.phase_deadline() is None and wall.remaining_s() is None


def test_the_delivery_reserve_is_data_in_limits_with_a_floor() -> None:
    assert loop.deliver_reserve_s is limits.deliver_reserve_s
    assert limits.deliver_reserve_s(None) == limits.DELIVER_RESERVE_MIN_S        # untimed input: the floor
    assert limits.deliver_reserve_s(10.0) == limits.DELIVER_RESERVE_MIN_S        # a cached input panel under-reads
    assert limits.DELIVER_RESERVE_MIN_S == 600.0                                   # 3x by owner rule 2026-12-02
    assert limits.deliver_reserve_s(800.0) == limits.DELIVER_RESERVE_FACTOR * 800.0
    assert limits.deliver_reserve_s(None, 2.0) == 2.0 * limits.DELIVER_RESERVE_MIN_S   # large parts keep more


def _site_of() -> Any:
    return _site("S@F1", kind="self_overlap", entities=["F1"],
                 failures=[{"mesher": "gmsh_default", "error_kind": "overlapping_facets"}],
                 graph={"mesher_faces": ["F1"]})


def _run(pool: WorkerPool, judge: Any, *, wall_s: float, fallback: Any = None, reserve_s: float | None = None,
         **kw: Any) -> Any:
    start = _WSI(0)
    site = _site_of()
    # the loop itself gets no kernel pool (its fakes need none, so a loaded CI host cannot slow it); only the slow
    # checks under test use the real one
    del pool
    return loop.repair_v5(None, start, "o.step", judge=judge, sites_of=lambda pool, ws, v: [site], h_mm=2.0,
                          start_verdict=judge.full(None, start, "o.step"), wall_s=wall_s, fallback=fallback,
                          run_stage=lambda *a, **k: None, verify=lambda *a, **k: _local(),
                          guard=lambda *a: Guarded(None, 0.0), conformal=False, reserve_s=reserve_s, **kw)


def test_the_fallback_is_cut_at_its_window_so_the_delivery_keeps_its_reserve(
        pool: WorkerPool, monkeypatch: pytest.MonkeyPatch) -> None:
    """4ef8e443ffa2's shape, in seconds: a fallback whose last check runs on past its window. The window ends where
    the delivery's reserve begins, and the check in flight is cut there, so the delivery starts with its reserve."""
    monkeypatch.setattr(loop, "MIN_FALLBACK_S", 0.5)
    reserve = 4.0
    wall.set_file_deadline(time.monotonic() + reserve + 5.0)    # the fallback's window: what the reserve leaves
    seen: dict[str, Any] = {}

    class _NotClean:
        changed, clean, reason = False, False, "wall"

        def __init__(self, ws: Any, v: Any) -> None:
            self.best, self.best_verdict = ws, v

    def fallback(best: Any, verdict: Any, left: float) -> Any:
        seen["left"] = left
        t = time.monotonic()
        seen["call"] = pool.call("sleep_forever", {}, timeout_s=SLOW_TIMEOUT_S)    # the in-flight check
        seen["took"] = time.monotonic() - t
        return _NotClean(best, verdict)

    with _patched(_recording(1, [])):
        out = _run(pool, _Judge(), wall_s=1000.0, fallback=fallback, reserve_s=reserve)
    left = wall.file_remaining_s()
    assert out.fallback is not None and seen["call"].status == "timeout"
    assert "phase's deadline" in (seen["call"].error or "")
    assert seen["took"] <= seen["left"] + SLACK_S
    assert left is not None and left >= reserve - SLACK_S       # the delivery starts with its reserve


def test_the_class_loops_round_end_full_check_is_cut_at_the_loops_deadline(
        pool: WorkerPool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Greptile P1 on #575: the round-end full check ran with no deadline. It now ends with the class loop (its wall
    plus the full checks' share), whatever timeout the check asked for."""
    calls: list[Any] = []

    class _SlowJudge(_Judge):
        def full(self, pool_: Any, ws: Any, original: str) -> Any:
            if self.full_calls:                       # the round-end check (the first call is the start verdict)
                calls.append(pool.call("sleep_forever", {}, timeout_s=SLOW_TIMEOUT_S))
            return super().full(pool_, ws, original)

    # a real-size wall (every tournament slice has room to start its entrants), and the loop's phase made SHORT in
    # real time: the phase end is where `repair_v5` turns the loop's deadline (its own clock) into monotonic time
    phase_s = 2.0
    real = loop._monotonic_at
    monkeypatch.setattr(loop, "_monotonic_at", lambda at, clock: min(real(at, clock), time.monotonic() + phase_s))
    t0 = time.monotonic()
    with _patched(_recording(1, [])):
        out = _run(pool, _SlowJudge(), wall_s=1000.0)
    took = time.monotonic() - t0
    assert calls, f"the round-end check was never reached: {out.lines()}"
    assert calls[0].status == "timeout" and "phase's deadline" in (calls[0].error or "")
    assert took <= phase_s + SLACK_S               # not the 600 s the check asked for
    assert out.seq.rounds and out.seq.rounds[0].kept >= 1


# --- review (Greptile on #580): what else could run past a phase's end ------------------------------------------


def test_a_call_queued_behind_busy_workers_waits_no_longer_than_its_phase(pool: WorkerPool) -> None:
    import threading

    busy = threading.Thread(target=pool.call, args=("sleep_forever", {}), kwargs={"timeout_s": 3.0}, daemon=True)
    busy.start()
    time.sleep(0.3)                                  # the only worker is taken
    t0 = time.monotonic()
    with wall.phase(t0 + 0.5):
        got = pool.call("echo", {}, timeout_s=20)
    assert got.status == "timeout" and "no worker came free" in (got.error or "")
    assert time.monotonic() - t0 < 0.5 + SLACK_S
    busy.join(10)


def test_a_checker_call_cut_at_its_phase_end_is_the_wall_not_a_dead_checker() -> None:
    from meshpipeline.cad.repair_v4.verdict import assemble
    from meshpipeline.cad.repair_v4.verdict.valid import CheckerUnavailable

    def dead() -> Any:
        raise CheckerUnavailable("check_valid: timeout: check_valid cut at its phase's deadline; worker killed")

    with wall.phase(time.monotonic() - 0.1), pytest.raises(assemble.PanelWallExhausted, match="phase's deadline"):
        assemble._phase_cut(dead)
    with pytest.raises(CheckerUnavailable) as got:         # outside a phase it is still the checker's failure
        assemble._phase_cut(dead)
    assert not isinstance(got.value, assemble.PanelWallExhausted)


def test_the_judges_step_export_cut_at_its_phase_end_is_the_wall_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """Measured on the first paired run: a round-end check's STEP export (`step_for`, before layer 1) was refused
    at the phase end and the file was excluded. The search's judge converts the whole judgement, export included."""
    from meshpipeline.cad.repair_v4 import search
    from meshpipeline.cad.repair_v4.verdict.assemble import PanelWallExhausted
    from meshpipeline.cad.repair_v4.verdict.valid import CheckerUnavailable

    def refused(*a: Any, **k: Any) -> Any:
        raise CheckerUnavailable("cannot write 'x.brep' as STEP: timeout: write_step_xcaf not started: its phase's "
                                 "deadline has passed")

    monkeypatch.setattr(search, "_judged_state", refused)
    with wall.phase(time.monotonic() - 0.1), pytest.raises(PanelWallExhausted):
        search._judged(search.verdict, None, None, "o.step")


def test_a_round_end_check_cut_by_the_phase_keeps_the_previous_best_state(pool: WorkerPool) -> None:
    from meshpipeline.cad.repair_v4.verdict.assemble import PanelWallExhausted

    class _CutJudge(_Judge):
        def full(self, pool_: Any, ws: Any, original: str) -> Any:
            if self.full_calls:
                raise PanelWallExhausted("cut at its phase's deadline: CheckerUnavailable: check_valid timed out")
            return super().full(pool_, ws, original)

    with _patched(_recording(1, [])):
        out = _run(pool, _CutJudge(), wall_s=1000.0)
    assert out.best.labels["q"] == 0 and out.stopped_on_wall          # nothing raised; the measured start stands


def test_a_fallback_whose_start_check_is_cut_leaves_the_class_state(pool: WorkerPool) -> None:
    from meshpipeline.cad.repair_v4.verdict.assemble import PanelWallExhausted

    def fallback(best: Any, verdict: Any, left: float) -> Any:
        raise PanelWallExhausted("cut at its phase's deadline")

    with _patched(_recording(1, [])):
        out = _run(pool, _Judge(), wall_s=1000.0, fallback=fallback, max_rounds=3)   # unclean after 3 rounds
    assert out.fallback is None and "cut at its phase's end" in out.fallback_why


def test_a_model_call_is_cancelled_at_its_phase_end(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from meshpipeline.cad.repair_v4 import model_route, proposer
    from meshpipeline.contracts import model_inference

    released: list = []

    class _Ledger:
        def admit(self, *a: Any, **k: Any) -> Any:
            return type("A", (), {"ok": True, "reservation": "r1", "reason": None})()

        def release(self, reservation: Any) -> None:
            released.append(reservation)

    async def slow(*a: Any, **k: Any) -> Any:
        await asyncio.sleep(SLOW_TIMEOUT_S)

    monkeypatch.setattr(model_inference, "call_repair_v4_propose", slow)
    monkeypatch.setattr(model_inference, "repair_v4_route_prices", lambda route: (1.0, 1.0, 1.0))
    monkeypatch.setattr(proposer, "estimate_call_usd", lambda *a, **k: (0.01, 10))
    call = model_route.metered_call(_Ledger(), "f", 1.0, kind="v5_describe")
    t0 = time.monotonic()
    with wall.phase(t0 + 0.5), pytest.raises(TimeoutError):
        asyncio.run(call([], [], route="x:y"))
    assert time.monotonic() - t0 < 0.5 + SLACK_S and released == ["r1"]
