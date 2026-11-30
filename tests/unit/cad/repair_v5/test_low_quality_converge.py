"""CRS v5 fix #2 (low_quality that moves around), on fakes: a low_quality defect is resolved only when the member
passes; a candidate that only MOVED the worst element is kept as progress, never as a repair; the tournament chases
the element (`converge.Follow`) for a bounded number of moves; v5 asks removals to keep the part valid."""

from __future__ import annotations

from typing import Any

import pytest
from tests.unit.cad.repair_v4.test_b24_seq_arm import _patched
from tests.unit.cad.repair_v5.test_tournament import _WS, _apply, _volume

from meshpipeline.cad.repair_v4 import seq
from meshpipeline.cad.repair_v4.local_verify import Defect, LocalResult
from meshpipeline.cad.repair_v5 import converge as CV
from meshpipeline.cad.repair_v5 import narrow as N
from meshpipeline.cad.repair_v5 import result as R
from meshpipeline.cad.repair_v5 import tournament as T


def _lq() -> Defect:
    return Defect("S@F1", "mesher", "low_quality", entities=("F1", "F2"), member="gmsh_prod", cls="low_quality",
                  rule="low_quality at site S@F1", cause={"h_mm": 10.0, "worst_points": [[0, 0, 0]]})


def _moved(sicn: float = 0.004, at: float = 30.0) -> LocalResult:
    return LocalResult(False, [], {"member_status": "fail", "member_error_kind": "low_quality",
                                   "member_min_sicn": sicn, "member_points": [[at, 0, 0]],
                                   "moved": f"moved: the worst element is {at} mm from where it was"}, 1.0)


def _passes() -> LocalResult:
    return LocalResult(True, [], {"member_status": "pass", "member_min_sicn": 0.2}, 1.0)


def _by_op(results: dict[str, LocalResult]) -> Any:
    """A local check answering per candidate state (named after its op)."""
    def verify(pool: Any, before: Any, after: Any, defect: Any, touched: Any = None, **kw: Any) -> LocalResult:
        return results[after.brep_path.split("/")[-1].split("{")[0].removesuffix(".brep")]
    return verify


def _play(menu: tuple, verify: Any, follow: Any = None) -> tuple[Any, T.Tournament, seq.SeqCounters]:
    t = T.Tournament(menu_of=lambda d: menu, verify=verify, guard=_volume({}), follow=follow)
    counters = seq.SeqCounters()
    out = t(None, _WS(), _lq(), counters=counters, step=lambda line: None)
    return out, t, counters


def test_a_moved_candidate_is_kept_as_progress_never_as_a_repair() -> None:
    with _patched(_apply([])):
        out, t, counters = _play((("split_by_proximity",), ("remove_small",)),
                                 _by_op({"split_by_proximity": _moved(0.004), "remove_small": _moved(0.002)}))
    # the better-SICN moved state is handed on for the round's full check ...
    assert out.brep_path.endswith("/split_by_proximity.brep") and counters.kept_in_round == 1
    # ... but the defect is not fixed, and no candidate "won"
    assert counters.fixed == {} and counters.skipped == {"low_quality": 1}
    assert counters.skipped_why["moved"] == 1
    assert {m.op: m.result for m in t.log.records} == {"split_by_proximity": "moved", "remove_small": "moved"}


def test_a_pass_beats_any_moved_candidate() -> None:
    with _patched(_apply([])):
        out, t, counters = _play((("split_by_proximity",), ("remove_small",)),
                                 _by_op({"split_by_proximity": _moved(0.009), "remove_small": _passes()}))
    assert out.brep_path.startswith("/fake/remove_small") and counters.fixed == {"low_quality": 1}
    assert {m.op: m.result for m in t.log.records} == {"split_by_proximity": "moved", "remove_small": "won"}


def test_the_chase_turns_a_moved_candidate_into_a_repair_when_the_member_passes() -> None:
    calls: list[str] = []

    def follow(pool: Any, ws0: Any, applied: Any, defect: Any, local: Any, **kw: Any) -> Any:
        calls.append(applied.ws.brep_path)
        assert kw["in_time"]() and kw["op_timeout"]() > 0
        done = seq._Applied(_WS(9, name="chased"), [], ("B1",), [{}])
        return done, _passes(), "move 1: merge_sliver at a sliver -> the member passes"

    with _patched(_apply([])):
        out, t, counters = _play((("split_by_proximity",),), _by_op({"split_by_proximity": _moved()}), follow)
    assert calls == ["/fake/split_by_proximity.brep"]
    assert out.brep_path.endswith("/chased.brep") and counters.fixed == {"low_quality": 1}
    (m,) = t.log.records
    assert m.result == "won" and "the member passes" in m.reason


