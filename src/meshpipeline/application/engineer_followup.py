# Responsibility: A message the user sent while a run was going that the run did not build (it came after the first build started, or as the run ended) gets its own run when the job ends: the finished mesh is handed over first, as its own version, and a change run of the same part starts with the message, the user told so in the chat. A run that was stopped builds nothing: the user is told plainly that their message was not built, and is kept for the next run.
# Boundaries: the job's row and the session's chat (its own database engine: it runs inside a worker's event loop); the engineer's record and its mid-run slots (engineer/record). Never raises: a step that fails is logged, and the message stays in the record for the next conversation turn.
# Collaborates with: application/pipeline_run.py (the job's end), application/engineer_chat.py (a talk that keeps a message after the run's end), application/change_request.py (the change run's payload), engines/fea_engineer.py (the change run takes the messages up).
"""NOTHING SENT DURING A RUN IS THROWN AWAY (review 3, Areen's decision of 14 Dec: "it's just another LLM chat").

Before the run's first build, a message goes into that mesh (engineer.session._take_inbox). After it, the mesh is
finished first and handed over - the user sees and downloads it, and it is its own version in the chat - and then a
change run starts with the message, whose mesh is the next version. This module is that second step, run once the
job has ended: by the worker whose final write went through, by the owner's cancel, and by a talk worker that keeps
a message after the run's end (the run's "over" mark says so). Each message is claimed once
(engineer/record.claim_midrun), so it is built once. A run parked on a repair question has not ended: its messages
wait. A stopped run, or a change run that cannot start, builds nothing now: the message is kept and the next run takes
it in before its first build (engineer.session._take_inbox), the user told so.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

logger = logging.getLogger(__name__)

#: what the user reads when their message gets its own run (their words follow)
HANDED_OVER = "Here's the mesh. Now making the change you sent while it was building: "
#: ... when the run delivered no mesh
NO_MESH = "This run did not deliver a mesh. Now trying again with the change you sent while it was building: "
#: ... when the run was stopped (nothing is built; the message is kept for the next run)
STOPPED = "The run was stopped, so the change you sent while it was building was not made: "
#: ... when the change run could not be started (the reason follows the words)
NOT_STARTED = "The change you sent while it was building could not be started: "
#: what happens to a message that was not built (it is not lost: the next run takes it in before its first build)
KEPT = "It's kept, and the next run you start builds it."


def quoted(notes: list[dict[str, Any]]) -> str:
    return "; ".join(f"“{str(n.get('words') or '').strip()}”" for n in notes if str(n.get("words") or "").strip())


@asynccontextmanager
async def _own_db():
    """A database session on an engine of this event loop's own (a worker's loop: never the process's shared one)."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    import meshpipeline.settings.providers as provcfg
    engine = create_async_engine(provcfg.POSTGRES_DSN, echo=False, pool_size=1, max_overflow=1, pool_pre_ping=True)
    try:
        make = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
        async with make() as db:
            yield db
    finally:
        await engine.dispose()


async def _job(db, job_id: str):
    from meshpipeline.persistence.models import SimulationJob
    return await db.get(SimulationJob, uuid.UUID(str(job_id)))


async def start_change(db, parent, notes: list[dict[str, Any]]) -> str:
    """The change run of `parent`'s part with these messages as its notes: the same checks as a change typed on a
    finished mesh (the tenant can pay, the owner's limits), the same payload (change_request.change_payload), queued.
    Returns the new job's id; raises ValueError with the plain reason when it may not start."""
    from meshpipeline.application import change_request as CR
    from meshpipeline.application import spend_gate
    from meshpipeline.application.job_service import JobService
    from meshpipeline.application.pipeline_run import dispatch
    from meshpipeline.contracts import user_notes as UN
    from meshpipeline.persistence.repositories.job_repository import JobRepository

    owner, org = str(parent.owner_id), str(getattr(parent, "organization_id", "") or "")
    payload = parent.dispatch_payload if isinstance(parent.dispatch_payload, dict) else {}
    if not (payload.get("job_id") and payload.get("owner_id")):
        raise ValueError("the finished run's setup is no longer kept")
    try:
        plan = await spend_gate.admit(db, owner_id=owner, organization_id=org)
        await JobService().check_quotas(db, owner, plan=plan)
    except spend_gate.OutOfCredits as exc:
        raise ValueError(str(exc)) from exc
    new = await JobRepository().create(db, owner_id=owner, organization_id=org)
    new.geometry_source_id = parent.geometry_source_id
    new.geometry_interpretation_id = parent.geometry_interpretation_id
    words = "; ".join(str(n.get("words") or "").strip() for n in notes if str(n.get("words") or "").strip())
    made = [UN.make(str(n.get("words") or ""), source=UN.SOURCE_CONSOLE, change_of=str(parent.id))
            for n in notes if str(n.get("words") or "").strip()]
    new_payload = CR.change_payload(payload, job_id=str(new.id), notes=made,
                                    brief=CR.brief_line(words, [], of_job_id=str(parent.id)),
                                    engine=CR.delivered_engine(parent))
    await db.commit()
    try:
        await dispatch(db, str(new.id), new_payload)
    except Exception as exc:
        await JobRepository().mark_launch_failed(db, new.id, f"{type(exc).__name__}: {exc}"[:2000])
        await db.commit()
        raise ValueError("it could not be queued") from exc
    return str(new.id)


