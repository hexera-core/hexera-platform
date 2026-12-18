# Responsibility: Run one pipeline execution end to end, from dispatch to a durable terminal result.
# Owns: run entry, generation and ownership acquisition, checkpoint threading, graph execution, and terminalization.
# Boundaries: it orchestrates.
# Collaborates with: pipeline/graph.py, application/execution_fence.py and application/terminal_finalize.py.
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import meshpipeline.agents.builder.settings as bcfg
import meshpipeline.agents.intake.settings as icfg
import meshpipeline.agents.reviewer.settings as rcfg
import meshpipeline.settings.policy as polcfg
import meshpipeline.settings.providers as provcfg
import meshpipeline.settings.runtime as rtcfg
from meshpipeline.application.worker_handoff import WorkerDraining

logger = logging.getLogger(__name__)

# The last-resort backend execution identity, used whenever PIPELINE_EXECUTION_ID is empty (direct
# runs, tests, and every Celery run: the Celery task id is never used here, and it would not help
# because launch sets task_id=job_id). It is stable per OS PROCESS: a redelivery that lands in the
# SAME live process shares it; a fresh process is a fresh execution. It is derived lazily and
# re-derived when the pid changes, because Celery imports this module in the parent BEFORE forking
# its pool children - an import-time value would be shared by every child and by every replacement
# child after an OOM kill or hard time limit, and the lease would then treat a takeover by another
# process as a same-execution resume (no generation bump, outgoing fence left live).
_PROCESS_RUN_ID: tuple[int, str] | None = None


def _process_run_id() -> str:
    global _PROCESS_RUN_ID
    pid = os.getpid()
    if _PROCESS_RUN_ID is None or _PROCESS_RUN_ID[0] != pid:
        _PROCESS_RUN_ID = (pid, uuid.uuid4().hex)
    return _PROCESS_RUN_ID[1]


def _backend_execution_id(job_id: str) -> tuple[str, str]:
    backend = (provcfg.PIPELINE_BACKEND or "direct").strip()[:32] or "direct"
    exec_id = (provcfg.PIPELINE_EXECUTION_ID or "").strip() or f"proc-{_process_run_id()}"
    return backend, exec_id


async def _persist_orphans(owner_id: str, job_id: str, orphans) -> None:
    if not orphans:
        return
    try:
        from meshpipeline.persistence.repositories.reconciliation_repository import (
            ReconciliationRepository,
        )
        from meshpipeline.persistence.session import get_db as _get_db
        repo = ReconciliationRepository()
        async with _get_db() as _db:
            for _o in orphans:
                await repo.record_orphan(
                    _db, owner_id=owner_id, job_id=uuid.UUID(job_id),
                    delivery_attempt=_o.delivery_attempt, logical_key=_o.logical_key,
                    artifact_type=_o.artifact_type, object_key=_o.object_key,
                    object_checksum=_o.checksum, object_size=_o.size_bytes)
            await _db.commit()
    except Exception as _exc:  # noqa: BLE001
        logger.error("could not persist orphan reconciliation records for job %s: %s", job_id, _exc)


async def dispatch(db, job_id: str, payload: dict) -> None:
    from meshpipeline.application.dispatch_contract import validate
    from meshpipeline.contracts.pipeline_execution import get_pipeline_launcher
    from meshpipeline.persistence.repositories.job_repository import JobRepository

    validate(payload, where=f"dispatch job {job_id}")
    await JobRepository().set_dispatch_payload(db, uuid.UUID(job_id), payload)
    await db.commit()
    await get_pipeline_launcher().launch(db, job_id, payload)
    # AFTER the backend accepted, never before: a launch that raises must leave no successful
    # submission timestamp behind, and the caller's `mark_launch_failed` records that case.
    #
    # BEST EFFORT, DELIBERATELY. The job is running by this point. If recording the acceptance
    # failed loudly, the caller's handler would report "nothing is running" and mark a launch
    # failure for a job the broker had already taken - a false failure is far worse than missing
    # bookkeeping, and this is observability, not the product action.
    try:
        import meshpipeline.settings.providers as _provcfg
        await JobRepository().mark_launched(db, uuid.UUID(job_id), _provcfg.PIPELINE_BACKEND)
        await db.commit()
    except Exception as exc:  # noqa: BLE001 - the launch already succeeded; never undo that
        logger.error("dispatch: job %s launched but its submission record failed: %s", job_id, exc)


def run_from_job(job_id: str) -> dict:
    import asyncio

    # ONE event loop for load-and-validate: the async engine is process-cached, so a second
    # asyncio.run() would find it bound to the loop the first one already closed - and the
    # failure we most need to record (an unusable payload) is exactly when that would bite.
    # That reasoning covers this function's own two calls, but `run_pipeline` below opens ANOTHER
    # loop, and asyncpg binds a pooled connection's futures to the loop that opened it. Leaving a
    # live connection in the pool here hands the next loop something it cannot await
    # ("got Future attached to a different loop"). Disposing inside this loop - the only place
    # that still can - closes them properly instead of abandoning them.
    async def _load_then_release():
        try:
            return await _load_and_validate(job_id)
        finally:
            from meshpipeline.persistence.session import dispose_engine
            await dispose_engine()

    kwargs = asyncio.run(_load_then_release())
    logger.info("one-shot pipeline run - job_id=%s (%d run kwargs)", job_id, len(kwargs))
    return run_pipeline(**kwargs)


async def _load_and_validate(job_id: str) -> dict:
    from meshpipeline.application.dispatch_contract import DispatchContractError, to_run_kwargs

    payload = await _load_payload(job_id)
    if payload is None:
        raise SystemExit(f"job {job_id} has no dispatch_payload - nothing to run "
                         "(was it dispatched through application.pipeline_run.dispatch?)")
    try:
        return to_run_kwargs(payload, where=f"job {job_id} dispatch_payload")
    except DispatchContractError as exc:
        logger.error("one-shot pipeline run - unusable dispatch_payload for job %s: %s", job_id, exc)
        await _mark_payload_unusable(job_id, str(exc))
        raise SystemExit(f"job {job_id}: {exc}") from exc


async def _mark_payload_unusable(job_id: str, reason: str) -> None:
    try:
        from meshpipeline.persistence.repositories.job_repository import JobRepository
        from meshpipeline.persistence.session import get_db
        async with get_db() as db:
            await JobRepository().mark_launch_failed(
                db, uuid.UUID(job_id), f"unusable dispatch_payload: {reason}"[:2000])
    except Exception as exc:  # noqa: BLE001 - best effort; the SystemExit above is the real signal
        logger.error("could not record unusable dispatch_payload for job %s: %s", job_id, exc)


async def _load_payload(job_id: str) -> dict | None:
    from meshpipeline.persistence.repositories.job_repository import JobRepository
    from meshpipeline.persistence.session import get_db
    async with get_db() as db:
        return await JobRepository().get_dispatch_payload(db, uuid.UUID(job_id))


def _geometry_provenance(state) -> dict | None:
    from meshpipeline.pipeline.geometry_state import geometry_ref
    ref = geometry_ref(state)
    return ref.to_payload() if ref else None


async def _classify_checkpoint(thread_id: str) -> str:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    import meshpipeline.errors as _errors
    from meshpipeline.contracts.geometry_source import GeometrySourceError
    from meshpipeline.errors import FailureClass
    from meshpipeline.pipeline.graph import build_graph

    dsn = provcfg.POSTGRES_DSN.replace("+asyncpg", "").replace("+psycopg", "")
    try:
        async with AsyncPostgresSaver.from_conn_string(dsn) as cp:
            # The saver owns its own tables and creates them on first use. Without this a brand
            # new deployment has no `checkpoints` relation, the read raises UndefinedTable, and
            # the classifier reports an unreadable checkpoint - so the very first job on a fresh
            # install would fail instead of starting from START. setup() is idempotent.
            await cp.setup()
            # Reads are deliberately unfenced - a legitimate restart must be able to look at its
            # own thread before it owns anything else.
            snapshot = await build_graph(checkpointer=cp).aget_state(
                {"configurable": {"thread_id": thread_id}})
    except Exception as exc:  # noqa: BLE001 - narrowed immediately
        _fc = _errors.classify_exception(exc, "postgres").failure_class
        _unreachable = _fc in (FailureClass.DEPENDENCY_DOWN, FailureClass.PROVIDER_TRANSIENT)
        if _unreachable and not polcfg.REQUIRE_DURABLE_CHECKPOINTER:
            # The SAME policy the execution path already applies: where durable checkpointing is
            # not required, an unreachable store degrades to in-process checkpoints, and an
            # in-process saver has no prior thread. Saying "absent" here is that reality, not a
            # new fallback - and where durable checkpointing IS required the run still fails.
            logger.warning("checkpoint classify: store unreachable and durable checkpointing is "
                           "not required - treating this thread as absent: %s", exc)
            return "absent"
        cls = FailureClass.DEPENDENCY_DOWN if _unreachable else FailureClass.INTERNAL
        logger.error("checkpoint classify: thread unreadable (%s): %s", cls.value, exc)
        raise GeometrySourceError("the saved execution state could not be read",
                                  failure_class=cls, dependency="checkpoint_store") from exc

    from meshpipeline.application.fenced_checkpointer import disposition_of
    return disposition_of(snapshot)


def _coerce_source_ref(value):
    from meshpipeline.contracts.geometry_source import GeometrySourceRef
    if value is None or value == "" or value == {}:
        return None
    if isinstance(value, GeometrySourceRef):
        return value
    return GeometrySourceRef.from_payload(value)


def _coerce_interpretation_ref(value):
    from meshpipeline.contracts.geometry_source import GeometryInterpretationRef
    if value is None or value == "" or value == {}:
        return None
    if isinstance(value, GeometryInterpretationRef):
        return value
    return GeometryInterpretationRef.from_payload(value)


