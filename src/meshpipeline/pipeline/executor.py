# Responsibility: Run the engine and evaluate its declared gates.
# Boundaries: execution and measurement; it forms no quality opinion beyond the declared bars and renders nothing.
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import meshpipeline.settings.policy as polcfg
from meshpipeline.application.execution_publisher import execution_publisher
from meshpipeline.capture.logger import TrainingLogger
from meshpipeline.contracts.failure_cause import SEAM_CAUSES
from meshpipeline.engines import resolution_policy as _rp
from meshpipeline.engines.runtime import get_engine

logger = logging.getLogger(__name__)

# PipelineState is the inter-node contract (defined in graph.py). Imported under
# TYPE_CHECKING only - annotations are strings here, so this adds typing/IDE support
# without a runtime import (which would cycle: graph imports these node modules).
if TYPE_CHECKING:
    from meshpipeline.contracts.pipeline_state import PipelineState


def _mesh_on_disk(engine: str, workspace) -> bool:
    """Whether the engine's declared deliverable marker exists - asked of the spec, never a path
    guessed here. A big deck kept in the bucket is this run's deck all the same (engines/bucket_files,
    RUN-7: the same rule as engines/manifest and the delivery). An engine that cannot be resolved
    counts as having no mesh."""
    try:
        from meshpipeline.engines.bucket_files import present
        from meshpipeline.engines.registry import get_spec
        d = get_spec(engine).deliverable
        return d is not None and ((Path(workspace) / d.marker).exists() or present(workspace, d.marker))
    except Exception:  # noqa: BLE001
        return False


def _fea_past_limits(q) -> list[str] | None:
    """The FEA rows (VER-2) a mesh's quality record misses, read exactly as the verdict and the result
    screen read them (engines/verdict_limits.fea_limits, contracts/decision_record.limit_met), so the
    live quality line never calls a mesh good that the verdict then lists. None for a record that is
    not an FEA mesh's (a CFD mesh keeps its own line)."""
    if not isinstance(q, dict):
        return None
    try:
        from meshpipeline.contracts.decision_record import limit_met
        from meshpipeline.engines.verdict_limits import fea_limits
        rows = fea_limits(q)
    except Exception:  # noqa: BLE001 - the line is said from the older reading, never a run failed
        return None
    if not rows:
        return None
    return [str(r.get("label") or r.get("key")) for r in rows
            if limit_met(r.get("measured"), str(r.get("op")), r.get("limit")) is False]


def _cfd_past_limits(manifest, state=None) -> list[str] | None:
    """VER-26: the VER-2 rows a delivered FLOW mesh misses, read from its manifest exactly as the verdict reads them
    (engines/verdict_limits.inputs_for, contracts/decision_record.missed_limits), so the live line says "Quality
    looks good" only when the verdict's whole table is met - never from the worst angle and skewness alone. None
    when the manifest cannot be read (the line then says the mesh is built, and no more)."""
    if not isinstance(manifest, dict) or not isinstance(manifest.get("quality"), dict):
        return None
    from meshpipeline.contracts.mesh_purpose import is_fea_mesh
    if is_fea_mesh(manifest["quality"]):
        return None   # NODE-4: an FEA mesh, whichever route built it, keeps its own line (_fea_past_limits)
    try:
        from meshpipeline.contracts.decision_record import missed_limits
        from meshpipeline.engines.verdict_limits import inputs_for
        try:
            from meshpipeline.pipeline.engine_fallback import REQ_PRISM_LAYERS, plan_requirements
            layers = REQ_PRISM_LAYERS in plan_requirements(state or {})
        except Exception:  # noqa: BLE001 - an unreadable plan holds the mesh to no layer limit, as the verdict does
            layers = False
        inputs = inputs_for(engine=str(manifest.get("mesh_mode") or ""),
                            topology=str(manifest.get("flow_topology") or ""), manifest=manifest, valid=True,
                            layers_planned=layers)
        return [str(r.get("label") or r.get("key")) for r in missed_limits(inputs)]
    except Exception:  # noqa: BLE001 - the line says less, never a run failed
        return None


def _case_contract_refusal(workspace, job_id: str):
    """The patch-contract launch check's recorded refusal (engines/case_contract.py), as the one
    pre-flight record the executor reports - gate patch_contract, cause contract_mismatch, its
    own problem list as the facts. The operator record it always carried is kept: a dead letter
    naming the mismatch as an INTERNAL defect, because the renderer that wrote the case is ours."""
    from meshpipeline.engines.case_contract import refusal_of
    refused = refusal_of(workspace)
    if not refused:
        return None
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.preflight import PreflightRefusal
    from meshpipeline.errors import FailureClass, record_dead_letter
    problems = [str(p) for p in refused.get("problems") or []]
    detail = "; ".join(problems)
    logger.error("Executor: the written case does not match the approved patches - no mesh was "
                 "run - job_id=%s: %s", job_id, detail)
    record_dead_letter(job_id, FailureClass.INTERNAL, "case_contract",
                       f"{refused.get('engine', '')} case written against the approved patch "
                       f"contract does not match it: {detail}")
    written = refused.get("written")
    return PreflightRefusal(
        gate="patch_contract", cause=FailureCause.CONTRACT_MISMATCH,
        builder_text=f"[CASE_CONTRACT_MISMATCH] {detail}",
        facts={"problems": problems,
               "present": sorted(written) if isinstance(written, dict) else [],
               "before_meshing": True})


def _engine_label(state) -> str:
    try:
        from meshpipeline.engines.registry import engine_label
        return engine_label(state.get("engine", "")) or ""
    except Exception:  # noqa: BLE001
        return str(state.get("engine", "") or "")


def _gate_statement(engine: str, gate_key: str) -> str:
    """What a gate proves, in the engineer's words (GateSpec.proves) - never the internal key."""
    try:
        from meshpipeline.engines.registry import get_spec
        for g in get_spec(engine).gates:
            if g.key == gate_key:
                return g.proves or g.key
    except Exception:  # noqa: BLE001
        pass
    return {"domain_extent": "The far-field domain is the size you asked for",
            # agents/builder/attempt.STAGING_GATE: the engine's own preparation of the file
            "staging": "The engine prepared its input from your file",
            # engines/fea_driver.py: the FEA plan's checks before meshing (PLAN-fea-8)
            "fea_plan": "The FEA mesh plan fits the detail level, for one solid part",
            "fea_guard": "The FEA mesher finished within its guard clock",
            # engines/fea_driver.NOT_RUN_GATE (RUN-4): our side started the mesher's machine
            "fea_dispatch": "The FEA mesher's machine was started and its result came back",
            # agents/builder/attempt.carry_last_verdict: the run's time ran out before a mesher
            "builder_budget": "The run had time left to build the mesh"}.get(
        gate_key, "The mesh setup matches what you approved")


def _gate_cause(engine: str, gate_key: str, feedback: object) -> str:
    """The cause a failed gate reports: the one its check named (a GateFeedback), else the one
    its GateSpec declares, else a seam's. '' when nothing names one - then no cause is claimed."""
    from meshpipeline.engines.gates import cause_of
    named = cause_of(feedback)
    if named:
        return named
    try:
        from meshpipeline.engines.registry import get_spec
        for g in get_spec(engine).gates:
            if g.key == gate_key and g.cause:
                return str(g.cause)
    except Exception:  # noqa: BLE001
        pass
    seam = SEAM_CAUSES.get(gate_key)
    return seam.value if seam is not None else ""


def _meshers_started(workspace) -> int | None:
    from meshpipeline.contracts.mesh_execution import meshers_started, native_runs
    return meshers_started(native_runs(workspace))


