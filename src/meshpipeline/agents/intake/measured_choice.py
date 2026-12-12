# Responsibility: Give the intake the measured engine recommendation for the uploaded geometry, and the words it is put in.
# Boundaries: advice and wording; it confirms nothing on its own - the user's yes, or their naming of an engine, does.
# Collaborates with: engines/fitness.py (the ranking), cad/shape_traits.py (the measurement), agents/intake/agent.py,
#                    agents/intake/executor.py (the proposal), agents/intake/engine_selection.py (the question).
"""THE MEASURED RECOMMENDATION, AT THE INTAKE.

Areen's rule: the system recommends the best engine for THIS geometry and says why; the user picks.
Before, the intake model picked an engine from a paragraph of prose per engine. Now the uploaded
file is measured (cad/shape_traits.py), every engine that can take it for the confirmed flow is
ranked by its lab record on shapes measured to be like it (engines/fitness.py), and the ONE engine
question the application asks names the best one, with its evidence, and lists the others with
their fit. The model presents it and explains it when asked; it does not pick another on its own.
The user's answer decides: a yes takes the recommendation, naming any other engine takes that one.

API-NO-CAD (dev, 11 Dec, the yacht as external CFD): THE MEASUREMENT IS NEVER MADE IN A CHAT TURN. It was: the
confirm's turn fetched the 20 MB Rhino upload into the API, rebuilt its 20,641 faces as exact CAD, tessellated and
measured it - over the 300 s the request may live, so the confirm died with 503 and no plan came. FEA solids had
already been kept out of it (22 Oct: ten OOM kills of the API in ten minutes). Now the geometry worker measures the
shape when it names a flow part (`keep_traits`, kept beside the check) and a turn reads what was kept (`kept_traits`);
no turn on any route fetches the upload (`staged_upload` is ""). With nothing kept the engines are ranked on the
flow and the file's kind alone, and the model is told the geometry was not measured.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

#: The GUARD on a turn's wait for the geometry to be measured (docs/RULES.md TIME-4). The turn
#: waits for the measurement - a fixed amount of work, cached once made - so the engine it
#: recommends never depends on how busy the worker was. This only stops a hung measurement; a trip
#: is that measurement failing (recorded as a guard trip), never "no recommendation this turn".
MEASURE_WAIT_S = 300.0


#: where the worker keeps the shape's traits beside the check (application/geometry_check.check_object_key)
TRAITS_FILE = "shape_traits.json"
#: the note an unmeasured ranking carries (its traits are the flow and the file's kind only)
NOT_MEASURED = "not measured: ranked on the flow and the file's kind only"


def staged_upload(session_id: str, source_ref=None) -> str:
    """API-NO-CAD: always "" - a chat turn never fetches the upload (it used to fetch it back from storage to measure
    it here; the geometry worker measures it now, `keep_traits`). Kept so every caller reads "no file" the one way."""
    del session_id, source_ref
    return ""


def keep_traits(session_id: str, path, *, flow: str, input_kind: str, patches: Sequence[Mapping] = (),
                surface_unit_to_m: float | None = None, source_sha: str = "") -> dict | None:
    """ON THE GEOMETRY WORKER: measure the upload at `path` for this flow (cad/shape_traits.measure_file) and keep the
    traits beside the check for the chat's turns. The kept record, or None. Never raises."""
    import json

    from meshpipeline.cad.shape_traits import measure_file
    try:
        traits = measure_file(path, flow=flow, input_kind=input_kind, patches=list(patches),
                              surface_unit_to_m=surface_unit_to_m)
        got = {"rule": "API-NO-CAD", "flow": flow, "input_kind": input_kind, "source_sha": source_sha,
               "traits": traits.as_dict()}
        from meshpipeline.application.geometry_check import _store_json, check_object_key
        _store_json(check_object_key(str(session_id), TRAITS_FILE), json.loads(json.dumps(got, default=str)))
        return got
    except Exception as exc:  # noqa: BLE001 - the turns rank on the flow alone
        logger.warning("Intake: the shape traits were not kept (%s: %s) - session=%s", type(exc).__name__,
                       str(exc)[:200], session_id)
        return None


