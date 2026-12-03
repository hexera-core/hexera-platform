"""CRS v5 PR E, prefer geometry edits (lenient-rules plan section 5): removals ahead of splits on a small defect
(not on a shaft-in-bore or coaxial row), the delivery ranking key, and the cheap same-part check in a heat."""

from __future__ import annotations

from typing import Any

from tests.unit.cad.repair_v4.test_b24_seq_arm import _local, _patched
from tests.unit.cad.repair_v5.test_tournament import _WS, _apply, _defect, _volume

from meshpipeline.cad.repair_v4 import seq
from meshpipeline.cad.repair_v4.ops import OpDeclined
from meshpipeline.cad.repair_v4.verdict import same_part as SP
from meshpipeline.cad.repair_v4.verdict.assemble import delivery_rank, same_part_rank
from meshpipeline.cad.repair_v5 import edit_check as EC
from meshpipeline.cad.repair_v5 import facet_local as FL
from meshpipeline.cad.repair_v5 import loop
from meshpipeline.cad.repair_v5 import tournament as T


def _box(size: float) -> tuple[float, ...]:
    return (0.0, 0.0, 0.0, size, 0.0, 0.0)


# --- the ladder order --------------------------------------------------------------------------------------------


def test_a_small_defect_puts_the_removals_ahead_of_the_splits() -> None:
    row = FL.KIND_REPAIRS["curved_face"]           # split_turn, split_angle, split_aligned, split_closed, reapprox, defeature
    d = _defect(cls=FL.CLASS, box=_box(1.5))
    got = loop.prefer_edits(d, row, key=f"{FL.CLASS}:curved_face", part_diag_mm=100.0)
    assert got[0] == ("defeature",)
    assert got[1:] == tuple(r for r in row if r != ("defeature",))       # the rest keep their order


def test_the_small_limit_is_max_2mm_or_1pct_of_the_diagonal() -> None:
    row = loop.CLASS_REPAIRS["close_faces"]        # split_by_proximity ... defeature
    key = "close_faces"
    # 5 mm on a 1 m part (limit 10 mm): small
    assert loop.prefer_edits(_defect(box=_box(5.0)), row, key=key, part_diag_mm=1000.0)[0] == ("defeature",)
    # 5 mm on a 100 mm part (limit 2 mm): not small, unchanged
    assert loop.prefer_edits(_defect(box=_box(5.0)), row, key=key, part_diag_mm=100.0) == row
    # no box (or only a point) measured: unchanged
    assert loop.prefer_edits(_defect(), row, key=key, part_diag_mm=100.0) == row
    assert loop.prefer_edits(_defect(box=_box(0.0)), row, key=key, part_diag_mm=100.0) == row


def test_low_quality_curved_strip_and_knife_rows_reorder_and_cut_knife_counts_as_a_removal() -> None:
    strip = loop.CLASS_REPAIRS["low_quality:curved_strip"]
    got = loop.prefer_edits(_defect(cls="low_quality", box=_box(1.0)), strip, key="low_quality:curved_strip",
                            part_diag_mm=50.0)
    assert got[0] == ("remove_small",)
    knife = FL.KIND_REPAIRS["knife_edge"]          # cut_knife already leads: it stays, defeature moves before the split
    got = loop.prefer_edits(_defect(cls=FL.CLASS, box=_box(1.0)), knife, key=f"{FL.CLASS}:knife_edge",
                            part_diag_mm=50.0)
    assert got[:2] == (("cut_knife",), ("defeature",)) and "cut_knife" in loop.REMOVAL_OPS


