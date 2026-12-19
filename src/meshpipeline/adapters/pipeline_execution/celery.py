# Responsibility: Launch a pipeline run as a Celery task, and run it when the task arrives.
# Boundaries: the queue seam; the run itself is application/pipeline_run.py.
from __future__ import annotations

import asyncio
import logging
import uuid

from meshpipeline.adapters.pipeline_execution.celery_app import celery_app
from meshpipeline.application.geometry_check import (
    NAMING_HARD_LIMIT_S,
    NAMING_SOFT_LIMIT_S,
    SCOUT_HARD_LIMIT_S,
    SCOUT_SOFT_LIMIT_S,
)
from meshpipeline.application.pipeline_run import run_pipeline
from meshpipeline.application.shell_check import SHELL_CHECK_LIMIT_S
from meshpipeline.settings import study as study_cfg

logger = logging.getLogger(__name__)

#: A launch here is a message on the simulation queue, which a worker takes with nobody's help -
#: so the stalled-job reaper may re-run a job through it (contracts/pipeline_execution).
RUNS_WORK = True


# The task identifier is PRESERVED deliberately: "worker.tasks.run_simulation" is the on-the-wire
# name already enqueued on the broker queue, so renaming it for tidiness would orphan in-flight jobs
# (a worker would never pick up a message addressed to the old name). This is compatibility, not cruft.
#
# ACKNOWLEDGED LATE - this task only, and why that is not the redelivery the rest of the app avoids.
# Celery acks an early-acked task when it STARTS, which frees the worker's one prefetch slot, so a
# worker busy with a mesh job immediately reserved the NEXT job and sat on it: invisible to the
# queue-depth metric (it is no longer in the list), invisible to every idle worker, and waiting
# behind a run that can take hours. When the busy worker's VM was then deleted, the reserved job
# stayed in Redis's unacked set until the broker's one-hour visibility timeout put it back. That is
# the hour two jobs spent "queued" on shared dev on 2026-09-29 (created 05:24, started 06:27;
# created 06:27, started 07:28). Acked late, the running job holds the slot and nothing else is
# reserved. The redelivery the early ack was chosen to prevent - a long job re-run from scratch
# because it outran the visibility window - cannot happen: celery_app.py sets that window above the
# pipeline's whole deadline. A job whose worker dies is re-run by the reaper, once, not by the broker.
@celery_app.task(
    name="worker.tasks.run_simulation",
    bind=False,
    max_retries=0,
    acks_late=True,
    soft_time_limit=86400,
    time_limit=90000,
)
def run_simulation(**kwargs) -> dict:
    # Thin Celery boundary - the worker entrypoint (runtime/celery_worker) has already
    # composed every adapter for this fork; the run itself is the neutral application use case.
    #
    # THE PLATFORM CONTRACT FIRST (application/platform_contract): a job the API stamped with a
    # contract this worker does not speak - the API rolled, the fleet did not yet - is held and put
    # back on the queue, never run into a TypeError or a schema it cannot read. Checked before
    # run_pipeline, so the job is not claimed and its delivery count is not touched.
    held = held_for_update(getattr(run_simulation, "request", None), kwargs)
    if held is not None:
        return held
    return _logged_run(getattr(run_simulation, "request", None), kwargs, lambda: run_pipeline(**kwargs))


