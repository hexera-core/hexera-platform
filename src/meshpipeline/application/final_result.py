# Responsibility: Decide a run's one terminal status and the truthful public account of it.
# Owns: the terminal-status and failure-category vocabularies, the merge of durable facts, and the user-facing message.
# Boundaries: it reports.
from __future__ import annotations

import enum
import logging
import re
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
    # IS THE MESH THE PART (engines/cad_fidelity.py): the delivered mesh's boundary against the CAD
    # both ways, its fluid volume against the CAD's, each opening against its confirmed size, and
    # the size note's reading of its physical size - every number, so a scoreboard can show them.
    # {} when no mesh was measured. Added without a schema bump, like engine_ladder.
    cad_fidelity: dict = field(default_factory=dict)
    # RUN-19: THE DELIVERED MESH'S SIZE (mesh_size_record): its cells, the machine it was built on and, on a flow mesh
    # RUN-18 sized, what the part needs. {} when no mesh was measured. Added without a schema bump, like cad_fidelity.
    mesh_size: dict = field(default_factory=dict)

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
    # VER-mark12: WHAT WAS DONE AT EACH MARK of a change sent back from a finished mesh (application/mark_results): one row
    # per mark - where, what was asked, done / partly / not done, the plain line, the numbers there before and after.
    # Added without a schema bump: it defaults to [] and an older reader ignores the key.
    mark_results: list = field(default_factory=list)
    # THE REPAIR, AS THE CUSTOMER SEES IT (CRS v5 beta, pipeline/repair_result.section): the
    # three-way choice, the engine's result in plain words (problems, counts, largest change vs
    # allowed, meshers passing, volume and size change, flags, time), and whether it needed a
    # review, waited for one, or was auto-accepted under the run's bypass. Served as the job API's
    # `repair` section. Added without a schema bump: it defaults to {} and an older reader ignores
    # the key.
    repair: dict = field(default_factory=dict)
    # WHAT THE CHECK TOLD THE USER ABOUT THE PART and they went on with (CHECK-1, CHECK-3: a doubt about what they
    # called it, what a fitting's flow region leaves out), said once on the result as "Checked before meshing: ...".
    # Added without a schema bump: it defaults to [] and an older reader ignores the key.
    check_said: list = field(default_factory=list)
    # WHAT WAS ASKED AND NOT MADE, SAID FIRST (SHSTAGE-7b): a shell (or mixed) mesh asked for and a solid mesh delivered
    # instead - the reason is the message's first line, the report's and the chat's (8 Dec: an 11.6M-element solid came
    # back for a 4 mm shell with no word of why). Added without a schema bump: it defaults to [].
    lead: list = field(default_factory=list)
    # WHOSE LEAD IT IS: "mesh_engineer" when the lead is the AI mesh engineer's own report (addendum 1) - the console
    # shows it as written, paragraphs and bullets, never filed under "Needs a look" (live run 1, 15 Dec). "" for any
    # other. Added without a schema bump: it defaults to "" and an older reader ignores the key.
    lead_by: str = ""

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
            cad_fidelity=(dict(d["cad_fidelity"])
                          if isinstance(d.get("cad_fidelity"), Mapping) else {}),
            mesh_size=(dict(d["mesh_size"]) if isinstance(d.get("mesh_size"), Mapping) else {}),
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
            notes_remarks=[str(r) for r in (d.get("notes_remarks") or []) if str(r).strip()],
            mark_results=[dict(r) for r in (d.get("mark_results") or []) if isinstance(r, Mapping)],
            repair=(dict(d["repair"]) if isinstance(d.get("repair"), Mapping) else {}),
            check_said=[str(r) for r in (d.get("check_said") or []) if str(r).strip()],
            lead=[str(r) for r in (d.get("lead") or []) if str(r).strip()],
            lead_by=str(d.get("lead_by") or ""))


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
                                   pipeline_timed_out=pipeline_timed_out)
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
    return FinalResult(
        failure_cause=cause, failure_detail=detail, failure_next_step=next_step,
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
                           attempts: int = 0) -> FinalResult:
    """The terminal record of a job its owner cancelled.

    Built from DURABLE facts only (the approved intent and the row's attempt counter), by the
    cancel authority and never by a worker. `executor_success` stays False and nothing is
    delivered: a cancelled run's mesh, finished or not, is never handed over. Not a failure -
    `failure_category` is None and `outcome_code` says `cancelled` - so metering and the message
    never treat it as one.
    """
    return FinalResult(
        schema_version=FINAL_RESULT_SCHEMA_VERSION, job_id=job_id, owner_id=owner_id,
        status=TerminalStatus.cancelled, engine=engine, purpose=purpose,
        dimensionality=dimensionality, approved_snapshot_id=approved_snapshot_id,
        executor_success=False, reviewer_verdict=None,
        review_execution=ReviewExecution.not_reached, failed_gate="", patch_contract_ok=None,
        outcome_code=TerminalStatus.cancelled.value, failure_category=None,
        attempts=max(int(attempts or 0), 0), attempts_max=0, required_ready=False,
        delivered_types=[], optional_warnings=[],
        missing_outputs=list(required_output_classes(engine)),
        finalized_at=datetime.now(UTC).isoformat())


def _derive_failure_category(*, executor_success: bool, verdict: ReviewVerdict | None,
                             execution: ReviewExecution, failed_gate: str,
                             api_failure: str, required_ready: bool, attempts: int,
                             attempts_max: int,
                             pipeline_timed_out: bool = False) -> FailureCategory:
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
    # 4. Execution succeeded and the mesh was validated, but the required deliverable never stored.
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


def with_cad_fidelity(fr: FinalResult, record: Mapping | None) -> FinalResult:
    import dataclasses
    return dataclasses.replace(fr, cad_fidelity=dict(record or {}))


def with_mesh_size(fr: FinalResult, record: Mapping | None) -> FinalResult:
    import dataclasses
    return dataclasses.replace(fr, mesh_size=dict(record or {}))


def mesh_size_record(outcome: RunOutcome, workspace) -> dict:
    """RUN-19, THE SIZE IN THE RECORD: the delivered mesh's cells (its quality record), the machine it was built on
    (contracts/mesh_machine: the workspace's decision, else the standard machine) and, on a plan RUN-18 sized (the
    quality record's `cell_need`), what the part needs, the size it was built to and whether it was held under the need.
    {} unless a mesh was validated and its cells counted."""
    if not outcome.executor_success:
        return {}
    q = outcome.quality if isinstance(outcome.quality, Mapping) else {}
    cells = q.get("cells")
    if isinstance(cells, bool) or not isinstance(cells, (int, float)) or cells <= 0:
        return {}
    out: dict = {"rule": "RUN-19", "cells": int(cells), "noun": _quality_noun(q, outcome.purpose)}
    _model = (q.get("fea") or {}).get("model") if isinstance(q.get("fea"), Mapping) else None
    if isinstance(_model, Mapping) and _model.get("engine"):
        # NOTE-spec18: an analysis model is named by what it is made of, never by the engine key's default words
        out["engine_words"] = str(_model["engine"])
    elif isinstance(q.get("fea"), Mapping) and q["fea"].get("made_by") == "engineer":
        # THE AI MESH ENGINEER'S SOLID MESH is named by the elements it is made of (live run 4, 16 Dec: "Engine:
        # Tetrahedral or shell mesh" under every mesh, a quadratic tet mesh) - the order the mesh itself has
        out["engine_words"] = ("Quadratic tetrahedra (10-node)" if int(q.get("element_order") or 1) > 1
                               else "Linear tetrahedra (4-node)")
    elif out["noun"] == "elements" and isinstance(q.get("fea"), Mapping) and q["fea"].get("shell"):
        out["engine_words"] = "Shell and solid mesh"   # NOTE-spec20: a shell that kept its thick parts solid
    # CFDREQ-908: what the mesh is made of, by cell kind ({kind: {count, pct}}), on every engine's delivery
    from meshpipeline.engines import cell_census as CC
    cen = q.get("cell_census") if isinstance(q.get("cell_census"), Mapping) else CC.census(q)
    if cen:
        out["cell_census"] = dict(cen)
        if q.get("cell_census_layered") is True:
            # the engine says its prisms are wall layers and its cubes the fill (the hex core)
            out["cell_census_layered"] = True
            vol = q.get("cell_census_volume_pct")
            if isinstance(vol, Mapping) and vol:
                # LAD-cfd-tmp11: the kinds by volume, said first (the band's many small cells make a count mislead)
                out["cell_census_volume_pct"] = dict(vol)
            # LAD-cfd-tmp23: a hex core run that ends with no cubes says so, with why - never a silent pass
            bf = q.get("bodyfit")
            fil = bf.get("filler") if isinstance(bf, Mapping) else None
            if isinstance(fil, Mapping) and str(fil.get("filler") or "") == "tets" and not CC.pct(cen, "hexahedra"):
                out["no_cube_core"] = CC.no_core_reason(fil)
    try:
        from meshpipeline.contracts import mesh_machine as MM
        d = MM.read(workspace) if workspace else None
        out["machine"] = MM.phrase(d)
        out["machine_type"] = str((d or {}).get("machine") or "") if (d or {}).get("where") == "gce" else "cloud_run"
    except Exception:  # noqa: BLE001 - a record, never a reason to fail a delivery
        logging.getLogger(__name__).debug("mesh size: machine not read", exc_info=True)
    need = q.get("cell_need") if isinstance(q.get("cell_need"), Mapping) else None
    if need and isinstance(need.get("need"), (int, float)) and not isinstance(need.get("need"), bool):
        out.update(needs_cells=int(need["need"]), built_to_cells=need.get("limit"), held=bool(need.get("held")),
                   planned_cells=need.get("planned"))
    wrap = q.get("wrap") if isinstance(q.get("wrap"), Mapping) else None
    if wrap and (wrap.get("wrapped") or wrap.get("direct")):
        # WRAP-6: a mesh built on a wrapped wall says so in the record, with its own numbers (engines/bodyfit/wrapped_run);
        # LAD-cfd-tmp15: so does one whose wall was re-meshed from a clean triangle file (direct, never called wrapped)
        out["wrap"] = {k: wrap.get(k) for k in ("rule", "direct", "reason", "alpha_mm", "sealed_gap_mm",
                                                "wall_to_file_p95_mm",
                                                "wall_to_file_max_mm", "file_to_wall_p95_mm", "file_to_wall_max_mm",
                                                "sharp_edges_p95_mm", "sharp_edges_max_mm", "bare_spots",
                                                "bare_area_share", "first_cells", "words", "first_cell_words")
                       if wrap.get(k) is not None}
    if workspace:
        # UNIT-7: the part as confirmed and the mesh wall as delivered, said on every delivery (pipeline/true_size_gate)
        from meshpipeline.pipeline.true_size_gate import said as _true_size
        ts = _true_size(workspace)
        if ts.get("words"):
            out["true_size"] = {k: ts.get(k) for k in ("rule", "status", "confirmed_mm", "measured_mm", "words")}
            from meshpipeline.application import loose_surface
            why = loose_surface.size_words(outcome.loose_surface)
            if why and ts.get("status") in ("near", "match"):
                # LOOSE-1: a solid mesh smaller than the part because most of the model was left out is no "near"
                # size: the size line says why, never "check it is the part you meant"
                said = str(ts.get("words") or "")
                cut = said.find(" The mesh is ")
                out["true_size"].update(status="part_left_out",
                                        words=f"{said[:cut] if cut > 0 else said} {why}".strip())
    told = [str(x) for x in (q.get("told") or []) if str(x).strip()] if isinstance(q.get("told"), list) else []
    if told:
        # PLAN-cfd-11 / LAD-cfd-33 / TIME-28: what the engine says about this mesh (cells against the plan, a step that
        # did not run, a step stopped by its budget) - beside the size, never silent (engines/cfmesh/native._with_told)
        out["told"] = told
    try:
        # ...and the thin parts' plan as it was asked (engines/thin_body's record): what the plan asked of them, beside
        # what the CAD check measured on the mesh (cad_fidelity's thin5) - the two read together say why
        import json as _json
        from pathlib import Path as _P

        from meshpipeline.engines.thin_body import FILE as _THIN
        tp = _json.loads((_P(workspace) / _THIN).read_text()) if workspace else None
        if isinstance(tp, Mapping):
            out["thin_plan"] = {k: tp.get(k) for k in ("wall_cell_m", "thinnest_mm", "across_at_thinnest", "levels",
                                                        "held", "cells", "full_cells", "budget", "regions", "kept")
                                if tp.get(k) is not None}
    except (OSError, ValueError, TypeError):
        pass
    return out


