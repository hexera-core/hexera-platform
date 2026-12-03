"""NO RIGID MOVEMENT LIMIT (owner, 2026-11-29): no deviation refuses a repair; the least change wins; a change past
the auto-accept threshold goes to review; the eval's headline is repaired-of-broken without a deviation term."""

from __future__ import annotations

import math
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from meshpipeline.cad.repair_v4 import limits
from meshpipeline.cad.repair_v4.verdict.assemble import delivery_rank, least_change
from meshpipeline.cad.repair_v5 import loop as L
from meshpipeline.cad.repair_v5 import result as R
from meshpipeline.cad.repair_v5 import tournament as T
from meshpipeline.pipeline import repair_result as PR

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src/meshpipeline"


# --- one definition, and no bound -------------------------------------------------------------------------------


def test_there_is_no_fidelity_bound_and_the_slip_size_is_defined_once() -> None:
    assert not hasattr(limits, "fidelity_bound") and not hasattr(limits, "FIDELITY_ABS_MM")
    assert limits.coincidence_tolerance(50.0) == pytest.approx(0.05)
    assert limits.coincidence_tolerance(5000.0) == pytest.approx(0.1)
    # nobody retypes min(0.1, 1e-3 x diagonal) any more: every former copy reads `limits.coincidence_tolerance`
    retyped = re.compile(r"min\(\s*0\.1\s*,\s*(?:1e-3|0\.001)\s*\*")
    for rel in ("cad/repair_v4/body_kernel.py", "cad/repair_v4/ops/faces.py", "cad/repair_v4/ops/edges.py",
                "cad/repair_v4/ops/shells.py", "cad/repair_v4/verdict/faithful_kernel.py",
                "cad/repair_v5/conformal.py", "cad/repair_v5/crossing.py", "cad/repair_v5/facet_local.py"):
        text = (SRC / rel).read_text()
        assert not retyped.search(text), rel
        assert "fidelity_bound(" not in text, rel
        assert "coincidence_tolerance" in text, rel


def test_layer_3_has_no_deviation_reason() -> None:
    text = (SRC / "cad/repair_v4/verdict/faithful_kernel.py").read_text()
    assert 'reasons.append("deviation_exceeds_bound")' not in text


def test_the_auto_accept_threshold_stays_at_a_tenth_of_a_millimetre() -> None:
    assert limits.AUTO_ACCEPT_MM == 0.1


# --- review, not refusal (the product) --------------------------------------------------------------------------


def _verdict(clean: bool = True, dev: float | None = 0.01, vol: float | None = 1.0, bbox: float | None = 1.0,
             passes: int = 4) -> SimpleNamespace:
    panel = [SimpleNamespace(status="pass" if k < passes else "fail") for k in range(4)]
    faithful = SimpleNamespace(max_dev_mm=dev, bound_mm=0.1, volume_ratio=vol, bbox_ratio=bbox)
    return SimpleNamespace(clean=clean, panel=panel, faithful=faithful)


def _run(final: SimpleNamespace, auto_accept_mm: float | None = None) -> R.RepairResultV5:
    return R.from_v5(choice="meshing", input_verdict=_verdict(False, passes=1), final_verdict=final, delivered=True,
                     history=(), matches=(), seconds=1.0, spend_usd=0.0, auto_accept_mm=auto_accept_mm)


def test_a_clean_repair_that_moved_the_part_a_metre_is_delivered_and_waits_for_review() -> None:
    out = _run(_verdict(dev=1000.0))
    assert out.outcome == "repaired" and out.max_change_mm == 1000.0
    assert out.allowed_change_mm == limits.AUTO_ACCEPT_MM
    assert out.needs_review and not out.auto_accepted
    d = out.to_dict()
    assert PR.needs_review(d) and PR.review_items(d)


def test_a_change_under_the_threshold_is_auto_accepted_and_a_declared_threshold_is_carried() -> None:
    small = _run(_verdict(dev=0.05))
    assert small.auto_accepted and not small.needs_review and small.allowed_change_mm == 0.1
    declared = _run(_verdict(dev=0.4), auto_accept_mm=0.5)
    assert declared.allowed_change_mm == 0.5 and declared.auto_accepted
    assert not PR.needs_review(declared.to_dict())


def test_a_volume_or_size_change_past_the_gaming_limits_is_a_review_flag_never_a_refusal() -> None:
    for final in (_verdict(dev=0.0, vol=0.5), _verdict(dev=0.0, bbox=0.8)):
        out = _run(final)
        assert out.outcome == "repaired" and out.flags and out.needs_review


# --- the least change wins ---------------------------------------------------------------------------------------