def _logged_run(request, kwargs: dict, run) -> dict:
    """`run()` (the pipeline), its start, end, time limit and crash in the job's run log (contracts/run_log)."""
    import time

    from meshpipeline.contracts import run_log

    job_id = str(kwargs.get("job_id") or "")
    delivery = dict(getattr(request, "delivery_info", None) or {})
    run_log.record(job_id, "job", "worker_start", task_id=str(getattr(request, "id", "") or ""),
                   worker=str(getattr(request, "hostname", "") or ""), redelivered=bool(delivery.get("redelivered")),
                   queue=delivery.get("routing_key"), engine=kwargs.get("mesh_engine") or "",
                   purpose=kwargs.get("purpose") or "", input_kind=kwargs.get("input_kind") or "")
    t0 = time.monotonic()
    try:
        out = run()
    except BaseException as exc:
        # Celery's soft time limit is known by name (the timeout), anything else is a crash
        event = "worker_timeout" if type(exc).__name__ == "SoftTimeLimitExceeded" else "worker_crash"
        run_log.record(job_id, "job", event, severity="ERROR", wall_s=round(time.monotonic() - t0, 1),
                       **run_log.exception_fields(exc))
        run_log.flush(2.0)
        raise
    result = out if isinstance(out, dict) else {}
    run_log.record(job_id, "job", "worker_end", wall_s=round(time.monotonic() - t0, 1),
                   status=str(result.get("status") or ""), reason=str(result.get("reason") or ""),
                   severity="INFO" if str(result.get("status") or "") not in ("failed", "error") else "WARNING")
    run_log.flush(2.0)
    return out


def held_for_update(request, kwargs: dict) -> dict | None:
    """None when this worker may run the job; else the job was held and put back on the queue
    because it was stamped with a platform contract this worker does not speak."""
    from meshpipeline.application import platform_contract
    seen = platform_contract.message_contract(request)
    if not platform_contract.mismatch(seen):
        return None
    job_id = str(kwargs.get("job_id") or getattr(request, "id", "") or "")
    # back on the queue WITH A COUNTDOWN: the wait is the broker's, never a sleeping worker slot
    return platform_contract.hold_for_update(
        job_id, seen=seen, first_held=platform_contract.held_since(request),
        requeue=lambda countdown, headers: run_simulation.apply_async(
            kwargs=kwargs, task_id=job_id, headers=headers, countdown=countdown))


# THE GEOMETRY TASKS ACK LATE TOO, for the pipeline task's reason (above). dev-areen, 2 Nov, six uploads at
# once on one worker's two check slots: acked early, each running check freed its prefetch slot at start,
# so the worker reserved the next two checks and sat on them - out of the queue list (the console's line
# could only say "Waiting to start…", never "Queued behind N"), out of the demand the autoscaler reads, and
# out of reach of any machine it would add. Acked late, the two running checks hold the two slots and the
# rest wait in the list, where they are counted, said and taken by the next free slot on any machine.
@celery_app.task(
    name="worker.tasks.scout_geometry",
    bind=False,
    max_retries=0,
    acks_late=True,
    # the application's numbers: the API reads a check through a time box built from them
    soft_time_limit=SCOUT_SOFT_LIMIT_S,
    time_limit=SCOUT_HARD_LIMIT_S,
)
def scout_geometry(**kwargs) -> dict:
    # THE GEOMETRY CHECK runs on the worker because reading CAD and drawing it need the mesh
    # toolchain the API image does not carry. It runs on the `geometry_checks` queue (celery_app.py
    # task_routes), which every worker drains from a slot of its own, so an upload is drawn while a
    # mesh job runs beside it rather than after it.
    from meshpipeline.adapters.pipeline_execution.geometry_running import running
    from meshpipeline.application.geometry_check import run_geometry_check
    # COUNTED WHILE IT RUNS (geometry_running): the fleet's demand sees checks in flight, not only queued
    with running(_task_id(scout_geometry, f"geometry-check-{kwargs.get('session_id', '')}")):
        return run_geometry_check(**kwargs)


