# Responsibility: Decide a run's one terminal status and the truthful public account of it.
# Owns: the terminal-status and failure-category vocabularies, the merge of durable facts, and the user-facing message.
# Boundaries: it reports.
from __future__ import annotations

import enum
import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from meshpipeline.application.artifact_policy import required_output_classes
from meshpipeline.contracts import engineering_text
from meshpipeline.contracts.review_outcome import ReviewExecution, ReviewVerdict
from meshpipeline.errors import FailureClass, user_message_for

# v5: `requirement_caveats` - machine-measured requirement near-misses delivered WITH the
# mesh (empty on every fully conforming run). v4 records predate the field and are read in a
# DOCUMENTED compat window with caveats=[] - which is true by construction, because a v4 run
# either conformed fully or was refused outright.
FINAL_RESULT_SCHEMA_VERSION = 5
_READABLE_SCHEMA_VERSIONS = frozenset({4, 5})


class TerminalStatus(str, enum.Enum):
    succeeded = "succeeded"
    failed = "failed"
    # Written by exactly ONE authority - application/job_cancel.py, on the owner's request - and
    # never derived by a worker: derive_terminal_status below answers succeeded or failed only, and
    # the run's `except Exception` still lets asyncio.CancelledError through untouched. A worker
    # that lost its lease to a cancel is fenced at its next side effect and records nothing.
    # Not a failure, so the taxonomy below carries no `cancelled` category.
    # `timed_out` IS a real, reachable failure (the top-level pipeline deadline): a run that
    # exhausts its logical budget fails with the `timed_out` category - it is not a distinct status.
    cancelled = "cancelled"


class FailureCategory(str, enum.Enum):
    incompatible_requirements = "incompatible_requirements"
    authoring_failed = "authoring_failed"
    native_execution_failed = "native_execution_failed"
    required_output_missing = "required_output_missing"
    gate_failed = "gate_failed"
    # The INPUT was refused before any mesh was built: the admission gate measured the surface
    # and the engine could not service it (a self-intersecting surface for a fill engine, say).
    # It used to land as `gate_failed`, whose headline - "the mesh did not meet the required
    # quality checks" - describes a mesh that never existed and sends the user to retry a run
    # that can only refuse again. This is the user's CAD, and the next step is to fix it.
    input_rejected = "input_rejected"
    review_rejected = "review_rejected"
    attempts_exhausted = "attempts_exhausted"
    delivery_failed = "delivery_failed"
    timed_out = "timed_out" # top-level pipeline-deadline exhaustion
    internal_pipeline_failure = "internal_pipeline_failure"
    # The worker holding the job died and the reaper failed the run. Authored by the reaper
    # alone (see worker_lost_result); never derived from graph facts, because a run that reaches
    # terminal derivation still has a worker.
    worker_lost = "worker_lost"
    # No worker ever picked the job up: it sat `pending`/`queued` past the reaper's ceiling. Also
    # the reaper's alone (never_started_result). Not `worker_lost` - no worker ever held it, and
    # telling the user one was lost gives them a failure that did not happen.
    never_started = "never_started"
    # NOTE: no `cancelled` - a cancel is the owner's decision, not a failure (see TerminalStatus).


#: The `executor_failed_gate` value the executor short-circuit stamps when node_geometry_admission
#: refused the INPUT (pipeline/executor.py). The one gate whose failure is the user's CAD rather
#: than the run: it derives `input_rejected`, every other gate derives `gate_failed`.
GEOMETRY_INPUT_GATE = "geometry"


# category → (headline, whether a mesh deliverable MAY exist, retry-sensible, user-change-needed)
_CATEGORY_META: dict[FailureCategory, tuple[str, bool, bool, bool]] = {
    FailureCategory.incompatible_requirements: (
        "The requested setup cannot be meshed as specified.", False, False, True),
    FailureCategory.authoring_failed: (
        "The mesh specification could not be prepared.", False, True, False),
    FailureCategory.native_execution_failed: (
        "The mesh could not be generated for this geometry.", False, True, False),
    FailureCategory.required_output_missing: (
        "The mesh run finished without producing the required output.", False, True, False),
    # Only the fallback: a failed gate that names its cause is told as that cause (see
    # render_message). This line no longer says "quality" - a naming mismatch reached users as
    # "did not meet the required quality checks" when no quality check had failed (job ac1daa3e).
    FailureCategory.gate_failed: (
        "The mesh did not pass one of its checks.", True, True, False),
    FailureCategory.input_rejected: (
        "The geometry cannot be meshed as it is.", False, False, True),
    FailureCategory.review_rejected: (
        "The mesh did not pass review.", True, True, False),
    FailureCategory.attempts_exhausted: (
        "A valid mesh could not be produced within the allowed attempts.", True, True, False),
    FailureCategory.delivery_failed: (
        "The mesh was built but could not be stored for download.", False, True, False),
    FailureCategory.timed_out: (
        "The job ran out of time before completing.", False, True, False),
    FailureCategory.internal_pipeline_failure: (
        "Something went wrong on our side while running the job.", False, True, False),
    FailureCategory.worker_lost: (
        "The worker running this job was lost before it finished.", False, True, False),
    FailureCategory.never_started: (
        "No worker picked this run up.", False, True, False),
}

# Categories whose closing sentence is OWNED by errors.py: the same class the rest of the
# pipeline classifies with, so the console, the socket fallback and a dead-letter all say one
# thing about whose problem it is and what to do next.
_CATEGORY_CLASS: dict[FailureCategory, FailureClass] = {
    FailureCategory.input_rejected: FailureClass.DOMAIN_REJECTED,
    FailureCategory.worker_lost:    FailureClass.WORKER_LOST,
    FailureCategory.never_started:  FailureClass.NEVER_STARTED,
}


@dataclass(frozen=True)
class FinalResult:
    schema_version: int
    job_id: str
    owner_id: str
    status: TerminalStatus
    engine: str = ""
    purpose: str = ""
    dimensionality: str = ""
    requested_mesh_fidelity: str | None = None   # the user's own choice; None = never stated
    effective_mesh_fidelity: str = ""            # the deterministic operational tier
    mesh_fidelity_source: str = ""               # user | default
    fidelity_policy_version: str = ""
    approved_snapshot_id: str = ""
    executor_success: bool = False
    # SPLIT (v4): the verdict is about the MESH and exists only when the review concluded; the
    # execution state is about the REVIEW and always exists. The single `review` field they
    # replace could not tell "we rejected your mesh" from "we could not judge it".
    reviewer_verdict: ReviewVerdict | None = None
    review_execution: ReviewExecution = ReviewExecution.not_reached
    failed_gate: str = ""
    patch_contract_ok: bool | None = None
    outcome_code: str = ""                       # "success", "cancelled" or a FailureCategory value
    failure_category: str | None = None
    attempts: int = 0
    attempts_max: int = 0
    required_ready: bool = False
    delivered_types: list[str] = field(default_factory=list)   # logical ready-artifact types
    # machine-measured requirement near-misses delivered WITH the mesh; authored only by the
    # executor's typed gate, stated verbatim on every surface, waivable by nobody
    requirement_caveats: list = field(default_factory=list)
    # THE FALLBACK LADDER'S ACCOUNT (pipeline/engine_fallback.final_record): the approved engine,
    # every attempt's engine, each switch and why, the engine that built the delivered mesh, and
    # on a mesh failure the one offer. Added without a schema bump: it defaults to {}, a reader of
    # an older record reads {}, and an older reader ignores a key it does not know.
    engine_ladder: dict = field(default_factory=dict)
    # WHICH BYTES THIS RESULT WAS BUILT FROM, when they were not the ones the customer uploaded
    # (pipeline/repair_promote.py): the original upload's identity, the repaired bytes that
    # replaced it, and the engine the replacement was proved to stage for. Empty on every run that
    # meshed the upload as it arrived. A delivered mesh has to be able to say this - "we fixed
    # your file and meshed the fix" is a different claim from "we meshed your file", and a
    # customer is entitled to know which one they are holding. Added without a schema bump: it
    # defaults to {}, a reader of an older record reads {}, and an older reader ignores a key it
    # does not know.
    repair_lineage: dict = field(default_factory=dict)

    optional_warnings: list[str] = field(default_factory=list)
    missing_outputs: list[str] = field(default_factory=list)
    finalized_at: str = ""
    # WHAT ACTUALLY FAILED (contracts/failure_cause.py), beside the coarse category: the cause the
    # failing gate named, the plain sentence saying it (names, numbers, the limit), and what the
    # user can do next. Empty on success and wherever no gate named a cause, and then the message
    # keeps the category's headline. Added without a schema bump: every field defaults, a reader
    # of an older record reads '', and an older reader ignores keys it does not know.
    failure_cause: str = ""
    failure_detail: str = ""
    failure_next_step: str = ""
    # True when the retry policy ended the run early because another attempt could not change
    # this cause (pipeline/graph.route_after_executor) - said in the message, so a stop after one
    # attempt reads as a decision, not as a budget that ran out.
    retry_skipped: bool = False
    # HOW MANY THINGS A PARKED RUN IS WAITING ON A PERSON FOR (repair review). Non-zero only on the
    # record of a run that parked in `pending_review`; the message then says it is waiting rather
    # than that it failed. Added without a schema bump: it defaults to 0 and an older reader
    # ignores the key.
    review_parked: int = 0
    # WHAT THE ENGINEER ALREADY SAID TO LEAVE, on a re-run that failed with nothing new to ask
    # (repair review): {"count": n, "codes": {defect_code: n}}. The run then ends as an ordinary
    # failure - never another park on the same questions - and the message says what was left.
    review_left: dict = field(default_factory=dict)
    # HOW MANY UNSURE DEFECTS THE MINT CAP DROPPED (repair_review_minting.MINT_CAP), so the review
    # can say "showing the largest N of M" instead of presenting a capped queue as the whole part.
    review_truncated: int = 0
    # WHAT THE BUILD DID WITH THE USER'S OWN NOTES (contracts/user_notes): the one plain line each
    # step that read them chose to leave, said on the result as "From your notes: ...". Best effort
    # and never a check (NOTE-3). Added without a schema bump: it defaults to [] and an older
    # reader ignores the key.
    notes_remarks: list = field(default_factory=list)

    def __post_init__(self) -> None:
        # THE invariant, enforced at construction so no path can violate it.
        concluded = self.review_execution is ReviewExecution.completed
        if (self.reviewer_verdict is not None) != concluded:
            raise ValueError(
                "reviewer_verdict must be present exactly when review_execution == completed; "
                f"got verdict={self.reviewer_verdict!r} execution={self.review_execution!r}")

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status.value
        d["reviewer_verdict"] = None if self.reviewer_verdict is None else self.reviewer_verdict.value
        d["requirement_caveats"] = [dict(c) for c in (self.requirement_caveats or [])]
        d["review_execution"] = self.review_execution.value
        return d

    @staticmethod
    def from_dict(d: dict) -> FinalResult:
        v = d.get("schema_version")
        if v not in _READABLE_SCHEMA_VERSIONS:
            raise ValueError(f"final_result schema_version {v!r} is not readable "
                             f"(accepted: {sorted(_READABLE_SCHEMA_VERSIONS)}) "
                             "- refusing to render it")
        return FinalResult(
            schema_version=v, job_id=str(d["job_id"]), owner_id=str(d["owner_id"]),
            status=TerminalStatus(d["status"]), engine=d.get("engine", ""),
            purpose=d.get("purpose", ""), dimensionality=d.get("dimensionality", ""),
            requested_mesh_fidelity=d.get("requested_mesh_fidelity"),
            effective_mesh_fidelity=d.get("effective_mesh_fidelity", ""),
            mesh_fidelity_source=d.get("mesh_fidelity_source", ""),
            fidelity_policy_version=d.get("fidelity_policy_version", ""),
            approved_snapshot_id=d.get("approved_snapshot_id", ""),
            executor_success=bool(d.get("executor_success", False)),
            reviewer_verdict=(None if d.get("reviewer_verdict") is None
                              else ReviewVerdict(d["reviewer_verdict"])),
            requirement_caveats=list(d.get("requirement_caveats") or []),
            engine_ladder=(dict(d["engine_ladder"])
                           if isinstance(d.get("engine_ladder"), Mapping) else {}),
            review_execution=ReviewExecution(d.get("review_execution", "not_reached")),
            failed_gate=d.get("failed_gate", ""),
            patch_contract_ok=d.get("patch_contract_ok"), outcome_code=d.get("outcome_code", ""),
            failure_category=d.get("failure_category"), attempts=int(d.get("attempts", 0)),
            attempts_max=int(d.get("attempts_max", 0)),
            required_ready=bool(d.get("required_ready", False)),
            delivered_types=list(d.get("delivered_types", [])),
            repair_lineage=(dict(d["repair_lineage"])
                            if isinstance(d.get("repair_lineage"), Mapping) else {}),
            optional_warnings=list(d.get("optional_warnings", [])),
            missing_outputs=list(d.get("missing_outputs", [])),
            finalized_at=d.get("finalized_at", ""),
            failure_cause=str(d.get("failure_cause") or ""),
            failure_detail=str(d.get("failure_detail") or ""),
            failure_next_step=str(d.get("failure_next_step") or ""),
            retry_skipped=bool(d.get("retry_skipped", False)),
            review_parked=int(d.get("review_parked", 0) or 0),
            review_left=(dict(d["review_left"])
                         if isinstance(d.get("review_left"), Mapping) else {}),
            review_truncated=int(d.get("review_truncated", 0) or 0),
            notes_remarks=[str(r) for r in (d.get("notes_remarks") or []) if str(r).strip()])


# WHAT A CRASH STILL KNOWS.
# A late exception - the Reviewer failing while building its evidence, say - unwinds the graph
# and leaves no returned state. The crash path used to answer that by declaring the run's facts
# unknown: engine "", executor_success False, attempts 0. But those facts were not unknown, they
# were merely not in scope. The approved intent is fingerprint-verified on the dispatch payload,
# and every stage that completed wrote its result into graph state the fenced checkpointer had
# already persisted.
# So a crash reports what is DURABLE, and only defaults what genuinely is not. It never infers
# success: an absent checkpoint means executor_success stays False, because "we did not observe
# it" and "it did not happen" must fail the same conservative way.
def merge_durable_facts(*, approved: Mapping[str, Any] | None = None,
                        checkpoint_state: Mapping[str, Any] | None = None,
                        db_attempt: int | None = None) -> dict:
    a = approved or {}
    s = checkpoint_state or {}

    def _s(mapping, key, default=""):
        v = mapping.get(key, default)
        return v if isinstance(v, str) else default

    # ATTEMPTS: the checkpoint's retry_count is the run's own counter; the job row's
    # current_attempt is the durable fallback. Never negative, never invented.
    attempts = s.get("retry_count")
    if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 0:
        attempts = db_attempt if isinstance(db_attempt, int) and db_attempt >= 0 else 0

    return {
        # approved intent - fingerprint-verified before dispatch, so it is as authoritative
        # after a crash as before one
        "engine": _s(s, "engine") or _s(a, "mesh_engine") or _s(a, "engine"),
        "purpose": _s(s, "purpose") or _s(a, "purpose"),
        "dimensionality": _s(s, "dimensionality") or _s(a, "dimensionality"),
        "approved_snapshot_id": _s(a, "approved_snapshot_id"),
        # stage outcomes - only ever what a completed stage actually recorded
        "executor_success": bool(s.get("executor_success", False)),
        "failed_gate": _s(s, "executor_failed_gate"),
        # what that gate said failed, and its facts - recorded by the same completed executor
        # step as the gate key, so as durable as it is
        "failure_cause": _s(s, "executor_failure_cause"),
        "failure_facts": (dict(s["executor_failure_facts"])
                          if isinstance(s.get("executor_failure_facts"), Mapping) else {}),
        "reviewer_verdict": _s(s, "reviewer_verdict"),
        "attempts": int(attempts),
    }


