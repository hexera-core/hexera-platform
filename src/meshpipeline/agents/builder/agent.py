# Responsibility: Run the builder node: one build attempt, from prepared context to a submitted mesh or a refusal.
# Boundaries: the node seam; the attempt's mechanics belong to attempt.py and the loop, and the tools belong to tools/.
# Collaborates with: agents/builder/attempt.py, agents/loop/ and agents/builder/tools/.
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import meshpipeline.agents.builder.settings as bcfg
from meshpipeline.application.execution_publisher import execution_publisher

logger = logging.getLogger(__name__)

# PipelineState is the inter-node contract (defined in graph.py). Imported under
# TYPE_CHECKING only - annotations are strings here, so this adds typing/IDE support
# without a runtime import (which would cycle: graph imports these node modules).
if TYPE_CHECKING:
    from meshpipeline.contracts.pipeline_state import PipelineState

# Re-exported so `from meshpipeline.agents.builder.agent import ...` callers/tests keep working after
# the split (context machinery → builder_context; tool defs → builder_tools).
from meshpipeline.agents.builder import attempt as attempt_mod
from meshpipeline.agents.builder import attempt_capture, invoke, no_progress, turn_patch
from meshpipeline.agents.builder import budget as budget_mod
from meshpipeline.agents.builder import noop as noop_mod
from meshpipeline.agents.builder.context import (  # noqa: F401
    _BUILDER_CONTEXT_WINDOW,
    _CHECKPOINT_INJECT_THRESHOLD,
    _CHECKPOINT_RECOVER_THRESHOLD,
    _CHECKPOINT_REINJECTION_GAP,
    _PER_MESSAGE_OVERHEAD_TOKENS,
    _TOKENIZER_ENCODING_NAME,
    _compress_tool_output,
    _count_message_tokens,
    _count_tokens,
    _get_tokenizer,
)
from meshpipeline.agents.builder.driver_run import (
    STOP_REVIEWED_CASE_REPEATS,
    BuilderDriverRun,  # noqa: F401
    review_caused_retry,
)
from meshpipeline.agents.builder.loop import _run_tool_loop  # noqa: F401
from meshpipeline.agents.builder.messages import _build_initial_messages  # noqa: F401
from meshpipeline.agents.builder.tools import (  # noqa: F401
    _PROTECTED_PATHS,
    TOOLS,
    _active_tools,
    _dispatch_tool,
    _tool_geometry_report,
    _tool_list_directory,
    _tool_read_file,
    _tool_run_mesh,
    _tool_run_python,
    _tool_submit_mesh,
    _tool_web_search,
    _tool_write_file,
    get_spec_run_files,
)

# Workspace scaffolding + message construction live in their own modules;
# re-exported so `from meshpipeline.agents.builder.agent import ...` callers/tests keep working.

# The Builder write surface, its runtime guard and the single patch-construction path live in
# `turn_patch`; re-exported below so existing importers keep working.
_BUILDER_RETURN_KEYS = turn_patch.BUILDER_RETURN_KEYS
_builder_return = turn_patch.builder_state
_advisory_block = attempt_mod.advisory_block
_authored_digest = noop_mod.authored_digest


def _hold_for_handback(workspace, state) -> None:
    """CFDREQ-28: the hand-back time for this attempt's native runs - the run's anchored deadline (never the one
    progress moved on: a mesh is already in hand) less contracts/native_time.HANDBACK_RESERVE_S - when an earlier
    attempt left a sound mesh the run can deliver; removed otherwise. Never raises."""
    from meshpipeline.contracts import native_time
    try:
        from meshpipeline.engines import resolution_policy as _rp
        deadline = state.get("pipeline_deadline_epoch")
        kept = bool(deadline) and _rp.deliverable_sound(state) is not None
        native_time.hold_for_handback(
            workspace, float(deadline) - native_time.HANDBACK_RESERVE_S if kept else None)
    except Exception:  # noqa: BLE001 - a hold never stops an attempt
        logger.debug("builder: hand-back hold not written", exc_info=True)


