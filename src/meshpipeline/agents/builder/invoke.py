# Responsibility: Classify how one builder turn ended, and turn that into the attempt's outcome.
# Boundaries: classification of an already-finished turn.
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from meshpipeline.agents.builder.attempt import BuilderAttempt
from meshpipeline.agents.builder.driver_run import STOP_REVIEWED_CASE_REPEATS, BuilderDriverRun
from meshpipeline.application.execution_publisher import StaleExecutionPublish
from meshpipeline.contracts.agent_loop import LoopExit
from meshpipeline.contracts.event_stream import ExecutionEventPublisher

# Module scope, as `agent.py` had it: the engine-spec lookup is a real seam that callers and tests
# resolve through this module, and a function-local import would silently rebind past any of them.
from meshpipeline.engines.registry import get_spec

logger = logging.getLogger(__name__)

#: The marker the tool loop raises a provider outage as.
API_FAILURE_MARK = "[API_FAILURE]"


@dataclass(frozen=True)
class TurnOutcome:

    spec_authored: bool = False
    final_text: str = ""
    messages_out: list = field(default_factory=list)
    api_failure: str = ""
    timed_out: bool = False
    #: an engine driver's declared STOP (driver_run.STOP_*): it built nothing on purpose, and
    #: says why. Empty on every ordinary turn.
    driver_stop: str = ""

    @property
    def provider_failed(self) -> bool:
        return bool(self.api_failure)

    @property
    def repeats_reviewed_case(self) -> bool:
        return self.driver_stop == STOP_REVIEWED_CASE_REPEATS


#: The driver markers that are stops the graph acts on - every other marker stays diagnostics only.
_DRIVER_STOPS = frozenset({STOP_REVIEWED_CASE_REPEATS})


async def _run_engine_driver(driver, attempt: BuilderAttempt, state, *, job_id: str,
                             publish: ExecutionEventPublisher,
                             timeout_s: int) -> tuple[bool, str, str]:
    from meshpipeline.application import execution_fence as fence

    run = BuilderDriverRun(
        job_id=job_id, engine=attempt.engine, mode=attempt.mode,
        pipeline_attempt=int(state.get("retry_count", 0) or 0),
        agent_attempt=int(state.get("retry_count", 0) or 0),
        deadline_s=float(timeout_s))
    exit_reason, marker = LoopExit.policy_abort, ""
    try:
        spec_authored, final_text, outcome = await driver(
            attempt.workspace, state, job_id=job_id, publish=publish,
            source_path=attempt.source_path, run=run)
        exit_reason, marker = outcome.exit, outcome.failure_marker
    except fence.StaleWorkerFenced:
        # No authoritative record - only the breadcrumb. The exception propagates to the boundary
        # that owns generation semantics.
        run.superseded()
        raise
    except asyncio.CancelledError:
        # CANCELLED. No authoritative record - the same rule the canonical loop follows. The driver
        # did not fail; the run was torn down, and `builder_driver_raised` would be a false account
        # of why this attempt ended.
        raise
    except BaseException:
        run.finish(exit=LoopExit.executor_failed, failure_marker="builder_driver_raised")
        raise
    else:
        run.finish(exit=exit_reason, failure_marker=marker)
    return spec_authored, final_text, (marker if marker in _DRIVER_STOPS else "")


def _broken_mesh_moves_to(state) -> str:
    """The fallback ladder's answer, asked before the attempt: the engine a broken mesh would move
    this run to ('' when it would stay, or when it cannot be said - the attempt then runs as it
    always did)."""
    try:
        from meshpipeline.pipeline.engine_fallback import moves_on_from_broken_mesh
        return moves_on_from_broken_mesh(state)
    except Exception:  # noqa: BLE001 - advice to the builder never stops an attempt
        logger.warning("builder: could not tell where a broken mesh would move this run",
                       exc_info=True)
        return ""


