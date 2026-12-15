# Responsibility: Write a run's terminal result and its announcement in one transaction.
# Owns: the atomic finalize, the terminal result, crash classification, and the durable facts a crash leaves.
# Boundaries: one commit carries both the result and the outbox row, so the record and the announcement cannot disagree.
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from meshpipeline.application.final_result import FinalResult
from meshpipeline.errors import FailureClass
from meshpipeline.persistence.job_state import TransitionResult
from meshpipeline.persistence.lease import ExecutionOwnership, LeaseRepository
from meshpipeline.persistence.models import FailedReason, JobStatus
from meshpipeline.persistence.repositories.job_repository import JobRepository
from meshpipeline.persistence.repositories.terminal_outbox_repository import TerminalOutboxRepository

if TYPE_CHECKING:
    from meshpipeline.application.repair_review_park import ReviewPlan
    from meshpipeline.persistence.repositories.repair_review_repository import (
        RepairReviewRepository,
    )

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FinalizeOutcome:
    fenced: bool                       # True = worker superseded → NOTHING written, do NOT publish
    transition: TransitionResult | None
    durable_status: JobStatus | None
    enqueued: bool                     # True = THIS call inserted the outbox row (else already present)
    #: True when a park could not be written and the run was recorded as a plain failure instead
    fell_back_to_failed: bool = False


async def finalize_terminal_atomic(
    db: AsyncSession, *, ownership: ExecutionOwnership | None, intended_status: JobStatus,
    failed_reason: FailedReason | None, final_result_dict: dict, closing_message: str,
    lease_repo: LeaseRepository | None = None, job_repo: JobRepository | None = None,
    outbox_repo: TerminalOutboxRepository | None = None,
    review_plan: ReviewPlan | None = None, review_repo: RepairReviewRepository | None = None,
    plain_failure: tuple[dict, str] | None = None,
) -> FinalizeOutcome:
    lease_repo = lease_repo or LeaseRepository()
    job_repo = job_repo or JobRepository()
    outbox_repo = outbox_repo or TerminalOutboxRepository()

    # 1. FENCE - atomically row-lock + verify ownership; held until the caller commits.
    generation = 0
    if ownership is not None:
        locked = await lease_repo.lock_current_owner(db, ownership)
        if locked is None:
            return FinalizeOutcome(fenced=True, transition=None, durable_status=None, enqueued=False)
        generation = ownership.execution_generation
        job_id = ownership.job_id
    else:
        job_id = uuid.UUID(str(final_result_dict["job_id"]))

    # 1b. THE REVIEW WRITE, in a SAVEPOINT before the CAS. It can never abort this commit: any
    #     failure (an open park already there, a constraint, a dropped statement) is logged and the
    #     run FAILS OPEN to a plain `failed` with the plain failure's own record and message.
    fell_back = False
    review_sp = None
    park_id = None
    if review_plan is not None:
        from meshpipeline.application.repair_review_park import write_review
        try:
            review_sp = await db.begin_nested()
            park_id = await write_review(db, job_id, review_plan, review_repo)
        except Exception:
            log.error("repair review: the review write for job %s failed - recording the run "
                      "as a plain failure instead of parking it", job_id, exc_info=True)
            if review_sp is not None:
                try:
                    await review_sp.rollback()
                except Exception:   # noqa: BLE001 - the terminal commit still has to land
                    log.error("repair review: savepoint rollback failed for job %s", job_id,
                              exc_info=True)
            review_sp, park_id, review_plan = None, None, None
            if intended_status == JobStatus.pending_review:
                fell_back = True
                intended_status = JobStatus.failed
                if plain_failure is not None:
                    final_result_dict, closing_message = plain_failure

    # 2. terminal status CAS. We hold the row lock, so no concurrent writer can transition it out from
    #    under us while we finalize. The CAS never overwrites an already-terminal result.
    tr = await job_repo.transition(db, job_id, intended_status)
    row = await job_repo.get_internal(db, job_id)
    durable_status = row.status if row is not None else intended_status
    if review_sp is not None:
        # the review rows live and die with the status they belong to
        if tr == TransitionResult.applied:
            await review_sp.commit()
        else:
            await review_sp.rollback()

    # 3+4. Persist the final_result and enqueue the terminal-event intent ONLY when WE actually
    # performed the terminal transition. If the job was ALREADY terminal (a prior finalize / a
    # redelivery / the reaper), we must NOT overwrite that winner's final_result or double-announce -
    # the outbox dedup key would reject a second row anyway, but we skip cleanly so an idempotent
    # re-finalize leaves the first verdict authoritative.
    if tr == TransitionResult.applied:
        if (failed_reason is not None and row is not None
                and intended_status != JobStatus.pending_review):
            row.failed_reason = failed_reason
        await job_repo.set_final_result(db, job_id, final_result_dict)
        # 3a. THE CHARGE, written inside this same fenced transaction. The CAS above has already
        # decided there is exactly one winner for this job's ending, so the debit inherits that
        # decision and is exactly-once without needing a second guard of its own - a re-finalize, a
        # redelivery or the reaper all take the `else` branch and charge nothing.
        #
        # It writes a ledger row and makes NO network call: reporting the consumption to the
        # provider's meter happens after the commit, from a sweep that can be retried. See
        # 0007_usage_metering for why that split is not optional.
        # A PARKED RUN IS NOT FINISHED: it is waiting on a person and its re-run is what finishes
        # it, so it is not charged here.
        if row is not None and intended_status != JobStatus.pending_review:
            await _charge_fail_open(db, row)
        # One terminal event per job - except a park, which announces itself under its own key so
        # the re-run's real ending is not swallowed by the dedup.
        dedup_key = f"terminal:{job_id}:park:{park_id}" if park_id is not None else None
        enqueued = await outbox_repo.enqueue(
            db, job_id=job_id, execution_generation=generation,
            terminal_status=durable_status.value,
            final_result_schema_version=int(final_result_dict.get("schema_version", 1)),
            event_payload={"closing_message": closing_message, "final_result": final_result_dict},
            dedup_key=dedup_key)
    else:
        enqueued = False

    return FinalizeOutcome(fenced=False, transition=tr, durable_status=durable_status,
                           enqueued=enqueued, fell_back_to_failed=fell_back)


