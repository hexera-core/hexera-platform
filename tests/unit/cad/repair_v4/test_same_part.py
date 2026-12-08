"""`verdict.same_part`: the metric half of CRS rule 3 (plan 2026-12-02, section 3 tests)."""

from __future__ import annotations

from types import SimpleNamespace

from meshpipeline.cad.repair_v4.loss import LossReport
from meshpipeline.cad.repair_v4.verdict import same_part as SP
from meshpipeline.cad.repair_v4.workspace import Diff


def _faithful(*, before: int = 1, after: int = 1, volume: float | None = 1.0, ext_in=(100.0, 100.0, 100.0),
              ext_out=(100.0, 100.0, 100.0), diag: float | None = None):
    d = diag if diag is not None else sum(e * e for e in ext_in) ** 0.5
    return SimpleNamespace(bodies_before=before, bodies_after=after, volume_ratio=volume,
                           extent_before_mm=list(ext_in), extent_after_mm=list(ext_out), diag_mm=d, bbox_ratio=None)


def _loss(**kw) -> LossReport:
    base = {"measured": True, "part_kept": 1.0, "volume_ratio": 1.0}
    return LossReport(**{**base, **kw})


def _diff(op: str, *, removed=(), modified=None, generated=None, params=None) -> Diff:
    return Diff(op=op, params=dict(params or {}), modified=dict(modified or {}), generated=dict(generated or {}),
                removed=list(removed), declared_added=[], declared_removed=[], seconds=0.0)


def _defeature(diag_mm: float, area: float = 1.0) -> Diff:
    return _diff("defeature", modified={"B1": ["B2"]},
                 params={SP.REMOVED_SIZES: [{"id": "g0", "diag_mm": diag_mm, "area_mm2": area, "kind": "feature"}]})


def test_a_fused_overlap_passes() -> None:
    # two overlapping bodies fused into one: the plain ratio drops (overlap counted twice before); the UNION is kept
    fuse = _diff("fuse", modified={"B1": ["B3"], "B2": ["B3"]})
    loss = _loss(part_kept=0.999, volume_ratio=0.6, detail={"union_volume_ratio": 1.0})
    got = SP.same_part(_faithful(before=2, after=1, volume=0.6), loss, [fuse])
    assert got.verdict == SP.PASS, got.reasons
    assert got.metric("body_count").value["expected"] == 1


def test_growth_after_a_join_is_measured_against_the_union_not_the_summed_volume() -> None:
    # summed input 200, occupied (union) 100, output 150: plain 0.75 hides a +50% growth (Greptile P1 on #593)
    fuse = _diff("fuse", modified={"B1": ["B3"], "B2": ["B3"]})
    grown = SP.same_part(_faithful(before=2, after=1, volume=0.75),
                         _loss(part_kept=1.0, volume_ratio=0.75, detail={"union_volume_ratio": 1.5}), [fuse])
    assert grown.metric("union_volume").status == SP.FAIL
    # without the union measurement the growth is not bounded: unreliable, never a pass
    unknown = SP.same_part(_faithful(before=2, after=1, volume=0.75), _loss(part_kept=1.0, volume_ratio=0.75), [fuse])
    assert unknown.metric("union_volume").status == SP.UNRELIABLE
    # ... while a removal is still bounded by the common volume kept
    cut = SP.same_part(_faithful(before=2, after=1, volume=0.5), _loss(part_kept=0.6, volume_ratio=0.5), [fuse])
    assert cut.metric("union_volume").status == SP.FAIL
    # a loss ROW (report.py) carries the union ratio at the top level
    row = {**_loss(part_kept=1.0, volume_ratio=0.75).row(), "union_volume_ratio": 1.5}
    assert SP.same_part(_faithful(volume=0.75), row, [fuse]).metric("union_volume").status == SP.FAIL


def test_an_op_that_recorded_no_removals_is_sized_and_passes() -> None:
    merge = _diff("merge_sliver", modified={"B1": ["B2"]}, params={SP.REMOVED_SIZES: []})
    assert SP.same_part(_faithful(), _loss(), [merge]).metric("removed_features").status == SP.PASS


def test_a_small_fillet_removed_on_a_100mm_part_passes() -> None:
    got = SP.same_part(_faithful(ext_in=(100.0, 0.0, 0.0), ext_out=(100.0, 0.0, 0.0), diag=100.0), _loss(),
                       [_defeature(1.5, area=4.7)])
    assert got.verdict == SP.PASS, got.reasons
    assert got.removed_area_mm2 == 4.7
    assert got.sites[0].limit_mm == 2.0


def test_a_5mm_boss_removed_fails() -> None:
    got = SP.same_part(_faithful(ext_in=(100.0, 0.0, 0.0), ext_out=(100.0, 0.0, 0.0), diag=100.0), _loss(),
                       [_defeature(5.0)])
    assert got.verdict == SP.FAIL
    assert got.failed == ("removed_features",)
    assert got.sites[0].status == SP.FAIL