def test_no_chase_for_a_candidate_that_did_not_move() -> None:
    def follow(*a: Any, **k: Any) -> Any:
        raise AssertionError("only a moved candidate is chased")

    still = LocalResult(False, [], {"member_status": "fail", "member_error_kind": "low_quality"}, 1.0)
    with _patched(_apply([])):
        out, _t, counters = _play((("split_by_proximity",),), _by_op({"split_by_proximity": still}), follow)
    assert counters.skipped_why["no_survivor"] == 1 and counters.kept_in_round == 0


# --- converge.Follow on fakes ------------------------------------------------------------------------------------


def _region(kind: str = "sliver") -> N.Region:
    return N.Region(kind, ("F7",), {"max_dev_mm": 1.0, "feature_deg": 30.0, "neighbour": "F8"}, "a sliver", 0.1,
                    {"e_mm": 1.0})


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> dict:
    state: dict = {"regions": [_region()], "measured": 0}
    monkeypatch.setattr(N, "measure", lambda pool, ws, points, *, h_mm: state.__setitem__("measured",
                                                                                          state["measured"] + 1) or {})
    monkeypatch.setattr(N, "region_of", lambda facts, rev, *, h_mm: state["regions"].pop(0) if state["regions"]
                        else None)
    monkeypatch.setattr(CV, "relocate", lambda pool, before, after, defect: defect)
    monkeypatch.setattr(CV, "_reverse", lambda ws: {})
    return state


def _follow(verify: Any, tried: list, menu: tuple = (("merge_sliver",), ("remove_small",))) -> Any:
    first = seq._Applied(_WS(1, name="split_by_proximity"), [], ("B1",), [{}])
    with _patched(_apply(tried)):
        return CV.Follow(menu_of=lambda d: menu, h_mm=10.0)(
            None, _WS(), first, _lq(), _moved(0.002), verify=verify, op_timeout=lambda: 30.0,
            local_timeout=lambda: 30.0, in_time=lambda: True)


def test_follow_aims_the_new_region_and_returns_the_pass(fakes: dict) -> None:
    tried: list = []
    got = _follow(_by_op({"merge_sliver": _passes()}), tried)
    assert got is not None
    applied, local, line = got
    assert local.gone and applied.ws.brep_path.endswith("/merge_sliver.brep") and "the member passes" in line
    assert [r for r, _ in tried] == [("merge_sliver",)] and fakes["measured"] == 1


def test_follow_chases_a_second_move_and_stops_at_the_bound(fakes: dict) -> None:
    fakes["regions"] = [_region(), _region(), _region()]
    tried: list = []
    # every move moves it again with a better SICN: the chase stops after MAX_MOVES and hands on the best state
    answers = iter([_moved(0.004), _moved(0.006), _moved(0.008)])
    got = _follow(lambda *a, **k: next(answers), tried, menu=(("merge_sliver",),))
    assert got is not None
    _applied, local, line = got
    assert not local.gone and local.detail["member_min_sicn"] == 0.006
    assert len(tried) == CV.MAX_MOVES and line.count("moved again") == CV.MAX_MOVES


def test_follow_stops_where_nothing_small_lies_at_the_new_place(fakes: dict) -> None:
    fakes["regions"] = []
    tried: list = []
    got = _follow(_by_op({}), tried)
    assert got is not None and got[1].detail["member_min_sicn"] == 0.002 and "nothing small" in got[2]
    assert tried == []


def test_follow_ignores_a_candidate_that_did_not_move(fakes: dict) -> None:
    first = seq._Applied(_WS(1), [], ("B1",), [{}])
    still = LocalResult(False, [], {"member_status": "fail"}, 1.0)
    assert CV.Follow(menu_of=lambda d: ())(None, _WS(), first, _lq(), still, verify=None, op_timeout=lambda: 1.0,
                                           local_timeout=lambda: 1.0, in_time=lambda: True) is None


def test_v5_asks_every_removal_to_keep_the_part_valid() -> None:
    assert CV.keep_valid_overrides(("remove_small",)) == ({"keep_valid": True},)
    assert CV.keep_valid_overrides(("split_angle", "remove_small"), ({"max_deg": 60},)) == (
        {"max_deg": 60}, {"keep_valid": True})
    assert CV.keep_valid_overrides(("merge_sliver",), ({"max_dev_mm": 1.0},)) == ({"max_dev_mm": 1.0},)
    assert CV.keep_valid_overrides(("merge_sliver",)) == ()


def test_the_remove_small_schema_takes_keep_valid() -> None:
    from meshpipeline.cad.repair_v4.ops import REGISTRY

    props = REGISTRY["remove_small"].params_schema["properties"]
    assert props["keep_valid"] == {"type": "boolean"}
    assert "keep_valid" not in REGISTRY["remove_small"].params_schema["required"]


def test_a_moved_problem_reads_improved_not_fixed_in_plain_words() -> None:
    status, text = R._status_of({"what": "skipped", "defect": _lq(), "why": "moved"})
    assert status == "not_fixed" and text == R.MOVED_TEXT and R.is_plain(text)
