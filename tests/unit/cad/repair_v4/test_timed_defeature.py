"""Several defeaturing calls in one op, each with its OWN time limit (`ops._timed`): `defeature`'s
`remove_features` and `remove_small`'s `_faces_removed` keep the whole set's call where it finishes, and when it
hangs go ONE AT A TIME, skipping a call that hangs and keeping what the others removed (dev 7f07861fcd0f: both ops
lost the 300 s op limit on one such call). Pure: the forking helper runs plain Python; the OCCT helpers are fakes over
sets of face names, and a "hanging" call is one the fake child reports as a timeout."""

from __future__ import annotations

import os
import signal
import sys
import time
from typing import Any

import pytest

from meshpipeline.cad.repair_v4.ops import _timed
from meshpipeline.cad.repair_v4.ops import defeature as D
from meshpipeline.cad.repair_v4.ops import shells as S

# --- the forked trial ------------------------------------------------------------------------------------------


def test_a_child_that_returns_says_ok_or_no_with_its_note() -> None:
    assert _timed.in_child(lambda: (True, "fine"), 10) == ("ok", "fine")
    assert _timed.in_child(lambda: (False, "defeaturing failed"), 10) == ("no", "defeaturing failed")


def test_a_child_that_raises_is_a_no_with_the_exception() -> None:
    def boom() -> tuple[bool, str]:
        raise ValueError("bad face")

    status, note = _timed.in_child(boom, 10)
    assert status == "no" and "ValueError: bad face" in note


def test_a_child_that_overruns_is_killed_and_one_that_dies_is_a_crash() -> None:
    t0 = time.monotonic()
    assert _timed.in_child(lambda: (time.sleep(30), (True, ""))[1], 0.3) == ("timeout", "")
    assert time.monotonic() - t0 < 5
    assert _timed.in_child(lambda: (os.kill(os.getpid(), signal.SIGKILL), (True, ""))[1], 10) == ("crashed", "")


def test_the_budget_halves_what_is_left_and_stops_under_the_minimum() -> None:
    now = [100.0]
    budget = _timed.Budget(50.0, clock=lambda: now[0])
    assert budget.limit(30.0) == 25.0                      # half of 50 s left
    now[0] = 140.0
    assert budget.limit(30.0) == 5.0
    now[0] = 147.0
    assert budget.limit(30.0) is None                      # 1.5 s < MIN_CALL_S
    assert _timed.Budget(None).limit(30.0) == 30.0
    assert _timed.op_budget({"budget_s": 100}).deadline is not None
    assert _timed.op_budget({}).deadline is None


def test_bounded_runs_the_call_for_real_only_after_a_good_trial() -> None:
    runs: list[str] = []

    def call() -> tuple[str | None, str]:
        runs.append("x")
        return "shape", ""

    assert _timed.bounded(call, 10, _timed.Budget(None)) == ("shape", "")
    assert runs == ["x"]                                   # the child's run is not seen here: once, for real
    assert _timed.bounded(lambda: (None, "no extension"), 10, _timed.Budget(None)) == (None, "no extension")
    value, why = _timed.bounded(call, 10, _timed.Budget(0.0))
    assert value is None and _timed.is_hang(why) and why.startswith("budget:")


# --- fakes over face names ---------------------------------------------------------------------------------------


class _History:
    def __init__(self, removed: set[str]) -> None:
        self.removed = set(removed)

    def Merge(self, other: _History) -> None:  # noqa: N802 - the OCCT name
        self.removed |= other.removed

    def IsRemoved(self, face: str) -> bool:  # noqa: N802
        return face in self.removed

    def Modified(self, face: str) -> list[Any]:  # noqa: N802
        return []


