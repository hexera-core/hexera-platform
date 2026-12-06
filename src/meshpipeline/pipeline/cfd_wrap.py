# Responsibility: THE CFD LADDER'S LAST RUNG - when every engine the run tried failed to make a
# valid flow mesh of the surface as drawn, mesh a WRAPPED copy of it once more (cad/surface_wrap),
# with the best flow engine, and say how far the wrapped surface lies from the CAD.
# Owns: when the rung runs (wanted), which engine meshes the wrapped surface, the graph node that
# starts it, the request the run's staging reads, the delivered mesh's caveat and its words.
# Boundaries: decisions over the run's state and the engine roster; the wrap itself is
# cad/surface_wrap's, the meshing the builder's. It never alters the customer's file.
# Collaborates with: pipeline/graph.py (routes the end of a failed run here), pipeline/engine_fallback.py
# (the ranked engines, the failure classes, the time a run needs), agents/builder/attempt.py (stages
# the wrap), application/final_result.py and pipeline_run.py (the caveat), render/mesh_report.py.
"""THE WRAP RUNG (docs/RULES.md LAD-cfd-5..7).

FEA has fTetWild as the rung that always meshes (LAD-fea-9). CFD had none: a surface whose faces
cross, whose shells overlap or leave gaps, failed every engine, and the run ended with no mesh.
Commercial meshers wrap such a surface first (STAR-CCM+'s surface wrapper, Fluent Meshing's
wrap): a closed, clean skin laid over the CAD, gaps narrower than the wrap distance closed.

This rung runs only when the run would otherwise END WITH NO MESH - every regular attempt and every
switch of the ladder spent, and no earlier attempt sound (LAD-cfd-3 comes first). So it never
changes a run that delivers today. It runs once, on the best of snappyHexMesh and cfMesh that the
approved request admits (the run's own measured ranking); a user-named engine is kept when it is
one of them, and never swapped. A failure on our side (the service, the request itself, a
review) is no geometry problem, and gets no wrap.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

STATE_KEY = "cfd_wrap"
RULE_RUNG = "LAD-cfd-5"
RULE_DISTANCE = "LAD-cfd-6"
RULE_REPORT = "LAD-cfd-7"
#: LAD-cfd-12: no wrap after an opening was lost to a narrow gap (the wrap closes small gaps, so it closes that one)
RULE_NO_WRAP_PORT_GAP = "LAD-cfd-12"
#: LAD-cfd-29: THE RUNG'S TIME CAP after a user-named engine that meshes no wrapped surface failed (the CAD-fitted
#: mesher stepped aside, say): the whole rung - every step - ends by this many seconds after it starts. On the board
#: that rung ate whole 100-minute jobs (00115811: snappyHexMesh on the wrap 83 min, then out of memory and the job's
#: wall); the engine the user named had already said in seconds that it cannot mesh the part.
RULE_CAP = "LAD-cfd-29"
CAP_AFTER_NAMED_S = 2700
#: The engines that mesh a wrapped surface, in the rung's own order: the two flow engines that build
#: body-fitted hex-dominant meshes with layers from any closed surface, then gmsh's tetrahedra
#: filled straight against the skin's own triangles (no remesh, no layers: the DEGRADED step that
#: cannot realistically fail on a closed, manifold, smooth skin). VMTK needs a tube.
WRAP_ENGINES = ("snappy", "cfmesh")
DEGRADED_ENGINE = "gmsh"
#: The flows the rung serves.
WRAP_FLOWS = ("external", "internal")
#: The caveat kind a delivery carries when its mesh was built on the wrapped surface.
WRAPPED_SURFACE = "wrapped_surface"

#: Failures that are not the geometry's: another surface could not change them.
_NOT_THE_GEOMETRY = frozenset({"run_infrastructure", "domain_extent", "boundary_type",
                               "contract_mismatch", "region_split", "review_incomplete"})

#: ENG-tmp3: A RUNG RUNS ONLY WHEN WHAT IT CHANGES BEARS ON THE REFUSAL. The wrap changes the surface, nothing else:
#: these checks refused a mesh the engine BUILT for what the plan lays on its wall cells, and the same plan lays it the
#: same way on a wrapped wall. Measured (dev, 4 Dec, a 368-defect submarine): the wall-layer check refused the mesh of
#: the surface as drawn, then the wrapped surface's 20 minutes later with the same reason (58% of the wall).
RULE_BEARS = "ENG-tmp3"
WRAP_UNCHANGED_GATES = frozenset({"wall_function_layer"})


def record(state: Mapping) -> dict:
    rec = state.get(STATE_KEY)
    return dict(rec) if isinstance(rec, Mapping) else {}


def tried(state: Mapping) -> bool:
    """The run is on the wrap rung (or was): every attempt from it on meshes the wrapped surface,
    and a failure there ends the run."""
    return bool(record(state).get("tried"))


def flow_of_state(state: Mapping) -> str:
    from meshpipeline.engines.capability import flow_of
    return flow_of(state.get("purpose", ""))


def why_not(state: Mapping, *, now: float | None = None) -> str:
    """'' when the wrap rung runs for this failed run, else the reason it does not (for the log)."""
    import meshpipeline.settings.policy as polcfg
    if not polcfg.CFD_WRAP_ENABLED:
        return "the wrap rung is switched off"
    if tried(state):
        return "the run already meshed a wrapped surface"
    if state.get("executor_success"):
        return "the last attempt did not fail"
    if state.get("user_dispute"):
        return "a dispute rebuild keeps the mesh it disputes"
    if state.get("api_failure"):
        return "the run stopped on our side, not on the geometry"
    if state.get("builder_stop") and not _time_spent(state):
        return "the run stopped on our side, not on the geometry"
    flow = flow_of_state(state)
    if flow not in WRAP_FLOWS:
        return f"no wrap for {flow or 'an unknown flow'}"
    if (state.get("executor_failure_facts") or {}).get("part_closed"):
        return "the inside wrap found the part closed between its openings: a wrap changes nothing about that"
    cause = str(state.get("executor_failure_cause") or "")
    if cause in _NOT_THE_GEOMETRY:
        return f"the failure ({cause}) is not the geometry's"
    facts = state.get("executor_failure_facts")
    facts = facts if isinstance(facts, Mapping) else {}
    if state.get("geometry_unsuitable_reason") and set(facts.get("phases") or ()) - {"measured"}:
        return "the request asks for something these engines cannot build: a wrap changes nothing about that"
    from meshpipeline.pipeline import engine_fallback as lad
    if facts.get("port_region_dropped"):
        # LAD-cfd-12: an opening reaches the rest of its passage only through a gap narrower than the mesher's cells
        # (abc 63401's outlet_3: a 0.25-0.5 mm slit). The wrap bridges small gaps by design, so it closes that
        # one and the opening is cut off on the wrapped surface too (c2e8_p30a: attempts 2 and 3, both failed)
        return ("an opening was lost to a narrow gap in its passage, and a wrap closes small gaps, so it would "
                "close that one too")
    if lad.refused_by_design(state):
        return "the engines refuse this kind of file by design: a wrap changes nothing about that"
    if str(state.get("executor_failed_gate") or "") in WRAP_UNCHANGED_GATES and not facts.get("not_deliverable"):
        # ENG-tmp3: a built mesh refused for what its plan lays on the wall cells - a wrapped wall gets the same plan.
        # Not when a later check refused that mesh too (`not_deliverable`, executor): then nothing is held to deliver,
        # and the wrap is the one way left to a mesh (fb3 lab, 4 Dec: a 4.87 M mesh refused for its wall layer and
        # again for missing 10% of the CAD ended the run with no mesh after 45 minutes)
        return (f"{lad.check_words(str(state.get('executor_failed_gate')))} refused a mesh the engine built, and a "
                "wrapped surface gets the same plan on its wall: a wrap changes nothing about that")
    if not rung_steps(state):
        return "no flow engine that meshes a wrapped surface takes this request"
    # the rung brings its own time (CFD_WRAP_TIME_S), so a run whose earlier attempts ran out of their time still
    # reaches it (LAD-cfd-5) - and the run's one clock (TIME-tmp1) keeps its reserve out of the ladder's shares and
    # never holds it back: a clock never ends a run without a mesh
    return ""


def _time_spent(state: Mapping) -> bool:
    try:
        from meshpipeline.agents.builder.attempt import STOPPED_TIME_SPENT
    except Exception:  # noqa: BLE001 - an unreadable stop is not a time-out
        return False
    return str(state.get("builder_stop") or "") == STOPPED_TIME_SPENT


def wanted(state: Mapping) -> bool:
    try:
        why = why_not(state)
    except Exception:  # noqa: BLE001 - a question the rung cannot answer ends the run as before
        logger.warning("cfd wrap: could not tell whether the wrap rung runs", exc_info=True)
        return False
    if why:
        logger.info("cfd wrap: no wrap rung (%s) - job_id=%s", why, state.get("job_id"))
    return not why


def rung_steps(state: Mapping) -> list[str]:
    """THE RUNG'S ENGINES, in order (LAD-cfd-5): the user's own first when they named snappyHexMesh
    or cfMesh; then the two in the run's ranked order (ENG-5); then gmsh's tetrahedra against the
    skin as it is (the degraded step) - each only when it admits the whole approved request. Inside
    the rung the next engine takes over when one fails on the wrapped surface, and the delivery
    says so: the skin is clean, so the engine is the only thing left to change."""
    from meshpipeline.pipeline import engine_fallback as lad
    able = list(lad.able_engines(state))
    out: list[str] = []
    approved = lad.approved_engine(state)
    if not lad.may_switch_on_its_own(state) and approved in WRAP_ENGINES:
        out.append(approved)
    for name in [*able, *WRAP_ENGINES]:
        if name in WRAP_ENGINES and name not in out and (name in able or name == approved):
            out.append(name)
    # the degraded step meshes every closed shell of the skin (one volume each), so the passage
    # count that holds the engines above to one job does not hold it back
    if DEGRADED_ENGINE in lad._admitting(state) and DEGRADED_ENGINE not in out:
        out.append(DEGRADED_ENGINE)
    return out


def capped(state: Mapping) -> bool:
    """LAD-cfd-29: the rung is time-capped - the user named the engine (never switched on its own) and it is not one
    that meshes a wrapped surface, so the rung meshes with an engine they did not name."""
    from meshpipeline.pipeline import engine_fallback as lad
    approved = lad.approved_engine(state)
    return bool(approved) and not lad.may_switch_on_its_own(state) and approved not in WRAP_ENGINES


def cap_left_s(state: Mapping, *, now: float | None = None) -> float | None:
    """The seconds left under the rung's LAD-cfd-29 cap (0 when spent), or None when the rung is not capped."""
    until = record(state).get("cap_until")
    if not isinstance(until, (int, float)) or isinstance(until, bool) or until <= 0:
        return None
    return max(0.0, float(until) - (time.time() if now is None else float(now)))


