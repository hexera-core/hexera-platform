# Responsibility: Reclaim what finished runs leave behind: workspaces, event logs and stalled jobs.
# Boundaries: bounded, resumable sweeps; each is safe to interrupt and safe to run twice.
from __future__ import annotations

import logging
import shutil
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import meshpipeline.settings.policy as polcfg
import meshpipeline.settings.providers as provcfg
import meshpipeline.settings.runtime as rtcfg

if TYPE_CHECKING:
    from sqlalchemy.sql.elements import ColumnElement

logger = logging.getLogger(__name__)


def _publish_terminal_log(job_id: str, closing_text: str = "") -> None:
    try:
        from meshpipeline.contracts.event_stream import publisher
        from meshpipeline.persistence.repositories.terminal_outbox_repository import (
            dedup_key_for,
        )
        if not closing_text:
            from meshpipeline.errors import FailureClass, user_message_for
            closing_text = user_message_for(FailureClass.WORKER_LOST)
        # same terminal identity: a cleanup retry must not add a second ending
        publisher(job_id).closing(closing_text, dedup_key_for(job_id))
    except Exception as exc:
        logger.warning("reap_stalled_jobs: could not publish terminal log for %s: %s", job_id, exc)



def purge_expired_workspaces() -> dict:
    import asyncio
    return asyncio.run(_purge_async())


async def _purge_async() -> dict:
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from meshpipeline.persistence.models import JobStatus, SimulationJob

    _engine = create_async_engine(
        provcfg.POSTGRES_DSN,
        echo=False,
        pool_size=2,
        max_overflow=2,
        pool_pre_ping=True,
    )
    _SessionLocal = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )

    cutoff = datetime.now(UTC) - timedelta(hours=polcfg.FAILED_JOB_RETENTION_HOURS)
    purged = 0

    try:
        async with _SessionLocal() as db:
            result = await db.execute(
                select(SimulationJob)
                # a cancelled run's workspace is purged like a failed one's: nothing in it was
                # delivered, and nothing ever will be
                .where(SimulationJob.status.in_([JobStatus.failed, JobStatus.cancelled]))
                .where(SimulationJob.workspace_purged == False)
                .where(SimulationJob.ended_at < cutoff)
            )
            jobs = result.scalars().all()

            from meshpipeline.application.maintenance.worker_disk import pending_export_job_ids
            _pending_job_ids = pending_export_job_ids()

            for job in jobs:
                workspace = rtcfg.WORKSPACE_BASE / str(job.id)
                try:
                    if workspace.exists():
                        export_pending = str(job.id) in _pending_job_ids
                        if export_pending:
                            logger.warning(
                                "Cleanup: skipping workspace %s - export pending (no .export_complete sentinel)",
                                workspace,
                            )
                            continue
                        shutil.rmtree(workspace)
                        logger.info("Purged workspace %s", workspace)

                except OSError as exc:
                    logger.warning("Could not purge %s: %s", workspace, exc)

                job.workspace_purged = True
                purged += 1

            await db.commit()

        logger.info("Cleanup complete - purged %d workspaces", purged)
    finally:
        await _engine.dispose()

    return {"purged": purged}


def reap_stalled_jobs() -> dict:
    import asyncio
    return asyncio.run(_reap_stalled_async())


