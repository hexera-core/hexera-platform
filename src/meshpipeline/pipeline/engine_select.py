# Responsibility: Resolve which engine a run will use, from its purpose and geometry.
# Boundaries: selection from declared capabilities; it validates no geometry. A mid-run move is the fallback ladder's (pipeline/engine_fallback.py).
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from meshpipeline.engines.purposes import flow_topology
from meshpipeline.engines.registry import (
    default_engine,
    engines_producing_topology,
    get_spec,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from meshpipeline.contracts.pipeline_state import PipelineState


def _log_selection(job_id: str, payload: dict, *, op_id: str = "engine-select") -> None:
    try:
        _chosen = payload.get("chosen")
        if _chosen and "planner_required" not in payload:
            payload = {**payload, "planner_required": bool(get_spec(_chosen).build_driver)}
    except Exception as exc:
        logger.debug("engine_select: could not declare planner_required: %s", exc)
    try:
        from meshpipeline.capture.logger import TrainingLogger
        # the start-of-run selection is one operation per run; each ladder switch is its own,
        # named by the attempt it opens (op_id), so a replay of either dedupes against itself
        TrainingLogger(job_id).log("engine_select_run", payload, op_id=op_id)
    except Exception as exc:
        logger.warning("engine_select: could not log training event: %s", exc)


def _ladder_facts(state, chosen: str) -> dict:
    # What the corpus learns from: who chose the engine, and the rungs this request could fall
    # back to (each marked same-contract or not). Evidence, never load-bearing: a failure to
    # compute it records nothing rather than failing the selection.
    try:
        from meshpipeline.pipeline import engine_fallback as lad
        st = {**state, "engine": chosen}
        return {"engine_source": lad.engine_source(st),
                "ladder": [r.as_dict() for r in lad.ladder(st)]}
    except Exception as exc:  # noqa: BLE001
        logger.debug("engine_select: could not compute the ladder: %s", exc)
        return {}


#: Why an engine was chosen, in a few plain words, by who chose it.
_WHY = {
    "measured": "it did best in our lab on shapes like this one",
    "topology_internal": "the usual engine for flow through a part",
    "default": "the usual engine for this kind of run",
}


def engine_choice_words(engine: str, source: str) -> str:
    """The engine and why, in one line: "Mesh engine: cfMesh - it did best in our lab on shapes
    like this one"."""
    try:
        # WORD-tmp5: what the engine builds, in the words the result's "Engine:" line uses
        from meshpipeline.contracts.display_names import engine_builds
        name = engine_builds(engine)
    except Exception:  # noqa: BLE001 - a label we cannot read is the engine's own name
        name = engine
    why = _WHY.get(source, "")
    return f"Mesh engine: {name}" + (f" - {why}" if why else "")


async def _publish(job_id: str, text: str, op_id: str) -> None:
    from meshpipeline.contracts.event_stream import StaleExecutionPublish
    try:
        from meshpipeline.application.execution_publisher import execution_publisher
        _pub = execution_publisher(job_id, agent="engine_select")
        await _pub.astage(op_id=op_id)
        await _pub.anote(text, op_id=op_id)
    except StaleExecutionPublish:
        # A lost claim is not a stream hiccup: a superseded generation must not go on
        # selecting an engine for a job a newer one owns.
        raise
    except Exception:  # noqa: BLE001 - the user stream is never load-bearing
        pass


def chosen_while_designing(state) -> bool:
    """Whether Opus picks this run's engine as it designs (an FEA solid, engines/fea_engineer): then nothing is chosen
    when the run starts, and the run box names no engine until `say_chosen` (dev, 18 Dec: "chosen by Opus / Why: it
    reads your part, then picks the mesher and its settings" stood there before anything was chosen)."""
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_engineer as FE
    return FD.driver_for(state) is FE.drive


async def open_choosing(state) -> None:
    """THE CHOICE BEGINS NOW: the engine's step opens as the first attempt starts, after the CAD check is over, on a run
    whose engine Opus picks as it designs. Nothing on any other run (its engine was settled, and said, before)."""
    from meshpipeline.contracts.event_stream import StaleExecutionPublish
    try:
        if not chosen_while_designing(state):
            return
        from meshpipeline.application.execution_publisher import execution_publisher
        await execution_publisher(str(state.get("job_id") or ""), agent="engine_select").astage(op_id="choosing")
    except StaleExecutionPublish:
        raise
    except Exception:  # noqa: BLE001 - the user stream is never load-bearing
        logger.info("engine_select: the choice's start was not said", exc_info=True)


async def say_chosen(job_id: str, name: str, why: str, *, op_id: str) -> None:
    """The engine Opus chose and why, said as it starts its first build: the run box's engine row."""
    from meshpipeline.contracts.event_stream import StaleExecutionPublish
    try:
        from meshpipeline.application.execution_publisher import execution_publisher
        await execution_publisher(job_id, agent="engine_select").anote(
            f"Mesh engine: {name}" + (f" - {why}" if why else ""), op_id=op_id)
    except StaleExecutionPublish:
        raise
    except Exception:  # noqa: BLE001 - the user stream is never load-bearing
        logger.info("engine_select: the chosen engine was not said", exc_info=True)


async def _measured_ladder(state, engine: str) -> dict:
    # THE ORDER THE LADDER WALKS FOR THIS GEOMETRY, measured once at the start of the run
    # (pipeline/engine_fallback.seed_measured_order): the run's geometry measured and the engines
    # that can build the approved request ranked by their lab record on shapes like it. {} when
    # there is no geometry to measure, or it could not be ranked in time - the declared order
    # stands. Never load-bearing for the selection itself.
    try:
        from meshpipeline.pipeline.engine_fallback import seed_measured_order
        return await seed_measured_order({**state, "engine": engine})
    except Exception as exc:  # noqa: BLE001
        logger.debug("engine_select: no measured order (%s)", exc)
        return {}


#: Who settled a pinned engine, said in the log as it happened (engine_fallback's provenance values):
#: an engine the system recommended and the user confirmed is not one the user named, and the
#: ladder may still move it.
_PINNED_BY = {"user_direct": "user named it",
              "suggested_confirmed": "recommended, confirmed by the user",
              "system": "system"}


def _pinned_by(state) -> str:
    from meshpipeline.pipeline.engine_fallback import engine_source
    src = engine_source(state)
    return "dispute" if src == "dispute" else _PINNED_BY.get(src, f"source {src or 'unknown'}")


#: ENG-10: the turf verdicts no run is moved TO for what the user asked (engines/fitness: the engine's own declared
#: rows mark this case one it is weak at, or outside what it meshes)
_NOT_FOR_ASKS = frozenset({"weak", "outside"})


#: CHAT-N7: why the run starts on its measured first pick, by the rule that put it first (no rule id on screen)
_FIRST_PICK_WHY = {
    "ENG-13": "the file is not one closed solid, so it is wrapped into one clean wall and meshed on it",
    "ENG-12": "the part is one closed CAD solid, so its wall is meshed on the CAD's own faces",
    "ENG-16": "the fluid is built from the CAD part between its confirmed openings",
    "ENG-17": "it is first for this file either way, and how it meshes is decided as the run measures the part",
}


def first_pick_words(frm: str, to: str, rule: str) -> str:
    """The one plain line: "Hex core first, not the snapped cube mesh the plan named: the file is not one closed
    solid, so it is wrapped into one clean wall and meshed on it." """
    from meshpipeline.pipeline.engine_fallback import engine_label
    why = _FIRST_PICK_WHY.get(rule, "the measured ranking puts it first for this file")
    return f"{engine_label(to, start=True)} first, not {engine_label(frm, article='the')} the plan named: {why}."


async def engine_first_pick(state, engine: str) -> dict:
    """CHAT-N7 (dev, 12 Dec, the yacht as external CFD): THE RUN'S MEASURED FIRST PICK OVER THE SYSTEM'S OWN SUGGESTION.
    The plan suggested the cube mesher (it ranked before anything was measured), the user pressed Proceed, and the
    run's own measuring put hex core first by ENG-13 - yet the run stayed on the suggestion. Before the first attempt,
    an engine the system suggested (never one the user named, ENG-6) moves to the run's measured first pick when a
    declared first-pick rule put it there (ENG-12/13/16: measured facts, not a score) and it admits this request; the
    move is said in one plain line on the run's line and in the result. The state update ({} when the engine stays).
    Never raises (but a fenced worker's stale publish)."""
    from meshpipeline.contracts.event_stream import StaleExecutionPublish
    job_id = str(state.get("job_id") or "")
    try:
        from meshpipeline.application.loose_surface import wrap_on
        from meshpipeline.contracts import decision_record as dr
        from meshpipeline.pipeline import engine_fallback as lad
        rec = lad.record_of(state)
        to = str(rec.get("order_recommended") or "")
        inputs = {"engine_source": lad.engine_source(state), "pinned": engine, "recommended": to,
                  "recommended_rule": str(rec.get("order_rule") or ""),
                  "measured": rec.get("order_source") == "measured",
                  "able": bool(to) and to in lad.able_engines(state), "wrap_on": wrap_on()}
        moved, rule = dr.first_pick(inputs)
        if not engine or moved == engine:
            return {}
        words = first_pick_words(engine, moved, rule)
        dr.cite(job_id, stage=dr.STAGE_FIRST_PICK, decided="engine", value=moved, rule=rule, inputs=inputs,
                alternatives=[engine], words=words)
        logger.info("node_engine_select: %s %s -> %s, the run's measured first pick - job_id=%s",
                    rule, engine, moved, job_id)
        await _publish(job_id, words, "first-pick")
        from meshpipeline.engines.registry import resolve_engine_params
        return {"engine": moved, "engine_params": resolve_engine_params(moved, {}),
                "engine_ladder": {**rec, "first_pick": {"from": engine, "to": moved, "rule": rule, "words": words}}}
    except StaleExecutionPublish:
        raise
    except Exception:  # noqa: BLE001 - the engine as suggested stands
        logger.warning("node_engine_select: the measured first pick was not decided - the engine as suggested "
                       "stands - job_id=%s", job_id, exc_info=True)
        return {}


async def engine_for_asks(state, engine: str) -> dict:
    """ENG-10: WHAT THE USER TYPED STEERS THE ENGINE. Before the first attempt of a flow run whose engine the system
    picked (recommended and confirmed, or picked with nobody asked - never one the user named, never a dispute), the
    notes are read (the same reading the builder makes next: the decision cache answers it again) and the run moves to
    the engine that has a setting for the most of what they ask (engines/cfd_requirements.steer), among the engines
    that admit this request and mesh its passages (engine_fallback.able_engines), never one whose own declared turf
    marks this case weak or outside. The state update ({} when the engine stays): the engine, its own default
    parameters, and the ladder record's "asks" (from, to, the plain line) that the run's line and result say.
    Never raises (but a fenced worker's stale publish)."""
    from meshpipeline.contracts.event_stream import StaleExecutionPublish
    job_id = str(state.get("job_id") or "")
    try:
        from meshpipeline.pipeline import engine_fallback as lad
        if not engine or not lad.may_switch_on_its_own(state):
            return {}
        if flow_topology(state.get("purpose", "") or "") not in ("internal", "external"):
            return {}
        from meshpipeline.engines import cfd_requirements as CR
        from meshpipeline.engines import mesh_requirements as MR
        if not MR.wanted(state):
            return {}
        from meshpipeline.engines import meshing_standard as MS
        sec = await MS.decide(state, route=CR.ROUTE, job_id=job_id)
        rec = lad.record_of(state)
        raw_turf = rec.get("order_turf")
        turf: dict = raw_turf if isinstance(raw_turf, dict) else {}
        able = lad.able_engines(state)
        candidates = [e for e in able if e == engine or str(turf.get(e) or "") not in _NOT_FOR_ASKS]
        # ENG-tmp1: an ask not located on this part (its part names, the faces picked with the notes) never moves it
        regions = None
        if state.get("session_id"):
            import asyncio

            from meshpipeline.application.geometry_confirmation import confirmed_regions
            regions = await asyncio.to_thread(confirmed_regions, str(state.get("session_id")))
        got = CR.steer(sec, engine, candidates, regions=regions, notes=state.get("user_notes"))
        moved = str(got["engine"])
        if moved == engine:
            return {}
        from meshpipeline.contracts import decision_record as dr
        words = str(got["words"])
        dr.cite(job_id, stage=dr.STAGE_ENGINE_FOR_ASKS, decided="engine", value=moved, rule=CR.RULE_ASKS_ENGINE,
                inputs={"engine_source": lad.engine_source(state), "order": list(got["order"]),
                        "scores": dict(got["scores"]), "asks": list(got["asks"]),
                        "held_back": [e for e in able if e not in candidates]},
                alternatives=list(got["order"]), words=words)
        logger.info("node_engine_select: ENG-10 %s -> %s for the notes' asks %s - job_id=%s",
                    engine, moved, got["scores"], job_id)
        await _publish(job_id, words, "asks")
        from meshpipeline.engines.registry import resolve_engine_params
        return {"engine": moved, "engine_params": resolve_engine_params(moved, {}),
                "engine_ladder": {**rec, "asks": {"from": engine, "to": moved, "rule": CR.RULE_ASKS_ENGINE,
                                                  "words": words, "not_set": list(got["missing"])}}}
    except StaleExecutionPublish:
        raise
    except Exception:  # noqa: BLE001 - the engine as picked stands
        logger.warning("node_engine_select: ENG-10 not decided - the engine as picked stands - job_id=%s",
                       job_id, exc_info=True)
        return {}


async def node_engine_select(state: PipelineState) -> dict:
    job_id = state.get("job_id", "unknown")

    if state.get("engine"):
        # A pin that names no known engine must NOT reach the executor: get_spec() picks
        # the gates from it, so an unknown name once meant validating the mesh against a
        # different engine's rubric. Fail the job loudly instead.
        get_spec(state["engine"])
        source = "dispute" if state.get("user_dispute") else "user"
        logger.info("node_engine_select: engine %r pinned (%s) - job_id=%s",
                    state.get("engine"), _pinned_by(state), job_id)
        seeded = await _measured_ladder(state, state["engine"])
        st = {**state, "engine_ladder": seeded} if seeded else state
        # CHAT-N7: the system's own suggestion moves to the run's measured first pick (ENG-12/13/16), said
        first = await engine_first_pick(st, str(state["engine"]))
        st = {**st, **first}
        start = str(first.get("engine") or state["engine"])
        # ENG-10: a pick the system made moves to the engine that sets what the user asked
        asks = await engine_for_asks(st, start)
        chosen = str(asks.get("engine") or start)
        st = {**st, **asks}
        _log_selection(job_id, {"chosen": chosen, "source": source,
                                "model": None, "usage": None,
                                **_ladder_facts(st, chosen)})
        if first or asks:
            return {**first, **asks}
        return {"engine_ladder": seeded} if seeded else {}

    # Topology is DERIVED from the declared purpose, not read back out of engine_params
    # (which is where the two could disagree).
    _topology = flow_topology(state.get("purpose", "")) if state.get("purpose") else ""
    if _topology == "internal":
        # The engines DECLARED to take this file for internal flow, in their declared ladder
        # order (engines/capability.py). When none takes it, every internal engine stays a
        # candidate so admission refuses with the honest account rather than this node guessing.
        from meshpipeline.engines.capability import engines_for, geometry_form_of_state
        candidates = (list(engines_for("internal", geometry_form_of_state(state)))
                      or sorted(engines_producing_topology("internal")))
        # Prefer the default engine when it qualifies, else the first in a STABLE order (the
        # declared ladder order, or by name). Was a raw `candidates[0]` - whichever engine
        # happened to come first in the catalog dict, so opening internal on another engine
        # silently re-pointed this branch.
        forced = (default_engine() if default_engine() in candidates
                  else (candidates[0] if candidates else default_engine()))
        # A run nobody chose an engine for takes the MEASURED recommendation for its geometry
        # when there is one (the engine with the best lab record on shapes like it).
        seeded = await _measured_ladder(state, forced)
        measured = str(seeded.get("order_recommended") or "") if seeded else ""
        source = "topology_internal"
        if measured and measured in candidates:
            forced, source = measured, "measured"
        logger.info("node_engine_select: topology=internal → %s (spec: %s) - job_id=%s",
                    forced, candidates, job_id)
        st = {**state, "engine_ladder": seeded} if seeded else state
        # ENG-10: the system's own pick moves to the engine that sets what the user asked (said in its own line)
        asks = await engine_for_asks({**st, "engine": forced, "engine_source": st.get("engine_source") or "system"},
                                     forced)
        if not asks:
            # THE ENGINE, BY NAME AND WHY: the run's live line shows this one sentence
            await _publish(job_id, engine_choice_words(forced, source), "forced")
        forced = str(asks.get("engine") or forced)
        st = {**st, **asks}
        _log_selection(job_id, {"chosen": forced, "source": source,
                                "model": None, "usage": None, **_ladder_facts(st, forced)})
        return {"engine": forced, **({"engine_ladder": seeded} if seeded else {}), **asks}

    # direct dispatch without any declaration: the deterministic default
    engine = default_engine()
    logger.info("node_engine_select: no pin, no declaration → default %s - job_id=%s",
                engine, job_id)
    await _publish(job_id, engine_choice_words(engine, "default"), "resolved")
    _log_selection(job_id, {"chosen": engine, "source": "default",
                            "model": None, "usage": None, **_ladder_facts(state, engine)})
    return {"engine": engine}