def build_final_result(*, job_id: str, owner_id: str, status: TerminalStatus, engine: str,
                       purpose: str, dimensionality: str, approved_snapshot_id: str,
                       requested_mesh_fidelity: str | None = None,
                       effective_mesh_fidelity: str = "",
                       mesh_fidelity_source: str = "",
                       fidelity_policy_version: str = "",
                       executor_success: bool, reviewer_verdict: str, failed_gate: str,
                       api_failure: str, attempts: int, attempts_max: int,
                       required_ready: bool, delivered_types: list[str],
                       optional_warnings: list[str],
                       pipeline_timed_out: bool = False,
                       # THE HANDOVER'S OWN FACT, carried from the delivery that made it
                       # (apply_delivery -> TerminalAssembly): the run reached `succeeded` and the
                       # store refused the mesh. Nothing else in this call can establish it -
                       # `required_ready` is False on every run that never built anything.
                       delivery_failed: bool = False,
                       requirement_caveats: list | None = None,
                       failure_cause: str = "",
                       failure_facts: Mapping | None = None,
                       review_reruns: int = 0,
                       review_blocking: list | None = None,
                       attempts_made: int | None = None) -> FinalResult:
    # `attempts` is the run's retry counter - the budget the category is judged against.
    # `attempts_made`, when the run knows it, is what the record SAYS was used: the attempts that
    # started a mesher (pipeline/engine_fallback.attempts_made), the same number the job row shows.
    _shown = attempts if attempts_made is None else max(0, int(attempts_made))
    _verdict = (reviewer_verdict or "").strip().upper()

    # REVIEW-COMPLETION INVARIANT.
    # `reviewer_verdict` is written by exactly one place: run_unified_review returns a verdict
    # ONLY from an Eligibility.PASS/FAIL decision. Every other exit - deadline exhausted, a
    # submission refused as ungrounded or missing an axis, missing evidence, provider down -
    # returns api_failure and NO verdict. So `api_failure` set at terminal time proves the final
    # attempt produced no eligible verdict, and any verdict still in state was RETAINED from an
    # earlier attempt (the graph carries reviewer_verdict forward across retries).
    # A retained verdict must never be reported as this run's judgement of the mesh.
    # bare or router-wrapped (`<<API_FAILURE:reviewer_timeout>>`), the reviewer's own marker
    _reviewer_marker = _bare_marker(api_failure).startswith("reviewer_")
    if api_failure and (_reviewer_marker or _verdict in ("PASS", "FAIL")):
        # The review RAN and did not conclude: either a reviewer-owned failure marker, or a
        # verdict retained from an earlier attempt that this one did not reproduce. Either way
        # there is no verdict for THIS attempt - and a retained one must never be reported as
        # this run's judgement of the mesh.
        execution, verdict = ReviewExecution.failed_to_complete, None
    elif _verdict and (failed_gate or not executor_success):
        # A failed hard gate routes straight back to authoring without reaching the reviewer, and
        # an executor that never validated a mesh has nothing to review. The verdict present is
        # retained from an earlier attempt, of either polarity.
        execution, verdict = ReviewExecution.not_reached, None
    elif _verdict == "FAIL":
        # Everything above is excluded: the executor validated a mesh, no gate failed, nothing
        # failed on our side. Eligibility accepted this attempt and the application derived FAIL.
        execution, verdict = ReviewExecution.completed, ReviewVerdict.failed
    elif _verdict == "PASS":
        execution, verdict = ReviewExecution.completed, ReviewVerdict.passed
    else:
        execution, verdict = ReviewExecution.not_reached, None

    patch_ok: bool | None = None
    if failed_gate:
        patch_ok = failed_gate != "patch_contract"
    elif executor_success:
        patch_ok = True

    if status == TerminalStatus.succeeded:
        # CONSTRUCTION-TIME INVARIANT: succeeded beside a FAIL review verdict is lawful only when
        # the delivery SAYS so - the review's open points listed (review_concerns), or a record
        # from before that kind existed (layer_coverage). Any other path that derives succeeded
        # with a failed review would read as a pass, and is caught here instead of shipped. Once
        # the measured limits decide, their verdict is what the delivery says (measured_verdict),
        # and the review's points ride beside it as notes.
        if verdict is ReviewVerdict.failed and not any(
                isinstance(c, dict) and c.get("kind") in ("layer_coverage", REVIEW_CONCERNS,
                                                          MEASURED_VERDICT)
                for c in (requirement_caveats or [])):
            raise ValueError(
                "succeeded with a FAIL review verdict requires a kind='review_concerns' (or "
                "'measured_verdict', or legacy 'layer_coverage') caveat - refusing to build a "
                "contradictory FinalResult")
        # The same for a review that did not finish: a delivery without a verdict is lawful only
        # when it SAYS so, through its typed caveat (review_inconclusive_caveat).
        if execution is ReviewExecution.failed_to_complete and not any(
                isinstance(c, dict) and c.get("kind") == REVIEW_INCONCLUSIVE
                for c in (requirement_caveats or [])):
            raise ValueError(
                "succeeded with a review that did not finish requires a "
                f"kind='{REVIEW_INCONCLUSIVE}' caveat - refusing to deliver it unstated")
        return FinalResult(
            requirement_caveats=list(requirement_caveats or []),
            schema_version=FINAL_RESULT_SCHEMA_VERSION, job_id=job_id, owner_id=owner_id,
            status=status, engine=engine, purpose=purpose, dimensionality=dimensionality,
            requested_mesh_fidelity=requested_mesh_fidelity,
            effective_mesh_fidelity=str(effective_mesh_fidelity or ""),
            mesh_fidelity_source=str(mesh_fidelity_source or ""),
            fidelity_policy_version=str(fidelity_policy_version or ""),
            approved_snapshot_id=approved_snapshot_id, executor_success=True,
            reviewer_verdict=verdict, review_execution=execution,
            failed_gate="", patch_contract_ok=True, outcome_code="success", failure_category=None,
            attempts=_shown, attempts_max=attempts_max, required_ready=required_ready,
            delivered_types=list(delivered_types), optional_warnings=list(optional_warnings),
            missing_outputs=[], finalized_at=datetime.now(UTC).isoformat())

 # FAILURE precedence (most specific, product-meaningful cause first)
    cat = _derive_failure_category(executor_success=executor_success, verdict=verdict,
                                   execution=execution,
                                   failed_gate=failed_gate, api_failure=api_failure,
                                   required_ready=required_ready, attempts=attempts,
                                   attempts_max=attempts_max,
                                   pipeline_timed_out=pipeline_timed_out,
                                   delivery_failed=delivery_failed)
    # THE CAUSE is told only where the category says a gate decided the outcome: the account
    # belongs to the gate that failed on the final attempt, and nowhere else.
    cause, detail, next_step = ("", "", "")
    if cat is FailureCategory.gate_failed:
        cause, detail, next_step = _cause_account(failed_gate, failure_cause, failure_facts,
                                                  engine)
    elif cat is FailureCategory.review_rejected and review_blocking:
        # THE ONLY WAY A REVIEW FAILS A RUN: the mesh is the wrong problem. Say which way, in the
        # taxonomy's own plain words, beside what the reviewer saw.
        detail, next_step = _wrong_problem_account(review_blocking)
    elif cat is FailureCategory.delivery_failed:
        # THE HANDOVER IS TOLD AS THE HANDOVER. The category carried no detail and no next step
        # of its own, so two generic renderer lines spoke for the one failure where a finished
        # mesh exists and the next step is not "run it again". The mesh's own standing -
        # reviewed, or reviewed inconclusively - is said here too, because it is the part of
        # this the user still holds; it rides as a caveat and never as the cause.
        from meshpipeline.contracts.failure_cause import FailureCause, describe
        _facts = {"validated": bool(executor_success),
                  "reviewed": verdict is ReviewVerdict.passed,
                  "review_marker": (_bare_marker(api_failure)
                                    if execution is ReviewExecution.failed_to_complete
                                    and _reviewer_marker else "")}
        detail, next_step = describe(FailureCause.DELIVERY_FAILED, _facts)
        cause, failure_facts = FailureCause.DELIVERY_FAILED.value, _facts
    elif cat is FailureCategory.input_rejected:
        # The admission refusal, split by WHOSE it is. Only a MEASURED refusal is the CAD's; a
        # refusal of the DECLARED setup alone (a symmetry patch or a parameter this engine cannot
        # build) is the request's, and a valid file must not be sent back for repair over it.
        # Either way the recorded reason is said - it is the one thing the user can act on.
        cat, cause, detail, next_step = _admission_account(failure_facts, engine)
    elif (cat is FailureCategory.internal_pipeline_failure
          and execution is ReviewExecution.failed_to_complete
          and _bare_marker(api_failure).startswith("reviewer_")):
        # OUR failure still names what failed. The review did not conclude, so nothing may be said
        # about the mesh - but "something went wrong on our side" says nothing at all, and the
        # user of job 53bbce4b read it after a mesh had passed every gate. Which way the review
        # stopped, and whether it was already started again, is known here. Only for the
        # reviewer's OWN marker: a verdict retained from an earlier attempt beside a builder's
        # provider failure is failed_to_complete too, and there the review never ran at all.
        from meshpipeline.contracts.failure_cause import FailureCause, describe
        _facts = {"marker": _bare_marker(api_failure), "validated": bool(executor_success),
                  "reruns": max(0, int(review_reruns or 0))}
        detail, next_step = describe(FailureCause.REVIEW_INCOMPLETE, _facts)
        cause, failure_facts = FailureCause.REVIEW_INCOMPLETE.value, _facts
    from meshpipeline.contracts.failure_cause import retry_can_help
    # WHAT SURVIVES A FAILED HANDOVER. Every other failure record carries no caveats, and should
    # not: there is no delivered mesh for them to qualify. A delivery failure is the one failure
    # where the mesh was finished and judged - the run WAS `succeeded` until the store refused it
    # - so the statements that would have ridden with the mesh stay on the record. On job
    # 0ff6f9e5 the review-inconclusive caveat was the only durable trace that no verdict had been
    # reached on that mesh, and the downgrade dropped it.
    _kept_caveats = (list(requirement_caveats or [])
                     if cat is FailureCategory.delivery_failed else [])
    return FinalResult(
        failure_cause=cause, failure_detail=detail, failure_next_step=next_step,
        requirement_caveats=_kept_caveats,
        retry_skipped=bool(cause) and not retry_can_help(cause, failure_facts),
        schema_version=FINAL_RESULT_SCHEMA_VERSION, job_id=job_id, owner_id=owner_id, status=status,
        engine=engine, purpose=purpose, dimensionality=dimensionality,
        requested_mesh_fidelity=requested_mesh_fidelity,
        effective_mesh_fidelity=str(effective_mesh_fidelity or ""),
        mesh_fidelity_source=str(mesh_fidelity_source or ""),
        fidelity_policy_version=str(fidelity_policy_version or ""),
        approved_snapshot_id=approved_snapshot_id, executor_success=executor_success,
        reviewer_verdict=verdict, review_execution=execution,
        failed_gate=failed_gate, patch_contract_ok=patch_ok, outcome_code=cat.value,
        failure_category=cat.value, attempts=_shown, attempts_max=attempts_max,
        required_ready=False, delivered_types=[], optional_warnings=list(optional_warnings),
        # Derived from the ONE artifact policy, never named here: a literal list silently
        # disagreed with the policy the moment a second required class was added.
        missing_outputs=list(required_output_classes(engine)),
        finalized_at=datetime.now(UTC).isoformat())


def _wrong_problem_account(blocking: list) -> tuple[str, str]:
    """(what failed, what to do next) for a run the review failed as the wrong problem."""
    from meshpipeline.agents.reviewer.review_policy import WRONG_PROBLEM
    rows = [f for f in blocking if isinstance(f, Mapping)]
    parts = []
    for f in rows:
        words = WRONG_PROBLEM.get(str(f.get("blocking") or ""), "the mesh is the wrong problem")
        seen = engineering_text.plain(str(f.get("finding") or "")).strip().rstrip(" .")
        parts.append(f"{words[0].upper()}{words[1:]}" + (f" - the reviewer saw: {seen[:600]}"
                                                         if seen else "") + ".")
    detail = ("Every automatic check on the mesh passed, but it represents a different problem "
              "than the one you confirmed: " + " ".join(parts)).strip()
    next_step = ("Check the geometry and setup you confirmed - the boundaries, the flow "
                 "direction, the size and units - then say \"run it again\", or tell me what to "
                 "change first.")
    return detail, next_step


def _bare_marker(api_failure: str) -> str:
    raw = str(api_failure or "").strip()
    if raw.startswith("<<API_FAILURE:") and raw.endswith(">>"):
        raw = raw[len("<<API_FAILURE:"):-2].strip()
    return raw


#: The first line of every cancelled verdict. The owner asked; nothing broke.
CANCELLED_MESSAGE = "Cancelled by you."


def build_cancelled_result(*, job_id: str, owner_id: str, engine: str = "", purpose: str = "",
                           dimensionality: str = "", approved_snapshot_id: str = "",
                           attempts: int = 0, failed_gate: str = "",
                           failure_cause: str = "") -> FinalResult:
    """The terminal record of a job its owner cancelled.

    Built from DURABLE facts only (the approved intent, the row's attempt counter, and whatever
    this generation's own checkpoint had already recorded), by the cancel authority and never by
    a worker. `executor_success` stays False and nothing is delivered: a cancelled run's mesh,
    finished or not, is never handed over. Not a failure - `failure_category` is None and
    `outcome_code` says `cancelled` - so metering and the message never treat it as one.

    `failed_gate` AND `failure_cause` ARE CARRIED, AND CARRYING THEM IS NOT A FAILURE REPORT.
    Job 6ddb58aa built a 283,410,955-cell mesh, had it refused by `quality_floor` on four
    measured problems, and was then cancelled by its owner. Its durable checkpoint held
    `executor_failed_gate` = `quality_floor` in each of its last three rows while
    `final_result ->> 'failed_gate'` read "": the fact was written down, survived, and was
    dropped on the way into the one record anybody reads afterwards. These two parameters are
    what let the cancel authority pass it through. What they must NOT do is change the kind of
    the record - a cancel stays a cancel, `failure_category` is None and `render_message`
    returns at the cancelled branch without ever reading the gate - so the record stops lying
    about what the run knew without acquiring a failure it did not have.
    """
    return FinalResult(
        schema_version=FINAL_RESULT_SCHEMA_VERSION, job_id=job_id, owner_id=owner_id,
        status=TerminalStatus.cancelled, engine=engine, purpose=purpose,
        dimensionality=dimensionality, approved_snapshot_id=approved_snapshot_id,
        executor_success=False, reviewer_verdict=None,
        review_execution=ReviewExecution.not_reached, failed_gate=failed_gate,
        failure_cause=failure_cause, patch_contract_ok=None,
        outcome_code=TerminalStatus.cancelled.value, failure_category=None,
        attempts=max(int(attempts or 0), 0), attempts_max=0, required_ready=False,
        delivered_types=[], optional_warnings=[],
        missing_outputs=list(required_output_classes(engine)),
        finalized_at=datetime.now(UTC).isoformat())