async def keep_in_chat(db, session_id: str, owner_id: str, text: str, extra: dict[str, Any] | None = None) -> None:
    """One line said to the user in the session's chat, kept by the one place that keeps a change's reply
    (agents/intake/message.keep_change_request: the session's row lock, and the session pointed at the new run),
    with the new run's id and the run it follows, so the console draws its box after it."""
    from meshpipeline.agents.intake import message as msg
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    marks = dict(extra or {})
    job = str(marks.pop("job_id", "") or "")

    @asynccontextmanager
    async def this_db():
        yield db
    await msg.keep_change_request(uuid.UUID(str(session_id)), str(owner_id), said="", reply=text, job_id=job,
                                  also=marks or None, session_repo=SessionRepository(), db_factory=this_db)


async def after_run(job_id: str, *, db_factory: Callable[[], Any] | None = None, store: Any = None,
                    start: Callable[..., Awaitable[str]] | None = None,
                    keep: Callable[..., Awaitable[None]] | None = None) -> dict[str, Any]:
    """The job has ENDED (succeeded, failed or stopped: never one still going, or parked on a repair question that
    waits for the user - its messages stay queued for when it goes on or ends): its messages that no build took up get
    a change run, or, for a stopped run, a plain line that they are kept. Called by the worker whose final write went
    through, by the cancel, and by a talk that keeps a message after the end. Returns what was done ({"job": new id}
    / {"said": line} / {}). Never raises."""
    import asyncio

    from meshpipeline.engineer import record as REC
    from meshpipeline.persistence.job_state import TERMINAL_STATES
    from meshpipeline.persistence.models import JobStatus
    start, keep = start or start_change, keep or keep_in_chat
    sid = ""
    try:
        async with (db_factory() if db_factory is not None else _own_db()) as db:
            job = await _job(db, job_id)
            payload = (job.dispatch_payload if job is not None and isinstance(job.dispatch_payload, dict) else {})
            sid = str(payload.get("session_id") or "")
            status = getattr(getattr(job, "status", None), "value", getattr(job, "status", None))
            if job is None or not sid or status not in {s.value for s in TERMINAL_STATES}:
                sid = ""
                return {}
            delivered = status == JobStatus.succeeded.value
            await asyncio.to_thread(REC.mark_run_over, sid, str(job_id), store=store)
            left = await asyncio.to_thread(REC.leftovers, sid, store=store)
            mine = [n for n in left
                    if await asyncio.to_thread(REC.claim_midrun, sid, str(n.get("id")), str(job_id),
                                               delivered=delivered, store=store)]
            if not mine:
                return {}
            words, ids = quoted(mine), [str(n.get("id")) for n in mine]
            if status == JobStatus.cancelled.value:
                line = STOPPED + words + ". " + KEPT
                await keep(db, sid, str(job.owner_id), line, {"followup_of": str(job_id), "followup": ids})
                return {"said": line}
            try:
                new = await start(db, job, mine)
            except Exception as exc:  # noqa: BLE001 - said plainly: never a promise left unkept in silence
                if not isinstance(exc, ValueError):
                    logger.warning("engineer followup: the change run for job %s did not start", job_id,
                                   exc_info=True)
                why = str(exc) if isinstance(exc, ValueError) else "something went wrong on our side"
                await db.rollback()
                line = NOT_STARTED + words + f". {why.rstrip('.').capitalize()}. " + KEPT
                await keep(db, sid, str(job.owner_id), line, {"followup_of": str(job_id), "followup": ids})
                return {"said": line}
            line = (HANDED_OVER if delivered else NO_MESH) + words + "."
            await keep(db, sid, str(job.owner_id), line,
                       {"followup_of": str(job_id), "job_id": new, "change_of": str(job_id), "followup": ids})
            return {"job": new, "said": line}
    except Exception:  # noqa: BLE001 - the messages stay in the record: the next run takes them in
        logger.warning("engineer followup: the messages sent during job %s were not taken up", job_id, exc_info=True)
        return {}
    finally:
        if sid:
            # the console stops waiting for this run's line (engineer_chat.followup)
            try:
                await asyncio.to_thread(REC.mark_settled, sid, str(job_id), store=store)
            except Exception:  # noqa: BLE001 - the console's wait then ends on the run's age
                logger.warning("engineer followup: job %s was not marked settled", job_id, exc_info=True)