def _manifest_stamp(workspace) -> tuple[int, int] | None:
    """(mtime_ns, size) of the workspace's mesh manifest, or None when there is none - so the
    executor can tell a manifest THIS finalize wrote from one left by an earlier pass."""
    try:
        st = (Path(workspace) / "mesh_manifest.json").stat()
    except (OSError, TypeError, ValueError):
        return None
    return st.st_mtime_ns, st.st_size


def _broken_mesh(workspace, before: tuple[int, int] | None) -> list[str]:
    """The fatal checkMesh defects of the mesh this finalize just judged - read from the manifest
    it wrote, and only when it wrote one (a manifest left from before says nothing about this
    mesh). [] when there is no such manifest or the mesh had no fatal defect."""
    now = _manifest_stamp(workspace)
    if now is None or now == before:
        return []
    try:
        quality = (json.loads((Path(workspace) / "mesh_manifest.json").read_text()) or {}).get(
            "quality") or {}
    except (OSError, ValueError, AttributeError):
        return []
    fatal = quality.get("fatal") if isinstance(quality, dict) else None
    return [str(x) for x in fatal if str(x).strip()] if isinstance(fatal, list) else []


def _past_run_share(workspace) -> bool:
    """TIME-tmp1: the engine was stopped at its share of the run's clock (engines/clock_stop.write_step_aside). That
    stop is the attempt's verdict even when a guard clock tripped at the same moment (the share IS that guard's bound):
    the run hands over or ends on its spent clock, never replays the attempt as an infrastructure stop (4 Dec, owner
    part B: snappyHexMesh cut at 36 min was read as a guard trip and routed to a replay)."""
    from meshpipeline.engines.clock_stop import stepped_aside_here
    return stepped_aside_here(workspace)


def _engineer_built(workspace) -> bool:
    """The AI mesh engineer built and chose the mesh in this workspace (CFD hex core or FEA solid)."""
    from meshpipeline.engines.cfd_engineer import is_engineer_cfd
    from meshpipeline.engines.fea_engineer import is_engineer_workspace
    try:
        return bool(is_engineer_cfd(workspace) or is_engineer_workspace(workspace))
    except Exception:       # a record that cannot be read is not the engineer's
        return False


def refusal_stands_over_mesh(refusal) -> bool:
    """INS-36: a refusal written AFTER a mesh was built about that mesh (an opening it lost, in the plan-time stop's
    words) is the attempt's verdict - the mesh on disk is not judged over it again into a manifest error. TIME-15: so is
    the CAD check's refusal of a mesh as built that missed more of the CAD than a rescue could bring back (it was not
    rescued, so its cells were never meant to be judged)."""
    facts = getattr(refusal, "facts", None) or {}
    if facts.get("run_clock_share"):
        # TIME-tmp1: the mesher was stopped at its share of the run's clock - what it left on disk is no mesh
        return True
    if facts.get("launch_failed"):
        # the mesher never started (engines/snappy/drivers._stop_on_launch_failure): whatever is on disk is no mesh
        return True
    # TIME-28: a cfMesh step stopped by its budget after the mesh was built, with nothing valid in hand - handed on
    return bool(facts.get("after_build") and (facts.get("port_region_dropped") or facts.get("fidelity_first")
                                              or facts.get("step_budget")))


#: ENG-tmp4: a sound mesh refused by one check stays deliverable when the checks after it refuse it only on refusals a
#: sound mesh is delivered on (engine_fallback.DELIVERABLE_GATES) - each said beside it. On 4 Dec a production-grade
#: 4.89 M-cell mesh refused for its wall-function layer was dropped this way, and the run went on to a wrap.
RULE_KEPT_WITH_ALL = "ENG-tmp4"


def rest_deliverable(gates: tuple, ctx, quality) -> tuple[bool, str, object, list[dict]]:
    """Run the checks after a deliverable refusal: (ok, the check that refused it for good, its words, the concerns of
    the later checks that refused it on a deliverable refusal). Each later refusal that is itself deliverable is kept as a
    concern and the checks after IT still run; one that is not (broken cells, nothing measured) ends it, not ok."""
    from meshpipeline.engines.gates import facts_of, run_gates
    from meshpipeline.pipeline import engine_fallback as _lad
    also: list[dict] = []
    rest = tuple(gates)
    while rest:
        ok, key, why = run_gates(rest, ctx)
        if ok:
            return True, "", "", also
        concern = _lad.deliverable_refusal(key, quality, facts_of(why),
                                           proves=next((g.proves or "" for g in rest if g.key == key), ""))
        if concern is None:
            return False, key, why, also
        also.append(concern)
        keys = [g.key for g in rest]
        rest = rest[keys.index(key) + 1:] if key in keys else ()
    return True, "", "", also


def _attempt_ending(trips) -> list[dict]:
    """The guard trips that end an attempt (TIME-3, TIME-5). A wait's guard (TIME-4: the engine
    order, the intake recommendation, the geometry naming) is that step failing, not the
    attempt; a trip that kept a valid mesh already in hand (TIME-8) lets the attempt go on to its
    checks with that mesh."""
    from meshpipeline.contracts.work_limits import ends_attempt
    return [dict(t) for t in (trips or ()) if isinstance(t, dict) and ends_attempt(t)]


def _guard_trip(state, workspace) -> dict:
    """The guard trip that stopped this attempt ({} when none): one recorded beside the case
    (engines/determinism.guard_trips: the builder's own clocks, a step inside a native run), or
    the attempt's last native run stopped at its guard (contracts/mesh_execution.native_runs)."""
    from meshpipeline.engines import determinism as det
    trips = _attempt_ending(det.guard_trips(workspace))
    if trips:
        return trips[0]
    try:
        from meshpipeline.contracts.mesh_execution import native_runs
        runs = native_runs(workspace)
    except Exception:  # noqa: BLE001 - a record that cannot be read says nothing
        runs = None
    launched = [r for r in (runs or []) if not r.get("refused_before_launch")]
    if launched and launched[-1].get("timed_out"):
        return {"where": str(launched[-1].get("engine") or state.get("engine") or "the mesher"),
                "native_run": True}
    return {}


async def _guard_failure(state, trip: dict, pub) -> dict:
    """The executor's account of an attempt a guard clock stopped: ENGINE_TIMED_OUT with the trip
    as its `guard` fact, so route_after_executor replays it (TIME-3) and, past the replay, the user
    reads "ran out of time" - never a verdict about the mesh."""
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.contracts.work_limits import trip_words
    job_id = state.get("job_id", "unknown")
    words = trip_words(trip)
    logger.warning("Executor: %s - an infrastructure stop, nothing judged - job_id=%s",
                   words, job_id)
    await pub.acheck("The mesh run finished inside its guard clock", ok=False)
    facts: dict = {"engine": _engine_label(state), "guard": dict(trip)}
    started = _meshers_started(state.get("openfoam_workspace", ""))
    if started is not None:
        facts["meshers_started"] = started
    return {
        "executor_success": False,
        "executor_output": f"[GUARD_CLOCK] {words}",
        "executor_failed_gate": "finalize",
        "executor_failure_cause": FailureCause.ENGINE_TIMED_OUT.value,
        "executor_failure_facts": facts,
    }