def stalled_jobs_clause(now: datetime) -> ColumnElement[bool]:
    """The WHERE that selects a job nothing will finish. `now` is passed in, so the cutoffs it
    derives can be read back.

    TWO RULES, and either is enough.

    THE LEASE. A running job's owner heartbeats every WORKER_HEARTBEAT_SECONDS, and each beat
    extends `lease_expires_at` by WORKER_LEASE_SECONDS (persistence/lease.py). A lease that has
    been expired for a WHOLE further lease period is a worker that is gone, not late - the fleet's
    autoscaler replaced its instance, or the container was killed. The broker never takes such a
    job over (celery_app.py); the reaper does, once - see `rerun_eligible`. Until this rule
    existed it sat as `running` for STALLED_JOB_TIMEOUT_HOURS, holding back its organisation's
    base credits, so the tenant was refused every new job for four hours (application/spend_gate.py;
    shared dev, 2026-09-28). The grace is one full lease rather than a setting of its own: the
    execution fence already treats a lapse of one lease as a lost mirror to heal, so two is the
    first duration with no legitimate explanation, and a heartbeat thirty minutes late on a
    sixty-second cadence is not a hiccup. Past the pipeline deadline no heartbeat may extend the
    lease at all, so this is also what fails a zombie run within the hour of its ceiling.

    THE CEILING. A job that was created and never picked up, or that reached `running` WITHOUT
    EVER HOLDING A LEASE and started, more than STALLED_JOB_TIMEOUT_HOURS ago. A running job with
    a lease is judged by the lease alone: with a live one it is alive whatever its age, and the
    ceiling here (four hours) is SHORTER than the pipeline deadline (six), so an age rule applied
    to leased jobs would have failed every live job between its fourth and sixth hour the first
    time the reaper ran on a hosted deployment - and the worker's real result would then have been
    refused by its own terminal compare-and-set. A run that goes on too long is ended by the
    pipeline deadline, not by this: past it no heartbeat may extend the lease, and the lease rule
    follows within the hour.

    HANDED BACK. A job whose worker was shut down on purpose goes back to `pending` with its
    `started_at` kept (application/worker_handoff.py) and waits in the queue for the next worker.
    Its creation time says nothing about it - it may have run for hours before it moved - so it is
    judged by the one clock that bounds every run, its pipeline deadline, with a lease of grace for
    a worker that claimed it at the last moment and is refusing it truthfully. The never-started
    ceiling reaches only a job that has truly never started.

    QUEUED WITH NO CLOCK. A review re-run reuses its row with the deadline cleared (its claim
    anchors a fresh one) and, once the launcher took it, the release mark cleared too - so if no
    worker ever takes that message, no rule above reads it: not never-started, no deadline, no
    mark. It is judged by the ceiling against its last change instead, rather than waiting forever
    behind a closed review.

    RELEASED BUT NOT CONFIRMED QUEUED. A release (a hand-back, or this reaper's own re-run) marks
    the unowned pending job with `lease_expires_at` until the launcher has taken its message
    (persistence/lease.py `hand_back`, `confirm_requeued`). A mark older than a lease is a release
    whose message may never have been sent - the process died in between, or the launch failed -
    and nothing else would ever run that job, so it is selected to be launched again.
    """
    from sqlalchemy import or_

    from meshpipeline.persistence.models import JobStatus, SimulationJob

    started_cutoff = now - timedelta(hours=polcfg.STALLED_JOB_TIMEOUT_HOURS)
    lease_cutoff = now - timedelta(seconds=int(rtcfg.WORKER_LEASE_SECONDS))
    return or_(
        # the owner stopped heartbeating (instance replaced, container killed)
        (SimulationJob.status == JobStatus.running)
        & SimulationJob.lease_expires_at.isnot(None)
        & (SimulationJob.lease_expires_at < lease_cutoff),
        # reached `running` without a claim (a row from before leases), and long ago
        (SimulationJob.status == JobStatus.running)
        & SimulationJob.lease_expires_at.is_(None)
        & SimulationJob.started_at.isnot(None)
        & (SimulationJob.started_at < started_cutoff),
        # never picked up (started_at is NULL for these)
        SimulationJob.status.in_([JobStatus.pending, JobStatus.queued])
        & SimulationJob.started_at.is_(None)
        & (SimulationJob.created_at < started_cutoff),
        # handed back, and nothing finished it before its deadline
        SimulationJob.status.in_([JobStatus.pending, JobStatus.queued])
        & SimulationJob.started_at.isnot(None)
        & SimulationJob.pipeline_deadline_at.isnot(None)
        & (SimulationJob.pipeline_deadline_at < lease_cutoff),
        # released, but never confirmed back on the queue
        SimulationJob.status.in_([JobStatus.pending, JobStatus.queued])
        & SimulationJob.started_at.isnot(None)
        & SimulationJob.active_worker_token.is_(None)
        & SimulationJob.lease_expires_at.isnot(None)
        & (SimulationJob.lease_expires_at < lease_cutoff),
        # confirmed back on the queue with NO clock left to judge it by - a review re-run
        # (job_repository.review_rerun_reset clears its deadline so its claim anchors a fresh one,
        # and confirm_requeued clears the release mark) whose message no worker ever took
        SimulationJob.status.in_([JobStatus.pending, JobStatus.queued])
        & SimulationJob.started_at.isnot(None)
        & SimulationJob.active_worker_token.is_(None)
        & SimulationJob.lease_expires_at.is_(None)
        & SimulationJob.pipeline_deadline_at.is_(None)
        & (SimulationJob.updated_at < started_cutoff),
    )