async def _charge_fail_open(db: AsyncSession, row) -> None:
    # FAIL-OPEN, deliberately, and the one place in billing that is.
    #
    # This runs inside the transaction that makes a job terminal. An exception escaping here rolls
    # that back, so a metering defect would leave a finished four-hour mesh stuck as `running` until
    # the reaper marks it failed - the customer loses the work AND is told it broke. An uncharged
    # job, by contrast, is recoverable: the ledger is auditable, the job row still records what ran,
    # and the charge can be written later from either.
    #
    # Losing revenue is the lesser failure, so it is the one this takes. The log is at ERROR because
    # the recovery is manual and nothing else will raise the alarm.
    try:
        from meshpipeline.application import metering_service
        # A SAVEPOINT, because catching the exception is not enough on its own.
        #
        # `credit_service.debit` FLUSHES. A failed insert or a dropped connection therefore leaves
        # THIS session in a state that requires a rollback before it will accept another statement -
        # so swallowing the exception here and carrying on would poison the outbox write and the
        # commit that follow, roll back the terminal transition, and leave a finished job stuck
        # non-terminal until the reaper marks it failed. That is the exact outcome the fail-open
        # exists to prevent, and `except:` alone cannot prevent it.
        #
        # `begin_nested` issues a real SAVEPOINT. Its rollback unwinds only the debit and leaves the
        # surrounding transaction usable, which is what makes "charge, but never at the cost of the
        # job's ending" actually true rather than merely intended.
        async with db.begin_nested():
            await metering_service.charge_for_job(db, job=row)
    except Exception:
        # THE LOG LINE READS THE ROW DEFENSIVELY. An exception raised while HANDLING an exception
        # escapes this block and rolls the transaction back - which is precisely the outcome the
        # fail-open exists to prevent, arriving through the code that was supposed to prevent it.
        # `getattr` here is not defensive habit; it is what keeps this handler a handler.
        log.exception("could not charge job %s; it is finalised but unbilled",
                      getattr(row, "id", "?"))


__all__ = ["finalize_terminal_atomic", "FinalizeOutcome"]