class JobRequest:

    __slots__ = ("job_id", "owner_id", "geometry_source", "geometry_interpretation",
                 "session_id", "request_txt",
                 "review_brief_txt", "intake_patches", "dimensionality", "purpose",
                 "input_kind", "requested_mesh_fidelity", "effective_mesh_fidelity",
                 "mesh_fidelity_source", "fidelity_policy_version", "sample_id",
                 "user_dispute", "mesh_engine", "domain", "engine_params",
                 "approved_snapshot_id", "approved_patch_contract",
                 "approved_intent_fingerprint", "intake_events",
                 "requested_extents", "reference_length_m", "requirements_strict",
                 "flow_axis", "repair_directives", "review_continuation", "user_notes",
                 "meshing_standard", "repair_goal")

    def __init__(self, job_id, owner_id="dev-user", geometry_source=None,
                 geometry_interpretation=None, session_id="",
                 request_txt="", review_brief_txt="",
                 intake_patches=None, dimensionality="", purpose="", input_kind="",
                 requested_mesh_fidelity=None, effective_mesh_fidelity="",
                 mesh_fidelity_source="", fidelity_policy_version="", sample_id=None,
                 user_dispute=None, mesh_engine="", domain="", engine_params=None,
                 approved_snapshot_id="", approved_patch_contract=None,
                 approved_intent_fingerprint="", intake_events=None,
                 requested_extents=None, reference_length_m=None,
                 requirements_strict=True, flow_axis=None,
                 repair_directives=None, review_continuation=False, user_notes=None,
                 meshing_standard=None, repair_goal=None):
        self.job_id           = job_id
        self.owner_id         = owner_id
        # Replayed only once the claim has bound the tenant these records file under. They are
        # carried here rather than written at dispatch because the writer needs an owner taken
        # from the job ROW, and nothing has read that row yet at dispatch time.
        self.intake_events    = list(intake_events or [])
        # The COMPLETE approved reference, parsed on the way in. A partially populated snapshot is
        # rejected here rather than at the point of use: this object is what every entry - Celery,
        # Cloud Run, retry, resume - hands to execution, and a run that cannot say which bytes it
        # was approved for must not reach the graph at all.
        self.geometry_source  = _coerce_source_ref(geometry_source)
        # The physical meaning the run was approved under. Parsed here for the same reason the
        # source is: a run that cannot say what its coordinates MEAN must not reach the graph.
        self.geometry_interpretation = _coerce_interpretation_ref(geometry_interpretation)
        self.session_id       = session_id
        self.request_txt      = request_txt
        self.requested_extents  = dict(requested_extents) if requested_extents else None
        self.reference_length_m = (None if reference_length_m is None
                                   else float(reference_length_m))
        # default TRUE: a dispatch that never says otherwise keeps the blocking contract -
        # near-miss delivery is opt-out only through an approval that carries the bit
        self.requirements_strict = bool(requirements_strict)
        self.flow_axis = (str(flow_axis).strip().lower() if flow_axis else None)
        self.review_brief_txt = review_brief_txt
        self.intake_patches   = intake_patches
        self.dimensionality   = dimensionality
        # user-declared use case + submitted geometry kind (engines-as-tools)
        self.purpose          = (purpose or "").strip()
        self.input_kind       = (input_kind or "").strip()
        # mesh-detail preference. When the payload carries the resolved trio we keep it verbatim
        # (it is what was approved and fingerprinted); when it carries only a requested value - or
        # nothing - we resolve it with the SAME shared policy every other layer uses. Either way the
        # result is validated, so an inconsistent trio fails here rather than reaching the engines.
        from meshpipeline.pipeline.enums import (
            FIDELITY_POLICY_VERSION as _FPV,
        )
        from meshpipeline.pipeline.enums import (
            assert_fidelity_consistent as _assert_fid,
        )
        from meshpipeline.pipeline.enums import (
            canonical_mesh_fidelity as _canon_fid,
        )
        from meshpipeline.pipeline.enums import (
            resolve_mesh_fidelity as _resolve_fid,
        )
        if effective_mesh_fidelity and mesh_fidelity_source:
            _rq = _canon_fid(requested_mesh_fidelity)
            self.requested_mesh_fidelity = None if _rq is None else _rq.value
            self.effective_mesh_fidelity = str(effective_mesh_fidelity).strip().lower()
            self.mesh_fidelity_source    = str(mesh_fidelity_source).strip().lower()
        else:
            _rq2, _ef, _src = _resolve_fid(requested_mesh_fidelity)
            self.requested_mesh_fidelity = None if _rq2 is None else _rq2.value
            self.effective_mesh_fidelity = _ef.value
            self.mesh_fidelity_source    = _src.value
        self.fidelity_policy_version = str(fidelity_policy_version or _FPV)
        _assert_fid(requested=self.requested_mesh_fidelity,
                    effective=self.effective_mesh_fidelity,
                    source=self.mesh_fidelity_source,
                    policy_version=self.fidelity_policy_version)
        self.sample_id        = sample_id
        # {"flags": [...], "comment": str, "of_job_id": str} - a user dispute of a
        # delivered mesh; empty/None = normal run. See graph.PipelineState.user_dispute.
        self.user_dispute     = user_dispute or {}
        # A PARKED REPAIR RUN'S RE-RUN: the replayed and engineer-decided repair directives the
        # repair node plays before its rules planner. review_continuation marks it as the same
        # purchase as the parked run (it was not admitted again and is charged once, at its end).
        self.repair_directives = [dict(d) for d in (repair_directives or [])]
        self.review_continuation = bool(review_continuation)
        # WHAT THIS RUN IS FINISHING FOR (pipeline/repair_goal.py). VALIDATED HERE, at the one
        # place every entry - Celery, Cloud Run, retry, resume - passes through: the threshold
        # inside it is a customer-supplied number that can widen what commits without a reviewer,
        # so a request that does not validate must not reach the graph at all. {} is no goal
        # declared, which is byte-for-byte the run this field did not exist for.
        self.repair_goal = self._goal_request(repair_goal)
        # THE USER'S OWN NOTES, word for word (contracts/user_notes): read by every route's AI
        # steps and answered per requirement on the result. Empty for a run with none.
        from meshpipeline.contracts.user_notes import clean as _clean_notes
        self.user_notes = _clean_notes(user_notes)
        # THE TEAM'S MESHING STANDARD as approved with the run (engines/meshing_standard): None for an
        # organisation that has none - the run is then exactly the run it always was (STD-3).
        self.meshing_standard = dict(meshing_standard) if isinstance(meshing_standard, dict) else None
        # user's explicit engine choice from intake ('cfmesh'/'snappy'; '' = auto).
        # Pins state['engine'] so resolution keeps it - the user has the final word.
        self.mesh_engine      = (mesh_engine or "").strip().lower()
        # DESCRIPTIVE task label - reviewer context + corpus; nothing routes on it
        self.domain           = (domain or "").strip()
        # engine-NATIVE declared parameters (ParamSpec answers, one dict);
        # resolved against the engine's spec at seeding (defaults fill gaps)
        self.engine_params    = dict(engine_params or {})
        # DIAGNOSTIC PROVENANCE ONLY: ties this execution to the canonical intake snapshot the
        # user approved. It authorizes nothing (owner/session binding was already enforced at
        # approval), carries no secret, and never influences engine behaviour.
        self.approved_snapshot_id = str(approved_snapshot_id or "")
        # THE typed, fingerprinted approved patch contract (a dict, or None for a direct/internal
        # dispatch). This is the AUTHORITY the graph-admission gate checks the execution patch set
        # against - exactly, before the builder. Built once from the approval snapshot at confirm
        # time and carried verbatim through reconstruction; never re-derived from prose or manifests.
        self.approved_patch_contract = approved_patch_contract
        # the COMPLETE approved-intent fingerprint (engine/purpose/input_kind/dimensionality/
        # patches/engine_params). Re-verified at graph admission against the run's own fields.
        self.approved_intent_fingerprint = str(approved_intent_fingerprint or "")

    @staticmethod
    def _goal_request(value) -> dict:
        """The repair goal this run was dispatched with, in its canonical dict form, or {}.

        REFUSES RATHER THAN NORMALISES. The field carries a customer's auto-accept deviation
        threshold, and the one thing a bad value must never do is reach a session as a wider
        licence than the caller was entitled to - so an unparseable request raises here, before
        the graph, exactly as a half-written geometry snapshot does above.
        """
        if not value:
            return {}
        from meshpipeline.pipeline.repair_goal import parse
        return parse(value).to_state()


class _JobAdapter(logging.LoggerAdapter):

    def process(self, msg: str, kwargs: MutableMapping[str, Any]) -> tuple[str, MutableMapping[str, Any]]:
        job_id = (self.extra or {}).get("job_id", "?")
        return f"{msg} [job_id={job_id}]", kwargs


def _repair_section(final_state) -> dict:
    """The job API's `repair` section for this run (pipeline/repair_result.section). Never raises."""
    try:
        from meshpipeline.pipeline.repair_goal import choice_of
        from meshpipeline.pipeline.repair_result import section
        return section(final_state or {}, choice=choice_of(final_state or {}))
    except Exception:  # noqa: BLE001 - a view of the repair never costs the run its ending
        return {}


def _terminal_event_id(job_id: str) -> str:
    from meshpipeline.persistence.repositories.terminal_outbox_repository import dedup_key_for
    return dedup_key_for(job_id)


def execution_publisher(job_id: str, stage: str):
    from meshpipeline.application.execution_publisher import (
        execution_publisher as _ep,
    )
    return _ep(job_id, agent=stage)


def _pub(job_id: str, stage: str = "outcome"):
    from meshpipeline.contracts.event_stream import publisher
    return publisher(job_id, agent=stage)


def _incr_delivery_count(job_id: str) -> int:
    try:
        from meshpipeline.contracts.delivery_guard import record_attempt
        return record_attempt(job_id)
    except Exception as exc:
        logger.warning("_incr_delivery_count: delivery guard unavailable (%s) - assuming first delivery", exc)
        return 1


def _ladder_record(final_state, *, succeeded: bool, system_failure: bool, jlog) -> dict:
    # The ladder's closing record is an ACCOUNT, never a verdict: whatever goes wrong computing it
    # leaves the terminal status and message exactly as they would have been without it.
    try:
        from meshpipeline.pipeline.engine_fallback import final_record
        return final_record(final_state, succeeded=succeeded, system_failure=system_failure)
    except Exception as exc:  # noqa: BLE001
        jlog.warning("engine ladder: could not build the closing record (%s) - the verdict "
                     "stands without it", exc)
        return {}


def _attempts_shown(final_state, retry_count: int, *, jlog) -> int:
    # How many attempts started a mesher (pipeline/engine_fallback.attempts_made). An account, so
    # anything that goes wrong reading it falls back to the retry counter, as before.
    try:
        from meshpipeline.pipeline.engine_fallback import attempts_made
        return attempts_made(final_state,
                             succeeded=bool(final_state.get("executor_success")))
    except Exception as exc:  # noqa: BLE001
        jlog.warning("attempts: could not count the attempts that meshed (%s) - showing the "
                     "retry counter", exc)
        return int(retry_count)


def _emit_intake_events(job_id: str, intake_events: list) -> None:
    from meshpipeline.capture.logger import TrainingLogger
    tlogger = TrainingLogger(job_id)
    for _i, ev in enumerate(intake_events):
        ev_type    = ev.get("type", "")
        ev_payload = ev.get("payload", {})
        if ev_type:
            # Position in the intake stream. A re-delivery replays the same list in the same
            # order, so the index re-derives the same identity for the same event.
            tlogger.log(ev_type, ev_payload, op_id=f"intake:{_i}")
    logger.info(
        "_emit_intake_events: emitted %d events for job_id=%s",
        len(intake_events), job_id,
    )


def run_pipeline(
    job_id:                  str,
    owner_id:                str        = "dev-user",
    geometry_source:         dict | None = None,
    #: The immutable physical interpretation the job was approved under. Travels with the source
    #: because bytes alone cannot be meshed - their scale is a separate durable fact.
    geometry_interpretation: dict | None = None,
    session_id:              str        = "",
    request_txt:             str        = "",
    review_brief_txt:        str        = "",
    intake_patches:          list | None = None,
    dimensionality:          str        = "",
    purpose:                 str        = "",
    input_kind:              str        = "",
    # the mesh-detail preference is FOUR explicit fields - the user's own choice (nullable),
    # the deterministic operational tier, which of the two produced it, and the policy version.
    requested_mesh_fidelity: str | None = None,
    effective_mesh_fidelity: str        = "",
    mesh_fidelity_source:    str        = "",
    fidelity_policy_version: str        = "",
    intake_events:           list | None = None,
    user_dispute:            dict | None = None,
    mesh_engine:             str        = "",
    domain:                  str        = "",
    engine_params:           dict | None = None,
    approved_snapshot_id:    str        = "",
    approved_patch_contract: dict | None = None,
    approved_intent_fingerprint: str    = "",
    requested_extents:       dict | None = None,
    reference_length_m:      float | None = None,
    requirements_strict:     bool       = True,
    flow_axis:               str | None = None,
    repair_directives:       list | None = None,
    repair_goal:             dict | None = None,
    review_continuation:     bool       = False,
    user_notes:              list | None = None,
    meshing_standard:        dict | None = None,
) -> dict:


    # This job's existing capture files are deliberately KEPT on re-delivery. A takeover worker
    # recovers a crashed worker's claims BY READING THE FILE - the only channel it has, since the
    # worker that wrote them is gone. Clearing it first would rewrite every replayed record as a
    # second training example and make a disagreeing takeover undetectable. Keyed records dedupe
    # against the recovered claims; conflicting ones quarantine.
    # Records with no operation identity stay at-least-once across a re-delivery, which is the
    # documented contract for them: nothing can tell a re-delivery apart from a node legitimately
    # emitting the same event twice, and collapsing those would lose real work.

    # The run's own arguments, kept for the one case that needs them again: a run that dies before
    # it claims the job on a database that is unavailable is put back on the queue with exactly
    # these (application/unclaimed_requeue), never left pending with no task.
    from meshpipeline.application.unclaimed_requeue import RUN_KWARGS
    RUN_KWARGS.set({k: v for k, v in locals().items() if k != "RUN_KWARGS"})

    return asyncio.run(_run_async(JobRequest(
        intake_events=intake_events or [],
        job_id=job_id,
        owner_id=owner_id,
        geometry_source=geometry_source,
        geometry_interpretation=geometry_interpretation,
        session_id=session_id,
        request_txt=request_txt,
        review_brief_txt=review_brief_txt or "",
        intake_patches=intake_patches or [],
        dimensionality=dimensionality or "",
        purpose=purpose or "",
        input_kind=input_kind or "",
        requested_extents=requested_extents,
        reference_length_m=reference_length_m,
        requirements_strict=requirements_strict,
        flow_axis=flow_axis,
        requested_mesh_fidelity=requested_mesh_fidelity,
        effective_mesh_fidelity=effective_mesh_fidelity or "",
        mesh_fidelity_source=mesh_fidelity_source or "",
        fidelity_policy_version=fidelity_policy_version or "",
        mesh_engine=mesh_engine or "",
        domain=domain or "",
        engine_params=engine_params or {},
        user_dispute=user_dispute or {},
        repair_directives=repair_directives or [],
        repair_goal=repair_goal or {},
        review_continuation=review_continuation,
        user_notes=user_notes or [],
        meshing_standard=meshing_standard,
        approved_snapshot_id=approved_snapshot_id or "",
        approved_patch_contract=approved_patch_contract,
        approved_intent_fingerprint=approved_intent_fingerprint or "",
    )))


# THE run entry, captured as a stable object and PUBLISHED to the neutral dispatch_types seam. The
# dispatch contract derives its accepted/required field set from THIS (read via dispatch_types.
# run_entry), not from a module attribute lookup - a test (or anything else) rebinding `run_pipeline`
# must not silently redefine what a dispatch payload may contain. Registering here (rather than the
# contract importing this module) is what keeps dispatch_contract from importing the orchestrator.
from meshpipeline.application.dispatch_types import register_run_entry  # noqa: E402


def _asked_not_made(final_state, *, delivered: bool) -> list:
    """SHSTAGE-7b: the result's first line when the mesh kind asked for (a shell) is not what was delivered; [] when
    none. Never raises."""
    try:
        from meshpipeline.engines.shell_run import asked_not_made
        line = asked_not_made(final_state.get("openfoam_workspace") or "", delivered=delivered)
        return [line] if line else []
    except Exception:  # noqa: BLE001 - best effort
        return []


def _notes_remarks(final_state) -> list:
    """The 'From your notes' lines the delivered attempt's steps left (contracts/user_notes), then a line for each
    spot marked for a second look that no step spoke of (VER-18, engines/marked_spots); [] for a run with neither.
    Never raises: a remark is never worth a run. A shell asked for that was meshed as a solid before any shell run (a
    triangle file: fea_mesh_as_why) is always one of them, whichever driver ran."""
    said = _remarks_of_notes(final_state)
    why = str(final_state.get("fea_mesh_as_why") or "").strip()
    if why and why not in said:
        said = [why, *said]
    try:
        from meshpipeline.engines.marked_spots import result_lines
        return [*said, *result_lines(final_state, said)]
    except Exception:  # noqa: BLE001 - best effort (NOTE-3)
        return said