def open_run_clock(workspace, state, engine: str) -> bool:
    """TIME-tmp1: on a flow run the run's one clock is started (at its first attempt) and this attempt's share kept
    beside its case (contracts/run_clock). True when the clock is already spent: no other attempt is started."""
    try:
        from meshpipeline.pipeline import cfd_wrap
        if cfd_wrap.flow_of_state(state) not in cfd_wrap.WRAP_FLOWS or state.get("user_dispute"):
            return False
        from meshpipeline.contracts import run_clock
        from meshpipeline.engines.live_estimate import planned_live_count
        run_clock.set_planned_reader(planned_live_count)
        if cfd_wrap.tried(state):
            # THE GUARANTEE: a step of the last rung always runs - with its reserve, or past the bound when the ladder
            # used it up - and its last step gets all the time it is given
            rec = cfd_wrap.record(state)
            steps = list(rec.get("steps") or [])
            final = engine == cfd_wrap.DEGRADED_ENGINE or int(rec.get("step", 0)) >= len(steps) - 1
            run_clock.open_attempt(workspace, engine=engine, last=True, final=final)
            return False
        if run_clock.spent(run_clock.job_root(workspace)):
            return True
        run_clock.open_attempt(workspace, engine=engine)
    except Exception:  # noqa: BLE001 - a clock not started never stops an attempt
        logger.debug("builder: run clock not opened", exc_info=True)
    return False


def attempt_guard_s(budget, state) -> int:
    """TIME-24: the guard of this attempt's builder. On the wrap rung (LAD-cfd-5) each step brings its own time,
    CFD_WRAP_TIME_S, and that is its guard - never the builder's 3,600 s per attempt (TIME-5), which stopped a
    cfMesh step on a wrapped surface after one hour of the two the rung promises. Elsewhere, as before."""
    try:
        from meshpipeline.pipeline import cfd_wrap
        if not cfd_wrap.tried(state):
            return int(budget.attempt_timeout_s)
        import meshpipeline.settings.policy as polcfg
        guard = max(int(budget.attempt_timeout_s), min(int(polcfg.CFD_WRAP_TIME_S), int(budget.remaining_s)))
        # LAD-cfd-29: a rung capped after a user-named engine stepped aside keeps to its cap, whatever else is left
        left = cfd_wrap.cap_left_s(state)
        return guard if left is None else max(1, min(guard, int(left)))
    except Exception:  # noqa: BLE001 - a question about the guard never stops an attempt
        logger.debug("builder: wrap guard not read", exc_info=True)
        return int(budget.attempt_timeout_s)


async def _held_to_handback(work, workspace, *, job_id: str) -> tuple:
    """TIME-27: with a kept mesh in hand (CFDREQ-28's hold), the attempt's work - a deterministic driver's staging and
    measuring too, and a model-led loop whose own clock stands still while a mesher runs - is stopped by the wall clock
    at the hand-back time (and the HANDBACK_MIN_S a native run stopped there takes to come back); the attempt then ends
    as that guard's trip and the run delivers the kept mesh. With no hold the work is awaited as it always was.
    Returns (the outcome, whether the hand-back time stopped it)."""
    import asyncio

    from meshpipeline.contracts.native_time import HANDBACK_MIN_S, IN_HELD_ATTEMPT, handback_cap
    held = handback_cap(workspace)
    if held is None:
        return await work, False
    token = IN_HELD_ATTEMPT.set(True)       # the attempt's threads carry it; runs after the attempt do not
    try:
        return await asyncio.wait_for(work, timeout=float(held + HANDBACK_MIN_S)), False
    except TimeoutError:
        logger.warning("Builder: the kept mesh's hand-back time came - this attempt is stopped and the kept mesh is "
                       "delivered (TIME-27) - job_id=%s", job_id)
        return invoke.TurnOutcome(timed_out=True), True
    finally:
        IN_HELD_ATTEMPT.reset(token)


