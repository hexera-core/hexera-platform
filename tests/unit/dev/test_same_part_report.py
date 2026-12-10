"""report.py under CRS rules 3 and 7: every row scored under the old and the new rule, and repair gains, rule-flips,
verifier rescues and verifier vetoes counted apart (plan 2026-12-02, section 3 tests)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from meshpipeline.cad.repair_v4.loss import LossReport
from meshpipeline.cad.repair_v4.verdict import same_part as SP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "devtools/validation/v4_eval"))
import report  # noqa: E402


def _sp(verdict_volume: float = 1.0, *, boss_mm: float | None = None) -> dict[str, Any]:
    from types import SimpleNamespace

    faithful = SimpleNamespace(bodies_before=1, bodies_after=1, volume_ratio=verdict_volume,
                               extent_before_mm=[100.0, 50.0, 20.0], extent_after_mm=[100.0, 50.0, 20.0])
    history = []
    if boss_mm is not None:
        history.append({"op": "defeature", "params": {SP.REMOVED_SIZES: [{"id": "g0", "diag_mm": boss_mm}]},
                        "modified": {}, "generated": {}, "removed": []})
    loss = LossReport(measured=True, part_kept=1.0, volume_ratio=verdict_volume)
    return SP.same_part(faithful, loss, history).row()


def _row(sha: str, *, clean: bool = True, vol: float = 1.0, same_part: dict | None = None,
         verifier: dict | None = None, in_clean: bool = False) -> report.ArmRow:
    return report.ArmRow(f"f{sha}", sha * 64, "abc_fail", "v5", False, 0.0, 1.0, in_clean=in_clean, out_valid=True,
                         out_panel_passes=4 if clean else 2, panel_size=4, out_max_dev_mm=0.2, out_volume_ratio=vol,
                         out_bbox_ratio=1.0, out_bodies_before=1, out_bodies_after=1, same_part=same_part,
                         verifier=verifier)


def test_every_row_is_scored_under_both_rules() -> None:
    # volume -28%: a gaming flag under the old rule (25%), the same part under the new one (30%)
    r = _row("a", vol=0.72, same_part=_sp(0.72))
    assert not r.repaired_v0 and r.repaired
    # a 5 mm boss removed: no gaming flag, but not the same part
    boss = _row("b", same_part=_sp(boss_mm=5.0))
    assert boss.repaired_v0 and not boss.repaired


def test_the_verifier_wins_both_ways_and_unreliable_waits_for_it() -> None:
    rescued = _row("c", same_part=_sp(boss_mm=5.0), verifier={"same_part": True})
    vetoed = _row("d", same_part=_sp(), verifier={"verdict": "not_same_part"})
    assert rescued.repaired and not vetoed.repaired
    # an old row with no same_part and no history: re-scored, unreliable, counted provisionally and listed
    old = _row("e")
    assert old.same_part_metric == "unreliable" and old.repaired


def test_gains_flips_rescues_and_vetoes_are_counted_separately() -> None:
    rows = [
        _row("a", vol=0.72, same_part=_sp(0.72)),                                 # rule-flip: now repaired
        _row("b", same_part=_sp(boss_mm=5.0)),                                    # rule-flip: no longer repaired
        _row("c", same_part=_sp(boss_mm=5.0), verifier={"same_part": True}),      # verifier rescue (no flip)
        _row("d", same_part=_sp(), verifier={"same_part": False}),                # verifier veto (a flip too)
        _row("e", same_part=_sp()),                                               # a repair gain over the baseline
        _row("f", clean=False, same_part=_sp()),                                  # not clean: in no list
    ]
    base = {r.sha256: r for r in [_row("e", clean=False), _row("a", clean=False), _row("c", clean=False)]}
    got = report.rule_lists(rows, baseline=base)
    names = {k: sorted(e["name"] for e in got[k]) for k in ("repair_gains", "rule_flips", "verifier_rescues",
                                                              "verifier_vetoes")}
    assert names == {"repair_gains": ["fc", "fe"], "rule_flips": ["fa", "fb", "fd"],
                     "verifier_rescues": ["fc"], "verifier_vetoes": ["fd"]}
    assert (got["repaired_new_rule"], got["repaired_old_rule"], got["broken"]) == (3, 4, 6)
    flip = next(e for e in got["rule_flips"] if e["name"] == "fa")
    assert flip["direction"] == "now_repaired"
    assert report.rule_lists(rows)["repair_gains"] is None    # no baseline, no gains


def test_the_headline_drops_gaming_and_keeps_max_dev() -> None:
    b = report.repaired_block([_row("a", vol=0.72, same_part=_sp(0.72)), _row("b", same_part=_sp(boss_mm=5.0))])
    assert b["headline"] == "repaired 1 of 2 broken"
    assert (b["repaired_old_rule"], b["clean_but_not_same_part"]) == (1, 1)
    assert b["deviation_mm"]["max"] == 0.2


def test_rotation_swaps_are_listed() -> None:
    rot = report.rotations_of({"rotations": [{"out": "a" * 64, "in": "b" * 64, "at": "iter 2", "why": "overfit"}]})
    lines = report.rotations_lines(rot)
    assert "aaaaaaaaaaaa" in lines[2] and "overfit" in lines[2]
    assert report.rotations_lines([]) == ["standing-set rotation swaps: none"]


@pytest.mark.parametrize("v", [None, {}, {"verdict": "maybe"}])
def test_an_absent_or_unreadable_verifier_is_none(v: dict | None) -> None:
    assert report.verifier_says(v) is None


def test_the_verifier_field_carries_its_own_rescue_veto_confidence_and_cost() -> None:
    v = {"verdict": "same", "confidence": 0.8, "rescued": True, "vetoed": False, "cost_usd": 0.4}
    r = _row("g", same_part=_sp(boss_mm=5.0), verifier=v)
    got = report.rule_lists([r])
    assert [e["name"] for e in got["verifier_rescues"]] == ["fg"]
    assert got["verifier_rescues"][0]["confidence"] == 0.8 and got["verifier_rescues"][0]["cost_usd"] == 0.4
    assert r.repaired


def test_a_verdict_parked_in_triage_is_still_read() -> None:
    import dataclasses

    r = dataclasses.replace(_row("h", same_part=_sp()), triage={"v5": {"verifier": {"verdict": "not_same_part"}}})
    assert r.verifier_same_part is False and r.verifier_vetoed and not r.repaired
