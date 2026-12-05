# Responsibility: Define the single state object every LangGraph node reads from and writes to.
# Boundaries: a typed dict of the run's facts.
# Collaborates with: pipeline/data_contract.py, which declares each field's meaning and consumers.
from __future__ import annotations

import operator
from typing import Annotated

from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

from meshpipeline.contracts.geometry_source import GeometryState

# Bump whenever PipelineState's SHAPE changes (a field added/removed/repurposed). The
# worker namespaces each job's LangGraph checkpoint by this version
# (thread_id = "<job_id>:s<version>"), so a redelivery after a deploy that changed the
# schema starts FRESH instead of resuming an incompatible checkpoint - the single biggest
# production-incident source for agent systems (state management).
STATE_SCHEMA_VERSION = 19  # v19: `simplify_faces` - the faces the customer marked as held and
                           # loaded for CAD simplification, as confirmed on the FEA form; the
                           # check solves under them. Carries every v18 field.
                           # v18: `simplify_attempt` + `simplify_lineage` - whether the run
                           # defeatured its own geometry behind CAD_SIMPLIFY_ENABLED, what it kept
                           # and what the simulation check estimated, or why it did not
                           # (pipeline/simplify_attempt.py); and, when simplified geometry
                           # REPLACED the geometry the run had, which bytes it replaced
                           # (pipeline/simplify_promote.py); and `simplify_requested`, the
                           # customer's per-run opt-in. Carries every v17 field.
                           # v17: `simplify_status` + `simplify_report` - what CAD simplification
                           # inspection found removable in the geometry on its way to admission
                           # (pipeline/simplify_inspect.py). Diagnostics: neither field moves
                           # geometry. Carries every v16 field.
                           # v16: `repair_handback` - the ONE scoped repair a MESH-2 refusal
                           # bought (the faces the mesher named, what the repair did, whether it
                           # committed, and the machine the failing attempt ran on), which is also
                           # the latch that holds a job to one handback ever
                           # (pipeline/repair_handback.py). Also, from the same unreleased
                           # branch, `repair_goal` + `repair_delivery` - what a run is finishing
                           # for and a standalone repair job's ending (pipeline/repair_goal.py,
                           # pipeline/repair_deliver.py). Carries every v15 field.
                           # v15: `repair_attempt` - whether the run repaired its own geometry,
                           # what it aimed at and what it did, or why it did not
                           # (pipeline/repair_attempt.py). Carries every v14 field.
                           # v14: `repair_lineage` - when repaired geometry REPLACED the approved
                           # upload as the geometry this run meshes, which bytes it replaced
                           # (pipeline/repair_promote.py). `geometry` always names what is being
                           # meshed; this says what it used to be. Carries every v13 field.
                           # v13: `repair_status` + `repair_report` - what CAD repair inspection
                           # said about the verified input on the way into the mesh run
                           # (node_repair_inspect). Diagnostics: neither field moves geometry.
                           # Carries every v12 field.
                           # v12: `review_rerun_count` - reviews of the same validated mesh started
                           # again after one ended without a verdict (node_review_retry).
                           # Carries every v11 field.
                           # v11: `engine_source` + `engine_ladder` - who chose the engine, and
                           # the fallback ladder's record (every attempt's engine, each switch,
                           # the offer a run ends with). Carries every v10 field.
                           # v10: `executor_failure_cause` + `executor_failure_facts` - WHAT the
                           # failed gate says failed, typed, so the user is told the cause and the
                           # retry policy skips what a retry cannot change.
                           # v9: `dispute_flag_findings` + `builder_flag_responses` - the
                           # typed per-flag round trip for a human dispute.
                           # v7: reviewer emits `reviewer_axis_findings` (canonical typed LIST,
                           # + `reviewer_rebuild_required`; executor records
                           # `executor_failed_gate`; classifier routes on these DECLARED signals.
                           # v8: `agent_run_records` - the canonical append-only accountability
                           # history, one sanitized record per agent invocation. There is no v7
                           # reader and no migration: a redelivery after this deploy finds no
                           # checkpoint at :s8 and starts fresh, which is the designed behaviour.


