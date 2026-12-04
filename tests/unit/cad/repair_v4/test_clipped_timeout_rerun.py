# Responsibility: lane F - a member the CLIPPED clock stopped is re-run once at its full limit (within the file wall,
#                 less the delivery's reserve) before the verdict is decided; an inconclusive round never throws away a
#                 state strictly better on the members that finished.
"""Measured on lane B's run subset-lane_b_cluster-202612040923-d067 (PR #610): a round reached 3 of 4 members passing,
gmsh_alt timed out under a shortened (clipped) per-member limit, the verdict was inconclusive, the state was dropped
and the file delivered 1 of 4 (or ended `checker_failed`)."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from meshpipeline.cad.repair_v4 import seq
from meshpipeline.cad.repair_v4.verdict import assemble, panel, wall
from meshpipeline.cad.repair_v4.verdict.assemble import Verdict, better_on_finished, bound_score


@pytest.fixture(autouse=True)
def _no_deadline():
    wall.set_file_deadline(None)
    yield
    wall.set_file_deadline(None)


def _r(name: str, status: str = "pass", kind: str | None = None) -> Any:
    if status in ("timeout", "crashed") and kind is None:
        kind = "timeout"
    return SimpleNamespace(name=name, status=status, min_sicn=0.3 if status == "pass" else None, error_kind=kind,
                           located=[], message="", cause=None, seconds=1.0, elements=0)


NAMES = ("gmsh_prod", "gmsh_default", "gmsh_alt", "netgen_occ")


def _assemble(monkeypatch, *, first: tuple[str, ...], again: dict[str, str] | None = None,
              file_left: float, phase_left: float | None = None, reserve: float | None = None):
    """One full verdict with a fake runner: the first call returns `first`; a re-run returns `again[name]`."""
    calls: list[dict] = []

    def runner(pool, step, members, *, timeout_s, retries=1, **kw):  # noqa: ANN001, ARG001
        calls.append({"names": [m.name for m in members], "timeout_s": timeout_s, "retries": retries, "kw": kw,
                      "phase_end": wall.phase_deadline()})
        if len(calls) == 1:
            return [_r(m.name, s) for m, s in zip(members, first, strict=True)]
        # as the real members classify it: one timeout with no retry is the pool's, a repeat at 2T is the file's
        status = {m.name: (again or {}).get(m.name, "timeout") for m in members}
        return [_r(m.name, status[m.name], "infrastructure" if status[m.name] == "timeout" and not retries
                   else None) for m in members]

    monkeypatch.setattr(assemble, "check_valid", lambda pool, step, *, original_units: SimpleNamespace(
        ok=True, hard=[], soft=[], unbounded=False))
    monkeypatch.setattr(assemble, "check_faithful_steps", lambda *a, **k: None)
    now = time.monotonic()
    wall.set_file_deadline(now + file_left)
    wall.set_file_reserve(reserve)
    members = [SimpleNamespace(name=n) for n in NAMES]
    if phase_left is None:
        v = assemble.verdict(object(), "s.step", "o.step", members=members, run_panel=runner)
    else:
        with wall.phase(now + phase_left):
            v = assemble.verdict(object(), "s.step", "o.step", members=members, run_panel=runner)
    return v, calls


CLIPPED_3_OF_4 = ("pass", "pass", "timeout", "pass")


def test_a_clipped_timeout_is_re_run_at_the_FULL_limit_and_its_answer_decides(monkeypatch) -> None:
    """The measured case: the round's phase clipped the panel, gmsh_alt timed out, the file wall had room."""
    v, calls = _assemble(monkeypatch, first=CLIPPED_3_OF_4, again={"gmsh_alt": "pass"},
                         file_left=10_000.0, phase_left=200.0)
    assert calls[0]["timeout_s"] < assemble.MEMBER_TIMEOUT_S, "the phase must clip the first panel"
    assert len(calls) == 2 and calls[1]["names"] == ["gmsh_alt"], "only the member the clock stopped is re-run"
    assert calls[1]["timeout_s"] == assemble.MEMBER_TIMEOUT_S, "at the product's own limit"
    assert calls[1]["retries"] == 1, "with room for T then 2T it keeps the product's retry"
    assert calls[1]["phase_end"] is None or calls[1]["phase_end"] > time.monotonic() + 1000, \
        "the re-run runs past the phase it started in"
    assert v.inconclusive is False and v.clean is True
    assert [r.status for r in v.panel] == ["pass"] * 4 and [r.name for r in v.panel] == list(NAMES)