async def node_builder(state: PipelineState) -> dict:
    mode = state.get("builder_mode", "initial")
    job_id = state["job_id"]

    # FENCE - before ANY builder work (model calls, workspace scaffolding, geometry staging).
    # A superseded worker must not spend model budget or touch a workspace a newer generation owns.
    # This stays in the node because it is the ADMISSION point: anywhere later, preparation would
    # already have begun.
    from meshpipeline.application import execution_fence as _fence
    await _fence.assert_current_owner("builder node admission")

    logger.info("Builder starting - job_id=%s mode=%s", job_id, mode)
    # THE one publisher for this build. Every event the builder reaches - its own, the
    # shared loop's, the Snappy driver's, the planner's and the trace - is published
    # through this object, so a generation that has lost the job cannot narrate it.
    _publish = execution_publisher(job_id, agent="builder")

    attempt = attempt_mod.prepare(state, job_id=job_id, mode=mode)
    # A KEPT MESH IS HANDED BACK INSIDE THE RUN'S OWN TIME (CFDREQ-28): when an earlier attempt left a sound mesh, this
    # attempt's native runs end by the run's anchored deadline less the hand-back reserve (contracts/native_time)
    _hold_for_handback(attempt.workspace, state)
    from meshpipeline.contracts.progress_clock import native_seconds
    budget = budget_mod.settle(carried_epoch=state.get("builder_deadline_epoch", 0.0),
                               pipeline_deadline_epoch=state.get("pipeline_deadline_epoch"),
                               native_s=native_seconds())

    def _patch(*, retry_count: int, noop_count: int = 0, api_failure: str = "",
               stop: str = "", workspace: str = "") -> dict:
        return turn_patch.TurnPatch(
            workspace=workspace or str(attempt.workspace), request_txt=attempt.request_txt,
            review_brief_txt=attempt.review_brief_txt, deadline_epoch=budget.deadline_epoch,
            retry_count=retry_count, noop_count=noop_count, api_failure=api_failure,
            flag_responses=attempt_mod.flag_responses(attempt.workspace), stop=stop).state()

    # TIME-tmp1: a flow run's one clock - started at its first attempt; spent, no other attempt starts
    _clock_spent = open_run_clock(attempt.workspace, state, attempt.engine)
    if _clock_spent:
        from meshpipeline.contracts.run_clock import RULE as _CLOCK_RULE
        from meshpipeline.engines.determinism import note_guard_trip
        logger.warning("Builder: the run's time is spent (%s) - job_id=%s: no other attempt", _CLOCK_RULE, job_id)
        note_guard_trip("builder.run", rule=_CLOCK_RULE)
        await _publish.anote("This run's time is spent, so no other attempt is started.",
                             op_id=f"run-clock-spent:{attempt.retry_count}")
        return _patch(noop_count=state.get("builder_noop_count", 0),
                      **attempt_mod.stop_without_building(attempt.workspace, state,
                                                          stopped=attempt_mod.STOPPED_TIME_SPENT))
    # A DETERMINISTIC DRIVER (the FEA driver) is judged by the pipeline's time, which progress moves
    # on - never by the model loop's aggregate budget, which an earlier attempt's long mesh spends
    if budget.driver_exhausted if invoke.takes_driver(attempt, state) else budget.exhausted:
        # Aggregate budget exhausted: fail TRUTHFULLY without another expensive attempt. Nothing
        # is authored, and no execution success is written - the executor still owns that verdict.
        logger.error("Builder aggregate budget exhausted (%ds total) - job_id=%s: failing "
                     "truthfully", bcfg.BUILDER_TOTAL_TIMEOUT_SECONDS, job_id)
        # a JOB GUARD (docs/RULES.md TIME-5): it ends the run as ran out of time, and decides
        # nothing else - recorded so the run's record says a clock ended it
        from meshpipeline.contracts.work_limits import TIME_JOB_GUARD
        from meshpipeline.engines.determinism import note_guard_trip
        note_guard_trip("builder.total", rule=TIME_JOB_GUARD,
                        guard_s=float(bcfg.BUILDER_TOTAL_TIMEOUT_SECONDS))
        await _publish.anote("Mesh design exceeded its overall time budget",
                             op_id=f"budget-exhausted:{attempt.retry_count}")
        # the run ends on what the LAST attempt ended on, never on this attempt's empty workspace
        # (attempt.stop_without_building: an FEA guard trip used to read as a mesher crash)
        return _patch(noop_count=state.get("builder_noop_count", 0),
                      **attempt_mod.stop_without_building(attempt.workspace, state,
                                                          stopped=attempt_mod.STOPPED_TIME_SPENT))

    if attempt.is_retry:
        # No-progress stop: the same gate rejecting for the same reason twice means the last
        # attempt changed nothing about the outcome - another attempt re-buys the same
        # rejection (the combining-wye bought four). Record the failure that caused THIS
        # attempt, and halt truthfully if it is identical to the one that caused the last.
        _sig = no_progress.failure_signature(state)
        no_progress.record_failure(attempt.workspace, _sig)
        if no_progress.repeats_previous(attempt.workspace, _sig):
            logger.error("Builder no-progress stop: gate '%s' rejected identically on two "
                         "consecutive attempts - failing truthfully instead of retrying - "
                         "job_id=%s", (_sig or {}).get("gate"), job_id)
            await _publish.anote(
                "Stopping: the last attempt failed the same check, the same way. Retrying "
                "cannot fix this - the failure needs a different input or a code change.",
                op_id=f"no-progress:{attempt.retry_count}")
            return _patch(noop_count=state.get("builder_noop_count", 0),
                          **attempt_mod.stop_without_building(
                              attempt.workspace, state, stopped=attempt_mod.STOPPED_NO_PROGRESS))

    # THE ENGINE COULD NOT PREPARE ITS INPUT (attempt._record_staging_failure): nothing is run, and
    # the attempt's closing note says why. Running the builder on without the staged input only
    # spends model time looking for a file that was never written (job a76e3ca1: 15 minutes), and
    # the recorded reason - not "the mesher stopped" - is what the executor reports.
    _staging = attempt_mod.staging_failure(attempt.workspace)
    if _staging is not None and (_staging.facts or {}).get("ours"):
        # ...unless the failure was OURS (a disk write, memory, a time limit): nothing about the
        # file, and possibly gone next time. It goes to the infrastructure replay, which prepares
        # this same attempt again - never to the executor as the file's refusal.
        logger.error("Builder: engine staging failed on our side - handing the attempt to the "
                     "infrastructure replay - job_id=%s: %s", job_id, _staging.builder_text)
        return _patch(retry_count=attempt.retry_count,
                      api_failure=attempt_mod.STAGING_SYSTEM_FAILURE)

    authored_before = (noop_mod.authored_digest(attempt.workspace, attempt.engine)
                       if attempt.is_retry else "")

    # BUILDER_MAX_TOTAL_ATTEMPTS is the TRUE ceiling (incl. the reviewer-feedback bonus), so the
    # denominator is honest and constant across attempts - no "5 of 4", no goalpost that jumps
    # partway through.
    if not attempt.retry_count:
        from meshpipeline.pipeline.engine_select import open_choosing
        await open_choosing(state)
    await _publish.aattempt(attempt.retry_count, bcfg.BUILDER_MAX_TOTAL_ATTEMPTS)
    await _publish.anote("Designing the mesh", op_id=f"designing:{attempt.retry_count}")
    # this attempt has not said its design yet (contracts/mesh_design)
    from meshpipeline.contracts import mesh_design
    mesh_design.begin(job_id)

    # THE ATTEMPT'S RECORD OF NATIVE RUNS opens here: every mesher this attempt starts is recorded
    # (contracts/mesh_execution.run_mesh), so the executor can tell "no mesher was started" from "a
    # mesher crashed", and the closing note below says which.
    from meshpipeline.contracts.mesh_execution import meshers_started, native_runs, open_native_record
    open_native_record(attempt.workspace)

    # Supersession and cancellation propagate out of here untouched: a stale generation writes
    # nothing, and a cancelled attempt is not a failed one.
    if _staging is None:
        # THE ATTEMPT'S GUARD TRIPS (docs/RULES.md TIME-3, TIME-5): every guard clock that trips
        # while this attempt is built - a measurement in the driver, the attempt's own clock - is
        # written beside its case, where the executor reads it and ends the attempt as ours.
        from meshpipeline.contracts.work_limits import TIME_HELD_ATTEMPT, TIME_JOB_GUARD, TIME_WRAP_STEP_GUARD
        from meshpipeline.engines import determinism as _det
        # ...and the workspace as the attempt found it, so a guard replay starts from there
        _det.mark_attempt_start(attempt.workspace)
        # TIME-24: a wrap-rung step is guarded by the rung's own time, not the builder's hour
        _rung_s = attempt_guard_s(budget, state)
        # TIME-27: with a kept mesh in hand, the whole attempt ends by the hand-back time
        from meshpipeline.contracts.native_time import within_handback
        _guard_s = within_handback(attempt.workspace, _rung_s)
        _rule = (TIME_HELD_ATTEMPT if _guard_s < _rung_s
                 else TIME_WRAP_STEP_GUARD if _rung_s != budget.attempt_timeout_s else TIME_JOB_GUARD)
        # TIME-tmp1: and no longer than the attempt's share of the flow run's one clock (and a little more: the native
        # run, capped at the share, hands over first with its reason)
        from meshpipeline.contracts import run_clock as _clock
        _guard_s, _by_clock = _clock.attempt_guard(attempt.workspace, _guard_s)
        _rule = _clock.RULE if _by_clock else _rule
        _driver_s, _ = _clock.attempt_guard(attempt.workspace,
                                            within_handback(attempt.workspace, budget.driver_remaining_s))
        # TIME-tmp1: every plan this attempt makes (a driver's, the AI loop's, the rules plan's) is held to what fits
        # its share of the run's time - its deadline, told before it plans (engines/cell_need.fit_to_share)
        from meshpipeline.engines.cell_need import fit_to_share as _fit_to_share
        with _det.recording() as _attempt_rec, _fit_to_share(attempt.workspace):
            outcome, _stopped_held = await _held_to_handback(
                invoke.run_attempt(attempt, state, job_id=job_id, publish=_publish, timeout_s=_guard_s,
                                   driver_timeout_s=_driver_s),
                attempt.workspace, job_id=job_id)
            if outcome.timed_out:
                _det.note_guard_trip("builder.attempt", rule=TIME_HELD_ATTEMPT if _stopped_held else _rule,
                                     guard_s=float(_guard_s))
        _det.write_guard_trips(attempt.workspace, [
            t for t in _attempt_rec.guard_trips
            if t not in _det.guard_trips(attempt.workspace)])
    else:
        logger.error("Builder: engine staging failed - the attempt ends on it, nothing runs - "
                     "job_id=%s: %s", job_id, _staging.builder_text)
        outcome = invoke.TurnOutcome()

    if outcome.provider_failed:
        attempt_capture.record_attempt(job_id, attempt=attempt, outcome=outcome)
        # An API failure routes to the failure sink; execution truth is the executor's to write.
        return _patch(retry_count=attempt.retry_count, api_failure=outcome.api_failure)

    # A STOP: the retry a review rejection caused wrote exactly the case that review rejected, so
    # the driver built nothing. No attempt is spent - the attempt counter and the workspace stay on
    # the reviewed mesh, so the run ends on the verdict, findings and mesh that review actually
    # judged, not on an empty workspace the executor would report as a mesher crash.
    stopped = outcome.repeats_reviewed_case
    verdict: noop_mod.NoopVerdict | None = None
    if stopped:
        logger.warning("Builder stop: retry %d would rebuild the mesh the review rejected - "
                       "ending on that review - job_id=%s", attempt.retry_count, job_id)
    elif _staging is not None:
        # an ordinary turn that authored nothing - never a no-op of the builder's making
        verdict = noop_mod.NoopVerdict(
            repeated=False, consecutive=int(state.get("builder_noop_count", 0) or 0),
            retry_count=attempt.retry_count)
    else:
        verdict = noop_mod.assess(
            before=authored_before,
            after=(noop_mod.authored_digest(attempt.workspace, attempt.engine)
                   if authored_before else ""),
            carried_count=state.get("builder_noop_count", 0),
            retry_count=attempt.retry_count)
        if verdict.repeated:
            logger.warning("Builder retry no-op: authored mesh spec unchanged - hash=%s "
                           "consecutive_noops=%d - job_id=%s",
                           authored_before, verdict.consecutive, job_id)
            if review_caused_retry(state):
                # THE SAME STOP, for any engine: the retry a review asked for authored exactly the
                # case that review saw. An engine without a pre-mesh check (the tool loop) has
                # already re-run its mesher by now, but its mesh is the one already reviewed - the
                # run ends on that review instead of validating and judging it again.
                stopped, verdict = True, None
                logger.warning("Builder stop: review retry %d authored the reviewed case again - "
                               "ending on that review - job_id=%s", attempt.retry_count, job_id)
        if verdict is not None and verdict.budget_exhausted:
            logger.error("Builder: %d consecutive no-ops - exhausting retry budget - job_id=%s",
                         verdict.consecutive, job_id)
        logger.info("Builder finished - job_id=%s mode=%s attempt=%d workspace=%s",
                    job_id, mode, attempt.retry_count, attempt.workspace)

    # THE ATTEMPT'S ONE CLOSING NOTE, whichever way it ended. An engine's deterministic driver
    # takes no tool steps, so "0 steps" read as "did nothing" on every snappy attempt - count
    # steps only where there are steps to count. And only a mesh is "built": an attempt that
    # stopped before its mesher said "Mesh built" too (jobs d20ad762, 26f5429a).
    _steps = len(attempt.tool_calls)
    # THE DESIGN THIS ATTEMPT MESHED, for every engine (contracts/mesh_design): the engine's own
    # path says it as its mesher starts; this catches a path that never did.
    if _staging is None and not stopped:
        from meshpipeline.engines.live_estimate import planned_live_count
        await mesh_design.apublish(_publish, job_id=job_id, workspace=attempt.workspace,
                                   planned=planned_live_count(attempt.engine, attempt.workspace),
                                   attempt=attempt.retry_count, unsaid_only=True)
    await _publish.anote(
        _REVIEWED_CASE_REPEATS_NOTE if stopped
        else _staging_note(attempt, _staging) if _staging is not None
        else _closing_note(attempt, _steps,
                           meshers_started(native_runs(attempt.workspace))),
        op_id=f"{'review-repeat-stop' if stopped else 'built'}:{attempt.retry_count}")

    attempt_capture.record_attempt(job_id, attempt=attempt, outcome=outcome, noop=verdict)
    if verdict is None:
        return _patch(retry_count=int(state.get("retry_count", 0) or 0),
                      noop_count=state.get("builder_noop_count", 0),
                      workspace=str(state.get("openfoam_workspace") or ""),
                      stop=STOP_REVIEWED_CASE_REPEATS)
    return _patch(retry_count=verdict.retry_count, noop_count=verdict.consecutive)