@pytest.fixture
def hang(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Calls run inline (the fakes are cheap); a call whose faces (`state["pending"]`, set by the fake call) include
    one in `state["hangs"]` then reports a timeout, as the forked trial would. `state["calls"]` lists every bounded
    call's faces."""
    state: dict[str, Any] = {"hangs": set(), "calls": [], "direct": []}

    def bounded(fn: Any, cap_s: float, budget: _timed.Budget) -> tuple[Any, str]:
        value, why = fn()
        faces = state["pending"]
        state["calls"].append(sorted(faces))
        if state["hangs"] & set(faces):
            return None, f"timeout: the call overran its {cap_s:.3g} s limit and was skipped"
        return value, why

    monkeypatch.setattr(_timed, "bounded", bounded)
    return state


# --- defeature: remove_features ----------------------------------------------------------------------------------


@pytest.fixture
def feats(monkeypatch: pytest.MonkeyPatch, hang: dict[str, Any]) -> dict[str, Any]:
    def defeature(shape: frozenset, faces: list[str]) -> tuple[Any, Any, str]:
        hang["pending"] = faces
        return shape - set(faces), _History(set(faces)), ""

    def counted(shape: frozenset, faces: list[str]) -> tuple[Any, Any, str]:
        hang["direct"].append(sorted(faces))           # every call, bounded or not
        return defeature(shape, faces)

    monkeypatch.setattr(D, "face_sigs", lambda shape: shape)
    monkeypatch.setattr(D, "find_faces", lambda shape, sigs, tol, index=None:
                        list(sigs) if all(s in shape for s in sigs) else None)
    monkeypatch.setattr(D, "_gone", lambda shape, sigs, tol, index: not any(s in shape for s in sigs))
    monkeypatch.setattr(D, "defeature", counted)
    return hang


def test_several_features_keep_the_whole_set_call_where_it_finishes(feats: dict[str, Any]) -> None:
    out, history, removed, failed, via = D.remove_features(frozenset("ABCD"), [("g0", ("A",)), ("g1", ("B", "C"))],
                                                           1e-6)
    assert via == "batch" and removed == ["g0", "g1"] and failed == {}
    assert out == frozenset("D") and feats["calls"] == [["A", "B", "C"]]


def test_a_hanging_set_goes_one_feature_at_a_time_and_a_hanging_feature_is_skipped(feats: dict[str, Any]) -> None:
    feats["hangs"] = {"B"}
    out, history, removed, failed, via = D.remove_features(
        frozenset("ABCDE"), [("g0", ("A",)), ("g1", ("B",)), ("g2", ("C", "D"))], 1e-6)
    assert via == "one_at_a_time"
    assert feats["calls"] == [["A", "B", "C", "D"], ["A"], ["B"], ["C", "D"]]
    assert removed == ["g0", "g2"] and failed["g1"].startswith("timeout:")
    assert out == frozenset("BE") and history.removed == {"A", "C", "D"}     # what was removed, declared as before


def test_one_feature_is_one_unbounded_call_as_before(feats: dict[str, Any]) -> None:
    out, _h, removed, _f, via = D.remove_features(frozenset("AB"), [("g0", ("A",))], 1e-6)
    assert via == "batch" and removed == ["g0"] and out == frozenset("B")
    assert feats["calls"] == [] and feats["direct"] == [["A"]]


# --- remove_small: _faces_removed --------------------------------------------------------------------------------


def _whole(state: dict[str, Any]) -> Any:
    def call(shape: frozenset, faces: list[str]) -> tuple[Any, str]:
        state["pending"] = faces
        if state.get("not_done"):
            return None, "defeaturing failed"
        return (shape - set(faces), _History(set(faces))), ""
    return call


def test_remove_small_keeps_the_whole_set_call_where_it_finishes(hang: dict[str, Any]) -> None:
    params: dict = {}
    got, why = S._faces_removed(frozenset("ABC"), ["A", "B"], ["F1", "F2"], _timed.Budget(None), params,
                                defeatured=_whole(hang))
    assert got is not None and got[0] == frozenset("C") and why == ""
    assert hang["calls"] == [["A", "B"]] and "faces_skipped" not in params


def test_remove_small_goes_face_by_face_when_the_set_hangs(hang: dict[str, Any]) -> None:
    hang["hangs"] = {"B"}
    params: dict = {}
    got, why = S._faces_removed(frozenset("ABCD"), ["A", "B", "C"], ["F1", "F2", "F3"], _timed.Budget(None), params,
                                defeatured=_whole(hang))
    assert got is not None and why == ""
    shape, history = got
    assert shape == frozenset("BD") and history.removed == {"A", "C"}
    assert hang["calls"] == [["A", "B", "C"], ["A"], ["B"], ["C"]]
    assert set(params["faces_skipped"]) == {"batch", "F2"} and params["faces_skipped"]["F2"].startswith("timeout:")


def test_remove_small_answers_a_quick_failure_as_before_and_a_total_hang_as_a_hang(hang: dict[str, Any]) -> None:
    hang["not_done"] = True                                   # loose faces: the caller falls back to FixSmallFace
    got, why = S._faces_removed(frozenset("AB"), ["A", "B"], ["F1", "F2"], _timed.Budget(None), {},
                                defeatured=_whole(hang))
    assert got is None and why == "defeaturing failed" and not _timed.is_hang(why)
    assert hang["calls"] == [["A", "B"]]
    hang.update(not_done=False, hangs={"A", "B"}, calls=[])
    got, why = S._faces_removed(frozenset("AB"), ["A", "B"], ["F1", "F2"], _timed.Budget(None), {},
                                defeatured=_whole(hang))
    assert got is None and _timed.is_hang(why)


def test_remove_small_one_face_is_one_call_as_before(hang: dict[str, Any]) -> None:
    got, _why = S._faces_removed(frozenset("AB"), ["A"], ["F1"], _timed.Budget(None), {},
                                 defeatured=_whole(hang))
    assert got is not None and got[0] == frozenset("B") and hang["calls"] == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the parent-death signal is Linux's prctl")
def test_a_hanging_trial_dies_with_the_worker_that_forked_it(tmp_path) -> None:
    """Review of PR #589: the pool kills an overrunning worker by its pid only; the trial it forked must not outlive
    it. A stand-in worker forks a trial that hangs, writes the trial's pid, and is SIGKILLed: the trial goes too."""
    pid_file = tmp_path / "trial.pid"
    worker = os.fork()
    if worker == 0:
        try:
            _timed.in_child(lambda: (pid_file.write_text(str(os.getpid())), time.sleep(60), (True, ""))[2], 120)
        finally:
            os._exit(0)
    deadline = time.monotonic() + 10
    while not pid_file.exists() or not pid_file.read_text():
        assert time.monotonic() < deadline, "the trial never started"
        time.sleep(0.02)
    trial = int(pid_file.read_text())
    os.kill(worker, signal.SIGKILL)
    os.waitpid(worker, 0)
    deadline = time.monotonic() + 10
    while _running(trial):
        assert time.monotonic() < deadline, "the trial outlived its worker"
        time.sleep(0.02)


def _running(pid: int) -> bool:
    """Alive and not a zombie (an orphan's reaper may be slow, or absent in a container)."""
    try:
        with open(f"/proc/{pid}/stat") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False
