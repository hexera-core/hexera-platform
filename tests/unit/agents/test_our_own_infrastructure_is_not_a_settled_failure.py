# Responsibility: the no-progress detector must not stop a ladder over our own infrastructure.
# Boundaries: `agents/builder/no_progress` only; no pipeline run and no model calls.
# Collaborates with: `contracts/failure_cause` for the cause vocabulary, which this detector defers
# to rather than keeping a second one.
"""Job 7bcc9b42-e4fd-4397-9717-9b92d53697ee ended at attempt 2 of 5 with `reviewer bypassed`,
having built a perfect mesh twice.

WHAT HAPPENED: both attempts lost their VM to `cloud_run_client`'s 1,200 s silence rule, both at
gate `finalize` with cause `run_infrastructure`. The no-progress detector saw the same gate rejecting
the same way twice and ended the run as settled. It was not settled: the mesh was finished and
checkMesh'd on the disk of a machine our own worker had just deleted, three runs in a row.

The detector's premise is that identical inputs bought an identical rejection, so another attempt
re-buys it. That is true of a plan or a geometry, which are deterministic. It is false of a machine
going away: the inputs are identical and the outcome is not, because the next attempt gets a
different machine. `engine_fallback` had already decided correctly to stay on the engine and try
again, so this detector was the only thing in the system that disagreed.

What these tests must NOT do is disable the detector. It exists because the combining-wye burned
four attempts and four Cloud Run meshes on a byte-identical zero-faces rejection no re-plan could
fix, so the deterministic case is pinned here too.
"""
from __future__ import annotations

import json

from meshpipeline.agents.builder import no_progress
from meshpipeline.contracts.failure_cause import FailureCause

_RECORD = ".last_failure.json"


def _state(cause: str, *, gate: str = "finalize", summary: str = "gone: a VM stopped answering",
           section: str = "MESH") -> dict:
    """The state the builder's guard reads on a retry.

    `failed_gate` is the key the CLASSIFIER writes, not `gate`: a previous reader of this area used
    `gate`, always got None, and the detector silently never fired at all.
    """
    return {
        "classifier_result": {"failed_gate": gate, "section": section, "summary": summary},
        "executor_failure_cause": cause,
        "executor_success": False,
    }


# ------------------------------------------------------------------- the run that should not have ended

def test_an_infrastructure_failure_is_never_a_no_progress_signature():
    """THE REGRESSION. This returned a signature, and the second one ended the run."""
    assert no_progress.failure_signature(
        _state(FailureCause.RUN_INFRASTRUCTURE.value)) is None


def test_two_identical_infrastructure_failures_do_not_stop_the_ladder(tmp_path):
    """End to end over the real record on disk: attempt 2 must not read attempt 1 as settled."""
    a1 = tmp_path / "attempt_1"
    a2 = tmp_path / "attempt_2"
    a1.mkdir()
    a2.mkdir()

    st = _state(FailureCause.RUN_INFRASTRUCTURE.value)
    sig1 = no_progress.failure_signature(st)
    no_progress.record_failure(a1, sig1)

    sig2 = no_progress.failure_signature(st)
    assert no_progress.repeats_previous(a2, sig2) is False, (
        "a second lost machine is not a settled failure; the next attempt gets a different machine")
    assert not (a1 / _RECORD).exists(), "nothing to record when there is no signature"


# ---------------------------------------------------------- and the detector still does its real job

def test_a_deterministic_rejection_twice_still_stops_the_ladder(tmp_path):
    """THE OTHER HALF, and the reason the detector exists. The combining-wye burned four meshes."""
    a1 = tmp_path / "attempt_1"
    a2 = tmp_path / "attempt_2"
    a1.mkdir()
    a2.mkdir()

    st = _state(FailureCause.NOT_SOLVABLE.value, gate="solvability",
                summary="zero faces on the combining wye")
    sig1 = no_progress.failure_signature(st)
    assert sig1 is not None, "a deterministic gate rejection must still be identified"
    no_progress.record_failure(a1, sig1)
    assert json.loads((a1 / _RECORD).read_text()) == sig1

    assert no_progress.repeats_previous(a2, no_progress.failure_signature(st)) is True, (
        "an identical deterministic rejection must still halt the ladder")


def test_a_different_deterministic_failure_is_progress(tmp_path):
    a1 = tmp_path / "attempt_1"
    a2 = tmp_path / "attempt_2"
    a1.mkdir()
    a2.mkdir()

    no_progress.record_failure(a1, no_progress.failure_signature(
        _state(FailureCause.NOT_SOLVABLE.value, gate="solvability", summary="zero faces")))
    moved = no_progress.failure_signature(
        _state(FailureCause.UNDER_RESOLVED.value, gate="resolution", summary="2.1 cells across"))

    assert no_progress.repeats_previous(a2, moved) is False


def test_a_reviewer_retry_still_carries_no_signature():
    """Unchanged behaviour, pinned: reviewer-driven iteration is productive and never stopped here."""
    assert no_progress.failure_signature({"classifier_result": {}}) is None
    assert no_progress.failure_signature({}) is None


def test_the_gate_alone_does_not_decide_the_cause():
    """`finalize` maps to ENGINE_CRASHED in SEAM_CAUSES, but the executor recorded
    RUN_INFRASTRUCTURE. The gate does not carry what actually failed, so the cause is read
    explicitly - that distinction is the whole fix."""
    assert no_progress.failure_signature(
        _state(FailureCause.ENGINE_CRASHED.value, gate="finalize")) is not None
    assert no_progress.failure_signature(
        _state(FailureCause.RUN_INFRASTRUCTURE.value, gate="finalize")) is None
