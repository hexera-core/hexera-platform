# Responsibility: Pin the two owner decisions of 2026-12-04 on CRS v5:
#                 (1) an UNRELIABLE same-part metric verdict is the verifier's to decide - its yes is a rescue
#                     (repaired), its no a veto - in the product (`verifier.combine`) and in the eval report;
#                 (2) CHANGE AND REPORT: a clean output that is not the same part is DELIVERED with a report of what
#                     changed (`change_report`), in the admin record, the customer's contract, API section and HTML
#                     report, and the eval table counts it on its own line beside the headline. No stage holds back a
#                     clean candidate solely for its same-part signal.
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from meshpipeline.cad.repair_v4.loss import LossReport
from meshpipeline.cad.repair_v4.verdict import same_part as SP
from meshpipeline.cad.repair_v5 import change_report as CR
from meshpipeline.cad.repair_v5 import result as R
from meshpipeline.cad.repair_v5 import verifier as V

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "devtools/validation/v4_eval"))
import report  # noqa: E402


def _verdict(same: bool) -> V.VerifierVerdict:
    return V.VerifierVerdict(same_part=same, confidence=0.9, sites=(V.SiteJudgment("S1", same, "the hole is filled"),),
                             reasons=("The large through-hole has been filled in.",), relied_on=(), overrode=(),
                             customer_summary="")


# --------------------------------------------------------------------------- (1) the verifier decides unreliable


@pytest.mark.parametrize(("metric", "same", "override"), [
    ("unreliable", True, V.RESCUE), ("unreliable", False, V.VETO),
    ("fail", True, V.RESCUE), ("fail", False, None),
    ("pass", True, None), ("pass", False, V.VETO),
])
def test_the_verifier_decides_an_unreliable_metric_verdict(metric: str, same: bool, override: str | None) -> None:
    got_same, repaired, by, got_override = V.combine(metric_verdict=metric, mesh_valid=True, verdict=_verdict(same))
    assert (got_same, repaired, by, got_override) == (same, same, V.BY_VERIFIER, override)


def test_without_a_verifier_only_a_metric_pass_is_the_same_part_in_the_product() -> None:
    assert V.combine(metric_verdict="unreliable", mesh_valid=True, verdict=None)[:3] == (False, False, V.BY_METRICS)


def _sp(*, boss_mm: float | None = None) -> dict[str, Any]:
    faithful = SimpleNamespace(bodies_before=1, bodies_after=1, volume_ratio=1.08,
                               extent_before_mm=[100.0, 50.0, 31.85], extent_after_mm=[100.0, 50.0, 18.1])
    history = []
    if boss_mm is not None:
        history.append({"op": "remove_small", "params": {SP.REMOVED_SIZES: [{"id": "faces:5", "diag_mm": boss_mm}]},
                        "modified": {}, "generated": {}, "removed": []})
    loss = LossReport(measured=True, part_kept=1.0, volume_ratio=1.08)
    return SP.same_part(faithful, loss, history).row()


def _row(sha: str, *, clean: bool = True, same_part: dict | None = None, verifier: dict | None = None) -> Any:
    return report.ArmRow(f"f{sha}", sha * 64, "abc_fail", "v5", False, 0.0, 1.0, in_clean=False, out_valid=True,
                         out_panel_passes=4 if clean else 2, panel_size=4, out_max_dev_mm=13.7, out_volume_ratio=1.08,
                         out_bbox_ratio=0.9, out_bodies_before=1, out_bodies_after=1, same_part=same_part,
                         verifier=verifier)


UNRELIABLE = {"verdict": "unreliable", "metrics": [{"name": "union_volume", "status": "unreliable",
                                                   "reasons": ["the input has no solids"], "value": {}}]}


def test_the_eval_lists_a_verifier_yes_on_an_unreliable_verdict_as_a_rescue_and_its_no_as_a_veto() -> None:
    # an older row carries `rescued: False` for this case; the report derives it from the verdicts
    yes = _row("a", same_part=UNRELIABLE, verifier={"same_part": True, "rescued": False})
    no = _row("b", same_part=UNRELIABLE, verifier={"same_part": False, "vetoed": False})
    assert yes.repaired and yes.verifier_rescued and not no.repaired and no.verifier_vetoed
    got = report.rule_lists([yes, no])
    assert [e["name"] for e in got["verifier_rescues"]] == ["fa"]
    assert [e["name"] for e in got["verifier_vetoes"]] == ["fb"]
    assert got["awaiting_verifier"] == []