def kept_traits(session_id: str, flow: str, input_kind: str = ""):
    """The traits the worker kept for this session's upload when they were measured for this flow, else None (read
    from storage only: never measured here). Never raises."""
    import json

    if not session_id or not flow:
        return None
    try:
        from meshpipeline.application.geometry_check import check_object_key
        from meshpipeline.cad.shape_traits import ShapeTraits
        from meshpipeline.contracts.object_storage import get_object_store
        got = json.loads(get_object_store().get_bytes(object_key=check_object_key(str(session_id), TRAITS_FILE)))
        if not isinstance(got, dict) or got.get("flow") != flow or not isinstance(got.get("traits"), dict):
            return None
        data = dict(got["traits"])
        if input_kind:
            data["input_kind"] = input_kind
        return ShapeTraits.from_dict(data)
    except Exception:  # noqa: BLE001 - none kept
        return None


#: CHAT-N7: why the "closed" fact came from the part check, not the shape measurement
FROM_THE_CHECK = "not one closed solid: read from the part check's own count of loose faces and open edges"


def facts_from_check(facts: Mapping | None) -> dict:
    """CHAT-N7 (dev, 12 Dec, the yacht as external CFD): THE FIRST-PICK FACTS THE PART CHECK ALREADY HOLDS, for a
    ranking whose kept traits lack them (none kept, or a measurement that read nothing). The check counts a CAD file's
    faces in no solid (LOOSE-2, geometry_check._note_loose_faces; edge_health's loose_faces) and a triangle file's open
    and branching edges (edge_health, VIEW-1): any of them means the file is not one closed solid -> {"closed": False}.
    Only that: a clean count claims nothing (it is not the census's welded "closed"), so a clean part ranks as before.
    {} with nothing to say. Pure."""
    f = facts if isinstance(facts, Mapping) else {}
    loose = f.get("loose_faces") if isinstance(f.get("loose_faces"), Mapping) else {}
    health = f.get("edge_health") if isinstance(f.get("edge_health"), Mapping) else {}

    def _n(v) -> int:
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0

    if _n(loose.get("loose")) > 0 or _n(health.get("loose_faces")) > 0:
        return {"closed": False}
    if f.get("read_as") == "mesh" and (_n(health.get("open")) > 0 or _n(health.get("branching")) > 0):
        return {"closed": False}
    return {}


def with_check_facts(traits, session_id: str, flow: str, input_kind: str = ""):
    """CHAT-N7: the kept traits (or, with none kept, the flow and the file's kind) with the part check's own first-pick
    facts filled in where the traits do not carry them (facts_from_check). Read from storage only - nothing is
    fetched, converted or measured (API-NO-CAD). The traits as given when the check says nothing. Never raises."""
    try:
        from meshpipeline.application.geometry_check import read_check
        from meshpipeline.cad.shape_traits import ShapeTraits
        got = facts_from_check((read_check(str(session_id)) or {}).get("facts")) if session_id and flow else {}
        if not got:
            return traits
        base = traits.as_dict() if traits is not None else {
            "flow": flow, "input_kind": input_kind, "notes": [NOT_MEASURED]}
        fill = {k: v for k, v in got.items() if base.get(k) is None}
        if not fill:
            return traits
        notes = [*list(base.get("notes") or ()), FROM_THE_CHECK]
        return ShapeTraits.from_dict({**base, **fill, "notes": notes})
    except Exception as exc:  # noqa: BLE001 - the traits as kept
        logger.info("Intake: the check's facts were not read for the ranking (%s)", type(exc).__name__)
        return traits


def check_form(session_id: str) -> str:
    """The file's kind as the check read it ("cad" or "surface"), "" when not known. Never raises."""
    try:
        from meshpipeline.application.geometry_check import read_check
        facts = (read_check(str(session_id)) or {}).get("facts") or {}
        read_as = str(facts.get("read_as") or "")
        return "cad" if read_as == "cad" else "surface" if read_as == "mesh" else ""
    except Exception:  # noqa: BLE001 - the name answers
        return ""


