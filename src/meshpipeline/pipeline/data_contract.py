# Responsibility: Declare every pipeline state field: what it means, who writes it and who reads it.
# Boundaries: the registry a node may not bypass - a field not declared here may not be added to the state.
# Collaborates with: contracts/pipeline_state.py, which is the typed shape this describes.
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContractVar:
    concept: str                       # what this IS, boundary-independent
    purpose: str                       # original intent, in one sentence
    intake_field: str | None = None    # key in intake's submit/result payload
    session_column: str | None = None  # chat_sessions column
    dispatch_kwarg: str | None = None  # run_simulation kwarg / JobRequest slot
    state_field: str | None = None     # PipelineState field
    corpus: str = ""                   # "" = not captured; else WHY it earns
                                       # corpus space (training | qa)
    alias_reason: str = ""             # required iff names differ across layers


CONTRACT: tuple[ContractVar, ...] = (
    ContractVar(
        concept="job identity",
        purpose="the run's primary key across API, worker, state and corpus",
        dispatch_kwarg="job_id", state_field="job_id",
        corpus="qa: every event/sample is keyed to it",
    ),
    ContractVar(
        concept="owner identity",
        purpose="tenant scoping for quotas, artifacts and viewer access",
        dispatch_kwarg="owner_id", state_field="user_id",
        alias_reason="state predates multi-tenant naming; rename = state schema bump (deferred)",
    ),
    ContractVar(
        concept="session identity",
        purpose="links the job back to its intake conversation",
        dispatch_kwarg="session_id", state_field="session_id",
    ),
    ContractVar(
        concept="geometry unit interpretation",
        purpose="what one coordinate unit of the uploaded source means physically, confirmed by "
                "the user or verified from the file, and immutable once a job is approved under it",
        session_column="geometry_interpretation_id",
        dispatch_kwarg="geometry_interpretation",
        state_field="geometry",
        corpus="training: unit, factor and basis are recorded; no storage identity is",
        alias_reason="separate from the source because it answers a different question with a "
                     "different lifetime: the source says WHICH BYTES, this says WHAT SIZE. The "
                     "same bytes can legitimately be meshed as millimetres by one user and metres "
                     "by another, so the unit is not a property of the file",
    ),
    ContractVar(
        concept="input geometry",
        purpose="the immutable uploaded source: identified by content, materialised and "
                "verified into the executing process's own workspace",
        session_column="geometry_source_id", dispatch_kwarg="geometry_source",
        state_field="geometry",
        corpus="training: the source identity is recorded; the local path is ephemeral",
        alias_reason="the three names hold three different things and must not be unified: the "
                     "session stores a foreign key, dispatch carries the complete approved "
                     "snapshot so drift is detectable without a database, and state holds a "
                     "handle to bytes verified in THIS process. One name would imply they are "
                     "interchangeable, which is precisely the confusion the cutover removed",
    ),
    ContractVar(
        concept="user requirements",
        purpose="intake's complete natural-language requirement summary - the "
                "builder's brief",
        intake_field="request_txt", session_column="request_txt",
        dispatch_kwarg="request_txt", state_field="request_txt",
        corpus="training: the prompt side of every agent trajectory",
    ),
    ContractVar(
        concept="user notes (verbatim)",
        purpose="the user's OWN words for anything specific about the simulation - the answer to "
                "the intake's one notes question, the messages it quoted as requirements and the "
                "console's notes box - kept exactly as typed, never a model's rewrite "
                "(contracts/user_notes, NOTE-1). Every route's AI steps read them and every "
                "requirement in them ends applied, met, recorded or not applied on the result",
        intake_field="user_notes", session_column="user_notes",
        dispatch_kwarg="user_notes", state_field="user_notes",
        corpus="training+qa: what the user actually asked for, and what became of each request",
    ),
    ContractVar(
        concept="attached files index",
        purpose="the pictures and text files the user attached in the chat box or the notes box: one entry per "
                "file (its kind, name, size and the object keys of its stored bytes and read text), so a message "
                "or note can name only the session's own files, the readers can read them, and erasure finds "
                "every key (application/chat_attachments, NOTE-16). Never the bytes themselves",
        session_column="attachments",
    ),
    ContractVar(
        concept="team meshing standard",
        purpose="the organisation's standing mesh requirements from the console's Meshing settings - the "
                "text as typed and the reading kept when it was saved - snapshotted at approval so the run "
                "applies the standard the user approved under. Read by the notes' own reader and merged "
                "under the run's notes, field by field (engines/meshing_standard, STD-1..3)",
        dispatch_kwarg="meshing_standard", state_field="meshing_standard",
        corpus="qa: which standing requirements a run was given, beside the notes",
    ),
    ContractVar(
        concept="acceptance criteria",
        purpose="intake's qualitative brief the reviewer judges against",
        intake_field="review_brief_txt", session_column="review_brief_txt",
        dispatch_kwarg="review_brief_txt", state_field="review_brief_txt",
        corpus="training: the reviewer's evaluation target",
    ),
    ContractVar(
        concept="patch contract",
        purpose="user-agreed boundary patches {name,type} the mesh must declare",
        intake_field="patches", session_column="intake_patches",
        dispatch_kwarg="intake_patches", state_field="intake_patches",
        corpus="qa: contract the delivered mesh is validated against",
        alias_reason="intake tool arg kept terse for the model; every layer "
                     "after intake uses intake_patches",
    ),
    ContractVar(
        concept="dimensionality",
        purpose="2D / 3D geometric character, validated at intake",
        intake_field="dimensionality", session_column="dimensionality",
        dispatch_kwarg="dimensionality", state_field="dimensionality",
        corpus="training: routing/plan conditioning input",
    ),
    ContractVar(
        concept="mesh fidelity (approved)",
        purpose="the TYPED resolution target the user explicitly approved (draft/standard/max, "
                "enums.MeshFidelity). Approved INTENT in its own right - declared at intake, never "
                "inferred from request_txt prose, and bound into the approved-intent fingerprint so "
                "it cannot drift between approval and execution. It is a resolution TARGET, not a "
                "cell count: absolute sizing stays automatic and geometry-aware, and the cell budget "
                "remains a separate feasibility ceiling",
        intake_field="mesh_fidelity", session_column="requested_mesh_fidelity",
        dispatch_kwarg="requested_mesh_fidelity", state_field="requested_mesh_fidelity",
        corpus="training: routing/plan conditioning input",
        alias_reason="the intake tool arg stays `mesh_fidelity` (what the model is asked for); "
                     "every layer after intake distinguishes the user's REQUESTED tier from the "
                     "derived EFFECTIVE one, so the name gains the `requested_` qualifier",
    ),
    ContractVar(
        concept="mesh fidelity (effective)",
        purpose="the DETERMINISTIC operational mesh-detail tier actually used (draft/standard/max). "
                "Equal to the requested tier when the user chose one, otherwise the declared system "
                "default. A SOFT, engine-owned authoring input: it shifts each engine's own "
                "recommendation and nothing else - never a gate, a hard limit, a required artifact, "
                "a Reviewer criterion, or a promised cell count",
        dispatch_kwarg="effective_mesh_fidelity", state_field="effective_mesh_fidelity",
        corpus="training: authoring-recommendation conditioning input",
    ),
    ContractVar(
        concept="mesh fidelity (provenance)",
        purpose="user | default - WHICH of the two produced the effective tier. Recording it is what "
                "stops a deterministic system default being presented to the user, or stored in the "
                "approved intent, as a choice they made",
        dispatch_kwarg="mesh_fidelity_source", state_field="mesh_fidelity_source",
        corpus="qa: distinguishes user intent from a system default; not a training signal",
    ),
    ContractVar(
        concept="mesh fidelity policy version",
        purpose="the version of the three-tier default policy in force when the job was "
                "approved. Fingerprinted, so changing the default tier later "
                "cannot silently re-interpret an already-approved job - the recomputed intent stops "
                "matching and the run is refused",
        dispatch_kwarg="fidelity_policy_version",
        corpus="qa: pins the approval-time policy; not a training signal",
    ),
    ContractVar(
        concept="purpose (use case)",
        purpose="the user-declared USE CASE (structural / external_cfd / "
                "internal_cfd) - drives the boundary-role vocabulary, the "
                "compatibility gate and downstream framing; NEVER inferred from "
                "the engine (engines are physical tools)",
        intake_field="purpose", session_column="purpose",
        dispatch_kwarg="purpose", state_field="purpose",
        corpus="training: routing/plan conditioning input",
    ),
    ContractVar(
        concept="submitted geometry kind",
        purpose="what the submitted CAD represents (solid-body / fluid-domain / "
                "body-surface) - feeds the input-aware capability gate and framing",
        intake_field="input_kind", session_column="input_kind",
        dispatch_kwarg="input_kind", state_field="input_kind",
        corpus="training: routing/plan conditioning input",
    ),
    ContractVar(
        concept="task label (descriptive)",
        purpose="intake's plain-English label of geometry+task ('elbow internal "
                "flow') - the reviewer's task context (via the manifest) and the "
                "run's corpus label; NOTHING routes on it",
        intake_field="domain", session_column="domain",
        dispatch_kwarg="domain", state_field="domain",
        corpus="training: the human-readable task label of the run",
    ),
    ContractVar(
        concept="engine parameters (declared)",
        purpose="the chosen engine's OWN intake questions, answered by the "
                "user (ParamSpec keys, e.g. snappy topology) - ONE dict at "
                "every layer, never a new column per question; required at "
                "intake, defaulted at direct dispatch",
        intake_field="engine_params", session_column="engine_params",
        dispatch_kwarg="engine_params", state_field="engine_params",
        corpus="training+qa: the engine-native task declaration of the run",
    ),
    ContractVar(
        concept="intake authorization gate (engine selection + admission token)",
        purpose="the intake AUTHORIZATION gate: the confirmed engine SELECTION (no_selection → "
                "proposed_selection → confirmed_selection) plus the admission preview TOKEN it "
                "backs (canonical previewed payload + verdict + user-message revision + expiry). "
                "It STRUCTURALLY authorizes submit_requirements/confirm_dispatch - model tool "
                "arguments never do. Intake-only; not carried into the graph or dispatched - "
                "the approved snapshot is",
        session_column="intake_gate",
        corpus="qa: enforces immutable user intent at the submit/confirm boundary; not a training signal",
    ),
    ContractVar(
        concept="engine choice (user)",
        purpose="the engine the USER named or explicitly confirmed at intake - "
                "a direct user input, never inferred silently",
        intake_field="mesh_engine", session_column="mesh_engine",
        dispatch_kwarg="mesh_engine",
        corpus="training+qa: which engine the user chose",
    ),
    ContractVar(
        concept="engine choice provenance",
        purpose="whether the engine was user_direct or suggested_confirmed - "
                "audits that inferred choices are proposed, never applied - and, in the "
                "run, WHO chose it (plus dispute | system for a run the pipeline resolved): "
                "the fallback ladder moves only an engine the user did not name. It reaches "
                "the run inside the dispatched intake events (an engine_provenance event the "
                "approval appends in every data-collection mode), read once by the "
                "application at seeding",
        intake_field="engine_source", state_field="engine_source",
        corpus="qa: verifies the propose-and-confirm contract; training signal "
               "for intake's fallback behaviour; rides the intake_complete event "
               "payload and every engine_select_run event",
    ),
    ContractVar(
        concept="engine (resolved)",
        purpose="the engine that actually RUNS - resolution of dispute pin > "
                "user choice > declared-capability lookup > default; keys the "
                "builder prompt/tools/runner/validator downstream. Mid-run the fallback "
                "ladder may move it to an engine that delivers the SAME approved mesh "
                "(never a user-named or dispute engine), so the delivered engine is "
                "this field at the end of the run",
        state_field="engine",
        corpus="training+qa: engine_select_run event records chosen + source; "
               "record.json/labels.json carry it per sample",
    ),
    ContractVar(
        concept="engine fallback ladder record",
        purpose="the fallback ladder's durable record (pipeline/engine_fallback.py): the "
                "approved engine, every attempt's engine and failure class, each switch and "
                "why, the engine that built the delivered mesh, and - on a mesh failure - the "
                "one offer the run ends with; plus the MEASURED order its rungs are walked in for "
                "this geometry (order, order_source, order_recommended, order_reasons - "
                "engines/fitness.py, seeded by node_engine_select). Carried into the terminal "
                "result verbatim",
        state_field="engine_ladder",
        corpus="qa: which shapes need which rung - every engine a run tried and why it "
               "left each one",
    ),
    ContractVar(
        concept="user dispute",
        purpose="{flags, comment, of_job_id} when the user disputes a delivered "
                "mesh; triggers re-review-then-rebuild with the parent engine",
        dispatch_kwarg="user_dispute", state_field="user_dispute",
        corpus="training+qa: dispute_context event + reviewer's targeted brief",
    ),
    ContractVar(
        concept="repair directives (review re-run)",
        purpose="the directives a parked repair run's re-run plays before its rules planner - "
                "kept operations replayed, then the engineer's decisions. Empty on every run "
                "that did not resume from a repair review",
        dispatch_kwarg="repair_directives", state_field="repair_directives",
        corpus="training: the engineer's decisions are the labels the proposer learns from",
    ),
    ContractVar(
        concept="repair goal",
        purpose="the customer's three-way choice and what a repair run is FINISHING FOR: "
                "{goal: meshing|standalone|off, auto_accept_deviation_mm: float|None, "
                "auto_accept_repairs: bool}. A standalone job's deliverable is the repaired CAD "
                "and the goal's own finishing verdict - the product mesher is not involved; off "
                "('Mesh only') skips the repair check and every repair; meshing is today's run. "
                "Empty is meshing. auto_accept_repairs is the review bypass, carried only when the "
                "organisation allows it",
        dispatch_kwarg="repair_goal", state_field="repair_goal",
        corpus="training: which goal a part was repaired for, and the threshold the customer "
               "accepted - the label behind every auto-accepted package",
    ),
    ContractVar(
        concept="simplification choice",
        purpose="the customer's CAD simplification tick and the faces they marked as held and loaded, "
                "{requested: bool, faces: {held, loaded, diag_m}}, read once at approval from the stage's "
                "confirmation and carried in the dispatch, so a queued, redelivered or resumed run keeps the "
                "choice it was submitted with. Absent on a deployment with simplification off (not asked: the "
                "run never reads the stored tick behind that switch); `unread` True when the approval could not "
                "read it (the run reads it at start)",
        dispatch_kwarg="simplify", state_field="simplify_requested",
        alias_reason="one choice in the dispatch; the state splits it into simplify_requested (the tick, read "
                     "by every simplify node) and simplify_faces (the marks, read by the attempt)",
    ),
    ContractVar(
        concept="review continuation",
        purpose="true when this dispatch is a parked run's own re-run: it was not admitted "
                "again and its ending is the one charge. Transport only; nothing routes on it",
        dispatch_kwarg="review_continuation",
        corpus="",
    ),
    ContractVar(
        concept="human flag baseline findings",
        purpose="the FIRST review's per-flag determination on the parent mesh - one typed "
                "{ordinal, status, observation, explanation, measurements} per flag the user "
                "raised. Carried so the post-rebuild review compares against a recorded "
                "baseline rather than re-reading prose. Empty on a normal run",
        state_field="dispute_flag_findings",
        corpus="qa: the reviewer's own baseline per human flag",
    ),
    ContractVar(
        concept="builder flag responses",
        purpose="what the builder DECLARES it changed for each flag - {ordinal, "
                "intended_correction, change_made, affected_region, believed_addressed}. A "
                "claim, never proof: the post-rebuild review measures the result itself. "
                "Empty on a normal run",
        state_field="builder_flag_responses",
        corpus="qa: the builder's declared response per human flag",
    ),
    ContractVar(
        concept="intake event replay",
        purpose="typed intake events buffered in the API (no job exists during "
                "intake) and emitted into events.jsonl at dispatch",
        session_column="llm_metadata", dispatch_kwarg="intake_events",
        corpus="training: the intake conversation is the intake model's trajectory",
        alias_reason="column stores raw per-turn metadata; the kwarg carries "
                     "the typed subset for emission",
    ),
    ContractVar(
        concept="training sample identity",
        purpose="pre-allocated corpus sample dir for this run",
        dispatch_kwarg="sample_id",
        corpus="qa: binds job to sample; .job_id sentinel enables re-delivery reuse",
    ),
    ContractVar(
        concept="approved intake snapshot id",
        purpose="DIAGNOSTIC PROVENANCE: ties this execution to the canonical intake snapshot the "
                "user approved (agents.intake.approval). It authorizes nothing - owner/session "
                "binding was enforced at approval - carries no secret, and never influences engine "
                "behaviour. Empty for runs dispatched before the approval snapshot existed and for "
                "dispute re-runs, which inherit the parent's approved requirements",
        dispatch_kwarg="approved_snapshot_id",
        corpus="qa: joins a run to the exact user-approved configuration; not a training signal",
    ),
    ContractVar(
        concept="approved patch contract (typed, fingerprinted)",
        purpose="THE authoritative, immutable, fingerprinted set of boundaries the user approved "
                "(application.approved_patch_contract.ApprovedPatchContract). Built once at confirm "
                "time from the approval snapshot's own patches and carried verbatim through "
                "reconstruction, so the EXACT set - not merely 'some patches' - is verified at the "
                "dispatch contract and again at graph admission, before the builder. A missing, "
                "added, renamed, duplicated, merged, or re-roled boundary fails there; the engine "
                "gate then proves the delivered mesh realised it. None for a direct/internal "
                "dispatch. Never re-derived from prose, builder output, manifests, or reviewer text",
        dispatch_kwarg="approved_patch_contract",
        corpus="qa: the exact user-approved boundary contract for a run; not a training signal",
    ),
    ContractVar(
        concept="approved intent fingerprint (O-2)",
        purpose="sha256 of the COMPLETE approved execution intent - engine, purpose, input_kind, "
                "dimensionality, patches, engine_params - in the ONE canonical form the approval "
                "snapshot is fingerprinted on (agents.intake.admission_token). Set once at confirm "
                "time from the durable approved snapshot's fingerprint, carried through "
                "reconstruction into the JobRequest, and re-verified against the run's own fields at "
                "the dispatch contract and again at graph admission - so no run-determining field can "
                "drift from the approval, not just its patch subset. Empty for a direct/internal "
                "dispatch. Never re-derived from prose or manifests",
        dispatch_kwarg="approved_intent_fingerprint",
        corpus="qa: binds a run to the exact approved intent; not a training signal",
    ),
    ContractVar(
        concept="requested far-field extents",
        purpose="the user's stated per-direction domain multiples, typed at intake so the "
                "domain gate measures the approved numbers instead of parsing prose",
        intake_field="requested_extents",
        dispatch_kwarg="requested_extents", state_field="requested_extents",
        corpus="training: what the user actually asked the domain to be",
    ),
    ContractVar(
        concept="reference length",
        purpose="the metre ruler the user's extents multiply - pinned at approval so a "
                "re-plan can never change the measuring stick between attempts",
        intake_field="reference_length_m",
        dispatch_kwarg="reference_length_m", state_field="reference_length_m",
        corpus="qa: the measurement basis for every domain caveat",
    ),
    ContractVar(
        concept="flow axis",
        purpose="the declared flow direction (+x/-x/+y/-y/+z/-z) that orients the far-field "
                "box and the extent measurement - without it a +Y-flow part shipped with its "
                "wake room on X",
        intake_field="flow_axis",
        dispatch_kwarg="flow_axis", state_field="flow_axis",
        corpus="qa: the direction every domain margin is judged against",
    ),
    ContractVar(
        concept="requirements strictness",
        purpose="whether a measured near-miss on a stated requirement may deliver with the "
                "miss stated (false) or must block (true); pre-v5 approvals execute strict",
        intake_field="requirements_strict",
        dispatch_kwarg="requirements_strict", state_field="requirements_strict",
        corpus="qa: the disposition the user consented to",
    ),
)