# #
# TERMINAL ASSEMBLY - turn a finished run into a durable terminal outcome.
# Extracted from application/pipeline_run._run_async. `finalize_terminal_atomic` above is the
# effectful half (one row-locked commit); everything here is the ASSEMBLY that feeds it: reading
# the durable artifact rows, applying the readiness policy, building the application-owned verdict,
# choosing the closing message, then committing and publishing in the established order.
# Assembly and persistence stay distinguishable - `build_terminal_result` is pure and returns what
# `assemble_and_finalize` then commits - so the verdict can be asserted without a database.
# ORDER, unchanged and load-bearing:
#   read durable artifact rows -> render verdict -> ONE atomic fenced commit -> publish the outbox
# A fenced worker stops at the commit and publishes NOTHING; the current owner finalizes.
# #


@dataclass(frozen=True)
class TerminalAssembly:

    job_id: str
    owner_id: str
    status: JobStatus
    failed_reason: FailedReason | None
    engine: str = ""
    purpose: str = ""
    dimensionality: str = ""
    requested_mesh_fidelity: str | None = None
    effective_mesh_fidelity: str = ""
    mesh_fidelity_source: str = ""
    fidelity_policy_version: str = ""
    approved_snapshot_id: str = ""
    executor_success: bool = False
    reviewer_verdict: str = ""
    failed_gate: str = ""
    api_failure: str = ""
    attempts: int = 0
    attempts_max: int = 0
    #: the attempts that started a mesher (pipeline/engine_fallback.attempts_made), when the run
    #: counted them - what the record says was used; None keeps `attempts`
    attempts_made: int | None = None
    pipeline_timed_out: bool = False
    #: the fallback ladder's closing record (pipeline/engine_fallback.final_record) - carried into
    #: the final result verbatim; {} when the run never classified a failure
    engine_ladder: dict = field(default_factory=dict)
    #: which upload a promoted repair replaced (pipeline/repair_promote.py) - carried into the
    #: final result verbatim; {} on every run that meshed the customer's bytes as they arrived
    repair_lineage: dict = field(default_factory=dict)
    #: the repair as the customer sees it (pipeline/repair_result.section) - carried into the final
    #: result verbatim as the job API's `repair` section; {} on a run that built none
    repair: dict = field(default_factory=dict)
    #: the fidelity numbers of the mesh the run ends with (final_result.cad_fidelity_record) - carried
    #: into the final result verbatim; {} when no mesh was measured
    cad_fidelity: dict = field(default_factory=dict)
    #: RUN-19: the delivered mesh's cells, machine and the part's cell need (final_result.mesh_size_record) - carried
    #: into the final result verbatim; {} when no mesh was measured
    mesh_size: dict = field(default_factory=dict)

    #: node_failure_handler's blameless SYSTEM-failure note, honoured only when api_failure is set
    pre_composed_message: str = ""
    #: machine-measured requirement near-misses for the delivered attempt ([] = fully conforming)
    requirement_caveats: list = field(default_factory=list)
    #: what the failed gate said failed (contracts.failure_cause) and the facts behind it
    failure_cause: str = ""
    failure_facts: dict = field(default_factory=dict)
    #: reviews started again on the same validated mesh (pipeline/graph.node_review_retry)
    review_reruns: int = 0
    #: the concluded review's wrong-problem findings (final_result.review_blocking) - the only
    #: review findings that fail a run; they name, in the failure, which way the mesh is wrong
    review_blocking: list = field(default_factory=list)
    #: the repair review's items and park (application/repair_review_park.ReviewPlan); None when
    #: review is off or the run left nothing for a person. status == pending_review means PARK.
    review_plan: ReviewPlan | None = None
    #: what the engineer already answered "leave it" to, on a failed re-run with nothing new to
    #: ask (application/repair_review_park.settle_left) - said in the failure's message
    review_left: dict = field(default_factory=dict)
    #: what the steps that read the user's own notes said they did with them (contracts/user_notes)
    notes_remarks: list = field(default_factory=list)
    mark_results: list = field(default_factory=list)
    #: what the check told the user about the part and they went on with (CHECK-1, CHECK-3); [] = nothing
    check_said: list = field(default_factory=list)
    #: SHSTAGE-7b: what was asked and not made (a shell asked, a solid delivered), said first; [] = nothing
    lead: list = field(default_factory=list)
    #: whose lead it is: "mesh_engineer" for the AI mesh engineer's own report, else ""
    lead_by: str = ""


@dataclass(frozen=True)
class TerminalResult:

    result: FinalResult
    closing_message: str
    delivered_types: list
    required_ready: bool


