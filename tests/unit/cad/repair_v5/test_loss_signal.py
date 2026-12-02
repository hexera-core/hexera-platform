"""CRS rule 3: the destroyed-part thresholds are a SIGNAL - the tournament demotes, the result flags, nothing refuses."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from meshpipeline.cad.repair_v4 import loss as LS
from meshpipeline.cad.repair_v4.verdict.same_part import same_part
from meshpipeline.cad.repair_v5 import result as R
from meshpipeline.cad.repair_v5 import tournament as T


def _ws() -> SimpleNamespace:
    return SimpleNamespace(original="in.brep", brep_path="out.brep")


def test_the_heat_guard_passes_a_destroyed_candidate_on_with_the_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    destroyed = LS.LossReport(measured=True, part_kept=0.01, volume_ratio=0.01)
    monkeypatch.setattr(LS, "check_loss", lambda *a, **k: destroyed)
    got = T.loss_guard(None, _ws(), _ws())
    assert got.refused is None and got.destroyed and "part_volume_lost" in got.destroyed


def test_the_heat_guard_still_refuses_an_inside_out_output(monkeypatch: pytest.MonkeyPatch) -> None:
    inverted = LS.LossReport(measured=True, part_kept=1.0, volume_ratio=1.0, detail={"inverted": {"output": 1}})
    monkeypatch.setattr(LS, "check_loss", lambda *a, **k: inverted)
    assert T.loss_guard(None, _ws(), _ws()).refused.startswith("inside_out")


def test_a_destroyed_candidate_ranks_below_every_intact_one() -> None:
    def run(destroyed: str | None, gone: bool) -> SimpleNamespace:
        return SimpleNamespace(gone=gone, new_hard=False, entrant=SimpleNamespace(seed=False, repair=("op",)),
                               match=SimpleNamespace(deviation_mm=0.0, volume_change=0.0, destroyed=destroyed))

    ranked = sorted([(run("part_volume_lost", True), 0), (run(None, False), 1)], key=lambda x: T.Tournament._rank(*x))
    assert ranked[0][1] == 1     # the intact candidate that did not clear the defect still outranks the fragment


def test_a_delivered_destroyed_part_is_flagged_for_review() -> None:
    lost = LS.LossReport(measured=True, part_kept=0.01, volume_ratio=0.01)
    sp = same_part(None, lost, [{"op": "defeature", "params": {}}])
    v = SimpleNamespace(clean=True, panel=(), faithful=None)
    out = R.from_v5(choice="meshing", input_verdict=SimpleNamespace(clean=False, panel=()), final_verdict=v,
                    delivered=True, history=(), matches=(), seconds=1.0, spend_usd=0.0, same_part=sp)
    assert {R.SAME_PART_FAIL, R.PART_DESTROYED} <= set(out.flags) and out.needs_review