def _derive_failure_category(*, executor_success: bool, verdict: ReviewVerdict | None,
                             execution: ReviewExecution, failed_gate: str,
                             api_failure: str, required_ready: bool, attempts: int,
                             attempts_max: int,
                             pipeline_timed_out: bool = False,
                             delivery_failed: bool = False) -> FailureCategory:
    # 0. THE HANDOVER FAILED. Delivery runs only on a decision that already said `succeeded`
    #    (pipeline_run), so by the time this is true the mesh is built, every gate has passed and
    #    the store is the one thing that refused. That is a fact about delivery whatever the
    #    review did, so it outranks every reading below - including rule 1, whose claim (we have
    #    no judgement to report) is about the review and not about what failed.
    #    JOB 0ff6f9e5, 2026-11: a 283,410,955-cell conjugate cold plate, 5h07m on 64 cores, every
    #    gate passed, the review forgiven by derive_terminal_status - and a 10.6 GB case bundle
    #    against an int4 size column. Rule 1 fired on the forgiven review, rule 4 was unreachable
    #    behind `verdict is passed`, and the record said `review_incomplete`: the reviewer was
    #    blamed for a 32-bit column, and the user was told to re-run a five-hour mesh that would
    #    have stopped in the same place. A review the status derivation FORGAVE is by definition
    #    not the reason the run failed; it survives here as a caveat on the record, not as the
    #    cause. It outranks `timed_out` too - that category is for a run that ran out of time
    #    mid-flight, and this one reached the end and was handed over.
    if delivery_failed:
        return FailureCategory.delivery_failed
    # 1. THE REVIEW DID NOT CONCLUDE. Our side failed, so no judgement about the user's mesh is
    #    available to report. This outranks every product-meaningful cause below, because each of
    #    those asserts something we did not establish. The one thing that still outranks it is a
    #    top-level timeout, which is the more specific and more actionable reason the review had
    #    no budget left to conclude in.
    if execution is ReviewExecution.failed_to_complete and not pipeline_timed_out:
        return FailureCategory.internal_pipeline_failure
    # 2. A technical gate the mesh ACTUALLY failed. Checked before the review because a failed
    #    hard gate short-circuits back to authoring without reaching the reviewer, so any verdict
    #    present alongside it is retained from an earlier attempt, not a judgement of this mesh.
    #    The INPUT gate is the one exception in kind: nothing was built, the CAD itself was
    #    refused, and that is the user's to fix - not a quality check a retry could pass.
    if failed_gate == GEOMETRY_INPUT_GATE:
        return FailureCategory.input_rejected
    if failed_gate:
        return FailureCategory.gate_failed
    # 3. An ELIGIBLE reviewer rejection. Reachable only when the review concluded - see the
    #    review-completion invariant in build_final_result.
    # ONLY (completed, failed) may be reported as a quality rejection.
    if execution is ReviewExecution.completed and verdict is ReviewVerdict.failed:
        return FailureCategory.review_rejected
    # 4. Execution succeeded and the mesh was validated, but the required deliverable never
    #    stored. The INFERENCE that stands in for rule 0 where no delivery fact was handed in
    #    (a record rebuilt from durable state, a caller that predates the fact). It stays behind
    #    the PASS verdict deliberately: `not required_ready` is also true of every run that never
    #    built anything, so without a concluded review it is not evidence of a delivery at all.
    if executor_success and verdict is ReviewVerdict.passed and not required_ready:
        return FailureCategory.delivery_failed
    # the run exhausted its TOP-LEVEL pipeline budget mid-flight. This outranks the generic
    # causes below (a provider error or an unvalidated mesh is usually a CONSEQUENCE of running out of
    # time, not the reason), but never the specific product causes above - a mesh the reviewer
    # actually rejected, or a gate it actually failed, is reported as what it was.
    if pipeline_timed_out:
        return FailureCategory.timed_out
    if api_failure:
        return FailureCategory.internal_pipeline_failure
    if not executor_success:
        # never validated a mesh within the budget
        return (FailureCategory.attempts_exhausted if attempts_max and attempts >= attempts_max
                else FailureCategory.native_execution_failed)
    return FailureCategory.internal_pipeline_failure


def _cause_account(failed_gate: str, failure_cause: str, failure_facts: Mapping | None,
                   engine: str) -> tuple[str, str, str]:
    """(cause, what failed, what to do next) for a failed gate. The cause is the one the
    executor recorded. A record without one (written before causes existed) falls back only for
    the executor's single-cause seams - finalize, solvability, the domain and geometry checks. A
    declared gate is never guessed from its key: one gate can mean several things (manifest_valid
    covers a mesher that stopped, a boundary that is missing and a mesh over budget), and naming
    the wrong one would be a new lie in place of the old vague sentence."""
    from meshpipeline.contracts.failure_cause import SEAM_CAUSES, as_cause, describe
    cause = as_cause(failure_cause)
    facts: Mapping = failure_facts if isinstance(failure_facts, Mapping) else {}
    if cause is None:
        facts = {}
        cause = SEAM_CAUSES.get(failed_gate)
    if cause is None:
        return "", "", ""
    label = engine
    try:
        from meshpipeline.engines.registry import engine_label
        label = engine_label(engine) or engine
    except Exception:  # noqa: BLE001
        pass
    what, next_step = describe(cause, facts, engine=label)
    return (cause.value, what, next_step) if what else ("", "", "")


def _admission_account(failure_facts: Mapping | None,
                       engine: str) -> tuple[FailureCategory, str, str, str]:
    """(category, cause, what failed, next step) for a run admission refused before any build.
    The phases come from node_geometry_admission; a record without them (written before they
    were recorded) stays input_rejected with errors.py's sentence and no reason, as before."""
    from meshpipeline.contracts.failure_cause import FailureCause, clean_reason, describe
    facts: Mapping = failure_facts if isinstance(failure_facts, Mapping) else {}
    phases = {str(p) for p in (facts.get("phases") or [])}
    reason = clean_reason(facts.get("reason"))
    declared_reason = clean_reason(facts.get("declared_reason"))
    if facts.get("refused_by_design") and declared_reason:
        # REFUSED BY DESIGN: the engine cannot take this FORM of file for this flow - its declared
        # limit, not a defect in the file and not a crash. Said as exactly that, with the fact that
        # nothing was built; the run's one offer (engine_fallback.offer) carries the way on - the
        # engines that can take the file, or the file every engine for this flow takes.
        return (FailureCategory.incompatible_requirements, FailureCause.GEOMETRY_REJECTED.value,
                f"{declared_reason}. Nothing was built, and no attempt was used.", "")
    if phases and "measured" not in phases:
        reason = declared_reason or reason
        label = engine
        try:
            from meshpipeline.engines.registry import engine_label
            label = engine_label(engine) or engine
        except Exception:  # noqa: BLE001
            pass
        what = (f"The requested setup cannot be meshed{f' by {label}' if label else ''} as "
                "specified" + (f": {reason}." if reason else ".") + " Your geometry was not "
                "the problem.")
        return (FailureCategory.incompatible_requirements, "", what,
                "Tell me what to change in this chat - the setting, or the engine - and I "
                "will set up a new run.")
    if not reason:
        return FailureCategory.input_rejected, "", "", ""
    # the CAD's own reason when the record separates the kinds, else the joined one
    measured_reason = clean_reason(facts.get("measured_reason")) or reason
    what, _ = describe(FailureCause.GEOMETRY_REJECTED, {"reason": measured_reason},
                       engine=engine)
    if "declared" in phases and declared_reason:
        # BOTH refused: fixing the file alone would meet the setup refusal on the next run, so
        # the second change is named too
        what += (f" The setup also needs a change before this can run: {declared_reason}. "
                 "Tell me what to change in this chat when you upload the fixed file.")
    return FailureCategory.input_rejected, FailureCause.GEOMETRY_REJECTED.value, what, ""


def _render_fidelity(fr: FinalResult) -> str:
    # The mesh-detail line renders the effective tier with its provenance; a record with no tier
    # renders nothing rather than inventing one.
    from meshpipeline.engines import fea_review
    from meshpipeline.pipeline.enums import render_fidelity_line
    if fea_review.is_fea(fr.purpose):
        # an FEA mesh has no detail level: one rules-based plan (PLAN-fea-14), never a tier
        return ""
    if fr.effective_mesh_fidelity and fr.mesh_fidelity_source:
        return render_fidelity_line(effective=fr.effective_mesh_fidelity,
                                    source=fr.mesh_fidelity_source)
    return ""


def with_engine_ladder(fr: FinalResult, record: Mapping | None) -> FinalResult:
    import dataclasses
    return dataclasses.replace(fr, engine_ladder=dict(record or {}))


def with_repair_lineage(fr: FinalResult, record: Mapping | None) -> FinalResult:
    """Record that this result was built from repaired bytes rather than the upload.

    Carried onto the result rather than derived from it: by the time a terminal record is built
    the workspace is gone and the graph state is about to be, so the only place this can come from
    is the run that promoted the repair.
    """
    import dataclasses
    return dataclasses.replace(fr, repair_lineage=dict(record or {}))


def with_review_parked(fr: FinalResult, count: int) -> FinalResult:
    """Mark this result as the record of a run parked for review on `count` things."""
    import dataclasses
    return dataclasses.replace(fr, review_parked=int(count))


def with_review_left(fr: FinalResult, left: Mapping | None) -> FinalResult:
    """Mark this failure as one whose only questions the engineer already answered "leave it"."""
    import dataclasses
    return dataclasses.replace(fr, review_left=dict(left or {}))


def with_notes_remarks(fr: FinalResult, remarks: list | None) -> FinalResult:
    """What the steps that read the user's notes said they did with them (best effort)."""
    import dataclasses
    return dataclasses.replace(fr, notes_remarks=[str(r) for r in (remarks or []) if str(r).strip()])


def with_review_truncated(fr: FinalResult, dropped: int) -> FinalResult:
    import dataclasses
    return dataclasses.replace(fr, review_truncated=max(int(dropped or 0), 0))


def _render_left(left: Mapping) -> str:
    count = int(left.get("count", 0) or 0)
    raw = left.get("codes")
    codes: Mapping = raw if isinstance(raw, Mapping) else {}
    what = ", ".join(f"{n} {str(code).replace('_', ' ')}" for code, n in sorted(codes.items()))
    things = "1 thing" if count == 1 else f"{count} things"
    return (f"You chose to leave {things} as {'it was' if count == 1 else 'they were'}"
            f"{f' ({what})' if what else ''}, so the run went on with the part as it stands. It "
            "still failed, and there is nothing new to ask you about, so the run ends here rather "
            "than asking you the same questions again.")


def _render_parked(count: int) -> str:
    things = "1 thing" if count == 1 else f"{count} things"
    return (f"The repair is waiting on you. It left {things} for you to decide, and nothing was "
            "changed without you: your file is as it was except for the repairs it was sure of. "
            "Review them and the run will pick up from there.")


def render_message(fr: FinalResult) -> str:
    """The closing message: the account of the outcome, then the fallback ladder's line - on a
    success that another engine built, which one and why; on a mesh failure, the one offer."""
    # THE PARK IS NOT ASKED ABOUT A FULL SHELF. _holds_a_complete_delivery's docstring claims a
    # universal - a terminal record holding a complete delivery never says otherwise - and this
    # short-circuit is the one line in the file that could break it: _render_parked says the run
    # is waiting on a decision and names nothing that is stored, so a parked record with a mesh
    # on the shelf would go back to hiding it, which is this whole defect wearing a second hat.
    # It is unreachable today, and the reason is checkable rather than believed. It is NOT that a
    # parked run has no mesh manifest: `review_parked` is stamped only where the assembly's
    # status is `pending_review` (terminal_finalize.build_terminal_result), `required_ready` is
    # turned on for a FAILED record by application/redeliver.py alone, and redeliver_job refuses
    # any job row whose status is not exactly JobStatus.failed. The two flags are written on
    # either side of a status that the second one refuses. Enforced here anyway, in the file that
    # makes the claim, rather than left resting on a guard in another module that an operator
    # calls with their own arguments. A parked record that DID hold a delivery still says it is
    # parked: the line is carried into the full-shelf message rather than dropped, because "a
    # decision is waiting on you" is the one fact that run cannot afford to lose.
    if (fr.review_parked > 0 and fr.status == TerminalStatus.failed
            and not _holds_a_complete_delivery(fr)):
        return _render_parked(fr.review_parked)
    text = _render_outcome(fr)
    # THE USER'S OWN NOTES: what the build did with them, in the steps' own one plain line
    from meshpipeline.contracts.user_notes import result_lines
    text = "\n".join([text, *result_lines(fr.notes_remarks, consumer="delivery")])
    ladder = fr.engine_ladder if isinstance(fr.engine_ladder, Mapping) else {}
    if fr.status == TerminalStatus.succeeded:
        from meshpipeline.pipeline.engine_fallback import delivered_note
        extra = [delivered_note(ladder)]
        # a delivered mesh may carry an OPTIONAL improvement (engine_fallback.improvement_offer)
        offer = ladder.get("offer")
        if isinstance(offer, Mapping) and offer.get("optional"):
            extra.append(str(offer.get("text") or "").strip())
        return "\n".join([text, *(e for e in extra if e)])
    if fr.status == TerminalStatus.failed and fr.review_left:
        text = "\n".join((text, _render_left(fr.review_left)))
    if fr.status == TerminalStatus.failed:
        # WHAT EACH ATTEMPT DID, in plain words, before the one offer. Written for a run with no
        # valid mesh at all, and kept on a full shelf too, unlike the offer below: these are the
        # run's own per-attempt facts, so beside a stored mesh they read as the history that
        # produced it rather than as a denial that it exists. attempts_account is [] under two
        # attempts, which is every record seen on this path so far (0ff6f9e5 made one).
        from meshpipeline.pipeline.engine_fallback import attempts_account
        text = "\n".join([text, *attempts_account(ladder)])
    offer = ladder.get("offer")
    # THE LADDER OFFER IS WITHHELD FROM A FULL SHELF, and the reason is the offer's own words,
    # not its subject. A different engine is a reasonable thing to want beside a stored mesh, so
    # this is not a refusal to switch engines: the message's own next step already invites one
    # ("tell me what to change in this chat and I will set up a new run"), and an engine is a
    # change. What cannot be shown is this particular text. pipeline/engine_fallback.offer builds
    # it for a run that ended with nothing and opens it "<engine> could not mesh this shape:
    # <reason>."; printed under a download button serving 10.4 GB of that same mesh, that is not
    # a next step that merely clashes, it denies the thing on the screen. Rewording it is not the
    # fix either - the sentence is true of the run it was written for, and this branch is the one
    # record shape it was never written for.
    if (fr.status == TerminalStatus.failed and isinstance(offer, Mapping)
            and str(offer.get("text") or "").strip()
            and not _holds_a_complete_delivery(fr)):
        return "\n".join((text, str(offer["text"]).strip()))
    return text