def wrap_engine(state: Mapping) -> str:
    """The engine of the rung's step now due ('' when none is)."""
    steps = record(state).get("steps") or rung_steps(state)
    step = int(record(state).get("step", -1)) + 1
    return str(steps[step]) if 0 <= step < len(steps) else ""


def next_step(state: Mapping) -> bool:
    """On the rung, the step that just failed leaves another engine to try on the same skin -
    unless the failure was ours (the service), which another engine does not change."""
    rec = record(state)
    if not rec.get("tried") or state.get("executor_success") or state.get("api_failure"):
        return False
    if str(state.get("executor_failure_cause") or "") in _NOT_THE_GEOMETRY:
        return False
    from meshpipeline.pipeline import engine_fallback as lad
    if lad.stays_on_external(state):
        # ENG-tmp3 (CFDREQ-27 on the rung): an external flow's refusal no engine changes moves no engine on the wrap
        # either - the dev run of 4 Dec went on to cfMesh after it and never ended
        return False
    steps = list(rec.get("steps") or [])
    step = int(rec.get("step", 0)) + 1
    if step >= len(steps):
        return False
    # TIME-tmp1: the run's clock never stops the rung - past the bound, node_cfd_wrap goes straight to its last step
    step = _step_due(steps, step, state)
    if steps[step] == DEGRADED_ENGINE and _holds_sound(state):
        # ENG-tmp3: the degraded step (tetrahedra, no wall layers) never beats a sound mesh the run already holds
        return False
    return True