def build_terminal_result(assembly: TerminalAssembly, *, delivered_types: list) -> TerminalResult:
    from meshpipeline.application import final_result as _fr
    from meshpipeline.application.artifact_policy import optional_warnings, required_ready

    ready = required_ready(assembly.engine, delivered_types, assembly.purpose)
    warnings = optional_warnings(delivered_types) if ready else []
    result = _fr.build_final_result(
        job_id=assembly.job_id, owner_id=assembly.owner_id,
        status=(_fr.TerminalStatus.succeeded if assembly.status == JobStatus.succeeded
                else _fr.TerminalStatus.failed),
        engine=assembly.engine, purpose=assembly.purpose,
        dimensionality=assembly.dimensionality,
        requested_mesh_fidelity=assembly.requested_mesh_fidelity,
        effective_mesh_fidelity=assembly.effective_mesh_fidelity,
        mesh_fidelity_source=assembly.mesh_fidelity_source,
        fidelity_policy_version=assembly.fidelity_policy_version,
        approved_snapshot_id=assembly.approved_snapshot_id,
        executor_success=assembly.executor_success,
        reviewer_verdict=assembly.reviewer_verdict,
        failed_gate=assembly.failed_gate,
        api_failure=assembly.api_failure,
        attempts=assembly.attempts, attempts_max=assembly.attempts_max,
        attempts_made=assembly.attempts_made,
        required_ready=ready, delivered_types=delivered_types, optional_warnings=warnings,
        requirement_caveats=list(assembly.requirement_caveats or []),
        failure_cause=assembly.failure_cause,
        failure_facts=dict(assembly.failure_facts or {}),
        review_reruns=assembly.review_reruns,
        review_blocking=list(assembly.review_blocking or []),
        # a run that exhausted its top-level budget mid-graph is reported truthfully as
        # timed_out rather than as the downstream symptom it produced.
        pipeline_timed_out=assembly.pipeline_timed_out)

    result = _fr.with_engine_ladder(result, assembly.engine_ladder)
    if assembly.status == JobStatus.pending_review and assembly.review_plan is not None:
        result = _fr.with_review_parked(result, len(assembly.review_plan.items))
    if assembly.review_plan is not None and assembly.review_plan.truncated:
        result = _fr.with_review_truncated(result, assembly.review_plan.truncated)
    if assembly.status == JobStatus.failed and assembly.review_left:
        result = _fr.with_review_left(result, assembly.review_left)
    # "We fixed your file and meshed the fix" is a different claim from "we meshed your file".
    result = _fr.with_repair_lineage(result, assembly.repair_lineage)
    result = _fr.with_repair(result, assembly.repair)
    result = _fr.with_notes_remarks(result, assembly.notes_remarks)
    result = _fr.with_mark_results(result, assembly.mark_results)
    result = _fr.with_check_said(result, assembly.check_said)
    result = _fr.with_lead(result, assembly.lead, getattr(assembly, "lead_by", ""))
    result = _fr.with_cad_fidelity(result, assembly.cad_fidelity)
    result = _fr.with_mesh_size(result, assembly.mesh_size)
    # The ONLY pre-composed message honoured is the blameless SYSTEM-failure note; any other stale
    # draft (e.g. a pre-delivery outcome_message) is discarded so one renderer owns the closing.
    # When the result itself names what failed (a review that did not conclude says which way it
    # stopped), that account is the closing too: the chat and the job page must not tell the same
    # failure two different ways.
    # And a failure note never closes a run that DELIVERED: a review that did not finish on a
    # validated mesh is delivered with its caveat (final_result.review_inconclusive_caveat) while
    # the failure handler has already drafted "we could not verify your mesh".
    closing = (assembly.pre_composed_message
               if (assembly.api_failure and assembly.pre_composed_message
                   and not result.failure_detail
                   and result.status != _fr.TerminalStatus.succeeded)
               else _fr.render_message(result))
    return TerminalResult(result, closing, delivered_types, ready)


async def read_delivered_types(session_factory, job_id: str, *, jlog) -> list:
    from meshpipeline.persistence.repositories.artifact_repository import ArtifactRepository

    async with session_factory() as db:
        try:
            rows = await ArtifactRepository().get_by_job(db, uuid.UUID(job_id))
            return sorted({r.artifact_type.value for r in rows})
        except Exception as exc:                   # noqa: BLE001 - conservative, never fatal
            jlog.warning("final_result: could not read ready artifacts (%s) - rendering "
                         "conservatively", exc)
            return []