def _mesh_size_line(fr: FinalResult) -> str:
    """RUN-19: 'Size: 15 million cells, built on the standard machine. This part needs about 18 million cells for a
    good mesh.' The need is said here unless the size note (PART_NEEDS_MORE) already says it."""
    s = fr.mesh_size or {}
    cells = s.get("cells")
    if isinstance(cells, bool) or not isinstance(cells, (int, float)) or cells <= 0:
        return ""
    from meshpipeline.engines.cell_need import need_words
    # RESULT-3: the count in the route's own word, and the machine it was built on (RUN-19). WORD-tmp7: a BUILT count
    # is said in full digits ("1,553,935 cells", never "1.55 million" or "190k"): it is a measured number, not an estimate
    machine = str(s.get("machine") or "")
    line = f"Size: {int(round(float(cells))):,} {count_noun_of(fr)}" + (f", built on {machine}" if machine else "") + "."
    need = s.get("needs_cells")
    if isinstance(need, (int, float)) and not isinstance(need, bool) and need > 0 and not s.get("held"):
        w = need_words(need)
        line += f" {w[0].upper()}{w[1:]}."
    ts = s.get("true_size") if isinstance(s.get("true_size"), Mapping) else None
    if ts and ts.get("words"):
        # UNIT-7: "Your part: 1,200 x 1,350 x 110 mm; the mesh: 1,201 x 1,352 x 128 mm."
        line += "\n" + str(ts["words"])
    wrap = s.get("wrap") if isinstance(s.get("wrap"), Mapping) else None
    # WRAP-told: when the wrapped-surface note carries the wrap's sentence, the size line does not say it twice
    noted = any((c or {}).get("kind") == WRAPPED_SURFACE and (c or {}).get("source") == "mesh"
                for c in fr.requirement_caveats or ())
    if wrap and (wrap.get("words") or wrap.get("first_cell_words")):
        # WRAP-6: never silent about wrapping, on every delivery of a wrapped mesh
        wrap_said = (None if noted else wrap.get("words"), wrap.get("first_cell_words"))
        if any(wrap_said):
            line += "\n" + " ".join(str(x) for x in wrap_said if x)
    cen = s.get("cell_census") if isinstance(s.get("cell_census"), Mapping) else None
    if cen:
        # CFDREQ-908: what the mesh is made of, in one line (the hex core's prisms are its wall layers)
        from meshpipeline.engines import cell_census as CC
        vol = s.get("cell_census_volume_pct") if isinstance(s.get("cell_census_volume_pct"), Mapping) else None
        said = CC.line(cen, layered=s.get("cell_census_layered") is True, volume=vol)
        if said:
            line += "\n" + said
    for told in s.get("told") or []:
        # the engine's own lines about this mesh (mesh_size_record): its cells against the plan, a step not run
        line += "\n" + str(told)
    if s.get("no_cube_core"):
        # LAD-cfd-tmp23: a hex core run that ended with no cubes says so, with why
        line += f"\nNo cube core: {s['no_cube_core']}."
    return line


def first_pick_line(fr: FinalResult) -> str:
    """CHAT-N7: the run started on its measured first pick, not the engine the plan named - said once, in the run's
    own words (pipeline/engine_select.engine_first_pick). '' when it did not. Pure."""
    ladder = fr.engine_ladder if isinstance(fr.engine_ladder, Mapping) else {}
    moved = ladder.get("first_pick") if isinstance(ladder.get("first_pick"), Mapping) else {}
    return str(moved.get("words") or "").strip()


def _engine_line(fr: FinalResult) -> str:
    """The engine as what it builds ("Hex core (wall layers + cube core)", "Cube mesh (snappyHexMesh)" -
    WORD-tmp5, contracts/display_names.engine_builds), never the key. CFDREQ-908: the hex core's name says cubes; a
    delivery with none (or too few to name, cell_census.CUBES_SHARE_MIN) says what it is instead."""
    from meshpipeline.contracts.display_names import engine_builds
    name = engine_builds(fr.engine)
    size = fr.mesh_size or {}
    if size.get("engine_words"):
        return f"Engine: {size['engine_words']}"
    cen = size.get("cell_census")
    if size.get("cell_census_layered") is True and isinstance(cen, Mapping) and cen:
        # LAD-cfd-tmp3: the name only when the mesh has a cube core; otherwise what it is (cell_census.engine_words)
        from meshpipeline.engines import cell_census as CC
        vol = size.get("cell_census_volume_pct") if isinstance(size.get("cell_census_volume_pct"), Mapping) else None
        return f"Engine: {CC.engine_words(name, cen, layered=True, volume=vol)}"
    # c07 (10 Dec): with no census, the CAD-fitted mesher on a flow it builds no cube core for is named by what it
    # builds - a pipe elbow's prisms and tetrahedra were shown as "Hex core (wall layers + cube core)"
    from meshpipeline.engines import cell_census as CC
    return f"Engine: {CC.planned_engine_words(str(fr.engine or ''), str(fr.purpose or ''), name)}"


def with_repair_lineage(fr: FinalResult, record: Mapping | None) -> FinalResult:
    """Record that this result was built from repaired bytes rather than the upload.

    Carried onto the result rather than derived from it: by the time a terminal record is built
    the workspace is gone and the graph state is about to be, so the only place this can come from
    is the run that promoted the repair.
    """
    import dataclasses
    return dataclasses.replace(fr, repair_lineage=dict(record or {}))


def with_repair(fr: FinalResult, section: Mapping | None) -> FinalResult:
    """The repair as the customer sees it (pipeline/repair_result.section), kept on the record."""
    import dataclasses
    return dataclasses.replace(fr, repair=dict(section or {}))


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


def marks_not_made_words(rows: list | None) -> str:
    """VER-mark24: "the mesh passed its checks, but 1 change you asked for was not made." when a change's rows hold
    any not (fully) done; "" otherwise."""
    n = sum(1 for r in rows or () if isinstance(r, Mapping) and r.get("status") in ("not_done", "partly"))
    if not n:
        return ""
    return (f"the mesh passed its checks, but {n} change{'' if n == 1 else 's'} you asked for "
            f"{'was' if n == 1 else 'were'} not made.")


def with_mark_results(fr: FinalResult, rows: list | None) -> FinalResult:
    """VER-mark12: what was done at each mark (best effort)."""
    import dataclasses
    return dataclasses.replace(fr, mark_results=[dict(r) for r in (rows or []) if isinstance(r, Mapping)])


def with_lead(fr: FinalResult, lines: list | None, by: str = "") -> FinalResult:
    """SHSTAGE-7b: what was asked and not made (a shell, a solid delivered instead), said first; or the AI mesh
    engineer's report (`by` "mesh_engineer")."""
    import dataclasses
    lead = [str(r).strip() for r in (lines or []) if str(r).strip()]
    return dataclasses.replace(fr, lead=lead, lead_by=str(by or "") if lead else "")


def with_check_said(fr: FinalResult, lines: list | None) -> FinalResult:
    """What the check told the user about the part and they went on with (CHECK-1, CHECK-3)."""
    import dataclasses
    return dataclasses.replace(fr, check_said=[str(r).strip() for r in (lines or []) if str(r).strip()])


#: the result's one line for what the check told the user about the part before the run (CHECK-1, CHECK-3)
CHECKED_BEFORE = "Checked before meshing:"