#: The mark a job carries once the reaper has re-run it after losing its worker, in the dispatch
#: bookkeeping column that already records how the job was sent to the queue. One re-run, not
#: more: a job that loses its worker twice may be what is killing the worker (a VM run out of
#: memory by the mesh), and a third machine would go the same way.
RERUN_MARK = "rerun_worker_lost"

#: A re-run with less than this left before the pipeline deadline would be stopped by the deadline
#: before it meshed anything. Failing now tells the user sooner and truthfully.
RERUN_MIN_REMAINING_SECONDS = 1800

#: Said to the user when the reaper has ALREADY re-run their job once and the second attempt
#: went the same way. Said instead of the worker-lost class sentence, which is written for a
#: first loss and ends by asking them to say "run it again" - the one thing the reaper has
#: just decided against, for the reason RERUN_MARK states.
#:
#: IT NO LONGER NAMES A MACHINE, because the reaper cannot see one. It has the job row and
#: nothing else: a lapsed lease says the thing holding this job stopped answering, which is as
#: true of a worker process that died on this box as of a VM that went away. Job 93e92d71
#: (2026-12-13) is what the old wording cost. It read "The machine running this job stopped
#: before it finished, and so did the machine we moved it to" - and no machine had. Both
#: n2-highmem-32s meshed the customer's plate to completion and uploaded 5.05 GiB with rc 0;
#: what died each time was the local celery child, on a SIGSEGV, while collecting the finished
#: result. The sentence sent the reader looking at infrastructure that was working, and the
#: comment above it already said the reaper does not know which part of the run is at fault.
#: Say that, rather than a cause.
SECOND_LOSS_NOTE = (
    "This run stopped on our side before it finished, and the attempt we moved it to stopped "
    "the same way. This is not your geometry or your request. We have not started a third "
    "attempt: a run lost twice is likely to be lost again for the same reason, so the next one "
    "should change something rather than repeat the same work. Tell me in this chat what you "
    "would like to try and I will set it up.")

#: Said to the user when the reaper re-runs their job. Plain words: what happened, that it is
#: handled, and that nothing is needed from them. It names no machine either, and for the same
#: reason - see SECOND_LOSS_NOTE.
RERUN_NOTE = ("This run stopped on our side before it finished. We are running it again, and "
              "nothing is needed from you.")


def rerun_eligible(job, now: datetime) -> bool:
    """Whether a stalled job is re-run instead of failed. Our fault, not the user's: a lost worker
    is a machine that went away (scale-in, a crash, a deleted VM), and a job with an approved
    dispatch payload can simply run again - asking the user to type "run it again" for it is
    making them do our retry by hand. The retry policy in contracts/failure_cause.py is about
    whether ANOTHER BUILDER ATTEMPT can change a gate's verdict; a lost machine never produced a
    verdict, so nothing there argues against running it again.

    Only a job that HELD a lease and lost it: a running row that never held one predates leases.
    Only once (RERUN_MARK). Only with a dispatch payload to re-launch, and with enough of the
    pipeline deadline left for a new run to do something.

    A job RELEASED but never confirmed back on the queue (a pending job still carrying its release
    mark, see stalled_jobs_clause) is launched again whatever its mark says: nothing was lost
    there - no worker ran it - it is the launch that has to happen, and it happens until it
    succeeds or the deadline makes it pointless."""
    from meshpipeline.persistence.models import JobStatus

    if getattr(job, "lease_expires_at", None) is None:
        return False
    if job.status == JobStatus.running:
        if (getattr(job, "pipeline_dispatch_state", None) or "") == RERUN_MARK:
            return False
    elif not (job.status == JobStatus.pending
              and getattr(job, "active_worker_token", None) is None
              and getattr(job, "started_at", None) is not None):
        return False
    if not getattr(job, "dispatch_payload", None):
        return False
    deadline = getattr(job, "pipeline_deadline_at", None)
    if deadline is not None:
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if deadline <= now + timedelta(seconds=RERUN_MIN_REMAINING_SECONDS):
            return False
    return True


