# Responsibility: Verify a replacement generation collects a predecessor's finished mesh instead of meshing the same payload again.
# Boundaries: the real ClaimingMeshExecutor decision; the claim repository and the provider are doubles.
#
# MEASURED, JOB 93e92d71 (2026-12-13). Generation 1 meshed the customer's cold plate on a
# n2-highmem-32 for 2 h 32 min and uploaded a 5.05 GiB output with rc 0 - both regions
# checkMesh-clean, the interface conformal to 6.6e-16 - and the worker collecting it died on a
# SIGSEGV. The replacement arrived as generation 2, could not see its predecessor's namespace,
# meshed the SAME payload_digest on a second VM for another 2 h 32 min, and was thrown away the
# same way. Five hours of meshing, two finished meshes, nothing delivered - and the customer was
# told "the machine running this job stopped before it finished", which no machine did.
#
# The operation key carries the generation on purpose (native_submission_repository.operation_key),
# and persistence/lease.claim_execution raises that generation whenever a DIFFERENT execution takes
# over. A worker whose child died is always a different execution, so the same-key recovery that
# already existed could never fire for the case it was written for.
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from meshpipeline.application.native_submission import ClaimingMeshExecutor
from meshpipeline.persistence.repositories.native_submission_repository import (
    NATIVE_MESH_SUBMISSION,
    ClaimOutcome,
    ClaimResult,
    Disposition,
    operation_key,
)

PRIOR_KEY = "4296a452f6ec74ef9ce481a472d7f0591c91c9d1aeb3907a8a9d937006568ccf"


class _Provider:
    """The Cloud Run executor's shape: it meshes, it collects, and it can say whether a given
    operation's exchange still holds a finished mesh."""

    def __init__(self, *, waiting: set[str] | None = None) -> None:
        self.meshed: list[str] = []
        self.collected: list[str] = []
        self._waiting = waiting or set()

    def run(self, workspace, *, engine, timeout, operation_key):
        self.meshed.append(operation_key)
        return {"rc": 0, "provider_reference": "projects/p/locations/l/operations/x"}

    def collect(self, workspace, *, engine, timeout, operation_key):
        self.collected.append(operation_key)
        return {"rc": 0, "outcome": "ok", "collected": True}

    def finished_mesh_waiting(self, operation_key) -> bool:
        return operation_key in self._waiting


@pytest.fixture
def owned(monkeypatch, tmp_path):
    """A workspace with an owning generation, and the claim repository standing in for postgres."""
    from meshpipeline.application import execution_fence
    from meshpipeline.persistence.repositories import native_submission_repository as claims

    def _make(*, generation: int, priors: list[str]):
        # the repository answers (key, generation) pairs so the reuse log can name
        # the predecessor GENERATION rather than a truncated operation key
        pairs = [(k, 1) for k in priors]
        ws = tmp_path / f"generation_{generation}" / "attempt_1"
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "plan.json").write_text("{}")
        own = SimpleNamespace(job_id=uuid.uuid4(), execution_generation=generation,
                              worker_token="tok")
        monkeypatch.setattr(execution_fence, "current_ownership", lambda: own)
        monkeypatch.setattr(claims, "claim",
                            lambda **kw: ClaimOutcome(
                                ClaimResult.acquired,
                                operation_key(kw["job_id"], kw["execution_generation"],
                                              kw["semantic_operation"]),
                                Disposition.claimed))
        monkeypatch.setattr(claims, "mark_accepted", lambda **kw: None)
        monkeypatch.setattr(claims, "mark_indeterminate", lambda **kw: None)
        asked: dict = {}

        def _priors(**kw):
            asked.update(kw)
            return list(pairs)

        monkeypatch.setattr(claims, "prior_identical_operations", _priors)
        return ws, own, asked

    return _make


def test_a_finished_predecessor_is_collected_instead_of_meshed_again(owned):
    ws, own, asked = owned(generation=2, priors=[PRIOR_KEY])
    provider = _Provider(waiting={PRIOR_KEY})

    result = ClaimingMeshExecutor(provider).run(ws, engine="bodyfit", timeout=60)

    assert provider.meshed == [], (
        "generation 2 meshed a payload its predecessor had already finished - this is the "
        "2 h 32 min job 93e92d71 paid twice for")
    assert provider.collected == [PRIOR_KEY], provider.collected
    assert result.get("collected") is True
    # and it asked the right question: same job, same engine, same payload, earlier generations
    assert asked["job_id"] == own.job_id
    assert asked["execution_generation"] == 2
    assert asked["engine"] == "bodyfit"
    assert asked["semantic_operation"] == f"{NATIVE_MESH_SUBMISSION}:attempt_1"
    assert asked["payload_digest"]


def test_a_predecessor_with_nothing_waiting_is_meshed_as_before(owned):
    """THE DEFAULT PATH IS UNCHANGED. A prior generation whose exchange holds no finished mesh -
    it failed, or was cleaned up, or never got that far - submits exactly as it always did."""
    ws, _own, _asked = owned(generation=2, priors=[PRIOR_KEY])
    provider = _Provider(waiting=set())          # the predecessor has nothing to collect

    ClaimingMeshExecutor(provider).run(ws, engine="bodyfit", timeout=60)

    assert provider.collected == []
    assert provider.meshed, "a generation with no collectable predecessor must still mesh"


def test_the_first_generation_never_looks_for_a_predecessor(owned):
    """Generation 1 has none by construction, and asking postgres on every first dispatch would
    be a query that can only ever answer nothing."""
    ws, _own, asked = owned(generation=1, priors=[PRIOR_KEY])
    provider = _Provider(waiting={PRIOR_KEY})

    ClaimingMeshExecutor(provider).run(ws, engine="bodyfit", timeout=60)

    assert asked == {}, "generation 1 asked for predecessors it cannot have"
    assert provider.meshed, "generation 1 must mesh"
    assert provider.collected == []


def test_a_repository_that_cannot_answer_is_not_a_blocked_run(owned, monkeypatch):
    """IT IS NEVER A REASON NOT TO MESH. This is an optimisation over a correct path; a postgres
    it cannot reach must leave the run submitting, not stop it."""
    from meshpipeline.persistence.repositories import native_submission_repository as claims

    ws, _own, _asked = owned(generation=2, priors=[PRIOR_KEY])

    def _boom(**kw):
        raise RuntimeError("postgres is unreachable")

    monkeypatch.setattr(claims, "prior_identical_operations", _boom)
    provider = _Provider(waiting={PRIOR_KEY})

    ClaimingMeshExecutor(provider).run(ws, engine="bodyfit", timeout=60)

    assert provider.meshed, "a lookup failure stopped a run it was only meant to speed up"


def test_an_executor_that_cannot_collect_is_left_alone(owned):
    """A local or test executor with no `collect`/`finished_mesh_waiting` must not be asked for
    one - the check degrades to submitting, as every other step here does."""
    ws, _own, asked = owned(generation=2, priors=[PRIOR_KEY])

    class _Bare:
        def __init__(self):
            self.meshed = []

        def run(self, workspace, *, engine, timeout, operation_key):
            self.meshed.append(operation_key)
            return {"rc": 0, "provider_reference": "projects/p/locations/l/operations/x"}

    provider = _Bare()
    ClaimingMeshExecutor(provider).run(ws, engine="bodyfit", timeout=60)

    assert asked == {}
    assert provider.meshed