def test_a_re_run_that_FAILS_is_a_conclusive_fail_not_inconclusive(monkeypatch) -> None:
    v, _calls = _assemble(monkeypatch, first=CLIPPED_3_OF_4, again={"gmsh_alt": "fail"},
                          file_left=10_000.0, phase_left=200.0)
    assert v.inconclusive is False and v.clean is False
    assert sum(r.status == "pass" for r in v.panel) == 3


def test_room_for_T_but_not_the_retry_runs_once_without_it(monkeypatch) -> None:
    v, calls = _assemble(monkeypatch, first=CLIPPED_3_OF_4, again={"gmsh_alt": "pass"},
                         file_left=assemble.MEMBER_TIMEOUT_S + 100.0, phase_left=200.0)
    assert len(calls) == 2 and calls[1]["retries"] == 0
    assert v.inconclusive is False


def test_no_room_on_the_file_wall_leaves_it_inconclusive_and_runs_nothing_more(monkeypatch) -> None:
    v, calls = _assemble(monkeypatch, first=CLIPPED_3_OF_4, file_left=400.0)
    assert len(calls) == 1
    assert v.inconclusive is True and v.clean is False


def test_the_delivery_reserve_is_never_spent_on_a_re_run(monkeypatch) -> None:
    """2000 s of file wall, 1500 s of it the delivery's: a 900 s member does not fit the 500 s left."""
    v, calls = _assemble(monkeypatch, first=CLIPPED_3_OF_4, file_left=2000.0, phase_left=200.0, reserve=1500.0)
    assert len(calls) == 1 and v.inconclusive is True


def test_a_re_run_still_timing_out_once_without_a_retry_stays_inconclusive(monkeypatch) -> None:
    """A single timeout at the full limit with no retry is the product's own 'infrastructure' case."""
    v, calls = _assemble(monkeypatch, first=CLIPPED_3_OF_4, again={"gmsh_alt": "timeout"},
                         file_left=assemble.MEMBER_TIMEOUT_S + 100.0, phase_left=200.0)
    assert len(calls) == 2 and calls[1]["retries"] == 0
    assert v.inconclusive is True


def test_a_re_run_that_hangs_at_T_and_again_at_2T_is_the_files_timeout(monkeypatch) -> None:
    """With the product's retry, a member that hangs twice at its full limit is a conclusive vote against the file,
    exactly as in an unclipped panel."""
    v, calls = _assemble(monkeypatch, first=CLIPPED_3_OF_4, again={"gmsh_alt": "timeout"},
                         file_left=10_000.0, phase_left=200.0)
    assert len(calls) == 2 and calls[1]["retries"] == 1
    assert v.inconclusive is False and v.clean is False


def test_an_unclipped_panel_never_re_runs(monkeypatch) -> None:
    v, calls = _assemble(monkeypatch, first=("pass", "pass", "fail", "pass"), file_left=100_000.0)
    assert len(calls) == 1 and calls[0]["timeout_s"] == assemble.MEMBER_TIMEOUT_S
    assert v.inconclusive is False


def test_beyond_phase_lifts_only_its_own_context() -> None:
    wall.set_file_deadline(time.monotonic() + 5000.0)
    wall.set_file_reserve(1000.0)
    end = time.monotonic() + 60.0
    seen: dict[str, Any] = {}
    with wall.phase(end):
        with wall.beyond_phase():
            lifted = wall.phase_deadline()
            t = threading.Thread(target=lambda: seen.setdefault("other", wall.phase_deadline()))
            t.start()
            t.join()
        after = wall.phase_deadline()
    assert lifted is not None and lifted > end + 3000.0       # the file wall less the reserve
    assert seen["other"] == end, "another thread keeps the phase"
    assert after == end


def test_run_panel_takes_a_retry_budget() -> None:
    seen: list[int] = []

    class _M:
        name = "gmsh_alt"

        def run(self, pool, step, *, timeout_s):  # noqa: ANN001, ARG002
            seen.append(panel._budget.get().retries_left)
            return panel.MemberResult(name="gmsh_alt", status="pass", error_kind=None, message="", seconds=0.1)

    panel.run_panel(None, "s.step", [_M()], timeout_s=10.0, retries=0)
    panel.run_panel(None, "s.step", [_M()], timeout_s=10.0)
    assert seen == [0, 1]


# --- bound_score / better_on_finished ----------------------------------------------------------------------------


def _v(statuses: tuple[str, ...], *, ok: bool = True, inconclusive: bool = False) -> Verdict:
    return Verdict(SimpleNamespace(ok=ok, hard=[], soft=[], unbounded=False),
                   [_r(n, s) for n, s in zip(NAMES, statuses, strict=True)], None,
                   False, "full", inconclusive)


START = ("pass", "fail", "fail", "fail")             # 1 of 4, the measured start
ROUND = ("pass", "pass", "timeout", "pass")          # 3 of 4, gmsh_alt stopped by the clipped clock