def _mark_results(final_state) -> list:
    """VER-mark12: the result's rows, one per mark of a change sent back (application/mark_results); [] for a run with no
    marks. Never raises."""
    try:
        from meshpipeline.application.mark_results import rows
        return rows(final_state, remarks=_notes_remarks(final_state))
    except Exception:  # noqa: BLE001 - best effort (NOTE-3)
        return []


def _engineer_said(final_state) -> list:
    """ADDENDUM 1: an FEA solid the AI mesh engineer delivered closes with the engineer's own report (from its job
    record: the delivered mesh's measured numbers) - never the notes lines of the steps it replaced. [] for any other
    run. Never raises."""
    try:
        from meshpipeline.contracts.user_notes import read_remarks
        rows = read_remarks(final_state.get("openfoam_workspace") or "", raw=True)
    except Exception:  # noqa: BLE001 - best effort (NOTE-3)
        return []
    return [str(r["text"]) for r in rows if r.get("by") == "mesh_engineer"]


def _remarks_of_notes(final_state) -> list:
    if _engineer_said(final_state):
        return []           # (the engineer's report is the closing's lead: no "From your notes" lines beside it)
    if not final_state.get("user_notes") and not final_state.get("meshing_standard"):
        return []
    try:
        from meshpipeline.contracts.user_notes import given_remark, read_remarks
        said = _plan_led(final_state.get("openfoam_workspace") or "",
                         read_remarks(final_state.get("openfoam_workspace") or "", raw=True))
        if said or not final_state.get("user_notes"):
            # a run with the team's meshing standard and no notes: only what a step said of it
            return said
        # NO STEP SAID WHAT IT DID WITH THEM: the result still says they were given to every attempt,
        # so the line never just vanishes (the exhaust header of the 2 Nov dry run: VMTK -> snappy,
        # and "From your notes" was gone from the result)
        ladder = final_state.get("engine_ladder") if isinstance(final_state.get("engine_ladder"), dict) else {}
        from meshpipeline.engines.registry import engine_label
        tried = [str(a.get("engine") or "") for a in ladder.get("attempts") or [] if isinstance(a, dict)]
        return [given_remark([engine_label(e) for e in (tried or [str(final_state.get("engine") or "")]) if e])]
    except Exception:  # noqa: BLE001 - best effort (NOTE-3)
        return []


#: the steps whose remark says what was asked against what was built (engines/mesh_requirements, cfd_requirements)
_ASKS_REMARKS = ("mesh_requirements", "cfd_requirements_plan")


def _plan_led(workspace, rows: list) -> list:
    """RESULT-3: the remarks' lines, the asks-against-built ones led by where the asks came from when that was not the
    notes. Every ask the flow conditions set (the proposal the user accepted, nothing typed): "From the plan you
    accepted: ...", and "in the plan" for "you asked for" - the car of 3 Dec typed no notes and read "From your notes:
    ... set, as asked". Any ask from the notes or the settings keeps the line as it was."""
    lines = [str(r.get("text") or "") for r in rows if isinstance(r, dict)]
    try:
        from meshpipeline.contracts.user_notes import PLAN_LEAD
        from meshpipeline.engines import mesh_requirements as MR
        from meshpipeline.engines.cfd_requirements import CONDITIONS_FROM
        sec = MR.read(workspace) if workspace else {}
        req = sec.get("requirements") if isinstance(sec, dict) else None
        asks = [r for r in ((req or {}).get("rows") or []) if isinstance(r, dict)]
        if not asks or {str(r.get("from") or "notes") for r in asks} != {CONDITIONS_FROM}:
            return lines
        out = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            text = str(r.get("text") or "")
            if r.get("by") in _ASKS_REMARKS and not text.startswith("From "):
                text = (PLAN_LEAD + " " + text.replace("you asked for", "in the plan")
                        .replace(", as asked", ", as planned").replace("than asked", "than planned"))
            out.append(text)
        return out
    except Exception:  # noqa: BLE001 - best effort (NOTE-3): the lines as they were
        return lines


def _engine_for_asks(session_id: str, req, request_txt: str, engine: str) -> tuple[str, str]:
    """ENG-asks (engines/cfd_requirements.engine_that_can): (the engine to mesh with, why in one plain line - "" for
    `engine`) from the notes the request card already read (application/part_matches.notes_for_run: no model call)
    and a wall treatment the user chose in the flow conditions. Only a flow mesh; never raises."""
    try:
        from meshpipeline.contracts import flow_conditions as FC
        from meshpipeline.engines import cfd_requirements as CR
        from meshpipeline.engines.purposes import topology_of
        from meshpipeline.engines.registry import engines_producing_topology
        topology = topology_of(getattr(req, "purpose", "") or "")
        if topology not in ("internal", "external"):
            return engine, ""
        from meshpipeline.application.part_matches import notes_for_run
        sec = notes_for_run(session_id, getattr(req, "user_notes", None), request_txt)
        c = FC.read(request_txt or "")
        chose_wall = bool(c and c.get("wall") == "resolved" and c.get("wall_said", True))
        if sec is None and not chose_wall:
            return engine, ""
        try:
            from meshpipeline.engines.capability import engines_for
            ladder = list(engines_for(topology, ""))
        except Exception:  # noqa: BLE001 - the engines that build this flow, by name
            ladder = []
        ladder = ladder or sorted(engines_producing_topology(topology))
        # ENG-tmp1: an ask not located on this part (its part names, the faces picked with the notes) never moves it
        from meshpipeline.application.geometry_confirmation import confirmed_regions
        return CR.engine_that_can(sec, engine, ladder, conditions_y_plus=chose_wall,
                                  regions=confirmed_regions(session_id), notes=getattr(req, "user_notes", None))
    except Exception:  # noqa: BLE001 - the engine as approved
        logger.warning("engine for the notes' asks: not decided - the approved engine stands", exc_info=True)
        return engine, ""


def _planner_model() -> str:
    from meshpipeline.engines.snappy.settings import PLANNER_MODEL
    return PLANNER_MODEL


RUN_ENTRY = register_run_entry(run_pipeline)