@dataclass(frozen=True)
class TerminalPublication:

    fenced: bool
    result: FinalResult | None
    closing_message: str
    created_at: str | None
    ended_at: str | None
    #: the status this call intended, after a failed park fell back to a plain failure
    status: JobStatus | None = None


async def assemble_and_finalize(session_factory, assembly: TerminalAssembly, *,
                                ownership, lease_repo, job_repo, jlog) -> TerminalPublication:
    delivered_types = await read_delivered_types(session_factory, assembly.job_id, jlog=jlog)
    rendered = build_terminal_result(assembly, delivered_types=delivered_types)
    # What a park that cannot be written is recorded as instead: the same run, plainly failed.
    plain = None
    if assembly.status == JobStatus.pending_review:
        import dataclasses
        plain = build_terminal_result(
            dataclasses.replace(assembly, status=JobStatus.failed, review_plan=None),
            delivered_types=delivered_types)

    async def _commit():
        async with session_factory() as db:
            done = await finalize_terminal_atomic(
                db, ownership=ownership, intended_status=assembly.status,
                failed_reason=assembly.failed_reason,
                final_result_dict=rendered.result.to_dict(),
                closing_message=rendered.closing_message,
                lease_repo=lease_repo, job_repo=job_repo, review_plan=assembly.review_plan,
                plain_failure=((plain.result.to_dict(), plain.closing_message)
                               if plain is not None else None))
            await db.commit()
            return done

    # THE ONE TERMINAL COMMIT, retried through a database blip (application/db_retry): a run that
    # got this far has its outcome in hand - a dropped connection here must cost a retry, never the
    # outcome. The transaction is all-or-nothing, so a failed try left nothing behind to repeat.
    from meshpipeline.application.db_retry import retry_transient
    outcome = await retry_transient(_commit, what=f"terminal commit job {assembly.job_id}", jlog=jlog)
    if outcome.fenced:
        jlog.warning("Worker FENCED at the atomic terminal transaction (generation/token "
                     "superseded) - no terminal side effects; the current owner finalizes. "
                     "job_id=%s", assembly.job_id)
        return TerminalPublication(True, None, rendered.closing_message, None, None)

    # Durable timestamps read AFTER finalize - ended_at is stamped by the terminal transition.
    async with session_factory() as db:
        row = await job_repo.get_internal(db, uuid.UUID(assembly.job_id))
        created = row.created_at.isoformat() if (row and row.created_at) else None
        ended = row.ended_at.isoformat() if (row and row.ended_at) else None

    # FAST-PATH delivery of THIS job's terminal event. Best-effort: if it fails (or this worker dies
    # right after), the durable outbox row is delivered by the recovery sweep. The outbox is the
    # SOLE publisher of the terminal event, so the user's message survives this worker's death.
    from meshpipeline.application import outbox_publisher as _obp
    await _obp.deliver_own_terminal_event(session_factory, assembly.job_id)
    if outcome.fell_back_to_failed and plain is not None:
        rendered = plain
    return TerminalPublication(False, rendered.result, rendered.closing_message, created, ended,
                               JobStatus.failed if outcome.fell_back_to_failed
                               else assembly.status)


# #
# CRASH FINALIZATION - a run that died still owes the user a truthful terminal record.
# Extracted from application/pipeline_run._run_async's 116-line `except Exception` handler. Five
# separable concerns lived in one block: classifying the crash, building the diagnostic verdict from
# whatever is DURABLE, deciding terminal eligibility (a superseded worker must not fail a job a
# newer generation owns), persisting it, and falling back to a direct closing when the durable path
# itself fails. They are separated here.
# WHAT IS DELIBERATELY NOT CAUGHT: only `Exception`. asyncio.CancelledError and SystemExit are
# BaseException, so an interrupted or shut-down run propagates untouched and NEVER produces a
# terminal record here - `cancelled` is written by the owner's cancel authority alone
# (application/job_cancel.py), and inventing a failure for an interruption would be a false outcome.
# The caller re-raises after this returns: the crash must still reach Celery and monitoring.
# #