def _no_mesh_cause(state, workspace, cause: str, facts: dict) -> tuple[str, dict]:
    """(cause, facts) for an attempt that ended with no mesh and no refusal on record, read from
    the attempt's record of native runs (contracts/mesh_execution.native_runs):

    * no mesher started at all          -> NOT_BUILT (the engine stopped while preparing);
    * the last run ran out of time      -> ENGINE_TIMED_OUT;
    * the last run never started        -> RUN_INFRASTRUCTURE (never a statement about the input)
      - positively: it raised, or its log carries the never-started tag;
    * the last run ran, and its result could not be brought back (the uncollected tag)
                                        -> RUN_INFRASTRUCTURE, said as a run that RAN;
    * a mesher ran and left no mesh     -> the finalize seam's cause (the mesher crashed). An
      RC_INFRASTRUCTURE result with neither tag is snappy's own stage verdict: it ran, and left
      no valid mesh.

    A workspace whose record this process never opened says nothing about a mesher - so it is
    never told as one that crashed. ENGINE_CRASHED is kept for a mesher that RAN and stopped
    without its mesh; with no record of any run (an attempt resumed on another worker), the
    missing mesh is said as ours: RUN_INFRASTRUCTURE, `run_record_unknown`."""
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.contracts.mesh_execution import meshers_started, native_runs
    runs = native_runs(workspace)
    if runs is None:
        # ...unless a mesh is on disk: then a mesher DID run and left it incomplete
        if (cause == FailureCause.ENGINE_CRASHED.value
                and not _mesh_on_disk(state.get("engine", ""), workspace)):
            return FailureCause.RUN_INFRASTRUCTURE.value, {**facts, "run_record_unknown": True}
        return cause, facts
    started = meshers_started(runs) or 0
    facts = {**facts, "meshers_started": started}
    launched = [r for r in runs if not r.get("refused_before_launch")]
    if started == 0:
        try:
            from meshpipeline.engines.registry import get_spec
            _spec = get_spec(state.get("engine", ""))
            deterministic = (_spec.build_driver_for(state)
                             if getattr(type(_spec), "build_driver_for", None) is not None
                             else _spec.build_driver) is not None
        except Exception:  # noqa: BLE001 - an unknown engine claims nothing
            deterministic = False
        return FailureCause.NOT_BUILT.value, {**facts, "deterministic": deterministic}
    last = launched[-1]
    if last.get("timed_out"):
        # a native run stopped at its guard is a guard trip wherever it is read (TIME-3): it
        # carries the `guard` fact, so the graph replays it and the user reads "ran out of time"
        # on our side - never "ask for less detail" (dev-areen, 2 Nov)
        guard = facts.get("guard") or {"where": str(state.get("engine") or "the mesher"),
                                        "native_run": True}
        return FailureCause.ENGINE_TIMED_OUT.value, {**facts, "guard": guard}
    if last.get("never_started"):
        # WHICH outage, as our side said it (never heard from, gone part way, out of memory): the stop says that,
        # never "the service failed to take the job" for a mesher that worked for an hour (job 4ee9e54f, 10 Dec)
        said = str(last.get("said") or "")
        if said and not isinstance(facts.get("not_run"), dict):
            try:
                from meshpipeline.contracts import mesh_machine as _mm
                where = str((_mm.read(workspace) or {}).get("where") or "")
            except Exception:  # noqa: BLE001 - where it ran is a nicety of the words
                where = ""
            facts = {**facts, "not_run": {"error": said, "where": where}}
        return FailureCause.RUN_INFRASTRUCTURE.value, facts
    if last.get("uncollected"):
        return FailureCause.RUN_INFRASTRUCTURE.value, {**facts, "result_uncollected": True}
    return cause, facts


