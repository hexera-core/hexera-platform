# Responsibility: Decide what the builder loop does after each round: continue, nudge, or stop.
# Owns: action categorisation, argument normalisation, repeat detection and the stop conditions.
# Boundaries: policy over observed rounds; it calls no model and executes no tool.
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from meshpipeline.agents.builder.executor import BuilderToolExecutor

import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from meshpipeline.agents.builder.diagnostics import BuilderRunExtension
from meshpipeline.agents.builder.tool_context import HANDS_OFF
from meshpipeline.agents.loop.accounting import ToolInvocation
from meshpipeline.agents.loop.driver import RoundDecision, ToolOutcome
from meshpipeline.contracts.agent_loop import (
    AgentRole,
    LoopExit,
    LoopLimits,
    LoopStage,
    LoopTally,
    ProgressObservation,
)
from meshpipeline.contracts.event_stream import StaleExecutionPublish

logger = logging.getLogger(__name__)

# PRESERVED EXACTLY. The retired StuckLoopDetector aborted on the 4th materially identical call
# and warned on the 3rd; both points are kept. Builder is NOT standardised onto the Reviewer's
# 3 - the shared runtime owns the counting mechanism, each policy owns its own threshold and
# progress semantics.
BUILDER_NO_PROGRESS_THRESHOLD = 4
#: LOOP-tmp1: rounds in a row in which the AI builder neither authors a new spec, nor runs a usable mesh, nor submits -
#: whatever it calls - before its loop ends and the rules plan builds the attempt (AIG-1). A lab run went 60 such
#: rounds (fb3, 4 Dec): the same-call stall above never saw one call repeated.
BUILDER_MAX_IDLE_ROUNDS = 6
#: LOOP-tmp1 amended: rounds in a row without a run_mesh (or a submit), counted from the loop's start - reading the
#: geometry, writing the spec and running it takes a handful; past this the AI's turn ends and the rules plan builds
BUILDER_MAX_ROUNDS_WITHOUT_RUN = 12
BUILDER_STUCK_WARNING_AT = BUILDER_NO_PROGRESS_THRESHOLD - 1
# The existing redirect point for a repeated configure_mesh, which is idempotent: repeating it
# never helps, and the generic "change strategy" hint misfires there.
CONFIGURE_REDIRECT_AT = 2

#: ENG-tmp5: THE SAME FAILURE, BOUNDED. The repeat count above sees only an IDENTICAL call; a builder that changes a
#: setting between runs evades it. On 4 Dec cfMesh's builder ran the mesher 10 times in 28 minutes, each run stopped by
#: the same size check, and submitted nothing over and over - the run never ended. This many mesher runs in a row
#: stopped for the same cause end the attempt (the run goes on, and delivers the best mesh it already holds) - the
#: same bar as for identical calls, which the no-progress count above still ends on its own.
SAME_CAUSE_RUNS_MAX = BUILDER_NO_PROGRESS_THRESHOLD
#: ...and this many submissions in a row with no mesh built to submit.
EMPTY_SUBMITS_MAX = 2
RULE_SAME_CAUSE = "ENG-tmp5"
#: run_mesh result keys that name WHY a run made no mesh, in the order they are read (the first present is the cause)
_RUN_CAUSES = ("oversize", "untangle_not_converging", "layers_not_converging", "patch_contract_mismatch",
               "out_of_memory", "stalled", "timed_out", "budget_tripped")


#: each cause in the user's words (never a tool's or a setting's name)
_CAUSE_WORDS = {
    "oversize": "each time the mesh grew far past the size planned for it before it was finished",
    "untangle_not_converging": "each time the mesh would not untangle",
    "layers_not_converging": "each time the wall layers would not untangle",
    "patch_contract_mismatch": "each time the boundaries did not match the ones you confirmed",
    "out_of_memory": "each time it ran out of memory",
    "stalled": "each time it stopped making progress",
    "timed_out": "each time it ran out of time",
    "budget_tripped": "each time a step ran out of its time",
    "failed": "each time it made no usable mesh",
}