def test_bound_score_ranks_an_inconclusive_verdict_by_what_it_measured() -> None:
    with pytest.raises(assemble.InconclusiveVerdict):
        assemble.score(_v(ROUND, inconclusive=True))
    assert bound_score(_v(ROUND, inconclusive=True))[:2] == (1, 3)
    assert bound_score(_v(START)) == assemble.score(_v(START))


def test_strictly_better_on_the_members_that_finished() -> None:
    assert better_on_finished(_v(START), _v(ROUND, inconclusive=True))
    # a member that passed before now FAILS: not strictly better, however many others pass
    assert not better_on_finished(_v(("pass", "pass", "pass", "fail")), _v(("fail", "pass", "timeout", "pass"),
                                                                            inconclusive=True))
    # no more passes than before: not strictly better
    assert not better_on_finished(_v(("pass", "pass", "pass", "fail")), _v(ROUND, inconclusive=True))
    # layer 1 regressed
    assert not better_on_finished(_v(START), _v(ROUND, ok=False, inconclusive=True))
    assert not better_on_finished(None, _v(ROUND))


# --- the class loop keeps the state ------------------------------------------------------------------------------


class _WS:
    def __init__(self, q: int = 0, name: str = "w0") -> None:
        self.labels, self.brep_path, self.original, self.history = {"q": q}, f"/fake/{name}.brep", "/fake/o.brep", []

    def fork(self) -> _WS:
        return self


def _seq_run(round_verdict: Verdict) -> Any:
    class _Judge:
        def full(self, pool: Any, ws: Any, original: str) -> Any:
            return _v(START) if ws.labels["q"] == 0 else round_verdict

        @staticmethod
        def score(v: Any) -> tuple:
            return assemble.score(v)

    def apply(pool: Any, ws: Any, repair: Any, defect: Any, *, timeout_s: float, pair: Any = None,
              run_stage: Any = None) -> Any:
        return seq._Applied(_WS(1, name="round"), [], ("B1",), [{} for _ in repair])

    from tests.unit.cad.repair_v4.test_b24_seq_arm import _local, _mesher_site

    judge = _Judge()
    start = _WS(0)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(seq, "apply_repair", apply)
        mp.setattr(seq, "relocate", lambda pool, before, after, defect: defect)
        return seq.repair_sequentially(None, start, "o.step", judge=judge,
                                       sites_of=lambda pool, ws, v: [_mesher_site()],
                                       verify=lambda *a, **k: _local(), start_verdict=judge.full(None, start, "o"))


def test_an_inconclusive_round_strictly_better_on_finished_members_is_KEPT() -> None:
    out = _seq_run(_v(ROUND, inconclusive=True))
    assert out.best.brep_path == "/fake/round.brep", "the 3-of-4 state must not be thrown away"
    assert out.verdict.inconclusive is True and not out.verdict.clean, "kept, never certified"
    assert "kept: strictly better on the members that finished" in out.rounds[0].full_check
    assert out.counters.inconclusive_verdicts == 1


def test_an_inconclusive_round_that_newly_fails_a_member_is_NOT_kept() -> None:
    out = _seq_run(_v(("fail", "pass", "timeout", "pass"), inconclusive=True))
    assert out.best.brep_path == "/fake/w0.brep"
    assert "kept" not in out.rounds[0].full_check


def test_a_round_panel_the_checker_could_not_run_stops_the_loop_without_losing_the_file() -> None:
    from meshpipeline.cad.repair_v4.verdict.valid import CheckerUnavailable

    def boom() -> None:
        raise CheckerUnavailable("pool died")

    class _Judge:
        def full(self, pool: Any, ws: Any, original: str) -> Any:
            if ws.labels["q"] == 0:
                return _v(START)
            boom()

        @staticmethod
        def score(v: Any) -> tuple:
            return assemble.score(v)

    from tests.unit.cad.repair_v4.test_b24_seq_arm import _local, _mesher_site

    def apply(pool: Any, ws: Any, repair: Any, defect: Any, *, timeout_s: float, pair: Any = None,
              run_stage: Any = None) -> Any:
        return seq._Applied(_WS(1, name="round"), [], ("B1",), [{} for _ in repair])

    judge, start = _Judge(), _WS(0)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(seq, "apply_repair", apply)
        mp.setattr(seq, "relocate", lambda pool, before, after, defect: defect)
        out = seq.repair_sequentially(None, start, "o.step", judge=judge,
                                      sites_of=lambda pool, ws, v: [_mesher_site()],
                                      verify=lambda *a, **k: _local(), start_verdict=judge.full(None, start, "o"))
    assert out.best is start and "checker could not run" in out.rounds[0].full_check