#: THE SENTINEL, and the FIRST line of the full-shelf message. ui/js/render/outcome.js keys the
#: panel's headline off exactly one line of the closing message: it matches "Mesh generation
#: completed successfully." as kind "done", "Mesh generation did not complete successfully." as
#: kind "failed", strips whichever it found, and looks the kind up in its HEADLINE table. A
#: message carrying NEITHER gets kind "" - no headline at all, and no oc-<kind> wrapper class for
#: ui/css/theme.css to style - which is exactly what this message rendered as while it emitted no
#: sentinel of its own. This line is the third one, mapped there to kind "delivered" and the
#: headline "Your mesh is ready, after a failure on our side."
#: DO NOT CHANGE THE WORDING WITHOUT READING ui/js/render/outcome.js. The match is on the whole
#: line, so one comma moved here silently costs the panel its headline and its styling again.
#: It is also a true sentence on its own, because a sentinel the parser fails to strip is a
#: sentence the user reads: the mesh generation did complete, and the run did not.
DELIVERED_SENTINEL = "Mesh generation completed; the run did not."

#: THE SHELF LINE. Said in place of "No downloadable mesh deliverable is available." when the
#: record holds the delivery anyway. One line in one place, because the sentence it replaces is
#: asserted in three places below, and a fourth would have been written the next time someone
#: added a failure path.
#: TWO ENDINGS, because the line that follows it is not always a cause. "...and this is what
#: failed" is a forward pointer, and it is kept only where the record actually wrote an account
#: of the failure down. Where it did not, that pointer used to land on the CATEGORY headline -
#: "Something went wrong on our side while running the job." - which is a classification and not
#: a cause. Promising a cause we do not have is how a message starts being read as filler, and
#: the cost is the sentences around it: the user stops believing the shelf line too.
_SHELF_OPENING = ("Your mesh was built and it is stored: the deliverables on this result are "
                  "ready to download. The run is still recorded as failed")
DELIVERED_DESPITE_FAILURE = _SHELF_OPENING + ", and this is what failed."
DELIVERED_NO_RECORDED_CAUSE = _SHELF_OPENING + "."


def _holds_a_complete_delivery(fr: FinalResult) -> bool:
    """Does this record HOLD a finished delivery, whatever its status says?

    Only the record's own facts answer it. `required_ready` is the delivery's own statement that
    every required class is stored, `missing_outputs` is what it is still short of, and
    `delivered_types` is what it handed over. The artifact policy is asked again here instead of
    being taken on the flag's word, because the flag and the list are written by different steps:
    the one thing this must never do is let "ready" through on a record that is short a required
    class, because everything it unlocks is a claim that the user can download the mesh.

    Nothing the pipeline writes at terminal time can make this true. build_final_result stamps
    required_ready=False and delivered_types=[] on EVERY failure record it builds. It becomes
    true only where a delivery was made good afterwards against a run already written down as
    failed (application/redeliver.py), which is exactly where job 0ff6f9e5 stands: 283,410,955
    cells meshed in 5h07m, every gate passed, the handover refused by a 32-bit size column, and
    the same workspace delivered later without re-running anything. The run failed and the shelf
    is full. Both are true, and the message has to carry both.

    WHERE IT IS ASKED, and why in three places rather than one. The failure tail asks it to
    choose the branch. render_message asks it twice more, and both are there to make the universal
    above the branch ("a terminal record that holds a complete delivery never claims otherwise")
    something this file enforces rather than something it hopes for: the review-park
    short-circuit returns before the tail is ever reached, and the engine-ladder offer is appended
    after it returns, so each one could put the empty-shelf story back on screen on its own. A
    succeeded record says all of this in its own words already, and a cancelled one cannot reach
    this state - delivery is fenced off on a cancel - so that message is left as it reads today.
    """
    if not (fr.required_ready and fr.delivered_types) or fr.missing_outputs:
        return False
    return set(required_output_classes(fr.engine, fr.purpose)) <= set(fr.delivered_types)


def _flat_classification(cat: FailureCategory) -> str:
    """The category said as what it is, claiming nothing about the mesh.

    It must not read as a fact chip, and the reason is NOT its length: outcome.js attempts its
    "Label: value" rule on any line of at most 90 characters, and the longest of the thirteen
    is 89, so every one of them is inside that window. What keeps them out of the fact table is
    that none carries a colon. Do not put one in.
    """
    return ("The record does not say what failed beyond classifying it as "
            f'"{cat.value.replace("_", " ")}".')


def _failed_but_delivered(fr: FinalResult, cat: FailureCategory) -> str:
    """The closing message for a terminal record that FAILED and holds the delivery anyway.

    WHY THIS IS ITS OWN BRANCH. Every line of the failure tail below was written for a run with
    nothing on the shelf, and three of them assert that outright. Beside a full shelf each one
    reads as a lie, and the user can see that it is one: the panel this message is rendered into
    is offering the downloads and drawing the mesh while they read that there are none. On job
    0ff6f9e5 the next step was the expensive half - "run it again ... nothing needs to change"
    sends the user into a 283,410,955-cell rebuild, 5h07m on 64 cores, to arrive at the bytes
    already sitting beside the sentence. Returning early is also what keeps the common case
    still: a failure with nothing delivered never enters here, so not one word of it moves.

    WHAT DOES NOT MOVE HERE EITHER: the status, the category, the recorded cause. The run failed.
    This fixes what we say about the shelf, not what we decided about the run.

    It does not restate the FAILURE headline. "Mesh generation did not complete successfully." is
    untrue of a record holding a stored mesh bundle - there is no bundle without a mesh - and it
    is also the exact line the console keys its own headline off (ui/js/render/outcome.js), so
    leaving it out is what stops "No mesh this time." being printed over the drawn mesh. It is
    REPLACED and not merely dropped: DELIVERED_SENTINEL is the first line below, because a
    message carrying no sentinel at all gets no headline and no wrapper class from that parser.

    WHICH CATEGORIES REACH HERE. All thirteen, by design - the branch is chosen by the SHELF and
    never by the category, because the one thing worse than a category whose prose clashes with a
    stored mesh is a stored mesh told again as an empty one. What reaching here actually costs is
    set by application/redeliver.py, the only writer that turns `required_ready` on over a failed
    record, and its guard is: the job row is exactly JobStatus.failed, not purged, the terminal
    record names a non-empty engine, a workspace carrying the job id and an attempt_<n> is on
    disk, the required classes are not already ready, and deliver_succeeded_run satisfies that
    engine's deliverable contract from those bytes. Measured against that guard:
      - worker_lost and never_started are UNREACHABLE, and for a reason in the record rather than
        on disk: both come only from _reaped_result (worker_lost_result, never_started_result,
        refused_result), which never sets `engine`, so redeliver_job refuses them with
        NO_TERMINAL_RECORD before it looks at any workspace at all.
      - attempts_exhausted, gate_failed, review_rejected, delivery_failed, timed_out and
        internal_pipeline_failure carry a real engine and a real workspace, so they are
        REACHABLE. attempts_exhausted is the plainest of them: a run can use up its attempts
        after an earlier attempt already left a complete mesh in its attempt_<n> directory.
      - the rest (input_rejected, incompatible_requirements, authoring_failed,
        native_execution_failed, required_output_missing) never built a mesh, so no workspace of
        theirs satisfies the deliverable contract. That is a fact about how those runs end, not a
        guarantee: redeliver_job takes an explicit workspace= whose only path check is that the
        job id is a component of it. An unreachable case left to contradict itself is a trap for
        whoever makes it reachable, so not one of the thirteen is allowed to contradict the shelf.
    """
    from meshpipeline.contracts.failure_cause import ACCOUNTS_DENY_A_MESH, FailureCause
    # WHAT FAILED, in the record's own words wherever it has them - the recorded account is still
    # the truest thing said about this run. The one carve-out is the handover: its account ends
    # "so nothing was delivered" and its next step says a re-run only reaches the same store call
    # that refused it. Both were true when they were written and both are refuted by the shelf
    # this record now holds, so the handover is told again here, in the past tense it has earned.
    #
    # NO CATEGORY PROSE IS BORROWED, and that is what closes three self-contradictions at once.
    # The category table was written for a message with nothing to download, so beside a full
    # shelf its lines either deny the mesh ("A valid mesh could not be produced within the allowed
    # attempts.", "The geometry cannot be meshed as it is.") or carry a re-run instruction INSIDE
    # the sentence, where no later line can take it back: errors.py's class messages for
    # worker_lost and never_started both end 'please try again: say "run it again" in this chat',
    # one line above "Nothing needs to be run again to get this mesh". Picking the safe headlines
    # out of the thirteen would be a second table to keep in step with the first, and the first is
    # the one that moves. So where the record wrote down no account of its own, the category is
    # said as what it is - a classification, flatly, claiming nothing about the mesh.
    if fr.failure_cause == FailureCause.DELIVERY_FAILED.value:
        cause, recorded = ("Your mesh was built and every automatic check on it passed, and the "
                           "handover to the store failed afterwards. That is why the run is "
                           "recorded as failed."), True
    elif fr.failure_detail and fr.failure_cause not in {c.value for c in ACCOUNTS_DENY_A_MESH}:
        cause, recorded = fr.failure_detail, True
    elif fr.failure_detail:
        # THE RECORDED ACCOUNT CAN DENY THE SHELF TOO, and screening only the category table
        # left that open. NOT_BUILT opens "No mesh was built:" and GEOMETRY_REJECTED ends
        # "Fix the geometry and upload it again" - printed under a download button serving a
        # mesh, each is the same contradiction the category prose was dropped for, arriving by
        # the other door. Both are reachable: redeliver_job takes an explicit workspace= whose
        # only path check is that the job id is a component of it, so one attempt's complete
        # mesh can be delivered against a later attempt's record. Worse than the category case,
        # because outcome.js gives the delivered kind whole=true, so this paragraph is never
        # cut short - the user reads the denial in full, beside the download.
        #
        # The account is DROPPED, not paraphrased. Rewriting someone else's recorded words to
        # agree with the shelf would be inventing a cause; the classification claims nothing
        # about the mesh, and the cause itself is still in the record for anyone reading it.
        cause, recorded = _flat_classification(cat), False
    else:
        cause, recorded = _flat_classification(cat), False
    lines = [DELIVERED_SENTINEL,
             DELIVERED_DESPITE_FAILURE if recorded else DELIVERED_NO_RECORDED_CAUSE,
             cause]
    # THE NEXT STEP IS THE WHOLE POINT. Not "run it again, nothing needs to change": the mesh
    # that run would produce is the one being downloaded. What is left to offer is a DIFFERENT
    # mesh, and that one needs the user to say what to change. The recorded next step is dropped
    # rather than shown, because every one that can reach here is some wording of "run it again"
    # (contracts/failure_cause.describe), and the shelf is what makes that wording wrong.
    lines.append("Nothing needs to be run again to get this mesh: it is already built and "
                 "stored, and running the same request again would build the same mesh a "
                 "second time.")
    lines.append("If you want a different mesh, tell me what to change in this chat and I will "
                 "set up a new run.")
    # THE PARK SURVIVES THE SHELF. render_message's parked short-circuit is skipped on a full
    # shelf so that the stored mesh is not hidden again; the fact it was carrying is said here
    # instead, because a run waiting on the user's decision stays waiting whatever is stored, and
    # dropping the line would leave that decision parked with nothing on screen to prompt it.
    if fr.review_parked > 0:
        lines.append(_render_parked(fr.review_parked))
    # THE FACTS LAST, as the success half says them, and in its words where they are the same
    # thing (the console reads a short "Label: value" line as a fact chip either way).
    if cat is FailureCategory.attempts_exhausted and fr.attempts_max:
        lines.append(f"Attempts used: {fr.attempts}/{fr.attempts_max}.")
    lines.append("Required deliverable: ready to download")
    # THE REVIEW'S STANDING, said as a fact and never as a pass. On job 0ff6f9e5 the reviewer was
    # reached and could not finish, so that mesh carries no verdict in either direction: saying it
    # passed invents one, saying it failed invents the opposite, and saying nothing at all lets a
    # mesh nobody judged be downloaded as though somebody had.
    if fr.reviewer_verdict is ReviewVerdict.passed:
        lines.append("Review: passed")
    elif fr.reviewer_verdict is ReviewVerdict.failed:
        lines.append("Review: did not pass (see above)")
    elif fr.review_execution is ReviewExecution.failed_to_complete:
        lines.append("Review: did not finish, so this mesh has no verdict")
    else:
        lines.append("Review: not reached, so this mesh has no verdict")
    return "\n".join(lines)