@celery_app.task(
    name="worker.tasks.name_geometry",
    bind=False,
    max_retries=0,
    acks_late=True,
    soft_time_limit=NAMING_SOFT_LIMIT_S,
    time_limit=NAMING_HARD_LIMIT_S,
)
def name_geometry(**kwargs) -> dict:
    # THE NAMING runs once the user has said what the part is: the pictures the scout stored and
    # the user's words go to the vision model together. Same queue as the scout - the user is
    # waiting on this one too.
    from meshpipeline.adapters.pipeline_execution.geometry_running import running, waiting
    from meshpipeline.application.geometry_check import run_geometry_naming, scout_still_running
    yielded = int(kwargs.pop(NAMING_YIELDED, 0) or 0)
    task_id = _task_id(name_geometry, f"geometry-naming-{kwargs.get('session_id', '')}")
    # A NAMING THAT COULD ONLY WAIT GIVES ITS SLOT TO A TASK THAT IS WAITING (shared dev, 2 Nov: the stud
    # punch's scout and its naming - waiting on that scout - held both of the worker's two slots for four
    # minutes, while the Camaro's naming, a half-minute model call on a part already scouted, sat queued
    # behind them until the user gave up on it). Its own scout still at work and another task in the queue,
    # it goes back to the end of the queue and the slot takes the next task; bounded, so it never starves.
    if yielded < NAMING_YIELD_MAX and scout_still_running(str(kwargs.get("session_id") or "")) and waiting() > 0:
        # the same limits it was queued with (runtime/composition): the naming's own plus the FEA sizing that runs
        # after the stage is shown - the naming's own alone stopped a yielded naming's sizing mid-way (TIME-11)
        from meshpipeline.application.geometry_check import naming_task_limits
        soft, hard = naming_task_limits(str(kwargs.get("session_id") or ""))
        name_geometry.apply_async(kwargs={**kwargs, NAMING_YIELDED: yielded + 1}, task_id=task_id,
                                  soft_time_limit=soft, time_limit=hard)
        logger.info("geometry naming: its scout is still running and a task is waiting - back in the queue "
                    "(%d) - session=%s", yielded + 1, kwargs.get("session_id"))
        return {"status": "yielded", "yielded": yielded + 1}
    with running(task_id):
        return run_geometry_naming(**kwargs)


@celery_app.task(
    name="worker.tasks.read_part_words",
    bind=False,
    max_retries=0,
    acks_late=True,
    # the vision model's own limit is 3 minutes (cad/part_words.TIMEOUT_S); the pictures and the store besides
    soft_time_limit=300,
    time_limit=360,
)
def read_part_words(**kwargs) -> dict:
    # THE PARTS CHECKLIST BEFORE APPROVAL (application/part_matches): the user's words about parts tied to the
    # check's parts by the vision model, while the user waits on the card. The geometry queue: the same worker
    # slot as the naming, the same toolchain-free model call.
    from meshpipeline.adapters.pipeline_execution.geometry_running import running
    from meshpipeline.application.part_matches import run_reading
    with running(_task_id(read_part_words, f"part-words-{kwargs.get('session_id', '')}")):
        return run_reading(**kwargs)


@celery_app.task(
    name="worker.tasks.engineer_talk",
    bind=False,
    max_retries=0,
    acks_late=True,
    # (no time limit here: the chat's worker runs its turns as threads, which celery cannot stop - the turn keeps its own
    # clock, application/engineer_chat.TURN_STOP_S)
)
def engineer_talk(**kwargs) -> dict:
    # THE AI MESH ENGINEER ANSWERS ONE MESSAGE (addendum 1): an FEA solid's chat at the plan step and after a run,
    # from the job record. A queue of its own (celery_app.task_routes), counted while it runs as a chat turn.
    # One conversation's turns go one after the other (talk_order); no other conversation is waited on.
    from meshpipeline.adapters.pipeline_execution.geometry_running import RUNNING_TALK_KEY_TEMPLATE, running
    from meshpipeline.adapters.pipeline_execution.talk_order import in_order, talk_task_id
    from meshpipeline.application.engineer_chat import run_talk
    session_id, key = str(kwargs.get("session_id") or ""), str(kwargs.get("key") or "")
    with running(talk_task_id(session_id, key), template=RUNNING_TALK_KEY_TEMPLATE), \
            in_order(session_id, key) as behind_own_s:
        return run_talk(**kwargs, behind_own_s=behind_own_s)


@celery_app.task(
    name=study_cfg.STUDY_TASK,
    bind=False,
    max_retries=0,
    # acknowledged on receipt (celery_app.task_acks_late=False): a lost worker is never re-run by the broker; the study
    # records it as stalled (application/study_service.reap). NO TIME LIMIT (Areen, 16 Dec): a build stops only on the
    # engineer's own stall rule (engineer/routes/base.STALL_S).
)
def study_worker_turn(**kwargs) -> dict:
    # A STUDY WORKER OPUS BUILDS ONE POINT (workspace package 04, spec 6.2): the lead's brief, built by a full engineer
    # with its own record, on the study queue so studies never slow another user's chat (application/study_workers).
    # (not marked as a running geometry check: the study queue's fleet is sized apart, deploy/gcp/worker/study_workers)
    from meshpipeline.application.study_workers import run_worker
    return run_worker(str(kwargs.get("study_id") or ""), int(kwargs.get("build") or 0))