def _past_bound(state: Mapping) -> bool:
    """TIME-tmp1: the run's whole bound is used up (a dispute rebuild has no clock of the run it disputes)."""
    if state.get("user_dispute"):
        return False
    try:
        from meshpipeline.contracts import run_clock
        return run_clock.past_bound(run_clock.root_of_job(str(state.get("job_id") or "")))
    except Exception:  # noqa: BLE001 - a clock not read changes no step
        return False


def _step_due(steps: list, step: int, state: Mapping) -> int:
    """The rung's step to run next: `step`, or - past the run's bound, with a middle engine due - the last step (the
    degraded one that cannot realistically fail on a clean skin), so the run still ends with a mesh, as soon as it
    can (TIME-tmp1)."""
    if 0 < step < len(steps) - 1 and DEGRADED_ENGINE in steps[step:] and _past_bound(state):
        return steps.index(DEGRADED_ENGINE, step)
    return step


def _holds_sound(state: Mapping) -> bool:
    """The run holds a sound mesh it can deliver (resolution_policy.deliverable_sound)."""
    try:
        from meshpipeline.engines import resolution_policy as _rp
        return _rp.deliverable_sound(state) is not None
    except Exception:  # noqa: BLE001 - an unreadable record holds nothing
        return False


def _failed_engines(state: Mapping) -> list[str]:
    from meshpipeline.pipeline import engine_fallback as lad
    return [e for e in lad.tried_engines(state) if e]