def checked_before_line(fr: FinalResult) -> str:
    """'Checked before meshing: <what the check told the user>' on a run that meshed, or '' when the check raised no
    doubt about the part. Its lines are the check's own, in order, each a whole sentence."""
    if fr.status not in (TerminalStatus.succeeded, TerminalStatus.failed) or not fr.check_said:
        return ""
    said = [s if s.endswith((".", "!", "?")) else s + "." for s in (str(x).strip() for x in fr.check_said) if s]
    return f"{CHECKED_BEFORE} {' '.join(said)}" if said else ""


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
    success that another engine built, which one and why; on a mesh failure, the one offer. No rule id
    reaches it (RESULT-2): they stay in the record. SHSTAGE-7b: what was asked and not made comes first."""
    text = _render_message(fr)
    lead = [x for x in (fr.lead or []) if str(x).strip()] if fr.status != TerminalStatus.cancelled else []
    return _plain_rule_ids("\n".join([*lead, text]) if lead else text)


def _render_message(fr: FinalResult) -> str:
    repair = fr.repair if isinstance(fr.repair, Mapping) else {}
    if repair.get("candidate_lost") and fr.status != TerminalStatus.cancelled:
        # THE REPAIR THE PERSON APPROVED COULD NOT BE RESTORED: said plainly, with the re-run offered
        # - the run did not repair again on its own (application/repair_held.py)
        from meshpipeline.application.repair_held import LOST_TEXT, UNREACHABLE_TEXT
        return UNREACHABLE_TEXT if repair.get("candidate_unreachable") else LOST_TEXT
    if fr.review_parked > 0 and fr.status == TerminalStatus.failed:
        # A REPAIR CHANGE WAITING FOR APPROVAL is not a defect the rules were unsure about: it says
        # what approving and keeping the original each give the customer
        if repair.get("waiting_for_review"):
            return render_change_review(repair)
        return _render_parked(fr.review_parked)
    if repair.get("choice") == "standalone" and fr.status != TerminalStatus.cancelled:
        # "REPAIR CAD ONLY" meshed nothing: its closing is the repair's, never a mesher's
        return render_standalone(repair)
    text = _render_outcome(fr)
    text = "\n".join([text, *_notes_told(fr, text)])
    # A DOUBT ABOUT THE PART THE USER WENT ON WITH (CHECK-1, CHECK-3) is said once more on the result, never lost
    checked = checked_before_line(fr)
    if checked:
        text = "\n".join([text, checked])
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
        # NO VALID MESH AT ALL: what each attempt did, in plain words, before the one offer
        from meshpipeline.pipeline.engine_fallback import attempts_account
        text = "\n".join([text, *attempts_account(ladder)])
    offer = ladder.get("offer")
    if (fr.status == TerminalStatus.failed and isinstance(offer, Mapping)
            and str(offer.get("text") or "").strip()):
        return "\n".join((text, str(offer["text"]).strip()))
    return text


def _notes_told(fr: FinalResult, said: str) -> list[str]:
    """THE USER'S OWN NOTES: what the build did with them, in the steps' own one plain line each ("From your notes:
    ..."), without a row `said` already listed. One place, so the closing message and the sign-off report say the same."""
    from meshpipeline.contracts.user_notes import result_lines
    # (RESULT-3: a run's time is not something its notes asked - an older record's "Most of the time, ... went to ..."
    # line is not said as "From your notes"; the time per step is in the Mesh report)
    told = [_unrepeated(x, said) for x in result_lines(
        [r for r in fr.notes_remarks if not str(r).startswith(_TIME_REMARK)], consumer="delivery")]
    return [x for x in told if x]


def signoff_lines(fr: FinalResult) -> dict:
    """RESULT-5: the pieces of a delivered run's closing message the sign-off report prints, taken from the very
    code that writes that message - never judged again. `past`: the rows under "Past a limit:" (key, label, measured,
    op, limit, and the words said); `notes`: the "From your notes" lines; `verdict`: the closing's "Verdict: ..." or
    "Review: ..." line; `engine`, `size`, `checked`: the engine line, the size line and the doubt the user went on with.
    Empty pieces on a run that delivered nothing. Pure."""
    if fr.status != TerminalStatus.succeeded:
        return {"past": [], "notes": [], "verdict": "", "engine": "", "size": "", "checked": ""}
    text = _render_outcome(fr)
    all_kinds = {(c or {}).get("kind") or "domain_extent" for c in fr.requirement_caveats}
    past = [{**{k: r.get(k) for k in ("key", "label", "measured", "op", "limit")}, "words": _plain_rule_ids(_row_said(r))}
            for c in fr.requirement_caveats if (c or {}).get("kind") == MEASURED_VERDICT
            for r in _measured_rows(c, all_kinds)]
    verdict = next((x for x in text.splitlines() if x.startswith(("Verdict: ", "Review: "))), "")
    return {"past": past, "notes": [_plain_rule_ids(x) for x in _notes_told(fr, text)],
            "verdict": verdict, "engine": _engine_line(fr) if fr.engine else "",
            "size": _plain_rule_ids(_mesh_size_line(fr)), "checked": _plain_rule_ids(checked_before_line(fr))}


def render_standalone(repair: Mapping) -> str:
    """The closing of a "Repair CAD only" job, in the repair's own words (CRS v5 beta): what came
    of the repair and what the customer holds. Never a mesher's name - none ran."""
    raw = repair.get("counts")
    counts: Mapping = raw if isinstance(raw, Mapping) else {}
    found, fixed = counts.get("found"), counts.get("fixed")
    tally = (f": {fixed} of {found} problems fixed"
             if isinstance(found, int) and isinstance(fixed, int) and found else "")
    outcome = str(repair.get("outcome") or "")
    changed = outcome in ("repaired", "partly_repaired")
    # A CHANGE NOBODY APPLIED IS NO REPAIRED FILE (slug runs of 0057_00578564: "Download the
    # repaired STEP" over a change parked for review, with no file kept)
    # A SAVED park closes through render_message's parked branch; a waiting repair that reaches
    # here is one whose review could not be saved (terminal_finalize's plain-failure fallback), so
    # it must not ask the person to approve a review that does not exist
    if changed and repair.get("waiting_for_review"):
        return (f"We found fixes{tally} that need your approval, but we could not set up the "
                "review, so nothing was applied. Your original STEP is unchanged; please run the "
                "repair again.")
    if repair.get("applied") is False and repair.get("declined_by_person"):
        # whatever the held repair's record still says: the person's answer is the ending
        return ("You kept your original CAD, so the repair's changes were not applied. Your "
                "original STEP is unchanged; the repair report says what we found.")
    if changed and repair.get("applied") is False:
        return (f"We found fixes{tally}, but they change your part more than we apply without "
                "your approval, so they were not applied. Your original STEP is unchanged; the "
                "repair report says what we found.")
    if outcome == "repaired":
        return (f"Your CAD was repaired{tally}. Download the repaired STEP and the repair report "
                "below.")
    if outcome == "partly_repaired":
        return (f"Your CAD was partly repaired{tally}. Download the repaired STEP below; the "
                "repair report says what was left as is and why.")
    if outcome == "unchanged":
        return ("Your CAD was checked and nothing needed changing. Your original STEP is "
                "handed back below.")
    return ("We couldn't repair your CAD automatically, so it is unchanged. Your original STEP "
            "is handed back below, and the repair report says what we found.")


def render_change_review(repair: Mapping) -> str:
    """The closing of a run whose repair WAITS FOR APPROVAL (CRS v5 beta, Decision 2, review row):
    why it waits and what each answer gives - in plain words, with the size of the change when
    the movement is the reason."""
    def _mm(value: Any) -> float | None:
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    biggest = _mm(repair.get("max_change_mm"))
    threshold = _mm(repair.get("review_threshold_mm"))
    if threshold is None:
        threshold = _mm(repair.get("allowed_change_mm"))
    why = (f" The largest change is {biggest:.3g} mm; changes over {threshold:.3g} mm need your "
           "approval." if biggest is not None and threshold is not None and biggest > threshold
           else "")
    then = ("Approve them and we'll give you the repaired STEP, or keep your original file."
            if repair.get("choice") == "standalone" else
            "Approve them and we'll mesh the repaired part, or keep your original and we'll mesh "
            "that.")
    return ("Some fixes change your part more than we apply without your approval, so the repair "
            f"is waiting for your review.{why} Your original file is unchanged until you decide. "
            + then)


def _render_outcome(fr: FinalResult) -> str:
    lines: list[str] = []
    if fr.status == TerminalStatus.succeeded:
        # a measured verdict with nothing missed says nothing here (the closing line names it),
        # and the reviewer's notes are told after the verdict, apart from it
        all_kinds = {(c or {}).get("kind") or "domain_extent" for c in fr.requirement_caveats}
        # CFDREQ-46's thin-parts retry caveat is said by the CAD-fidelity caveat's own lines, never twice
        shown = [c for c in fr.requirement_caveats
                 if (c or {}).get("kind") not in (REVIEWER_NOTES, _THIN_SHORT)
                 and not ((c or {}).get("kind") == MEASURED_VERDICT
                          and not _measured_rows(c, all_kinds))]
        # ONE STORY (RESULT-1): a check that did not pass is said first, under its own heading, and the measured figures
        # past a limit after it under theirs - never one heading over both ("one of our checks did not pass" over a list
        # that went on with the figures, dev-areen windsor, 3 Dec)
        shown.sort(key=lambda c: 0 if (c or {}).get("kind") == GATE_CONCERN else 1)
        if shown:
            # the caveats come FIRST - before any success language - so a skimmed message
            # still reads them. Caveats are typed by 'kind'; a record without one predates
            # the discriminator and is a domain-extent caveat (v5 back-compat).
            kinds = {(c or {}).get("kind") or "domain_extent" for c in shown}
            # the console's own headline says how the run ended ("Your mesh is ready, with notes."): the message's
            # heading only names what the rows under it are, so the two never read as two headlines (VER-new3: never
            # "Passed" over a missed limit - each one is a row under it)
            lines.append("Delivered with stated deviations from your request:"
                         if kinds == {"domain_extent"} else
                         PAST_A_LIMIT_HEADING
                         if kinds == {MEASURED_VERDICT} else
                         "Delivered with a stated caveat:" if kinds == {REVIEW_INCONCLUSIVE} else
                         "Delivered with the reviewer's concerns:" if kinds == {REVIEW_CONCERNS}
                         else "Delivered with a note on its narrowest gaps:"
                         if kinds and kinds <= {NARROW_PASSAGES, _RESOLUTION_SHORT, FLUID_GAP_NAMED}
                         else "Delivered with a note on its size:"
                         if kinds and kinds <= {_OVER_CELL_LIMIT, PART_NEEDS_MORE}
                         else "Delivered with a concern about its size:"
                         if kinds == {PHYSICAL_SCALE}
                         else "Delivered on a wrapped surface:"
                         if kinds == {WRAPPED_SURFACE}
                         else "Delivered with a note on how closely it follows your CAD:"
                         if kinds == {CAD_FIDELITY}
                         else CHECK_MISSED_HEADING
                         if GATE_CONCERN in kinds
                         else "Delivered with stated deviations:")
            for c in shown:
                kind = (c or {}).get("kind") or "domain_extent"
                if kind == MEASURED_VERDICT:
                    if GATE_CONCERN in kinds:
                        lines.append(PAST_A_LIMIT_HEADING)
                    lines.extend(f"  - {_row_said(r)}{past_of_said(r)}" for r in _measured_rows(c, all_kinds))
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
                elif kind == WRAPPED_SURFACE:
                    from meshpipeline.pipeline.cfd_wrap import caveat_lines
                    lines.extend(caveat_lines(c))
                elif kind in (_RESOLUTION_SHORT, _OVER_CELL_LIMIT):
                    # a sound mesh short of one of our own bars: the note says it all
                    from meshpipeline.engines.resolution_policy import note_lines
                    lines.extend(note_lines(c))
                elif kind in (PART_NEEDS_MORE, FLUID_GAP_NAMED):
                    # RUN-18 / CFDREQ-58: the next best, and told - what the part needs and what to type
                    lines.append(f"  - {str(c.get('words') or '').strip()}")
                elif kind == CAD_FIDELITY:
                    lines.extend(_cad_fidelity_lines(c))
                elif kind == GATE_CONCERN:
                    # LAD-cfd-8: a sound mesh a check refused, delivered because no retry could
                    # change the refusal - the finding first, then the way on
                    lines.append(f"  - {str(c.get('words') or 'one of our checks refused this mesh')}.")
                    if c.get("more"):
                        lines.append(f"    {c.get('more')}.")
                    if c.get("way_on"):
                        lines.append(f"    To get a better mesh: {_way_on_words(str(c.get('way_on')))}.")
                else:
                    lines.append("  - a stated deviation of an unrecognized kind "
                                 "(see the result record)")
            # the narrow-gap note says everything it needs in its own lines; the closing speaks
            # for the rest
            core = kinds - {NARROW_PASSAGES, PHYSICAL_SCALE, _RESOLUTION_SHORT, _OVER_CELL_LIMIT,
                            WRAPPED_SURFACE, CAD_FIDELITY, GATE_CONCERN, PART_NEEDS_MORE,
                            FLUID_GAP_NAMED}
            if WRAPPED_SURFACE in kinds and not core:
                from meshpipeline.pipeline.cfd_wrap import WRAPPED_SURFACE_CLOSING
                lines.append(WRAPPED_SURFACE_CLOSING)
            if GATE_CONCERN in kinds:
                # RESULT-1: a check did not pass - never "every automatic check passed" under it
                lines.append(gate_concern_closing(fr))
            elif MEASURED_VERDICT in core:
                lines.append(measured_concerns_closing(fr))
            elif core == {"domain_extent"}:
                lines.append("Every mesh-quality check passed; only the margins above fell "
                             "short of the request. Rebuild with relaxed constraints if "
                             "they matter for your analysis.")
            elif core == {REVIEW_INCONCLUSIVE}:
                # true by construction: the caveat is granted only on a mesh the executor
                # validated with no gate failed (review_inconclusive_caveat)
                lines.append(review_inconclusive_closing(fr))
            elif REVIEW_CONCERNS in core and "layer_coverage" not in core:
                # true by construction, as above (review_concerns_caveat); the margins, if any,
                # are listed above it in their own words
                lines.append(review_concerns_closing(fr))
            elif core:
                # NEVER claim every check passed when a layer caveat exists: the pipeline's
                # own quality review judged layer coverage short of its bar. 'Solver-ready'
                # is scoped to what was actually measured.
                lines.append("The mesh passes all structural quality gates and a "
                             "pressure-operator solvability check - the case will run. The "
                             "quality review judged near-wall layer coverage short of its "
                             "bar; treat near-wall quantities accordingly.")
        lines.append("Mesh generation completed successfully.")
        if fr.engine:                    # the name the user reads ("hex core", "snappyHexMesh"), never the key
            lines.append(_engine_line(fr))
        moved = first_pick_line(fr)
        if moved:
            lines.append(moved)
        _size = _mesh_size_line(fr)
        if _size:
            lines.append(_size)
        _fid = _render_fidelity(fr)
        if _fid:
            lines.append(_fid)
        # the download button is beside the mesh: the line is said only when the file is not ready yet
        if not fr.required_ready:
            lines.append("Required deliverable: prepared")
        measured = next((c for c in fr.requirement_caveats
                         if (c or {}).get("kind") == MEASURED_VERDICT), None)
        notes = [i for c in fr.requirement_caveats if (c or {}).get("kind") == REVIEWER_NOTES
                 for i in (c.get("items") or []) if isinstance(i, Mapping)]
        said =[t for t in (_note_text(i, labelled=False) for i in notes) if t]
        if said:
            # RESULT-1: the notes are shown once, in the panel beside the mesh (job.review_notes); the chat points there
            n = len(said)
            lines.append(f"The AI reviewer left {'a note' if n == 1 else f'{n} notes'} for you to weigh; "
                         f"{'it is' if n == 1 else 'they are'} in the panel beside the mesh. Reviewer notes do not "
                         "decide the result.")
        if measured is not None or GATE_CONCERN in all_kinds:
            # (a check that did not pass is the run's verdict too: never "Review: passed" under "Did not pass:")
            # the measured limits decided; the review, whatever it said, is the notes above. The verdict is the run's
            # one story (review_outcome_of), in words - its rule stays in the record, never in the line
            record = fr.to_dict()
            said_outcome = str(review_outcome_of(record) or "")
            verdict = _VERDICT_WORDS.get(said_outcome, "passed")
            asks = asks_of(record) if said_outcome == "asks_not_met" else None
            if asks:
                # WORD-tmp1: the headline's own words, the count from the one tally
                from meshpipeline.engines.mesh_requirements import asks_missed_words
                verdict = f"delivered, but {asks_missed_words(asks['missed'], asks['total'], asks.get('unchecked', 0))}"
            elif measured is not None and measured.get("outcome") == "concerns" and GATE_CONCERN not in all_kinds:
                # VER-new3: a limit missed is never "passed": the verdict says how many were not met (a check that
                # did not pass keeps the run's own "delivered with concerns": the check leads, RESULT-1)
                n_missed = sum(1 for r in measured.get("missed") or [] if isinstance(r, Mapping))
                verdict = (f"delivered with {n_missed} limit{'' if n_missed == 1 else 's'} not met" if n_missed
                           else "delivered with limits not met")
            # VER-mark24: a change's mark not made never stands under a bare "passed" (case 7, 10 Dec: the only ask
            # not done, "Verdict: passed") - said once, beside it
            verdict = (marks_not_made_words(fr.mark_results) or verdict) if verdict == "passed" else verdict
            lines.append("Verdict: " + verdict)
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
                   attempts_max: int) -> FinalResult:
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
        finalized_at=datetime.now(UTC).isoformat())