async def _run_async(req: JobRequest) -> dict:
    # Initialized before ANY raise-able statement: the crash handler reads it, and a job that
    # dies before the checkpointer section (e.g. a dispute whose parent was purged) must
    # crash-finalize with the intent fallback, not UnboundLocalError inside the handler.
    _checkpointer_ok = False
    # set once this delivery has claimed the job (application/unclaimed_requeue reads it on a crash)
    _job_claimed = False
    # THIS run's progress clock (contracts/progress_clock): what an earlier job in this process did
    # never keeps this one going past its deadline.
    from meshpipeline.contracts import progress_clock as _progress
    _progress.reset()
    # Unpack once; the body keeps working with the original local names.
    job_id           = req.job_id
    owner_id         = req.owner_id
    session_id       = req.session_id
    request_txt      = req.request_txt
    review_brief_txt = req.review_brief_txt
    intake_patches   = req.intake_patches
    dimensionality   = req.dimensionality
    purpose          = req.purpose
    input_kind       = req.input_kind
    sample_id        = req.sample_id
    # The APPROVED INTENT, captured before anything can fail. Its fingerprint was verified at
    # dispatch, so it stays authoritative even if the run later crashes and unwinds - which is
    # exactly when the terminal verdict needs it (see the crash handler at the end of this
    # function, and final_result.merge_durable_facts).
    _approved_payload_for_crash = {
        "mesh_engine": req.mesh_engine or "", "purpose": req.purpose or "",
        "input_kind": req.input_kind or "", "dimensionality": req.dimensionality or "",
        "approved_snapshot_id": req.approved_snapshot_id or "",
    }

    jlog = _JobAdapter(logger, {"job_id": job_id})
    from langgraph.checkpoint.memory import MemorySaver
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from meshpipeline.contracts.pipeline_state import STATE_SCHEMA_VERSION, PipelineState
    from meshpipeline.persistence.models import FailedReason, JobStatus
    from meshpipeline.persistence.repositories.job_repository import JobRepository
    from meshpipeline.pipeline.graph import build_graph

    _worker_engine = create_async_engine(
        provcfg.POSTGRES_DSN,
        echo=False,
        pool_size=2,
        max_overflow=3,
        pool_pre_ping=True,
    )
    AsyncSessionLocal = async_sessionmaker(
        bind=_worker_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )

    job_repo = JobRepository()

    try:
        # DELIVERY ADMISSION - the retry-storm guard and the atomic claim that decides whether
        # this delivery is the active worker. Both live in application/execution_fence, beside the
        # ownership they produce; the refusal comes back as data so this orchestrator keeps the
        # terminal side effects (publishing, disposing its own engine) it owns.
        from meshpipeline.application import execution_fence as _fence
        _refusal = await _fence.guard_redelivery(
            AsyncSessionLocal, job_repo, job_id, jlog=jlog,
            max_redeliveries=rtcfg.CELERY_MAX_REDELIVERIES,
            deliveries=_incr_delivery_count(job_id))
        if _refusal is not None:
            # The closing is said only when the guard FAILED the job; a stale copy it dropped
            # belongs to a run that is going on - or has ended - under its own authority.
            if _refusal.status == "failed":
                # the same sentence the job's final record renders (execution_fence: worker_lost)
                from meshpipeline.errors import FailureClass, user_message_for
                _pub(job_id).closing(user_message_for(FailureClass.WORKER_LOST),
                                     _terminal_event_id(job_id))
            await _worker_engine.dispose()
            return _refusal.detail

        _backend_name, _backend_exec_id = _backend_execution_id(job_id)
        # a full or restarting database is waited out here (the job stays queued), never failed
        _claimed = await _fence.claim_delivery_patiently(
            AsyncSessionLocal, job_repo, job_id, jlog=jlog,
            backend=_backend_name, backend_execution_id=_backend_exec_id)
        if isinstance(_claimed, _fence.DeliveryRefused):
            return _claimed.detail
        _job_claimed = True
        ownership, worker_token = _claimed.ownership, _claimed.worker_token
        # The intake transcript is written HERE, after the claim, because claiming is what binds
        # the tenant these records file under - taken from the job ROW, never from the dispatch
        # payload. Written any earlier there is no owner to file them under, so every one is
        # dropped; capture is fail-open, so the run still succeeds having retained nothing.
        if req.intake_events:
            _emit_intake_events(job_id, req.intake_events)
        # Stateless; used below for the heartbeat, the pre-finalize ownership check and the
        # fenced terminal transition.
        from meshpipeline.persistence.lease import LeaseRepository
        lease_repo = LeaseRepository()

        # RUN-BOUNDARY ADMISSION: does this run still match what the user approved? Both gates -
        # the exact-equality patch contract and the COMPLETE approved-intent fingerprint - and the
        # durable refusal that follows either belong to approved_patch_contract. They run before
        # any expensive work: no state, no graph, no builder, no executor, no native process.
        from meshpipeline.application import approved_patch_contract as _apc
        _admission_error = _apc.check_admission(req)
        if _admission_error is not None:
            _refusal_detail = await _apc.refuse_admission(
                AsyncSessionLocal, _admission_error, job_id=job_id,
                snapshot_id=req.approved_snapshot_id, job_repo=job_repo, jlog=jlog,
                publish=lambda msg: _pub(job_id).closing(msg, _terminal_event_id(job_id)))
            await _worker_engine.dispose()
            return _refusal_detail

        jlog.info("STEP mode: owner=%s", owner_id)

        # FREE THIS MACHINE'S DISK before the run writes to it. Finished jobs' workspaces and
        # previews are on the worker's own disk, and nothing else can see it to delete them
        # (application/maintenance/worker_disk.py). Kept: this job, and the parent of the dispute
        # it may be about to re-review. Never raises.
        from meshpipeline.application.maintenance import worker_disk as _wd
        _dispute_parent = str((req.user_dispute or {}).get("of_job_id", "") or "")
        await _wd.reclaim_quietly(AsyncSessionLocal, keep={job_id, _dispute_parent}, jlog=jlog)

        # THE execution entry. Whatever local path a previous process wrote into a checkpoint is
        # irrelevant here - this process resolves the tenant's row, reconciles it against the
        # approved snapshot, downloads into its OWN workspace and verifies the bytes before the
        # graph exists. A failure is terminal on purpose: meshing the wrong geometry is worse than
        # not meshing at all, and past this point the two are indistinguishable.
        from meshpipeline.application import geometry_materializer as _gm
        from meshpipeline.application import job_service as _js

        # CLASSIFY BEFORE FETCHING. The disposition of this generation's thread decides whether
        # the source bytes are needed at all, so it is read first. A run whose graph already
        # finished needs no geometry to be terminalized - and making it download the source would
        # mean a completed computation becomes unrecoverable the moment its input is deleted.
        # A checkpoint we cannot read is likewise no reason to pull bytes we will never use.
        _ckpt_generation = ownership.execution_generation if ownership is not None else 0
        _ckpt_thread = f"{job_id}:s{STATE_SCHEMA_VERSION}:g{_ckpt_generation}"
        # EXECUTION PREPARATION: resolve the checkpoint disposition and materialize the geometry.
        # Both failures - an unreadable checkpoint and unmaterializable geometry - are terminal
        # BEFORE execution and share one classified shape, so geometry_materializer owns them.
        # The one closing a run refused before it begins says (a refused geometry here, a second look
        # at a mesh kept nowhere below, VER-17).
        _close_before_run = lambda msg: _pub(job_id).closing(msg, _terminal_event_id(job_id))  # noqa: E731
        # AIR-tmp4: a flow around a part whose file the user kept as the air round it meshes the part inside it
        from meshpipeline.engines.purposes import topology_of as _topology_of
        _air_region = False
        if _topology_of(getattr(req, "purpose", "") or "") == "external":
            from meshpipeline.application.geometry_confirmation import confirmed_air_region
            _air_region = await asyncio.to_thread(confirmed_air_region, str(session_id or ""))
        _prep = await _gm.prepare_for_execution(
            AsyncSessionLocal,
            job_id=job_id, geometry_source=req.geometry_source,
            geometry_interpretation=req.geometry_interpretation,
            classify_checkpoint=_classify_checkpoint, checkpoint_thread=_ckpt_thread,
            job_repo=job_repo, jlog=jlog,
            publish=_close_before_run,
            # an engine that reads the ECXML itself gets its parts placed, never fused
            engine=req.mesh_engine or "", air_region=_air_region)
        if _prep.refusal is not None:
            await _worker_engine.dispose()
            return _prep.refusal
        _materialized = _prep.materialized
        _disposition = _prep.disposition
        if _materialized is not None:
            # UNIT-7: the stage size is the size that gets meshed - a run that would stage the part a plain unit factor
            # away from the size confirmed on the check reads its file in the unit that makes it that size (said;
            # an inch propeller confirmed at 443 mm was meshed at 17 mm). Never a reason to stop a run here.
            try:
                from meshpipeline.application import true_size as _ts
                _materialized, _ts_said, _ts_v = await asyncio.to_thread(
                    _ts.settle, _materialized, session_id=str(session_id or ""), request_txt=request_txt or "",
                    inside=_topology_of(getattr(req, "purpose", "") or "") == "internal")
                jlog.info("true size before meshing (UNIT-7): %s ratio=%s%s", _ts_v.status, _ts_v.ratio,
                          f" - {_ts_said}" if _ts_said else "")
            except Exception:  # noqa: BLE001 - the delivered-mesh check still stands over the mesh
                jlog.warning("true size before meshing (UNIT-7) not judged", exc_info=True)

        from meshpipeline.pipeline.state_factory import (
            engine_provenance,
            make_pipeline_state,
            pin_selected_engine,
        )
        initial_state: PipelineState = make_pipeline_state(
            job_id=job_id,
            domain=req.domain,
            user_id=owner_id,
            session_id=session_id,
            geometry=_materialized.to_state() if _materialized else None,
            request_txt=request_txt,
            review_brief_txt=review_brief_txt or "",
            intake_patches=intake_patches or [],
            dimensionality=dimensionality or "",
            purpose=purpose or "",
            input_kind=input_kind or "",
            requested_mesh_fidelity=req.requested_mesh_fidelity,
            effective_mesh_fidelity=req.effective_mesh_fidelity,
            mesh_fidelity_source=req.mesh_fidelity_source,
            requested_extents=req.requested_extents,
            reference_length_m=req.reference_length_m,
            requirements_strict=req.requirements_strict,
            flow_axis=req.flow_axis,
            user_notes=req.user_notes,
            meshing_standard=req.meshing_standard,
            agent_model_configs={
                "builder":    {"model": bcfg.BUILDER_MODEL,  "temperature": bcfg.BUILDER_TEMPERATURE,    "max_tokens": bcfg.BUILDER_MAX_TOKENS},
                "reviewer":   {"model": rcfg.REVIEWER_MODEL, "temperature": rcfg.REVIEWER_TEMPERATURE,   "max_tokens": rcfg.REVIEWER_MAX_TOKENS},
                # No terminal-response entry: the run's final verdict is rendered by application
                # code from durable facts, so no model shapes it and there is no provenance to record.
                # capture provenance for the OTHER LLM surfaces too - the corpus
                # must record every model that shaped the sample
                "intake":     {"model": provcfg.DEEPSEEK_MODEL, "temperature": icfg.INTAKE_TEMPERATURE, "max_tokens": icfg.INTAKE_MAX_TOKENS},
                # the planner's OWN model (engines/snappy/settings.PLANNER_MODEL), not the builder's
                "planner":           {"model": _planner_model()},
                "engine_selector":   {"model": None},
                "search_summarizer": {"model": provcfg.SEARCH_SUMMARIZER_MODEL,
                                      "temperature": provcfg.SEARCH_SUMMARIZER_TEMPERATURE,
                                      "max_tokens": provcfg.SEARCH_SUMMARIZER_MAX_TOKENS},
            },
        )

        # THE USER'S ENGINE IS THE RUN'S ENGINE. Pinned into the state before the graph exists, so
        # node_engine_select honours it rather than deriving a candidate from the purpose. Placed
        # BEFORE dispute seeding on purpose: a dispute rebuild must use the engine the delivered
        # mesh came from, so the parent's pin wins below.
        async def _announce_engine(name: str) -> None:
            # Execution-scoped: ownership is verified per event, and a refusal propagates - a
            # superseded worker must not keep orchestrating. The graph binding at the bottom of
            # this function covers the run itself; orchestration before it must bind its own.
            from meshpipeline.application.execution_fence import execution_ownership as _own
            with _own(ownership, session_factory=AsyncSessionLocal):
                _e = execution_publisher(job_id, "engine_select")
                await _e.astage(op_id="pinned")
                # WORD-tmp5: what the engine builds, as the engine row says it on every run
                from meshpipeline.contracts.display_names import engine_builds as _label
                try:
                    _shown = _label(name)
                except Exception:  # noqa: BLE001 - the engine's own name still says which
                    _shown = name
                # the engine is picked for the user now (2026-11-13), so the line names it and claims nothing - but
                # an engine chosen for the user's own ask says that ask (ENG-asks, below)
                # ...and why, in one plain clause (contracts/display_names.MESH_ENGINE_WHY): the engine row's second fact
                from meshpipeline.contracts.display_names import MESH_ENGINE_WHY as _why_of
                _why = _why_of.get(str(name or "").strip(), "")
                await _e.anote(_engine_why or f"Mesh engine: {_shown}" + (f" - {_why}" if _why else ""), op_id="pinned")

        # ENG-asks: AN ENGINE THAT CAN SET WHAT THE NOTES ASK. The engine is picked for the user; when the notes the
        # card already read (NOTES-CFD-1: no model call here), or a wall treatment the user chose, ask what that engine
        # has no setting for (an absolute first layer or y+ on VMTK) and another engine of this job's ladder can set it,
        # the run meshes with that one and says why. Never an engine the user named, never a run that asks nothing.
        _engine_why = ""
        _asked_engine = str(req.mesh_engine or "")
        _engine_src0 = engine_provenance(req.intake_events, _asked_engine, dispute=bool(req.user_dispute))
        if _asked_engine and _engine_src0 == "suggested_confirmed":
            _for_asks = await asyncio.to_thread(_engine_for_asks, str(session_id or ""), req, request_txt,
                                                _asked_engine)
            if _for_asks[0] != _asked_engine:
                logger.info("engine for the notes' asks: %s -> %s - job_id=%s", _asked_engine, _for_asks[0], job_id)
                _asked_engine, _engine_why = _for_asks
        # EXTERNAL CFD ON THE AI MESH ENGINEER (engines/cfd_engineer): its route is the hex core, so the run starts
        # there unless the user named another engine themself (then the user's engine meshes, as before)
        from meshpipeline.engines import cfd_engineer as _CE
        _start = _CE.start_engine(str(purpose or ""), req.geometry_source, _asked_engine, _engine_src0)
        if _start is not None:
            _asked_engine, _engine_why = _start
        _pinned_engine = await pin_selected_engine(initial_state, _asked_engine, jlog=jlog,
                                                   publish=_announce_engine)

        # Engine-native params ONLY: resolved deterministically against the spec of the engine
        # that will ACTUALLY run (an unknown name above stays unpinned, so params resolve
        # against the default). The flow `topology` is NOT a param - it is a DERIVED FACT of
        # the purpose (external_cfd IS external flow; asking it twice is how `internal_cfd` +
        # `topology=external` became an accepted submission). It travels on the neutral
        # `flow_topology` state field, keeping engine_params to engine-native knobs only.
        from meshpipeline.engines.purposes import topology_of
        from meshpipeline.engines.registry import resolve_engine_params
        # (an engine chosen for the notes' asks starts from its own defaults: the parameters were the other engine's)
        initial_state["engine_params"] = resolve_engine_params(_pinned_engine, {} if _engine_why else req.engine_params)
        initial_state["flow_topology"] = topology_of(getattr(req, "purpose", "") or "")
        # THE LEAK SIZE the user confirmed on the stage (INS-8): every leak of the surface up to it
        # is closed for the mesh by each route's staging; read off the stored confirmation
        from meshpipeline.application.geometry_confirmation import confirmed_leak_closing
        initial_state["leak_closing"] = await asyncio.to_thread(confirmed_leak_closing, str(session_id or ""))
        # WHAT THE CHECK TOLD THE USER about the part and they went on with (CHECK-1, CHECK-3): said on the result
        from meshpipeline.application.geometry_confirmation import confirmed_check_said
        initial_state["check_said"] = await asyncio.to_thread(confirmed_check_said, str(session_id or ""))
        # LOOSE-1: SURFACES IN NO SOLID beside the solids, as the check measured them - a solid mesh leaves them out,
        # and the result says how much of the model that is (never a pass above application/loose_surface's share)
        from meshpipeline.application import loose_surface as _loose
        initial_state["loose_surface"] = await asyncio.to_thread(_loose.for_run, str(session_id or ""))
        # THE HOLES THE USER MARKED NOT AN OPENING (INS-54): the inside wrap closes the ones that open into the fluid
        from meshpipeline.application.geometry_confirmation import confirmed_closed_holes
        initial_state["closed_holes"] = await asyncio.to_thread(confirmed_closed_holes, str(session_id or ""))
        # WHICH WAY IS UP, as the user confirmed it on the stage (INS-9): the ground is laid under it
        from meshpipeline.application.geometry_confirmation import confirmed_up_axis
        initial_state["up_axis"] = await asyncio.to_thread(confirmed_up_axis, str(session_id or ""))
        # WHOSE REFERENCE LENGTH the far field is measured in (the user's when they typed it on the stage)
        from meshpipeline.application.geometry_confirmation import confirmed_reference_length_typed
        initial_state["reference_length_typed"] = await asyncio.to_thread(confirmed_reference_length_typed,
                                                                          str(session_id or ""))
        # AN FEA ASSEMBLY'S JOINTS, as the user confirmed them on the stage (bonded unless they said
        # contact); read off the stored confirmation, never the event loop's to wait on
        from meshpipeline.application.fea_check import confirmed_connection
        initial_state["fea_connection"] = await asyncio.to_thread(confirmed_connection, str(session_id or ""))
        from meshpipeline.application.fea_check import confirmed_gap_joins
        initial_state["fea_gap_joins"] = await asyncio.to_thread(confirmed_gap_joins, str(session_id or ""))
        # PLAN-fea-19/20: the single pairs the user set on the stage (each pair's type, an overlap's owner)
        from meshpipeline.application.fea_check import confirmed_pairs
        initial_state["fea_pairs"] = await asyncio.to_thread(confirmed_pairs, str(session_id or ""))
        # PLAN-fea-22: THE SIZE THE USER PICKED (the full-rules mesh unless they picked the quicker one)
        from meshpipeline.application.fea_check import confirmed_plan_choice
        initial_state["fea_plan_choice"] = await asyncio.to_thread(confirmed_plan_choice, str(session_id or ""))
        # PLANNED ONCE: where the stage kept the plans it made (the run reuses them for this very staged solid)
        from meshpipeline.application.fea_check import plans_object_key
        initial_state["fea_plans_object"] = plans_object_key(str(session_id or ""))
        # TIME-21: a sizing still on a VM of its own is given up now (the run sizes the mesh itself, as when it starts
        # first) and its VM released; where the stage's sizing ran is cited in the why record
        from meshpipeline.application.big_sizing import at_run_start as _sizing_at_run_start
        await asyncio.to_thread(_sizing_at_run_start, str(session_id or ""), str(job_id or ""))
        # NOTE-4: the notes tied to parts on the request card before approval, with the parts the user picked
        from meshpipeline.application.part_matches import for_run as _part_matches
        initial_state["part_matches"] = await asyncio.to_thread(
            _part_matches, str(session_id or ""), req.user_notes, request_txt)
        # SHSTAGE-5: SHELL OR SOLID, as settled on the stage at Proceed (solid when nothing says) - or a shell the
        # user asked for in a note on the request card after it
        # (a shell asked in a note on a triangle file is a solid, with the sentence the result says: fea_mesh_as_why)
        from meshpipeline.application.shell_check import confirmed_choice
        initial_state["fea_mesh_as"], initial_state["fea_mesh_as_why"] = await asyncio.to_thread(
            confirmed_choice, str(session_id or ""), req.user_notes)
        # SHSTAGE-8: a shell's elements as the user clicked them on the stage ("" when they left the control as it
        # started: the notes and settings decide, STD-4)
        from meshpipeline.application.shell_elements import confirmed as _confirmed_elements
        initial_state["fea_shell_elements"] = await asyncio.to_thread(_confirmed_elements, str(session_id or ""))
        # SURF-4: a surface file's wall thickness, as the stage read it from the user's words at Proceed
        from meshpipeline.application.surface_check import confirmed_thickness
        initial_state["fea_shell_thickness_mm"] = await asyncio.to_thread(confirmed_thickness, str(session_id or ""))
        # NOTE-spec1: THE MODEL SPEC the user saw and edited on the "Your model" panel - per body shell / solid / hex,
        # sizes, connections, constraints, loads, analyses - obeyed by the route and carried to the deck. A spec that
        # names how the bodies are meshed settles shell or solid (its words are the user's, and the latest); one that
        # says nothing leaves the run exactly as before (NOTE-9)
        from meshpipeline.application import model_spec as _SPEC
        # NOTE-spec10: the words said up to "go", kept at the approval, are read here - waited for with no clock, the
        # reading said on the run's progress, and a reading that could not be made said in one sentence
        if str(session_id or ""):
            async def _say_reading(text: str, op: str) -> None:
                from meshpipeline.application.execution_fence import execution_ownership as _own
                with _own(ownership, session_factory=AsyncSessionLocal):
                    _r = execution_publisher(job_id, "intake")
                    await _r.anote(text, op_id=op)

            _pending = await asyncio.to_thread(_SPEC.load, str(session_id))
            if isinstance(_pending.get("for_run"), dict) and _pending.get("key") != _pending["for_run"].get("key"):
                await _say_reading(_SPEC.READING_WORDS, "model-read")
            if await asyncio.to_thread(_SPEC.read_for_run, str(session_id)) == "failed":
                await _say_reading(_SPEC.UNREAD_WORDS, "model-unread")
            # VER-any2: a change sent back on a delivered mesh - its words read into the spec by the same reader, once
            # per job (a retry takes the reading kept), said on the run while it reads; a reading that fails leaves the
            # run as it was and is said with the result (application/change_spec.tell)
            from meshpipeline.application import change_spec as _CS
            from meshpipeline.engines.fea_review import FEA_PURPOSE as _FEA
            _route = (_SPEC.ROUTE_FEA if purpose == _FEA else
                      _SPEC.ROUTE_FLOW if initial_state.get("flow_topology") else "")
            from meshpipeline.application import mark_intent as _MI
            # (the thermal stage has no spec: its notes as before)
            if _route and (_CS.words_of(req.user_notes)[1] or _MI.items_of(req.user_notes)):
                await _say_reading(_SPEC.READING_WORDS, "change-read")
                # VER-any6: the marks' own words read for what they mean, with the route the mesh was made on
                _mroute = ("flow" if _route == _SPEC.ROUTE_FLOW else
                           "shell" if str(initial_state.get("fea_mesh_as") or "") in ("shell", "mixed") else "solid")
                _change = await asyncio.to_thread(
                    _CS.at_run_start, str(session_id), req.user_notes, job_id=str(job_id or ""),
                    owner_id=str(owner_id or ""), route=_route, mark_route=_mroute,
                    engine=str(_pinned_engine or "") if _route == _SPEC.ROUTE_FLOW else "")
                if _change:
                    initial_state["change_spec"] = _change             # (_CS.STATE_KEY)
                    if _change.get("marks"):
                        initial_state["user_notes"] = _MI.fold(req.user_notes, _change["marks"])
        _spec = await asyncio.to_thread(_SPEC.for_run, str(session_id or ""))
        _engine_row_said = False
        if _spec is not None:
            # NOTE-spec7: the spec moves shell or solid only where the user's words or clicks back it
            _edited = await asyncio.to_thread(_SPEC.treatments_edited, str(session_id or ""))
            _texts = [str(n.get("text") or "") for n in req.user_notes or [] if isinstance(n, dict)]
            _settled = str(initial_state.get("fea_mesh_as") or "solid")
            if not initial_state.get("fea_mesh_as_why"):     # (a shell that cannot be made - a triangle file - stays)
                initial_state["fea_mesh_as"] = _SPEC.run_mesh_as(_spec, _settled, edited=_edited, texts=_texts)
            if initial_state["fea_mesh_as"] in ("shell", "mixed"):
                _spec = _SPEC.for_shell_run(_spec, await asyncio.to_thread(_SPEC.body_ids, str(session_id or "")))
            initial_state["model_spec"] = _spec
            # NOTE-spec28: the engine row names what this model is built of (a hex ask: bricks), in place of the
            # engine's own line said before the model was read
            _model_engine = _SPEC.run_engine_line(_spec)
            if _model_engine:
                from meshpipeline.application.execution_fence import execution_ownership as _own_e
                with _own_e(ownership, session_factory=AsyncSessionLocal):
                    await execution_publisher(job_id, "engine_select").anote(_model_engine, op_id="pinned:model")
                _engine_row_said = True
            else:
                # AN FEA SOLID IS THE AI MESH ENGINEER'S (engines/fea_driver.driver_for): it picks the mesher and every
                # setting as it designs, so the engine row says that, never the old route's "Tetrahedral or shell mesh
                # - it meshes any solid ..." (live run 3, 15 Dec: on a propeller's run box and every reopened view)
                from meshpipeline.engines import fea_driver as _FD
                from meshpipeline.engines import fea_engineer as _FE
                if _FD.driver_for(initial_state) is _FE.drive:
                    from meshpipeline.application.execution_fence import execution_ownership as _own_e
                    with _own_e(ownership, session_factory=AsyncSessionLocal):
                        await execution_publisher(job_id, "engine_select").anote(_FE.ENGINE_LINE, op_id="pinned:model")
                    _engine_row_said = True
            if _spec.get("shell_elements") and not initial_state.get("fea_shell_elements"):
                initial_state["fea_shell_elements"] = str(_spec["shell_elements"])
            from meshpipeline.engines import flow_left_out as _FL
            if _materialized is not None and initial_state.get("flow_topology") and _FL.asked(_spec):
                # CFDREQ-66: a body the user left out of a flow mesh is taken out of the CAD before anything is
                # staged - every flow route meshes the kept bodies; what cannot be done is said with the result
                _kept = await asyncio.to_thread(_FL.for_run, _materialized, _spec)
                if _kept is not None:
                    _materialized = _kept
                    initial_state["geometry"] = _kept.to_state()

        if not _engine_row_said:
            # ...and with no model read for this session too (live run 4, 16 Dec: "Tetrahedral or shell mesh" on the
            # propeller's run box and every mesh's Details - the replacement was said only when a model was read)
            from meshpipeline.engines import fea_driver as _FD2
            from meshpipeline.engines import fea_engineer as _FE2
            if _FD2.driver_for(initial_state) is _FE2.drive:
                from meshpipeline.application.execution_fence import execution_ownership as _own_e2
                with _own_e2(ownership, session_factory=AsyncSessionLocal):
                    await execution_publisher(job_id, "engine_select").anote(_FE2.ENGINE_LINE, op_id="pinned:model")

        initial_state["repair_directives"] = list(req.repair_directives)
        # THE GOAL, EXACTLY AS `repair_directives` TRAVELS. Validated at the request; re-read by
        # `pipeline/repair_goal.from_state`, which is also where the posture is consulted - so a
        # state carrying a goal on a deployment that has not turned the row on is today's run.
        initial_state["repair_goal"] = dict(req.repair_goal)

        if req.user_dispute:
            # DISPUTE RUN - the user flagged issues on a delivered mesh. The parent resolution, the
            # durable record of what was disputed and the eight state keys it seeds all belong to
            # job_service, beside the final-attempt lookup they depend on. The parent's engine
            # deliberately overwrites the user pin above: a rebuild must use the mesher the
            # delivered mesh came from.
            async def _announce_dispute(flags: int) -> None:
                from meshpipeline.application.execution_fence import execution_ownership as _own
                with _own(ownership, session_factory=AsyncSessionLocal):
                    _i = execution_publisher(job_id, "intake")
                    await _i.astage(op_id="dispute-opened")
                    await _i.anote(f"Re-reviewing the mesh at {flags} region(s) you flagged",
                                   op_id="dispute-opened")

            try:
                await _js.seed_dispute_run(initial_state, req.user_dispute, job_id=job_id, jlog=jlog,
                                           publish=_announce_dispute)
            except _js.DisputeMaterialGone as _gone:
                # VER-17: the mesh asked about is kept nowhere any more - told in plain words, with
                # the way on, never as a failure on our side
                _refusal = await _js.refuse_dispute(
                    AsyncSessionLocal, job_id, _gone, job_repo=job_repo, jlog=jlog,
                    publish=_close_before_run)
                await _worker_engine.dispose()
                return _refusal

        # WHO CHOSE THE ENGINE, read once from the approved submission the dispatch carries. The
        # fallback ladder moves only an engine the user did not name (pipeline/engine_fallback.py);
        # an unreadable provenance reads as the user's, so it is never switched on a guess.
        initial_state["engine_source"] = engine_provenance(
            req.intake_events, _pinned_engine, dispute=bool(req.user_dispute))
        if _engine_why and not req.user_dispute:
            # an engine chosen for the notes' asks is still the system's pick (the ladder may move it), never the user's
            initial_state["engine_source"] = _engine_src0

        initial_state["schema_version"] = STATE_SCHEMA_VERSION
        # MAY THIS RUN BEGIN? pipeline_budget anchors the absolute top-level deadline and decides;
        # terminal_finalize persists the refusal. This routes between them and owns neither.
        from meshpipeline.application import fenced_checkpointer as _fc
        from meshpipeline.application import pipeline_budget as _pb
        _start = _pb.decide_start(ownership, _claimed.job_created_at)
        _pipeline_deadline = _start.deadline_epoch
        initial_state["pipeline_deadline_epoch"] = _pipeline_deadline
        # the generation every side effect namespaces on (workspace dir, artifact binding).
        initial_state["execution_generation"] = (
            ownership.execution_generation if ownership is not None else 0)
        if _start.exhausted:
            from meshpipeline.application.terminal_finalize import refuse_before_execution
            from meshpipeline.errors import FailureClass
            jlog.error("Pipeline budget exhausted before start - failing job_id=%s", job_id)
            _refusal = await refuse_before_execution(
                AsyncSessionLocal, job_id=job_id, failure_class=FailureClass.INTERNAL,
                dependency="pipeline",
                detail="pipeline total budget exhausted before start",
                user_message=_pb.EXHAUSTED_MESSAGE, reason=_start.reason,
                job_repo=job_repo, jlog=jlog, category="timed_out",
                publish=lambda msg: _pub(job_id).closing(msg, _terminal_event_id(job_id)))
            await _worker_engine.dispose()
            return _refusal
        # namespace the checkpoint thread by schema version AND execution GENERATION. Schema
        # version keeps a redelivery under changed PipelineState shape from resuming an incompatible
        # old-schema checkpoint. Generation makes the checkpoint state generation-fenced: a DIFFERENT-
        # execution takeover (a new generation) gets a FRESH thread and re-runs idempotently, so a
        # stale generation's worker can never write into - or resume from - the current generation's
        # checkpoint. A SAME-execution restart keeps its generation, so it resumes its own thread
        # exactly (no duplicated native/model work).
        _generation = ownership.execution_generation if ownership is not None else 0
        _thread_id = f"{job_id}:s{STATE_SCHEMA_VERSION}:g{_generation}"
        graph_config = {"configurable": {"thread_id": _thread_id}}
        _using_memory_saver = False
        _checkpointer_ok = False

        def _fenced_checkpointer(inner):
            from meshpipeline.application.fenced_checkpointer import FencedCheckpointer
            return FencedCheckpointer(
                inner, job_id=job_id, execution_generation=_generation,
                approved_intent_fingerprint=req.approved_intent_fingerprint or "",
                state_schema_version=STATE_SCHEMA_VERSION)


        # CONTINUATION: what to hand `ainvoke`, given what the durable thread already holds.
        # Interpreting the disposition is checkpoint semantics and lives with the fenced writer.
        _continuation = _fc.plan_continuation(_disposition, initial_state, _materialized)

        async def _graph_input(graph):
            return await _fc.enter_graph(graph, graph_config, _continuation, _materialized,
                                         job_id=job_id, generation=_generation, jlog=jlog)

        async def _invoke_with_heartbeat(graph):
            if ownership is None:
                # a mesh past the executor's gates is never lost to a later step (post_gate_rescue)
                from meshpipeline.application.post_gate_rescue import run_to_end
                return await run_to_end(graph, await _graph_input(graph), graph_config, jlog=jlog)
            _stop = asyncio.Event()
            _interval = max(1, int(rtcfg.WORKER_HEARTBEAT_SECONDS))
            # THE LEASE KEEPER (application/lease_keeper): a process beside this run that renews
            # the lease while this beat cannot run - the event loop held by one long CPU-bound
            # step (dev-areen 25 Oct: four assemblies lost in the builder's surface preparation) -
            # for as long as this worker is still working, and never for a worker that is stuck.
            from meshpipeline.application import lease_keeper as _lk
            _keeper = _lk.start(ownership, interval_s=_interval)

            async def _beat():
                from datetime import UTC, datetime
                while not _stop.is_set():
                    try:
                        await asyncio.wait_for(_stop.wait(), timeout=_interval)
                        return                       # stop requested (run finished)
                    except TimeoutError:
                        pass
                    if _keeper is not None:
                        _keeper.mark_alive()         # this beat runs: the keeper only watches
                    try:
                        # PROGRESS, NOT AGE (pipeline_budget.progress_extension): a job that showed
                        # progress within the stall window is not out of time, so its deadline moves
                        # on with this beat. No recent progress: no extension, the deadline stands.
                        _to = _pb.progress_extension()
                        _extend = (datetime.fromtimestamp(_to, tz=UTC)
                                   if _to is not None and _to > _pb.effective_deadline(_pipeline_deadline)
                                   else None)
                        async with AsyncSessionLocal() as _hb:
                            _ok = await lease_repo.heartbeat(_hb, ownership, extend_deadline_to=_extend)
                            await _hb.commit()
                        if _ok and _extend is not None:
                            _pb.extend(_pipeline_deadline, _extend.timestamp())
                        if not _ok:
                            jlog.error("Lease LOST - job_id=%s generation=%d token=%s: a newer "
                                       "generation/token owns this job, or its owner cancelled it; "
                                       "the terminal fence makes this worker's side effects inert.",
                                       job_id,
                                       ownership.execution_generation, ownership.token_hash())
                            return
                    except Exception as _hbx:  # noqa: BLE001 - a transient heartbeat error is retried
                        jlog.warning("heartbeat error job_id=%s: %s - retrying next interval",
                                     job_id, _hbx)

            _hb_task = asyncio.create_task(_beat())
            try:
                # BIND execution ownership for the whole graph run. Every in-graph fence seam
                # (Planner, Builder node + side-effecting tools, native accept, executor gates,
                # Reviewer, checkpoint writes) reads it from this context - so the worker token
                # reaches them WITHOUT ever entering PipelineState, the checkpoint, the export, or
                # any log. The binding is always restored on exit.
                #
                # WATCHED FOR A DRAIN. A worker whose VM is being deleted (autoscaler scale-in, a
                # fleet roll, an operator) stops the graph and raises WorkerDraining, which the
                # handler at the bottom of this function turns into a hand-back - not a failure.
                from meshpipeline.application.execution_fence import execution_ownership

                # ONCE THE EXECUTOR HAS PASSED THE MESH, nothing after it fails the job: a crash in
                # the reviewer, a checkpoint write, anything - the run is finished from the last
                # state it reached and delivered, saying the review did not conclude
                # (application/post_gate_rescue; lp_base and kart_chassis, dev-areen 25 Oct)
                from meshpipeline.application.post_gate_rescue import run_to_end as _run_to_end
                from meshpipeline.application.worker_handoff import run_unless_draining

                # THE MESHING RUN HOLDS ITS BIG-MACHINE VMS (RUN-4) for as long as it runs: one taken
                # for a run stays up for the next remesh, never deleted for waiting on the builder
                from meshpipeline.contracts.mesh_execution import hold_job_machines
                with execution_ownership(ownership, session_factory=AsyncSessionLocal), \
                        hold_job_machines(job_id):
                    return await run_unless_draining(
                        _run_to_end(graph, await _graph_input(graph), graph_config, jlog=jlog))
            finally:
                _stop.set()
                try:
                    await _hb_task
                except Exception:  # noqa: BLE001 - heartbeat teardown never affects the run result
                    pass
                if _keeper is not None:
                    # synchronous on purpose (it returns as soon as the keeper reads its stdin
                    # close), so a cancelled run still stops its keeper
                    try:
                        _keeper.stop()
                    except Exception:  # noqa: BLE001 - keeper teardown never affects the run result
                        pass

        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
            _pg_dsn = provcfg.POSTGRES_DSN.replace("+asyncpg", "").replace("+psycopg", "")
            # A POOL, CHECKED ON EVERY BORROW - never one connection held for the whole run. A
            # job runs for hours; a connection opened at its start does not survive a database
            # restart in the middle (kart_chassis, dev-areen 25 Oct: the 03:50 Cloud SQL restart
            # killed it, and the first checkpoint write after the reviewer's PASS failed the job).
            # The pool hands each checkpoint call a connection it has just checked, replacing a
            # dead one; FencedCheckpointer retries a call that still meets a blip.
            from meshpipeline.application.checkpoint_pool import checkpoint_pool
            async with checkpoint_pool(_pg_dsn) as _cp_pool:
                checkpointer = AsyncPostgresSaver(_cp_pool)
                await checkpointer.setup()
                _checkpointer_ok = True
                # every authoritative checkpoint WRITE is fenced on execution ownership, and each
                # checkpoint is stamped with the run identity (job/fingerprint/generation/attempt/
                # state schema). Reads stay unfenced so a legitimate restart can still resume.
                graph = build_graph(checkpointer=_fenced_checkpointer(checkpointer))
                final_state = await _invoke_with_heartbeat(graph)
        except Exception as _cp_exc:
            if _checkpointer_ok:
                raise
            # outside dev/test, durable checkpointing is MANDATORY. Rather than silently degrade
            # to in-process MemorySaver (a mid-run restart would then re-run from scratch with no
            # operator signal), FAIL CLOSED - fail the job truthfully, before any expensive work.
            if polcfg.REQUIRE_DURABLE_CHECKPOINTER:
                jlog.error(
                    "Durable checkpointer (AsyncPostgresSaver) could not initialize and "
                    "REQUIRE_DURABLE_CHECKPOINTER is on - refusing to run without persistent "
                    "checkpoints (install psycopg[binary] + libpq5 in the worker image). "
                    "reason=%s: %s", type(_cp_exc).__name__, _cp_exc)
                raise RuntimeError(
                    "durable checkpoint initialization failed and a durable checkpointer is "
                    f"required (ENV={polcfg.ENV}) - refusing to run with in-process checkpoints"
                ) from _cp_exc
            from langgraph.checkpoint.memory import MemorySaver
            _using_memory_saver = True
            jlog.warning(
                "AsyncPostgresSaver unavailable - falling back to MemorySaver "
                "(in-process checkpoints only; permitted because REQUIRE_DURABLE_CHECKPOINTER is off "
                "in this dev/test environment) - reason=%s: %s",
                type(_cp_exc).__name__, _cp_exc,
            )
            graph = build_graph(checkpointer=_fenced_checkpointer(MemorySaver()))
            final_state = await _invoke_with_heartbeat(graph)

        # An ABSENT verdict means the reviewer produced none - it is NOT a rejection. Defaulting
        # this to "FAIL" manufactured a quality judgement for runs the reviewer never concluded
        # (or never reached at all), which the terminal record then reported as review_rejected.
        # THE OUTCOME the graph produced, reduced to the facts a terminal status depends on, and
        # the status it is entitled to. Both rules live in final_result: each exists because a
        # specific way of over-claiming success was possible, and they are policy, not sequencing.
        from meshpipeline.application.final_result import (
            MEASURED_LIMITS_GATE,
            RunOutcome,
            derive_terminal_status,
            review_blocking,
            review_concerns_caveat,
        )

        # DELIVER, DON'T DISCARD: when the run built more than one gate-passing, reviewed mesh and
        # a later attempt did worse (a gate failed, or its review left more open), the run is
        # moved onto its best one before anything below reads it (application/review_delivery).
        from meshpipeline.application.review_delivery import select as _select_delivery
        final_state = _select_delivery(final_state)
        _run_outcome = RunOutcome.from_graph_state(final_state)
        # Authored HERE and only here, from the SAME predicate that grants the status - the
        # graph state's requirement_caveats never carries it, so mid-run routing (the
        # executor caveat branch, the classifier near-miss branch, the reviewer's
        # adjudicated-deviations block) is never exposed to a review caveat.
        _concerns_caveat = review_concerns_caveat(_run_outcome)
        _review_blocking = review_blocking(_run_outcome)
        # and the review-inconclusive caveat, from the predicate that grants its delivery
        from meshpipeline.application.final_result import review_inconclusive_caveat
        _review_caveat = review_inconclusive_caveat(_run_outcome)
        # and the narrow-gap note, from the verdict the resolution floor gave the delivered mesh:
        # side passages under the floor are told, never a failure (engines/passage_flow). Like the
        # review caveats it never enters the graph state, so it can never start a retry.
        from meshpipeline.application.final_result import narrow_passage_caveat
        _narrow_caveat = narrow_passage_caveat(_run_outcome)
        # and the size note: a sound mesh that is not a believable size for what it is (a car
        # 4.7 mm long) is delivered with the concern said, never as a clean pass - the unit of a
        # file that states none is the likely cause, and only the user can say which it is
        from meshpipeline.application.final_result import physical_scale_caveat
        _scale_caveat = physical_scale_caveat(_run_outcome)
        # and the wrapped-surface note: a mesh the CFD ladder's last rung built on a wrapped copy
        # of the surface (LAD-cfd-5) says how far the wrap lies from the CAD, and where it bridged
        from meshpipeline.application.final_result import wrapped_surface_caveat
        _wrap_caveat = wrapped_surface_caveat(_run_outcome)
        # and the surfaces in no solid the solid mesh left out (LOOSE-1): above a small share of the model it is a check
        # that did not pass, never "passed" (the yacht of 11 Dec: 98.8% of its surface left out, "Passed with notes")
        from meshpipeline.application.final_result import loose_surface_caveat
        _loose_caveat = loose_surface_caveat(_run_outcome)
        # and the part's cell need (RUN-18): a plan held under what the part needs - past the size we build without
        # asking, or the user's own count - says what it needs, roughly how long, what is short and what to type
        from meshpipeline.application.final_result import part_needs_more_caveat
        _need_caveat = part_needs_more_caveat(_run_outcome)
        # and a real gap of the fluid left unresolved, named (CFDREQ-58)
        from meshpipeline.application.final_result import fluid_gap_named_caveat
        _gap_named_caveat = fluid_gap_named_caveat(_run_outcome)
        # and, once the measured limits decide (VERDICT_BY_LIMITS), their verdict and the AI
        # reviewer's notes - the notes shown, labelled, deciding nothing. Both None in shadow.
        from meshpipeline.application.final_result import (
            measured_verdict_caveat,
            recorded_review_verdict,
            reviewer_notes_caveat,
        )
        _verdict_caveat = measured_verdict_caveat(_run_outcome)
        _notes_caveat = reviewer_notes_caveat(_run_outcome)
        try:
            # the why record says when the recorded review verdict is the measured one (VER-6) and
            # which reviewer points a measurement settled (VER-7)
            from meshpipeline.application.final_result import recorded_review_rule
            from meshpipeline.contracts import decision_record as _dr
            _recorded = recorded_review_verdict(_run_outcome)
            _record_rule = recorded_review_rule(_run_outcome)
            if _record_rule:
                _dr.cite(job_id, stage="review_record", decided="recorded review verdict",
                         value=_recorded, rule=_record_rule,
                         inputs={"model_verdict": str(_run_outcome.reviewer_verdict or "")},
                         alternatives=[str(_run_outcome.reviewer_verdict or "")],
                         words=("the measured limits decided this run; the review's own call is a note"
                                if _record_rule == "VER-6" else
                                "a check's concern rides with this mesh, so the review's FAIL is recorded"))
            for _s in (_notes_caveat or {}).get("settled") or []:
                _dr.cite(job_id, stage="review_record", decided=f"reviewer point {_s.get('axis_key')}",
                         value="settled", rule="VER-7", inputs={"by": _s.get("settled_by")},
                         words=f"the measurement settles it: {_s.get('settled_by')}")
        except Exception:  # noqa: BLE001 - a record never touches a verdict
            jlog.debug("review record: why entries not kept", exc_info=True)
        # and how closely the mesh follows the CAD (engines/cad_fidelity.py): a concern is said beside
        # the delivered mesh, and every number travels in the result record
        from meshpipeline.application.final_result import (
            cad_fidelity_caveat,
            cad_fidelity_record,
        )
        _fidelity_caveat = cad_fidelity_caveat(_run_outcome)
        _fidelity = cad_fidelity_record(_run_outcome, size_caveat=_scale_caveat)
        # RUN-19: the delivered mesh's cells, the machine it was built on and what the part needs - in the record and
        # the message, on every delivery, never only in a live note
        from meshpipeline.application.final_result import mesh_size_record
        _mesh_size = mesh_size_record(_run_outcome, final_state.get("openfoam_workspace", "") or "")
        verdict, api_failure = _run_outcome.reviewer_verdict, _run_outcome.api_failure

        retry_count = _run_outcome.retry_count
        # THE ATTEMPTS A USER IS SHOWN are the attempts that started a mesher - not the retry
        # counter, which also counts a refusal before building and an attempt that stopped before
        # its mesher (jobs d20ad762 / 26f5429a read "2 attempts" with nothing built). The job row
        # and the terminal record carry the same number.
        _attempts_made = _attempts_shown(final_state, retry_count, jlog=jlog)
        if retry_count > 0:
            async with AsyncSessionLocal() as db:
                await job_repo.update_current_attempt(db, uuid.UUID(job_id), _attempts_made)
                await db.commit()

        _uploaded_artifacts: list[dict] = []
        # No DB write yet: on success artifacts must be delivered FIRST and the status committed
        # ONCE afterwards, so a client never sees 'succeeded' before the mesh is fetchable.
        _decision = derive_terminal_status(_run_outcome, job_id=job_id, jlog=jlog)
        final_status, _failed_reason = _decision.status, _decision.failed_reason
        _limits_failed = tuple(getattr(_decision, "limits_failed", ()) or ())
        # THE VERDICT BY MEASURED LIMITS, beside the one that decided (docs/RULES.md VER-1..4):
        # one `verdict shadow:` log line and the verdict's entry in the why record, every run.
        from meshpipeline.application.final_result import record_verdict
        record_verdict(job_id, _run_outcome, succeeded=_decision.succeeded, jlog=jlog)

        # FENCE before ANY terminal side effect. A worker whose generation/token was superseded
        # (its lease taken over while it ran) must produce NOTHING externally observable: it must not
        # deliver artifacts to the store, commit a terminal status, persist a final_result, or publish
        # a terminal event - the current owner does all of that. This read-only pre-check fails fast so
        # a fenced worker does not even upload; the AUTHORITATIVE fence is the row-lock inside the
        # atomic terminal transaction below.
        if ownership is not None:
            async with AsyncSessionLocal() as _fdb:
                _still_owner = await lease_repo.is_current_owner(_fdb, ownership)
            if not _still_owner:
                jlog.warning("Worker FENCED before finalize (generation/token superseded) - producing "
                             "no terminal side effects; the current owner finalizes. job_id=%s", job_id)
                await _worker_engine.dispose()
                return {"job_id": job_id, "status": "fenced", "skipped": "not_owner"}

        # THE INSPECTION REPORT, on EVERY terminal outcome. Artifact delivery below runs only on a
        # genuine success and only from an engine workspace, but the report's most important
        # readers are on the runs that produced no mesh at all: the operator deciding whether the
        # file is worth repairing, and the customer being told why it was refused. It is evidence,
        # so it cannot change `final_status` and its own failures are swallowed (see
        # application/repair_report_delivery.py); only being FENCED stops this worker, for the
        # same reason it stops artifact registration.
        _standalone_handed_back = ""   # the repaired-CAD delivery's outcome on a standalone run
        _lineage_handed_back = ""      # ...and on a run that meshed a promoted repair
        _standalone: dict = {}
        _repaired = None
        _held_ref = None               # the repair held for review, stored with the park
        if final_state.get("repair_report"):
            from meshpipeline.application.execution_fence import (
                StaleWorkerFenced as _StaleFenced,
            )
            from meshpipeline.application.execution_fence import (
                execution_ownership as _own_ctx,
            )
            from meshpipeline.application.execution_fence import (
                lock_ownership_for_commit as _lock_owner,
            )
            from meshpipeline.application.repair_report_delivery import deliver_repair_report

            async def _fence_report(db):
                await _lock_owner(db, "repair report registration")

            try:
                with _own_ctx(ownership, session_factory=AsyncSessionLocal):
                    await deliver_repair_report(
                        AsyncSessionLocal, job_id=job_id,
                        report=dict(final_state.get("repair_report") or {}),
                        repair_status=str(final_state.get("repair_status", "") or ""),
                        repair_attempt=dict(final_state.get("repair_attempt") or {}),
                        repair_handback=dict(final_state.get("repair_handback") or {}),
                        owner_id=owner_id,
                        delivery_attempt=int(final_state.get("retry_count", 0) or 0),
                        execution_generation=_generation,
                        fence_commit=_fence_report)
                    # A STANDALONE REPAIR JOB'S DELIVERABLE IS THE REPAIRED FILE, and it never
                    # promoted anything: the product mesher is not part of that goal's verdict
                    # (spec amendment 1), so there is no `repair_lineage` below to carry it. The
                    # ending named the bytes (pipeline/repair_deliver.py) and this is the only
                    # place that holds the fence to hand them over.
                    _standalone = dict(final_state.get("repair_delivery") or {})
                    if _standalone.get("path"):
                        from meshpipeline.application.repair_report_delivery import (
                            deliver_repaired_cad as _deliver_cad,
                        )
                        _standalone_handed_back = await _deliver_cad(
                            AsyncSessionLocal, job_id=job_id,
                            local_path=_standalone["path"],
                            suffix=str(_standalone.get("suffix") or ".step"),
                            owner_id=owner_id,
                            delivery_attempt=int(final_state.get("retry_count", 0) or 0),
                            execution_generation=_generation,
                            fence_commit=_fence_report)
                    # AND THE REPAIRED FILE ITSELF, when a repair was promoted: `geometry` names
                    # the repaired bytes from that moment on, and repair_lineage is the record
                    # that they ARE repaired rather than the upload. A customer whose CAD we fixed
                    # paid for the fixed CAD as much as for the mesh built from it.
                    if final_state.get("repair_lineage"):
                        from meshpipeline.application.repair_report_delivery import (
                            deliver_repaired_cad,
                        )
                        from meshpipeline.pipeline.geometry_state import (
                            materialized as _mat,
                        )
                        _repaired = _mat(final_state)
                        # THE CUSTOMER'S OWN FORMAT when the upload was not a STEP: the repaired STEP
                        # is what was meshed; the copy beside it, read back and checked, is handed back
                        # (pipeline/repair_attempt.py). No copy: the repaired STEP, as the line says.
                        _copy = str(((final_state.get("repair_attempt") or {}).get("native_copy")
                                     or {}).get("path") or "")
                        _copy = _copy if _copy and Path(_copy).is_file() else ""
                        if _repaired is not None:
                            _lineage_handed_back = await deliver_repaired_cad(
                                AsyncSessionLocal, job_id=job_id,
                                local_path=_copy or _repaired.path,
                                suffix=(Path(_copy).suffix.lower() if _copy
                                        else _repaired.ref.suffix_hint or ".step"),
                                owner_id=owner_id,
                                delivery_attempt=int(final_state.get("retry_count", 0) or 0),
                                execution_generation=_generation,
                                fence_commit=_fence_report)
                    # THE STEP IS RETURNED NO MATTER WHAT (CAD_REPAIR_MESHABILITY_PASS=live,
                    # pipeline/repair_return.py): a refusal's passthrough - the upload's bytes,
                    # delivered as `returned_cad`, never as repaired - and the mesh-hints sidecar
                    # beside whichever STEP the customer receives. IN ADDITION to everything
                    # above: the refusal, its escalation and the status are untouched.
                    _returned = dict((final_state.get("repair_attempt") or {}).get("returned")
                                     or {})
                    if _returned:
                        from meshpipeline.application.repair_report_delivery import (
                            deliver_returned,
                        )
                        _rpath = str(_returned.get("path") or "")
                        _step_delivered = bool(_rpath) and (
                            (bool(_standalone_handed_back)
                             and _rpath == str(_standalone.get("path") or ""))
                            or (bool(_lineage_handed_back) and _repaired is not None
                                and _rpath == str(_repaired.path)))
                        await deliver_returned(
                            AsyncSessionLocal, job_id=job_id, returned=_returned,
                            step_delivered=_step_delivered, owner_id=owner_id,
                            delivery_attempt=int(final_state.get("retry_count", 0) or 0),
                            execution_generation=_generation,
                            fence_commit=_fence_report)
                    # THE REPAIR VIEWER (CRS v5 beta): original and repaired CAD as surfaces,
                    # the problems pinned and how far each face moved - what the console's
                    # repair view and the review screen's before/after draw. Evidence only.
                    from meshpipeline.application import repair_viewer as _viewer
                    await _viewer.deliver(
                        AsyncSessionLocal, job_id=job_id, state=final_state,
                        section=_repair_section(final_state), owner_id=owner_id,
                        delivery_attempt=int(final_state.get("retry_count", 0) or 0),
                        execution_generation=_generation, fence_commit=_fence_report)
                    # THE REPAIR WAITING FOR REVIEW, kept exactly as the person will review it
                    # (application/repair_held.py): approving resumes the run with THIS repair,
                    # never a second one. No row - it is not a deliverable until approved.
                    if final_state.get("repair_review_wait"):
                        from meshpipeline.application import repair_held as _held
                        _held_ref = await _held.store(job_id=job_id, state=final_state,
                                                      generation=_generation)
            except _StaleFenced:
                jlog.warning("Worker FENCED at repair report registration (the job was cancelled "
                             "or taken over) - producing no terminal side effects. job_id=%s",
                             job_id)
                await _worker_engine.dispose()
                return {"job_id": job_id, "status": "fenced", "skipped": "not_owner"}

        # Artifacts are delivered ONLY on a genuine success (verdict PASS with a real
        # visual review). DELIVER FIRST - a delivery failure downgrades the job to a
        # system failure, recorded by the single status commit below.
        _delivery = None   # the artifact delivery's outcome, when there was one to make
        if final_status == JobStatus.succeeded:
            if _run_outcome.standalone_delivery is not None:
                # A STANDALONE REPAIR JOB's deliverable is the repaired file handed back above -
                # there is no mesh workspace to deliver. A repaired file that did not reach the
                # store is no success: the customer would be told "repaired" with nothing to
                # download. Decided HERE, in the delivery branch, never in the report block above:
                # that block is evidence and cannot move the status.
                # (a repair that kept nothing named no file: it completes, with nothing to lose)
                if _standalone.get("path") and not _standalone_handed_back:
                    jlog.error("standalone repair: the repaired file was not delivered - the run "
                               "fails (job_id=%s)", job_id)
                    from meshpipeline.application.final_result import StatusDecision
                    _decision = StatusDecision(JobStatus.failed, FailedReason.api_failure)
                    final_status, _failed_reason = _decision.status, _decision.failed_reason
            else:
                # Deliver FIRST, commit status ONCE afterwards: a client must never see `succeeded`
                # before the mesh is fetchable. A run whose mesh cannot reach the user did not succeed,
                # so the downgrade travels back with the delivery outcome rather than being re-derived
                # here. The retry policy and the failure classification belong to the uploader.
                from meshpipeline.application.artifact_uploader import deliver_succeeded_run

                # BIND execution ownership for artifact delivery. The graph span closed above, so the
                # uploader's own progress and failure events would otherwise be published by a worker
                # that cannot say which execution it speaks for - a superseded one included.
                #
                # This is context PROPAGATION, not authorization: the authorization is the
                # `is_current_owner` check above, which a stale worker fails before reaching here. The
                # binding only carries the identity that check just confirmed into the delivery call.
                #
                # It covers the awaited delivery and nothing else. `apply_delivery`, the status commit
                # and the terminal/outbox path stay outside it: terminal authority must be able to
                # speak when the execution no longer owns the job, which is the whole point of it
                # being a separate authority.
                #
                # KNOWN LIMIT, unchanged by this: a takeover that lands between the PostgreSQL check
                # and a Redis event is still possible. Closing that needs the central atomic Redis
                # fence, which is a later batch.
                from meshpipeline.application.execution_fence import (
                    StaleWorkerFenced,
                    execution_ownership,
                    lock_ownership_for_commit,
                )

                async def _fence_registration(db):
                    await lock_ownership_for_commit(db, "artifact registration")

                try:
                    with execution_ownership(ownership, session_factory=AsyncSessionLocal):
                        _delivery = await deliver_succeeded_run(
                            AsyncSessionLocal,
                            job_id=job_id, owner_id=owner_id,
                            workspace=final_state.get("openfoam_workspace", ""),
                            engine=str(final_state.get("engine", "") or ""),
                            delivery_attempt=int(final_state.get("retry_count", 0) or 0),
                            execution_generation=_generation,
                            jlog=jlog, publish=_pub, persist_orphans=_persist_orphans,
                            fence_commit=_fence_registration)
                except StaleWorkerFenced:
                    # The same ending as the ownership pre-check above, reached one step later: the
                    # owner cancelled (or a newer generation took over) while this worker uploaded,
                    # and the registration's own fence refused it. No rows, no terminal record, no
                    # charge, no announcement - the job's current authority has already spoken.
                    jlog.warning("Worker FENCED at artifact registration (the job was cancelled or "
                                 "taken over during delivery) - producing no terminal side effects. "
                                 "job_id=%s", job_id)
                    await _worker_engine.dispose()
                    return {"job_id": job_id, "status": "fenced", "skipped": "not_owner"}
                _uploaded_artifacts = _delivery.delivered
                # A run whose mesh could not be delivered did not succeed - the downgrade is a status
                # rule owned by final_result, not two lines of orchestration.
                from meshpipeline.application.final_result import apply_delivery
                _decision = apply_delivery(_decision, _delivery)
                final_status, _failed_reason = _decision.status, _decision.failed_reason

        # THE REPAIR REVIEW. A failed run whose repair left things for a person PARKS in
        # pending_review instead of failing; a delivered run only records its items. The decision
        # rides into the ONE status commit below (terminal_finalize writes the park beside the
        # transition), never after it. A cancelled job cannot park: the transition CAS refuses.
        from meshpipeline.application import repair_review_park as _rrp
        # asked ONCE, here: the plan's system-failure exclusion and the status's timeout account
        # must read the same answer
        _timed_out = _pb.is_exhausted(_pipeline_deadline)
        if _timed_out:
            # the pipeline's own clock is a guard (docs/RULES.md TIME-5): it ends the run as
            # ours, and is recorded as such
            import meshpipeline.settings.runtime as _rtcfg
            from meshpipeline.engines.determinism import note_guard_trip
            note_guard_trip("pipeline", rule="TIME-5",
                            guard_s=float(_rtcfg.PIPELINE_TOTAL_TIMEOUT_SECONDS))
        _review_plan = _rrp.plan_review(
            final_state, status=final_status,
            system_failure=_rrp.is_system_failure(api_failure=bool(api_failure),
                                                  timed_out=_timed_out, delivery=_delivery))
        # a park never re-asks what the engineer already answered "leave it": with nothing new
        # to ask, the re-run ends as an ordinary failure that says what was left
        _review_plan, _review_left = await _rrp.settle_left(_review_plan, AsyncSessionLocal,
                                                            job_id)
        # items the rules had no direction for get the model's proposal BEFORE they are written,
        # but only on a park: a delivered run has nobody waiting on them
        _review_plan = await _rrp.with_proposals(
            _review_plan, job_id,
            str((final_state.get("repair_attempt") or {}).get("stopped_because") or ""))
        # ...and the park's waiting changes name the held repair their answer resumes with
        _review_plan = _rrp.with_held(_review_plan, _held_ref)
        if _review_plan is not None and _review_plan.park:
            # `failed_reason` stays the decision's: terminal_finalize falls back to a plain failure
            # (with it) if the park cannot be written, and never stamps it on a parked row.
            final_status = JobStatus.pending_review

        # THE TERMINAL OUTCOME. Assembly (read the durable artifact rows, apply the readiness
        # policy, render the application-owned verdict) and the ONE atomic fenced commit that
        # persists it both belong to terminal_finalize; this call is the lifecycle step, not the
        # policy. A fenced worker writes and publishes nothing - the current owner finalizes.
        from meshpipeline.application.terminal_finalize import (
            TerminalAssembly,
            assemble_and_finalize,
        )
        _assembly = TerminalAssembly(
                job_id=job_id, owner_id=owner_id, status=final_status,
                failed_reason=_failed_reason,
                engine=final_state.get("engine", "") or "",
                purpose=final_state.get("purpose", "") or "",
                dimensionality=final_state.get("dimensionality", "") or "",
                requested_mesh_fidelity=req.requested_mesh_fidelity,
                effective_mesh_fidelity=req.effective_mesh_fidelity,
                mesh_fidelity_source=req.mesh_fidelity_source,
                fidelity_policy_version=req.fidelity_policy_version,
                approved_snapshot_id=str(final_state.get("approved_snapshot_id", "") or ""),
                executor_success=bool(final_state.get("executor_success", False)),
                # VER-6: once the measured limits decide, the recorded review verdict is theirs;
                # the model's own call rides beside its notes
                reviewer_verdict=recorded_review_verdict(_run_outcome),
                # A MESH THE MEASURED LIMITS REFUSED is told as the check it failed (row, measured,
                # limit), never as "could not be stored for download"
                failed_gate=(MEASURED_LIMITS_GATE if _limits_failed
                             else str(final_state.get("executor_failed_gate", "") or "")),
                failure_cause=("mesh_quality" if _limits_failed
                               else str(final_state.get("executor_failure_cause", "") or "")),
                failure_facts=({"checks": [dict(c) for c in _limits_failed]} if _limits_failed
                               else dict(final_state.get("executor_failure_facts") or {})),
                api_failure=api_failure,
                review_reruns=int(final_state.get("review_rerun_count", 0) or 0),
                attempts=int(final_state.get("retry_count", 0) or 0),
                attempts_made=_attempts_made,
                attempts_max=int(bcfg.BUILDER_MAX_TOTAL_ATTEMPTS),
                pipeline_timed_out=_timed_out,
                # THE FALLBACK LADDER'S ACCOUNT: which engines ran, why the run moved, and - when
                # no mesh came out - the one offer the user can accept in a sentence
                repair_lineage=dict(final_state.get("repair_lineage") or {}),
                # THE REPAIR SECTION (CRS v5 beta): the choice, the engine's result in plain
                # words, and whether it was reviewed, waited or was auto-accepted
                repair=_repair_section(final_state),
                cad_fidelity=_fidelity,
                mesh_size=_mesh_size,
                engine_ladder=_ladder_record(
                    final_state, succeeded=final_status == JobStatus.succeeded,
                    system_failure=bool(api_failure) or _timed_out, jlog=jlog),
                requirement_caveats=(list(final_state.get("requirement_caveats") or [])
                                     + ([_concerns_caveat] if _concerns_caveat else [])
                                     + ([_review_caveat] if _review_caveat else [])
                                     + ([_narrow_caveat] if _narrow_caveat else [])
                                     + ([_scale_caveat] if _scale_caveat else [])
                                     + ([_wrap_caveat] if _wrap_caveat else [])
                                     + ([_loose_caveat] if _loose_caveat else [])
                                     + ([_need_caveat] if _need_caveat else [])
                                     + ([_gap_named_caveat] if _gap_named_caveat else [])
                                     + ([_fidelity_caveat] if _fidelity_caveat else [])
                                     + ([_verdict_caveat] if _verdict_caveat else [])
                                     + ([_notes_caveat] if _notes_caveat else [])),
                review_blocking=list(_review_blocking),
                review_plan=_review_plan,
                review_left=_review_left,
                # what the steps that read the user's notes said they did with them
                notes_remarks=_notes_remarks(final_state),
                # VER-mark12: what was done at each mark of a change sent back
                mark_results=_mark_results(final_state),
                check_said=[str(x) for x in final_state.get("check_said") or [] if str(x).strip()],
                # SHSTAGE-7b: a shell asked for and a solid delivered - why, said first
                lead=[*_asked_not_made(final_state, delivered=final_status == JobStatus.succeeded),
                      *_engineer_said(final_state)],
                lead_by="mesh_engineer" if _engineer_said(final_state) else "",
                pre_composed_message=str(final_state.get("outcome_message") or "").strip())
        # RESULT-5: THE SIGN-OFF REPORT of a delivered mesh, written from the very result the terminal commit below
        # renders (the same assembly) and bound to the job before it - a page that cannot be written never touches the
        # outcome; only being fenced stops this worker, as at artifact registration
        if final_status == JobStatus.succeeded:
            from meshpipeline.application.execution_fence import (
                StaleWorkerFenced as _SignoffFenced,
            )
            from meshpipeline.application.execution_fence import (
                execution_ownership as _signoff_own,
            )
            from meshpipeline.application.execution_fence import (
                lock_ownership_for_commit as _lock_signoff,
            )
            from meshpipeline.application.signoff_delivery import deliver_signoff_report
            from meshpipeline.application.terminal_finalize import (
                build_terminal_result,
                read_delivered_types,
            )

            async def _fence_signoff(db):
                await _lock_signoff(db, "sign-off report registration")

            try:
                _signoff_fr = build_terminal_result(
                    _assembly, delivered_types=await read_delivered_types(AsyncSessionLocal, job_id, jlog=jlog)).result
                _ref = (_geometry_provenance(final_state) or {})
                with _signoff_own(ownership, session_factory=AsyncSessionLocal):
                    await deliver_signoff_report(
                        AsyncSessionLocal, job_id=job_id, result=_signoff_fr,
                        workspace=str(final_state.get("openfoam_workspace", "") or ""),
                        geometry_name=str(_ref.get("original_filename") or ""), owner_id=owner_id,
                        delivery_attempt=int(final_state.get("retry_count", 0) or 0),
                        execution_generation=_generation, fence_commit=_fence_signoff)
            except _SignoffFenced:
                jlog.warning("Worker FENCED at sign-off report registration - producing no terminal side effects. "
                             "job_id=%s", job_id)
                await _worker_engine.dispose()
                return {"job_id": job_id, "status": "fenced", "skipped": "not_owner"}
            except Exception as _exc:  # noqa: BLE001 - a reading aid never touches a verdict
                jlog.warning("sign-off report not written (%s)", _exc)
        _publication = await assemble_and_finalize(
            AsyncSessionLocal, _assembly,
            ownership=ownership, lease_repo=lease_repo, job_repo=job_repo, jlog=jlog)
        if _publication.fenced:
            await _worker_engine.dispose()
            return {"job_id": job_id, "status": "fenced", "skipped": "not_owner"}
        # THE JOB'S MESHING IS OVER: the big-machine VMs held for it across its remeshes (RUN-4) are
        # released now, not left until their hold goes stale. Only by the owner that finalized - a fenced
        # worker's job may be meshing on them under its new owner. A crashed run's VMs end themselves
        # once their hold is stale, and the VM sweep deletes one whose job has ended.
        from meshpipeline.contracts.mesh_execution import release_job_machines
        await asyncio.to_thread(release_job_machines, job_id)
        # THE WORKSPACE'S JOB END (engineer/ws_registry hook job_end): the build ledger's writer and every package's own
        # step at a job's final status. After the job is final; never touches it (job_ended never raises).
        if req.session_id:
            from meshpipeline.engineer.ws_registry import job_ended as _ws_job_ended
            await _ws_job_ended(job_id, req.session_id)
        # MESSAGES SENT DURING THE RUN THAT NO BUILD TOOK UP (review 3): the mesh is handed over now, so a change run
        # starts with them (or, for a stopped run, the user is told). After the job is final; never touches it.
        if req.session_id:
            from meshpipeline.application.engineer_followup import after_run as _engineer_followup
            await _engineer_followup(job_id, db_factory=AsyncSessionLocal)
        # Non-fenced publication always carries the rendered verdict (the fenced branch returned
        # above); binding it explicitly keeps that guarantee visible rather than implied.
        assert _publication.result is not None
        _result = _publication.result
        _final_closing = _publication.closing_message
        # a park that could not be written was recorded as a plain failure: report that
        if _publication.status is not None:
            final_status = _publication.status
        _job_created_at, _job_ended_at = _publication.created_at, _publication.ended_at

        # POST-TERMINAL RECORDING. The verdict is already durable and published; these three
        # records - the training capture, the viewer preview and the conversation export - each
        # have their own policy and none may affect the outcome. post_terminal owns them.
        from meshpipeline.application import post_terminal as _pt
        # THE RUN'S REPRODUCIBILITY RECORD (application/run_reproducibility.py): input hash, every
        # AI decision and what it was asked, the mesher's stamp, the time-limited decisions - kept
        # beside the workspace and in the capture record, so two runs of one file can be compared
        try:
            from meshpipeline.application import run_reproducibility as _repro
            _repro_record = _repro.write(job_id, final_state)
        except Exception as _exc:  # noqa: BLE001 - a record never touches a verdict
            jlog.warning("run reproducibility record failed (%s)", _exc)
            _repro_record = {}
        _pt.capture_terminal_record(
            job_id, generation=_generation, final_result=_result.to_dict(),
            terminal_message=_final_closing, geometry_source=_geometry_provenance(final_state),
            agent_model_configs={**(final_state.get("agent_model_configs", {}) or {}),
                                 "reproducibility": _repro_record}, jlog=jlog)

        _pt.copy_viewer_preview(job_id, final_state.get("openfoam_workspace", ""), jlog=jlog)
        _pt.enqueue_conversation_export(job_id, final_state, created_at=_job_created_at,
                                        ended_at=_job_ended_at, jlog=jlog)

        # NOTE: the terminal closing is NOT published directly here any more. It was enqueued into the
        # transactional outbox inside the atomic terminal transaction and delivered by the outbox
        # publisher (fast path above + a durable recovery sweep) - so the user's terminal message
        # survives this worker's death, and there is exactly one publisher of the terminal event.

    except WorkerDraining:
        # THIS WORKER IS BEING SHUT DOWN, and the graph was stopped for it. Not a failure: nothing
        # terminal is recorded, the job goes back to the queue and the next worker runs it. Caught
        # before the crash handler below, which would otherwise fail the job for a machine going
        # away - the very outcome this path exists to prevent (application/worker_handoff.py).
        from meshpipeline.application.worker_handoff import hand_back
        # (Raised only from the graph run, which starts after the claim: `ownership` is bound.)
        return await hand_back(AsyncSessionLocal, ownership, jlog=jlog)

    except Exception as exc:
        # A run that died still owes the user a truthful terminal record. Classification, the
        # verdict built from DURABLE evidence, the fence, the atomic commit and the direct-closing
        # fallback all belong to terminal_finalize; this is the lifecycle hook, not the policy.
        # Only `Exception` is caught: CancelledError and SystemExit are BaseException and propagate
        # untouched, so an interrupted run never manufactures a terminal record. The `cancelled`
        # status is written by the owner's cancel authority alone (application/job_cancel).
        from meshpipeline.application.terminal_finalize import (
            TerminalAssembly as _TA,
        )
        from meshpipeline.application.terminal_finalize import (
            finalize_crash as _finalize_crash,
        )
        from meshpipeline.errors import user_message_for as _umf

        def _direct_closing(_fc):
            _pub(job_id).closing(_umf(_fc), _terminal_event_id(job_id))

        # NEVER ORPHANED: a run that died before it claimed the job, on a dependency that was only
        # unavailable (the database full or restarting), has done nothing - it goes back on the
        # queue instead of being failed by a finalize that cannot write either (dev-areen 25 Oct:
        # eleven jobs left `pending` with no task, until the 4-hour reaper).
        from meshpipeline.application.unclaimed_requeue import requeue_if_unclaimed
        _requeued = await requeue_if_unclaimed(job_id, exc, claimed=_job_claimed,
                                               jlog=jlog)
        if _requeued is not None:
            return _requeued

        _crash = await _finalize_crash(
            AsyncSessionLocal, exc,
            job_id=job_id, owner_id=owner_id,
            assembly_defaults=_TA(
                job_id=job_id, owner_id=owner_id, status=JobStatus.failed, failed_reason=None,
                requested_mesh_fidelity=req.requested_mesh_fidelity,
                effective_mesh_fidelity=req.effective_mesh_fidelity,
                mesh_fidelity_source=req.mesh_fidelity_source,
                fidelity_policy_version=req.fidelity_policy_version,
                attempts_max=int(bcfg.BUILDER_MAX_TOTAL_ATTEMPTS)),
            approved=_approved_payload_for_crash,
            graph=locals().get("graph"), graph_config=locals().get("graph_config"),
            ownership=locals().get("ownership"), lease_repo=locals().get("lease_repo"),
            job_repo=job_repo, jlog=jlog, publish=_direct_closing,
            used_durable_checkpointer=_checkpointer_ok)
        if req.session_id and getattr(_crash, "finalized", False):
            from meshpipeline.engineer.ws_registry import job_ended as _ws_job_ended
            await _ws_job_ended(job_id, req.session_id)
            # (a crashed run delivered nothing: its messages are tried again in a change run, the user told so) - only
            # when THIS worker's failure was written: a fenced one's job goes on under its new owner, whose end does it
            from meshpipeline.application.engineer_followup import after_run as _engineer_followup
            await _engineer_followup(job_id, db_factory=AsyncSessionLocal)
        # The crash must still reach Celery and monitoring.
        raise
    finally:
        await _worker_engine.dispose()
        # Eager per-loop cleanup of the GLOBAL engine: any surface that fell back to
        # persistence.session.get_db during this task (orphan persistence, geometry
        # materialization, fence fallback) cached an engine keyed to THIS loop. Dispose it
        # while the loop is still alive so its connections close properly; the sweep in
        # session._get_bundle is only the backstop for paths that never reach this finally.
        from meshpipeline.persistence.session import dispose_engine as _dispose_global
        await _dispose_global()

    return {"job_id": job_id, "status": final_status.value, "verdict": verdict}