def opening_note(state: Mapping, engine: str) -> str:
    """What the user reads as the rung starts."""
    from meshpipeline.pipeline import engine_fallback as lad
    names = [lad.engine_label(e, article='the') for e in _failed_engines(state)]
    who = (f"{names[0][:1].upper()}{names[0][1:]} could not" if len(names) == 1 else
           f"Neither {names[0]} nor {names[1]} could" if len(names) == 2 else
           f"None of {', '.join(names[:-1])} and {names[-1]} could") if names else "No engine could"
    failure = lad.classify(state)
    why = f": {failure.reason}" if failure is not None else ""
    return (f"{who} mesh the surface as drawn{why}. Last try: I am wrapping it into a clean, closed "
            f"surface that follows your CAD to within a measured distance, closing only gaps "
            f"narrower than that, and meshing the wrap with {lad.engine_label(engine, article='a')}. Your file "
            "is not changed, and the result will say how far the wrap lies from your CAD.")


async def node_cfd_wrap(state) -> dict:
    """THE WRAP RUNG STARTS (LAD-cfd-5): the next attempt meshes a wrapped copy of the surface, on
    the wrap engine, fresh. Its staging reads the request this sets (agents/builder/attempt)."""
    from meshpipeline.engines.registry import resolve_engine_params
    from meshpipeline.pipeline import engine_fallback as lad
    from meshpipeline.pipeline.engine_select import _publish

    job_id = str(state.get("job_id", "") or "unknown")
    prev = record(state)
    steps = list(prev.get("steps") or rung_steps(state))
    step = int(prev.get("step", -1)) + 1 if prev.get("tried") else 0
    if step >= len(steps):                             # the route asked first
        return {}
    step = _step_due(steps, step, state)               # TIME-tmp1: past the bound, the last step next
    engine = steps[step]
    failure = lad.classify(state)
    ladder = lad.with_attempt(state, failure)
    attempt = int(state.get("retry_count", 0) or 0) + 1
    frm = str(state.get("engine") or "")
    if failure is not None:
        ladder = lad.with_switch(ladder, attempt=attempt, frm=frm, to=engine, failure=failure,
                                 why="every engine failed on the surface as drawn: the wrap rung",
                                 changes=("meshed on a wrapped surface",))
    failed = failure.as_dict() if failure is not None else {}
    done = [dict(d) for d in (prev.get("done") or [])]
    if prev.get("tried"):
        done.append({"engine": prev.get("engine"), "reason": failed.get("reason"),
                     "cause": failed.get("cause")})
    rec: dict[str, Any] = {"tried": True, "rule": RULE_RUNG, "engine": engine, "attempt": attempt,
           "flow": flow_of_state(state),
           "after": prev.get("after") if prev.get("tried") else _failed_engines(state),
           "failure": prev.get("failure") if prev.get("tried") else failed,
           "steps": steps, "step": step, "done": done,
           "degraded": engine == DEGRADED_ENGINE}
    judged = prev.get("judged") if prev.get("tried") else judged_refusal(state)
    if judged:
        rec["judged"] = judged
    # LAD-cfd-29: the cap is set once, as the rung starts, and every later step keeps to it
    cap_until = prev.get("cap_until") if prev.get("tried") else (
        time.time() + float(CAP_AFTER_NAMED_S) if capped(state) else None)
    if cap_until:
        rec["cap_until"] = float(cap_until)
        rec["cap_rule"] = RULE_CAP
    try:
        from meshpipeline.contracts import decision_record as dr
        dr.cite(job_id, stage="engine_ladder", decided="wrap rung", value=engine, rule=RULE_RUNG,
                inputs={"attempt": attempt, "failed_engines": rec["after"],
                        "failure": failed.get("cause")},
                words=(f"every engine failed on the surface as drawn; attempt {attempt} meshes a "
                       f"wrapped copy of it with {engine}"))
    except Exception:  # noqa: BLE001 - a record never changes the rung
        logger.debug("cfd wrap: rung not recorded", exc_info=True)
    logger.warning("node_cfd_wrap: every engine failed on the surface as drawn - attempt %d meshes "
                   "a wrapped surface with %s - job_id=%s", attempt, engine, job_id)
    note = (opening_note(state, engine) if step == 0 else
            step_note(str(prev.get("engine") or ""), engine, failed.get("reason") or ""))
    if step == 0 and cap_until:
        note += f" This last try has up to {CAP_AFTER_NAMED_S // 60} minutes."
    if not state.get("user_dispute"):
        # TIME-tmp1: a last try that starts past the run's bound says the run takes longer than it said
        try:
            from meshpipeline.contracts import run_clock
            over = run_clock.over_words(run_clock.root_of_job(job_id))
        except Exception:  # noqa: BLE001 - a line about the clock never stops the rung
            over = ""
        if over:
            note += " " + over
    await _publish(job_id, note, f"cfd-wrap:{attempt}")
    # THE RUNG'S OWN TIME (LAD-cfd-5): every step starts with at least CFD_WRAP_TIME_S ahead of it,
    # whatever the earlier attempts spent - a run that timed out still gets its last rung
    import meshpipeline.settings.policy as polcfg
    ahead = time.time() + float(polcfg.CFD_WRAP_TIME_S)
    deadlines = {k: max(float(state.get(k) or 0.0), ahead)
                 for k in ("pipeline_deadline_epoch", "builder_deadline_epoch") if state.get(k)}
    if cap_until:
        # LAD-cfd-29: never past the cap, whatever the run had left
        deadlines = {k: min(v, float(cap_until)) for k, v in deadlines.items()}
    return {
        **deadlines,
        "builder_stop": "",
        "engine": engine,
        "engine_params": resolve_engine_params(engine, dict(state.get("engine_params") or {})),
        "builder_mode": "initial",
        "builder_noop_count": 0,
        # a MEASURED refusal of the surface as drawn (it crosses itself) is what the wrap answers:
        # the wrapped surface is meshed, not refused again
        "geometry_unsuitable_reason": "",
        "classifier_result": {**dict(state.get("classifier_result") or {}),
                              "summary": (f"This attempt meshes a WRAPPED copy of the surface with "
                                          f"{lad.engine_label(engine)}: every engine failed on the "
                                          "surface as drawn. The staged surface is already closed and "
                                          "clean; plan as for any surface of this part."),
                              "error_source": "cfd_wrap"},
        "engine_ladder": ladder,
        STATE_KEY: rec,
        **lad._ladder_step(state, attempt=attempt, switch_to=engine),
    }


