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

The measurement runs off the event loop and is waited for a bounded time: a large CAD file may
take longer on its first turn, and then the turn goes on without it (the measurement finishes in
the background and is ready, cached, for the next turn).
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

#: How long a turn waits for the geometry to be measured before going on without it.
#:
#: FORTY-FIVE, BECAUSE FIFTEEN NAMED AN ENGINE NOBODY HAD MEASURED. On job b8f09ae9 the api log
#: reads
#:
#:     12:45:31  Intake: the geometry is still being measured - no engine recommendation this turn
#:     12:45:37  propose_engine_selection(engine="snappyHexMesh multi-region")
#:     12:45:52  time limit changed a decision: {'where': 'intake.recommendation', 'budget_s': 15.0}
#:
#: and the message that reached the customer was `engine_selection.render_selection_statement` -
#: the template used when there is NO measured recommendation - carrying the model's own guess, on
#: a brazed cold plate whose coolant is sealed inside the metal.
#:
#: NOTHING WAS WRONG WITH THE RANKING. That job's own final_result.engine_ladder records
#: order_recommended "cfmesh_conjugate", order_source "measured", and when a recommendation is in
#: hand the executor replaces the model's pick with it and says so. The answer existed 25 s after
#: the proposal was made.
#:
#: MEASURED, ColdPlateAssembly_CLEAN.step, 15,883,539 bytes, 2026-11-26: 41.3 s and 42.7 s on two
#: runs through `shape_traits.measure_file`. The same file is recorded at 44 s end to end in
#: `measure_file_bounded`'s own docstring, from 2026-10-30. Fifteen was never going to reach it,
#: and it is the first customer assembly this product was built for.
#:
#: IT STAYS UNDER THE CHILD'S OWN BUDGET, which is the invariant that matters and the one four
#: places in this repo disagreed about. `shape_traits.MEASURE_CHILD_BUDGET_S` is 120 s and the
#: child keeps measuring after this side gives up, so a turn that runs out of patience still
#: leaves a cached answer for the next one - which is what the module docstring above describes
#: and what makes a bounded wait safe at all. A wait LONGER than 120 s would make this side the
#: one that waits for a dead child, and a two-minute chat turn besides.
#:
#: 75 s, NOT 45. The three figures this constant was set against are 41.3 s, 42.7 s and
#: "44 s end to end" - that last one is `measure_file_bounded`'s own docstring, on the same
#: file, and it is the number THIS side waits for because it includes the child's start-up.
#: A 45.0 s budget against a 44 s measurement is a ONE SECOND margin on the step that decides
#: the engine, and when it misses, nothing measured constrains the model's pick: every turf
#: row in the registry goes unconsulted, `snappy_multiregion`'s own `coolant_inside is True
#: -> outside` row included, because `home_turf` will not declare an engine outside on a fact
#: nobody measured. The cost of waiting is a slower first turn; the cost of missing is the
#: wrong engine on the only customer assembly this product has. 75 s keeps a 1.7x margin over
#: the 44 s and still leaves 45 s of the child's 120 s budget, so the invariant above holds.
MEASURE_WAIT_S = 75.0


def staged_upload(session_id: str, source_ref=None) -> str:
    """The session's upload as a local file to measure, or ''.

    application/geometry_materializer.session_upload_path: the file staged beside the session,
    else the session's stored source fetched back and verified. The upload route deletes its
    staging file once the bytes are stored, so without the fetch a real upload left nothing here
    to read and the measured recommendation never ran."""
    try:
        from meshpipeline.application.geometry_materializer import session_upload_path

        return session_upload_path(str(session_id or ""), source_ref)
    except Exception:  # noqa: BLE001 - no file simply leaves the name to answer
        return ""


def upload_form(staged: str, source_ref) -> str:
    """WHAT KIND OF FILE the user uploaded - a CAD solid or a surface mesh - asked of the one
    reading (engines/capability.geometry_form): the staged file itself first, so a STEP that is
    really a faceted mesh reads as the surface it is, then the approved source's own name. ''
    claims nothing."""
    from meshpipeline.engines.capability import geometry_form
    for candidate in (staged, getattr(source_ref, "suffix_hint", ""),
                      getattr(source_ref, "original_filename", "")):
        form = geometry_form(candidate)
        if form:
            return form
    return ""