def test_the_shaft_and_coaxial_rows_keep_their_splits_first() -> None:
    small = _box(1.0)
    coax = loop.CLASS_REPAIRS["close_faces:coaxial"]
    assert loop.prefer_edits(_defect(box=small, cause={"coaxial": True}), coax, key="close_faces:coaxial",
                             part_diag_mm=100.0) == coax
    row = loop.CLASS_REPAIRS["close_faces"]
    pairs = {"face_pairs": [{"a": "F1", "b": "F2", "split_aligned_coaxial": True}]}
    assert loop.prefer_edits(_defect(box=small, cause=pairs), row, key="close_faces", part_diag_mm=100.0) == row
    shaft = {"alone": {"body": "B2"}, "aligned_faces": ["F9"]}
    curved = FL.KIND_REPAIRS["curved_face"]
    assert loop.prefer_edits(_defect(cls=FL.CLASS, box=small, cause=shaft), curved, key=f"{FL.CLASS}:curved_face",
                             part_diag_mm=100.0) == curved
    # a gap row keyed coaxial by gap_close
    assert loop.split_first(_defect(), "close_faces:gap_two_coaxial")


# --- the ranking key ---------------------------------------------------------------------------------------------


class _Faithful:
    def __init__(self, dev: float) -> None:
        self.max_dev_mm, self.volume_ratio, self.bbox_ratio = dev, 1.0, 1.0


class _Verdict:
    def __init__(self, clean: bool, dev: float = 0.0) -> None:
        self.clean, self.faithful = clean, _Faithful(dev)


def test_the_ranking_is_valid_then_panel_passes_then_same_part_then_least_change() -> None:
    clean = (1, 4, 0.3, 0.0, 0)
    # clean: a same-part pass beats an unreliable answer that changed the part less, which beats a fail
    small_unsure = delivery_rank(_Verdict(True, dev=0.1), clean, "unreliable")
    larger_pass = delivery_rank(_Verdict(True, dev=1.0), clean, "pass")
    failed = delivery_rank(_Verdict(True, dev=0.0), clean, "fail")
    assert larger_pass > small_unsure > failed
    # same answer: least change decides
    assert delivery_rank(_Verdict(True, 0.1), clean, "pass") > delivery_rank(_Verdict(True, 1.0), clean, "pass")
    # unclean: valid first, then panel passes, then the same-part answer, then the rest of the score
    valid_fail = delivery_rank(_Verdict(False), (1, 1, 0.1, -0.5, 0), "fail")
    invalid_pass = delivery_rank(_Verdict(False), (0, 4, 0.5, 0.0, 0), "pass")
    assert valid_fail > invalid_pass
    more_passes_fail = delivery_rank(_Verdict(False), (1, 3, 0.1, -0.5, 0), "fail")
    assert more_passes_fail > delivery_rank(_Verdict(False), (1, 2, 0.9, 0.0, 0), "pass")
    assert delivery_rank(_Verdict(False), (1, 2, 0.1, -0.5, 0), "pass") > \
        delivery_rank(_Verdict(False), (1, 2, 0.9, 0.0, 0), "unreliable")
    # any clean state beats every unclean one; an unchecked state ranks as unreliable
    assert failed > delivery_rank(_Verdict(False), (1, 3, 0.9, 0.0, 0), "pass")
    assert same_part_rank(None) == same_part_rank("unreliable") and delivery_rank(_Verdict(True), clean) == \
        delivery_rank(_Verdict(True), clean, "unreliable")


# --- the cheap same-part check in a heat -------------------------------------------------------------------------


def _play(menu: tuple, check: Any) -> T.Tournament:
    t = T.Tournament(menu_of=lambda d: menu, verify=lambda *a, **k: _local(), guard=_volume({}), same_part=check)
    t(None, _WS(), _defect(), counters=seq.SeqCounters(), step=lambda line: None)
    return t


def _answer(by_op: dict[str, str]) -> Any:
    def check(before: Any, after: Any, diffs: Any, *, volume_ratio: Any, part_kept: Any) -> SP.SamePartResult:
        op = after.brep_path.split("/")[-1].split("{")[0].removesuffix(".brep")
        status = by_op.get(op, SP.PASS)
        metric = SP.MetricResult("removed_features", status, (f"{op}: {status}",) if status != SP.PASS else ())
        return SP.SamePartResult(verdict=status, metrics=(metric,), form="cheap")
    return check