# corpus event registry: every event type + which corpus purpose it serves
EVENT_TYPES: dict[str, str] = {
    "repair_review":      "training: a review proposal the model declined (op_id review:propose), "
                          "kept to see which defects the catalogue cannot answer",
    "planner_shadow":     "training: optional model guidance beside CAD Repair System's executed "
                          "plan on the same part (op_id "
                          "review:shadow); written once per shadow run, whichever way the repair "
                          "ended. The type name is historical - sealed corpora already carry it",
    "intake_turn":        "training: one intake conversation turn",
    "engine_provenance":  "qa: who chose the approved engine (user_direct | suggested_confirmed), "
                          "appended to the dispatched intake events by the approval in every "
                          "data-collection mode; the run reads it to decide whether the fallback "
                          "ladder may move the engine",
    "intake_complete":    "training: intake's full structured handoff (incl. "
                          "engine_source provenance)",
    "web_search":         "training+qa: the search sub-agent's query, provider, "
                          "distilled answer and usage",
    "engine_select_run":  "qa: which engine ran and WHY (user/dispute/internal/"
                          "default, or fallback: a ladder switch, with the engine it left and "
                          "the failure that moved it) plus who chose it and the ladder of "
                          "rungs - deterministic, no model",
    "geometry_admission": "qa: input-contract admission verdict - when an engine's "
                          "measured input contract (e.g. self-intersection) rejected the "
                          "geometry before any build; deterministic, no model",
    "repair_attempt":     "training+qa: what an automatic repair aimed at and what it did - the "
                          "targets triage named, the operations the kernel ran, and the lineage of "
                          "the geometry that replaced the upload; deterministic, no model",
    "repair_inspect":     "training+qa: what CAD repair inspection measured on the verified "
                          "input before admission judged it - the defect taxonomy an operator's "
                          "repair decision is later learned from; deterministic, no model",
    "simplify_inspect":   "training+qa: what CAD simplification inspection found removable in "
                          "the geometry before admission judged it - the candidates a "
                          "simplification decision is later learned from; deterministic, no model",
    "cfd_simplify_shadow": "training+qa: the CFD simplification checked in shadow after an external CFD run - each "
                           "candidate (B-rep package, mesh relaxed by feature levels) against the original: cells "
                           "saved, flow changes in the standard test flow, the verdict (application/cfd_simplify_shadow)",
    "simplify_review":    "training+qa: what the simplification reviewer (an external vision model) said "
                          "each candidate is - its role, keep or try, its confidence and why - beside the "
                          "posture it ran in; the labels a later recogniser is fitted on",
    "simplify_attempt":   "training+qa: what an automatic simplification removed, each feature's "
                          "estimated compliance change and verdict from the local simulation "
                          "check, and the lineage of the geometry it replaced - or why it was "
                          "refused; deterministic, no model",
    "planner_run":        "training: the planner LLM's system, input, raw "
                          "response, parsed plan and usage",
    "builder_attempt":    "training: the builder's full trajectory per attempt",
    "builder_truncation_recovery":
                          "qa: context-pruning interventions during a build",
    "executor_run":       "qa: ground-truth mesh outcome (success, quality, logs)",
    "classifier_run":     "training: failure-classification input/output",
    "reviewer_run":       "training: the reviewer's visual trajectory + verdict",
    "final_result_built": "qa: the durable final_result facts + the message "
                          "rendered from them (deterministic, no model call)",
    "dispute_context":    "qa: provenance of dispute rebuilds (parent, flags)",
}