async def node_executor(state: PipelineState) -> dict:
    job_id         = state.get("job_id", "unknown")
    workspace      = state.get("openfoam_workspace", "")
    _domain        = state.get("domain", "")

    # FENCE - before native output is validated and gate results are ACCEPTED as this run's
    # evidence. A fenced worker's mesh must never satisfy the current generation's gates.
    from meshpipeline.application import execution_fence as _fence
    await _fence.assert_current_owner("executor gate acceptance")

    # THE execution publisher for this node. It runs inside the graph, under the claim
    # taken before the graph started, so every event it publishes is ownership-checked.
    _pub = execution_publisher(job_id, agent="executor")
    # This node runs once per builder retry, so WHICH retry is what makes one announcement
    # distinct from the next. A replay of the same retry re-derives the same number.
    _n = int(state.get("retry_count", 0) or 0)
    await _pub.astage(op_id=f"check:{_n}")

    # The builder's deterministic input-contract PRE-FLIGHT already rejected the geometry as
    # physically unmeshable (e.g. a self-intersecting surface for a fill engine) - no mesh
    # was built. Surface that reason as THE failure instead of running finalize on an empty
    # workspace (which would report a generic "no mesh" and lose the real cause).
    _geom_reject = state.get("geometry_unsuitable_reason", "")
    if _geom_reject:
        logger.info("Executor: geometry rejected up front - job_id=%s: %s", job_id, _geom_reject)
        await _pub.acheck("Your geometry can be meshed by this engine", ok=False)
        return {
            "executor_success":     False,
            "executor_output":      _geom_reject,
            "executor_failed_gate": "geometry",
            "executor_failure_cause": SEAM_CAUSES["geometry"].value,
            # admission's own facts (which KIND of refusal - the CAD's or the setup's) carried on
            "executor_failure_facts": {**dict(state.get("executor_failure_facts") or {}),
                                       "reason": str(_geom_reject)[:600]},
        }

    if not workspace:
        logger.warning("Executor: no workspace in state - job_id=%s", job_id)
        return {
            "executor_success": False,
            "executor_output":  "[EXECUTOR_ERROR] No workspace path in state",
            "executor_failure_cause": "",
            "executor_failure_facts": {},
        }

    # A GUARD CLOCK STOPPED THIS ATTEMPT (docs/RULES.md TIME-3): a native run, a step inside it, a
    # measurement or the builder's own attempt ran past the guard its planned work gave it. That
    # is an infrastructure stop, never a result about the shape - so nothing on disk is judged
    # (a mesh kept "as built because time ran out" is not what a quiet machine delivers), and the
    # graph replays the attempt (route_after_executor).
    _trip = _guard_trip(state, workspace)
    if _trip and not _past_run_share(workspace):
        return await _guard_failure(state, _trip, _pub)

    # A PRE-FLIGHT REFUSAL: the builder found, before the mesher ran, that what it was about to
    # mesh could not pass, and stopped - no mesh exists. Two pre-flights record one:
    #   * engines/preflight.py - a far-field box the extent gate would block on every pass, or an
    #     approved name no mesher can write (the builder's run_mesh name check);
    #   * engines/case_contract.py - the patch-contract launch check: the case OUR renderer wrote
    #     does not build the patches the user approved. That is our defect, never the user's
    #     input and never a mesh-quality verdict, and re-rendering writes the same case.
    # Each is reported as the gate it stands in for, with its cause, so the user reads what was
    # wrong and the retry policy skips what a retry cannot change - finalizing the empty
    # workspace would report a mesher that "did not finish". Honoured only while no mesh exists:
    # a mesh on disk was built after the refusal was written and is judged as usual.
    from meshpipeline.engines.preflight import read_refusal
    _refusal = read_refusal(workspace) or _case_contract_refusal(workspace, job_id)
    # A DETERMINISTIC DRIVER'S OWN VERDICT on the mesh it left (the FEA ladder ran out): the mesh is
    # judged as usual, and the verdict's facts travel with the failure - the retry policy reads
    # that another attempt builds the same mesh, and the user's sentence is the driver's own
    _driver_verdict = None
    # INS-36: a mesh built that lost an opening is refused in the plan-time stop's own words; that refusal stands
    # over the mesh on disk - judged, the same mesh ends as a manifest error ("zero faces") with no way out said
    if (_refusal is not None and not refusal_stands_over_mesh(_refusal)
            and _mesh_on_disk(state.get("engine", ""), workspace)):
        if (_refusal.facts or {}).get("ladder_exhausted"):
            _driver_verdict = _refusal
        _refusal = None
    if _refusal is not None and (_refusal.facts or {}).get("stepped_aside"):
        logger.warning("Executor: the engine stepped aside with its reason recorded (%s) - job_id=%s",
                       str((_refusal.facts or {}).get("reason") or "")[:200], job_id)
    elif _refusal is not None:
        logger.warning("Executor: pre-flight refused the case before meshing - gate=%s cause=%s "
                       "- job_id=%s", _refusal.gate, _refusal.cause, job_id)

    # cfMesh-native: the Builder already built constant/polyMesh via run_mesh.
    # The executor validates it + writes the manifest/review-mesh; no meshing here.
        # Flow regime is the neutral `flow_topology` fact (derived from the purpose), NOT an
    # engine_param - engine_params stays engine-native only.
    _flow_topology = state.get("flow_topology", "") or ""
    _internal = _flow_topology == "internal"
    # internal jobs bypassing intake (programmatic submits) can arrive with no domain label;
    # give the reviewer a non-empty flow context rather than an empty field.
    _mfst_domain = _domain or ("internal flow" if _internal else "")
    _manifest_before = _manifest_stamp(workspace)
    # ENGINE-ADAPTER seam: each engine declares its own finalize (flow engines →
    # each flow bundle's finalize clone; gmsh → its own finalize). Its measurements run under
    # guard clocks too: a trip in them ends the attempt the same way (TIME-3).
    from meshpipeline.engines import determinism as _det
    if _refusal is None:
        # WORD-tmp10: said only over a mesh there is to check - an attempt that stepped aside or was refused before it
        # meshed has nothing to check, and its own line already said no mesh came out
        await _pub.anote("Checking the mesh", op_id=f"check:{_n}")
    with _det.recording() as _finalize_rec:
        result: dict = ({"success": False, "output": _refusal.builder_text, "stdout": "",
                         "stderr": ""}
                        if _refusal is not None else
                        await asyncio.to_thread(
                            get_engine(state.get("engine", "")).finalize, workspace,
                            state.get("intake_patches", []) or [], state.get("engine", ""),
                            _mfst_domain, _internal, state.get("engine_params", {}) or {},
                            _flow_topology))
    _trips = _attempt_ending(_finalize_rec.guard_trips)
    if _trips:
        _det.write_guard_trips(workspace, _trips)
        return await _guard_failure(state, _trips[0], _pub)
    # no guard tripped: the attempt is judged on what it built, and will not be replayed
    _det.drop_attempt_start(workspace)

    executor_success = result["success"]
    solvability_failed = False
    requirement_caveats: list = []
    contract_failed = False
    # WHICH rejection source spoke. The classifier looks the section up from this key
    # (a declared GateSpec, or one of the non-gate seams) instead of regexing the prose.
    failed_gate = "" if executor_success else "finalize"
    # WHAT that source says failed (contracts/failure_cause.py), and the facts the user's sentence
    # is built from. Written beside the gate key so the terminal message can name the cause -
    # 'car wall' came out as 'car_wall' - instead of one sentence for every gate.
    failure_cause = "" if executor_success else _gate_cause(state.get("engine", ""), "finalize",
                                                            None)
    failure_facts: dict = {} if executor_success else {"engine": _engine_label(state)}
    if _refusal is not None:
        # the refused gate speaks for itself, and the user sees which check it was
        failed_gate, failure_cause = _refusal.gate, _refusal.cause
        failure_facts = dict(_refusal.facts)
        _started = _meshers_started(workspace)
        if _started is not None:
            # whether an earlier pass of this attempt did start a mesher: what the attempt is
            # counted by (engine_fallback.mesher_started)
            failure_facts["meshers_started"] = _started
        await _pub.acheck(_gate_statement(state.get("engine", ""), _refusal.gate), ok=False)
    elif not executor_success and (_broken := _broken_mesh(workspace, _manifest_before)):
        # A MESH CAME OUT, AND IT IS BROKEN: finalize wrote its manifest and checkMesh's fatal
        # defects are in it. That is a mesh that failed its quality check, not a mesher that
        # "stopped before it finished writing the mesh" (every cfMesh DrivAer car was told that,
        # e2e sweep 2026-10-17). The fatal list travels as a fact: the user's sentence names the
        # defects, and the fallback ladder moves a broken mesh to the next engine at once.
        from meshpipeline.contracts.failure_cause import FailureCause
        failure_cause = FailureCause.MESH_QUALITY.value
        failure_facts = {**failure_facts, "fatal": _broken}
        _started = _meshers_started(workspace)
        if _started is not None:
            failure_facts["meshers_started"] = _started
    elif not executor_success:
        # NO MESH, AND NOTHING REFUSED IT: say which of the four it was, from the attempt's record
        # of native runs - not "the mesher stopped" for every one of them (job d20ad762 was told
        # its mesher crashed when no mesher had started)
        failure_cause, failure_facts = _no_mesh_cause(state, workspace, failure_cause,
                                                      failure_facts)
    executor_output  = result.get("output", "")
    mesh_manifest: dict = {}
    solvability_metrics: dict = {}  # residual/iters/n_cells/info
    # the note gates that said no on this mesh (filled by the gate run below)
    _noted: list[tuple[str, object]] = []
    # LAD-cfd-8: the concern this attempt's sound mesh is delivered with if no retry can change its
    # refusal (engine_fallback.deliverable_refusal); None when it is not deliverable
    _refused_deliverable: dict | None = None

    if executor_success:
        # The ENGINE-DECLARED blocking gates (spec.gates): the executor iterates
        # whatever the catalog row declares - no per-engine branches here. Crash
        # semantics (gate crash = SystemFailure, never a mesh rejection) live in
        # run_gates, written once.
        from meshpipeline.cad.fluid_passages import openings_not_meshed
        from meshpipeline.engines.gates import GateCtx, facts_of, run_gates
        from meshpipeline.engines.registry import get_spec
        # INS-40: the openings the staging left unmeshed (a cavity no inlet opens into) were told before meshing;
        # the gates hold the mesh to the openings it was built for, and the verdict tells the rest (VER-13)
        _told = openings_not_meshed(workspace)
        _ctx = GateCtx(
            workspace=Path(workspace),
            engine=state.get("engine", ""),
            domain=state.get("domain", ""),
            intake_patches=[p for p in state.get("intake_patches", []) or []
                            if not (isinstance(p, dict) and str(p.get("name")) in _told)],
            engine_params=state.get("engine_params", {}) or {},
        )
        _spec = get_spec(state.get("engine", ""))
        _proves = {g.key: (g.proves or g.key) for g in _spec.gates}
        # (a flow-only check is never listed on a structural run: GateSpec.flow_only)
        _unlisted = {g.key for g in _spec.gates if getattr(g, "flow_only", False)} \
            if str(state.get("purpose") or "").strip() == "structural" else set()

        _gate_results: list[tuple[str, bool]] = []
        # THE NOTE GATES that said no (engines/resolution_policy.NOTE_GATES, declared
        # blocking=False): their feedback, kept in _noted to become the sound mesh's notes below

        def _report_gate(key: str, ok: bool, _fb: str) -> None:
            # RECORDS what the gate proved; it does not publish. `run_gates` wraps this callback
            # in `except Exception`, which would swallow a lost claim, so publication happens
            # below where the refusal can propagate. The order is the gate order either way.
            _gate_results.append((key, ok))
            if not ok and _rp.is_note_gate(key):
                _noted.append((key, _fb))
            # THE REVIEW'S COUNT (owner, 6 Dec: one caption format): "Running the checks · 6 of 11", said from the
            # gates' thread onto the run's loop - a count that cannot be said never touches a gate
            try:
                asyncio.run_coroutine_threadsafe(_say_checks(len(_gate_results)), _loop)
            except Exception:  # noqa: BLE001 - the count is a courtesy
                pass

        _loop = asyncio.get_running_loop()
        _n_gates = len(_spec.gates or ())

        async def _say_checks(k: int) -> None:
            from meshpipeline.contracts import narration as _NC
            try:
                await _NC.astep(_pub, "check", "Running the checks", n=k, of=_n_gates or None, unit="checks",
                               op_id=f"checks:{k}:{_manifest_stamp(workspace)}")
            except Exception:  # noqa: BLE001 - the count is a courtesy, never a run failed
                logger.debug("executor: the checks' count not said", exc_info=True)

        if _n_gates:
            await _say_checks(0)

        # off the event loop: a gate may measure the mesh for a minute (engines/cad_fidelity),
        # and the worker's drain and cancellation checks must keep running meanwhile
        _gates_ok, _gate_key, _gate_feedback = await asyncio.to_thread(
            lambda: run_gates(_spec.gates, _ctx, on_result=_report_gate))
        for _key, _ok in _gate_results:
            if not _ok and _rp.is_note_gate(_key):
                # A NOTE, NOT A FAILED CHECK (LAD-cfd-3/4): never shown as a failed check - the
                # run's result says it in full, and the router reads it
                continue
            if _ok and _key in _unlisted:
                continue
            if not _ok and not _gates_ok and _key == _gate_key:
                # THE REFUSING GATE IS SAID ONCE, below, with what it measured: it was said here AND there,
                # so one refusal read "2 of 10 checks failed" (dev-areen windsor, 3 Dec: 9 checks, 1 failed)
                continue
            # Report what the gate PROVES, in the engineer's language - never the internal key.
            # This is a TRUST surface: the user is being shown the checks their mesh survived,
            # so it must read as evidence. The statement is ENGINE-declared (GateSpec.proves).
            await _pub.acheck(_proves.get(_key, _key), ok=_ok)
        if not _gates_ok:
            executor_success = False
            failed_gate = _gate_key
            contract_failed = (_gate_key == "patch_contract")
            failure_cause = _gate_cause(state.get("engine", ""), _gate_key, _gate_feedback)
            failure_facts = facts_of(_gate_feedback)
            if failure_cause == SEAM_CAUSES["finalize"].value and not failure_facts:
                failure_facts = {"engine": _engine_label(state)}
            executor_output += f"\n{_gate_feedback}"
            logger.warning(
                "Executor: gate %s REJECTED mesh - job_id=%s - %s",
                _gate_key, job_id, _gate_feedback.splitlines()[0][:200],
            )

        # Manifest for state/reviewer context - loaded whenever the manifest
        # itself was valid (a patch_contract rejection still ships the manifest
        # to the classifier, exactly as before).
        if _gates_ok or _gate_key != "manifest_valid":
            try:
                with open(Path(workspace) / "mesh_manifest.json") as _mf:
                    mesh_manifest = json.load(_mf)
            except Exception as exc:
                logger.error(
                    "Executor: mesh_manifest.json passed validation but failed to load - "
                    "reviewer will have no manifest context - job_id=%s: %s",
                    job_id, exc,
                )
                executor_output += "\n[MANIFEST_LOAD_ERROR] manifest validated but could not be loaded"

        if not _gates_ok and mesh_manifest:
            # LAD-cfd-8: a refusal a sound mesh may still be delivered on (engine_fallback.
            # DELIVERABLE_GATES) is kept deliverable - when every later gate passes it too - in case no
            # retry and no other engine can change it; the router decides
            from meshpipeline.pipeline import engine_fallback as _lad
            _concern = _lad.deliverable_refusal(_gate_key, mesh_manifest.get("quality"), failure_facts,
                                                proves=_proves.get(_gate_key, ""))
            if _concern is not None:
                _keys = [g.key for g in _spec.gates]
                _rest = tuple(_spec.gates[_keys.index(_gate_key) + 1:]) if _gate_key in _keys else ()
                _rest_ok, _rest_key, _rest_why, _also = await asyncio.to_thread(
                    lambda: rest_deliverable(_rest, _ctx, mesh_manifest.get("quality")))
                if _rest_ok:
                    # ENG-tmp4: a later check that refuses it too, on a refusal a sound mesh is delivered on, adds its
                    # concern and the mesh is kept - one aim missed twice is still a mesh a solver runs
                    _refused_deliverable = {**_concern, **({"also": _also} if _also else {})}
                    # CFDREQ-46 on a refused-but-kept mesh: its wall missed the thin parts while their plan was held
                    # back - another attempt has that to change (engine_fallback.refusal_without_lever), whatever the
                    # refusing gate's own lever; the later gates (cad_fidelity among them) have just written their record
                    from meshpipeline.engines import thin_body as _TBr
                    _thin_retry = _TBr.retry_caveat(workspace, None, engine=str(state.get("engine") or ""))
                    if _thin_retry is not None:
                        failure_facts = {**(failure_facts or {}), "thin_retry": dict(_thin_retry)}
                        executor_output += (f"\n{_thin_retry['words'][0].upper()}{_thin_retry['words'][1:]} "
                                            f"({_TBr.RULE_FULL}).")
                        logger.warning("Executor: %s refused a sound mesh whose wall missed held-back thin parts - "
                                       "another attempt gives them %s cells (%s) - job_id=%s", _gate_key,
                                       _thin_retry["total_cells"], _TBr.RULE_FULL, job_id)
                else:
                    # A SOUND MESH NEVER VANISHES UNSAID (LAD-cfd-8): the later gate that also refused it is
                    # named - 63643's production-grade 8.57 M wrap mesh, refused at its port areas, was
                    # dropped here without a line, and the run ended with no mesh after 236 minutes
                    _dropped = getattr(_rest_why, "message", None) or str(_rest_why or "")
                    logger.warning("Executor: the mesh %s refused is sound, but the later gate %s refuses it "
                                   "too, so it is not kept deliverable - job_id=%s - %s", _gate_key, _rest_key,
                                   job_id, str(_dropped)[:400])
                    failure_facts = {**(failure_facts or {}), "not_deliverable": {
                        "gate": str(_rest_key), "why": str(_dropped)[:400]}}
            else:
                logger.info("Executor: the mesh %s refused is not one a mesh is delivered on (LAD-cfd-8) - "
                            "job_id=%s", _gate_key, job_id)
            from meshpipeline.engines.gate_facts import write_gate_facts
            write_gate_facts(workspace, _gate_key, failure_facts)
        elif not _gates_ok and _gate_key == "manifest_valid":
            # LAD-cfd-8: an opening the mesh came back with no faces on is refined on the next attempt
            # (gate_facts.missed_ports) - the same plan only loses it again (abc 00063401: twice, 47 min)
            from meshpipeline.engines.gate_facts import write_gate_facts
            write_gate_facts(workspace, _gate_key, failure_facts)
        if not _gates_ok:
            # THE REFUSED CHECK, ONCE. A sound mesh kept deliverable (LAD-cfd-8) carries what the check measured in the
            # user's words - the sentence its delivery is told with ("The 10-layer boundary-layer stack stands on 26%
            # of the wall ...") - so the review row says the number, not only what the check proves
            await _pub.acheck(_proves.get(_gate_key, _gate_key), ok=False,
                              detail=str((_refused_deliverable or {}).get("words") or ""))
        # CFDREQ-33 (engines/snapped_keep): the attempt's choice is made - its kept snapped mesh stays only for the
        # relative retry that adds the layers to it
        from meshpipeline.engines.snapped_keep import settle as _settle_snapped
        _settle_snapped(workspace, refused_gate=None if _gates_ok else _gate_key,
                        facts=failure_facts if not _gates_ok and isinstance(failure_facts, dict) else None)

        if executor_success:
            # WHAT THE MEASUREMENT SAYS, on the run's live line: the executor's own record of the
            # mesh (the manifest's quality, or quality.json beside an FEA mesh), in plain words
            from meshpipeline.contracts import narration as _N
            _q = (mesh_manifest or {}).get("quality") if isinstance(mesh_manifest, dict) else None
            if not _q and (Path(workspace) / "quality.json").exists():
                try:
                    _q = json.loads((Path(workspace) / "quality.json").read_text())
                except Exception:  # noqa: BLE001 - a line not said, never a run failed
                    _q = None
            # WHAT WAS BUILT, counted once from the same record, for every route: an engine that
            # never said its final count (the FEA driver) gets it said here; one that did is said again
            # with the measured number, which is the one delivered
            try:
                _cells = int(float((_q or {}).get("cells") or 0)) if isinstance(_q, dict) else 0
            except (TypeError, ValueError):
                _cells = 0
            _meshed = getattr(_pub, "ameshed", None)
            if _cells > 0 and _meshed is not None:
                from meshpipeline.contracts.event_stream import EventStreamError as _ESE
                try:
                    # in the route's own word for one: a shell mesh is "1,344 shell elements", never cells
                    await _meshed(_cells, op_id=f"meshed:{_manifest_stamp(workspace)}", unit=_N.count_noun(_q))
                except _ESE:
                    raise
                except Exception:  # noqa: BLE001 - a count not said, never a run failed
                    logger.debug("executor: built count not said", exc_info=True)
            _past = _fea_past_limits(_q)
            if _past is None:
                # VER-26: a flow mesh is "good" only when the verdict's whole table is met
                _past = _cfd_past_limits(mesh_manifest, state)
            _line = _N.quality_line(_q, past_limits=_past)
            if _line:
                await _N.asay(_pub, _line, op_id=f"quality:{_manifest_stamp(workspace)}")
            # THE REVIEW'S NUMBERS, the same kinds on every route (contracts/narration.quality_facts): the count, the
            # worst element against its limit, the thinnest wall - the run box's "Reviewing the mesh" facts
            _receipt = getattr(_pub, "areceipt", None)
            if _receipt is not None and isinstance(_q, dict):
                from meshpipeline.contracts.event_stream import EventStreamError as _ESE2
                try:
                    _lim = None
                    if _q.get("fea") or _q.get("min_sicn") is not None:
                        from meshpipeline.engines.verdict_limits import fea_limits as _fea_rows
                        _lim = next((float(r["limit"]) for r in _fea_rows(_q)
                                     if r.get("key") == "fea_min_scaled_jacobian"
                                     and isinstance(r.get("limit"), (int, float))), None)
                    _fq = _q
                    if not isinstance(_q.get("wrap"), dict):
                        # WRAP-told: a mesh built on the rung's wrap is noted in the run box like an engine's own wrap
                        from meshpipeline.pipeline import cfd_wrap as _CW
                        _rung = _CW.fact_record(_CW.delivered(state))
                        if _rung:
                            _fq = {**_q, "wrap": _rung}
                    _facts = _N.quality_facts(_fq, worst_limit=_lim)
                    if _facts:
                        await _receipt(_N.QUALITY_TITLE, _facts, op_id=f"quality-facts:{_manifest_stamp(workspace)}")
                except _ESE2:
                    raise
                except Exception:  # noqa: BLE001 - the numbers are a courtesy, never a run failed
                    logger.debug("executor: the mesh's numbers not said", exc_info=True)
            _domain_check_failed = False
            from meshpipeline.engines.domain_extent_gate import far_field_exists
            # the far-field extent is judged only where a far field exists: never on an internal
            # flow, whose box is the mesher's background around the passage, not room the user
            # asked for (the gate itself says the same from the manifest)
            if (executor_success and not contract_failed and mesh_manifest
                    and polcfg.DOMAIN_EXTENT_GATE_ENABLED
                    and far_field_exists(state.get("flow_topology"), mesh_manifest)):
                _typed_req = state.get("requested_extents")
                _typed_ruler = state.get("reference_length_m")
                if _typed_req and _typed_ruler:
                    # TYPED path (approved intent v5): measured with the APPROVED ruler,
                    # tri-state, one-sided, floored. A gate CRASH here records "unmeasured"
                    # rather than passing - an unmeasured requirement can neither pass nor
                    # be delivered with a caveat.
                    from meshpipeline.engines.domain_extent_gate import (
                        ExtentVerdict,
                        evaluate_domain_extents,
                    )
                    try:
                        from meshpipeline.engines.ground_plane import floor_of as _floor_of
                        _v = evaluate_domain_extents(_typed_req, _typed_ruler, mesh_manifest,
                                                     flow_axis=state.get("flow_axis"),
                                                     floor=_floor_of(state.get("up_axis")))
                    except Exception:  # noqa: BLE001
                        logger.exception("Executor: typed extent evaluation crashed - "
                                         "job_id=%s", job_id)
                        _v = ExtentVerdict(
                            "unmeasured", [],
                            "[DOMAIN_EXTENT_UNMEASURED] the extent evaluation itself failed - "
                            "an unmeasured requirement can neither pass nor carry a caveat")
                    if _v.status == "miss" and not state.get("requirements_strict"):
                        # a NEAR-miss under a non-strict approval: record the measured
                        # caveats and CONTINUE - solvability and every later check still
                        # run, and the ladder still gets its chance to fix the box (the
                        # classifier routes caveated attempts while retries remain).
                        # kind discriminator: this author site produces domain-extent
                        # caveats; stamping it keeps kind-less dicts a strictly legacy shape
                        requirement_caveats = [{**dict(c), "kind": "domain_extent"}
                                               for c in _v.caveats]
                        executor_output += f"\n{_v.detail}"
                        logger.warning(
                            "Executor: domain-extent NEAR-MISS (caveats recorded, run "
                            "continues) - job_id=%s - %s", job_id, _v.detail[:160])
                        _domain_check_failed = True
                    elif _v.status in ("miss", "block", "unmeasured"):
                        executor_success = False
                        failed_gate = "domain_extent"
                        failure_cause = SEAM_CAUSES["domain_extent"].value
                        failure_facts = {"misses": list(getattr(_v, "misses", []) or [])}
                        contract_failed = True
                        # G8 (LAD-cfd-8): the sound mesh is kept deliverable with the box's shortfall said
                        from meshpipeline.pipeline import engine_fallback as _lad
                        _refused_deliverable = _lad.deliverable_refusal(
                            "domain_extent", (mesh_manifest or {}).get("quality"), failure_facts)
                        executor_output += f"\n{_v.detail}"
                        logger.warning(
                            "Executor: domain-extent gate REJECTED mesh (%s) - job_id=%s - %s",
                            _v.status, job_id, _v.detail[:160])
                        _domain_check_failed = True
                else:
                    try:
                        # LEGACY prose path (pre-v5 approvals): the engine seam parses the
                        # request text; strict blocking, unchanged. Applicability is decided
                        # by the CASE/ARTIFACT - it no-ops unless the request declares
                        # far-field extents AND the manifest records a domain box.
                        _ext = get_engine(state.get("engine", "")).check_domain_extents(
                            state.get("request_txt", ""), mesh_manifest)
                        if _ext is not None and not _ext[0]:
                            executor_success = False
                            failed_gate = "domain_extent"
                            failure_cause = SEAM_CAUSES["domain_extent"].value
                            failure_facts = {}
                            contract_failed = True
                            # G8 (LAD-cfd-8): kept deliverable, the box said as not measured against the ask
                            from meshpipeline.pipeline import engine_fallback as _lad
                            _refused_deliverable = _lad.deliverable_refusal(
                                "domain_extent", (mesh_manifest or {}).get("quality"), failure_facts)
                            executor_output += f"\n{_ext[1]}"
                            logger.warning(
                                "Executor: domain-extent gate REJECTED mesh - job_id=%s - %s",
                                job_id, _ext[1][:160],
                            )
                            _domain_check_failed = True
                    except Exception as _de_exc:
                        # Fail closed on an unexpected gate error would risk false rejects on a
                        # best-effort check; log loudly and pass (extents are advisory-derived).
                        logger.exception("Executor: domain-extent gate errored (passing) - job_id=%s: %s", job_id, _de_exc)
            if _domain_check_failed:
                # ONE publication site for every path through the domain gate - the pipeline
                # execution closure counts sites, and truth does not need three copies
                await _pub.acheck("The far-field domain is the size you asked for", ok=False)

            # UNIT-7: THE MESH IS THE SIZE OF THE PART. The delivered wall is held to the size the user confirmed on
            # the check, on every route; a mesh at another size is never delivered as passed (an inch propeller,
            # confirmed at 443 mm, passed at 17 mm). Unmeasured is logged, never a refusal.
            if executor_success and not contract_failed and mesh_manifest:
                from meshpipeline.pipeline import true_size_gate as _tsg
                _tsv = await asyncio.to_thread(_tsg.check, state, workspace, mesh_manifest)
                if _tsv.wrong:
                    executor_success = False
                    failed_gate = "true_size"
                    failure_cause = SEAM_CAUSES["true_size"].value
                    failure_facts = {"true_size": _tsv.as_dict(), "reason": _tsg.reason(_tsv, state)}
                    contract_failed = True
                    executor_output += f"\n[TRUE_SIZE] {_tsg.reason(_tsv, state)}"
                    logger.warning("Executor: true-size check REJECTED mesh (%s) - job_id=%s - %s", _tsv.status,
                                   job_id, _tsg.reason(_tsv, state))
                if _tsv.wrong or _tsv.status == "match":
                    # ONE publication site for the size check, said whichever way it went (unmeasured: not said)
                    await _pub.acheck("The mesh is the size of your part", ok=not _tsv.wrong)

            # OVER ONE JOB'S CELL LIMIT (LAD-cfd-4) the trial solve is not run here: its matrix
            # for a mesh past the limit outgrows this worker's memory (7.3 M cells took an 8 GiB
            # worker down before the solver was made lean). checkMesh's fatal topology stands in
            # for it, and a lean count of the mesh's connected regions (one per passage meshed):
            # a disconnected pocket is what the solve would catch that the fatal list does not.
            _skip_solve = any(k == "cell_limit" for k, _ in _noted)
            if _skip_solve:
                logger.info("Executor: trial solve skipped - the mesh is over one job's cell "
                            "limit (LAD-cfd-4) - job_id=%s", job_id)
                if (executor_success and not contract_failed
                        and (Path(workspace) / "constant" / "polyMesh" / "owner").exists()):
                    from meshpipeline.engines.snappy.solvability import check_connected
                    try:
                        _conn = await asyncio.to_thread(check_connected, Path(workspace))
                    except MemoryError:
                        _conn = (True, "")
                        logger.warning("Executor: region count ran out of memory - passing on "
                                       "checkMesh's fatal list - job_id=%s", job_id)
                    if not _conn[0]:
                        executor_success = False
                        failed_gate = "solvability"
                        failure_cause = SEAM_CAUSES["solvability"].value
                        failure_facts = {"disconnected": str(_conn[1])[:400]}
                        solvability_failed = True
                        # G8 (LAD-cfd-8): kept deliverable, its separate pieces said
                        from meshpipeline.pipeline import engine_fallback as _lad
                        _refused_deliverable = _lad.deliverable_refusal(
                            "solvability", (mesh_manifest or {}).get("quality"), failure_facts)
                        executor_output += f"\n{_conn[1]}"
                        logger.warning("Executor: region count REJECTED an over-limit mesh - "
                                       "job_id=%s: %s", job_id, _conn[1][:200])
            if (
                executor_success
                and not contract_failed
                and mesh_manifest
                and polcfg.SOLVABILITY_GATE_ENABLED
                and not _skip_solve
            ):
                try:
                    # ENGINE-OWNED seam (like finalize/gates above): each engine
                    # declares its own solvability check. OpenFOAM engines assemble
                    # + solve the FV pressure-Poisson operator; gmsh returns None
                    # because its SICN>0 gate already IS its solvability guarantee.
                    _solv = get_engine(state.get("engine", "")).check_solvability
                    await _pub.anote("Trying a solver run on it", op_id=f"solvability:{_n}")
                    _result = await asyncio.to_thread(
                        _solv, Path(workspace), solvability_metrics,
                    )
                    if _result is None:
                        logger.info("Executor: no dedicated solvability stage for this "
                                    "engine (covered by its gates) - job_id=%s", job_id)
                    elif not _result[0]:
                        executor_success = False
                        failed_gate = "solvability"
                        failure_cause = SEAM_CAUSES["solvability"].value
                        failure_facts = {}
                        solvability_failed = True
                        executor_output += f"\n{_result[1]}"
                        # LAD-cfd-8: every gate passed; deliverable only on checkMesh's validity
                        from meshpipeline.pipeline import engine_fallback as _lad
                        _refused_deliverable = _lad.deliverable_refusal(
                            "solvability", (mesh_manifest or {}).get("quality"),
                            dict(solvability_metrics))
                        logger.warning(
                            "Executor: solvability gate REJECTED mesh - job_id=%s: %s",
                            job_id, _result[1][:200],
                        )
                        await _pub.acheck("The solver cannot run this mesh - the pressure "
                                   "equation does not solve", ok=False)
                    else:
                        logger.info("Executor: solvability gate PASSED - job_id=%s", job_id)
                        await _pub.acheck("A solver run on this mesh converges - the pressure "
                                   "equation assembles and solves", ok=True)
                except Exception as _sv_exc:
                    # A CRASH in the solvability check (checkMesh subprocess can't run,
                    # OOM in the AMG solve, etc.) is a SYSTEM failure, not a verdict on
                    # the mesh. Classify it (RESOURCE vs INTERNAL) and raise so it
                    # routes to the system-failure sink instead of rejecting the mesh.
                    from meshpipeline.errors import classify_exception
                    logger.exception("Executor: solvability gate CRASHED - job_id=%s", job_id)
                    raise classify_exception(_sv_exc, "solvability_gate")


    # NODE-1 / inventory A39: ONE VERDICT PER MESH. The AI mesh engineer judged its own build and chose it (its loop
    # gates only validity: engines/cfd_engineer.final_check); a gate here that refuses that valid mesh on one of our
    # bars says its concern beside it, and the mesh is delivered as the engineer's - never handed to the ladder, which
    # would switch the run away from the engineer's mesh to another engine's.
    _engineer_kept = False
    if not executor_success and _refused_deliverable is not None and workspace and _engineer_built(workspace):
        requirement_caveats = [*requirement_caveats, *[
            {k: v for k, v in c.items() if k != "also"}
            for c in (_refused_deliverable, *(_refused_deliverable.get("also") or ()))
            if isinstance(c, dict) and (c.get("gate") != "cad_fidelity" or c.get("last_resort"))]]
        logger.warning("Executor: the engineer's mesh is valid; %s refused it on our bar, so it is delivered with "
                       "that said (NODE-1, one verdict per mesh) - job_id=%s", failed_gate, job_id)
        executor_success, failed_gate, _refused_deliverable, _engineer_kept = True, "", None, True

    # A SOUND MESH SHORT OF ONE OF OUR OWN BARS (engines/resolution_policy): every blocking gate
    # and the trial solve passed, so the mesh is valid; each note gate that said no becomes a
    # measured caveat the router reads (climb the ladder while a rung is left) and the delivery
    # says (LAD-cfd-3/4). Its own feedback - the engine's repair advice - is the builder's brief.
    _sound: dict = {}
    if workspace:
        _rp.cite_plan(job_id, workspace, attempt=_n)
    if executor_success and _noted:
        from meshpipeline.engines.gap_sizing import read_record as _gap_record
        from meshpipeline.engines.gates import facts_of
        _plan = _gap_record(workspace) if workspace else None
        for _key, _fb in _noted:
            requirement_caveats.append(_rp.caveat(_key, facts_of(_fb), mesh_manifest,
                                                  engine=str(state.get("engine") or ""),
                                                  plan=_plan))
            executor_output += f"\n{_fb}"
        logger.warning("Executor: sound mesh with note(s) %s - job_id=%s",
                       [k for k, _ in _noted], job_id)
    if executor_success and workspace:
        # CFDREQ-46: a sound mesh whose wall missed the thin parts while their plan was held back, the full rule within
        # one job: another attempt on this engine gives them their full rule (resolution_policy.retry_can_change)
        from meshpipeline.engines import thin_body as _TB
        _thin_short = _TB.retry_caveat(workspace, mesh_manifest, engine=str(state.get("engine") or ""))
        if _thin_short is not None:
            requirement_caveats.append(_thin_short)
            executor_output += f"\n{_thin_short['words'][0].upper()}{_thin_short['words'][1:]} ({_TB.RULE_FULL})."
            logger.warning("Executor: the wall missed the thin parts while their plan was held back (%s cells of a %s "
                           "full rule) - another attempt gets the full rule if one is left (%s) - job_id=%s",
                           _thin_short["cells"], _thin_short["full_cells"], _TB.RULE_FULL, job_id)
    if executor_success:
        # every sound mesh of the run is kept on the list a later attempt cannot take from it: a
        # retry that comes out broken never throws an earlier sound mesh away (LAD-cfd-3)
        _sound = {_rp.SOUND_KEY: _rp.with_sound(state, _rp.sound_entry(
            state, workspace=str(workspace), manifest=mesh_manifest,
            caveats=requirement_caveats))}
    elif _refused_deliverable is not None and workspace:
        # LAD-cfd-8: a sound mesh a gate refused, kept - ranked under every mesh no gate refused -
        # with the refusal as its concern. The CAD-fidelity record already says its own (the delivery's
        # cad_fidelity caveat reads the manifest), so it adds no second line
        # (LAD-cfd-tmp30: a last-resort mesh far from the CAD says that itself - the record's line does not)
        _concern_caveats = [*requirement_caveats,
                            *([] if _refused_deliverable.get("gate") == "cad_fidelity"
                              and not _refused_deliverable.get("last_resort")
                              else [{k: v for k, v in _refused_deliverable.items() if k != "also"}]),
                            # ENG-tmp4: each later check's own concern, said beside it
                            *[dict(c) for c in _refused_deliverable.get("also") or ()
                              if isinstance(c, dict) and (c.get("gate") != "cad_fidelity" or c.get("last_resort"))]]
        _last = next((str(c.get("last_resort")) for c in [_refused_deliverable, *(_refused_deliverable.get("also") or ())]
                      if isinstance(c, dict) and c.get("last_resort")), "")
        # LAD-cfd-9: how far off the gate's bar it is, so two meshes the same gate refused are chosen by it
        from meshpipeline.pipeline import engine_fallback as _lad
        _refused_gate = str(_refused_deliverable.get("gate") or failed_gate)
        _sound = {_rp.SOUND_KEY: _rp.with_sound(state, {
            **_rp.sound_entry(state, workspace=str(workspace), manifest=mesh_manifest,
                              caveats=_concern_caveats),
            "refused": _refused_gate,
            **({"last_resort": _last} if _last else {}),
            "refused_distance": _lad.gate_distance(_refused_gate, (mesh_manifest or {}).get("quality"),
                                                   failure_facts)})}
        logger.warning("Executor: the mesh %s refused is sound - kept deliverable with the refusal "
                       "said, if no retry can change it (LAD-cfd-8) - job_id=%s", failed_gate, job_id)

    logger.info(
        "Executor: success=%s job_id=%s output_len=%d",
        executor_success, job_id, len(executor_output),
    )
    if executor_success:
        # rule 6: when a check said no above (the engineer's mesh kept, NODE-1), the line never says every check passed
        await _pub.anote("The mesh is valid - the check it missed is said with the delivery" if _engineer_kept else
                         "Every check passed - sending the mesh for review", op_id=f"outcome:{_n}")
    else:
        # The executor does NOT announce a rebuild - whether one happens is the ROUTER's
        # call (route_after_executor), not the executor's, and predicting it here printed
        # "Rebuilding - attempt 5 of 4" on the final try where the loop actually gives up.
        # If a retry does happen, the builder opens it with its own `attempt N of M`
        # event; if the loop is exhausted, the outcome turn explains the failure. Either
        # way the user already saw the failed CHECK above. (executor_output is the repair
        # instruction addressed to the builder, an LLM - deliberately never published.)
        if _refusal is None and _refused_deliverable is None:
            # WORD-tmp10: (no mesh, no checks: nothing is said about checks that never ran) - and a sound mesh kept
            # deliverable (LAD-cfd-8) is never put under "did not pass": its check row already said what it found, and
            # when it is the one delivered the run says so in its delivery headline (graph.node_deliver_sound)
            await _pub.anote("The mesh did not pass its checks", op_id=f"outcome:{_n}")

    _attempt_log = ""
    if workspace:
        _log_path = Path(workspace) / "attempt_log.txt"
        if _log_path.exists():
            try:
                _attempt_log = _log_path.read_text(encoding="utf-8")
            except Exception:
                pass

    if not executor_success and _driver_verdict is not None:
        failure_facts = {**dict(failure_facts), **dict(_driver_verdict.facts)}
    TrainingLogger(job_id).log("executor_run", op_id=f"executor:{_n}", payload={
        "success":    executor_success,
        "failed_gate": "" if executor_success else failed_gate,
        "failure_cause": "" if executor_success else failure_cause,
        "output_len": len(executor_output),
        "workspace":  workspace,
        "executor_stdouts":      result.get("stdout", ""),
        "executor_stderrs":      result.get("stderr", ""),
        "attempt_log_snapshots": _attempt_log,
        "mesh_manifest":         mesh_manifest,
        "solvability_metrics":   solvability_metrics,
    })
    return {
        "executor_success":     executor_success,
        "executor_output":      executor_output,
        "executor_failed_gate": "" if executor_success else failed_gate,
        "executor_failure_cause": "" if executor_success else failure_cause,
        "executor_failure_facts": {} if executor_success else dict(failure_facts),
        "mesh_manifest":        mesh_manifest,
        "solvability_failed":   solvability_failed,
        # machine-measured requirement near-misses for THIS attempt ([] when none): the
        # delivery surfaces state them and the selection machinery reads them; nothing
        # downstream may add to or waive them
        "requirement_caveats":  requirement_caveats,
        **_sound,
    }