@dataclass(frozen=True)
class CrashClassification:

    failure_class: FailureClass
    dependency: str
    operator_detail: str
    failed_reason: FailedReason
    user_message: str


def classify_crash(exc: BaseException) -> CrashClassification:
    from meshpipeline.errors import (
        SystemFailure,
        classify_exception,
        failed_reason_for,
        user_message_for,
    )

    if isinstance(exc, SystemFailure):
        fc, dep, detail = exc.failure_class, exc.dependency, exc.operator_detail
    else:
        sf = classify_exception(exc, "pipeline")
        fc, dep, detail = sf.failure_class, sf.dependency, sf.operator_detail
    try:
        reason = FailedReason(failed_reason_for(fc))
    except ValueError:
        reason = FailedReason.unhandled
    return CrashClassification(fc, dep, detail, reason, user_message_for(fc))


async def durable_facts_after_crash(session_factory, *, job_id: str, approved: dict,
                                    graph, graph_config, job_repo, jlog,
                                    used_durable_checkpointer: bool = False) -> dict:
    from meshpipeline.application.final_result import merge_durable_facts

    checkpoint_state: dict = {}
    try:
        if graph is not None and graph_config is not None:
            snap = await graph.aget_state(graph_config)
            checkpoint_state = dict(getattr(snap, "values", None) or {})
    except Exception as exc:                       # noqa: BLE001 - never depends on a read
        # On the durable path this read ALWAYS fails: the crash unwound the graph's own
        # async-with first, closing its saver's connection before the handler ever ran. The
        # facts are still in PostgreSQL - fall through to a fresh saver below. (MemorySaver
        # runs keep their live binding, so a rung-1 success is the dev path's only source.)
        jlog.warning("crash finalize: checkpoint unreadable through the run's own graph (%s) - "
                     "trying a fresh saver", exc)
    if not checkpoint_state and used_durable_checkpointer and graph_config is not None:
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            import meshpipeline.settings.providers as provcfg
            from meshpipeline.pipeline.graph import build_graph
            dsn = provcfg.POSTGRES_DSN.replace("+asyncpg", "").replace("+psycopg", "")
            # No cp.setup() in the crash path: mid-incident is no time for migration DDL,
            # and if the tables are missing the read just falls into the intent fallback.
            async with AsyncPostgresSaver.from_conn_string(dsn) as cp:
                snap = await build_graph(checkpointer=cp).aget_state(graph_config)
                checkpoint_state = dict(getattr(snap, "values", None) or {})
        except Exception as exc:                   # noqa: BLE001 - never depends on a read
            jlog.warning("crash finalize: durable checkpoint unreadable (%s) - reporting only "
                         "the approved intent", exc)
    db_attempt = None
    try:
        async with session_factory() as db:
            row = await job_repo.get_internal(db, uuid.UUID(job_id))
            db_attempt = getattr(row, "current_attempt", None) if row else None
    except Exception as exc:                       # noqa: BLE001
        jlog.warning("crash finalize: attempt count unreadable (%s)", exc)
    return merge_durable_facts(approved=approved, checkpoint_state=checkpoint_state,
                               db_attempt=db_attempt)


@dataclass(frozen=True)
class CrashOutcome:

    classification: CrashClassification
    fenced: bool
    finalized: bool

    @property
    def needs_direct_closing(self) -> bool:
        return not self.finalized and not self.fenced