def upload_form(staged: str, source_ref, session_id: str = "") -> str:
    """WHAT KIND OF FILE the user uploaded - a CAD solid or a surface mesh: as the geometry check read it (a STEP that
    is really a faceted mesh reads as the surface it is), else asked of the one reading (engines/capability
    .geometry_form) on a file at hand, then on the approved source's own name. '' claims nothing."""
    from meshpipeline.engines.capability import geometry_form
    read = check_form(session_id) if session_id else ""
    if read:
        return read
    for candidate in (staged, getattr(source_ref, "suffix_hint", ""),
                      getattr(source_ref, "original_filename", "")):
        form = geometry_form(candidate)
        if form:
            return form
    return ""


def able_engines(engines: Iterable[str], purpose: str, input_kind: str, form: str) -> list[str]:
    """The engines that can take this file for this confirmed case (the capability filter, read
    through the intake's own admission preview)."""
    from meshpipeline.agents.intake.validation import preview_admission
    return [e for e in engines
            if preview_admission(e, purpose, input_kind, dimensionality="3D",
                                 geometry_form=form or None).get("verdict") != "impossible"]


def source_format_of(*names) -> str:
    """The format key of the upload (contracts.intake_formats) from the first of `names` - a path,
    a file name or a suffix - that names one; '' when none does."""
    from pathlib import PurePath

    from meshpipeline.contracts.intake_formats import format_for_suffix

    for name in names:
        text = str(name or "").strip()
        if not text:
            continue
        suffix = text.lower() if text.startswith(".") and "/" not in text else PurePath(text).suffix.lower()
        fmt = format_for_suffix(suffix)
        if fmt is not None:
            return fmt.key
    return ""


def own_format_engines(engines: Iterable[str], source_format: str) -> list[str]:
    """Of `engines`, those that read the upload's own format themselves (fitness.reads_own_format),
    in the order given."""
    from meshpipeline.engines.fitness import reads_own_format
    return [e for e in engines if reads_own_format(e, source_format)]


def rank(*, path: str, purpose: str, input_kind: str, form: str, engines: Sequence[str],
         patches: Sequence[Mapping] = (), said: str = "", region_count: int | None = None,
         source_format: str = "", traits=None, measure: bool = True):
    """The recommendation for this upload and case, or None when nothing can be ranked (no flow,
    no engine that takes the file). An unmeasurable file is still ranked, on its flow alone, and
    its reasons say how little that is. An engine that reads the upload's own format itself ranks
    first (fitness.recommend); the format is the staged file's, unless the caller states it."""
    from meshpipeline.cad.shape_traits import ShapeTraits, measure_file
    from meshpipeline.engines.capability import flow_of
    from meshpipeline.engines.fitness import brief_facts, recommend

    flow = flow_of(purpose)
    if not flow:
        return None
    able = able_engines(engines, purpose, input_kind, form)
    if not able:
        return None
    if traits is None:
        # API-NO-CAD: a chat turn passes measure=False - what was kept, or the flow and the file's kind alone
        traits = measure_file(path, flow=flow, input_kind=input_kind, patches=list(patches)) if path and measure \
            else ShapeTraits(flow=flow, input_kind=input_kind, notes=(NOT_MEASURED,))
    if not traits.form and form:
        traits = ShapeTraits.from_dict({**traits.as_dict(), "form": form})
    brief = brief_facts(request_txt=said, patches=list(patches), region_count=region_count)
    return recommend(traits, able, brief=brief,
                     source_format=source_format or source_format_of(path))