def _render_outcome(fr: FinalResult) -> str:
    lines: list[str] = []
    if fr.status == TerminalStatus.succeeded:
        # a measured verdict with nothing missed says nothing here (the closing line names it),
        # and the reviewer's notes are told after the verdict, apart from it
        all_kinds = {(c or {}).get("kind") or "domain_extent" for c in fr.requirement_caveats}
        shown = [c for c in fr.requirement_caveats
                 if (c or {}).get("kind") != REVIEWER_NOTES
                 and not ((c or {}).get("kind") == MEASURED_VERDICT
                          and not _measured_rows(c, all_kinds))]
        if shown:
            # the caveats come FIRST - before any success language - so a skimmed message
            # still reads them. Caveats are typed by 'kind'; a record without one predates
            # the discriminator and is a domain-extent caveat (v5 back-compat).
            kinds = {(c or {}).get("kind") or "domain_extent" for c in shown}
            lines.append("Delivered with stated deviations from your request:"
                         if kinds == {"domain_extent"} else
                         "Passed, with notes - these measured figures are past a limit:"
                         if kinds == {MEASURED_VERDICT} else
                         "Delivered with a stated caveat:" if kinds == {REVIEW_INCONCLUSIVE} else
                         "Delivered with the reviewer's concerns:" if kinds == {REVIEW_CONCERNS}
                         else "Delivered with what checkMesh said about it:"
                         if kinds == {MESH_QUALITY_SHORT}
                         else "Delivered with a note on its narrowest gaps:"
                         if kinds and kinds <= {NARROW_PASSAGES, _RESOLUTION_SHORT}
                         else "Delivered with a note on its size:"
                         if kinds == {_OVER_CELL_LIMIT}
                         else "Delivered with a concern about its size:"
                         if kinds == {PHYSICAL_SCALE}
                         else "Delivered with stated deviations:")
            for c in shown:
                kind = (c or {}).get("kind") or "domain_extent"
                if kind == MEASURED_VERDICT:
                    lines.extend(f"  - {r.get('words') or r.get('label')}"
                                 for r in _measured_rows(c, all_kinds))
                elif kind == "domain_extent":
                    req, meas, ruler = c.get("requested"), c.get("measured"), c.get("ruler_m")
                    if all(isinstance(v, (int, float)) and not isinstance(v, bool)
                           for v in (req, meas, ruler)):
                        lines.append(
                            f"  - {c.get('direction')} margin: requested {req:g}, "
                            f"delivered {meas:g} reference-lengths "
                            f"(1 reference-length = {ruler:g} m)")
                    else:   # a malformed record must degrade to prose, never crash terminal
                        lines.append(f"  - {c.get('direction') or 'a domain'} margin fell "
                                     "short of the request (see the result record)")
                elif kind == "layer_coverage":
                    cov = c.get("coverage_pct")
                    cw, ct = c.get("cells_with"), c.get("cells_targeted")
                    counts = (f" ({cw} of {ct} targeted wall cells)"
                              if isinstance(cw, int) and isinstance(ct, int) else "")
                    lines.append(
                        f"  - near-wall prism layers were added on {cov:.1f}% of the "
                        f"targeted wall cells{counts}. Skin friction and y+ are unreliable "
                        "on the uncovered wall area, and integrated force coefficients "
                        "(drag, lift) will be biased by it.")
                    per = c.get("per_patch") or {}
                    if len(per) > 1:
                        for n, v in per.items():
                            lines.append(
                                f"    - patch {n}: reached {v.get('layers')} of "
                                f"{v.get('target')} target layers "
                                f"({v.get('coverage_pct')}% of target thickness)")
                    if c.get("finding"):
                        # the reviewer model's own words: its math markup made plain
                        lines.append("    Reviewer's finding: "
                                     + engineering_text.plain(str(c["finding"])))
                elif kind == REVIEW_INCONCLUSIVE:
                    lines.append(_review_caveat_line(c))
                elif kind == REVIEW_CONCERNS:
                    lines.extend(_concern_lines(c))
                elif kind == NARROW_PASSAGES:
                    lines.extend(_narrow_passage_lines(c))
                elif kind == PHYSICAL_SCALE:
                    lines.extend(_physical_scale_lines(c))
                elif kind == MESH_QUALITY_SHORT:
                    lines.extend(_mesh_quality_lines(c))
                elif kind in (_RESOLUTION_SHORT, _OVER_CELL_LIMIT):
                    # a sound mesh short of one of our own bars: the note says it all
                    from meshpipeline.engines.resolution_policy import note_lines
                    lines.extend(note_lines(c))
                else:
                    lines.append("  - a stated deviation of an unrecognized kind "
                                 "(see the result record)")
            # the narrow-gap note says everything it needs in its own lines; the closing speaks
            # for the rest
            # MESH_QUALITY_SHORT is excluded for the reason the others are - its own lines say
            # everything it needs - and for one more: every closing below says some form of "every
            # mesh-quality check passed", which is the sentence this caveat exists to contradict.
            core = kinds - {NARROW_PASSAGES, PHYSICAL_SCALE, _RESOLUTION_SHORT, _OVER_CELL_LIMIT,
                            MESH_QUALITY_SHORT}
            if MESH_QUALITY_SHORT in kinds:
                # AND NO CLOSING MAY SAY EVERY QUALITY CHECK PASSED WHILE THAT NOTE IS ABOVE IT.
                # Taking the kind out of `core` stops it REACHING a closing on its own and does
                # nothing when another caveat sits beside it - which is the ordinary case, since
                # the margin, review, limits and notes caveats are all authored at this same
                # assembly. MEASURED, 2026-12-16, on the plate's own quality block: with a domain
                # margin caveat the message closed "Every mesh-quality check passed; only the
                # margins above fell short of the request", and with a review-inconclusive one
                # "Every automatic check on the mesh passed - it is sound, its cells clear this
                # engine's quality bars" - both directly above checkMesh's five failed checks per
                # region. The caveats' own lines carry what each of them means, so what is left to
                # say is said without the claim this note exists to contradict.
                lines.append(MESH_QUALITY_CLOSING)
            elif MEASURED_VERDICT in core:
                lines.append(MEASURED_CONCERNS_CLOSING)
            elif core == {"domain_extent"}:
                lines.append("Every mesh-quality check passed; only the margins above fell "
                             "short of the request. Rebuild with relaxed constraints if "
                             "they matter for your analysis.")
            elif core == {REVIEW_INCONCLUSIVE}:
                # true by construction: the caveat is granted only on a mesh the executor
                # validated with no gate failed (review_inconclusive_caveat)
                lines.append(REVIEW_INCONCLUSIVE_CLOSING)
            elif REVIEW_CONCERNS in core and "layer_coverage" not in core:
                # true by construction, as above (review_concerns_caveat); the margins, if any,
                # are listed above it in their own words
                lines.append(REVIEW_CONCERNS_CLOSING)
            elif core:
                # NEVER claim every check passed when a layer caveat exists: the pipeline's
                # own quality review judged layer coverage short of its bar. 'Solver-ready'
                # is scoped to what was actually measured.
                lines.append("The mesh passes all structural quality gates, and the pressure "
                             "equation on it assembles and solves. That is the failure a bad mesh "
                             "causes and not a promise that a full case converges - no momentum "
                             "or energy equation has been run on it. The quality review judged "
                             "near-wall layer coverage short of its bar; treat near-wall "
                             "quantities accordingly.")
        lines.append("Mesh generation completed successfully.")
        if fr.engine:
            lines.append(f"Engine: {fr.engine}")
        _fid = _render_fidelity(fr)
        if _fid:
            lines.append(_fid)
        lines.append("Required deliverable: ready to download"
                     if fr.required_ready else
                     "Required deliverable: prepared")
        measured = next((c for c in fr.requirement_caveats
                         if (c or {}).get("kind") == MEASURED_VERDICT), None)
        notes = [i for c in fr.requirement_caveats if (c or {}).get("kind") == REVIEWER_NOTES
                 for i in (c.get("items") or []) if isinstance(i, Mapping)]
        if notes:
            lines.append(REVIEWER_NOTES_HEADING)
            lines.extend(f"  - {_note_text(i)}" for i in notes)
        if measured is not None:
            # the measured limits decided; the review, whatever it said, is the notes above
            lines.append("Verdict: " + ("passed, with notes" if measured.get("outcome")
                                        == "concerns" else "passed every measured limit")
                         + f" (rule {measured.get('rule')})")
        elif fr.reviewer_verdict is ReviewVerdict.passed:
            lines.append("Review: passed")
        elif fr.review_execution is ReviewExecution.failed_to_complete:
            lines.append("Review: did not finish (see above)")
        elif fr.reviewer_verdict is ReviewVerdict.failed:
            # delivered, never passed: the review's open points are listed above
            lines.append("Review: delivered with concerns (see above)")
        if fr.optional_warnings:
            lines.append("Note: an optional preview could not be prepared, but your mesh is ready.")
        return "\n".join(lines)

    if fr.status == TerminalStatus.cancelled:
        # THE OWNER STOPPED IT. No failure headline, no "try again" - they know why, and the
        # reason they gave (if any) sits on the job row, not in this record.
        lines.append(CANCELLED_MESSAGE)
        lines.append("No mesh was delivered. When you are ready, say \"run it again\" in this "
                     "chat, or tell me what to change first.")
        return "\n".join(lines)

    cat = FailureCategory(fr.failure_category) if fr.failure_category else \
        FailureCategory.internal_pipeline_failure
    headline, _may_have_mesh, retry_ok, user_change = _CATEGORY_META[cat]
    # A TERMINAL RECORD THAT HOLDS A COMPLETE DELIVERY NEVER CLAIMS OTHERWISE. Everything
    # below this line says, in one wording or another, that there is nothing to download and
    # that the way forward is another run. Both are false on a full shelf, and the user can
    # see that they are false - the downloads are on the same screen. Asked before the first
    # line is appended, so that a failure with nothing delivered, which is the common case,
    # reads exactly as it always has, word for word.
    # THIS SITE IS NOT ENOUGH ON ITS OWN, and the universal above is only true because of that.
    # render_message runs two things outside this function - the review-park short-circuit
    # BEFORE it and the engine-ladder offer AFTER it - and each could put the empty-shelf story
    # back on screen by itself, so each asks the same question there. Anything new that returns
    # a closing message without coming through here has to ask it too.
    if _holds_a_complete_delivery(fr):
        return _failed_but_delivered(fr, cat)
    lines.append("Mesh generation did not complete successfully.")
    if cat in _CATEGORY_CLASS:
        # ONE SENTENCE OWNS these: whose problem it is and the next step, in errors.py's words.
        # The headline is not repeated in front of it - the class message already opens with it.
        lines.append("No downloadable mesh deliverable is available.")
        # the class's sentence with the recorded reason folded in (built by errors.py at
        # terminal time), else the class's sentence alone
        lines.append(fr.failure_detail or user_message_for(_CATEGORY_CLASS[cat]))
        return "\n".join(lines)
    if fr.failure_detail:
        # WHAT ACTUALLY FAILED, in place of the category headline: "The boundary you approved
        # as 'car wall' came out as 'car_wall' ..." rather than "did not meet the required
        # quality checks" for a mesh whose quality nobody faulted. Then, when the retry policy
        # stopped early, that it did and why - and the cause's own next step. (Only a failed
        # GATE carries a cause; the class-owned categories above never reach here.)
        from meshpipeline.contracts.failure_cause import RETRY_SKIPPED_NOTE
        lines.append(fr.failure_detail)
        lines.append("No downloadable mesh deliverable is available.")
        if fr.retry_skipped:
            lines.append(RETRY_SKIPPED_NOTE)
        if fr.failure_next_step:
            lines.append(fr.failure_next_step)
        return "\n".join(lines)
    lines.append(headline)
    lines.append("No downloadable mesh deliverable is available.")
    if cat == FailureCategory.delivery_failed:
        lines[-1] = ("The mesh was built and reviewed, but the required output could not be stored, "
                     "so no download is available. This is our fault, not your geometry's.")
    if cat == FailureCategory.attempts_exhausted and fr.attempts_max:
        lines.append(f"Attempts used: {fr.attempts}/{fr.attempts_max}.")
    # WHAT THE USER CAN DO NEXT names something that exists: the same chat takes the next run
    # on this geometry, with the last requirements as the proposal (agents/intake/message.py).
    if user_change:
        lines.append("A change to the request is needed before this can be meshed. Tell me "
                     "what to change in this chat and I will set up a new run.")
    elif retry_ok:
        lines.append("You can run it again from this chat: say \"run it again\", or tell me "
                     "what to change first.")
    return "\n".join(lines)


def _reaped_result(category: FailureCategory, *, job_id: str, owner_id: str, attempts: int,
                   attempts_max: int, detail: str = "") -> FinalResult:
    """The durable record for a job the REAPER failed.

    The reaper has no graph state, no approved intent and no checkpoint - only the job row -
    so nothing here is derived and nothing is invented: the engine is unknown, no mesh was
    validated, the review was never reached. What the record exists for is the sentence: a
    socket that connects after the event log has expired, and the job's status read, both render
    it, so a reaped job never again reads as "Job already failed."."""
    return FinalResult(
        schema_version=FINAL_RESULT_SCHEMA_VERSION, job_id=str(job_id), owner_id=str(owner_id),
        status=TerminalStatus.failed, executor_success=False,
        reviewer_verdict=None, review_execution=ReviewExecution.not_reached,
        outcome_code=category.value, failure_category=category.value,
        attempts=max(0, int(attempts or 0)), attempts_max=max(0, int(attempts_max or 0)),
        required_ready=False, delivered_types=[], missing_outputs=[],
        # WHEN THE CLASS SENTENCE IS NOT TRUE OF THIS RUN. `_render_outcome` prefers this
        # over `user_message_for(class)`, and the worker-lost class sentence ends by asking
        # the user to say "run it again" - which is right for a job that lost ONE machine
        # and wrong for one the reaper has just declined to send to a third.
        failure_detail=str(detail or ""),
        finalized_at=datetime.now(UTC).isoformat())


def worker_lost_result(*, job_id: str, owner_id: str, attempts: int = 0,
                       attempts_max: int = 0, detail: str = "") -> FinalResult:
    """A job that was RUNNING when the reaper failed it: the worker holding it was lost (its
    lease lapsed, or it started long ago without ever holding one).

    `detail`: said INSTEAD of the class sentence. The caller passes one when the class
    sentence would not be true of this run - a job that lost a SECOND machine, which the
    reaper will not re-run (maintenance/cleanup.SECOND_LOSS_NOTE).
    """
    return _reaped_result(FailureCategory.worker_lost, job_id=job_id, owner_id=owner_id,
                          attempts=attempts, attempts_max=attempts_max, detail=detail)


def refused_result(category: FailureCategory, *, job_id: str, owner_id: str,
                   attempts: int = 0) -> FinalResult:
    """A job failed and dead-lettered before its run began (application/terminal_finalize.
    refuse_before_execution): nothing ran, so - as for a reaped job - nothing is derived, and the
    record exists for its sentence."""
    return _reaped_result(category, job_id=job_id, owner_id=owner_id, attempts=attempts,
                          attempts_max=0)


def never_started_result(*, job_id: str, owner_id: str, attempts: int = 0,
                         attempts_max: int = 0) -> FinalResult:
    """A job that was still PENDING or QUEUED when the reaper failed it: no worker ever picked it
    up. Its own record, because "the worker was lost" would describe a worker that never existed."""
    return _reaped_result(FailureCategory.never_started, job_id=job_id, owner_id=owner_id,
                          attempts=attempts, attempts_max=attempts_max)


# #
# TERMINAL STATUS DERIVATION - what status a finished run is entitled to.
# Extracted from application/pipeline_run._run_async. The rules are policy, not sequencing: each one
# exists because a specific way of over-claiming success was possible, and each is now stated once
# where the verdict is owned rather than inline in the orchestrator.
# ON CANCELLATION: `cancelled` is never derived here. `asyncio.CancelledError` is a BaseException,
# so it is not caught by the run's `except Exception` and propagates untouched - an interrupted run
# therefore never derives ANY status here, which is exactly why it cannot decay into a generic
# failure. The `cancelled` status is written by the owner's cancel authority alone
# (application/job_cancel.py). That property is asserted rather than assumed.
# #

@dataclass(frozen=True)
class RunOutcome:

    api_failure: str = ""
    reviewer_verdict: str = ""
    executor_success: bool = False
    retry_count: int = 0
    # Durable facts the layer-coverage caveat eligibility re-verifies at terminal time.
    # Defaults FAIL CLOSED: an absent strictness flag reads strict, absent findings/quality
    # make the predicate refuse - a state that never carried these fields cannot caveat.
    failed_gate: str = ""
    reviewer_rebuild_required: bool = False
    requirements_strict: bool = True
    engine: str = ""
    flow_topology: str = ""
    is_dispute: bool = False
    axis_findings: tuple = ()
    quality: Any = None
    #: reviews started again on the same validated mesh (pipeline/graph.node_review_retry)
    review_reruns: int = 0
    #: the workflow - it names the review axes the concerns are told in
    purpose: str = ""
    #: the delivered body's three sides in metres (the passage's, for an internal flow), read off
    #: the mesh manifest - what the size note judges (physical_scale_caveat). () when unknown.
    body_size_m: tuple = ()
    #: what the request calls the part (the task label and the request text), and the unit the
    #: file was read in - what the size note judges the size against, and the other reading it names
    words: str = ""
    unit: str = ""
    grounded: bool = False
    #: THE MEASURED VERDICT'S FACTS (measured_verdict): the delivered mesh's manifest, the
    #: executor's measured requirement near-misses, and whether the approved plan builds layers
    manifest: Any = None
    requirement_caveats: tuple = ()
    layers_planned: bool = False

    @classmethod
    def from_graph_state(cls, state: Mapping) -> RunOutcome:
        raw = state.get("api_failure", "") or ""
        if raw.startswith("<<API_FAILURE:") and raw.endswith(">>"):
            raw = raw[len("<<API_FAILURE:"):-2]
        manifest = state.get("mesh_manifest") or {}
        geometry = state.get("geometry") if isinstance(state.get("geometry"), Mapping) else {}
        interp = (geometry or {}).get("interpretation") if isinstance(geometry, Mapping) else None
        return cls(body_size_m=delivered_size_m(manifest, str(state.get("flow_topology", "") or "")),
                   words=" ".join(str(state.get(k, "") or "") for k in ("domain", "request_txt"))[:4000],
                   unit=str((interp or {}).get("unit") or "") if isinstance(interp, Mapping) else "",
                   grounded=_grounded(manifest, state.get("intake_patches")),
                   api_failure=raw,
                   reviewer_verdict=state.get("reviewer_verdict", "") or "",
                   executor_success=bool(state.get("executor_success", False)),
                   retry_count=int(state.get("retry_count", 0) or 0),
                   failed_gate=str(state.get("executor_failed_gate", "") or ""),
                   reviewer_rebuild_required=bool(
                       state.get("reviewer_rebuild_required", False)),
                   requirements_strict=bool(state.get("requirements_strict", True)),
                   engine=str(state.get("engine", "") or ""),
                   flow_topology=str(state.get("flow_topology", "") or ""),
                   is_dispute=bool(state.get("user_dispute") or {}),
                   review_reruns=int(state.get("review_rerun_count", 0) or 0),
                   purpose=str(state.get("purpose", "") or ""),
                   axis_findings=tuple(state.get("reviewer_axis_findings") or ()),
                   quality=dict((manifest.get("quality") or {})
                                if isinstance(manifest, Mapping) else {}),
                   manifest=dict(manifest) if isinstance(manifest, Mapping) else {},
                   requirement_caveats=tuple(c for c in (state.get("requirement_caveats") or ())
                                             if isinstance(c, Mapping)),
                   layers_planned=_layers_planned(state))