def start_study_worker(*, study_id: str, build: int) -> None:
    """The study engine's starter (application/study_service): one worker on the study queue, its task id fixed by
    the study and build so a second start of the same worker is the same task."""
    study_worker_turn.apply_async(kwargs={"study_id": str(study_id), "build": int(build)},
                                  task_id=f"study-{study_id}-b{int(build)}", queue=study_cfg.STUDY_QUEUE)


STUDY_VIEW_TASK = "worker.tasks.study_build_view"


@celery_app.task(name=STUDY_VIEW_TASK, bind=False, max_retries=0)
def study_build_view(**kwargs) -> dict:
    # THE BACKFILL OF A FAMILY OR STUDY BUILD'S 3D VIEW (19 Dec): a build delivered before its worker kept its view gets
    # it made from its kept mesh, on a worker that has the meshers (application/study_workers.remake_view). Seconds to
    # a minute; asked for once by a read (application/build_mesh.ask_remake).
    from meshpipeline.application.study_workers import remake_view
    return remake_view(str(kwargs.get("study_id") or ""), int(kwargs.get("build") or 0))


def ask_study_build_view(*, study_id: str, build: int) -> None:
    """The build-mesh remaker (runtime/composition installs it): one remake on the geometry queue."""
    study_build_view.apply_async(kwargs={"study_id": str(study_id), "build": int(build)},
                                 task_id=f"study-view-{study_id}-b{int(build)}-{uuid.uuid4().hex[:6]}")


def _install_study_starter() -> None:
    # (the queue's own adapter fills the study engine's port, as the composition root does for the launcher: the
    # application never imports this module)
    from meshpipeline.application import family_probe, study_service, version_service
    study_service.configure(starter=start_study_worker)
    # (a family's count test meshes the part where the lead's turn runs: the chat's worker has the meshers)
    version_service.use_count_probe(family_probe.probe)


_install_study_starter()


@celery_app.task(
    name="worker.tasks.engineer_preread",
    bind=False,
    max_retries=0,
    acks_late=True,
    # the part's first reading (a 255-face IGES: about 100 s on a busy worker) and the store besides
    soft_time_limit=600,
    time_limit=660,
)
def engineer_preread(**kwargs) -> dict:
    # THE ENGINEER READS THE PART WHEN THE CHECK FINISHES (17 Dec): the scene a talk turn needs, kept beside the record,
    # so the first question is not answered after the part's first reading. The geometry queue, as the talk turn.
    from meshpipeline.adapters.pipeline_execution.geometry_running import running
    from meshpipeline.application.engineer_part import preread
    with running(_task_id(engineer_preread, f"engineer-preread-{kwargs.get('session_id', '')}")):
        return preread(**kwargs)


@celery_app.task(
    name="worker.tasks.measure_walls",
    bind=False,
    max_retries=0,
    soft_time_limit=600,
    time_limit=660,
)
def measure_walls(**kwargs) -> dict:
    # THE WALLS OF A PART CHECKED BEFORE IT WAS FEA (geometry_check.measure_if_missing): asked for at a chat turn's end,
    # measured here because it is CAD work and the chat's worker holds a hundred conversations
    from meshpipeline.adapters.pipeline_execution.geometry_running import running
    from meshpipeline.application.geometry_check import measure_if_missing
    with running(_task_id(measure_walls, f"measure-walls-{kwargs.get('session_id', '')}")):
        return {"measured": measure_if_missing(str(kwargs.get("session_id") or ""), str(kwargs.get("owner_id") or ""))}