# --------------------------------------------------------------------------- (2) change and report


def test_the_change_report_names_what_changed_sizes_and_deltas_and_the_verdict() -> None:
    sp = _sp(boss_mm=50.83)
    judgment = {"same_part": False, "decided_by": "verifier", "override": None, "confidence": 0.9,
                "verifier": {"reasons": ["The large through-hole has been filled in."],
                             "sites": [{"id": "S1", "same_part": False, "reason": "the ring is now a solid disk"}]}}
    rep = CR.build(same_part_row=sp, verifier_row=judgment, delivered=True, clean=True,
                   ops=["remove_small", "merge_sliver", "split_angle", "thicken_wall"], max_change_mm=13.7)
    assert rep["outcome"] == CR.DELIVERED_WITH_CHANGE
    kinds = {c["kind"]: c for c in rep["changes"]}
    assert kinds["removed_feature"]["count"] == 1 and kinds["removed_feature"]["largest_mm"] == 50.83
    assert kinds["removed_feature"]["over_limit"] == 1
    assert kinds["merged"]["count"] == 1 and kinds["thickened"]["count"] == 1
    assert "bookkeeping" not in kinds and "other" not in kinds          # a split is not a change the customer sees
    assert rep["size"]["delta_mm"] == [0.0, 0.0, -13.75]
    assert rep["volume"]["change"] == pytest.approx(0.08)
    assert rep["same_part"]["decided_by"] == "verifier" and rep["same_part"]["verifier_verdict"] == "not_same_part"
    assert any("bbox" in r for r in rep["same_part"]["metric_reasons"])
    assert "S1: the ring is now a solid disk" in rep["same_part"]["verifier_reasons"]

    lines = CR.plain_lines(rep)
    assert lines[0].startswith("Removed 1 small feature (about 50.8 mm across)")
    assert any(x.startswith("Thickened 1 thin wall") for x in lines)
    assert any("Overall size changed: Z 31.9 mm to 18.1 mm" == x for x in lines)
    assert any(x.startswith("Volume grew by 8") for x in lines)
    assert CR.plain_check(rep) == CR.CHANGED_TEXT
    assert CR.plain_reasons(rep) == ("The large through-hole has been filled in.", "the ring is now a solid disk")


def test_a_same_part_output_is_repaired_and_a_metric_decided_one_lists_no_verifier_reasons() -> None:
    rep = CR.build(same_part_row=_sp(), verifier_row=None, delivered=True, clean=True)
    # bbox z -43%: the metrics fail it and no verifier ran
    assert rep["outcome"] == CR.DELIVERED_WITH_CHANGE and rep["same_part"]["decided_by"] == "metrics"
    assert CR.plain_reasons(rep) == ()
    ok = CR.build(same_part_row={"verdict": "pass", "metrics": []}, verifier_row=None, delivered=True, clean=True)
    assert ok["outcome"] == CR.REPAIRED and CR.plain_check(ok) == CR.SAME_PART_TEXT
    assert CR.build(same_part_row=None, verifier_row=None, delivered=False, clean=False)["outcome"] == \
        CR.NOTHING_DELIVERED


def test_a_reason_that_names_internals_never_reaches_the_customer() -> None:
    rep = CR.build(same_part_row=_sp(), delivered=True, clean=True,
                   verifier_row={"same_part": False, "decided_by": "verifier",
                                 "verifier": {"reasons": ["union volume metric over threshold", "The fin is gone."]}})
    assert CR.plain_reasons(rep) == ("The fin is gone.",)


def test_a_clean_output_that_is_not_the_same_part_is_delivered_with_the_report_not_held() -> None:
    sp = SP.SamePartResult.from_row(_sp(boss_mm=50.83))
    rep = CR.build(same_part_row=sp.row(), verifier_row=None, delivered=True, clean=True, ops=["remove_small"])
    v = SimpleNamespace(clean=True, panel=(), faithful=None)
    out = R.from_v5(choice="meshing", input_verdict=SimpleNamespace(clean=False, panel=()), final_verdict=v,
                    delivered=True, history=(), matches=(), seconds=1.0, spend_usd=0.0, same_part=sp,
                    change_report=rep)
    # flagged and reported, never held back by the same-part flags alone
    assert R.SAME_PART_FAIL in out.flags and not out.needs_review and out.outcome == "repaired"
    assert out.changes and out.changes[0].startswith("Removed 1 small feature")
    assert out.check == CR.CHANGED_TEXT
    back = R.RepairResultV5.from_dict(out.to_dict())
    assert back.changes == out.changes and back.check == out.check

    from meshpipeline.pipeline.repair_result import section
    from meshpipeline.render.repair_report import repair_report_html

    sec = section({"repair_attempt": {"repair_result_v5": out.to_dict()}}, choice="meshing")
    assert sec["changes"] == list(out.changes) and sec["check"] == CR.CHANGED_TEXT
    page = repair_report_html(sec)
    assert "Changes made to your part" in page and "Final check" in page and "may be significant" in page