# PipelineState intent registry: every field, its purpose. The suite parses
# graph.PipelineState and requires EXACT name agreement - a field added there
# without a registered purpose (or vice versa) fails. Supersedes count-only
# drift tripwires with named intent.
STATE_FIELDS: dict[str, str] = {
    "schema_version":        "state schema version stamped by the worker (STATE_SCHEMA_VERSION)",
    "engine":                "the RESOLVED engine that runs (see 'engine (resolved)' above)",
    "engine_source":         "who chose the engine: user_direct | suggested_confirmed | dispute | "
                             "system (see 'engine choice provenance'); gates the fallback ladder",
    "engine_ladder":         "the fallback ladder's record: the measured rung order, attempts, "
                             "switches, the closing offer (see 'engine fallback ladder record')",
    "messages":              "LangGraph message accumulator for the intake node",
    "job_id":                "job identity (see contract)",
    "user_id":               "owner identity (see contract; alias of owner_id)",
    "session_id":            "session identity (see contract)",
    "geometry":              "verified input geometry handle (see contract)",
    "repair_status":         "what CAD repair inspection concluded about the verified input "
                             "(RepairStatus); evidence for the operator and the corpus, never "
                             "a decision, and never a reason to move the geometry",
    "repair_report":         "the typed RepairResult payload behind repair_status: defects, "
                             "measurements and the inspect operation that produced them",
    "simplify_status":       "what CAD simplification inspection concluded about the geometry "
                             "on its way to admission (SimplifyStatus); evidence, never a "
                             "decision, and never a reason to move the geometry",
    "simplify_report":       "the typed SimplifyResult payload behind simplify_status: each "
                             "removable feature, its size and its estimated mesh cost",
    "repair_attempt":        "whether the run repaired its own geometry, what it aimed at and "
                             "what it did - or why it declined; a decline leaves the run on the "
                             "customer's own file",
    "repair_review_candidates": "review items the repair node minted for defects it left to a "
                             "person; empty unless per-defect review is enabled - the terminal "
                             "path persists them, the node writes nothing",
    "repair_review_truncated": "how many review items the mint cap dropped, so the review says "
                             "it shows the largest of a larger number; 0 unless the part had "
                             "more unsure defects than the cap",
    "repair_directives":     "the repair directives a parked run's re-run plays before its rules "
                             "planner: kept operations replayed, then the engineer's decisions; "
                             "empty unless the run resumed from a repair review",
    "repair_handback":       "the ONE handback a MESH-2 refusal bought: the faces the mesher "
                             "named, the scoped repair's outcome, whether it committed, its "
                             "report reference and the machine the failing attempt ran on "
                             "(copied, never chosen). Also the latch - non-empty means this job "
                             "has had its one handback. STATE ONLY: no dispatch argument, "
                             "because no caller asks for a handback; the mesher's own refusal "
                             "is the only thing that can ask for one",
    "repair_directive_outcomes": "what became of each engineer directive a re-run played "
                             "(kept, rolled_back, unplayable, not_reached) for the terminal "
                             "path to write back onto the review items; empty otherwise",
    "repair_goal":           "what this run is FINISHING FOR, as it was asked (see 'repair goal'): "
                             "{goal: meshing|standalone|off, auto_accept_deviation_mm, "
                             "auto_accept_repairs}; empty is 'Repair + mesh', today's run",
    "repair_review_wait":    "true when the repair waits for a person: a change past the "
                             "auto-accept threshold on a run without the review bypass. The run "
                             "ends after the repair node and parks in pending_review",
    "repair_delivery":       "a STANDALONE repair job's ending (pipeline/repair_deliver.py): the "
                             "outcome word, the goal's finishing verdict, and the repaired file "
                             "the terminal path hands back; empty on every meshing run",
    "repair_lineage":        "which upload a promoted repair replaced, and the engine the "
                             "replacement was proved to stage for; empty unless repaired "
                             "geometry became the geometry this run meshes",
    "simplify_attempt":      "whether the run simplified its own geometry, which features it "
                             "kept and what the simulation check estimated - or why it declined; "
                             "a decline leaves the run on the geometry it had",
    "simplify_lineage":      "which geometry a promoted simplification replaced (the upload or the "
                             "repaired part), the features removed and the estimated change; "
                             "empty unless simplified geometry became the geometry this run meshes. "
                             "`reverted` marks a run whose simplified part failed and went back to the "
                             "geometry it replaced for one more mesh (pipeline/simplify_revert.py) - "
                             "also the latch that holds it to one",
    "simplify_requested":    "the customer's per-run opt-in to CAD simplification, as confirmed on the "
                             "FEA form; simplification runs only when this AND the deployment switch "
                             "are on",
    "simplify_faces":        "the faces the customer marked as held and loaded for CAD simplification "
                             "(face-map picks and the part's diagonal in metres); the check solves under "
                             "them, else under its standard test load; with `noted` (and `noted_diag_m`), "
                             "the faces picked with a note, whose features are kept; `noted_lost` "
                             "when one could not be placed, and the simplification refuses "
                             "(`noted_unread` too when the picks could not be read at all); "
                             "`choice_unread` when the stored choice could not be read at all (not "
                             "simplified, and said)",
    "domain":                "descriptive task label (see contract)",
    "engine_params":         "engine-native declared parameters (see contract)",
    "openfoam_workspace":    "the attempt workspace directory the builder/executor share",
    "executor_failed_gate":  "the declared gate key that rejected the mesh (drives classification)",
    "executor_failure_cause": "WHAT the failed gate says failed (contracts.failure_cause): names "
                              "the cause in the user's message and lets the retry policy skip "
                              "attempts that cannot change it",
    "executor_failure_facts": "the plain facts behind that cause (names, counts, measured vs "
                              "limit) the user's sentence is built from",
    "geometry_unsuitable_reason": "node_geometry_admission's reject reason: the input surface is "
                                  "unmeshable for the engine (e.g. self-intersecting) - routes to "
                                  "the executor short-circuit and the outcome turn",
    "fea_connection":        "how an FEA assembly's parts are joined - bonded or contact - as the user "
                             "confirmed it on the stage (stored confirmation); '' for anything else",
    "fea_gap_joins":         "whether an FEA assembly's parts that face each other across a small gap are "
                             "joined there (PLAN-fea-18), as confirmed on the stage; True unless switched off",
    "fea_pairs":             "an FEA assembly's single pairs as the user set them on the stage, by pair key "
                             "(Part_1|Part_3): each pair's type (bonded / contact / off) and an overlap's owner "
                             "(PLAN-fea-19/20); {} when every pair follows the rule",
    "fea_plan_choice":       "PLAN-fea-22's size choice as confirmed on the stage: 'quicker' (sized to the standard "
                             "mesh job) or 'full' (the full-rules mesh); '' when none was picked - the run takes the "
                             "recommended one itself, and says so",
    "fea_plans_object":      "PLAN-fea-22: where the stage kept the plans it made (engines/fea_plan_options.PLANS_FILE); "
                             "the run reuses them when made for its staged solid and code",
    "part_matches":          "the user's words about particular parts tied to the parts before approval (NOTE-4, the "
                             "request card's checklist), with the parts the user picked; None when there was none "
                             "for the notes as they stand - the route then reads the notes itself",
    "fea_mesh_as":           "an FEA part meshed as a shell (its mid-surface, plate elements) only when the user's "
                             "words asked for one, else a solid, as settled at Proceed (SHSTAGE-5); 'mixed' only "
                             "from a confirmation stored before it left the stage; 'solid' when nothing says",
    "fea_shell_elements":    "a shell's elements as the user clicked them on the stage's shell line (SHSTAGE-8): "
                             "'quads' or 'triangles', the last word on that one field (STD-4); '' when the control "
                             "was left as it started - the notes and settings then decide",
    "fea_shell_thickness_mm": "a surface file's wall thickness in millimetres, read from the user's words and "
                              "settled on the stage at Proceed (SURF-4); None when none was given - the shell is "
                              "then delivered with its thickness not set",
    "flow_topology":         "internal/external flow regime DERIVED from the purpose - a neutral "
                             "fact read by the executor/runners, NOT an engine-native param",
    "up_axis":               "which way is up in the file, as confirmed on the stage (+z, -y, ...): the "
                             "ground is laid under it (INS-9); '' = +z up",
    "leak_closing":          "the leak size the user confirmed on the stage (INS-8): every leak of the "
                             "surface up to it is closed for the mesh by each route's staging; None = as drawn",
    "cfd_wrap":              "the CFD wrap rung (LAD-cfd-5, pipeline/cfd_wrap): whether the run meshes a "
                             "wrapped copy of the surface after every engine failed on it as drawn, on "
                             "which engine, from which attempt; {} = never on it",
    "requested_extents":     "typed per-direction far-field multiples the user stated (contract)",
    "reference_length_m":    "the metre ruler the extents multiply, pinned at approval (contract)",
    "requirements_strict":   "whether near-misses block (true) or deliver with the miss stated",
    "flow_axis":             "declared flow direction orienting the far-field box and its "
                             "measurement (contract)",
    "requirement_caveats":   "machine-measured requirement near-misses for the current attempt "
                             "(executor-owned; the delivery surfaces state them verbatim)",
    "resolution_ladder":     "the resolution ladder's rung for the current attempt, its engine and the "
                             "measured shortfall it answers (engines/resolution_policy, LAD-cfd-1/2)",
    "sound_attempts":        "every sound mesh the run built (attempt, workspace, engine, parameters, "
                             "notes); a later broken attempt never throws one away (LAD-cfd-3)",
    "executor_output":       "executor stdout/diagnostics for the classifier and reviewer",
    "executor_success":      "ground-truth mesh gate: did the executor validate a mesh",
    "mesh_manifest":         "the engine's manifest of the built mesh (reviewer navigation, quality)",
    "reviewer_result":       "reviewer raw result blob",
    "reviewer_verdict":      "PASS/FAIL verdict driving delivery vs retry",
    "reviewer_feedback":     "reviewer's targeted feedback for the next attempt",
    "reviewer_patch_checks": "reviewer per-patch check results",
    "reviewer_axis_findings": "canonical typed LIST (F-8): one entry per composed rubric axis {axis_key, owner, passed, finding, evidence_ids, attempt}; classifier extracts failing axes where passed is False",
    "reviewer_rebuild_required": "reviewer judged the approach wrong -> builder rebuilds from scratch",
    "reviewer_tool_calls":   "accumulated reviewer tool-call records (capture + limits)",
    "agent_run_records":     "append-only canonical agent accountability history; one "
                             "sanitized run record per agent invocation, never read as "
                             "the CURRENT attempt's verdict, progress or deficits",
    "classifier_result":     "failure classification driving the retry brief",
    "retry_count":           "attempt counter for retry budget and capture grouping",
    "builder_mode":          "initial vs retry build behaviour switch",
    "outcome_message":       "application pre-composed user-facing message (domain-gate "
                             "rejection / blameless system-failure note); never model prose",
    "solvability_failed":    "cheap solvability gate outcome (deterministic guardrail)",
    "api_failure":           "provider failure marker for honest failure taxonomy",
    "infra_retry_count":     "transient-infra replay counter: same mesh attempt re-run after a provider/dependency brownout (node_infra_retry)",
    "guard_replay_count":    "guard-clock replay counter (docs/RULES.md TIME-3): the same mesh attempt re-run after a guard clock stopped it (node_guard_replay); past work_limits.GUARD_REPLAYS the run ends as ran out of time",
    "review_rerun_count":    "reviews of the same validated mesh started again after one ended without a verdict (node_review_retry); not a mesh attempt - reset to 0 by every builder attempt, because it counts reviews of ONE mesh",
    "request_txt":           "user requirements (see contract)",
    "review_brief_txt":      "acceptance criteria (see contract)",
    "user_notes":            "the user's own notes, verbatim (see contract)",
    "meshing_standard":      "the team's meshing standard from settings (see contract)",
    "intake_patches":        "patch contract (see contract)",
    "dimensionality":        "dimensionality (see contract)",
    "purpose":               "purpose / use case (see contract)",
    "input_kind":            "submitted geometry kind (see contract)",
    "requested_mesh_fidelity": "the mesh-detail tier the USER chose (draft/standard/max), or None when they never stated one - omission is never a user selection",
    "effective_mesh_fidelity": "the deterministic operational tier actually used (draft/standard/max); soft engine-owned authoring input only, never a gate or a cell target",
    "mesh_fidelity_source":    "user | default - which of the two produced the effective tier, so a system default is never presented as a user choice",
    "builder_noop_count":    "no-op builder rounds counter (retry-storm guard)",
    "builder_stop":          "the Builder's declared stop (driver_run.STOP_*): it built nothing because "
                             "another attempt cannot change the outcome (a review retry that wrote the "
                             "rejected case again); the graph ends on the verdict already reached",
    "review_history":        "the run's concluded reviews, one per reviewed mesh (attempt, workspace, "
                             "evidence identity, verdict, judged findings, the engine and engine "
                             "parameters that built it); append-only, so an identical mesh keeps "
                             "its review and the best valid mesh is delivered under its own engine",
    "builder_deadline_epoch": "aggregate Builder wall-clock deadline (epoch) across ALL attempts of one run (B-4); set once, carried, never reset",
    "pipeline_deadline_epoch": "TOP-LEVEL pipeline wall-clock deadline (epoch) for the WHOLE job (O-4, from the durable pipeline_deadline_at anchored once at execution start); child budgets cap at what remains; never reset",
    "execution_generation":  "O-3 durable execution generation owning this run; side effects namespace on it (workspace generation_<g>/, artifact binding) so a superseded generation never clobbers the current one",
    "agent_model_configs":   "model/temperature provenance per agent for the corpus record",
    "user_dispute":          "user dispute (see contract)",
    "dispute_flag_findings":  "first-review per-flag baseline (see contract)",
    "builder_flag_responses": "builder per-flag declared response (see contract)",
}