async def _run_shared_loop(attempt: BuilderAttempt, state, *, job_id: str,
                           publish: ExecutionEventPublisher,
                           timeout_s: int, provider_call=None) -> tuple[str, list]:
    from meshpipeline.agents.builder.loop import _run_tool_loop

    return await _wait_on_model_time(
        _run_tool_loop(
            attempt.messages, attempt.workspace,
            job_id=job_id,
            user_id=state.get("user_id", ""),
            max_rounds=attempt.max_rounds,
            mode=attempt.mode,
            tool_calls_out=attempt.tool_calls,
            publish=publish,
            engine=attempt.engine,
            loop_timeout=timeout_s,          # at most the aggregate budget remaining
            # SOFT authoring input only: shifts the engine's own recommendation, never a gate, a
            # hard limit, a required artifact, or review.
            mesh_fidelity=str(state.get("effective_mesh_fidelity", "") or ""),
            attempt=int(state.get("retry_count", 0) or 0),
            # THE verified execution geometry, read from state ONCE and handed down typed. Tools
            # never re-derive it: a workspace file names no unit, so a tool holding only a path
            # cannot tell a millimetre part from a metre one.
            geometry=attempt.geometry,
            execution_id=str(state.get("execution_id", "") or ""),
            execution_generation=attempt.generation,
            # The engineer's flags, so submit_mesh can require a declaration per flag.
            user_dispute=state.get("user_dispute") or None,
            # Where a BROKEN mesh moves this run, so run_mesh does not re-run this engine on it
            broken_mesh_moves_to=_broken_mesh_moves_to(state),
            # The user's own notes (contracts/user_notes): submit_mesh may then carry one plain
            # line on what the build did with them. Passed only when there are some.
            **({"user_notes": list(state["user_notes"])} if state.get("user_notes") else {}),
            **({"provider_call": provider_call} if provider_call is not None else {}),
        ),
        timeout=timeout_s,
    )


def _ran_a_mesher(attempt: BuilderAttempt) -> bool:
    for c in attempt.tool_calls or ():
        name = (c.get("tool") or c.get("name")) if isinstance(c, dict) else getattr(c, "name", "")
        if str(name or "") in ("run_mesh", "submit_mesh"):
            return True
    return False


#: AIG-4: an attempt whose engine handed the run on is not built again by the rules plan
HANDED_ON_RULE = "AIG-4"
#: TIME-26: an attempt whose own work outlived its guard is that guard's trip, never a second copy of the work
NO_SECOND_COPY_RULE = "TIME-26"


def _own_work_still_running(attempt: BuilderAttempt) -> bool:
    """TIME-26: whether a tool call of this attempt (staging, a mesh run) is still working in its thread."""
    try:
        from meshpipeline.agents.builder.executor import tool_work_running
        return tool_work_running(attempt.workspace)
    except Exception:  # noqa: BLE001 - a question about the attempt never stops it
        return False


def _handed_on(attempt: BuilderAttempt) -> str:
    """AIG-4: the guidance of the run_mesh that handed the run on (tools/meshing.HANDS_OFF: no mesh, and none this
    engine makes of this case with this plan - abc 63401's dropped opening), or '' when none did."""
    import json

    from meshpipeline.agents.builder.tool_context import HANDS_OFF
    for c in attempt.tool_calls or ():
        if not isinstance(c, dict) or str(c.get("tool") or c.get("name") or "") != "run_mesh":
            continue
        try:
            out = json.loads(str(c.get("raw_output") or ""))
        except ValueError:
            continue
        if isinstance(out, dict) and out.get(HANDS_OFF):
            return str(out.get("guidance") or "the engine handed the run on")
    return ""


async def _run_rules_plan(attempt: BuilderAttempt, state, *, job_id: str,
                          publish: ExecutionEventPublisher, timeout_s: int, why: str) -> TurnOutcome:
    """AIG-1: this attempt is built by the rules plan (engines/rules_plan) - the same
    tools, validation and gates - because the AI gave no mesh (`why`). Never an api_failure: the
    rules plan asks no provider, so a model outage can neither retry nor fail the run."""
    from meshpipeline.engines.rules_plan import RULE, RulesBuilder
    logger.warning("Builder: the rules plan builds this attempt (%s) - engine=%s job_id=%s",
                   why, attempt.engine, job_id)
    try:
        from meshpipeline.contracts import decision_record as dr
        dr.cite(job_id, stage="builder", decided="who built the attempt", value="rules plan", rule=RULE,
                inputs={"why": why, "engine": attempt.engine,
                        "attempt": int(state.get("retry_count", 0) or 0)},
                alternatives=["the AI builder"],
                words=f"the AI builder gave no mesh ({why}); the rules plan built this attempt")
    except Exception:  # noqa: BLE001 - a record never changes the build
        logger.debug("builder: why record not kept", exc_info=True)
    final_text, messages_out = await _run_shared_loop(
        attempt, state, job_id=job_id, publish=publish, timeout_s=timeout_s,
        provider_call=RulesBuilder(attempt.engine, state))
    return TurnOutcome(spec_authored=True, final_text=final_text, messages_out=messages_out)


async def _wait_on_model_time(work, *, timeout: float, poll_s: float = 5.0):
    """The loop's outer guard on MODEL time (agents/loop/budget.wait_on_model_time)."""
    from meshpipeline.agents.loop.budget import wait_on_model_time
    return await wait_on_model_time(work, timeout=timeout, poll_s=poll_s)