def test_a_change_past_the_auto_accept_threshold_still_waits_for_review() -> None:
    v = SimpleNamespace(clean=True, panel=(), faithful=SimpleNamespace(max_dev_mm=5.0))
    out = R.from_v5(choice="meshing", input_verdict=SimpleNamespace(clean=False, panel=()), final_verdict=v,
                    delivered=True, history=(), matches=(), seconds=1.0, spend_usd=0.0, auto_accept_mm=0.1)
    assert out.needs_review


def test_the_eval_table_reports_delivered_with_change_on_its_own_line() -> None:
    import subset_compare

    rows = [_row("a", same_part={"verdict": "pass", "metrics": []}),                       # repaired
            _row("b", same_part=_sp(boss_mm=50.83), verifier={"same_part": True}),         # verifier rescue
            _row("c", same_part=_sp(boss_mm=50.83), verifier={"same_part": False,
                                                              "verifier": {"reasons": ["hole filled"]}}),
            _row("d", clean=False, same_part=_sp(boss_mm=50.83))]                          # not clean: neither
    block = report.repaired_block(rows)
    assert block["repaired"] == 2 and block["delivered_with_reported_change"] == 1
    assert block["clean_but_not_same_part"] == 1                       # the older key, same count
    lists = report.rule_lists(rows)
    [entry] = lists["delivered_with_change"]
    assert entry["name"] == "fc" and entry["verifier_verdict"] == "not_same_part"
    assert entry["changes"][0]["kind"] == "removed_feature" and entry["changes"][0]["largest_mm"] == 50.83
    text = "\n".join(report.same_part_lines("REF", lists))
    assert "delivered with change: 1" in text and "removed_feature x1, largest 50.8 mm" in text
    assert "hole filled" in text

    side = {"label": "REF", "arm": "v5", "repaired": 2, "broken": 4, "repaired_old_rule": 3,
            "delivered_with_reported_change": 1, "clean_but_not_same_part": 1, "dev_input_clean": 0,
            "dev_unmeasured": {}, "needs_review": 0, "review_above_mm": 0.1, "deviation_mm": block["deviation_mm"],
            "clean_regressions": [], "clean_files": 0, "clean_unmeasured": {}, "clean_label_drift": [],
            "same_part": lists, "refused_rows": {}, "excluded_reasons": {}}
    md = subset_compare.markdown("t", side, {**side, "label": "BASE"}, [], 4)
    assert "| **repaired of broken** (clean + same part or verifier rescue) | **2 of 4** |" in md
    assert "| delivered with reported change (clean, same-part failed, verifier did not rescue) | 1 | 1 |" in md
    assert "clean but not the same part (not counted)" not in md


# --------------------------------------------------------------------------- no stage drops a clean candidate


def test_the_search_lets_a_clean_destroyed_state_displace_an_unclean_intact_best() -> None:
    src = (ROOT / "src/meshpipeline/cad/repair_v4/search.py").read_text()
    # the demotion of a destroyed state is skipped when it is clean and the best so far is not
    assert "clean_over_unclean = bool(child_rank[0]) and not bool(best_rank[0])" in src
    assert "if loss.destroyed and not clean_over_unclean and" in src


def test_the_delivery_gate_never_reads_the_same_part_signal() -> None:
    from meshpipeline.cad.repair_v4 import search as S

    good = SimpleNamespace(clean=True)
    stand_in = SimpleNamespace(changed=True, best="best-ws", best_verdict=good)
    lost = LossReport(measured=True, part_kept=0.01, volume_ratio=0.01)

    def score(v: Any) -> tuple:
        return (1, 4, 0.5, 0.0, 0) if v is good else (0, 1, 0.0, 0.0, 0)

    assert S.deliverable(stand_in, SimpleNamespace(clean=False), loss=lost, score_fn=score) == "best-ws"