def _sizing_limits() -> tuple[int, int]:
    from meshpipeline.application.geometry_check import SIZING_MARGIN_S
    from meshpipeline.engines.fea_plan_options import BUDGET_S
    return int(BUDGET_S + SIZING_MARGIN_S), int(BUDGET_S + SIZING_MARGIN_S + 60)


@celery_app.task(
    name="worker.tasks.watch_fea_sizing",
    bind=False,
    max_retries=0,
    acks_late=True,
    # a look takes a moment; the limits are for the sizing it runs here when the VM failed it (TIME-21)
    soft_time_limit=_sizing_limits()[0],
    time_limit=_sizing_limits()[1],
)
def watch_fea_sizing(**kwargs) -> dict:
    # TIME-21: ONE LOOK AT A BIG FEA SIZING ON A VM OF ITS OWN (application/big_sizing.watch). The naming task gave
    # its slot back when it sent the sizing away; this look takes a slot for a moment, queues the next one, and stores
    # the result when it lands - or sizes it here, as before, when the VM failed it.
    from meshpipeline.adapters.pipeline_execution.geometry_running import running
    from meshpipeline.application.big_sizing import watch
    with running(_task_id(watch_fea_sizing, f"fea-sizing-{kwargs.get('session_id', '')}")):
        return {"status": watch(str(kwargs.get("session_id") or ""), str(kwargs.get("token") or ""),
                                dict(kwargs.get("handle") or {}), kwargs.get("interpretation"))}


#: the naming's yields so far (a task argument the naming body never sees), and how many it may make: each
#: one lets a waiting task run first, so a busy queue can never keep a naming from its turn for long
NAMING_YIELDED = "naming_yielded"
NAMING_YIELD_MAX = 12


def _task_id(task, fallback: str) -> str:
    request = getattr(task, "request", None)
    return str(getattr(request, "id", None) or fallback)


@celery_app.task(
    name="worker.tasks.shell_check_geometry",
    bind=False,
    max_retries=0,
    soft_time_limit=SHELL_CHECK_LIMIT_S + 120,
    time_limit=SHELL_CHECK_LIMIT_S + 180,
)
def shell_check_geometry(**kwargs) -> dict:
    # SHSTAGE-2: AN FEA PART'S SHELL CHECK, started once the part is measured: its mid-surface found and
    # drawn for the stage's "Mesh as" choice. Same queue as the scout and the naming (the user is on the
    # stage); the extraction runs in a child process with its own time limit (application/shell_check).
    from meshpipeline.application.shell_check import run_shell_check
    return run_shell_check(**kwargs)


async def launch(db, job_id: str, payload: dict) -> None:
    # Strip the envelope (schema_version) and fill gaps HERE, exactly as the deferred backend
    # does via run_from_job → to_run_kwargs. run_pipeline takes no **kwargs, so passing the
    # raw payload (which carries schema_version) would make run_simulation(**payload) raise
    # TypeError inside the worker - after the API already told the user meshing started. Both
    # backends must reconstruct run kwargs through the ONE contract, never splat the raw payload.
    from meshpipeline.application import platform_contract
    from meshpipeline.application.dispatch_contract import to_run_kwargs
    # stamped with the run contract this API speaks: a worker that speaks another holds the job
    # until one that matches takes it (application/platform_contract)
    run_simulation.apply_async(kwargs=to_run_kwargs(payload, where=f"celery launch job {job_id}"),
                               task_id=job_id, headers=platform_contract.headers())
    logger.info("pipeline dispatched via celery - job_id=%s", job_id)


async def revoke(job_id: str) -> None:
    # The task id IS the job id (see `launch`), so the broadcast names exactly one task. Without
    # `terminate`: a task still on the queue is discarded when a worker reaches it; one already
    # running is left to the execution fence, which refuses its result. The revoked set lives in
    # worker memory, so a worker restarted in between may still take the message - and then
    # claim_delivery refuses it as already terminal. Two guards, either one sufficient.
    # Off the event loop: the broadcast talks to the broker, and a slow broker must not stall the
    # request that already made the cancel durable.
    await asyncio.to_thread(celery_app.control.revoke, job_id)
    logger.info("pipeline launch revoked via celery - job_id=%s", job_id)