def _driver_for(spec, state):
    """The engine's deterministic driver for this run (EngineSpec.build_driver_for), or None."""
    if getattr(type(spec), "build_driver_for", None) is None:
        return getattr(spec, "build_driver", None)       # a declaration without per-run drivers
    return spec.build_driver_for(state)


def takes_driver(attempt: BuilderAttempt, state) -> bool:
    """Whether this attempt runs the engine's deterministic driver (and so is held to the pipeline's
    time, not the model loop's budget). An engine that cannot be resolved answers False - the model
    loop's rules, as before."""
    try:
        return _driver_for(get_spec(attempt.engine), state) is not None
    except Exception:  # noqa: BLE001 - a question about the budget never stops an attempt
        return False


async def _read_flow_requirements(attempt: BuilderAttempt, state, *, job_id: str, publish) -> None:
    """The flow route's reading of the notes (engines/cfd_requirements.read_for_attempt), for every CFD engine.
    Never fails an attempt (but a fenced worker's stale publish)."""
    from meshpipeline.engines import cfd_engineer as CE
    from meshpipeline.engines import cfd_requirements as CR
    try:
        ws = getattr(attempt, "workspace", None)
        if ws is None or attempt.engine not in CR.ENGINES or not CR.flow_run(ws, state):
            return
        if CE.engineer_reads_words(str(attempt.engine or ""), state):
            # THE ENGINEER READS THE WORDS (Areen, 16 Dec: Opus governs): no second reading of them under its run
            return
        await CR.read_for_attempt(ws, state, job_id=job_id, publish=publish, engine=str(attempt.engine or ""))
    except StaleExecutionPublish:
        raise
    except Exception:  # noqa: BLE001 - the notes never stop a mesh
        logger.warning("Builder: the flow notes were not read - job_id=%s", job_id, exc_info=True)