class PipelineState(TypedDict):
    schema_version: int   # stamped by the worker; see STATE_SCHEMA_VERSION
    engine:   str         # mesh engine chosen pre-job by node_engine_select; moved only by
                          # node_engine_fallback, to an engine delivering the same approved mesh
    # WHO CHOSE THE ENGINE: user_direct | suggested_confirmed | dispute | system. Seeded by the
    # application; decides whether the fallback ladder may move the run on its own.
    engine_source: str
    # THE FALLBACK LADDER'S RECORD (pipeline/engine_fallback.py): the approved engine, every
    # attempt's engine and failure class, each switch and why, and the run's closing offer.
    engine_ladder: dict
    messages: Annotated[list, add_messages]
    job_id:   str
    user_id:  str

    session_id:        str

    # The VERIFIED source for this run, as MaterializedGeometry.to_state(): the durable
    # reference plus the local path this process materialised it to. The path is an
    # execution handle, never identity - a resumed process re-materialises rather than
    # trusting a path serialised by whichever container ran the previous node.
    geometry: GeometryState

    # WHAT CAD REPAIR INSPECTION SAW on the way in (pipeline/repair_inspect.py), before the
    # admission gate judged anything: a RepairStatus value and the typed RepairResult payload.
    # Diagnostics only - no reader may treat either as a decision, and neither moves `geometry`.
    repair_status: str
    repair_report: dict
    # WHAT CAD SIMPLIFICATION INSPECTION FOUND (pipeline/simplify_inspect.py), after repair and
    # before admission: a SimplifyStatus value and the typed SimplifyResult payload - the features a
    # simplification could remove and what each costs the mesher. Diagnostics only, like the two
    # repair fields above: no reader may treat either as a decision, and neither moves `geometry`.
    simplify_status: str
    simplify_report: dict
    # WHETHER THE RUN FIXED ITS OWN GEOMETRY (pipeline/repair_attempt.py), and either what it did -
    # the route, the targets, the operations - or why it declined. `attempted: False` is the
    # ordinary case and is never an error: every refusal on that path leaves the run on the file
    # the customer sent, which is the same outcome as not having tried.
    #   repair_status     "repaired" unless the report's DEFECTS include an error or fatal entry
    #                     (status_for, cad/repair/conservative.py). It checks no caps and ignores
    #                     warnings, so warnings left behind still read "repaired" - NOT a statement
    #                     that the run succeeded; read `resolved` for that. Distinct from the
    #                     top-level `repair_status`, the inspection's verdict on the customer's file.
    #   resolved          taken from the loop: complete scan, no error defects, nothing left at a
    #                     fingerprint a failed attempt targeted. Absent in the report reads False.
    #   operations        every operation the loop TRIED, in order, each with its targets, verdict
    #                     (kept / rolled_back / failed), reason, the basis on which its target's fate
    #                     was judged (kernel history or a geometric inference), its own evidence and
    #                     the measured before/after. Attempts, not successes: a rolled-back operation
    #                     is the evidence an operator wants and the training example a later model
    #                     planner needs.
    #   stopped_because   why the loop ended - resolved, no_candidate, op_budget, time_budget,
    #                     stalled, scan_incomplete, unmeshable, and the region-scoped driver's two endings,
    #                     escalated and regions_exhausted (cad/repair/region_loop.py). NOT
    #                     inferable from the geometry: a run that cleared every error and one that
    #                     ran out of operations leave the same shape. KEEP THIS LIST AND
    #                     pipeline/repair_receipt.py's `_STOPPED` IN STEP - a reason missing there
    #                     prints a blank row, and one missing here misleads the next reader.
    #   refusals          what was deliberately not attempted, and why. The paired rims of a missing
    #                     bore wall are the case this exists for.
    #   defects_remaining the located defects LEFT after the repair, so nothing reads "repaired" next
    #                     to the list the file arrived with.
    repair_attempt: dict
    # REVIEW ITEMS THE REPAIR NODE MINTED for defects it left to a person (application/
    # repair_review_minting.py): plain dicts, empty unless CAD_REPAIR_REVIEW_ENABLED. The node mints;
    # the terminal path persists them.
    repair_review_candidates: list[dict]
    # HOW MANY UNSURE DEFECTS THE MINT CAP DROPPED (application/repair_review_minting.MINT_CAP):
    # absent or 0 unless the part had more than the cap. Declared, or the graph drops it between
    # the node and the terminal path - and the review would present a capped queue as the part.
    repair_review_truncated: int
    # DIRECTIVES A PARKED RUN'S RE-RUN PLAYS FIRST (cad/repair/directives.py): the kept operations
    # replayed, then the engineer's decisions. Empty on every run that did not resume from a park.
    repair_directives: list[dict]
    # WHAT THIS RUN IS FINISHING FOR, as the job was dispatched asking for it (pipeline/
    # repair_goal.py): {"goal": "meshing"|"standalone"|"off", "auto_accept_deviation_mm":
    # float|None, "auto_accept_repairs": bool}. Empty on every run that declared none - which is
    # byte-for-byte today's run ("Repair + mesh").
    repair_goal: dict
    # TRUE WHEN THE REPAIR WAITS FOR A PERSON (CRS v5 beta): a change past the auto-accept
    # threshold on a run without the review bypass. The graph ends the run after the repair node
    # and the terminal path parks it in pending_review with the changes as review items.
    repair_review_wait: bool
    # A STANDALONE REPAIR JOB'S ENDING (pipeline/repair_deliver.py): the outcome word, the goal's
    # finishing verdict, and the repaired file the orchestrator's terminal path hands back. Must be
    # declared, or the graph drops it between that node and the delivery it names. Empty on a
    # meshing run.
    repair_delivery: dict
    # WHAT BECAME OF EACH ENGINEER DIRECTIVE THIS RUN PLAYED ([{item_id, source, outcome, reason}],
    # only those with an item): the terminal path writes them back onto their items. Must be
    # declared, or the graph drops it between the node and the terminal path.
    repair_directive_outcomes: list[dict]
    # SET ONLY WHEN A REPAIR WAS PROMOTED (pipeline/repair_promote.py): the identity of the
    # original upload this run stopped meshing, the repaired bytes that replaced it, and the
    # engine the replacement was proved to stage for. Empty on every run that meshed what the
    # customer sent, which is most of them. `geometry` is always what IS being meshed - no reader
    # has to choose between two candidates - and this is the record of what it was before.
    repair_lineage: dict
    # THE ONE HANDBACK THIS JOB GOT, and the latch that holds it to one (pipeline/
    # repair_handback.py). The FEA ladder's MESH-2 refusal names the faces the mesh failed at that
    # a geometry check had already flagged; this records those faces, the scoped repair's outcome,
    # whether it committed, a reference to its report and THE MACHINE THE FAILING ATTEMPT RAN ON -
    # copied, never chosen, so the handback's re-mesh cannot buy a bigger machine. Non-empty the
    # moment the node runs, including when it refused, because an empty dict is what
    # `route_after_executor` reads as "no handback yet". Empty on every job that never saw MESH-2.
    repair_handback: dict
    # WHETHER THE RUN SIMPLIFIED ITS OWN GEOMETRY (pipeline/simplify_attempt.py): `attempted: False`
    # with the outcome and reason it declined (off is the ordinary case), or what it removed, each
    # feature's estimated compliance change and verdict, and what the package spends of the budget.
    # A decline leaves the run on the geometry it had.
    simplify_attempt: dict
    # SET ONLY WHEN A SIMPLIFICATION WAS PROMOTED (pipeline/simplify_promote.py): the identity of
    # the geometry it replaced (the upload, or the repaired part - `repair_lineage` is then kept
    # beside it, so the run carries both), the simplified bytes, the features removed and the
    # estimated change.
    simplify_lineage: dict
    # THE CUSTOMER'S OWN CHOICE for this run ("Simplify for faster solves" on the FEA form), as the
    # dispatch froze it at approval (JobRequest.simplify, application/pipeline_run.py). A dispatch
    # without it was approved by an API with simplification off (or older): not asked - the stored tick
    # is never read behind that switch. Only one marked `unread` (approval could not read the store) reads
    # application/geometry_confirmation.confirmed_simplify_choice at run start. True when they ticked it and the run is
    # structural; a ticked dispatch reaching a worker whose switch is off stays True, so the attempt
    # declines as `off` and the card says simplification is not available there.
    simplify_requested: bool
    # THE SUPPORTS AND LOADS the customer marked for simplification on the FEA form: {"held": [pick],
    # "loaded": [pick], "diag_m": float}, each pick the face map's {id, label, sig} (application/
    # geometry_confirmation.confirmed_simplify_choice). {} when none were marked: the check then uses its
    # standard test load and says so. `noted` [{id, sig}] and `noted_diag_m`: the faces picked with the user's own
    # notes (NOTE-17, application/pipeline_run._with_noted_faces) and the diagonal they were read against - never a
    # load, only kept: no feature on or next to one is removed. `noted_lost` True: a face picked in the notes could
    # not be placed, and the simplification refuses (cad/simplify/simplify.simplify_step_file) - with `noted_unread`
    # True too when the face map could not be read at all (read again first): refusal `noted_unread`; so it does over any
    # mark or noted face stored without what places it (its size or its face: refusal `marks_unplaced`).
    # `{"choice_unread": True}` with simplify_requested False: the stored choice could not be read at approval nor at
    # run start - not simplified, and the card says the choice could not be read (pipeline/simplify_result).
    simplify_faces: dict

    domain:     str
    engine_params: dict   # engine-NATIVE declared params (ParamSpec answers; see data_contract)

    openfoam_workspace:  str

    executor_output:    str
    executor_success:   bool
    executor_failed_gate: str          # the DECLARED gate key that rejected (classifier routes on it)
    executor_failure_cause: str        # contracts.failure_cause value: what that gate says failed
    executor_failure_facts: dict       # the plain facts the user's sentence is built from
    geometry_unsuitable_reason: str    # node_geometry_admission's reject reason (unmeshable input)
    flow_topology:      str            # "internal"/"external"/"" - DERIVED from purpose (neutral fact, NOT an engine_param)
    up_axis:            str            # INS-9: which way is up, as confirmed on the stage ("+z", "-y", ...); "" = +z
    leak_closing:       dict | None    # INS-8: {"close_up_to_m", "rule"} as confirmed on the stage; None = the surface as drawn
    cfd_wrap:           dict           # LAD-cfd-5: the wrap rung's record (tried, engine, attempt, after); {} = never on it
    fea_connection:     str            # an FEA assembly: "bonded" | "contact", as confirmed on the stage ("" otherwise)
    fea_gap_joins:      bool           # an FEA assembly: parts across a small gap joined there (PLAN-fea-18); True unless switched off
    fea_pairs:          dict           # an FEA assembly: the single pairs set on the stage, by pair key (PLAN-fea-19/20); {} = the rule
    fea_plan_choice:    str            # PLAN-fea-22: "full" | "quicker", the size the user picked on the stage ("" when none: the run takes the recommended one)
    fea_plans_object:   str            # PLAN-fea-22: the object key of the plans the stage kept for the run ("" when none)
    part_matches:       dict | None    # NOTE-4: the notes tied to parts before approval, as the user left it; None = read at run time
    fea_mesh_as:        str            # an FEA part: "shell" only when the user's words asked for one, else "solid" (SHSTAGE-5); "mixed" from older confirmations
    fea_shell_elements: str            # a shell's elements clicked on the stage: "quads" | "triangles" | "" (no click: notes and settings decide, STD-4)
    fea_shell_thickness_mm: float | None   # a surface file's wall thickness (mm) as settled on the stage from the user's words (SURF-4); None = none given
    mesh_manifest:      dict
    reviewer_result:         str
    reviewer_verdict:        str
    reviewer_feedback:       str
    reviewer_patch_checks:   dict
    reviewer_axis_findings: list # canonical typed list: one entry per composed rubric axis
                                       # {axis_key, owner, passed, finding, evidence_ids, attempt}
    reviewer_rebuild_required: bool    # reviewer says the APPROACH is wrong -> rebuild, not retry
    reviewer_tool_calls: Annotated[list, operator.add]

    # CANONICAL ACCOUNTABILITY HISTORY (v8). One sanitized AgentRunRecord per agent invocation,
    # appended - never replaced. It is HISTORY: no reader may take a previous attempt's verdict,
    # progress, eligibility deficits, evidence delta or loop tally as the current ones. The
    # current attempt's facts come from the current invocation, which builds its state fresh.
    agent_run_records: Annotated[list, operator.add]

    classifier_result: dict
    retry_count:       int
    builder_mode:      str

    outcome_message: str

    solvability_failed: bool

    api_failure: str

    # TRANSIENT-infra replays consumed (builder attempts killed by a provider/dependency
    # brownout and re-run by node_infra_retry). Distinct from retry_count: an infra replay
    # re-runs the SAME mesh attempt number - it is not a new mesh attempt.
    infra_retry_count: int

    # GUARD-CLOCK replays consumed (docs/RULES.md TIME-3): an attempt a guard clock stopped is run
    # again as the same attempt (node_guard_replay), at most work_limits.GUARD_REPLAYS times; past
    # that the run ends as "ran out of time". Not a mesh attempt, and never a lever or a switch.
    guard_replay_count: int

    # Reviews started again on the SAME validated mesh after one ended without a verdict
    # (node_review_retry). Not a mesh attempt: retry_count is untouched and nothing is rebuilt.
    review_rerun_count: int

    request_txt:      str
    review_brief_txt: str

    intake_patches:   list
    dimensionality:   str
    purpose:          str
    input_kind:       str
    # MESH DETAIL PREFERENCE (enums.MeshFidelity: draft|standard|max). Approved intent,
    # seeded by the application and never inferred from request_txt; no node may rewrite it.
    # `requested` is None when the user never stated one - omission is not a user selection.
    requested_mesh_fidelity: str | None
    effective_mesh_fidelity: str
    mesh_fidelity_source:    str
    # THE TYPED DOMAIN REQUEST (approved intent v5): per-direction far-field multiples, the
    # metre ruler they multiply, and whether near-misses may deliver with the miss stated.
    # Seeded by the application from the approval; no node may rewrite any of them - the
    # domain gate MEASURES against these, never against prose or a re-plan's opinion.
    requested_extents:  dict | None
    reference_length_m: float | None
    requirements_strict: bool
    # the DECLARED flow direction (+x/-x/+y/-y/+z/-z, None = never stated -> legacy
    # assume-X): orients the far-field box AND the extent measurement, so the wake room
    # can never again be built or checked on the wrong side of the part
    flow_axis: str | None
    # machine-measured requirement near-misses for the CURRENT attempt (executor-owned;
    # empty means fully conforming). Deterministic code authors these; no agent may.
    requirement_caveats: list
    # THE USER'S OWN NOTES (contracts/user_notes): their words exactly as typed, seeded by the
    # application from the approval and never rewritten by a node. Every route's AI steps read
    # them and answer per requirement; the result says what became of each.
    user_notes: list
    # THE TEAM'S MESHING STANDARD (engines/meshing_standard, STD-1..3): the organisation's standing mesh
    # requirements as approved with the run - {"text", "reading"?, "updated_by"?, "updated_at"?} - or None.
    # Read by the same reader as the notes and merged under them (the notes win field by field).
    meshing_standard: dict | None
    # THE RESOLUTION LADDER (engines/resolution_policy, LAD-cfd-1/2): the rung the current
    # attempt was built at, the engine it belongs to, and the shortfall it answers. Set by the
    # engine-fallback node between attempts; written into the attempt's workspace by the builder.
    resolution_ladder: dict
    # Every SOUND mesh this run built (executor-owned, append-only): attempt, workspace, engine,
    # parameters and its notes. A later attempt that comes out broken never throws an earlier
    # sound mesh away (LAD-cfd-3, node_deliver_sound).
    sound_attempts: list

    builder_noop_count:     int
    # The Builder's declared STOP (agents/builder/driver_run.STOP_*), "" otherwise: it built
    # nothing on purpose because another attempt provably cannot change the outcome - a review's
    # retry that wrote exactly the case the review rejected. The graph ends the run on the verdict
    # already reached instead of validating and reviewing the same mesh again.
    builder_stop:           str
    # This run's CONCLUDED reviews, one per reviewed mesh (reviewer-owned, append-only): the
    # attempt, its workspace, the identity of the evidence it was shown, the verdict and the judged
    # findings. An identical mesh keeps its review instead of being judged twice, and the run
    # delivers its best gate-passing mesh when a later attempt did worse (application/review_delivery).
    review_history:         list
    # Aggregate Builder budget: epoch deadline covering ALL attempts of one run. Set once on the
    # first attempt, carried across retries, never reset - so the sum of attempts cannot exceed it.
    builder_deadline_epoch: float
    # top-level pipeline budget: the ABSOLUTE epoch deadline for the WHOLE job (from created_at +
    # PIPELINE_TOTAL_TIMEOUT_SECONDS). Seeded once by the application; every child stage caps its
    # budget at what remains; never reset by a retry/rebuild/generation. 0.0 = no cap (dev).
    pipeline_deadline_epoch: float
    # the durable EXECUTION GENERATION owning this run (0 in dev/degenerate). Side effects
    # namespace on it: the attempt workspace lives under generation_<g>/ so a different-generation
    # takeover never clobbers a prior generation's files, and delivered artifacts are bound to it.
    execution_generation: int

    agent_model_configs: dict

    # USER DISPUTE of a delivered mesh: {"flags": [{x,y,z,patch,note}...], "comment": str,
    # "of_job_id": str}. Empty dict = normal run. When set, the run starts by RE-REVIEWING
    # the parent job's delivered mesh at the flagged coordinates (targeted feedback), then
    # ALWAYS rebuilds, then re-reviews the new mesh against the flagged criteria PLUS all
    # original criteria.
    user_dispute: dict

    # THE HUMAN-FLAG ROUND TRIP, typed rather than narrated. `user_dispute` is what the human
    # said; these two are what each agent did about it, carried in the same durable state so the
    # SECOND review can compare all three instead of re-reading prose.
    #   dispute_flag_findings  - the FIRST review's per-flag baseline on the parent mesh
    #   builder_flag_responses - what the builder declares it changed for each flag
    # Both are lists of plain dicts (contracts/human_flags.py owns their shape), so a checkpoint
    # and a hosted reconstruction from dispatch_payload round-trip them unchanged.
    dispute_flag_findings: list
    builder_flag_responses: list