def test_union_volume_minus_25_passes_and_minus_35_fails() -> None:
    assert SP.same_part(_faithful(volume=0.75), _loss(volume_ratio=0.75), []).metric("union_volume").status == SP.PASS
    got = SP.same_part(_faithful(volume=0.65), _loss(volume_ratio=0.65), [])
    assert got.metric("union_volume").status == SP.FAIL and got.verdict == SP.FAIL


def test_bbox_axis_minus_15_passes_and_minus_25_fails() -> None:
    ok = SP.same_part(_faithful(ext_out=(85.0, 100.0, 100.0)), _loss(), [])
    assert ok.metric("bbox").status == SP.PASS
    bad = SP.same_part(_faithful(ext_out=(75.0, 100.0, 100.0)), _loss(), [])
    assert bad.metric("bbox").status == SP.FAIL and "x -25.0%" in bad.metric("bbox").reasons[0]


def test_bbox_small_axis_within_2mm_passes_and_a_thin_axis_is_not_judged() -> None:
    # 5 mm -> 3.5 mm is -30% but only 1.5 mm; the 0.5 mm sheet thickness is under 1% of the diagonal
    got = SP.same_part(_faithful(ext_in=(200.0, 5.0, 0.5), ext_out=(200.0, 3.5, 0.1)), _loss(), [])
    assert got.metric("bbox").status == SP.PASS


def test_a_solidless_input_volume_is_unreliable() -> None:
    got = SP.same_part(_faithful(volume=None), LossReport(measured=True, solidless=True), [])
    assert got.metric("union_volume").status == SP.UNRELIABLE
    assert got.verdict == SP.UNRELIABLE


def test_an_unmeasured_volume_is_unreliable_not_a_pass() -> None:
    got = SP.same_part(_faithful(volume=None), LossReport(measured=False, unmeasured_why="timeout"), [_defeature(1)])
    assert got.metric("union_volume").status == SP.UNRELIABLE


def test_the_destroyed_part_signal_is_a_fail_not_a_refusal() -> None:
    got = SP.same_part(_faithful(), _loss(part_kept=0.05, volume_ratio=0.05), [_defeature(1.0)])
    assert got.destroyed and got.verdict == SP.FAIL
    assert "part_volume_lost" in got.metric("destroyed_part").reasons[0]


def test_a_body_lost_without_an_intended_op_fails() -> None:
    got = SP.same_part(_faithful(before=3, after=2), _loss(), [_defeature(1.0)])
    assert got.metric("body_count").status == SP.FAIL


def test_split_slivers_make_the_body_count_unreliable() -> None:
    split = _diff("split_by_proximity", modified={"B1": ["B4", "B5", "B6"]})
    got = SP.same_part(_faithful(before=1, after=3), _loss(), [split])
    assert got.metric("body_count").status == SP.UNRELIABLE


def test_a_dropped_body_counts_as_intended_and_is_sized() -> None:
    drop = _diff("drop_solid", removed=["B2"],
                 params={SP.REMOVED_SIZES: [{"id": "B2", "diag_mm": 1.0, "kind": "body"}]})
    got = SP.same_part(_faithful(before=2, after=1), _loss(), [drop])
    assert got.verdict == SP.PASS, got.reasons
    assert got.sites[0].kind == "body"


def test_a_removal_with_no_recorded_size_is_unreliable() -> None:
    got = SP.same_part(_faithful(), _loss(), [_diff("remove_small", modified={"B1": ["B2"]})])
    assert got.metric("removed_features").status == SP.UNRELIABLE


def test_row_round_trips() -> None:
    got = SP.same_part(_faithful(), _loss(), [_defeature(5.0)])
    assert SP.SamePartResult.from_row(got.row()) == got


def test_cheap_form_fails_clearly_and_leaves_the_rest_unreliable() -> None:
    boss = SP.same_part_cheap([_defeature(5.0)], part_diag_mm=100.0, bodies_before=1, bodies_after=1)
    assert boss.form == "cheap" and boss.clearly_fails
    fillet = SP.same_part_cheap([_defeature(1.5)], part_diag_mm=100.0, bodies_before=1, bodies_after=1)
    assert not fillet.clearly_fails and fillet.verdict == SP.UNRELIABLE   # bbox and loss not measured cheaply
    shrunk = SP.same_part_cheap([], part_diag_mm=100.0, volume_ratio=0.6)
    assert shrunk.clearly_fails


def test_cheap_form_reads_history_dicts_and_counts_workspace_bodies() -> None:
    ws = SimpleNamespace(ids={"B1": "x", "B2": "y", "F1": "z"})
    assert SP.body_count_of(ws) == 2
    rec = {"op": "fuse", "params": {}, "modified": {"B1": ["B3"], "B2": ["B3"]}, "generated": {}, "removed": []}
    got = SP.same_part_cheap([rec], part_diag_mm=50.0, bodies_before=2, bodies_after=1)
    assert got.metric("body_count").status == SP.PASS
