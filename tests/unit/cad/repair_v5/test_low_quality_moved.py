"""CRS v5 fix #2 (low_quality that moves around), on fakes: a low_quality defect is resolved only when the member
passes; a candidate that only MOVED the worst element is kept as progress (the next round re-diagnoses it where it
went), never as a repair, and a pass beats it."""

from __future__ import annotations

from typing import Any

from tests.unit.cad.repair_v4.test_b24_seq_arm import _patched
from tests.unit.cad.repair_v5.test_tournament import _WS, _apply, _volume

from meshpipeline.cad.repair_v4 import seq
from meshpipeline.cad.repair_v4.local_verify import Defect, LocalResult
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


def _play(menu: tuple, verify: Any) -> tuple[Any, T.Tournament, seq.SeqCounters]:
    t = T.Tournament(menu_of=lambda d: menu, verify=verify, guard=_volume({}))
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


def test_a_candidate_that_did_not_move_is_not_progress() -> None:
    still = LocalResult(False, [], {"member_status": "fail", "member_error_kind": "low_quality"}, 1.0)
    with _patched(_apply([])):
        out, _t, counters = _play((("split_by_proximity",),), _by_op({"split_by_proximity": still}))
    assert counters.skipped_why["no_survivor"] == 1 and counters.kept_in_round == 0


def test_a_moved_problem_reads_improved_not_fixed_in_plain_words() -> None:
    status, text = R._status_of({"what": "skipped", "defect": _lq(), "why": "moved"})
    assert status == "not_fixed" and text == R.MOVED_TEXT and R.is_plain(text)