async def run_attempt(attempt: BuilderAttempt, state, *, job_id: str,
                      publish: ExecutionEventPublisher,
                      timeout_s: int, driver_timeout_s: int | None = None) -> TurnOutcome:
    from meshpipeline.application import execution_fence as fence

    try:
        # NOTE-10 / CFDREQ-1: THE USER'S MESH REQUIREMENTS on a flow mesh, read once for this attempt and kept in its
        # workspace - every CFD engine reads them through engines/cfd_requirements.requirements_for. No notes: no
        # model is asked and nothing is written (the attempt is exactly what it always was)
        await _read_flow_requirements(attempt, state, job_id=job_id, publish=publish)
        # the engine's deterministic driver FOR THIS RUN (gmsh: the FEA driver for a 3D structural
        # solid, and the model-led loop for everything else)
        driver = _driver_for(get_spec(attempt.engine), state)
        if driver is not None:
            logger.info("Builder: %s's deterministic driver (%s.%s) takes this attempt - no model loop "
                        "- job_id=%s", attempt.engine, getattr(driver, "__module__", "?"),
                        getattr(driver, "__name__", "?"), job_id)
            # A DETERMINISTIC DRIVER plans its own work and guards each pass by it (the FEA driver,
            # PLAN-fea-13): it may use what the builder has left, not the model loop's per-turn slice
            spec_authored, final_text, stop = await _run_engine_driver(
                driver, attempt, state, job_id=job_id, publish=publish,
                timeout_s=int(driver_timeout_s) if driver_timeout_s else timeout_s)
            return TurnOutcome(spec_authored=spec_authored, final_text=final_text,
                               driver_stop=stop)
        from meshpipeline.engines import rules_plan as rb
        if not rb.covers(attempt.engine):
            final_text, messages_out = await _run_shared_loop(
                attempt, state, job_id=job_id, publish=publish, timeout_s=timeout_s)
            return TurnOutcome(spec_authored=True, final_text=final_text, messages_out=messages_out)
        if not rb.BUILDER_AI:
            return await _run_rules_plan(attempt, state, job_id=job_id, publish=publish,
                                         timeout_s=timeout_s, why="BUILDER_AI is off")
        # THE AI BUILDS FIRST; THE RULES PLAN WHEN IT GIVES NO MESH (AIG-1). A provider outage, a
        # model that ran out of time, raised, or ended its rounds without submitting never fails or
        # retries the run: the same attempt is built by the rules plan.
        why = ""
        final_text, messages_out = "", []
        try:
            final_text, messages_out = await _run_shared_loop(
                attempt, state, job_id=job_id, publish=publish, timeout_s=timeout_s)
        except (fence.StaleWorkerFenced, StaleExecutionPublish, asyncio.CancelledError):
            raise
        except TimeoutError:
            if _own_work_still_running(attempt):
                # TIME-26: the guard ran out while the attempt's own staging or mesh run was still working in its
                # thread - the time went to that work, not to the model. The rules plan would start the same work
                # again beside it (abc 00136432's wrap step: two copies, an hour each, neither finished): the
                # attempt is the guard's trip, and the ladder decides what comes next
                logger.warning("Builder: the attempt's guard ran out while its own mesh step was still working - "
                               "no second copy of that work is started (%s) - job_id=%s", NO_SECOND_COPY_RULE,
                               job_id)
                return TurnOutcome(timed_out=True)
            why = "the AI builder ran out of time"
        except RuntimeError as exc:
            why = (f"the AI builder was unavailable ({str(exc).replace(f'{API_FAILURE_MARK} ', '')})"
                   if API_FAILURE_MARK in str(exc) else f"the AI builder raised {type(exc).__name__}")
            if API_FAILURE_MARK not in str(exc):
                logger.exception("Builder unexpected RuntimeError - job_id=%s", job_id)
        except Exception as exc:  # noqa: BLE001 - an AI error falls back to the rules
            logger.exception("Builder unexpected error - job_id=%s", job_id)
            why = f"the AI builder raised {type(exc).__name__}"
        handed = "" if why or final_text else _handed_on(attempt)
        if handed:
            # AIG-4: the engine handed the run on - the rules plan would run the same plan into the same
            # failure (abc 63401: 4.5 more minutes for the same zero-face outlet_3); the ladder decides next
            logger.warning("Builder: the engine handed the run on; the rules plan does not repeat it (%s, %s) - "
                           "job_id=%s", HANDED_ON_RULE, handed[:200], job_id)
            return TurnOutcome(spec_authored=True, final_text=final_text, messages_out=messages_out)
        if not why and not final_text:
            why = ("the AI builder ended its rounds without submitting a mesh"
                   if _ran_a_mesher(attempt) else "the AI builder ended its rounds without running a mesher")
        if why:
            # TIME-27: no later than the kept mesh's hand-back time - the AI builder already spent part of it
            from meshpipeline.contracts.native_time import within_handback
            try:
                return await _run_rules_plan(attempt, state, job_id=job_id, publish=publish,
                                             timeout_s=within_handback(attempt.workspace, timeout_s), why=why)
            except (fence.StaleWorkerFenced, StaleExecutionPublish, asyncio.CancelledError, TimeoutError):
                raise
            except Exception:  # noqa: BLE001 - LOOP-tmp1: the rules plan's own crash is no provider outage
                # A crash INSIDE the rules plan is ours, not the AI provider's: it is never wrapped as a transient
                # and replayed unchanged (two more identical crashes, 90 s apart) - the attempt ends here and the
                # ladder decides what comes next
                logger.exception("Builder: the rules plan raised - the attempt ends without an API-failure replay "
                                 "(LOOP-tmp1) - job_id=%s", job_id)
                return TurnOutcome()
        return TurnOutcome(spec_authored=True, final_text=final_text, messages_out=messages_out)
    except (fence.StaleWorkerFenced, StaleExecutionPublish):
        # SUPERSESSION, not a Builder failure. This worker lost execution ownership: a newer
        # generation is authoritative, has its own workspace and will produce its own result. It
        # used to fall into the generic RuntimeError branch, be swallowed, and return an
        # ordinary-looking Builder state dict a reader could mistake for current output.
        # Do not assert WHY. This handler cannot see whether a newer generation exists; it only
        # knows this worker's publication was refused. Claiming supersession sent a reader to
        # look for a competing generation that the job row proves never existed.
        logger.error("Builder: lost execution ownership mid-attempt - job_id=%s; this worker may "
                     "no longer publish. Writing no state.", job_id)
        raise
    except asyncio.CancelledError:
        # Never converted, never recorded, never swallowed.
        raise
    except TimeoutError:
        logger.error("Builder asyncio timeout - job_id=%s", job_id)
        return TurnOutcome(timed_out=True)
    except RuntimeError as exc:
        if API_FAILURE_MARK in str(exc):
            failure = str(exc).replace(f"{API_FAILURE_MARK} ", "")
            logger.error("Builder API failure - job_id=%s: %s", job_id, failure)
            return TurnOutcome(api_failure=failure)
        logger.exception("Builder unexpected RuntimeError - job_id=%s", job_id)
        return TurnOutcome()
    except Exception:
        logger.exception("Builder unexpected error - job_id=%s", job_id)
        return TurnOutcome()


__all__ = ["API_FAILURE_MARK", "TurnOutcome", "run_attempt"]