def test_least_change_orders_deviation_then_volume_then_size_and_unmeasured_last() -> None:
    assert least_change(_verdict(dev=0.2)) < least_change(_verdict(dev=3.0))
    assert least_change(_verdict(dev=0.2, vol=1.01)) < least_change(_verdict(dev=0.2, vol=1.2))
    assert least_change(_verdict(dev=0.2, bbox=0.99)) < least_change(_verdict(dev=0.2, bbox=0.9))
    assert least_change(_verdict(dev=None))[0] == math.inf
    assert least_change(SimpleNamespace(faithful=None)) == (math.inf,) * 3


def test_between_two_clean_states_the_smaller_change_wins_whatever_the_score() -> None:
    big, small = _verdict(dev=40.0), _verdict(dev=0.3)
    # the big one scores better (higher SICN), and still loses: the score only breaks a tie in change
    assert delivery_rank(small, (1, 4, 0.2, -0.3, 0)) > delivery_rank(big, (1, 4, 0.9, -40.0, 0))
    # clean beats unclean whatever the change
    assert delivery_rank(big, (1, 4, 0.1, -40.0, 0)) > delivery_rank(_verdict(False, dev=0.0), (1, 3, 0.9, 0.0, 0))
    # two unclean states: the score alone, as before
    a, b = _verdict(False, dev=9.0), _verdict(False, dev=0.0)
    assert delivery_rank(a, (1, 3, 0.5, -9.0, 0)) > delivery_rank(b, (1, 2, 0.5, 0.0, 0))


def test_v5_keeps_the_clean_state_that_moved_the_part_least() -> None:
    judge = SimpleNamespace(score=lambda v: (1, 4, 0.5, -v.faithful.max_dev_mm, 0))
    assert L._rank(judge, _verdict(dev=0.5)) > L._rank(judge, _verdict(dev=12.0))


def test_the_tournament_ranks_the_smaller_deviation_above_the_rule_seed() -> None:
    def run(dev: float, seed: bool) -> SimpleNamespace:
        return SimpleNamespace(gone=True, new_hard=False, entrant=SimpleNamespace(seed=seed, repair=("op",)),
                               match=SimpleNamespace(deviation_mm=dev, volume_change=0.0))
    seed, other = run(2.0, True), run(0.2, False)
    assert min([(T.Tournament._rank(seed, 0), "seed"), (T.Tournament._rank(other, 1), "other")])[1] == "other"
    # the seed still wins a TIE in change
    assert min([(T.Tournament._rank(run(0.2, True), 1), "seed"), (T.Tournament._rank(other, 0), "other")])[1] == "seed"


def test_the_search_picks_its_best_state_by_delivery_rank() -> None:
    text = (SRC / "cad/repair_v4/search.py").read_text()
    assert "child_rank = delivery_rank(child.verdict, child.score)" in text
    assert "if child_rank > best_rank or (best_bad and not loss.destroyed):" in text


# --- the eval ------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def report():  # noqa: ANN201
    sys.path.insert(0, str(ROOT / "devtools/validation/v4_eval"))
    import report as rep  # noqa: PLC0415

    return rep


def _row(report, *, in_clean: bool = False, valid: bool = True, passes: int = 4, dev: float | None = 0.5,
         vol: float | None = 1.0, bbox: float | None = 1.0, faithful_ok: bool = False):  # noqa: ANN001, ANN202
    return report.ArmRow("f", "0" * 64, "abc_fail", "v5", False, 0.0, 1.0, in_clean=in_clean, out_valid=valid,
                         out_panel_passes=passes, panel_size=4, out_faithful_ok=faithful_ok, out_max_dev_mm=dev,
                         out_volume_ratio=vol, out_bbox_ratio=bbox)


def test_repaired_is_broken_in_clean_out_and_not_gaming_flagged_with_no_deviation_term(report) -> None:  # noqa: ANN001
    assert _row(report, dev=800.0, faithful_ok=False).repaired             # a metre-scale move still counts
    assert not _row(report, in_clean=True).repaired                        # clean on input: not in the headline
    assert not _row(report, passes=3).repaired and not _row(report, valid=False).repaired
    flagged = _row(report, vol=0.5)
    assert flagged.clean and flagged.gaming_flagged and not flagged.repaired


def test_the_headline_block_counts_flags_review_and_the_deviation_spread(report) -> None:  # noqa: ANN001
    rows = [_row(report, dev=0.05), _row(report, dev=0.85), _row(report, dev=1200.0), _row(report, bbox=0.5),
            _row(report, passes=2), _row(report, in_clean=True, dev=0.0)]
    b = report.repaired_block(rows)
    assert b["headline"] == "repaired 3 of 5 broken"
    assert (b["clean_but_gaming_flagged"], b["needs_review"]) == (1, 2)
    assert b["deviation_mm"]["buckets"]["<= 0.1"] == 1 and b["deviation_mm"]["buckets"]["> 1000"] == 1
    assert b["deviation_mm"]["max"] == 1200.0
