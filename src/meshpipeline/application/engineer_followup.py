# Responsibility: A message the user sent while a run was going that the run did not build (it changes the plan they approved, or it came after the first build started) goes on the part's card when the job ends, the finished mesh handed over first; the user is told so in one line. Only the card's Proceed builds it (application/card_press.py, which calls start_change).
# Boundaries: the job's row and the session's chat (its own database engine: it runs inside a worker's event loop); the engineer's record and its mid-run slots (engineer/record). Never raises: a step that fails is logged, and the message stays in the record for the next conversation turn.
# Collaborates with: application/pipeline_run.py (the job's end), application/engineer_chat.py (a talk that keeps a message after the run's end), application/change_request.py (the change run's payload), engines/fea_engineer.py (the change run takes the messages up).
"""NOTHING SENT DURING A RUN IS THROWN AWAY, AND NOTHING STARTS BY ITSELF (Areen, 18 Dec: "The chat will never go on to
mesh unless u click the approve/proceed button").

A message that fits the approved plan goes into that mesh before its first build (engineer.session._take_inbox). Any
other change waits for the run's end: the mesh is handed over as it is, and the change is put on the part's one card.
The press of its Proceed starts a change run with it, whose mesh is the next version. This module is that second step, run
once the job has ended: by the worker whose final write went through, by the owner's cancel, and by a talk worker that
keeps a message after the run's end (the run's "over" mark says so). Each message is claimed once
(engineer/record.claim_midrun), so it is said once. A question asks for nothing and is left out. A run parked on a
repair question has not ended: its messages wait.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

logger = logging.getLogger(__name__)

#: what the user reads when their message waits on the card (their words follow, then PRESS)
HANDED_OVER = "Here's the mesh. The change you sent while it was building is on the card: "
#: ... when the run delivered no mesh
NO_MESH = "This run did not deliver a mesh. The change you sent while it was building is on the card, to build it with: "
#: ... when the run was stopped
STOPPED = "The run was stopped, so the change you sent while it was building was not made. It is on the card: "
#: ... and how it starts
PRESS = " Press Proceed to start it."
#: what is said once that Proceed was pressed (their words follow)
CHANGING = "Now making the change you sent: "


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


def _on_the_card(session_id: str, job_id: str, notes: list[dict[str, Any]], delivered: bool) -> None:
    """These messages are what the part's card says now: one change run of the same part, started by its Proceed."""
    from meshpipeline.application import card_rule as CR
    CR.put_up(session_id, "change", job_id,
              CR.title("change", "the delivered mesh" if delivered else "the last run, again"),
              rows=[["Change", str(n.get("words") or "").strip()] for n in notes],
              what=CR.finger([n.get("id") for n in notes]),
              data={"of_job": job_id, "notes": [{"id": n.get("id"), "words": n.get("words")} for n in notes]})


async def after_run(job_id: str, *, db_factory: Callable[[], Any] | None = None, store: Any = None,
                    keep: Callable[..., Awaitable[None]] | None = None) -> dict[str, Any]:
    """The job has ENDED (succeeded, failed or stopped: never one still going, or parked on a repair question that
    waits for the user - its messages stay queued for when it goes on or ends): its messages that no build took up go on
    the part's card as one change. NOTHING IS STARTED HERE. Called by the worker whose final write went through, by the
    cancel, and by a talk that keeps a message after the end. Returns what was done ({"said": line, "card": True} /
    {}). Never raises."""
    import asyncio

    from meshpipeline.engineer import record as REC
    from meshpipeline.persistence.job_state import TERMINAL_STATES
    from meshpipeline.persistence.models import JobStatus
    keep = keep or keep_in_chat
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
            left = [n for n in await asyncio.to_thread(REC.leftovers, sid, store=store)
                    if n.get("about") != "question" and str(n.get("words") or "").strip()]
            mine = [n for n in left
                    if await asyncio.to_thread(REC.claim_midrun, sid, str(n.get("id")), str(job_id),
                                               delivered=delivered, store=store)]
            if not mine:
                return {}
            # (the card holds every message of this run still to be built, one put there a moment ago included)
            ours = [n for n in left if n in mine or str(((await asyncio.to_thread(
                REC.claimer, sid, str(n.get("id")), store=store)) or {}).get("by") or "") == str(job_id)]
            await asyncio.to_thread(_on_the_card, sid, str(job_id), ours, delivered)
            line = (STOPPED if status == JobStatus.cancelled.value else HANDED_OVER if delivered else NO_MESH) \
                + quoted(mine) + "." + PRESS
            await keep(db, sid, str(job.owner_id), line,
                       {"followup_of": str(job_id), "followup": [str(n.get("id")) for n in mine]})
            return {"said": line, "card": True}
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