def able_engines(engines: Iterable[str], purpose: str, input_kind: str, form: str,
                 source_format: str = "") -> list[str]:
    """The engines that can take this file for this confirmed case (the capability filter, read
    through the intake's own admission preview).

    THE UPLOAD'S OWN FORMAT IS PART OF "CAN TAKE IT", and it was the one fact this filter never
    passed. An engine that reads the model the FILE describes rather than a conversion of it
    declares so (EngineSpec.reads_source_formats), and base._admit_measured refuses any other
    format with source_format_unsupported - but only when the facts NAME the format, and this
    filter named nothing. So the snap grid, which reads ECXML electronics models and nothing else,
    came back able to mesh a STEP cold plate.

    THAT IS WHAT MADE THE RECOMMENDATION TURN ON ONE UNMEASURED FACT. Measured on the live ranker,
    2026-11-12, same six-solid cold plate, same case:

        coolant_inside=True   1. cfmesh_conjugate [RECOMMENDED]  2. snapgrid  3. snappy_multiregion
        coolant_inside=None   1. snapgrid [RECOMMENDED]  2. cfmesh_conjugate  3. snappy_multiregion

    The snap grid declares no home-turf rows at all, so home_turf.verdict calls it "home" with
    nothing unmeasured, while the conjugate mesher's rows all go silent without the fact and its
    turf comes out blank; the sort key then falls through to ladder_rank, where 60 beats 65. With
    the format named here the snap grid is refused by its own declaration before any of that, and
    the two readings agree: cfmesh_conjugate either way. Nothing else moves - the snap grid is the
    only engine in the catalogue that declares reads_source_formats, and the guard only fires on a
    format it does not read.
    """
    from meshpipeline.agents.intake.validation import preview_admission
    facts = {"source_format": source_format} if source_format else None
    return [e for e in engines
            if preview_admission(e, purpose, input_kind, dimensionality="3D",
                                 geometry_form=form or None,
                                 geometry_facts=facts).get("verdict") != "impossible"]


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


def upload_format(staged: str, source_ref) -> str:
    """THE UPLOAD'S FORMAT KEY, asked of the same three readings `upload_form` asks for the kind
    of file: the staged file itself first, then the approved source's suffix hint, then its
    original name. '' claims nothing.

    THE STAGED PATH ALONE IS NOT ENOUGH, and it was the only one `rank` read. When the session
    upload was fetched back rather than staged, geometry_materializer.session_upload_path names
    the copy `intake_copy` plus safe_suffix(ref.suffix_hint): an empty or unsafe hint leaves a
    path with no suffix at all, `source_format_of` returns '', and the format filter in
    `able_engines` then refuses nothing - the determinism fix in `able_engines` stops firing with
    no signal of any kind. Measured 2026-11-12: source_format_of("/jobs/s/intake_copy") == '',
    and the same source ref's original name reads "step". agents/intake/executor.py already reads
    all three for this same fact, and `upload_form` reads them for the one beside it.
    """
    return source_format_of(staged, getattr(source_ref, "suffix_hint", ""),
                            getattr(source_ref, "original_filename", ""))


def own_format_engines(engines: Iterable[str], source_format: str) -> list[str]:
    """Of `engines`, those that read the upload's own format themselves (fitness.reads_own_format),
    in the order given."""
    from meshpipeline.engines.fitness import reads_own_format
    return [e for e in engines if reads_own_format(e, source_format)]


def rank(*, path: str, purpose: str, input_kind: str, form: str, engines: Sequence[str],
         patches: Sequence[Mapping] = (), said: str = "", region_count: int | None = None,
         source_format: str = "", coolant_inside: bool | None = None, source_ref=None,
         in_child: bool = False):
    """The recommendation for this upload and case, or None when nothing can be ranked (no flow,
    no engine that takes the file). An unmeasurable file is still ranked, on its flow alone, and
    its reasons say how little that is. An engine that reads the upload's own format itself ranks
    first (fitness.recommend); the format is the staged file's, unless the caller states it."""
    from meshpipeline.cad.shape_traits import ShapeTraits, measure_file, measure_file_bounded
    from meshpipeline.engines.capability import flow_of
    from meshpipeline.engines.fitness import brief_facts, recommend

    flow = flow_of(purpose)
    if not flow:
        return None
    # ONE READING OF THE FORMAT for both halves: the filter that drops an engine which cannot read
    # the file, and the sort key that puts one which reads it itself first. They disagreed before,
    # because only the second was ever told (see able_engines).
    fmt = source_format or upload_format(path, source_ref)
    able = able_engines(engines, purpose, input_kind, form, source_format=fmt)
    if not able:
        return None
    # IN A CHILD WHEN THE CALLER IS THE API, because reading CAD holds the GIL and a worker that
    # cannot answer uvicorn's ping within 5 s is SIGKILLed; shape_traits.measure_file_bounded
    # carries the measurement. Measured on the first customer assembly: the worker was killed
    # 11-15 s into the turn after Proceed, three runs out of three, and the same request against
    # one worker answered 200 in 44 s. In the geometry worker, where nothing is pinging, the
    # measurement stays in process and keeps its cache.
    if not path:
        traits = ShapeTraits(flow=flow, input_kind=input_kind, notes=("no file to measure",))
    elif in_child:
        traits = measure_file_bounded(path, flow=flow, input_kind=input_kind,
                                      patches=list(patches))
        if traits is None:
            return None
    else:
        traits = measure_file(path, flow=flow, input_kind=input_kind, patches=list(patches))
    if not traits.form and form:
        traits = ShapeTraits.from_dict({**traits.as_dict(), "form": form})
    brief = brief_facts(request_txt=said, patches=list(patches), region_count=region_count,
                        coolant_inside=coolant_inside)
    return recommend(traits, able, brief=brief, source_format=fmt)