#: LAD-cfd-13: the run's last JUDGED refusal stays its final word when the wrap rung ends without a mesh
RULE_JUDGED_STANDS = "LAD-cfd-13"
_JUDGED_KEYS = ("executor_failed_gate", "executor_failure_cause", "executor_failure_facts", "executor_output")


#: INS-46: a staging stop the file itself caused stays the run's final word when the wrap rung leaves no mesh
RULE_STAGING_STANDS = "INS-46"


def _judged(state: Mapping) -> bool:
    """The attempt in `state` failed on a check that judged a mesh it built (engine_fallback.GATE_LEVERS: cell shape,
    an opening's size, the CAD check, the trial solve, a boundary type) - not on a mesh that never came out - or
    (INS-46) its staging stopped on the file in words of its own (cad/internal_surface STAGING_GATE, from the file,
    with a reason): two overlapping shells that need a CAD repair (abc 140801) ended the run on the wrap rung's
    "stopped while preparing the mesh ... the notes above say what it stopped on"."""
    from meshpipeline.pipeline.engine_fallback import GATE_LEVERS
    if state.get("executor_success"):
        return False
    gate = str(state.get("executor_failed_gate") or "")
    if gate in GATE_LEVERS:
        return True
    from meshpipeline.cad.internal_surface import STAGING_GATE
    facts = state.get("executor_failure_facts")
    facts = facts if isinstance(facts, Mapping) else {}
    return gate == STAGING_GATE and bool(str(facts.get("reason") or "").strip()) and not facts.get("ours")