def run_failure_cause(result: dict) -> str:
    """Why a run_mesh call made no usable mesh, as one key ('' when it made one): the first cause its result names,
    else 'failed'."""
    r = result if isinstance(result, dict) else {}
    if r.get("mesh_ok") or r.get("mesh_already_production_grade") or r.get("success"):
        return ""
    for k in _RUN_CAUSES:
        if r.get(k):
            return k
    return "failed"

_CATEGORIES = {
    "write_file": "authoring", "configure_mesh": "authoring",
    "read_file": "inspection", "list_directory": "inspection",
    "geometry_report": "inspection", "measure_scales": "inspection",
    "web_search": "research",
    "run_mesh": "execution", "run_python": "execution",
    "submit_mesh": "delivery",
}


def category_of(tool: str) -> str:
    return _CATEGORIES.get(tool, "unknown")


def normalize_arguments(args: dict | None) -> str:
    if args is None:
        return "<malformed>"
    try:
        return json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return repr(sorted(args.items()))


def action_signature(tool: str, args: dict | None) -> str:
    return hashlib.sha256(f"{tool}|{normalize_arguments(args)}".encode()).hexdigest()[:16]


@dataclass
class _RoundExecution:

    tool: str
    args: dict
    result: dict            # parsed tool result, {} when the output was not JSON
    malformed: bool = False