def _staging_note(attempt, refusal) -> str:
    from meshpipeline.contracts.failure_cause import clean_reason, engine_who
    facts = refusal.facts or {}
    who = engine_who(facts, str(attempt.engine or ""), "the engine", article="the")
    return (f"{who[:1].upper()}{who[1:]} could not prepare its input from your file: "
            f"{clean_reason(facts.get('reason')) or 'staging failed'}. No mesher was started.")


def _closing_note(attempt, steps: int, started: int | None) -> str:
    """What the attempt produced, said as what it was: a mesh on disk (the engine's declared
    deliverable marker), no mesher started at all, or no mesh on disk otherwise. A record this
    process does not have (None) claims nothing beyond whether the mesh is on disk."""
    from meshpipeline.engines.registry import get_spec
    try:
        d = get_spec(attempt.engine).deliverable
        built = d is not None and (attempt.workspace / d.marker).exists()
        if built:
            # TIME-tmp1: an engine stopped at its share of the run's clock left only its background cells on disk (the
            # owner part B's snapped attempt said "Mesh built" over a 0.3 M-cell block, 4 Dec)
            from meshpipeline.engines.clock_stop import stepped_aside_here
            built = not stepped_aside_here(attempt.workspace)
    except Exception:  # noqa: BLE001 - a note never decides anything
        built = True
    if built:
        return f"Mesh built - {steps} steps" if steps else "Mesh built"
    if started == 0:
        return "No mesh was built: the mesher was not started in this attempt"
    return "No mesh came out of this attempt"


#: What the user reads when a review's retry would have rebuilt the mesh that review rejected.
_REVIEWED_CASE_REPEATS_NOTE = (
    "Stopping: the review asked for changes this rebuild cannot make - the revised plan writes "
    "exactly the mesh the review just rejected. Building it again would only repeat that mesh, "
    "so this run ends on that review.")