def judged_refusal(state: Mapping) -> dict | None:
    """The refusal the wrap rung starts after, kept when a check judged a mesh it built (LAD-cfd-13), else None."""
    if not _judged(state):
        return None
    facts = state.get("executor_failure_facts")
    return {"engine": str(state.get("engine") or ""), "attempt": int(state.get("retry_count", 0) or 0),
            "executor_failed_gate": str(state.get("executor_failed_gate") or ""),
            "executor_failure_cause": str(state.get("executor_failure_cause") or ""),
            "executor_failure_facts": dict(facts) if isinstance(facts, Mapping) else {},
            "executor_output": str(state.get("executor_output") or "")}


def with_judged_refusal(state: Mapping) -> dict:
    """THE JUDGED REFUSAL STAYS THE FINAL WORD (LAD-cfd-13): a run whose wrap rung ended without a mesh, after a check
    had refused a mesh the run built, ends on that check's refusal - never on the wrap's own unjudged failure (abc
    99768: "About 55.0% of your CAD surface is not reached by the mesh" became "constant/polyMesh is incomplete").
    A wrapped mesh that was itself judged keeps its own refusal. `state` unchanged (a copy) otherwise."""
    out = dict(state)
    rec = record(state)
    judged = rec.get("judged")
    if not rec.get("tried") or not isinstance(judged, Mapping) or _judged(state) or state.get("executor_success"):
        return out
    wrap_failure = str(state.get("executor_output") or "").strip()
    out.update({k: judged.get(k) for k in _JUDGED_KEYS})
    from meshpipeline.cad.internal_surface import STAGING_GATE
    out["executor_failure_facts"] = {**dict(judged.get("executor_failure_facts") or {}),
                                     "judged_stands": (RULE_STAGING_STANDS
                                                       if judged.get("executor_failed_gate") == STAGING_GATE
                                                       else RULE_JUDGED_STANDS),
                                     "wrap_failure": wrap_failure[:600]}
    logger.warning("cfd wrap: %s - the wrap rung left no judged mesh; the run ends on %s's refusal of attempt %s - "
                   "job_id=%s", RULE_JUDGED_STANDS, judged.get("executor_failed_gate"), judged.get("attempt"),
                   state.get("job_id"))
    return out


# ----------------------------------------------------------------- the request, the report --
def step_note(frm: str, to: str, reason: str) -> str:
    """What the user reads when the next engine takes over the wrapped surface."""
    from meshpipeline.contracts.failure_cause import clean_reason
    from meshpipeline.pipeline import engine_fallback as lad
    reason = clean_reason(reason)                  # WORD-tmp9: the mesher's words as a user reads them
    why = f" ({reason})" if reason else ""
    if to == DEGRADED_ENGINE:
        return (f"{lad.engine_label(frm, start=True, article='the')} could not mesh the wrapped surface either{why}. "
                f"Last step: {lad.engine_label(to, article='the')} fills the same wrapped surface with tetrahedra, without wall "
                "layers - a degraded mesh, said as one beside it.")
    return (f"{lad.engine_label(frm, start=True, article='the')} could not mesh the wrapped surface{why}. Trying "
            f"{lad.engine_label(to, article='a')} on the same wrapped surface.")


def write_request(workspace: Path, state: Mapping) -> bool:
    """The wrap request beside the run's surface (cad/surface_wrap.WRAP_REQUEST_FILE), for every
    staging route to read; removed when the run is not on the rung. True when one was written."""
    from meshpipeline.cad.surface_wrap import WRAP_REQUEST_FILE
    path = Path(workspace) / WRAP_REQUEST_FILE
    if not tried(state):
        if path.exists():
            path.unlink()
        return False
    rec = record(state)
    path.write_text(json.dumps({"flow": rec.get("flow"), "engine": rec.get("engine"),
                                "rule": RULE_RUNG}), encoding="utf-8")
    return True


