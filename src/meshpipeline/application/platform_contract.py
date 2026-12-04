# Responsibility: Say which version of the cross-process contract this build speaks, and hold a job when the side that would run it speaks another.
# Owns: the run contract fingerprint (API -> worker), the Celery header it travels in, and the "platform is updating" wait - when it holds, when it drops a stale message, and when the wait ends.
# Boundaries: decides nothing about the job itself; it only keeps a job from running on code that cannot read it. Its one write is the never-started failure at the end of the wait, compare-and-set on a job nobody holds.
# Collaborates with: adapters/pipeline_execution/celery.py (stamps and checks the header), contracts/mesh_execution.py (the worker <-> mesh job half).
"""THE PLATFORM CONTRACT (25 Oct: dev-areen's API and mesh job moved to a new build while the worker
fleet stayed on the old one).

Merges to main deploy the API and the mesh job but not the fleet (deploy.yml: images, migrate,
console, admin), so on shared dev the two sides run different builds most of the time. That is safe
while they agree on what passes between them, and only then. The RUN CONTRACT is a fingerprint of
exactly that, derived from the code so nobody has to remember to bump it:

  * the dispatch payload's schema version;
  * the run entry's parameter names - a kwarg the API adds is a TypeError in an old worker;
  * the pipeline state's schema version (the checkpoint a takeover resumes);
  * the final result's schema version (what the worker writes and the API reads).

It is never the build: two builds that agree run each other's jobs. A worker handed a job stamped
with ANOTHER contract does not run it: it tells the user the platform is updating and puts the job
back on the queue, to come round again in HOLD_S, for a worker that matches. A job with no stamp
(sent by an API from before this existed) runs as it always did.

A MESSAGE FOR A JOB THAT IS NOT WAITING IS DROPPED (3 Dec, shared dev: a job that succeeded on
11 Nov came round every 30 s for 40 minutes on two workers). The broker gives back a message a worker
took and never acknowledged - its machine went away mid-task - once its visibility window has passed,
however old the job is; held and put back with its old stamp, such a message could never meet a
worker that speaks it again, and went round for ever. So before holding, the job is looked at: one
that has ended, does not exist, or is running under a live owner is not waiting for anything, and the
message is dropped with one log line.

THE HOLD HOLDS NO WORKER. The message goes back with a countdown, so the worker's slot is free for
the next job while it waits (it used to sleep HOLD_S in the task, a whole slot for every 30 s).

THE HOLD HAS A LIMIT. The first hold's time travels with the message; a job still waiting
HOLD_LIMIT_S after it is failed as never started, and told to run again in plain words. Failed, not
sent again under this worker's contract: the contract covers what the API reads back (the final
result, the state a takeover resumes), and a worker cannot know the API that will read this job's
result speaks its contract - running it anyway is the very skew the contract exists to stop. The
limit is the stalled-job reaper's own never-started ceiling (STALLED_JOB_TIMEOUT_HOURS), so a held
job ends no sooner than a job no worker picked up always has.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from functools import lru_cache

logger = logging.getLogger(__name__)

#: The Celery message header the run contract travels in. Unknown headers are ignored by Celery, so
#: a worker from before this existed simply runs the job.
HEADER = "hexera_contract"
#: When the job was first held (epoch seconds), carried on every re-queue so the wait has a limit.
HELD_SINCE_HEADER = "hexera_contract_held_since"
#: How long a held job waits on the queue before it comes round again. Long enough not to spin the
#: queue, short enough that a newly rolled worker picks it up soon.
HOLD_S = 30.0
#: What the user is told, once per pair of contracts (the op id dedupes the repeats).
UPDATING_NOTE = ("The platform is updating. Your job is waiting for it to finish and will start by "
                 "itself - nothing is needed from you.")

#: What the job's standing says about a held message (job_standing).
TERMINAL, MISSING, OWNED, WAITING, UNKNOWN = "terminal", "missing", "owned", "waiting", "unknown"
#: Standings in which nothing is waiting for this message: it is dropped.
_NOT_WAITING = frozenset({TERMINAL, MISSING, OWNED})


def hold_limit_s() -> float:
    """How long a job may wait for a worker that speaks its contract: the reaper's never-started
    ceiling, so a held job ends exactly when a job no worker picked up always has."""
    import meshpipeline.settings.policy as polcfg
    return float(polcfg.STALLED_JOB_TIMEOUT_HOURS) * 3600.0


@lru_cache(maxsize=1)
def run_contract() -> str:
    """The run contract this build speaks: 12 hex characters."""
    from meshpipeline.application import (
        dispatch_contract,
        pipeline_run,  # noqa: F401 - registers the run entry
    )
    from meshpipeline.application.final_result import FINAL_RESULT_SCHEMA_VERSION
    from meshpipeline.contracts.pipeline_state import STATE_SCHEMA_VERSION

    facts = {"dispatch": dispatch_contract.DISPATCH_SCHEMA_VERSION,
             "run_params": sorted(dispatch_contract.accepted_keys()),
             "state": STATE_SCHEMA_VERSION,
             "final_result": FINAL_RESULT_SCHEMA_VERSION}
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()[:12]


def headers() -> dict[str, str]:
    """The headers a launch stamps on the job's message."""
    return {HEADER: run_contract()}