def test_a_heat_keeps_a_clear_fail_and_ranks_it_last() -> None:
    """#593: the verifier, not the cheap check, decides same-part, so a clear fail plays on (local check and all)
    and only ranks below every pass and unreliable candidate."""
    with _patched(_apply([])):
        t = _play((("defeature",), ("remove_small",)), _answer({"defeature": SP.FAIL, "remove_small": SP.UNRELIABLE}))
    by = {m.op: m for m in t.log.records if not m.params}
    assert by["defeature"].result == "survived" and by["defeature"].same_part == SP.FAIL
    assert by["defeature"].heat != "same_part" and by["defeature"].reason_key != "not_same_part"
    assert by["remove_small"].result == "won" and by["remove_small"].same_part == SP.UNRELIABLE
    # and below a pass, even when the fail is the rule seed (first on the menu)
    with _patched(_apply([])):
        t = _play((("defeature",), ("remove_small",)), _answer({"defeature": SP.FAIL}))
    assert {m.op: m.result for m in t.log.records if not m.params} == {"defeature": "survived", "remove_small": "won"}


def test_a_clear_fail_still_wins_when_it_is_the_only_survivor() -> None:
    fail = {"remove_small": OpDeclined("nothing_to_remove: no feature at F1")}
    with _patched(_apply([], fail=fail)):
        t = _play((("defeature",), ("remove_small",)), _answer({"defeature": SP.FAIL}))
    by = {m.op: m for m in t.log.records if not m.params}
    assert by["remove_small"].result == "not_applied"
    assert by["defeature"].result == "won" and by["defeature"].same_part == SP.FAIL
    # a lone entrant too
    with _patched(_apply([])):
        t = _play((("defeature",),), _answer({"defeature": SP.FAIL}))
    assert [m.result for m in t.log.records if not m.params] == ["won"]


def test_a_pass_outranks_an_unreliable_answer() -> None:
    with _patched(_apply([])):
        t = _play((("defeature",), ("remove_small",)), _answer({"defeature": SP.UNRELIABLE}))
    by = {m.op: m.result for m in t.log.records if not m.params}
    assert by == {"defeature": "survived", "remove_small": "won"}


def test_the_default_cheap_check_clearly_fails_a_candidate_that_lost_a_body_with_no_join() -> None:
    before, after = _WS(), _WS()
    del after.ids["B2"]
    # the op record explains no body change, yet a body is gone
    lost = EC.cheap_check(before, after, [{"op": "defeature"}], volume_ratio=1.0, part_kept=1.0)
    assert lost.clearly_fails and "body_count" in lost.failed
    # a body change the record names on a non-joining op is "unreliable" (split slivers), never a clear fail
    named = EC.cheap_check(before, after, [{"op": "defeature", "removed": ["B2"]}], volume_ratio=1.0, part_kept=1.0)
    assert not named.clearly_fails
    # a fuse that lost the body is intended
    fused = EC.cheap_check(before, after, [{"op": "fuse", "removed": ["B2"]}], volume_ratio=0.9, part_kept=1.0)
    assert not fused.clearly_fails


def test_the_default_cheap_check_ignores_the_volume_after_an_earlier_join() -> None:
    before, after = _WS(), _WS()
    after.history = [{"op": "fuse"}, {"op": "defeature"}]
    got = EC.cheap_check(before, after, [{"op": "defeature"}], volume_ratio=0.5, part_kept=1.0)
    assert got.metric("union_volume").status == SP.UNRELIABLE and not got.clearly_fails
    after.history = [{"op": "defeature"}]
    assert EC.cheap_check(before, after, [{"op": "defeature"}], volume_ratio=0.5, part_kept=0.5).clearly_fails