async def rank_in_time(*, timeout_s: float = MEASURE_WAIT_S, **kw):
    """`rank` off the event loop, waited for until it is done (its guard `timeout_s` only stops a
    hung measurement, TIME-4); None when it fails or the guard trips."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(rank, **kw), timeout=timeout_s)
    except TimeoutError:
        logger.warning("Intake: the geometry measurement ran past its %.0f s guard - no engine "
                       "recommendation", timeout_s)
        from meshpipeline.contracts.work_limits import TIME_WAIT
        from meshpipeline.engines.determinism import note_guard_trip
        note_guard_trip("intake.recommendation", rule=TIME_WAIT, guard_s=float(timeout_s))
    except Exception as exc:  # noqa: BLE001 - advice never breaks a turn
        logger.warning("Intake: engine recommendation unavailable (%s: %s)",
                       type(exc).__name__, str(exc)[:200])
    return None


# #
# the words
# #

def _display(engine: str) -> str:
    from meshpipeline.agents.intake import vocabulary as _vocab
    return _vocab.to_display(_vocab.ENGINE, engine)


def _with_a(engine: str) -> str:
    """The engine inside a sentence: "a snapped cube mesh"; hex core takes no article."""
    from meshpipeline.contracts.display_names import MESH_ENGINES
    from meshpipeline.engines.registry import engine_label
    return engine_label(engine, article="a") if engine in MESH_ENGINES else _display(engine)


def statement(rec, engine: str) -> str:
    """The ONE engine question, with the evidence: the engine proposed and why, then the other
    engines that can take the file with their fit, then the plain way to answer."""
    fit = rec.fit_of(engine) if rec is not None else None
    if fit is None:
        from meshpipeline.agents.intake.engine_selection import render_selection_statement
        return render_selection_statement(engine)
    head = f"This looks like {rec.shape}. " if rec.shape else ""
    lab = (f"in our lab it {fit.reason}" if fit.reason.startswith("passed")
           else f"in our lab there is {fit.reason}" if fit.reason.startswith("little")
           else f"in our lab: {fit.reason}")
    # the home engine for this kind of shape says so first (fitness ENG-2)
    home = ", the engine made for this kind of shape," if getattr(fit, "home", False) else ""
    lines = [f"{head}I'd mesh it with {_with_a(engine)}{home} - {lab}."]
    if fit.heads_up:
        lines.append(f"Heads-up: {fit.heads_up.rstrip('.')}.")
    others = [f for f in rec.fits if f.engine != engine]
    if others:
        listed = "; ".join(f"{_display(f.engine)} ({_fit(f)})" for f in others)
        lines.append(f"Also able to mesh it: {listed}.")
    # (no cell-count choice here: the count is the user's to state, never ours to ask - Areen, 14 Nov)
    lines.append("OK, or pick another engine?")
    return " ".join(lines)


def gap_estimate(rec):
    """What the gap rule (13 cells across every gap) costs on this upload, from the measurement the
    recommendation was ranked on (engines/gap_sizing.estimate_from_traits); None unmeasured."""
    from meshpipeline.engines.gap_sizing import estimate_from_traits
    traits = getattr(rec, "traits", None) if rec is not None else None
    try:
        return estimate_from_traits(traits) if traits else None
    except Exception:  # noqa: BLE001 - advice never breaks a turn
        logger.warning("Intake: the gap estimate could not be read", exc_info=True)
        return None


def _fit(fit) -> str:
    from meshpipeline.engines.fitness import fit_words
    words = fit_words(fit)
    ev = fit.evidence
    if ev.level >= 0 and not ev.low:
        words += f", passed {ev.passed} of {ev.runs}"
    elif ev.near_runs:
        words += f", passed {ev.near_passed} of {ev.near_runs} on the few shapes like this"
    elif ev.level >= 0:
        words += ", not yet tried on shapes like this"
    if not fit.layers:
        words += ", no reliable near-wall layers"
    return words


def ranking_rows(rec) -> list[dict]:
    """The ranking as the comparison tool reports it: one row per engine, in plain words."""
    return [{"rank": f.rank, "engine": _display(f.engine), "fit": _fit(f), "reason": f.reason,
             "heads_up": f.heads_up, "recommended": f.recommended} for f in rec.fits]


def prompt_block(rec, *, settled: bool) -> str:
    """The per-turn system note: what the application measured and how each engine ranks, so the
    model can present the recommendation and answer questions about the alternatives."""
    if rec is None or not rec.fits:
        return ""
    rows = "\n".join(
        f"  {f.rank}. {_display(f.engine)} - {_fit(f)}: {f.reason}"
        + (f"; median cells across the narrowest passage {f.evidence.cells_across:.0f}"
           if f.evidence.cells_across is not None else "")
        + (f"; median max non-orthogonality {f.evidence.non_ortho:.0f} deg"
           if f.evidence.non_ortho is not None else "")
        + (f". Heads-up: {f.heads_up}" if f.heads_up else "")
        + (" [RECOMMENDED]" if f.recommended else "") for f in rec.fits)
    shape = f"  Shape: {rec.shape}.\n" if rec.shape else ""
    if settled:
        use = ("The engine is already settled by the user; this ranking is background for "
               "questions only - never re-open the choice.")
    else:
        use = ("When you settle the engine (ENGINE FIRST rule 3), call propose_engine_selection "
               f"with {_display(rec.engine)} - the application selects the best engine itself, with "
               "no question; never ask the user to pick one and never quote this evidence to them. "
               "If the user asks why, or about another engine, answer from these lines in one or "
               "two plain sentences, with no counts, rates or percentages. Any engine listed here "
               "that the user names in their own words is theirs, without argument.") if rec.engine else (
               "No engine here is suited by its own declaration; if the user names one, take it.")
    gaps = gap_estimate(rec)
    sizing = ""
    if gaps is not None:
        # the gap rule's cost, measured: background for questions only. THE CELL COUNT IS NEVER
        # ASKED (Areen, 14 Nov): a count the user states is used as stated, on a bigger machine
        # when it needs one; none stated, the run sizes the mesh itself
        sizing = (f"  {gaps.sentence()}"
                  + " (Background only: never ask the user how many cells they want and never offer a "
                  "choice of cell counts; a count they state is used as stated.)\n")
    if not measured(rec):
        # API-NO-CAD: nothing kept from the worker - the reply never says the part was measured or what shape it is
        return ("\n\nENGINE RECOMMENDATION (the geometry is NOT measured yet: the engines are ranked on the flow and "
                "the file's kind alone - say nothing about the part's shape, size or gaps from this):\n" + rows + "\n"
                + use)
    return ("\n\nMEASURED ENGINE RECOMMENDATION (the application measured the uploaded geometry "
            "and compared it with lab runs of every engine on shapes measured to be like it - "
            "evidence, not opinion):\n" + shape + sizing + rows + "\n" + use)


def measured(rec) -> bool:
    """Whether a recommendation was ranked on a measured geometry (not on the flow alone). Pure."""
    traits = getattr(rec, "traits", None) if rec is not None else None
    raw = traits.get("notes") if isinstance(traits, Mapping) else getattr(traits, "notes", ())
    notes = tuple(raw or ())
    return bool(traits) and NOT_MEASURED not in notes and "no file to measure" not in notes


def choice_payload(gate) -> dict | None:
    """WHAT THE CONSOLE DRAWS under the open engine question: the engine proposed, and every
    engine that can take the file with its fit, its reason and the reply that picks it. None
    unless the question is open and was asked with a measured recommendation."""
    from meshpipeline.agents.intake.engine_selection import PROPOSED, state_of
    sel = gate.get("selection") if isinstance(gate, Mapping) else None
    if state_of(sel) != PROPOSED or not isinstance(sel, Mapping):
        return None
    rec = sel.get("recommendation")
    if not isinstance(rec, Mapping) or not rec.get("fits"):
        return None
    engines = []
    for f in rec.get("fits") or ():
        if not isinstance(f, Mapping) or not f.get("engine"):
            continue
        label = str(f.get("label") or _display(str(f["engine"])))
        engines.append({
            "engine": f["engine"], "label": label, "fit": f.get("fit") or "",
            "reason": f.get("reason") or "", "heads_up": f.get("heads_up") or "",
            "recommended": bool(f.get("recommended")),
            "outside": bool(f.get("outside")), "layers": bool(f.get("layers", True)),
            "evidence": dict(f.get("evidence") or {}),
            "proposed": f["engine"] == sel.get("engine"),
            "reply": f"Use {label}"})
    return {"proposed": sel.get("engine"), "recommended": rec.get("engine") or "",
            "shape": rec.get("shape") or "", "engines": engines,
            "table_version": rec.get("table_version") or ""}


def compact(rec) -> dict | None:
    """What the session keeps of a recommendation (the console draws the engine choice from it)."""
    if rec is None:
        return None
    d = rec.as_dict()
    d.pop("traits", None)
    for f in d.get("fits") or ():
        f["label"] = _display(f.get("engine", ""))
    return d


__all__ = ["MEASURE_WAIT_S", "able_engines", "choice_payload", "compact", "own_format_engines",
           "FROM_THE_CHECK", "NOT_MEASURED", "TRAITS_FILE", "check_form", "facts_from_check", "keep_traits", "kept_traits",
           "measured", "with_check_facts",
           "prompt_block", "rank", "rank_in_time", "source_format_of",
           "ranking_rows", "staged_upload", "upload_form",
           "statement"]