# mesh-manifest key registry: the schema-2.1 contract written ONCE by
# openfoam/manifest.write_manifest and consumed by the executor (validation),
# reviewer (context + navigation), viewer endpoints, worker (dispute seeding)
# and exporter. Dot-paths; a trailing ".*" marks a dynamic mapping keyed by
# patch/criterion names. The suite enforces BOTH directions: every emitted
# path is registered, and every key any consumer reads must be one the writer
# actually emits - ghost reads and dead registry rows both fail.
MANIFEST_KEYS: dict[str, str] = {
    "schema_version":        "manifest schema version (2.1)",
    "mesh_mode":             "engine that built the mesh (dispute rebuilds pin to it)",
    "mesh_written":          "polyMesh owner file exists - the mesh physically exists",
    "cell_count":            "executor-measured cell total (executor-only concept)",
    "mesh_units":            "length unit for every coordinate in the manifest/viewer",
    "engine_params":         "declared engine-native params the mesh was built under",
    "engine_params.*":       "one entry per ParamSpec key of the engine",
    "flow_topology":         "internal/external flow regime the mesh was built for (neutral "
                             "purpose-derived fact; dispute rebuilds recover it from here)",
    "domain":                "declared domain label at build time (reviewer context)",
    "quality_criteria":      "evidence-backed report card (see children)",
    "quality_criteria.engine": "engine whose criteria registry was applied",
    "quality_criteria.production_grade": "all gating criteria passed (None = not evaluable)",
    "quality_criteria.criteria": "per-criterion rows: key/label/gating/ok_when/"
                                 "measured/passed/rationale/evidence_url",
    "geometry":              "measured + requested extents (see children)",
    "geometry.box_xmin":     "actual meshed extent (octree-padded) - info/reference",
    "geometry.box_xmax":     "actual meshed extent",
    "geometry.box_ymin":     "actual meshed extent",
    "geometry.box_ymax":     "actual meshed extent",
    "geometry.box_zmin":     "actual meshed extent",
    "geometry.box_zmax":     "actual meshed extent",
    "geometry.domain_box":   "REQUESTED far-field box - what the A1 extent gate measures",
    "geometry.symmetry_faces": "the box faces that are symmetry planes, [{patch, axis, side}] "
                               "(a half model's cut; a slab's two sweep ends) - they lie on "
                               "the body by design, so the extent gate owes them no margin",
    "geometry.reference_length": "the ruler the extent gate divides by: the USER's stated "
                                 "reference length in metres, else the streamwise body extent",
    "geometry.reference_length_source": "user_stated | body_streamwise_extent - which of the "
                                        "two the ruler is, named so a rejection is actionable",
    "geometry.body_box":     "body bounding box - reviewer scale guidance + viewer",
    "geometry.chord":        "streamwise body extent - unit of 'Nc upstream' requests",
    "patches":               "patch → entity list (engine bookkeeping)",
    "patches.*":             "entities per patch name",
    "patch_types":           "patch → role (wall/inlet/outlet/farfield/symmetry/empty)",
    "patch_types.*":         "role per patch name",
    "patch_face_counts":     "patch → boundary face count (contract validation)",
    "patch_face_counts.*":   "face count per patch name",
    "quality":               "engine quality probe (opaque engine dict: fatal, "
                             "skew_fraction, max_non_ortho, layer_coverage, cells, regions…)",
    "quality.*":             "engine-specific quality metrics",
    "mesh_paths":            "deliverable file paths (see children)",
    "mesh_paths.surface":    "surface preview mesh path",
    "mesh_paths.volume":     "volume mesh path (foamToVTK export)",
    "inspection_regions":    "system-derived slice/nearwall windows the reviewer steps through",
    "inspection_regions.name":     "region identifier the reviewer calls inspect_region with",
    "inspection_regions.kind":     "slice | nearwall",
    "inspection_regions.normal":   "slice plane normal",
    "inspection_regions.origin":   "slice origin (body centre)",
    "inspection_regions.clip_box": "clip extents framing the region",
    "validation":            "uniform structural-validity summary (see children)",
    "validation.has_wall":   "a wall patch exists",
    "validation.has_inflow": "inlet or farfield exists",
    "validation.has_outflow": "outlet or farfield exists",
    "validation.patch_validation": "patch → has faces (dynamic per patch name)",
    "validation.patch_validation.*": "per-patch face presence",
    "validation.body_has_faces": "the wall/body actually has boundary faces",
    "validation.volume_exists":  "polyMesh owner exists (volume mesh present)",
    "validation.warnings":   "non-fatal validity notes",
}


def dispatch_kwargs() -> set[str]:
    return {v.dispatch_kwarg for v in CONTRACT if v.dispatch_kwarg}


def session_columns() -> set[str]:
    return {v.session_column for v in CONTRACT if v.session_column}