@dataclass
class BuilderLoopPolicy:

    engine: str
    mode: str
    limits_: LoopLimits
    #: the ONLY tool dispatch site. Stated precisely so its typed publisher is reachable.
    executor: BuilderToolExecutor
    context: Any = None                # BuilderContextPreparer - Builder-owned context work
    max_rounds: int = 0                # for the nudge/warning points, which are round-based
    role: AgentRole = AgentRole.builder

    # attempt-local engineering state
    authored_spec: bool = False
    run_mesh_calls: int = 0
    run_mesh_successes: int = 0
    submitted: bool = False
    auto_submitted: bool = False
    truncated_rounds: int = 0
    checkpoint_recoveries: int = 0
    checkpoint_recovery_tokens: tuple[int, ...] = ()
    forced_tools: list[str] = field(default_factory=list)
    runmesh_ok_without_submit: int = 0
    #: LOOP-tmp1: the valid-mesh count the close-out's auto-submit was last tried at (one try per valid mesh)
    auto_submit_tried_at: int = -1
    malformed_calls: int = 0
    last_signature: str = ""
    last_tool: str = ""
    repeat_count: int = 0
    _forced: str | None = None
    _round: list[_RoundExecution] = field(default_factory=list)
    _round_progressed: bool = False
    _round_signature: str = ""
    _pending_note: str | None = None
    _nudged: bool = False
    _valid_mesh_this_round: bool = False
    #: run_mesh handed the run on to the next engine (tools/meshing.HANDS_OFF): the attempt is over
    handed_off: bool = False
    #: ENG-tmp5: the cause of the last failed mesher runs in a row, how many, and the empty submissions in a row
    same_cause: str = ""
    same_cause_runs: int = 0
    empty_submits: int = 0
    #: ENG-tmp5: why the attempt was ended on a repeated failure ('' when it was not)
    stopped_repeating: str = ""
    _last_run_sig: str = ""

    # LoopDriver: the runner
    def limits(self) -> LoopLimits:
        return self.limits_

    def category_of(self, tool: str) -> str:
        return category_of(tool)

    def forced_tool(self, tally: LoopTally) -> str | None:
        return self._forced

    def before_round(self, tally: LoopTally, messages: list[dict]) -> None:
        if self.context is None:
            return
        rebuilt = self.context.prepare(tally.rounds, messages)
        if rebuilt is not None:
            # hard recovery replaces the conversation IN PLACE, so the runner's own list stays
            # the one it appends to
            messages[:] = rebuilt
            # A recovery is the one context event worth counting in the run record. Counted HERE,
            # at the only place it can actually happen, so the diagnostic cannot drift from it.
            self.note_checkpoint_recovery(self.context.last_recovery_tokens)

    async def execute(self, invocation: ToolInvocation) -> ToolOutcome:
        result = await self.executor.run(invocation.tool, invocation.parsed,
                                         call_index=invocation.call_index)
        if result.malformed:
            self.malformed_calls += 1
            self._round.append(_RoundExecution(invocation.tool, {}, {}, malformed=True))
            return ToolOutcome(content=result.content, accepted=False)

        self.note_execution(result.tool, result.args, result.result)
        if self.context is not None and self.context.wrote_knowledge_block(
                result.tool, result.args, json.dumps(result.result)):
            self.context.note_knowledge_block_written()
        if result.tool in ("configure_mesh", "write_file"):
            self._note_authoring(result)
        if result.terminal:
            self.submitted = True
            return ToolOutcome(content=result.content, accepted=True, terminal=True,
                               payload=result.terminal_value)
        if result.tool == "run_mesh" and result.result.get("mesh_ok"):
            self.runmesh_ok_without_submit += 1
            self._valid_mesh_this_round = True
        if result.tool == "run_mesh" and result.result.get(HANDS_OFF):
            # THE ENGINE HANDED THE RUN ON: no mesh, and none this engine can make of this case. The
            # loop ends here, at once - the fallback ladder moves the run to the next engine
            self.handed_off = True
            return ToolOutcome(content=result.content, accepted=result.accepted, ends_loop=True)
        stop = self.repeat_stop(result.tool, result.result,
                                identical=(result.tool == "run_mesh"
                                           and action_signature(result.tool, result.args) == self._last_run_sig))
        if result.tool == "run_mesh":
            self._last_run_sig = action_signature(result.tool, result.args)
        if stop:
            # ENG-tmp5: the same failure again and again - the attempt ends here, said plainly
            self.stopped_repeating = stop
            self.handed_off = True
            await self._say(stop, op_id=f"same-cause:{self.run_mesh_calls}")
            return ToolOutcome(content=result.content, accepted=result.accepted, ends_loop=True)
        return ToolOutcome(content=result.content, accepted=result.accepted)

    def repeat_stop(self, tool: str, result: dict, *, identical: bool = False) -> str:
        """ENG-tmp5: the plain sentence that ends the attempt when the mesher has now stopped SAME_CAUSE_RUNS_MAX times
        in a row for the same cause, or a submission found no mesh EMPTY_SUBMITS_MAX times in a row; '' otherwise. A
        run IDENTICAL to the one before is counted, and left to the no-progress count to end (its own warning first)."""
        r = result if isinstance(result, dict) else {}
        if tool == "run_mesh":
            self.empty_submits = 0
            cause = run_failure_cause(r)
            if not cause:
                self.same_cause, self.same_cause_runs = "", 0
                return ""
            self.same_cause_runs = self.same_cause_runs + 1 if cause == self.same_cause else 1
            self.same_cause = cause
            if identical:
                return ""
            if self.same_cause_runs == SAME_CAUSE_RUNS_MAX - 1:
                self.queue_note(f"CORRECTIVE: the mesher has now stopped the same way {self.same_cause_runs} times in "
                                "a row, whatever was changed between the runs. One more stop like it ends this attempt "
                                "- change what the stop names, or submit nothing and end your turn.")
            if self.same_cause_runs >= SAME_CAUSE_RUNS_MAX:
                return (f"The mesher stopped the same way {self.same_cause_runs} times in a row ("
                        f"{_CAUSE_WORDS.get(cause, 'it made no usable mesh')}), so this attempt ends here.")
            return ""
        if tool == "submit_mesh":
            if r.get("success"):
                self.empty_submits = 0
                return ""
            self.empty_submits += 1
            if self.empty_submits >= EMPTY_SUBMITS_MAX and not self.run_mesh_successes:
                return "There is no mesh from this attempt to hand in, so this attempt ends here."
        return ""

    async def _say(self, text: str, *, op_id: str) -> None:
        publish = getattr(self.executor, "publish", None)
        if publish is None:
            return
        try:
            await publish.anote(text, tone="warn", op_id=op_id)
        except StaleExecutionPublish:
            raise
        except Exception:  # noqa: BLE001 - a note not said never fails the run
            pass

    def _note_authoring(self, result) -> None:
        from meshpipeline.agents.builder.tools import get_spec_run_files
        if result.tool == "configure_mesh":
            self.authored_spec = True
            return
        path = str(result.args.get("path", "")).lower().lstrip("./")
        if any(path.endswith(rel.lower()) for rel in get_spec_run_files(self.engine)):
            self.authored_spec = True

    # application-controlled close-out
    def is_supersession(self, exc: BaseException) -> bool:
        from meshpipeline.application.execution_fence import StaleWorkerFenced
        return isinstance(exc, StaleWorkerFenced)

    async def close_out(self, tally: LoopTally) -> ToolOutcome | None:
        import meshpipeline.agents.builder.settings as bcfg
        if self.submitted or self.auto_submitted:
            return None                                   # at most one submission, ever
        if self.runmesh_ok_without_submit < bcfg.BUILDER_AUTO_SUBMIT_AFTER:
            return None
        # LOOP-tmp1: one try per valid mesh - a submit the same mesh refused is not tried again unchanged every round
        if self.auto_submit_tried_at == self.runmesh_ok_without_submit:
            return None
        self.auto_submit_tried_at = self.runmesh_ok_without_submit
        # THE fenced dispatch site. A lost lease raises out of here, before any side effect,
        # any published event and any terminal value.
        result = await self.executor.run("submit_mesh", {},
                                         call_index=tally.tool_calls + 1)
        if not result.terminal:
            # an invalid or not-yet-ready deliverable is never submitted
            return None
        logger.warning(
            "Builder: AUTO-submitting after %d valid run_mesh results without submit_mesh "
            "(engine deliverable present)", self.runmesh_ok_without_submit)
        self.submitted = self.auto_submitted = True
        publish = self.executor.publish
        if publish is not None:
            try:
                await publish.anote(
                    "Auto-submitting - the mesh is valid and the deliverable exists",
                    op_id="auto-submit")
            except StaleExecutionPublish:
                raise
            except Exception:  # noqa: BLE001
                pass
        return ToolOutcome(content=result.content, accepted=True, terminal=True,
                           payload=result.terminal_value)

    def note_execution(self, tool: str, args: dict, result: dict) -> None:
        self._round.append(_RoundExecution(tool, args, result))
        if tool == "run_mesh":
            self.run_mesh_calls += 1
            if result.get("mesh_ok") or result.get("success"):
                self.run_mesh_successes += 1

    def note_authored(self) -> None:
        self.authored_spec = True

    def note_truncated(self) -> None:
        self.truncated_rounds += 1

    def note_checkpoint_recovery(self, prompt_tokens: int = 0) -> None:
        self.checkpoint_recoveries += 1
        if prompt_tokens > 0:
            self.checkpoint_recovery_tokens += (int(prompt_tokens),)

    # progress
    def observe(self, tally: LoopTally) -> ProgressObservation:
        executions = tuple(self._round)
        self._round = []
        # Forced progression is decided from THIS round's authoritative results, before the
        # round's state is cleared.
        self.decide_forced_tool(executions)

        if not executions:                       # plain text or a truncated no-tool round
            return self._no_progress("__no_tool_call__", "no action was taken")

        # The FIRST call of the round carries the round's identity, exactly as the detector's
        # per-round signature did.
        head = executions[0]
        self.last_tool = head.tool
        signature = action_signature(head.tool, None if head.malformed else head.args)
        advanced = any(self._is_advance(e) for e in executions)
        # LOOP-tmp1 amended: only running the mesher (or submitting) counts as running the build - a spec rewritten
        # round after round without a run_mesh is progress for the same-call stall, never for the run bound
        ran = any(not e.malformed and (e.tool == "run_mesh" or (e.tool == "submit_mesh" and e.result.get("success")))
                  for e in executions)
        if advanced:
            self.repeat_count = 0
            self.last_signature = signature
            return ProgressObservation(made_progress=True, signature=signature,
                                       detail="the build advanced", ran=ran)
        obs = self._no_progress(signature, "no material change to the build")
        return ProgressObservation(made_progress=False, signature=obs.signature, detail=obs.detail, ran=ran)

    def _is_advance(self, e: _RoundExecution) -> bool:
        if e.malformed:
            return False
        if e.tool == "submit_mesh":
            return bool(e.result.get("success"))
        if e.tool == "run_mesh":
            # A run that produced a usable mesh advances; a failed run repeated does not.
            return bool(e.result.get("mesh_ok") or e.result.get("mesh_already_production_grade"))
        if e.tool in ("configure_mesh", "write_file"):
            # Authoring advances when it SUCCEEDS and the action is not the one just taken.
            if not (e.result.get("success") or e.result.get("written")):
                return False
            return action_signature(e.tool, e.args) != self.last_signature
        return False

    def _no_progress(self, signature: str, detail: str) -> ProgressObservation:
        if signature == self.last_signature:
            self.repeat_count += 1
        else:
            self.repeat_count = 1
            self.last_signature = signature
        return ProgressObservation(made_progress=False, signature=signature, detail=detail)

    # corrections
    def correction(self, stage: LoopStage, tally: LoopTally,
                   observation: ProgressObservation) -> str | None:
        notes: list[str] = []
        submit_now = self._submit_discipline_note(tally)
        if submit_now:
            notes.append(submit_now)
        if self._pending_note:
            notes.append(self._pending_note)
            self._pending_note = None
        stuck = self._stuck_hint(observation)
        if stuck:
            notes.append(stuck)
        nudge = self._authoring_nudge(tally)
        if nudge:
            notes.append(nudge)
        budget = self._budget_warning(tally)
        if budget:
            notes.append(budget)
        return "\n".join(notes) if notes else None

    def _submit_discipline_note(self, tally: LoopTally) -> str | None:
        if self.submitted or not self._valid_mesh_this_round:
            return None
        self._valid_mesh_this_round = False
        return ("[SYSTEM] run_mesh reports a VALID mesh (no fatal defects). "
                f"Rounds used: {tally.rounds}/{self.max_rounds}. "
                "If the mesh already reflects your refinement strategy, call submit_mesh() NOW - "
                "do not keep re-refining a valid mesh; the reviewer judges quality downstream.")

    def _authoring_nudge(self, tally: LoopTally) -> str | None:
        if self._nudged or self.authored_spec:
            return None
        if tally.rounds < (15 if self.mode == "initial" else 10):
            return None
        self._nudged = True
        return (f"[SYSTEM] {tally.rounds} rounds used and the mesh spec has not been authored "
                "yet. After geometry_report, AUTHOR the mesh NOW (configure_mesh with your "
                "strategy, or write the engine's spec file), then run_mesh. Stop "
                "over-deliberating.")

    def _budget_warning(self, tally: LoopTally) -> str | None:
        if not self.max_rounds or tally.rounds != self.max_rounds - 10:
            return None
        remaining = self.max_rounds - tally.rounds
        return (f"[SYSTEM] Budget warning: {tally.rounds}/{self.max_rounds} rounds used. "
                f"You have {remaining} rounds remaining. "
                "If run_mesh reports a valid mesh, call submit_mesh() now. "
                "If run_mesh has not yet succeeded, fix the authored mesh spec and run_mesh "
                "again.")

    def note_truncated_continuation(self) -> str:
        return ("[SYSTEM] Your previous response was truncated, but its tool call(s) were "
                "executed - see the result(s) above. Continue from that result with your next "
                "concrete tool call. Do NOT restate prior reasoning or rewrite work that "
                "already succeeded.")

    def note_truncated_no_tool_call(self) -> str:
        return ("[SYSTEM] Your previous response was truncated before any tool call was "
                "recorded - likely because reasoning ran long, not because the script is wrong. "
                "Do NOT restart or re-explain at length. In 2-3 lines, restate the plan you had "
                "reached (geometry class, domain sizing, patch names), then make your next "
                "concrete tool call (write_file or run_mesh).")

    def _stuck_hint(self, observation: ProgressObservation) -> str | None:
        if observation.made_progress:
            return None
        if self.last_tool == "configure_mesh" and self.repeat_count >= CONFIGURE_REDIRECT_AT:
            return ("CORRECTIVE: configure_mesh has ALREADY written the mesh spec - repeating it "
                    "does NOTHING. Call run_mesh NOW to build the mesh. Reconfigure only if a "
                    "concrete run_mesh failure tells you which value to change.")
        if self.repeat_count == BUILDER_STUCK_WARNING_AT:
            return (f"CORRECTIVE: you took the SAME action {self.repeat_count} times - the result "
                    "will not change. CHANGE your strategy NOW: a carve/validation failure → "
                    "raise max_cells (finer surface seals the body); high max_skewness → "
                    "quality='strict'; a timeout → lower max_cells; low layer coverage → fewer "
                    "n_layers. One more identical call aborts the attempt.")
        return None

    def queue_note(self, note: str) -> None:
        self._pending_note = f"{self._pending_note}\n{note}" if self._pending_note else note

    def on_plaintext(self, tally: LoopTally) -> RoundDecision:
        if self.handed_off:
            # never "call submit_mesh" after the engine handed the run on: there is nothing to submit
            return RoundDecision(complete=True, exit=LoopExit.policy_abort)
        notes: list[str] = []
        if self._pending_note:
            notes.append(self._pending_note)
            self._pending_note = None
        notes.append("You stopped without calling submit_mesh(). "
                     "If mesh.msh exists, call submit_mesh() now. "
                     "If there are remaining steps, continue.")
        return RoundDecision(message="\n".join(notes), complete=False)

    def _malformed_correction(self, tool: str) -> str:
        return (f"[SYSTEM] The arguments for {tool} were not valid JSON, so NOTHING was executed "
                "and no result exists. Call the tool again with well-formed JSON arguments. Do "
                "not assume the action succeeded.")

    # forced progression (Builder)
    def decide_forced_tool(self, executions: tuple[_RoundExecution, ...]) -> str | None:
        forced: str | None = None
        for e in executions:
            if e.malformed:
                continue
            if e.tool in ("configure_mesh", "run_mesh") and e.result.get(
                    "mesh_already_production_grade"):
                forced = "submit_mesh"
            elif e.tool == "configure_mesh" and e.result.get("success"):
                forced = "run_mesh"
            elif e.tool == "run_mesh" and e.result.get("mesh_ok"):
                forced = "submit_mesh"
            elif e.tool == "run_mesh":
                forced = None
        self._forced = forced
        if forced:
            self.forced_tools.append(forced)
        return forced

    # diagnostics
    def extension(self) -> BuilderRunExtension:
        from meshpipeline.agents.builder.driver_run import STRATEGY_CANONICAL_LOOP
        return BuilderRunExtension(
            strategy=STRATEGY_CANONICAL_LOOP,
            engine=self.engine, mode=self.mode, authored_spec=self.authored_spec,
            run_mesh_calls=self.run_mesh_calls, run_mesh_successes=self.run_mesh_successes,
            submitted=self.submitted, auto_submitted=self.auto_submitted,
            forced_tools=tuple(self.forced_tools),
            repeated_tool_signature=(self.last_signature if self.repeat_count > 1 else ""),
            truncated_rounds=self.truncated_rounds,
            checkpoint_recoveries=self.checkpoint_recoveries,
            checkpoint_recovery_tokens=self.checkpoint_recovery_tokens)


__all__ = [
    "BUILDER_NO_PROGRESS_THRESHOLD",
    "BUILDER_STUCK_WARNING_AT",
    "CONFIGURE_REDIRECT_AT",
    "BuilderLoopPolicy",
    "action_signature",
    "category_of",
    "normalize_arguments",
]
