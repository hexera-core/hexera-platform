# Responsibility: Verify a claim whose worker process died is ended for that claim only, lands where the reaper picks it up at once, and can never run twice.
# Boundaries: persistence/lease.end_lost_claim and the claim/heartbeat that follow it, over an in-memory row; runtime/lost_worker's order of work.
"""dev, 3 Dec: the worker process died mid-review and its job sat "running" for forty minutes, until
its lease had lapsed for a whole further lease. The lease keeper now ends the dead claim at once."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import meshpipeline.settings.runtime as rtcfg
from meshpipeline.persistence import lease as lease_mod
from meshpipeline.persistence.lease import ClaimResult, ExecutionOwnership, LeaseRepository
from meshpipeline.persistence.models import JobStatus

NOW = datetime(2026, 12, 3, 1, 51, 17, tzinfo=UTC)
LEASE = int(rtcfg.WORKER_LEASE_SECONDS)


class _Db:
    """One job row, handed back to every locked read, as the database would under its lock."""

    def __init__(self, row):
        self.row = row
        self.flushed = 0

    async def execute(self, _stmt):
        return SimpleNamespace(scalar_one_or_none=lambda: self.row)

    async def flush(self):
        self.flushed += 1


class _Fence:
    def __init__(self):
        self.order: list[str] = []
        self.revoked: list[str] = []

    def fingerprint(self, job_id, generation, token):
        return f"{job_id}:{generation}:{token}"

    def revoke(self, job_id, value):
        self.order.append("revoke")
        self.revoked.append(value)
        return True

    def refresh(self, *a):
        return True

    def heal(self, *a):
        return True


@pytest.fixture
def fence(monkeypatch):
    f = _Fence()
    monkeypatch.setattr(lease_mod, "_fence_ops", lambda: f)
    return f


def _claimed():
    own = ExecutionOwnership(job_id=uuid.uuid4(), execution_generation=1, worker_token=uuid.uuid4(),
                             backend="celery", pipeline_deadline_at=NOW + timedelta(hours=5))
    row = SimpleNamespace(
        id=own.job_id, status=JobStatus.running, execution_generation=1,
        active_worker_token=own.worker_token, execution_claim_epoch=1, owning_backend="celery",
        pipeline_execution_id=str(own.job_id), lease_acquired_at=NOW - timedelta(minutes=5),
        lease_heartbeat_at=NOW - timedelta(seconds=30),
        lease_expires_at=NOW + timedelta(seconds=LEASE - 30), started_at=NOW - timedelta(minutes=5),
        pipeline_deadline_at=NOW + timedelta(hours=5), updated_at=NOW - timedelta(seconds=30))
    return own, row


async def test_the_dead_claim_is_ended_as_the_reaper_would_find_it_a_lease_later(fence):
    own, row = _claimed()
    assert await LeaseRepository().end_lost_claim(_Db(row), own, now=NOW) is True
    # the lease is dated as lapsed a whole lease ago: the reaper's next sweep selects it at once
    assert row.lease_expires_at < NOW - timedelta(seconds=LEASE)
    from meshpipeline.application.maintenance import cleanup
    sql = str(cleanup.stalled_jobs_clause(NOW).compile())
    assert "simulation_jobs.lease_expires_at <" in sql
    # what the job becomes is the reaper's: status and token are left as they were
    assert row.status == JobStatus.running and row.active_worker_token == own.worker_token
    # the mirror goes first, while the claim is still this one
    assert fence.revoked == [fence.fingerprint(str(own.job_id), 1, own.worker_token)]


@pytest.mark.parametrize("why, change", [
    ("a newer worker holds it", {"execution_generation": 2, "active_worker_token": uuid.uuid4()}),
    ("another token holds it", {"active_worker_token": uuid.uuid4()}),
    ("it already succeeded", {"status": JobStatus.succeeded}),
    ("it was cancelled", {"status": JobStatus.cancelled}),
    ("it was handed back", {"status": JobStatus.pending, "active_worker_token": None}),
])
async def test_a_claim_that_is_no_longer_this_one_is_never_touched(fence, why, change):
    own, row = _claimed()
    for k, v in change.items():
        setattr(row, k, v)
    before = dict(vars(row))
    assert await LeaseRepository().end_lost_claim(_Db(row), own, now=NOW) is False, why
    assert vars(row) == before and fence.revoked == []


async def test_a_missing_job_is_not_an_error(fence):
    own, _row = _claimed()
    assert await LeaseRepository().end_lost_claim(_Db(None), own, now=NOW) is False


async def test_after_it_the_next_worker_takes_a_new_generation_and_the_dead_one_stays_fenced(fence):
    own, row = _claimed()
    db = _Db(row)
    repo = LeaseRepository()
    assert await repo.end_lost_claim(db, own, now=NOW) is True
    # the reaper's re-run puts it back to pending with no owner (its own compare-and-set)
    row.status, row.active_worker_token = JobStatus.pending, None
    nxt = uuid.uuid4()
    later = NOW + timedelta(seconds=40)
    result, new_own = await repo.claim_execution(db, own.job_id, worker_token=nxt, backend="celery",
                                                 backend_execution_id=None, now=later)
    assert result is ClaimResult.acquired_new_generation and new_own.execution_generation == 2
    # nothing the dead claim might still try can count: its beat and its fence check both refuse
    assert await repo.heartbeat(db, own, now=later) is False
    assert await repo.is_current_owner(db, own) is False
    assert await repo.heartbeat(db, new_own, now=later) is True
    # and it cannot be ended twice: a second keeper report changes nothing
    assert await repo.end_lost_claim(db, own, now=later) is False


async def test_even_with_the_token_still_on_the_row_a_second_claim_cannot_share_it(fence):
    # if the reaper had not run yet, the lapsed lease is still no live owner: one new generation
    own, row = _claimed()
    db = _Db(row)
    repo = LeaseRepository()
    await repo.end_lost_claim(db, own, now=NOW)
    result, new_own = await repo.claim_execution(db, own.job_id, worker_token=uuid.uuid4(),
                                                 backend="celery", now=NOW + timedelta(seconds=5))
    assert result is ClaimResult.acquired_new_generation and new_own.execution_generation == 2
    assert await repo.heartbeat(db, own, now=NOW + timedelta(seconds=6)) is False


# --- runtime/lost_worker: the order of work ----------------------------------------------------------

def _cfg():
    return {"ownership": {"job_id": str(uuid.uuid4()), "execution_generation": 1,
                          "worker_token": str(uuid.uuid4()), "backend": "celery"}}


def test_the_sweep_runs_once_the_dead_claim_is_ended(monkeypatch):
    from meshpipeline.runtime import lost_worker

    async def _ended(cfg):
        return True
    monkeypatch.setattr(lost_worker, "_end_claim", _ended)
    swept = []
    out = lost_worker.recover(_cfg(), sweep=lambda: swept.append(1) or {"rerun": ["j"]})
    assert out["claim_ended"] is True and swept == [1] and out["sweep"] == {"rerun": ["j"]}


def test_nothing_is_swept_for_a_claim_that_moved_on(monkeypatch):
    from meshpipeline.runtime import lost_worker

    async def _not_ours(cfg):
        return False
    monkeypatch.setattr(lost_worker, "_end_claim", _not_ours)
    out = lost_worker.recover(_cfg(), sweep=lambda: pytest.fail("no sweep for a claim not ours"))
    assert out["claim_ended"] is False