def test_a_candidate_whose_measurable_metrics_all_pass_ranks_as_a_pass() -> None:
    before, after = _WS(), _WS()
    after.history = [{"op": "split_turn"}]
    got = EC.cheap_check(before, after, [{"op": "split_turn"}], volume_ratio=1.0, part_kept=1.0)
    assert got.verdict == SP.UNRELIABLE and EC.rank_verdict(got) == SP.PASS     # bbox is never measured cheaply
    # a removal that recorded no removed-group size is unreliable there, so it ranks below a sized one
    unsized = EC.cheap_check(before, after, [{"op": "defeature"}], volume_ratio=1.0, part_kept=1.0)
    assert unsized.metric("removed_features").status == SP.UNRELIABLE and EC.rank_verdict(unsized) == SP.UNRELIABLE
    # and an unmeasured volume is unreliable too
    unmeasured = EC.cheap_check(before, after, [{"op": "split_turn"}], volume_ratio=None, part_kept=None)
    assert EC.rank_verdict(unmeasured) == SP.UNRELIABLE


def _sized_apply(sizes: dict[str, list[dict] | None]) -> Any:
    """Every repair applies on a new 100 mm part state; a removal op records `sizes[op]` as its removed groups."""
    def apply(pool: Any, ws: Any, repair: Any, defect: Any, **kw: Any) -> Any:
        op = repair[0]
        out = _WS(int(ws.labels["q"]) + 1, name="+".join(repair))
        out.part_diag_mm = 100.0
        params = {SP.REMOVED_SIZES: sizes[op]} if sizes.get(op) is not None else {}
        diff = {"op": op, "params": params}
        out.history = [diff]
        return seq._Applied(out, [diff], ("B1",), [])
    return apply


def _intact(pool: Any, before: Any, after: Any) -> T.Guarded:
    return T.Guarded(None, 0.0, None, 1.0, 1.0)


def _small_defect_tournament(sizes: dict[str, list[dict] | None]) -> T.Tournament:
    d = _defect(box=_box(1.0))
    menu = loop.prefer_edits(d, (("split_aligned",), ("defeature",)), key="close_faces", part_diag_mm=100.0)
    assert menu[0] == ("defeature",)                           # the small defect puts the removal first
    start = _WS()
    start.part_diag_mm = 100.0
    t = T.Tournament(menu_of=lambda _d: menu, verify=lambda *a, **k: _local(), guard=_intact)
    with _patched(_sized_apply(sizes)):
        t(None, start, d, counters=seq.SeqCounters(), step=lambda line: None)
    return t


def test_a_small_sized_removal_now_ranks_ahead_of_a_split() -> None:
    """The removal ops record their removed-group sizes, so a small removal's cheap check is a PASS (body count,
    union volume, removed features all measured) and it ranks with the split, ahead of it as the rule seed."""
    t = _small_defect_tournament({"defeature": [{"id": "g1", "diag_mm": 1.5, "kind": "feature"}]})
    by = {m.op: m for m in t.log.records if not m.params}
    assert by["defeature"].same_part == SP.PASS and by["split_aligned"].same_part == SP.PASS
    assert (by["defeature"].result, by["split_aligned"].result) == ("won", "survived")


def test_an_unsized_removal_ranks_below_a_split_and_an_oversized_one_ranks_last() -> None:
    t = _small_defect_tournament({"defeature": None})
    by = {m.op: m for m in t.log.records if not m.params}
    won = next(m for m in t.log.records if m.result == "won")
    assert by["defeature"].same_part == SP.UNRELIABLE and won.op == "split_aligned"
    t = _small_defect_tournament({"defeature": [{"id": "g1", "diag_mm": 25.0, "kind": "feature"}]})
    by = {m.op: m for m in t.log.records if not m.params}
    won = next(m for m in t.log.records if m.result == "won")
    assert (by["defeature"].result, by["defeature"].same_part) == ("survived", SP.FAIL) and won.op == "split_aligned"