def _header(request, name: str) -> str:
    if request is None:
        return ""
    seen = getattr(request, name, None)
    if not seen:
        seen = (getattr(request, "headers", None) or {}).get(name)
    return str(seen or "")


def message_contract(request) -> str:
    """The contract a Celery request was stamped with; "" when none (an older API sent it)."""
    return _header(request, HEADER)


def held_since(request) -> float | None:
    """When this job was first held (epoch seconds); None when this is its first hold."""
    try:
        v = float(_header(request, HELD_SINCE_HEADER))
    except ValueError:
        return None
    return v if v > 0 else None


def mismatch(seen: str) -> bool:
    """True when the job was stamped with a contract this build does not speak."""
    return bool(seen) and seen != run_contract()


def job_standing(job_id: str) -> str:
    """What the job is doing, as far as a held message cares: TERMINAL, MISSING, OWNED (running under
    a live lease), WAITING (pending/queued with nobody holding it), or UNKNOWN (the database could not
    be read - the message is held as before). Never raises."""
    import asyncio
    try:
        return asyncio.run(_job_standing(job_id))
    except Exception as exc:  # noqa: BLE001 - unreadable: held, as before this check existed
        logger.warning("job %s: its state could not be read before holding it (%s) - holding it",
                       job_id, type(exc).__name__)
        return UNKNOWN