def worker_lost_result(*, job_id: str, owner_id: str, attempts: int = 0,
                       attempts_max: int = 0) -> FinalResult:
    """A job that was RUNNING when the reaper failed it: the worker holding it was lost (its
    lease lapsed, or it started long ago without ever holding one)."""
    return _reaped_result(FailureCategory.worker_lost, job_id=job_id, owner_id=owner_id,
                          attempts=attempts, attempts_max=attempts_max)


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
    #: the wrap the delivered mesh was built on (pipeline/cfd_wrap.delivered), None for any other
    cfd_wrap: Any = None
    #: LOOSE-1: the check's measure of faces in no solid beside the solids (application/loose_surface), None for none
    loose_surface: Any = None
    #: A STANDALONE repair job's ending (pipeline/repair_deliver.py), None on every other run. That
    #: branch never reaches the builder, executor or reviewer, so its status is read from here.
    standalone_delivery: Any = None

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
                   layers_planned=_layers_planned(state),
                   cfd_wrap=_delivered_wrap(state),
                   loose_surface=(dict(state["loose_surface"]) if isinstance(state.get("loose_surface"), Mapping)
                                  else None),
                   standalone_delivery=_standalone_delivery(state))


def _standalone_delivery(state: Mapping) -> dict | None:
    """The standalone ending, ONLY when this run's goal routed it there (the same reading the
    graph's route made, pipeline/repair_goal.from_state). A stray record on any other run says
    nothing about its status."""
    try:
        from meshpipeline.cad.repair.contracts import RepairGoal
        from meshpipeline.pipeline.repair_goal import from_state
        asked = from_state(state)
        if asked is None or asked.goal is not RepairGoal.standalone:
            return None
        if state.get("repair_review_wait"):
            # A STANDALONE RUN THAT STOPPED FOR A PERSON never reached its ending: it is not a
            # completed repair job but one waiting for review (it parks; found on the slug)
            return None
        delivery = state.get("repair_delivery")
        return dict(delivery) if isinstance(delivery, Mapping) else {}
    except Exception:  # noqa: BLE001 - an unreadable goal is today's run
        return None