async def rank_in_time(*, timeout_s: float = MEASURE_WAIT_S, **kw):
    """`rank` off the event loop, waited for at most `timeout_s`; None when it is not ready (the
    measurement keeps going and is cached for the next turn) or fails."""
    try:
        # in_child: this is the path that runs inside the API, where holding the GIL gets the
        # worker killed (shape_traits.measure_file_bounded carries the whole account).
        return await asyncio.wait_for(asyncio.to_thread(rank, in_child=True, **kw),
                                      timeout=timeout_s)
    except TimeoutError:
        # WITH THE BUDGET IN IT, because this line could not tell a turn that gave up early
        # from a file that genuinely cannot be measured in the time a turn has - and those
        # need opposite fixes. It is a WARNING because of what follows it: with no measured
        # recommendation, nothing constrains the engine the model names, and on job b8f09ae9
        # what it named was wrong.
        logger.warning("Intake: the geometry is still being measured after %.0fs - no engine "
                       "recommendation this turn, so nothing measured constrains the engine "
                       "the model names", float(timeout_s))
        from meshpipeline.engines.determinism import note_time_limit
        note_time_limit("intake.recommendation", "no measured engine recommendation this turn: "
                        "the measurement was not ready", budget_s=float(timeout_s))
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
    lines = [f"{head}I'd mesh it with {_display(engine)}{home} - {lab}."]
    if fit.heads_up:
        lines.append(f"Heads-up: {fit.heads_up.rstrip('.')}.")
    others = [f for f in rec.fits if f.engine != engine]
    if others:
        listed = "; ".join(f"{_display(f.engine)} ({_fit(f)})" for f in others)
        lines.append(f"Also able to mesh it: {listed}.")
    gaps = gap_estimate(rec)
    if gaps is not None and gaps.over_limit:
        # THE CELL BUDGET, UP FRONT: the gap rule does not fit one job, so the user chooses now,
        # not after an hour of meshing (engines/gap_sizing)
        lines.append(gaps.sentence())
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


def _gap_choice_takers(rec) -> tuple[str, ...]:
    """The engines on the ranking whose declaration takes the narrow_gaps choice (by label): only
    those may be sent it - another engine refuses an unknown parameter at intake."""
    from meshpipeline.engines.fitness import _spec
    from meshpipeline.engines.gap_sizing import NARROW_GAPS_PARAM
    out = []
    for f in rec.fits:
        params = getattr(_spec(f.engine), "intake_params", ()) or ()
        if any(getattr(p, "key", "") == NARROW_GAPS_PARAM for p in params):
            out.append(_display(f.engine))
    return tuple(dict.fromkeys(out))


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
               f"with {_display(rec.engine)} - the application words the question with this "
               "evidence and lists the alternatives. If the user asks why, or about another "
               "engine, answer from these lines in plain words. The user picks: any engine "
               "listed here that they name is theirs, without argument.") if rec.engine else (
               "No engine here is suited by its own declaration; if the user names one, take it.")
    gaps = gap_estimate(rec)
    sizing = ""
    if gaps is not None:
        # the gap rule's cost, measured: said to the user only when it is over the limit (the
        # engine question carries it); background for questions otherwise
        sizing = (f"  {gaps.sentence()}"
                  + (f" {gaps.guidance(_gap_choice_takers(rec))}" if gaps.over_limit else
                     " (Background only - the run sizes the narrow spots itself; do not raise "
                     "it unasked.)") + "\n")
    return ("\n\nMEASURED ENGINE RECOMMENDATION (the application measured the uploaded geometry "
            "and compared it with lab runs of every engine on shapes measured to be like it - "
            "evidence, not opinion):\n" + shape + sizing + rows + "\n" + use)


def choice_payload(gate) -> dict | None:
    """WHAT THE CONSOLE DRAWS under the open engine question: the engine proposed, and every
    engine that can take the file with its fit, its reason and the reply that picks it. None
    unless the question is open and was asked with a measured recommendation."""
    # READ THE STORED STATE, NOT THE CLOCK, because the console draws the buttons for a question
    # that is still on the screen. `state_of` reports an expired proposal as NO_SELECTION, so on
    # the run this was measured on (job f55ef23e) the engine question was still the last thing the
    # customer could see while the API served `engine_choice: null` and `choices: []` beside it:
    # the question, with nothing left to click. The model does not withdraw a question when it
    # times out - it is open until it is answered or asked again, and that is what PROPOSED means
    # here. `engine_selection._answerable` decides whether a click is honoured, and it honours the
    # direct reply to an expired proposal, so a button drawn here is a button that works.
    from meshpipeline.agents.intake.engine_selection import NO_SELECTION, PROPOSED
    sel = gate.get("selection") if isinstance(gate, Mapping) else None
    if not isinstance(sel, Mapping):
        return None
    if str(sel.get("state") or NO_SELECTION) != PROPOSED:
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
           "prompt_block", "rank", "rank_in_time", "source_format_of", "upload_format",
           "ranking_rows", "staged_upload", "upload_form",
           "statement"]