async def finalize_crash(session_factory, exc: BaseException, *, job_id: str, owner_id: str,
                         assembly_defaults: TerminalAssembly, approved: dict,
                         graph, graph_config, ownership, lease_repo, job_repo,
                         jlog, publish, used_durable_checkpointer: bool = False) -> CrashOutcome:
    cls = classify_crash(exc)
    jlog.error("Job failed - system failure [%s] %s: %s", cls.failure_class.value,
               cls.dependency, exc)
    # The user's own account of a run that ended without a mesh: the application's CLASSIFICATION,
    # never the exception text and never a stack trace.
    try:
        from meshpipeline.contracts import rationale as _R
        from meshpipeline.contracts.event_stream import publisher as _pubf
        _R.terminal_failure(_pubf(str(job_id), "outcome"), classification=cls.failure_class.value)
    except Exception:                              # noqa: BLE001
        pass
    from meshpipeline.errors import record_dead_letter
    record_dead_letter(job_id, cls.failure_class, cls.dependency, cls.operator_detail)
    try:
        from meshpipeline.metrics import failure as _mfail
        _mfail(cls.failure_class.value, cls.dependency)
    except Exception:                              # noqa: BLE001
        pass

    fenced = finalized = False
    try:
        facts = await durable_facts_after_crash(
            session_factory, job_id=job_id, approved=approved, graph=graph,
            graph_config=graph_config, job_repo=job_repo, jlog=jlog,
            used_durable_checkpointer=used_durable_checkpointer)
        from dataclasses import replace
        assembly = replace(
            assembly_defaults, job_id=job_id, owner_id=owner_id, status=JobStatus.failed,
            failed_reason=cls.failed_reason,
            engine=facts["engine"], purpose=facts["purpose"],
            dimensionality=facts["dimensionality"],
            approved_snapshot_id=facts["approved_snapshot_id"],
            executor_success=facts["executor_success"],
            reviewer_verdict=facts["reviewer_verdict"], failed_gate=facts["failed_gate"],
            failure_cause=facts.get("failure_cause", ""),
            failure_facts=dict(facts.get("failure_facts") or {}),
            api_failure=f"{cls.dependency}: crash", attempts=facts["attempts"])
        # DELIVERY IS NEVER ASSUMED on a crash: packaging runs only on a succeeded terminal status,
        # so readiness stays false and the deliverable stays missing.
        rendered = build_terminal_result(assembly, delivered_types=[])
        async with session_factory() as db:
            outcome = await finalize_terminal_atomic(
                db, ownership=ownership, intended_status=JobStatus.failed,
                failed_reason=cls.failed_reason,
                final_result_dict=rendered.result.to_dict(),
                closing_message=cls.user_message,
                lease_repo=lease_repo, job_repo=job_repo)
            await db.commit()
            fenced = outcome.fenced
        finalized = not fenced
        if finalized:
            from meshpipeline.application import outbox_publisher as _obp
            await _obp.deliver_own_terminal_event(session_factory, job_id)
    except Exception as db_exc:                    # noqa: BLE001 - the crash must still be raised
        jlog.warning("crash finalize: could not finalize job via outbox: %s", db_exc)

    result = CrashOutcome(cls, fenced, finalized)
    if result.needs_direct_closing:
        # The durable path failed (not a fence) - the user must still get a blameless
        # closing. A FENCE is not a failure to record: the current owner records it.
        try:
            publish(cls.failure_class)
        except Exception:                          # noqa: BLE001
            pass
    return result


async def refuse_before_execution(session_factory, *, job_id: str, failure_class,
                                  dependency: str, detail: str, user_message: str, reason: str,
                                  job_repo, jlog, publish, category: str = "") -> dict:
    """Fail a job that never ran, and dead-letter it. `category` (a FailureCategory value) is what
    its final record says; without one it is our own failure (internal_pipeline_failure)."""
    from meshpipeline.application.final_result import FailureCategory, refused_result
    from meshpipeline.errors import failed_reason_for, record_dead_letter
    from meshpipeline.persistence.job_state import TransitionResult

    try:
        async with session_factory() as db:
            if await job_repo.transition(db, uuid.UUID(job_id), JobStatus.failed) == TransitionResult.applied:
                row = await job_repo.get_internal(db, uuid.UUID(job_id))
                if row:
                    try:
                        row.failed_reason = FailedReason(failed_reason_for(failure_class))
                    except (ValueError, AttributeError):
                        row.failed_reason = FailedReason.unhandled
                    # THE USER'S ACCOUNT, always: the job's final message is rendered from this
                    # record, and a dead-lettered job without one read as nothing at all
                    row.final_result = refused_result(
                        FailureCategory(category or FailureCategory.internal_pipeline_failure.value),
                        job_id=job_id, owner_id=str(getattr(row, "owner_id", "") or "")).to_dict()
            await db.commit()
    except Exception as exc:                       # noqa: BLE001 - the refusal must still stand
        jlog.warning("pre-execution refusal: could not mark job failed: %s", exc)
    record_dead_letter(job_id, failure_class, dependency, detail)
    try:
        publish(user_message)
    except Exception:                              # noqa: BLE001
        pass
    return {"job_id": job_id, "status": "failed", "reason": reason}