def _layers_planned(state: Mapping) -> bool:
    """Whether the approved plan builds prism layers (pipeline/engine_fallback.plan_requirements:
    declared and approved facts only, never a review)."""
    try:
        from meshpipeline.pipeline.engine_fallback import REQ_PRISM_LAYERS, plan_requirements
        return REQ_PRISM_LAYERS in plan_requirements(state)
    except Exception:  # noqa: BLE001 - an unreadable plan holds the mesh to no layer limit
        return False


def layer_coverage_caveat(outcome: RunOutcome) -> dict | None:
    """THE one predicate for caveated layer delivery - used by derive_terminal_status to
    grant `succeeded` and by terminal assembly to author the caveat, so the two can never
    disagree. Every conjunct re-verifies a DURABLE fact; any missing fact refuses
    (adversarially reviewed 2026-08-26 - see the review record for why each clause exists):
    the final attempt passed every machine gate and solvability; its OWN concluded review
    (all findings graded, attempt-stamped to this retry) failed prism_layer_coverage and
    nothing else; no rebuild order; non-strict request; snappy external only; not a dispute;
    AREAL coverage provenance at or above the policy floor; no effectively-bare wall patch;
    surface deviation measured and within the one-cell band. Exhaustion needs no counter:
    a fresh concluded FAIL only reaches terminal derivation after every retry (including
    the reviewer-feedback bonus) was consumed - FAIL-at-terminal IS the exhaustion proof."""
    from meshpipeline.settings import policy as polcfg
    floor = polcfg.LAYER_CAVEAT_FLOOR_PCT.get(outcome.flow_topology)
    if floor is None:
        return None
    if outcome.api_failure or not outcome.executor_success or outcome.failed_gate:
        return None
    if outcome.reviewer_verdict != "FAIL" or outcome.reviewer_rebuild_required:
        return None
    if outcome.requirements_strict or outcome.is_dispute:
        return None
    # Engine capability THROUGH the registry, never a name conditional: eligibility requires
    # the engine to DECLARE the areal layer-coverage criterion this predicate reads. Snappy
    # declares it; engines that do not measure it (cfmesh, vmtk's thickness-keyed row,
    # multiregion's unwired row) can never caveat here.
    from meshpipeline.engines.quality_criteria import criteria_for
    if not any(c.key == "layer_coverage_pct" for c in criteria_for(outcome.engine)):
        return None
    findings = [f for f in outcome.axis_findings if isinstance(f, Mapping)]
    if not findings or len(findings) != len(outcome.axis_findings):
        return None
    if any("passed" not in f for f in findings):
        return None
    try:
        if any(int(f.get("attempt", -1)) != outcome.retry_count for f in findings):
            return None                     # a retained earlier-attempt verdict never caveats
    except (TypeError, ValueError):
        return None
    failed = [f for f in findings if f.get("passed") is False]
    if len(failed) != 1 or failed[0].get("axis_key") != "prism_layer_coverage":
        return None
    q = outcome.quality if isinstance(outcome.quality, Mapping) else {}
    if q.get("layer_coverage_source") != "overall":
        return None                         # areal headline only; thickness fallback refuses
    cov = q.get("layer_coverage_pct")
    if isinstance(cov, bool) or not isinstance(cov, (int, float)) or cov < floor:
        return None
    per = q.get("per_patch_layers") or {}
    walls = {n: v for n, v in per.items()
             if isinstance(v, Mapping) and (v.get("target") or 0) > 0}
    if not walls:
        return None
    pmin = polcfg.LAYER_CAVEAT_PATCH_MIN_THICKNESS_PCT
    for v in walls.values():
        t = v.get("coverage_pct")
        if isinstance(t, bool) or not isinstance(t, (int, float)) or t < pmin:
            return None                     # one effectively-bare wall patch stays a failure
    sd = q.get("surface_deviation")
    p95 = sd.get("p95") if isinstance(sd, Mapping) else None
    if isinstance(p95, bool) or not isinstance(p95, (int, float)) or p95 > 1.0:
        return None
    return {
        "kind": "layer_coverage",
        "coverage_pct": float(cov),
        "cells_with": q.get("layer_cells_with"),
        "cells_targeted": q.get("layer_cells_targeted"),
        "per_patch": {n: {"layers": v.get("layers"), "target": v.get("target"),
                          "coverage_pct": v.get("coverage_pct")}
                      for n, v in walls.items()},
        "finding": str(failed[0].get("finding", ""))[:600],
    }


#: The caveat kind a delivery carries when its review did not finish.
REVIEW_INCONCLUSIVE = "review_inconclusive"

#: What a review-inconclusive delivery closes with - true by construction, because the caveat is
#: granted only on a mesh the executor validated with no gate failed.
REVIEW_INCONCLUSIVE_CLOSING = (
    "Every automatic check on the mesh passed - it is sound, its cells clear this engine's "
    "quality bars and every boundary you named is there with the right type - so it is "
    "delivered. Look it over yourself before you rely on it, or say \"run it again\" for a new "
    "run.")


def _review_caveat_line(c: Mapping) -> str:
    from meshpipeline.contracts.failure_cause import review_stopped_reason
    n = c.get("reruns")
    n = n if isinstance(n, int) and not isinstance(n, bool) else 0
    again = ({1: " (it was started again once)", 2: " (it was started again twice)"}.get(
        n, f" (it was started again {n} times)") if n > 0 else "")
    return (f"  - the final visual review did not finish{again}: "
            f"{review_stopped_reason(c.get('marker'))}. So no review verdict was reached on this "
            "mesh against your brief. That is on our side, not your geometry's.")


def review_inconclusive_caveat(outcome: RunOutcome) -> dict | None:
    """THE one predicate for delivering a mesh whose REVIEW did not finish - used by
    derive_terminal_status to grant `succeeded` and by terminal assembly to author the caveat, so
    the two can never disagree.

    A review is the soft assurance layer over hard checks that already passed. When it stops
    without a verdict (it stalled, ran out of time, its renderer or model provider dropped out)
    and the reruns (pipeline/graph.node_review_retry) could not get one either, the mesh is not
    at fault: job 53bbce4b's 2.49M-cell Windsor mesh passed every gate and a trial solve and was
    reported "something went wrong on our side". A good mesh is never an internal failure: it is
    delivered, and the delivery says plainly that no review concluded and why.

    Refused (the run stays a failure, told as review_incomplete) unless every fact holds: the
    non-verdict is the REVIEWER's own marker; the executor validated THIS mesh; no gate failed;
    and it is not a dispute - there the engineer's own flags need a judgement nobody made."""
    raw = str(outcome.api_failure or "").strip()
    if raw.startswith("<<API_FAILURE:") and raw.endswith(">>"):
        raw = raw[len("<<API_FAILURE:"):-2].strip()
    if not raw.startswith("reviewer_"):
        return None
    if not outcome.executor_success or outcome.failed_gate or outcome.is_dispute:
        return None
    return {"kind": REVIEW_INCONCLUSIVE, "marker": raw,
            "reruns": max(0, int(outcome.review_reruns or 0))}


#: The caveat kind a delivery carries when its review CONCLUDED with points left open - findings
#: that did not pass but do not make the mesh the wrong problem. The mesh is delivered with them
#: listed; it is never reported as having passed.
REVIEW_CONCERNS = "review_concerns"

#: What a delivered-with-concerns message closes with - true by construction: the caveat is granted
#: only on a mesh the executor validated with no gate failed.
REVIEW_CONCERNS_CLOSING = (
    "Every automatic check on the mesh passed - it is sound, its cells clear this engine's "
    "quality bars and every boundary you named is there with the right type - so it is "
    "delivered. The reviewer's points above are listed for you to weigh; look at those areas "
    "before you rely on the results, or tell me what to change for a new run.")


def _axis_concerns(engine: str, purpose: str) -> dict:
    """{axis name: the plain sentence that says what failing it means} for this engine+workflow."""
    try:
        from meshpipeline.engines.quality_criteria import compose_review_rubric
        return {ax.name: ax.concern for ax in compose_review_rubric(engine, purpose)
                if getattr(ax, "concern", "")}
    except Exception:  # noqa: BLE001 - a label never decides an outcome
        return {}


def _concluded_on_valid_mesh(outcome: RunOutcome) -> bool:
    return (not outcome.api_failure and outcome.executor_success and not outcome.failed_gate
            and outcome.reviewer_verdict in ("PASS", "FAIL"))


def limits_decide_for(outcome: RunOutcome) -> bool:
    """Whether the measured limits decide THIS run: everywhere once VERDICT_BY_LIMITS is on, and an
    FEA job always - its result screen is the measured check (engines/fea_results), and the job
    must tell the same story (22 Oct: nine valid FEA meshes said "Review: passed" while their
    screens said "with notes")."""
    if limits_decide():
        return True
    from meshpipeline.engines import fea_review
    return bool(fea_review.is_fea(outcome.purpose))


def limits_decide() -> bool:
    """Whether the measured limits decide the verdict (settings VERDICT_BY_LIMITS). Off = shadow:
    the review-led verdict decides and the limits verdict is only logged beside it."""
    from meshpipeline.settings import policy as polcfg
    return bool(polcfg.VERDICT_BY_LIMITS)


def review_blocking(outcome: RunOutcome) -> list[dict]:
    """The concluded review's WRONG-PROBLEM findings (agents/reviewer/review_policy) - the only
    review findings that fail a run. Empty on anything else, and always empty once the measured
    limits decide: a review can then never fail a job (docs/RULES.md VER-4)."""
    if limits_decide():
        return []
    if not _concluded_on_valid_mesh(outcome) or outcome.reviewer_verdict != "FAIL":
        return []
    if fea_measured_valid(outcome):
        # AN FEA MESH THE MEASUREMENTS CALL VALID: the review explains it and adds concerns, it
        # never fails the run - whatever a review recorded (agents/reviewer/review_policy judges
        # the same way; this holds for a record judged before that rule)
        return []
    from meshpipeline.agents.reviewer.review_policy import blocking_findings
    return blocking_findings(list(outcome.axis_findings))


def fea_measured_valid(outcome: RunOutcome) -> bool:
    """Whether the run is an FEA job (its saved purpose) whose delivered mesh the measured checks
    call valid (engines/fea_review.measured_valid)."""
    from meshpipeline.engines import fea_review
    if not fea_review.is_fea(outcome.purpose):
        return False
    manifest = outcome.manifest if isinstance(outcome.manifest, Mapping) else {}
    quality = manifest.get("quality") if isinstance(manifest.get("quality"), Mapping) else outcome.quality
    return fea_review.measured_valid(quality if isinstance(quality, Mapping) else None) is True


def review_concerns_caveat(outcome: RunOutcome) -> dict | None:
    """THE one predicate for delivering a mesh whose review concluded with points left open - used
    by derive_terminal_status to grant `succeeded` and by terminal assembly to author the caveat, so
    the two can never disagree.

    The review can never turn a valid mesh into a failed job unless the mesh is the wrong problem
    (review_blocking). Anything else it found - partial layers, coarser than ideal, a requirement
    it could not tie to the brief - is listed here, plainly, on the delivered mesh. Granted on a
    validated mesh with no gate failed, a concluded FAIL verdict and no wrong-problem finding.
    Never granted once the measured limits decide: the review's points are then notes
    (reviewer_notes_caveat), and the limits say whether there are concerns (measured_verdict)."""
    if limits_decide_for(outcome):
        return None
    if not _concluded_on_valid_mesh(outcome) or outcome.reviewer_verdict != "FAIL":
        return None
    if review_blocking(outcome):
        return None
    items = _review_points(outcome)
    if not items:
        return None
    return {"kind": REVIEW_CONCERNS, "items": items}


def _review_points(outcome: RunOutcome) -> list[dict]:
    """The concluded review's points that did not pass, in the words the customer reads."""
    labels = _axis_concerns(outcome.engine, outcome.purpose)
    items = []
    for f in outcome.axis_findings:
        if not isinstance(f, Mapping) or f.get("passed") is not False:
            continue
        key = str(f.get("axis_key") or "")
        items.append({
            "axis_key": key,
            "label": labels.get(key) or "The reviewer raised a point it could not name here",
            "finding": engineering_text.plain(str(f.get("finding") or ""))[:900],
            "severity": "material" if f.get("severity") == "material" else "minor",
            "requirement": str(f.get("brief_requirement") or "")[:300],
            # the review asked for a rebuild and the rebuilds could not satisfy it
            "asked_for_rebuild": f.get("improve") is True,
        })
    return items


# #
# THE VERDICT BY MEASURED LIMITS (docs/RULES.md VER-1..4)
# #

#: The caveat kind that carries the measured verdict on a delivery the limits decided: the outcome,
#: the VER rule, and each production limit missed as measured vs limit. Present on every such
#: delivery, a clean pass included, so a persisted record says which authority decided it.
MEASURED_VERDICT = "measured_verdict"

#: The caveat kind that carries the AI reviewer's notes once the limits decide. Shown to the
#: customer, labelled as notes; they never decide anything.
REVIEWER_NOTES = "reviewer_notes"

#: The label every reviewer note is shown under.
REVIEWER_NOTE_LABEL = "Reviewer note"


def _limits_apply(outcome: RunOutcome) -> bool:
    """The limits verdict judges a mesh the executor validated with no gate failed, whose review
    concluded or stopped on its own (a run that failed on our side stays a system failure)."""
    if not outcome.executor_success or outcome.failed_gate:
        return False
    return not outcome.api_failure or review_inconclusive_caveat(outcome) is not None


def _near_misses(caveats) -> int:
    """The stated requirements a delivered mesh near-missed. A sound mesh's own notes
    (engines/resolution_policy: fewer cells across the narrowest gap than the floor, more cells
    than one job is sized for) are not requirement near-misses: the narrowest gap is its own
    production limit (passage_cells_across), and a mesh's size is not a fault."""
    from meshpipeline.engines.resolution_policy import NOTE_KINDS
    return sum(1 for c in caveats or () if (c or {}).get("kind") not in NOTE_KINDS)