def publish_job_note(job_id: str, text: str, op_id: str) -> None:
    """Tell the user their job is being moved to another machine. Best effort, never raises.

    Said by the two paths that move a job whose owner is gone or going: this reaper's re-run, and
    a worker handing its job back as its VM shuts down (application/worker_handoff.py). Neither
    speaks AS the run - one has no ownership at all, the other is giving it up - so both use this
    maintenance-authority channel rather than the execution publisher. `op_id` makes a repeat of
    the same move one event."""
    try:
        from meshpipeline.contracts.event_stream import publisher
        publisher(job_id).note(text, op_id=op_id)
    except Exception as exc:
        logger.warning("could not tell the user job %s is moving to another machine: %s",
                       job_id, exc)


async def _reap_stalled_async() -> dict:
    from sqlalchemy import select, update
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from meshpipeline.application.final_result import (
        never_started_result,
        render_message,
        worker_lost_result,
    )
    from meshpipeline.application.worker_handoff import relaunch
    from meshpipeline.contracts.pipeline_execution import launcher_runs_work
    from meshpipeline.persistence.models import FailedReason, JobStatus, SimulationJob

    _engine = create_async_engine(provcfg.POSTGRES_DSN, echo=False, pool_size=2,
                                  max_overflow=2, pool_pre_ping=True)
    _SessionLocal = async_sessionmaker(bind=_engine, class_=AsyncSession,
                                       expire_on_commit=False, autocommit=False, autoflush=False)
    now = datetime.now(UTC)
    reaped: list[str] = []
    rerun: list = []
    rerun_ids: list[str] = []
    # Asked once: a deployment whose launcher only records a command for an operator (deferred)
    # would leave a re-run pending until somebody ran it, so it fails the job as it always did.
    _can_rerun = launcher_runs_work()
    try:
        async with _SessionLocal() as db:
            rows = (await db.execute(
                select(SimulationJob).where(stalled_jobs_clause(now))
            )).scalars().all()
            for job in rows:
                _was = job.status
                # ONE AUTOMATIC RE-RUN for a job whose worker was lost (rerun_eligible says why).
                # Back to `pending` with no owner, marked as re-run once and as released-but-not-
                # yet-queued (lease_expires_at = now), and re-launched after the commit below; the
                # next worker claims it as a new execution generation. Compare-and-set on the state
                # and the lease the row was SELECTED with, so a worker that heartbeat in between -
                # late, not lost - keeps its job. A pending row selected here was released but never
                # confirmed queued: it is launched again, and its mark is left as it was.
                if _can_rerun and rerun_eligible(job, now):
                    _release: dict = {"status": JobStatus.pending, "active_worker_token": None,
                                      "lease_expires_at": now, "updated_at": now}
                    if _was == JobStatus.running:
                        _release["pipeline_dispatch_state"] = RERUN_MARK
                    res = await db.execute(
                        update(SimulationJob).where(
                            SimulationJob.id == job.id,
                            SimulationJob.status.in_([_was]),
                            SimulationJob.lease_expires_at == job.lease_expires_at,
                        ).values(**_release)
                    )
                    if res.rowcount == 0:
                        logger.info("reap_stalled_jobs: job %s moved on before its re-run - "
                                    "left as-is", job.id)
                    else:
                        rerun.append(job)
                    continue
                # THE DURABLE ACCOUNT, by the rule that selected the row. The reaper used to stamp
                # the status and nothing else, so once the event log expired the only thing left
                # to show a returning user was "Job already failed." - a job read and a
                # reconnecting socket both render this record instead (application/final_result).
                # A RUNNING row (lease lapsed, or started long ago with none) had a worker that
                # is gone, and so did a PENDING row that had started before (handed back, then
                # never finished); a PENDING/QUEUED row that never started never had one, and is
                # told so.
                _never_started = (_was in (JobStatus.pending, JobStatus.queued)
                                  and getattr(job, "started_at", None) is None)
                # A SECOND LOSS IS NOT A FIRST ONE. The row carries the mark the reaper left
                # when it re-ran this job, and that is the only place the fact is written -
                # without it the record cannot tell the two apart and the sentence asks for
                # the third machine `rerun_eligible` just refused.
                _second = (_was == JobStatus.running
                           and (getattr(job, "pipeline_dispatch_state", None) or "")
                           == RERUN_MARK)
                _record = (never_started_result(
                    job_id=str(job.id), owner_id=str(getattr(job, "owner_id", "") or ""),
                    attempts=int(getattr(job, "current_attempt", 0) or 0))
                    if _never_started else worker_lost_result(
                        job_id=str(job.id), owner_id=str(getattr(job, "owner_id", "") or ""),
                        attempts=int(getattr(job, "current_attempt", 0) or 0),
                        detail=SECOND_LOSS_NOTE if _second else ""))
                # COMPARE-AND-SET on the state the row was SELECTED in: a job that raced to a
                # terminal result between the SELECT above and here is never overwritten by the
                # reaper, and neither is a pending job a worker claimed in that window - it is
                # running now, and "no worker picked this run up" would be false of it. The
                # failure reason is stamped only when the reaper actually failed it.
                # (Spelled `in_([...])` over the one observed state: the architecture fitness
                # suite recognises a status CAS by its `status.in_` predicate.)
                res = await db.execute(
                    update(SimulationJob).where(
                        SimulationJob.id == job.id,
                        SimulationJob.status.in_([_was]),
                    ).values(
                        status=JobStatus.failed,
                        failed_reason=FailedReason.unhandled,
                        final_result=_record.to_dict(),
                        ended_at=now,
                        updated_at=now,
                    )
                )
                if res.rowcount == 0:
                    logger.info("reap_stalled_jobs: job %s moved on from %s before reaping - "
                                "left as-is", job.id, _was)
                    continue
                reaped.append(str(job.id))
                logger.warning(
                    "reap_stalled_jobs: job %s stalled in %s (started=%s created=%s "
                    "lease_expires=%s) - marked failed(unhandled)",
                    job.id, _was, job.started_at, job.created_at,
                    getattr(job, "lease_expires_at", None),
                )
                # Publish a TERMINAL log line so any live WebSocket client
                # streaming this (crash-dropped) job receives a closing message and
                # disconnects, instead of hanging forever waiting for output the
                # dead worker will never produce. The SAME sentence the record renders.
                _publish_terminal_log(str(job.id), render_message(_record))
            await db.commit()

        # THE RE-RUNS, launched only now that `pending` is committed: a worker that takes the
        # message at once must find the job waiting for it, not still `running` under a lease.
        # Confirmed once the launcher has the message, and only then is the user told. A launch
        # that fails - or a sweep that dies before confirming - leaves the release mark, and the
        # next sweep a lease later launches it again, until the deadline says there is no point.
        from meshpipeline.persistence.lease import LeaseRepository
        for job in rerun:
            job_id = str(job.id)
            async with _SessionLocal() as db:
                launched = await relaunch(db, job_id, job.dispatch_payload, log=logger)
            if not launched:
                logger.error("reap_stalled_jobs: job %s could not be re-launched - the next sweep "
                             "tries again", job_id)
                continue
            try:
                async with _SessionLocal() as db:
                    await LeaseRepository().confirm_requeued(db, job.id, now)
                    await db.commit()
            except Exception as exc:  # noqa: BLE001 - it IS queued; a second message is refused
                logger.warning("reap_stalled_jobs: job %s re-launched but not confirmed (%s)",
                               job_id, type(exc).__name__)
            rerun_ids.append(job_id)
            logger.warning("reap_stalled_jobs: job %s lost its worker (lease_expires=%s) - "
                           "re-launched, automatically", job_id, job.lease_expires_at)
            publish_job_note(job_id, RERUN_NOTE, op_id=f"rerun:{job_id}")
    finally:
        await _engine.dispose()
    logger.info("reap_stalled_jobs: reaped %d stalled job(s), re-ran %d", len(reaped),
                len(rerun_ids))
    return {"reaped": reaped, "count": len(reaped), "rerun": rerun_ids}



def purge_expired_geometry_sources() -> dict:
    import asyncio
    return asyncio.run(_purge_geometry_sources_async())


async def _purge_geometry_sources_async() -> dict:
    from meshpipeline.application.maintenance.geometry_retention import (
        purge_expired_geometry_sources as _purge,
    )
    from meshpipeline.contracts.object_storage import get_object_store
    from meshpipeline.persistence.session import dispose_engine, get_db

    store = get_object_store()
    if store is None:
        logger.warning("geometry retention: no object store configured - nothing to purge")
        return {"claimed": 0, "purged": 0, "already_absent": 0, "failed": 0}
    try:
        async with get_db() as db:
            result = await _purge(db, store)
    finally:
        await dispose_engine()
    logger.info("geometry retention: %s", result)
    return result