async def _job_standing(job_id: str) -> str:
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    import meshpipeline.settings.providers as provcfg
    from meshpipeline.persistence.job_state import TERMINAL_STATES
    from meshpipeline.persistence.models import SimulationJob
    try:
        jid = uuid.UUID(str(job_id))
    except ValueError:
        return MISSING
    engine = create_async_engine(provcfg.POSTGRES_DSN, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            row = (await db.execute(
                select(SimulationJob.status, SimulationJob.active_worker_token,
                       SimulationJob.lease_expires_at).where(SimulationJob.id == jid))).first()
    finally:
        await engine.dispose()
    if row is None:
        return MISSING
    status, token, expires = row
    if status in TERMINAL_STATES:
        return TERMINAL
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    if token is not None and expires is not None and expires > datetime.now(UTC):
        return OWNED
    return WAITING


def fail_never_started(job_id: str) -> bool:
    """End a job that waited out the hold limit: failed as never started, with the record and the
    closing line the reaper gives one (final_result.never_started_result - "run it again"). Compare-
    and-set on a job still pending/queued with nobody holding it, so a worker that claimed it in the
    meantime keeps it. True when this call ended it. Never raises."""
    import asyncio
    try:
        return asyncio.run(_fail_never_started(job_id))
    except Exception as exc:  # noqa: BLE001 - the reaper's ceiling still ends it
        logger.warning("job %s: could not be failed at the end of its platform-update wait (%s)",
                       job_id, type(exc).__name__)
        return False


async def _fail_never_started(job_id: str) -> bool:
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import select, update
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    import meshpipeline.settings.providers as provcfg
    from meshpipeline.application.final_result import never_started_result, render_message
    from meshpipeline.persistence.models import FailedReason, JobStatus, SimulationJob
    jid = uuid.UUID(str(job_id))
    now = datetime.now(UTC)
    engine = create_async_engine(provcfg.POSTGRES_DSN, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            owner = (await db.execute(select(SimulationJob.owner_id)
                                      .where(SimulationJob.id == jid))).scalar_one_or_none()
            record = never_started_result(job_id=str(jid), owner_id=str(owner or ""))
            res = await db.execute(
                update(SimulationJob).where(
                    SimulationJob.id == jid,
                    SimulationJob.status.in_([JobStatus.pending, JobStatus.queued]),
                    SimulationJob.active_worker_token.is_(None),
                ).values(status=JobStatus.failed, failed_reason=FailedReason.unhandled,
                         final_result=record.to_dict(), ended_at=now, updated_at=now))
            await db.commit()
    finally:
        await engine.dispose()
    if res.rowcount != 1:
        return False
    from meshpipeline.application.maintenance.cleanup import _publish_terminal_log
    _publish_terminal_log(str(jid), render_message(record))
    return True


def hold_for_update(job_id: str, *, seen: str, requeue: Callable[[float, dict], None],
                    first_held: float | None = None,
                    standing: Callable[[str], str] = job_standing,
                    fail: Callable[[str], bool] = fail_never_started,
                    now: Callable[[], float] = time.time) -> dict:
    """THE JOB WAITS, IT DOES NOT FAIL - while it is waiting at all, and for no longer than the limit.

    * the job has ended, does not exist, or runs under a live owner: the message is stale, dropped;
    * the job has waited HOLD_LIMIT since its first hold: it is failed as never started;
    * otherwise: the user is told, and the message goes back on the queue to come round in HOLD_S,
      carrying its stamp and its first hold's time. `requeue(countdown_s, headers)` sends it; nothing
      sleeps here, so the worker's slot is free while the job waits. Nothing about the job is
      changed: it stays queued and its delivery count is untouched (the run never started)."""
    ours = run_contract()
    where = standing(job_id)
    if where in _NOT_WAITING:
        logger.warning("job %s was sent with platform contract %s (this worker speaks %s), but the job "
                       "is %s - a stale message, dropped and not put back on the queue", job_id, seen,
                       ours, {TERMINAL: "already over", MISSING: "not on record",
                              OWNED: "running on another worker"}[where])
        return {"job_id": job_id, "status": "dropped_stale_message", "job": where,
                "sent_with": seen, "worker_speaks": ours}
    t = now()
    since = first_held if first_held is not None else t
    if t - since >= hold_limit_s():
        ended = fail(job_id)
        logger.error("job %s was sent with platform contract %s and no worker speaking it took it in "
                     "%.0f s (this worker speaks %s) - %s", job_id, seen, t - since, ours,
                     "failed as never started, the user told to run it again" if ended else
                     "it moved on meanwhile; the message is dropped")
        return {"job_id": job_id, "status": "failed" if ended else "dropped_stale_message",
                "reason": "platform_update_wait_limit", "sent_with": seen, "worker_speaks": ours}
    logger.warning("job %s was sent with platform contract %s but this worker speaks %s - the "
                   "platform is mid-update; putting it back on the queue to come round in %.0f s "
                   "(waiting %.0f s so far)", job_id, seen, ours, HOLD_S, t - since)
    # The maintenance channel, as for a job moved to another machine: this worker does not own the
    # job and never claimed it, so it does not speak AS the run. Best effort, never raises.
    from meshpipeline.application.maintenance.cleanup import publish_job_note
    publish_job_note(job_id, UPDATING_NOTE, f"platform_updating:{seen}:{ours}")
    requeue(HOLD_S, {HEADER: seen, HELD_SINCE_HEADER: f"{since:.0f}"})
    return {"job_id": job_id, "status": "waiting_for_platform_update",
            "sent_with": seen, "worker_speaks": ours}


__all__ = ["HEADER", "HELD_SINCE_HEADER", "HOLD_S", "UPDATING_NOTE", "fail_never_started",
           "headers", "held_since", "hold_for_update", "hold_limit_s", "job_standing",
           "message_contract", "mismatch", "run_contract"]