def read_request(workspace: Path) -> dict | None:
    from meshpipeline.cad.surface_wrap import WRAP_REQUEST_FILE
    path = Path(workspace) / WRAP_REQUEST_FILE
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def read_report(workspace: Path | str | None) -> dict | None:
    from meshpipeline.cad.surface_wrap import WRAP_REPORT_FILE
    if not workspace:
        return None
    try:
        rec = json.loads((Path(workspace) / WRAP_REPORT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def delivered(state: Mapping) -> dict | None:
    """The wrap the delivered mesh was built on: the rung's record and the staging's measured
    report, or None when the delivered mesh is not a wrapped one."""
    if not tried(state):
        return None
    rep = read_report(state.get("openfoam_workspace"))
    if not rep:
        return None
    return {**record(state), "report": rep}


# ------------------------------------------------------------------------------ the words ----
def caveat_of(wrap: Mapping | None, *, executor_success: bool, failed_gate: str) -> dict | None:
    """THE one predicate for the wrapped-surface caveat (application/final_result): None unless the
    executor validated a mesh built on the wrap, with no gate failed."""
    if not wrap or not executor_success or failed_gate:
        return None
    rep = wrap.get("report") if isinstance(wrap.get("report"), Mapping) else {}
    if not rep:
        return None
    keep = ("distance_m", "cube_m", "max_m", "p95_m", "max_on_cad_m", "p95_on_cad_m",
            "bridged_spots", "spots", "cad_to_skin_max_m", "smoothed_faces", "dry_faces",
            "patches", "words", "openings_moved")
    return {"kind": WRAPPED_SURFACE, "rule": RULE_REPORT, "engine": wrap.get("engine"),
            "after": list(wrap.get("after") or []),
            "done": [dict(d) for d in (wrap.get("done") or []) if isinstance(d, Mapping)],
            "degraded": bool(wrap.get("degraded")),
            "reason": str((wrap.get("failure") or {}).get("reason") or ""),
            **{k: rep.get(k) for k in keep if rep.get(k) is not None}}


#: WRAP-told: where a wrap the ENGINE made itself is read - the delivered mesh's quality record. The hex core's wrapped
#: wall (engines/bodyfit/wrapped_run.delivered, WRAP-6) and the inside wrap's fluid wall (cad/alpha_wrap/inside_stage,
#: WRAP-8) both write {"wrap": {"wrapped": True, ...}} there. A wall re-meshed from a clean triangle file
#: (wrap.direct, LAD-cfd-tmp15) is no wrap and carries no note.
MESH_WRAP_KEYS = ("rule", "reason", "inside", "sealed_gap_mm", "wall_to_file_p95_mm", "wall_to_file_max_mm",
                  "file_to_wall_max_mm", "sharp_edges_max_mm", "bare_spots", "words")


def mesh_wrap_caveat(quality: Mapping | None, *, executor_success: bool, failed_gate: str) -> dict | None:
    """The SAME note as the rung's (caveat_of) for a mesh an engine built on its own wrapped wall: never a wrapped
    delivery without it. None unless the executor validated the mesh and its quality record says it was wrapped."""
    if not executor_success or failed_gate or not isinstance(quality, Mapping):
        return None
    w = quality.get("wrap")
    if not isinstance(w, Mapping) or not w.get("wrapped"):
        return None
    return {"kind": WRAPPED_SURFACE, "source": "mesh",
            **{k: w.get(k) for k in MESH_WRAP_KEYS if w.get(k) not in (None, "")}}


def fact_record(wrap: Mapping | None) -> dict | None:
    """The rung's wrap (delivered(state)) in the shape the delivered mesh's quality record carries ({"wrapped": True,
    ...}), so the run box notes it the same way as an engine's own wrap (contracts/narration.wrap_note). None for no
    wrap report."""
    rep = (wrap or {}).get("report") if isinstance((wrap or {}).get("report"), Mapping) else None
    if not rep:
        return None
    far = rep.get("max_on_cad_m") if rep.get("max_on_cad_m") is not None else rep.get("max_m")
    places = [{"face": s.get("patch")} for s in (rep.get("spots") or []) if isinstance(s, Mapping) and s.get("patch")]
    return {"wrapped": True, "source": "rung",
            **({"wall_to_file_max_mm": float(far) * 1000.0} if far is not None else {}),
            **({"places": places} if places else {})}


def _mesh_wrap_lines(c: Mapping) -> list[str]:
    """The short note for an engine's own wrap: that it was wrapped, then the engine's own sentence (why, what changed
    in mm, which spots); only when the engine said none, what changed from its numbers."""
    lines = ["  - The mesh was built on a wrapped surface laid over your CAD, not on your exact faces."]
    words = str(c.get("words") or "").strip()
    if words:
        return [*lines, f"    {words}"]
    changed = []
    if c.get("sealed_gap_mm"):
        changed.append(f"gaps narrower than about {_mm(float(c['sealed_gap_mm']) / 1000.0)} were closed")
    if c.get("sharp_edges_max_mm"):
        changed.append(f"sharp edges were rounded by up to {_mm(float(c['sharp_edges_max_mm']) / 1000.0)}")
    if c.get("wall_to_file_max_mm"):
        changed.append(f"the wall sits up to {_mm(float(c['wall_to_file_max_mm']) / 1000.0)} from your CAD at the "
                       "worst point")
    if changed:
        lines.append(f"    What changed: {'; '.join(changed)}.")
    return lines


def _mm(m: Any) -> str:
    from meshpipeline.cad.surface_wrap import _mm as mm
    try:
        return mm(float(m))
    except (TypeError, ValueError):
        return "an unmeasured distance"


def caveat_lines(c: Mapping) -> list[str]:
    """The delivery's lines for a mesh built on the wrapped surface, in plain words."""
    if c.get("source") == "mesh":
        return _mesh_wrap_lines(c)
    from meshpipeline.pipeline import engine_fallback as lad
    words = str(c.get("words") or "").strip() or "Meshed on a wrapped surface"
    lines = [f"  - {words[0].upper()}{words[1:]}."]
    names = [lad.engine_label(str(e)) for e in (c.get("after") or []) if e]
    reason = str(c.get("reason") or "").strip()
    if names:
        lines.append(f"    Why: {', '.join(names)} could not mesh the surface as drawn"
                     + (f" ({reason})" if reason else "") + ".")
    gap = 2.0 * float(c.get("distance_m") or 0.0)
    if gap > 0:
        lines.append(f"    The wrap closed only gaps narrower than {_mm(gap)} and left out faces the "
                     "flow cannot reach (faces that cross, doubled faces, the inside of overlapping "
                     "shells).")
    for s in list(c.get("spots") or [])[:3]:
        if not isinstance(s, Mapping):
            continue
        at = ", ".join(f"{float(v) * 1000:.4g}" for v in (s.get("centre_m") or []))
        lines.append(f"    Bridged at ({at}) mm on {s.get('patch')}: the wrap lies up to "
                     f"{_mm(s.get('max_m'))} from your CAD there.")
    more = int(c.get("bridged_spots") or 0) - min(3, len(c.get("spots") or []))
    if more > 0:
        lines.append(f"    ...and {more} more bridged spot{'s' if more != 1 else ''}, listed in the "
                     "mesh report.")
    for m in c.get("openings_moved") or []:
        if isinstance(m, Mapping) and m.get("opening"):
            lines.append(f"    CONCERN - {m['opening']}: no wrap distance tried kept the way to this "
                         "opening open (it narrows below what the wrap can draw, or leads only into a "
                         "dead end), so the opening is placed on the wrap's wall nearest where it is "
                         f"drawn, {_mm(m.get('moved_m'))} from it, with the same area. Check the flow "
                         "there before trusting results near it.")
    for d in c.get("done") or []:
        if isinstance(d, Mapping) and d.get("engine"):
            lines.append(f"    {lad.engine_label(str(d['engine']), start=True, article='the')} could not mesh the wrapped surface"
                         + (f" ({d.get('reason')})" if d.get("reason") else "") + "; "
                         + f"{lad.engine_label(str(c.get('engine') or ''), article='the')} took over.")
    if c.get("degraded"):
        lines.append("    DEGRADED: this is a tetrahedral mesh without wall layers, the rung's last "
                     "step. Use it for a first look; near-wall results (shear, heat transfer) need "
                     "the layered mesh a fixed CAD gives.")
    lines.append("    Every face of the wrap is named after the nearest face of your CAD, so your "
                 "boundaries keep their names.")
    return lines


WRAPPED_SURFACE_CLOSING = (
    "The mesh passed every automatic check. It follows the wrap, not your exact CAD: for a mesh on "
    "your exact surface, close the gaps and remove the crossing faces in the CAD, then run it again.")


__all__ = ["CAP_AFTER_NAMED_S", "DEGRADED_ENGINE", "RULE_CAP", "RULE_DISTANCE", "RULE_REPORT", "RULE_RUNG",
           "STATE_KEY", "WRAPPED_SURFACE", "WRAPPED_SURFACE_CLOSING", "WRAP_ENGINES", "cap_left_s", "capped",
           "caveat_lines", "caveat_of", "fact_record", "mesh_wrap_caveat",
           "delivered", "next_step", "node_cfd_wrap", "opening_note", "read_report", "read_request",
           "record", "rung_steps", "step_note", "tried", "wanted", "why_not", "wrap_engine",
           "write_request"]
