# Responsibility: the v5 eval row's model USD is the file's real ledger spend, never a double count of the agent and
#                 describe spend the search proposer's cumulative figure already holds (a row over the arm's per-file
#                 ceiling makes report.py refuse the WHOLE shard).
# Boundaries: hermetic; a real in-memory WaveLedger, no model calls, no OCP.
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from meshpipeline.cad.repair_v4.model_ledger import WaveLedger


def _arms():
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "devtools/validation/v4_eval"))
    import arms

    return arms


def _spend(ledger: WaveLedger, file_id: str, usd: float, kind: str) -> None:
    adm = ledger.admit(file_id, usd, file_ceiling_usd=10.0)
    assert adm.ok
    ledger.settle(adm.reservation, file_id=file_id, job_id="j", provider="openai", model="m", input_tokens=1,
                  cached_input_tokens=0, output_tokens=1, cost_usd=usd, kind=kind)


def test_the_row_counts_agent_and_describe_once() -> None:
    """The standing run's shape: the agent spent $0.37 in the tournament, then the fallback's proposer reported the
    ledger's cumulative $0.87 (agent included), then the verifier spent $0.12. The row is $0.99, not $1.36."""
    arms = _arms()
    ledger = WaveLedger.for_file(10.0)
    before = arms._file_spent_or_none(ledger, "sha")
    _spend(ledger, "sha", 0.37, "v5_agent")
    _spend(ledger, "sha", 0.50, "repair_v4_propose")
    fallback_seen = ledger.file_spent_usd("sha")          # what proposer.result()["spent_usd"] reports
    _spend(ledger, "sha", 0.12, "v5_verifier")
    after = arms._file_spent_or_none(ledger, "sha")
    assert before is not None and after is not None
    total, fallback = arms._v5_spend(ledger_usd=after - before, fallback_seen=fallback_seen, agent=0.37,
                                     describe=0.0, verifier=0.12)
    assert total == pytest.approx(0.99) and fallback == pytest.approx(0.50)


def test_other_files_on_the_ledger_do_not_count() -> None:
    arms = _arms()
    ledger = WaveLedger.for_file(10.0)
    _spend(ledger, "other", 3.0, "repair_v4_propose")
    _spend(ledger, "sha", 0.25, "v5_agent")
    total, fallback = arms._v5_spend(ledger_usd=arms._file_spent_or_none(ledger, "sha"), fallback_seen=0.25,
                                     agent=0.25, describe=0.0, verifier=0.0)
    assert total == pytest.approx(0.25) and fallback == pytest.approx(0.0)


def test_no_ledger_falls_back_to_the_spenders_own_counts() -> None:
    arms = _arms()
    assert arms._file_spent_or_none(None, "sha") is None
    assert arms._file_spent_or_none(object(), "sha") is None
    total, fallback = arms._v5_spend(ledger_usd=None, fallback_seen=0.4, agent=0.1, describe=0.05, verifier=0.2)
    assert total == pytest.approx(0.75) and fallback == pytest.approx(0.4)