def _delivered_wrap(state: Mapping) -> dict | None:
    try:
        from meshpipeline.pipeline.cfd_wrap import delivered
        return delivered(state)
    except Exception:  # noqa: BLE001 - an unreadable record says nothing about the mesh
        return None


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
#: granted only on a mesh the executor validated with no gate failed. VER-new3: it claims the validity
#: checks only, never every limit - a measured limit missed is listed apart
SOUND_WORDS = ("Every validity check on the mesh passed - it is sound and every boundary you named "
               "is there with the right type - so it is delivered.")
REVIEW_INCONCLUSIVE_CLOSING = (
    f"{SOUND_WORDS} Look it over yourself before you rely on it, or say \"run it again\" for a "
    "new run.")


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
    f"{SOUND_WORDS} The reviewer's points above are listed for you to weigh; look at those areas "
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
    # WORD-tmp6: one measured layer-coverage figure per wall - a coverage share the run did not measure is not said
    from meshpipeline.application.coverage_words import one_figure
    q = outcome.quality if isinstance(outcome.quality, Mapping) else {}
    items = []
    for f in outcome.axis_findings:
        if not isinstance(f, Mapping) or f.get("passed") is not False:
            continue
        key = str(f.get("axis_key") or "")
        items.append({
            "axis_key": key,
            "label": labels.get(key) or "The reviewer raised a point it could not name here",
            "finding": one_figure(engineering_text.plain(str(f.get("finding") or "")), q)[:900],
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
    # ...nor is a refusal whose measure is already a row of the verdict (CFDREQ-28's layer stack is the layer row):
    # one shortfall, one missed row - the same count the engine choice reads (resolution_policy.near_misses)
    from meshpipeline.engines.resolution_policy import near_misses
    return near_misses(caveats)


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
    out = {"kind": MEASURED_VERDICT, "outcome": v["outcome"], "rule": v["rule"],
           "rules_version": v["rules_version"],
           "missed": [{**{k: r.get(k) for k in ("key", "label", "measured", "op", "limit", "words")},
                       # RESULT-4: a model's solid row's own count past it, of all its elements
                       **{k: r[k] for k in ("past", "past_of") if isinstance(r.get(k), int) and not isinstance(r[k], bool)}}
                      for r in v["missed"]]}
    # WORD-tmp1: THE TYPED ASKS, COUNTED ONCE (engines/mesh_requirements.asks_tally) - the headline, the verdict line and
    # the API's review_asks read this, so the result screen, the run box and the chat say the same count
    tally = _asks_of_manifest(outcome.manifest)
    if tally["total"]:
        out["asks"] = tally
    return out


def _asks_of_manifest(manifest: Mapping | None) -> dict:
    from meshpipeline.engines.mesh_requirements import asks_tally
    q = (manifest or {}).get("quality") if isinstance(manifest, Mapping) else None
    rep = q.get("requirements") if isinstance(q, Mapping) else None
    return asks_tally(rep if isinstance(rep, Mapping) else None)


def asks_of(fr: Mapping | None) -> dict | None:
    """WORD-tmp1: {"missed", "total"} of the typed asks a delivered run's record carries, or None with none typed. A
    record from before the tally counts its missed rows the user typed (a row labelled "Our default" is ours), total
    unknown (0)."""
    if not isinstance(fr, Mapping):
        return None
    measured = next((c for c in fr.get("requirement_caveats") or []
                     if isinstance(c, Mapping) and c.get("kind") == MEASURED_VERDICT), None)
    if measured is None:
        return None
    got = measured.get("asks")
    if isinstance(got, Mapping) and int(got.get("total") or 0) > 0:
        return {"missed": int(got.get("missed") or 0), "total": int(got.get("total") or 0),
                # NOTE-33: asks the run could not check, said so (asks_missed_words)
                **({"unchecked": int(got["unchecked"])} if int(got.get("unchecked") or 0) else {})}
    typed = [r for r in measured.get("missed") or [] if isinstance(r, Mapping)
             and str(r.get("key") or "").startswith("asked_") and not str(r.get("label") or "").startswith("Our default")]
    return {"missed": len(typed), "total": 0} if typed else None


#: VER-7: the review axes a measured number settles, and the measured rows (verdict_limits keys, or
#: a quality fact) that measure exactly that property. Conservative on purpose: an axis listed here is
#: one where a met measurement means the property is there, so a reviewer point saying otherwise is
#: contradicted by the numbers. An axis not listed (shape, wake, staircasing - judged from pictures)
#: always stays a note.
SETTLED_BY: dict[str, tuple[str, ...]] = {
    "prism_layer_coverage": ("layer_coverage_pct", "layer_coverage"),
    "near_wall_layers_generated": ("layer_coverage_pct", "layer_coverage", "thin_layers_short"),
    "element_quality_distribution": ("fatal", "max_non_ortho", "skew_fraction", "min_sicn",
                                     "min_quality", "sicn_low_fraction"),
    "fea_element_validity": ("elements_under_floor", "min_sicn", "fea_inverted"),
    "region_split_completeness": ("regions_missing",),
    "interface_continuity": ("interface_ok",),
    "conformal_interface": ("interface_ok",),
    "passage_near_wall_resolution": ("passage_cells_across", "resolution_short"),
    "fea_detail": ("through_wall_min", "fea_resolution_short"),
    # the measured face accounting (MESH-8 skins, MESH-9 merges): quality.fea_faces.complete
    "fea_faces_named": ("fea_faces.complete",),
}


def _verdict_rows(outcome: RunOutcome) -> dict[str, dict]:
    v = measured_verdict(outcome)
    inputs = (v or {}).get("inputs") or {}
    rows: dict[str, dict] = {}
    for group in ("gating", "limits"):
        for r in inputs.get(group) or []:
            if isinstance(r, Mapping) and r.get("key"):
                rows[str(r["key"])] = dict(r)
    return rows


def settled_by_measurement(outcome: RunOutcome, axis_key: str,
                           rows: Mapping[str, Mapping] | None = None) -> str:
    """VER-7: the measurement that settles a reviewer point on `axis_key`, in plain words, or "".
    Settled only when at least one row that measures that property was measured, and every such
    row that was measured is met. A point no measurement speaks to stays a note."""
    keys = SETTLED_BY.get(str(axis_key or ""), ())
    if not keys:
        return ""
    from meshpipeline.contracts import decision_record as dr
    rows = _verdict_rows(outcome) if rows is None else rows
    quality = (outcome.manifest or {}).get("quality") if isinstance(outcome.manifest, Mapping) else {}
    quality = quality if isinstance(quality, Mapping) else {}
    said: list[str] = []
    for key in keys:
        if key == "fea_faces.complete":
            faces = quality.get("fea_faces")
            if not isinstance(faces, Mapping) or faces.get("complete") is None:
                continue
            if faces.get("complete") is not True:
                return ""
            said.append("every CAD face is named or accounted for")
            continue
        r = rows.get(key)
        if r is None or r.get("measured") is None:
            continue
        met = dr.limit_met(r.get("measured"), str(r.get("op") or ""), r.get("limit"))
        if met is not True:
            return ""
        said.append(f"{r.get('label') or key}: measured {r.get('measured')}, limit {r.get('op')} {r.get('limit')}")
    return "; ".join(said)


def reviewer_notes_caveat(outcome: RunOutcome) -> dict | None:
    """The concluded review's points as notes, when the limits decide. Shown, labelled, decide
    nothing - whatever verdict the review reached, a wrong-problem claim included. A point a
    measurement settles (VER-7) is not shown as an open point: it is kept, with the measurement
    that settles it, under `settled`."""
    if not limits_decide_for(outcome) or not _concluded_on_valid_mesh(outcome):
        return None
    rows = _verdict_rows(outcome)
    items: list[dict] = []
    settled: list[dict] = []
    for i in _review_points(outcome):
        by = settled_by_measurement(outcome, i.get("axis_key", ""), rows)
        (settled if by else items).append({**i, "settled_by": by, "rule": "VER-7"} if by else i)
    if not items and not settled:
        return None
    # VER-6: the model's own call, kept beside its notes - the recorded verdict is the measured one
    out: dict = {"kind": REVIEWER_NOTES, "items": items, "verdict_rule": "VER-6",
                 "model_verdict": str(outcome.reviewer_verdict or "")}
    if settled:
        out["settled"] = settled
    return out


def recorded_review_verdict(outcome: RunOutcome) -> str:
    """VER-6: the review verdict a run records (job row, final result) once the measured limits
    decide it. The review ran and every gate passed, so its verdict is the measured one: PASS when
    the limits deliver (pass, or pass with notes); the model's own call is kept beside its notes
    (`model_verdict`). Anything else, and every run the limits do not decide, records what the
    review said, as before."""
    raw = str(outcome.reviewer_verdict or "")
    try:
        if not (limits_decide_for(outcome) and _concluded_on_valid_mesh(outcome)):
            return raw
        if raw == "FAIL" and _delivered_on_a_gate_concern(outcome) \
                and measured_verdict_caveat(outcome) is not None:
            # A RUN DELIVERED WITH A CHECK'S CONCERN IS NOT A PASS (RESULT-1, review_outcome_of): the headline
            # says "Delivered with concerns" and the review row says the review did not pass, so the record keeps
            # the review's FAIL rather than the measured PASS - one story in the record, the API and the page
            # (live walk 3 Dec: a car run's record read PASS under both). The measured verdict rides beside it.
            return raw
        v = measured_verdict(outcome)
        if v is not None and v.get("outcome") in ("pass", "concerns"):
            return "PASS"
    except Exception:  # noqa: BLE001 - a record never touches a verdict
        logging.getLogger(__name__).warning("recorded review verdict: kept the review's own",
                                            exc_info=True)
    return raw


#: the rule that keeps a review's FAIL on a run delivered with a check's concern (docs/RULES.md)
VER_GATE_CONCERN_KEEPS_FAIL = "VER-new4"


def recorded_review_rule(outcome: RunOutcome) -> str:
    """The rule the recorded review verdict follows when it is not simply the review's own: VER-6 when the measured
    PASS replaced the model's call, VER-new4 when a run delivered with a check's concern kept the review's FAIL,
    "" otherwise."""
    raw, recorded = str(outcome.reviewer_verdict or ""), recorded_review_verdict(outcome)
    if recorded != raw:
        return "VER-6"
    if (recorded == "FAIL" and limits_decide_for(outcome) and _concluded_on_valid_mesh(outcome)
            and _delivered_on_a_gate_concern(outcome) and measured_verdict_caveat(outcome) is not None):
        return VER_GATE_CONCERN_KEEPS_FAIL
    return ""


def _delivered_on_a_gate_concern(outcome: RunOutcome) -> bool:
    """Whether the mesh rides on a check that refused it (LAD-cfd-8): the run reads "Delivered with concerns"."""
    return any(isinstance(c, Mapping) and c.get("kind") == GATE_CONCERN
               for c in outcome.requirement_caveats or ())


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


#: The caveat kind a delivery carries when a fidelity measure missed its bar (engines/cad_fidelity.py):
#: a sound mesh whose boundary sits off the CAD in places, misses part of its surface, holds a
#: different volume, or has an opening off its confirmed size - by less than makes it the wrong part.
CAD_FIDELITY = "cad_fidelity"


def cad_fidelity_caveat(outcome: RunOutcome) -> dict | None:
    """THE one predicate for the fidelity note, read at terminal assembly from the delivered mesh's
    own fidelity record (the gate wrote it into the manifest). None unless the executor validated
    the mesh with no gate failed and at least one measure is a concern."""
    if not outcome.executor_success or outcome.failed_gate:
        return None
    q = outcome.quality if isinstance(outcome.quality, Mapping) else {}
    rec = q.get("cad_fidelity")
    if not isinstance(rec, Mapping):
        return None
    from meshpipeline.engines.cad_fidelity import CONCERN, REBUILD, concerns
    raw = rec.get("verdicts")
    verdicts: Mapping = raw if isinstance(raw, Mapping) else {}
    if not any(v in (CONCERN, REBUILD) for v in verdicts.values()):
        return None
    items = concerns(rec)
    if not items:
        return None
    return {"kind": CAD_FIDELITY, "items": items,
            "verdicts": {k: v for k, v in verdicts.items() if v in (CONCERN, REBUILD)}}


def _cad_fidelity_lines(c: Mapping) -> list[str]:
    lines = [f"  - {str(i).strip()}" for i in (c.get("items") or []) if str(i).strip()]
    if lines:
        lines.append("    The mesh is sound and every boundary you named is there. If these spots "
                     "matter for your analysis, ask for a finer mesh there.")
    return lines


def _size_was_judged(outcome: RunOutcome) -> bool:
    """Whether the size note had a rule to judge this mesh by - the same reading
    physical_scale_caveat makes: the request's word for the part, else its shape and flow."""
    from meshpipeline.contracts.unit_plausibility import expected_from_words, shape_kind
    sides = [abs(float(v)) for v in (outcome.body_size_m or ()) if isinstance(v, (int, float))]
    if len(sides) != 3:
        return False
    return bool(expected_from_words(outcome.words)
                or shape_kind(outcome.flow_topology, sides, grounded=outcome.grounded))


def cad_fidelity_record(outcome: RunOutcome, *, size_caveat: Mapping | None = None) -> dict:
    """The numbers the result record carries (FinalResult.cad_fidelity): the fidelity measures of the
    mesh the run ends with, and the size note's reading of its physical size."""
    q = outcome.quality if isinstance(outcome.quality, Mapping) else {}
    rec = q.get("cad_fidelity")
    out = dict(rec) if isinstance(rec, Mapping) else {}
    if not outcome.executor_success and not out:
        return {}
    sides = [float(v) for v in (outcome.body_size_m or ()) if isinstance(v, (int, float))]
    size: dict = {"longest_m": max(sides) if len(sides) == 3 else None}
    if size_caveat:
        size.update(verdict="concern", what=size_caveat.get("what"), too=size_caveat.get("too"),
                    other_unit=size_caveat.get("other_unit"),
                    other_longest_m=size_caveat.get("other_longest_m"))
    elif (size["longest_m"] is not None and outcome.executor_success and not outcome.failed_gate
          and _size_was_judged(outcome)):
        size["verdict"] = "pass"
    else:
        # no rule knows what this part should measure (a structural part the request names
        # nothing for): its size was not checked, so it is not reported as passing
        size["verdict"] = "unmeasured"
    out["size"] = size
    return out


#: The caveat kind a delivery carries when the resolution floor set narrow SIDE passages aside:
#: gaps the flow can go round (engines/passage_flow) that have fewer cells across them than the
#: floor. Job 02ed0d14's tube bank: its 20 mm gaps between tubes held 8 to 10 cells across, and a
#: sound mesh was refused twice although the flow goes round the bundle (on the same part's other
#: meshes the rest of the passage held 19 to 25 or more). Now such a mesh is delivered, and the
#: delivery says which gaps fell short and by how much.
NARROW_PASSAGES = "narrow_passages"

#: The caveat kind of a sound mesh a check refused, delivered because no retry or other engine could
#: change the refusal (pipeline/engine_fallback.GATE_CONCERN, LAD-cfd-8).
GATE_CONCERN = "gate_concern"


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
    # THE PLAN'S OWN FACTS (engines/gap_sizing.quality_plan), when the pass planned narrow spots:
    # how many places, the narrowest and where, the count aimed at, and the cells that would
    # resolve them - the choice the note gives the user (rulebook 75)
    raw_plan = q.get("gap_plan")
    plan: Mapping = raw_plan if isinstance(raw_plan, Mapping) else {}
    return {"kind": NARROW_PASSAGES, "floor": v.floor,
            "cells_across": cells.get("p05"), "cells_across_min": cells.get("min"),
            "spots": plan.get("spots"), "spot_narrowest_m": plan.get("narrowest_m"),
            "spot_where_m": plan.get("where_m"), "aim": plan.get("rule_cells_across"),
            "cells_needed": plan.get("needed"), "cell_limit": plan.get("limit"),
            "width_m": v.side.get("width_m"),
            "narrowest_width_m": v.side.get("narrowest_width_m"),
            "share": v.side.get("under_floor_share"),
            "main_cells_across": v.cells_across, "main_way_width_m": v.main_way_width_m}


#: The notes a SOUND mesh short of one of our own bars is delivered with (engines/resolution_policy:
#: LAD-cfd-3 the narrowest gap under the floor, LAD-cfd-4 more cells than one job is sized for).
_RESOLUTION_SHORT = "resolution_short"
#: engines/thin_body.THIN_SHORT (CFDREQ-46)
_THIN_SHORT = "thin_parts_short"
_OVER_CELL_LIMIT = "over_cell_limit"


#: RUN-18: the caveat kind a sound mesh carries when the part needs more cells than were built - past the size we
#: build without asking, or the user's own count: what it needs, roughly how long, what was left short, what to type
PART_NEEDS_MORE = "part_needs_more"


def part_needs_more_caveat(outcome: RunOutcome) -> dict | None:
    """RUN-18, the one predicate for the size note: the delivered mesh's quality record carries the plan's cell need
    (engines/cell_need, `cell_need`); when its plan was held under what the part needs, the delivery says so in the
    plan's own words. None unless the executor validated the mesh with no gate failed. Never in the graph state, so
    it can never start a retry."""
    if not outcome.executor_success or outcome.failed_gate:
        return None
    q = outcome.quality if isinstance(outcome.quality, Mapping) else {}
    need = q.get("cell_need") if isinstance(q.get("cell_need"), Mapping) else None
    if not need or not need.get("held") or not str(need.get("words") or "").strip():
        return None
    return {"kind": PART_NEEDS_MORE, "rule": "RUN-18", "needs_cells": need.get("need"),
            "built_to_cells": need.get("limit"), "words": str(need["words"]).strip()}


#: CFDREQ-58: the caveat kind a sound mesh carries when a real gap of its fluid was left unresolved - named, with what
#: resolving it would need (engines/gap_sizing.write_named)
FLUID_GAP_NAMED = "fluid_gap_named"


def fluid_gap_named_caveat(outcome: RunOutcome) -> dict | None:
    """CFDREQ-58, the one predicate for the named-gap note: the delivered mesh's quality record carries the plan's
    named gap (engines/gap_sizing.named_quality). None unless the executor validated the mesh with no gate failed."""
    if not outcome.executor_success or outcome.failed_gate:
        return None
    q = outcome.quality if isinstance(outcome.quality, Mapping) else {}
    rec = q.get("fluid_gap_named") if isinstance(q.get("fluid_gap_named"), Mapping) else None
    if not rec or not str(rec.get("words") or "").strip():
        return None
    return {"kind": FLUID_GAP_NAMED, "rule": "CFDREQ-58", "needs_cells": rec.get("needed"),
            "narrowest_m": rec.get("narrowest_m"), "words": str(rec["words"]).strip()}


#: The caveat kind a delivery carries when its mesh was built on the WRAPPED surface: every engine
#: failed on the surface as drawn, and the CFD ladder's last rung (pipeline/cfd_wrap, LAD-cfd-5)
#: meshed a wrapped copy of it. The delivery says how far the wrap lies from the CAD.
WRAPPED_SURFACE = "wrapped_surface"


def loose_surface_caveat(outcome: RunOutcome) -> dict | None:
    """LOOSE-1: the surfaces in no solid a delivered solid mesh left out (application/loose_surface.left_out_caveat):
    above LEFT_OUT_SHARE of the model's surface area a check that did not pass (delivered with concerns), under it a
    note. None when the check measured none or no mesh was delivered."""
    from meshpipeline.application import loose_surface
    return loose_surface.left_out_caveat(outcome.loose_surface,
                                         delivered=bool(outcome.executor_success and not outcome.failed_gate))


def wrapped_surface_caveat(outcome: RunOutcome) -> dict | None:
    """THE one predicate for the wrapped-surface note (pipeline/cfd_wrap.caveat_of), read at
    terminal assembly: None unless the executor validated a mesh built on the wrap. Like the size
    note it never enters the graph state, so it can never start a retry. WRAP-told: a mesh an engine built on its
    own wrapped wall (the hex core's, the inside wrap's) carries the same note, read off the delivered mesh's
    quality record - before, it was said only inside the size line and the delivery read as a clean pass."""
    from meshpipeline.pipeline.cfd_wrap import caveat_of, mesh_wrap_caveat
    wrap = outcome.cfd_wrap if isinstance(outcome.cfd_wrap, Mapping) else None
    return (caveat_of(wrap, executor_success=outcome.executor_success, failed_gate=outcome.failed_gate)
            or mesh_wrap_caveat(outcome.quality, executor_success=outcome.executor_success,
                                failed_gate=outcome.failed_gate))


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
    # THE PLACES AND THE WAY TO RESOLVE THEM, from the pass's own gap plan (rulebook 75): never a
    # set-aside without how many, the narrowest, what we aim for and the count that gets it
    spots, aim = n(c.get("spots")), n(c.get("aim")) or 13.0
    need, limit = n(c.get("cells_needed")), n(c.get("cell_limit"))
    narrow = _mm_text(c.get("spot_narrowest_m"))
    where = c.get("spot_where_m")
    if spots:
        at = (f" at ({', '.join(f'{float(v) * 1000:.0f}' for v in where)}) mm"
              if isinstance(where, (list, tuple)) and len(where) == 3 else "")
        lines.append(f"    The mesh plan found {spots:.0f} narrow place(s)"
                     + (f", the narrowest {narrow} across{at}" if narrow else "")
                     + f". We aim for {aim:g} cells across every gap.")
    if need and (limit is None or need > limit):
        from meshpipeline.contracts.mesh_machine import normal_cells
        lines.append(f"    To get {aim:g} cells across all of them, ask for about "
                     f"{need / 1e6:.3g} million cells in your notes"
                     + (" - that mesh runs on a bigger machine." if need > normal_cells() else "."))
    else:
        lines.append("    If the flow in these gaps matters to you, ask for a finer mesh.")
    return lines


#: the measured rows another caveat already tells in its own, fuller words
_TOLD_ELSEWHERE = {"requirement_near_misses": "domain_extent", "size_concerns": PHYSICAL_SCALE,
                   "passage_cells_across": NARROW_PASSAGES}
#: ...and the measured rows a sound mesh's own note tells (engines/resolution_policy)
_TOLD_BY_NOTE = {"passage_cells_across": "resolution_short"}

# #
# ONE STORY PER RUN (docs/RULES.md RESULT-1..3): what the closing message says about the delivered mesh is what the run's
# own records say, said once and worded for its route. "Every automatic check on the mesh passed - ... every boundary
# you named is there" was said on every delivery, over a check that did not pass and on a shell run with no boundary
# named, and twice per run (dev-areen windsor, sm bracket and Parca 259, 3 Dec).
# #

#: The heading over the rows of a check that did not pass (a sound mesh a check refused, LAD-cfd-8).
CHECK_MISSED_HEADING = "Did not pass:"
#: The heading over the measured figures past a limit.
PAST_A_LIMIT_HEADING = "Past a limit:"

#: The run's verdict, in the words of its one outcome (review_outcome_of).
_VERDICT_WORDS = {"passed": "passed", "passed_with_notes": "passed, with notes",
                  "asks_not_met": "delivered, but not everything you asked for was met",
                  "delivered_with_concerns": "delivered with concerns"}


def count_noun_of(fr: FinalResult) -> str:
    """What the delivered mesh's count counts, in the user's word: the record's own (mesh_size_record), else read from
    the purpose - an FEA mesh has elements, a flow mesh cells."""
    noun = str((fr.mesh_size or {}).get("noun") or "")
    if noun:
        return noun
    return "elements" if _is_fea_purpose(fr.purpose) else "cells"


def _is_fea_purpose(purpose: str) -> bool:
    try:
        from meshpipeline.engines import fea_review
        return bool(fea_review.is_fea(purpose))
    except Exception:  # noqa: BLE001 - a word never decides anything
        return "fea" in str(purpose or "").lower() or "struct" in str(purpose or "").lower()


def _quality_noun(q: Mapping, purpose: str) -> str:
    """The noun for a mesh's count from its quality record: a shell's plate elements, any other FEA mesh's elements,
    a flow mesh's cells (as the run box says it, contracts/narration)."""
    raw = q.get("fea")
    fea: Mapping = raw if isinstance(raw, Mapping) else {}
    model = fea.get("model")
    if isinstance(model, Mapping) and model.get("noun"):
        return str(model["noun"])             # NOTE-spec18: an analysis model's own word (bricks are "elements")
    counts = q.get("element_counts")
    if fea.get("shell") and isinstance(counts, Mapping) and int(counts.get("solid") or 0) > 0:
        return "elements"                     # NOTE-spec20: plates AND tetrahedra are not all "shell elements"
    if fea.get("shell"):
        return "shell elements"
    if fea or _is_fea_purpose(purpose):
        return "elements"
    return "cells"


def count_words(n: float) -> str:
    """A count as a person reads it, rounded as the result panel rounds it: '685', '9,412', '190k', '1.55 million'."""
    v = float(n)
    if v >= 999_500:  # (from here '1000k' would read)
        return f"{v / 1e6:.3g} million"
    if v >= 1e4:
        return f"{v / 1e3:.3g}k"
    return f"{int(round(v)):,}"


def _boundaries_said(fr: FinalResult) -> bool:
    """Whether 'every boundary you named is there' is true AND means something: a flow mesh whose boundaries were
    checked against the ones the user confirmed."""
    return fr.patch_contract_ok is True and not _is_fea_purpose(fr.purpose)


def _valid_words(fr: FinalResult) -> str:
    """The plain claim about a delivered mesh every gate passed, worded for its route."""
    noun = count_noun_of(fr)
    if noun == "cells":
        return ("The mesh is valid and every boundary you named is there with the right type"
                if _boundaries_said(fr) else "The mesh is valid")
    return f"The mesh is valid: no broken or inverted {noun}"


def measured_concerns_closing(fr: FinalResult) -> str:
    """What a delivery the measured limits passed with figures past a limit closes with. WORD-tmp1: with a typed ask
    missed it says that first, in the headline's words - never only "the limits we aim for" over the user's own."""
    asks = asks_of(fr.to_dict())
    if asks and asks["missed"]:
        from meshpipeline.engines.mesh_requirements import asks_missed_words
        w = asks_missed_words(asks["missed"], asks["total"], asks.get("unchecked", 0))
        return (f"{_valid_words(fr)}, but {w}: each is listed above. Weigh them before you rely on the results, or "
                "tell me what to change for a new run.")
    return (f"{_valid_words(fr)}. The figures above are past the limits we aim for: weigh them before you rely on the "
            "results, or tell me what to change for a new run.")


def gate_concern_closing(fr: FinalResult) -> str:
    """What a sound mesh a check refused closes with (LAD-cfd-8): it is valid, the check did not pass, and another try
    with the same settings would not have changed that - so it is delivered as it is."""
    return ("The mesh is valid, but the check above did not pass, and another try with the same settings would not have "
            "changed that, so it is delivered as it is. Weigh it before you rely on the results, or tell me what to "
            "change for a new run.")


def review_concerns_closing(fr: FinalResult) -> str:
    return (f"{_valid_words(fr)}. The reviewer's points above are for you to weigh: look at those areas before you rely "
            "on the results, or tell me what to change for a new run.")


def review_inconclusive_closing(fr: FinalResult) -> str:
    return (f"{_valid_words(fr)}, but the review did not finish. Look it over yourself before you rely on it, or say "
            "\"run it again\" for a new run.")


#: kept for readers of the old constant; the closing is worded per run now (measured_concerns_closing)
MEASURED_CONCERNS_CLOSING = ("The mesh is valid. The figures above are past the limits we aim for: weigh them before "
                             "you rely on the results, or tell me what to change for a new run.")

#: rule ids and internal names never reach a sentence the user reads (RESULT-2): "(LAD-cfd-8)", "(rule VER-2)"
_RULE_ID = re.compile(r"\s*\((?:rule |see )?(?:LAD|VER|RUN|CFDREQ|NOTE|SW|STD|INS|WRAP|PLAN|SHMESH|SURF|MESH|ENG|"
                      r"FLOW|SHSTAGE|MIXED|RESULT)-[\w-]+\)")


def _plain_rule_ids(text: str) -> str:
    return _RULE_ID.sub("", str(text))


#: the start of engines/fea_times.most_words' line, which an FEA run once kept among its notes' remarks
_TIME_REMARK = "Most of the time, "


def _plan_said(text: str) -> str:
    """RESULT-3: a row the flow conditions set is the plan the user accepted, not something they asked: its words say
    'as planned', never 'as asked' (the car of 3 Dec typed no notes)."""
    t = str(text)
    # a row nobody chose says "our default" (contracts/flow_conditions.DEFAULT_WORDS); older records said
    # "the proposal you accepted"
    from meshpipeline.contracts.flow_conditions import DEFAULT_WORDS
    if ("(from your flow conditions)" not in t and "the proposal you accepted" not in t
            and f", {DEFAULT_WORDS})" not in t):
        return t
    t = t.replace(", as asked", ", as planned").replace("than asked", "than planned")
    # an older record's notes line led its plan rows with "From your notes:" - the plan's own lead, as new runs say it
    from meshpipeline.contracts.user_notes import PLAN_LEAD
    if t.startswith("From your notes:"):
        t = PLAN_LEAD + t[len("From your notes:"):]
        t = re.sub(r"\bOf the (\d+) things? you asked for\b",
                   lambda m: f"Of the {m.group(1)} thing{'' if m.group(1) == '1' else 's'} in it", t)
    return t


def _row_words(r: Mapping) -> str:
    """A measured row in words. A list row is said again from its parts (RESULT-1), so an older record's
    "measured (99.12, 15, -75) mm, limit none" reads as the place it is."""
    if r.get("op") == "empty" and r.get("label"):
        from meshpipeline.engines.verdict_limits import words
        text = words(r)
    else:
        text = str(r.get("words") or r.get("label") or "")
    text = re.sub(r"\b1 element\(s\)", "1 element", text).replace("element(s)", "elements")
    return text.replace("at a cusp in the CAD", "at a sharp point in the CAD")


def _row_said(r: Mapping) -> str:
    """A row past a limit as the closing message lists it under "Past a limit:" (and the sign-off report too)."""
    return _plan_said(_row_words(r))


#: the count a model's solid row is said with in the closing message (past_of_said), as it ends the row's line
_PAST_OF = re.compile(r" \(\d[\d,]* of [\d,]+ elements? past the limit\)$")


def past_of_said(r: Mapping) -> str:
    """RESULT-4: how many elements are past a model's solid row, of how many - all of them, the number the result
    screen, its card and the sign-off report say: " (12 of 17,390 elements past the limit)". "" for a row without
    its count."""
    n, of = r.get("past"), r.get("past_of")
    if not (isinstance(n, int) and isinstance(of, int)) or isinstance(n, bool) or n <= 0 or of <= 0:
        return ""
    return f" ({n:,} of {of:,} element{'' if of == 1 else 's'} past the limit)"


def _unrepeated(line: str, said: str) -> str:
    """A notes line without a row the message has already listed above it (RESULT-1: nothing said twice - the car of
    3 Dec listed its y+ row under "Past a limit" and again, word for word, after "Of the 1 thing ...")."""
    s = _plan_said(str(line))
    for row in said.splitlines():
        body = row.strip()
        if not row.startswith("  - ") or len(body) < 42:
            continue
        body = _PAST_OF.sub("", body[2:]).rstrip(".")
        if body in s:
            s = s.replace(body, "")
    s = re.sub(r"\.(\s*\.)+", ".", re.sub(r"\s+\.", ".", re.sub(r"[ \t]{2,}", " ", s))).strip()
    # (a lead whose rows were all said above leads nothing: no sentence ends at a colon)
    from meshpipeline.render.signoff_report import no_empty_leads
    return no_empty_leads(s)


def _way_on_words(text: str) -> str:
    """The way to a better mesh, without an engine to name (the engine is chosen for the user): the old records'
    ', or name cfMesh as the engine' is dropped."""
    return re.sub(r",? or name \w+ as the engine", "", str(text)).strip()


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

    @property
    def succeeded(self) -> bool:
        return self.failed_reason is None and getattr(self.status, "value", "") == "succeeded"


def derive_terminal_status(outcome: RunOutcome, *, job_id: str, jlog) -> StatusDecision:
    from meshpipeline.persistence.models import FailedReason, JobStatus

    if outcome.standalone_delivery is not None and not outcome.api_failure:
        # A STANDALONE REPAIR JOB ends at node_repair_deliver, before the builder, executor and
        # reviewer (spec amendment 1): its verdict is the repair's finishing verdict, so the
        # mesher's fields below are never set and must not decide it. Succeeded only on a repaired
        # ending that names a file to hand back. A system failure still goes the way it always has.
        d = outcome.standalone_delivery
        from meshpipeline.pipeline.repair_deliver import REPAIRED
        if d.get("outcome") == REPAIRED and d.get("path"):
            jlog.info("terminal status: standalone repair delivered (job_id=%s)", job_id)
            return StatusDecision(JobStatus.succeeded, None)
        if d.get("outcome") == REPAIRED:
            # "repaired" with no file to hand back: the customer would be told repaired with
            # nothing to download - that is ours to fail, never a completed job
            jlog.info("terminal status: standalone repair claims repaired with no file "
                      "(job_id=%s)", job_id)
            return StatusDecision(JobStatus.failed, FailedReason.mesh_generation)
        # A REPAIR THAT KEPT NOTHING IS STILL A FINISHED JOB (CRS v5 beta): the customer asked for
        # their CAD to be checked and repaired, it was, and the answer - unchanged or could not be
        # repaired, and why - is the job's repair section, with their STEP handed back. It is not a
        # failure of the service; only an upload that lost a repaired file is (pipeline_run).
        jlog.info("terminal status: standalone repair ended %s - completed with nothing repaired "
                  "(job_id=%s)", d.get("outcome") or "with no ending", job_id)
        return StatusDecision(JobStatus.succeeded, None)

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
#: "asks_not_met" (WORD-tmp1): a valid mesh delivered with something the user typed not met - never a pass; the
#: count is the job's `review_asks` (asks_of)
REVIEW_OUTCOMES = ("passed", "passed_with_notes", "asks_not_met", "delivered_with_concerns", "review_inconclusive",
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
    if GATE_CONCERN in kinds and status == TerminalStatus.succeeded.value:
        # RESULT-1: a check refused this mesh and it was delivered because no retry could change that (LAD-cfd-8): a
        # check did not pass, so it is never "passed", with notes or without (dev-areen windsor, 3 Dec)
        return "delivered_with_concerns"
    if measured is not None and status == TerminalStatus.succeeded.value:
        # WORD-tmp1: A TYPED ASK MISSED IS NEVER A PASS (3 Dec: "Passed with notes." over a 3 mm cap broken on 55% of the
        # elements) - "with notes" stays only for our own limits, a shell's aims and our proposals
        asks = asks_of(fr)
        if asks and asks["missed"]:
            return "asks_not_met"
        # WRAP-told: a mesh built on a wrapped surface is never a plain pass - it passes with its wrap note
        return ("passed_with_notes" if measured.get("outcome") == "concerns" or WRAPPED_SURFACE in kinds
                else "passed")
    if status == TerminalStatus.succeeded.value:
        if REVIEW_INCONCLUSIVE in kinds:
            return "review_inconclusive"
        if verdict == ReviewVerdict.failed.value or REVIEW_CONCERNS in kinds:
            return "delivered_with_concerns"
        if verdict == ReviewVerdict.passed.value:
            return "passed_with_notes" if WRAPPED_SURFACE in kinds else "passed"
        return None
    if fr.get("failure_category") == FailureCategory.review_rejected.value:
        return "wrong_problem"
    return None


def review_concerns_of(fr: Mapping | None) -> list[str]:
    """The open points a delivered-with-concerns run lists, as plain sentences for the console."""
    if not isinstance(fr, Mapping):
        return []
    out: list[str] = []
    caveats = sorted((c for c in fr.get("requirement_caveats") or [] if isinstance(c, Mapping)),
                     key=lambda c: 0 if c.get("kind") == GATE_CONCERN else 1)
    for c in caveats:
        if isinstance(c, Mapping) and c.get("kind") == GATE_CONCERN and c.get("words"):
            # the check that did not pass, first (RESULT-1)
            out.append(_plain_rule_ids(str(c["words"])))
        if isinstance(c, Mapping) and c.get("kind") == REVIEW_CONCERNS:
            for item in c.get("items") or []:
                if isinstance(item, Mapping) and item.get("label"):
                    mark = "Important: " if item.get("severity") == "material" else ""
                    out.append(f"{mark}{item.get('label')}")
        if isinstance(c, Mapping) and c.get("kind") == MEASURED_VERDICT:
            # the measured limits the mesh missed, each as measured vs limit
            out.extend(_plan_said(_row_words(r))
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


#: the reviewer's own verdict tokens a finding may open with ("CONCERN.", "FAIL:"), and its sentences about our own
#: process rather than the mesh ("This is the adjudicated layer-stack deviation, not a wrong-problem finding.")
_VERDICT_TOKEN = re.compile(r"^\s*(?:CONCERN|PASS|FAIL|PASSED|FAILED|OK)\s*[.:-]\s*")
_PROCESS_WORDS = re.compile(r"adjudicat|wrong[- ]problem finding|rubric", re.IGNORECASE)


#: the evidence tags and cite ids a finding carries ("[evidence: c-002]", "(c-001, c-004)") - the same rule as the run
#: box's review row (ui/js/render/review_row.findingWords), so the two places read the same
_EVIDENCE = re.compile(r"\[(?:evidence|cites?)[^\]]*\]|\(\s*[a-z]-\d{3}(?:\s*,\s*[a-z]-\d{3})*\s*\)", re.IGNORECASE)
_SNAKE = re.compile(r"\b([a-z]+(?:_[a-z0-9]+)+)\b")


def _plain_finding(text: str) -> str:
    """A reviewer finding as plain sentences (RESULT-2): no verdict token, no evidence tag, no snake_case key, no
    sentence about our process."""
    t = _VERDICT_TOKEN.sub("", engineering_text.plain(str(text or "")).strip())
    t = _SNAKE.sub(lambda m: m.group(1).replace("_", " "), _EVIDENCE.sub("", t))
    t = re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s+", " ", t)).strip()
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", t)
    kept = [s for s in sentences if s and not _PROCESS_WORDS.search(s)]
    return " ".join(kept or sentences).strip()


def _note_text(item: Mapping, *, labelled: bool = True) -> str:
    finding = _plain_finding(str(item.get("finding") or ""))
    label = _VERDICT_TOKEN.sub("", str(item.get("label") or "").strip())
    # the finding often repeats its label as its first words ("Cells degrade at sharp edges: CONCERN. ..."): said once
    if label and finding.lower().startswith(label.rstrip(" .:").lower()):
        finding = finding[len(label.rstrip(" .:")):].lstrip(" .:-")
        finding = _VERDICT_TOKEN.sub("", finding)
    # THE FINDING, NOT THE TITLE (3 Dec): the label is the criterion's canned FAILURE title ("The near-wall cells needed
    # to resolve flow at the surface are missing") and read over a finding of 93% coverage - when the reviewer wrote a
    # finding, it alone is the note; a note with no finding keeps its title
    body = finding or label
    if not labelled:
        return body
    return f"{REVIEWER_NOTE_LABEL}: {body}" if body else ""


def apply_delivery(decision: StatusDecision, delivery) -> StatusDecision:
    from meshpipeline.persistence.models import JobStatus

    if delivery is None or delivery.succeeded:
        return decision
    return StatusDecision(JobStatus.failed, delivery.failed_reason)