def measured_verdict(outcome: RunOutcome) -> dict | None:
    """THE VERDICT FROM MEASURED NUMBERS ALONE: {outcome, rule, inputs, missed}. The inputs are
    every limit with its measured number (engines/verdict_limits), and the outcome and rule follow
    from them by contracts/decision_record.verdict, so the record replays. Nothing the review said
    is an input. None when it cannot be worked out (logged; it never breaks a terminal record)."""
    try:
        from meshpipeline.contracts import decision_record as dr
        from meshpipeline.engines import verdict_limits as vl
        from meshpipeline.engines.purposes import topology_of
        topology = outcome.flow_topology or topology_of(outcome.purpose)
        inputs = vl.inputs_for(
            engine=outcome.engine, topology=topology, manifest=outcome.manifest or {},
            valid=bool(outcome.executor_success and not outcome.failed_gate),
            failed_gate=outcome.failed_gate, layers_planned=outcome.layers_planned,
            requirement_near_misses=_near_misses(outcome.requirement_caveats),
            size_concerns=1 if physical_scale_caveat(outcome) is not None else 0,
            notes=_review_points(outcome))
        result, rule = dr.verdict(inputs)
        missed = [{**r, "words": vl.words(r)} for r in dr.missed_limits(inputs)]
        return {"outcome": result, "rule": rule, "inputs": inputs, "missed": missed,
                "rules_version": dr.RULES_VERSION}
    except Exception:  # noqa: BLE001 - a verdict that cannot be worked out is logged, not raised
        logging.getLogger(__name__).exception("measured verdict could not be worked out")
        return None


#: The gate name a run refused by its measured limits is recorded under (not a storage failure).
MEASURED_LIMITS_GATE = "measured_limits"


def limits_failure_checks(v: Mapping | None) -> list[dict]:
    """The rows a failing measured verdict failed, as the failure account's `checks` (label, measured,
    op, threshold) - what the user reads instead of "could not be stored for download"."""
    if not v:
        return []
    from meshpipeline.contracts import decision_record as dr
    inputs = v.get("inputs") or {}
    rows = dr.failed_gating(inputs) or dr.missed_limits(inputs)
    return [{"key": r.get("key"), "label": r.get("label"), "measured": r.get("measured"),
             "op": r.get("op"), "threshold": r.get("limit")} for r in rows]


def measured_verdict_caveat(outcome: RunOutcome) -> dict | None:
    """The measured verdict as a delivery caveat, when the limits decide and judge this mesh."""
    if not limits_decide_for(outcome) or not _limits_apply(outcome):
        return None
    v = measured_verdict(outcome)
    if v is None or v["outcome"] not in ("pass", "concerns"):
        return None
    return {"kind": MEASURED_VERDICT, "outcome": v["outcome"], "rule": v["rule"],
            "rules_version": v["rules_version"],
            "missed": [{k: r.get(k) for k in ("key", "label", "measured", "op", "limit", "words")}
                       for r in v["missed"]]}


def reviewer_notes_caveat(outcome: RunOutcome) -> dict | None:
    """The concluded review's points as notes, when the limits decide. Shown, labelled, decide
    nothing - whatever verdict the review reached, a wrong-problem claim included."""
    if not limits_decide_for(outcome) or not _concluded_on_valid_mesh(outcome):
        return None
    items = _review_points(outcome)
    if not items:
        return None
    return {"kind": REVIEWER_NOTES, "items": items}


def old_review_outcome(decision_succeeded: bool, outcome: RunOutcome) -> str:
    """What the review-led verdict comes to on this run's final state, in the measured verdict's
    words - the shadow log's other side: pass, concerns, wrong_problem or fail. Read from the
    facts, not from the status, so it means the same whichever verdict decided the run."""
    if not outcome.executor_success or outcome.failed_gate:
        return "fail"
    if outcome.api_failure:
        return "concerns" if review_inconclusive_caveat(outcome) is not None else "fail"
    if outcome.reviewer_verdict == "FAIL":
        return "wrong_problem" if _blocking_any(outcome) else "concerns"
    if outcome.reviewer_verdict == "PASS":
        return "pass"
    return "pass" if decision_succeeded else "fail"


def _blocking_any(outcome: RunOutcome) -> bool:
    from meshpipeline.agents.reviewer.review_policy import blocking_findings
    return bool(blocking_findings(list(outcome.axis_findings)))


def record_verdict(job_id: str, outcome: RunOutcome, *, succeeded: bool, jlog) -> dict:
    """THE SHADOW LOG, and the verdict's line in the run's why record. Works out the measured
    verdict for every finished run, logs it beside the review-led one (one line, `verdict shadow:`,
    greppable) and cites it (docs/RULES.md VER-1..4) so the why record names it and replays it.
    Returns the comparison; never raises."""
    try:
        decides = limits_decide_for(outcome) and _limits_apply(outcome)
        old = old_review_outcome(succeeded, outcome)
        v, cmp = verdict_record(outcome, decided=old)
        if v is None:
            return cmp
        from meshpipeline.contracts import decision_record as dr
        missed = "; ".join(str(r.get("words") or "") for r in v["missed"]) or "none"
        jlog.info("verdict shadow: job_id=%s engine=%s limits=%s (%s) review_led=%s agree=%s "
                  "decides=%s missed=[%s]", job_id, outcome.engine, v["outcome"], v["rule"], old,
                  cmp["agree"], "limits" if decides else "review", missed)
        dr.cite(job_id, stage=dr.STAGE_VERDICT, decided="outcome", value=v["outcome"],
                rule=v["rule"], inputs={**v["inputs"], "decides": decides},
                alternatives=[old],
                words=(f"measured limits give {v['outcome']} ({len(v['missed'])} missed: {missed})"
                       + ("; they decided the run." if decides else
                          f"; shadow only - the review-led verdict gave {old}.")))
        return cmp
    except Exception:  # noqa: BLE001 - a record never touches a verdict
        logging.getLogger(__name__).warning("verdict shadow record failed", exc_info=True)
        return {}


def verdict_record(outcome: RunOutcome, *, decided: str) -> tuple[dict | None, dict]:
    """(the measured verdict, the shadow comparison): the limits verdict beside what decided this
    run. `decided` is the outcome the run was given (pass, concerns, wrong_problem, fail)."""
    v = measured_verdict(outcome)
    new = v["outcome"] if v else ""
    return v, {"decides": limits_decide_for(outcome), "limits": new, "rule": v["rule"] if v else "",
               # two ways of not delivering agree: a gate refused the mesh either way
               "review_led": decided, "agree": bool(v) and (
                   new == decided or {new, decided} <= {"fail", "wrong_problem"}),
               "missed": [r.get("words") for r in (v or {}).get("missed") or []]}


#: The caveat kind a delivery carries when the resolution floor set narrow SIDE passages aside:
#: gaps the flow can go round (engines/passage_flow) that have fewer cells across them than the
#: floor. Job 02ed0d14's tube bank: its 20 mm gaps between tubes held 8 to 10 cells across, and a
#: sound mesh was refused twice although the flow goes round the bundle (on the same part's other
#: meshes the rest of the passage held 19 to 25 or more). Now such a mesh is delivered, and the
#: delivery says which gaps fell short and by how much.
NARROW_PASSAGES = "narrow_passages"


def narrow_passage_caveat(outcome: RunOutcome) -> dict | None:
    """THE one predicate for the narrow-gap note, read at terminal assembly from the delivered
    mesh's own quality record through the same verdict the gate gave
    (passage_flow.judge_resolution), so the note and the gate can never disagree. None unless the
    executor validated the mesh with no gate failed and the floor passed by setting side passages
    aside."""
    if not outcome.executor_success or outcome.failed_gate:
        return None
    q = outcome.quality if isinstance(outcome.quality, Mapping) else {}
    from meshpipeline.engines.passage_flow import judge_resolution
    v = judge_resolution(dict(q))
    if not (v.ok and v.scope == "main" and v.side):
        return None
    raw = v.side.get("cells_across")
    cells: Mapping = raw if isinstance(raw, Mapping) else {}
    return {"kind": NARROW_PASSAGES, "floor": v.floor,
            "cells_across": cells.get("p05"), "cells_across_min": cells.get("min"),
            "width_m": v.side.get("width_m"),
            "narrowest_width_m": v.side.get("narrowest_width_m"),
            "share": v.side.get("under_floor_share"),
            "main_cells_across": v.cells_across, "main_way_width_m": v.main_way_width_m}


#: The notes a SOUND mesh short of one of our own bars is delivered with (engines/resolution_policy:
#: LAD-cfd-3 the narrowest gap under the floor, LAD-cfd-4 more cells than one job is sized for).
_RESOLUTION_SHORT = "resolution_short"
_OVER_CELL_LIMIT = "over_cell_limit"


#: The caveat kind a delivery carries when checkMesh - OpenFOAM's own mesh check, the one the
#: customer would run themselves - failed checks of its own on the delivered mesh.
#:
#: MEASURED, job 79e1a3e4 (2026-12-16), the real Corintis cold plate at 279,286,964 cells: its own
#: manifest carries `checkmesh_verdict: "failed"`, `mesh_ok: false` and ten named failed checks -
#: 1,339,131 concave cells, 71,529 of small determinant and 82,041 faces of small interpolation
#: weight in the coolant; 401 concave and 16,464 of small determinant in the metal - and BOTH
#: checkMesh logs end "Failed 5 mesh checks." Nothing a customer reads said so. No gate and no
#: declared criterion reads `checkmesh_verdict`, `mesh_ok` or a concave count; `quality_floor`'s
#: only hard bar is FATAL_TOPOLOGY and `fatal` is `[]` in both regions, so the stored
#: `requirement_caveats` was `[]`, `optional_warnings` was `[]`, and the prose said nothing about
#: mesh quality at all. [[project-corintis-delivered-20261204]]
#:
#: IT IS A CAVEAT AND NOT A BAR, deliberately. Nobody has measured a mesh-quality production limit
#: for a conjugate mesh, and a threshold invented to fit this part would refuse meshes we have
#: already delivered - so this reports the verdict and refuses nothing. Like the narrow-gap and
#: size notes it is authored at TERMINAL ASSEMBLY and never enters the graph state, so it can
#: never start a retry and never counts as a requirement near-miss (`_near_misses` reads the
#: graph's own caveats): the measured-limits verdict is untouched by it.
MESH_QUALITY_SHORT = "mesh_quality_short"


def mesh_quality_caveat(outcome: RunOutcome) -> dict | None:
    """THE one predicate for the checkMesh note, read at terminal assembly from the delivered
    mesh's own quality record through the same reader the gate's tick uses
    (engines/checkmesh_record), so the page and the record cannot disagree about one mesh.

    None unless the executor validated the mesh with no gate failed AND checkMesh published a
    `failed` verdict on it. A mesh with no verdict published is NOT caveated here: that is a
    different defect (nothing judged it) and `quality_floor`'s own statement says it.
    """
    if not outcome.executor_success or outcome.failed_gate:
        return None
    from meshpipeline.engines.checkmesh_record import REGION_WORDS, shortfall
    q = outcome.quality if isinstance(outcome.quality, Mapping) else {}
    record = shortfall(dict(q), words=REGION_WORDS)
    if record is None:
        return None
    return {"kind": MESH_QUALITY_SHORT, **record}


#: How many of one region's failed checks are named in the prose before it stops naming them. Five
#: is what the plate actually printed per region, so nothing is elided on the case this was built
#: for; the cap is here so a pathological log cannot turn the delivery message into a mesh report.
_MESH_QUALITY_NAMES_SHOWN = 8


def _mesh_quality_lines(c: Mapping) -> list[str]:
    """What checkMesh said, region by region, in its own words - and what that does and does not
    mean for the mesh.

    CHECKMESH'S WORDING IS QUOTED, never paraphrased: these are classes of cell shape this
    pipeline does not measure itself, and a second description of them here would be a claim
    nobody took a reading for.
    """
    from meshpipeline.engines.checkmesh_record import said
    rows = [r for r in (c.get("regions") or ()) if isinstance(r, Mapping)]
    head = said(c)
    lines = ["  - checkMesh, OpenFOAM's own mesh check, failed "
             + (head if head else "checks of its own on this mesh") + "."]
    for r in rows:
        names = [str(n) for n in (r.get("names") or ())]
        for n in names[:_MESH_QUALITY_NAMES_SHOWN]:
            lines.append(f"    {r.get('words') or r.get('region')}: {n}")
        if len(names) > _MESH_QUALITY_NAMES_SHOWN:
            lines.append(f"    {r.get('words') or r.get('region')}: "
                         f"and {len(names) - _MESH_QUALITY_NAMES_SHOWN} more")
    lines.append(MESH_QUALITY_MEANS)
    return lines


#: WHAT THE FAILED CHECKS DO AND DO NOT MEAN, in the one place the delivery says it.
#:
#: THE FIRST CLAUSE IS TRUE BY CONSTRUCTION: this caveat is authored only on a mesh the executor
#: validated with no gate failed, and `quality_floor` refuses a mesh whose `fatal` list is
#: non-empty OR absent (engines/quality_criteria.gate_declared_criteria over FATAL_TOPOLOGY), so a
#: delivered mesh has had checkMesh's fatal classes read and found empty.
#:
#: AND THE LAST CLAUSE DOES NOT OVERCLAIM IN THE OTHER DIRECTION. Nothing here bounds the error -
#: there is no measured production limit for these counts on this engine - so what it says is that
#: nothing bounds it, and not how large it is.
MESH_QUALITY_MEANS = (
    "    None of these is one of checkMesh's fatal classes, and that is checked: no cell is open, "
    "inverted or of negative volume, every gate this engine declares passed, and the mesh is a "
    "sound geometric deliverable. What the checks above describe is cell SHAPE where a wall falls "
    "across the cell lattice. Bulk conduction through the metal is solved on cell volumes and is "
    "not affected in the same way; what IS affected is anything read off those cells at the wall - "
    "a wall heat flux, a near-wall temperature gradient, a near-wall velocity - and nothing "
    "measured here bounds that error. Weigh it before you rely on those quantities, or tell me "
    "what to change for a new run.")


#: THE CLOSING FOR A DELIVERY CARRYING THE CHECKMESH NOTE, whatever else it carries. Every other
#: closing opens by affirming the mesh's quality ("Every automatic check on the mesh passed - it is
#: sound, its cells clear this engine's quality bars", "Every mesh-quality check passed"), which is
#: false beside a note naming five failed checks per region.
#:
#: BOTH CLAUSES ARE TRUE BY CONSTRUCTION. `mesh_quality_caveat` is authored only on a run the
#: executor validated with no gate failed, and this block renders only for a delivered mesh. The
#: second clause is the measured finding behind the note: no gate and no declared criterion of any
#: engine reads `checkmesh_verdict`, `mesh_ok` or a concave count.
MESH_QUALITY_CLOSING = (
    "Every gate this engine requires passed and the mesh is delivered; what checkMesh said above "
    "is not something any of those gates reads. Weigh the points above before you rely on the "
    "results, or tell me what to change for a new run.")


#: The caveat kind a delivery carries when the mesh is not a believable size for what it is: the
#: DrivAer car meshed 4.7 mm long and the BlendedNet aircraft 1 mm long, both from triangle files
#: that state no unit, were counted as clean passes. The mesh is sound, so it is delivered - and
#: the delivery says plainly that its size is wrong for what it is, and that the unit is the
#: likely cause.
PHYSICAL_SCALE = "physical_scale"


def delivered_size_m(manifest: object, flow_topology: str = "") -> tuple:
    """The delivered body's three sides in metres, off the mesh manifest: the body's own box (the
    wall the user named), else - for an internal flow, whose mesh IS the passage - the mesh's
    bounds. () when the manifest says neither (an external mesh's bounds are its far field)."""
    if not isinstance(manifest, Mapping):
        return ()
    geo = manifest.get("geometry")
    if not isinstance(geo, Mapping):
        return ()
    if str(manifest.get("mesh_units") or "m") != "m":
        return ()
    try:
        box = geo.get("body_box")
        if isinstance(box, Mapping):
            return tuple(float(box[f"{a}max"]) - float(box[f"{a}min"]) for a in "xyz")
        if flow_topology == "internal":
            return tuple(float(geo[f"box_{a}max"]) - float(geo[f"box_{a}min"]) for a in "xyz")
    except (KeyError, TypeError, ValueError):
        return ()
    return ()


def _grounded(manifest: object, intake_patches: object) -> bool:
    """Whether the body stands on a ground the run modelled: a patch the intake named for it."""
    rows = intake_patches if isinstance(intake_patches, (list, tuple)) else []
    names = [str(p.get("name") or "") for p in rows if isinstance(p, Mapping)]
    if isinstance(manifest, Mapping) and isinstance(manifest.get("patch_types"), Mapping):
        names += [str(n) for n in manifest["patch_types"]]
    return any(n.lower() in ("ground", "floor", "road") for n in names)


def physical_scale_caveat(outcome: RunOutcome) -> dict | None:
    """THE one predicate for the size note, read at terminal assembly from the delivered mesh's own
    box (delivered_size_m): None unless the executor validated the mesh with no gate failed and
    the mesh is far outside the believable size of what it is - by the request's words for it
    (a car, an aircraft, an artery), else by its shape and flow (contracts/unit_plausibility).
    Like the narrow-gap note it never enters the graph state, so it can never start a retry: a
    rebuild cannot fix a unit."""
    if not outcome.executor_success or outcome.failed_gate:
        return None
    sides = [abs(float(v)) for v in (outcome.body_size_m or ()) if isinstance(v, (int, float))]
    if len(sides) != 3 or max(sides) <= 0:
        return None
    from meshpipeline.contracts.geometry_units import LengthUnit
    from meshpipeline.contracts.unit_plausibility import expected_from_words, scale_concern, shape_kind

    kind = (expected_from_words(outcome.words)
            or shape_kind(outcome.flow_topology, sides, grounded=outcome.grounded))
    try:
        unit = LengthUnit(outcome.unit) if outcome.unit else None
    except ValueError:
        unit = None
    concern = scale_concern(max(sides), kind=kind, unit_in_effect=unit)
    if concern is None:
        return None
    return {"kind": PHYSICAL_SCALE, **concern.as_dict(), "unit": unit.value if unit else None}


def _physical_scale_lines(c: Mapping) -> list[str]:
    words = str(c.get("words") or "").strip()
    if not words:
        return ["  - The mesh is not a believable size for what it is. Check the unit of the file."]
    return [f"  - {words}",
            "    Every check on the mesh itself passed, but a mesh at the wrong scale gives wrong "
            "results. If the unit is wrong, say which one the file is in and run it again."]


def _mm_text(metres: object) -> str | None:
    if not isinstance(metres, (int, float)) or isinstance(metres, bool) or metres <= 0:
        return None
    mm = float(metres) * 1000.0
    return f"{mm:.0f} mm" if mm >= 10 else f"{mm:.2g} mm"


def _narrow_passage_lines(c: Mapping) -> list[str]:
    """The narrow-gap note in plain words: how wide the gaps are, how much of the wall they line,
    how many cells cross them against the floor, and the way round them that holds it."""
    def n(v: object) -> float | None:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    width, share, x = _mm_text(c.get("width_m")), n(c.get("share")), n(c.get("cells_across"))
    floor = n(c.get("floor")) or 12.0
    main_w, main_x = _mm_text(c.get("main_way_width_m")), n(c.get("main_cells_across"))
    first = "  - The narrowest gaps" + (f" are about {width} across" if width else "")
    if share is not None:
        first += (" and" if width else "") + f" cover about {max(share * 100, 0.1):.2g}% of the wall"
    lines = [first + "."]
    lines.append("    They have about "
                 + (f"{x:.1f}" if x is not None else "too few")
                 + f" cells across them. Our floor is {floor:g}, and 20 to 40 is common practice.")
    way = "    The flow can go round these gaps"
    if main_w:
        way += f": its main way through is at least {main_w} across"
        if main_x is not None:
            way += f", with about {main_x:.1f} or more cells across it"
    lines.append(way + ". So the mesh is delivered.")
    lines.append("    If the flow in these gaps matters to you, ask for a finer mesh.")
    return lines


#: the measured rows another caveat already tells in its own, fuller words
_TOLD_ELSEWHERE = {"requirement_near_misses": "domain_extent", "size_concerns": PHYSICAL_SCALE,
                   "passage_cells_across": NARROW_PASSAGES}
#: ...and the measured rows a sound mesh's own note tells (engines/resolution_policy)
_TOLD_BY_NOTE = {"passage_cells_across": "resolution_short"}

#: What a delivery the measured limits judged short of production quality closes with.
MEASURED_CONCERNS_CLOSING = (
    "Every automatic check on the mesh passed - it is sound, its cells clear this engine's "
    "quality bars and every boundary you named is there with the right type - so it is "
    "delivered. The limits above are where it falls short of production quality; weigh them "
    "before you rely on the results, or tell me what to change for a new run.")

#: The heading the AI reviewer's notes are shown under: notes, never a verdict.
REVIEWER_NOTES_HEADING = ("Reviewer notes (an AI reviewer looked at the mesh; its notes are for "
                          "you to weigh and do not decide the result):")


def _measured_rows(c: Mapping, kinds: set) -> list[Mapping]:
    return [r for r in (c.get("missed") or []) if isinstance(r, Mapping)
            and _TOLD_ELSEWHERE.get(str(r.get("key") or "")) not in kinds
            and _TOLD_BY_NOTE.get(str(r.get("key") or "")) not in kinds]


def _concern_lines(c: Mapping) -> list[str]:
    lines: list[str] = []
    items = [i for i in (c.get("items") or []) if isinstance(i, Mapping)]
    # the points the user should weigh first come first, and say so
    for item in sorted(items, key=lambda i: i.get("severity") != "material"):
        mark = "IMPORTANT - " if item.get("severity") == "material" else ""
        lines.append(f"  - {mark}{item.get('label')}")
        if item.get("finding"):
            lines.append(f"    Reviewer: {item.get('finding')}")
        if item.get("asked_for_rebuild"):
            lines.append("    (the review asked for a rebuild for this; the rebuild could not "
                         "satisfy it)")
    return lines


@dataclass(frozen=True)
class StatusDecision:

    status: Any                     #: JobStatus - imported lazily to keep this module import-light
    failed_reason: Any | None       #: FailedReason, or None on success
    #: the gating rows the measured limits failed on a mesh every gate passed (VER-1): told to the
    #: user as the check that failed, with its measured value and limit - never as a storage failure
    limits_failed: tuple = ()
    #: this decision is a DOWNGRADE from `succeeded` by a failed handover (apply_delivery): the
    #: mesh was built, every gate passed, and the store refused it. Carried to terminal assembly
    #: because nothing it can read reconstructs it - the failure categories are otherwise derived
    #: from graph facts, and the graph knows nothing about delivery.
    delivery_failed: bool = False

    @property
    def succeeded(self) -> bool:
        return self.failed_reason is None and getattr(self.status, "value", "") == "succeeded"


def derive_terminal_status(outcome: RunOutcome, *, job_id: str, jlog) -> StatusDecision:
    from meshpipeline.persistence.models import FailedReason, JobStatus

    if limits_decide_for(outcome) and _limits_apply(outcome):
        # THE MEASURED LIMITS DECIDE (docs/RULES.md VER-1..4). Every gate passed on this mesh; the
        # limits say pass or delivered with concerns, and the review's points are notes. A review
        # verdict, a wrong-problem claim or a review that did not finish changes nothing here.
        v = measured_verdict(outcome)
        if v is not None and v["outcome"] in ("pass", "concerns"):
            jlog.info("terminal status: %s by the measured limits (%s, %d missed) - the review "
                      "(%s) only adds notes (job_id=%s)", v["outcome"], v["rule"],
                      len(v["missed"]), outcome.reviewer_verdict or "none", job_id)
            return StatusDecision(JobStatus.succeeded, None)
        if v is not None:
            # the mesh's own numbers fail a gating row the executor passed: an invalid mesh is
            # never delivered, whoever's reading is wrong
            jlog.error("terminal status: the measured limits fail a mesh the gates passed (%s) - "
                       "not delivered (job_id=%s)", v["rule"], job_id)
            return StatusDecision(JobStatus.failed, FailedReason.mesh_generation,
                                  limits_failed=tuple(limits_failure_checks(v)))

    if outcome.api_failure and review_inconclusive_caveat(outcome) is not None:
        # DELIVERED, REVIEW INCONCLUSIVE: the mesh passed every hard check and only the review
        # could not conclude (see the predicate). Still counted, so operators see how often.
        jlog.warning("terminal status: delivered with the review inconclusive (%s) - the mesh "
                     "passed every gate (job_id=%s)", outcome.api_failure, job_id)
        try:
            from meshpipeline.metrics import inc as _minc
            _minc("review_inconclusive_delivery", "pipeline")
        except Exception:                      # noqa: BLE001 - metrics never change a verdict
            pass
        return StatusDecision(JobStatus.succeeded, None)

    if outcome.api_failure:
        # SYSTEM failure (a dependency could not do its job). Classify it for the precise DB reason
        # plus a dead-letter record, so it is inspectable rather than a bare 'failed'.
        from meshpipeline.errors import (
            classify_api_failure,
            failed_reason_for,
            record_dead_letter,
        )
        fc = classify_api_failure(outcome.api_failure)
        try:
            reason = FailedReason(failed_reason_for(fc))
        except ValueError:
            reason = FailedReason.api_failure
        dep = outcome.api_failure.split(":")[0] if ":" in outcome.api_failure else outcome.api_failure
        record_dead_letter(job_id, fc, dep, outcome.api_failure,
                           extra={"verdict": outcome.reviewer_verdict,
                                  "retry_count": outcome.retry_count})
        try:
            from meshpipeline.metrics import failure as _mfail
            _mfail(fc.value, dep)
        except Exception:                          # noqa: BLE001 - metrics never change a verdict
            pass
        return StatusDecision(JobStatus.failed, reason)

    if outcome.reviewer_verdict == "PASS" and outcome.executor_success:
        # Success requires BOTH a reviewer PASS *and* the executor having actually validated THIS
        # mesh (contract + manifest + gates). A PASS alone is not enough - without the
        # executor_success guard a mesh that failed every gate but reached the reviewer (a degraded
        # text-only review) could ship. This is the last line of defence: never deliver an
        # un-validated mesh.
        return StatusDecision(JobStatus.succeeded, None)

    if review_concerns_caveat(outcome) is not None:
        # DELIVERED WITH CONCERNS. The gates own validity, and every one of them passed; the review
        # concluded with points left open, none of which makes the mesh the wrong problem. A review
        # never turns that into a failed job - the mesh is delivered with the points listed
        # (terminal assembly authors the caveat from this same predicate), and never reported as
        # having passed. This replaces the layer-only waiver: no criterion is a special case.
        jlog.info("terminal status: delivered with the review's concerns listed - every gate "
                  "passed and no finding makes it the wrong problem (job_id=%s)", job_id)
        try:
            from meshpipeline.metrics import inc as _minc
            _minc("review_concerns_delivery", "pipeline")
        except Exception:                      # noqa: BLE001 - metrics never change a verdict
            pass
        return StatusDecision(JobStatus.succeeded, None)

    # Left: no validated mesh at all, a failed gate, or a concluded review that found the mesh is
    # the WRONG PROBLEM (review_blocking) - the only way a review fails a run.
    return StatusDecision(
        JobStatus.failed,
        FailedReason.reviewer_rejected if outcome.executor_success else FailedReason.mesh_generation)


#: What the API says about a finished run's review, in one word the console can show. A delivered
#: mesh whose review left points open is never "passed".
#: "passed_with_notes": the measured limits decided and the mesh is valid with some figures past a
#: limit - said "Passed, with notes" on the job and on the result screen alike
REVIEW_OUTCOMES = ("passed", "passed_with_notes", "delivered_with_concerns", "review_inconclusive",
                   "wrong_problem")


def review_outcome_of(fr: Mapping | None) -> str | None:
    """The review outcome of a persisted final_result, or None when no review outcome applies.

    A record the measured limits decided (it carries a measured_verdict caveat) is read from that
    verdict ONLY: the review's verdict is never read for it. Older records, and records from the
    shadow period, keep their review-led reading."""
    if not isinstance(fr, Mapping):
        return None
    caveats = [c for c in (fr.get("requirement_caveats") or []) if isinstance(c, Mapping)]
    kinds = {c.get("kind") for c in caveats}
    status, verdict = fr.get("status"), fr.get("reviewer_verdict")
    measured = next((c for c in caveats if c.get("kind") == MEASURED_VERDICT), None)
    if measured is not None and status == TerminalStatus.succeeded.value:
        return "passed_with_notes" if measured.get("outcome") == "concerns" else "passed"
    if status == TerminalStatus.succeeded.value:
        if REVIEW_INCONCLUSIVE in kinds:
            return "review_inconclusive"
        if verdict == ReviewVerdict.failed.value or REVIEW_CONCERNS in kinds:
            return "delivered_with_concerns"
        if verdict == ReviewVerdict.passed.value:
            return "passed"
        return None
    if fr.get("failure_category") == FailureCategory.review_rejected.value:
        return "wrong_problem"
    return None


def review_concerns_of(fr: Mapping | None) -> list[str]:
    """The open points a delivered-with-concerns run lists, as plain sentences for the console."""
    if not isinstance(fr, Mapping):
        return []
    out: list[str] = []
    for c in fr.get("requirement_caveats") or []:
        if isinstance(c, Mapping) and c.get("kind") == REVIEW_CONCERNS:
            for item in c.get("items") or []:
                if isinstance(item, Mapping) and item.get("label"):
                    mark = "Important: " if item.get("severity") == "material" else ""
                    out.append(f"{mark}{item.get('label')}")
        if isinstance(c, Mapping) and c.get("kind") == MEASURED_VERDICT:
            # the measured limits the mesh missed, each as measured vs limit
            out.extend(str(r.get("words") or r.get("label") or "")
                       for r in c.get("missed") or [] if isinstance(r, Mapping))
    return [s for s in out if s]


def review_notes_of(fr: Mapping | None) -> list[str]:
    """The AI reviewer's notes on a run the measured limits decided, each labelled as a note."""
    if not isinstance(fr, Mapping):
        return []
    out: list[str] = []
    for c in fr.get("requirement_caveats") or []:
        if isinstance(c, Mapping) and c.get("kind") == REVIEWER_NOTES:
            out.extend(_note_text(i) for i in c.get("items") or [] if isinstance(i, Mapping))
    return [s for s in out if s]


def _note_text(item: Mapping) -> str:
    finding = str(item.get("finding") or "").strip()
    label = str(item.get("label") or "").strip()
    body = f"{label}: {finding}" if label and finding else (finding or label)
    return f"{REVIEWER_NOTE_LABEL}: {body}" if body else ""


def apply_delivery(decision: StatusDecision, delivery) -> StatusDecision:
    from meshpipeline.persistence.models import JobStatus

    if delivery is None or delivery.succeeded:
        return decision
    # The downgrade also RECORDS that it is one. Without it the terminal record has to guess at
    # what failed from graph facts that never mention delivery, and job 0ff6f9e5 shows what the
    # guess costs: a forgiven review read as the cause of a storage failure.
    return StatusDecision(JobStatus.failed, delivery.failed_reason, delivery_failed=True)
