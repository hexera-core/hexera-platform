# Responsibility: Simplify the run's geometry by itself when inspection found removable features
#                 and a local simulation check says the answer barely moves, and hand the mesher the
#                 simplified file - or leave the run on the geometry it had.
# Owns: the decision to attempt, the attempt, and what it records about either.
# Boundaries: it simplifies and promotes. It decides no job's status, delivers no artifact, and -
#             like every node before the admission gate - refuses nothing: a simplification that
#             cannot happen leaves the run exactly as it was, for the gate to judge. The twin of
#             pipeline/repair_attempt.py.
# Collaborates with: cad/simplify/simplify.py (the bounded, verified defeaturing),
#                    pipeline/simplify_promote.py (the staging proof and the lineage).
from __future__ import annotations

import json as _json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import meshpipeline.settings.cad_simplify as scfg
from meshpipeline.pipeline.detached import on_daemon

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from meshpipeline.contracts.pipeline_state import PipelineState

# WHAT KEEPS IT HONEST is what keeps the repair attempt honest: every step can refuse, and the
# refusal is always the same shape - carry on with the geometry the run already had:
#
#   the choice     only inspection's removable candidates, never a slot end, never a feature in the
#                  load case's end bands (cad/simplify/simplify.eligible).
#   T0             the defeatured part must be a valid closed solid that moved little material.
#   T2             each removed feature is judged by a local solve driven by one global solve of
#                  the simplified part, and kept only inside the error budget (cad/simplify/verify).
#   promotion      refuses geometry that does not stage for the chosen engine, that is byte-
#                  identical, or that claims a different unit (pipeline/simplify_promote.py).
#
# So the worst case is the behaviour of not having tried, and the upload stays immutable throughout.

#: Formats the simplification rewrites: it reads and writes STEP, as the bounded repair does.
_SIMPLIFIABLE_SUFFIXES = {".step", ".stp"}

#: the least of the clock a staging proof is started with: below it each of its three rungs gets under a second
#: (stages_for: 0.9 of it over the rungs), which stages nothing - the attempt is not proved at once, and no thread is
#: left staging a deleted file beside the builder's own meshing
PROOF_MIN_S = 3.0


def _estimate(value) -> float | None:
    """The check's estimated change as a number, or None when it recorded none: never a 0.0 nobody measured, nor a NaN
    or an infinity (a degenerate energy) - the reviewer's note and the card would say "nan%"."""
    import math
    try:
        got = None if value is None else float(value)
    except (TypeError, ValueError):
        return None
    return got if got is not None and math.isfinite(got) else None


def meshed_as_shell(state) -> bool:
    """Whether this run meshes its part as a shell or a shell-and-solid mix (state `fea_mesh_as`, settled at run start -
    a shell asked for in a note after Proceed included): simplification rewrites and checks a closed solid, so it stands
    aside for both."""
    return str(state.get("fea_mesh_as") or "").strip().lower() in ("shell", "mixed")


def _declined(reason: str, *, outcome: str, status: str = "", detail: dict | None = None) -> dict:
    """Nothing was changed, and the run says why. Never an error: the gate judges the geometry.

    `outcome` is the same why as a closed word (off, not_requested, no_report, inspection_inconclusive,
    no_candidates, shell, no_geometry, format, timeout, unavailable, refused, failed, not_promoted, not_proved). `status` is "inconclusive"
    when OUR side gave no answer (a clock, a missing tool, an error) and "refused" when the check
    answered no - neither says anything about the part beyond that."""
    record = {"attempted": False, "reason": reason, "outcome": outcome}
    if status:
        record["status"] = status
    if detail:
        record["detail"] = detail
    return {"simplify_attempt": record}


def _derived_source(original, simplified_path: Path, *, name: str = ""):
    """A geometry handle for bytes WE produced, derived from the geometry the run had.

    As repair_attempt._derived_source: no `geometry_sources` row, a digest computed from the file,
    an id deterministic in the content - `<source_id>:simplified:<sha16>`. A repaired part's
    source id is already `<upload>:repaired:<sha16>`, so the chain is readable from the id alone."""
    from meshpipeline.contracts.geometry_source import (
        GeometrySourceRef,
        MaterializedGeometry,
        sha256_of,
    )
    from meshpipeline.pipeline.simplify_promote import derived_interpretation

    digest, size = sha256_of(simplified_path)
    source_id = f"{original.ref.source_id}:simplified:{digest[:16]}"
    return MaterializedGeometry(
        ref=GeometrySourceRef(
            source_id=source_id,
            owner_id=original.ref.owner_id,
            # Nothing reads this to materialise - a resumed run re-derives the simplification from
            # the geometry it had - and no delivery of the simplified file exists yet.
            object_key=f"jobs/{original.ref.source_id}/simplified{simplified_path.suffix.lower()}",
            sha256=digest, size_bytes=size,
            original_filename=name or simplified_path.name,
            suffix_hint=simplified_path.suffix.lower()),
        interpretation=derived_interpretation(original, source_id=source_id),
        local_path=simplified_path)


def _simplify_into(out: Path, abandoned, simplify, source: Path, **kw):
    """`simplify(source, out, **kw)` on the attempt's thread - which deletes its own file when it ends after the
    attempt stopped waiting for it (`abandoned`): the kernel cannot be interrupted, so the thread outlives a timed-out
    attempt, and the file it then writes would otherwise stay in the job's workspace (an unlink while it still writes
    only orphans what it writes: deleted again here)."""
    try:
        return simplify(source, out, **kw)
    finally:
        if abandoned.is_set():
            out.unlink(missing_ok=True)


def _log(job_id: str, payload: dict) -> None:
    try:
        logger.info("node_simplify_attempt: record %s - job_id=%s %s", payload.get("outcome"), job_id,
                    _json.dumps(summary(payload), default=str)[:6000])
    except Exception:  # noqa: BLE001 - a log line is never load-bearing for a run
        pass
    try:
        from meshpipeline.capture.logger import TrainingLogger
        TrainingLogger(job_id).log("simplify_attempt", op_id="simplify:attempt", payload=payload)
    except Exception:  # noqa: BLE001 - the corpus is never load-bearing for a run
        pass


def summary(payload: Mapping) -> dict:
    """WHY AN ATTEMPT KEPT WHAT IT KEPT, in the worker's log: where its time went, what ran out of it, each feature's
    outcome counted, and an assembly's verdict solid by solid. The full record goes to the capture store; this is what
    an operator reads without it (pedal_driven_pump, 13 Dec: live kept 2 where the bench kept 11, and the log said
    only how many)."""
    from collections import Counter
    measured = dict(payload.get("measurements") or {})
    ops = [dict(op) for op in payload.get("operations") or []]
    verification = dict(measured.get("verification") or {})
    solids = [{"solid": s.get("solid"), "features": len(s.get("features") or []),
               "accepted": len(s.get("accepted") or []), "abstained": str(s.get("abstained") or "")[:60],
               **({"copy_of": (s.get("driver") or {}).get("copy_of")} if (s.get("driver") or {}).get("copy_of")
                  is not None else {})}
              for s in (verification.get("driver") or {}).get("solids") or []]
    out = {"outcome": payload.get("outcome"), "why": str(payload.get("refused_because") or "")[:200],
           "seconds": measured.get("seconds"),
           "tried": dict(Counter(f"{op.get('status')}: {str(op.get('reason') or '')[:60]}" for op in ops
                                 if op.get("status") != "skipped")),
           "skipped": dict(Counter(str(op.get("reason")) for op in ops
                                   if op.get("status") == "skipped").most_common(8))}
    for k in ("check_out_of_time", "check_stopped", "remove_out_of_time", "refusal", "rebuild_failed"):
        if measured.get(k):
            out[k] = measured[k]
    if solids:
        out["solids"] = solids
    return out


def _log_unproved(job_id: str, report, measured: dict, why: str) -> None:
    """A DECLINE IS STILL A TRAINING ROW: a package checked in full whose staging proof our clock cut short keeps every
    feature's estimate and verdict (`not_proved`, beside the refused and not-promoted rows)."""
    _log(job_id, {"outcome": "not_proved", "refused_because": why,
                  "operations": [dict(op) for op in report.operations], "measurements": dict(measured)})


#: the stage the attempt's lines are published under (the console's run_rows STAGE_ROW: the engine's row)
STAGE = "simplify"


async def _progress(job_id: str, line: str, *, op: str) -> None:
    """One line on the run's progress (as the repair says its own, repair_words.asay). Never load-bearing. `op` names
    the line: a keyed note is published once per job, generation and op (adapters/event_stream), so the start and the
    end need names of their own or the second is taken for a replay of the first. The stage is one the stream knows
    (events.STAGES) - an unknown one is refused, and the line lost without a word."""
    from meshpipeline.contracts.event_stream import StaleExecutionPublish
    try:
        from meshpipeline.application.execution_publisher import execution_publisher
        await execution_publisher(job_id, agent=STAGE).anote(line, "info", op_id=f"simplify:{op}")
    except StaleExecutionPublish:
        raise                       # a lost claim is not a stream hiccup: a superseded generation must stop here
    except Exception as exc:  # noqa: BLE001 - the user stream is never load-bearing
        logger.info("node_simplify_attempt: a progress line was not published (%s) - job_id=%s",
                    type(exc).__name__, job_id)


def _ended_line(out: dict, state=None) -> str:
    """The run's last line on the simplification: what it came to, the result's section saying the rest - on a run
    whose repair was promoted, the part meshed unsimplified is the repaired one (as the card says, _as_meshed)."""
    rec = out.get("simplify_attempt") or {}
    # said before any mesh exists (the run may yet fail or stop for a review): what the run goes on with, never that a
    # part "is meshed"
    if rec.get("outcome") == "simplified":
        n = len(rec.get("features_kept") or [])
        return (f"Simplified: {n} small feature{'s' if n != 1 else ''} removed; the run goes on with the simplified "
                "part.")
    from meshpipeline.pipeline.simplify_promote import repair_in_use
    part = "the repaired part" if repair_in_use(state or {}) else "the part as uploaded"
    return f"Not simplified: the run goes on with {part} (the result's Simplification section says why)."


async def node_simplify_attempt(state: PipelineState) -> dict:
    """Simplify the geometry if the evidence supports it, and hand on whichever file should be meshed - and SAY SO
    on the run's progress: a line when the removal and its check start (they can take minutes, with nothing else
    said), and one with what it came to (as the repair does, repair_attempt)."""
    from meshpipeline.contracts.event_stream import StaleExecutionPublish
    from meshpipeline.contracts.execution_guard import StaleWorkerFenced

    started: list = []
    made: list = []                 # the simplified file this attempt writes: deleted when the attempt breaks
    planned: dict = {}              # the planner's record (agents/simplify_plan), when it was asked
    reviewed: dict = {}             # the reviewer's record (agents/simplify_review), when it was asked
    try:
        out = await _attempt(state, started=started, made=made, planned=planned, reviewed=reviewed)
    except (StaleExecutionPublish, StaleWorkerFenced):
        raise                       # a newer generation owns the run: this worker stops, it does not decline
    except Exception as exc:  # noqa: BLE001 - a simplification that breaks is never the run's end (a malformed record)
        for path in made:
            path.unlink(missing_ok=True)    # nothing reads a file of an attempt that broke: never left in the workspace
        logger.warning("node_simplify_attempt: the simplification failed before it ran (%s) - continuing on the "
                       "geometry it had - job_id=%s", type(exc).__name__, state.get("job_id", "unknown"))
        out = _declined(f"the simplification failed: {type(exc).__name__}", outcome="failed", status="inconclusive")
    # the ending is said whenever the lane was opened: by the removal, or by the inspection before it (its own line,
    # simplify_inspect) - never a feed that stops on "Looking for small holes..." with no word of how it ended
    if started or (state.get("simplify_requested") is True and state.get("simplify_report")):
        await _progress(str(state.get("job_id", "unknown")), _ended_line(out, state), op="ended")
    if planned and isinstance(out.get("simplify_attempt"), dict):
        # beside whatever the attempt came to: what the planner proposed, so shadow plans can be read against verdicts
        out = {**out, "simplify_attempt": {**out["simplify_attempt"], "planner": planned}}
    if reviewed and isinstance(out.get("simplify_attempt"), dict):
        # ...and what the reviewer said each candidate is, read the same way - in the worker's log too, where a shadow
        # review is read against the labels (docs/simplification/RECOGNISER-REVIEW.md), and in the training corpus
        out = {**out, "simplify_attempt": {**out["simplify_attempt"], "reviewer": reviewed}}
        job_id = str(state.get("job_id", "unknown"))
        try:
            import json as _json
            logger.info("node_simplify_attempt: reviewer %s - job_id=%s %s", reviewed.get("posture"), job_id,
                        _json.dumps(reviewed, default=str)[:8000])
            from meshpipeline.capture.logger import TrainingLogger
            TrainingLogger(job_id).log("simplify_review", op_id="simplify:review", payload=dict(reviewed))
        except Exception:  # noqa: BLE001 - a record the run never needs
            pass
    return out


def _words(state) -> str:
    """The customer's own notes, word for word (contracts/user_notes.words_block, consumer `simplify_planner`) - never
    the run's request text, which carries the application's own declaration."""
    from meshpipeline.contracts import user_notes as un
    return un.words_block(state.get("user_notes") or [], consumer="simplify_planner")


async def _plan(state, candidates: list, *, job_id: str, planned: dict) -> dict | None:
    """THE PLANNER'S ORDER (agents/simplify_plan), asked before the attempt's clock starts: None with the posture off
    or no usable plan, its places for the simplifier in `live`; in `shadow` asked and recorded only. Total."""
    posture = str(scfg.CAD_SIMPLIFY_LLM_PLANNER or "off")
    if posture not in ("shadow", "live"):
        return None
    from meshpipeline.agents.simplify_plan.planner import plan, ranks
    facts = {"candidates": len(candidates), "engine": str(state.get("engine") or ""),
             "purpose": str(state.get("purpose") or ""), "marked_faces": bool(state.get("simplify_faces"))}
    result = await plan(candidates, facts=facts, words=_words(state), job_id=job_id)
    planned.update({"posture": posture, "called": result.called, "order": list(result.order),
                    "leave_out": list(result.leave_out), "rationales": dict(result.rationales),
                    "declines": list(result.declines)[:20]})
    if posture != "live" or not (result.order or result.leave_out):
        return None
    return ranks(result)


async def _review(state, source: Path, candidates: list, *, job_id: str, reviewed: dict) -> list[str]:
    """THE VISION REVIEW (agents/simplify_review), before the attempt's clock starts: the candidates the rules found
    removable, drawn on the part (cad/simplify/views, the STEP read in the drawing's own child) and shown to the
    model. Recorded in `shadow` and `live`; in `live` the ids it keeps are returned, to stay in the part. Total: no
    pictures or no answer is no review."""
    import asyncio

    posture = str(scfg.CAD_SIMPLIFY_REVIEWER or "off")
    if posture not in ("shadow", "live"):
        return []
    from meshpipeline.agents.simplify_review.reviewer import review
    from meshpipeline.cad.simplify.views import review_sheets_from_file
    shown = sorted(candidates, key=lambda c: (-float(c.get("est_surface_cells") or 0), str(c.get("id"))))
    shown = shown[:max(1, int(scfg.CAD_SIMPLIFY_MAX_FEATURES))]
    budget = float(scfg.CAD_SIMPLIFY_REVIEWER_RENDER_S)
    try:
        sheets = await asyncio.wait_for(on_daemon(review_sheets_from_file, source, shown, budget_s=budget,
                                                  thread_name="simplify-review-draw"), timeout=budget + 10.0)
    except Exception as exc:  # noqa: BLE001 - no pictures is no review
        sheets = []
        reviewed["why"] = f"no pictures: {type(exc).__name__}"
    if not sheets:
        reviewed.update({"posture": posture, "why": reviewed.get("why") or "no pictures were drawn"})
        return []
    facts = {"candidates": len(candidates), "engine": str(state.get("engine") or ""),
             "purpose": str(state.get("purpose") or "")}
    from meshpipeline.contracts import user_notes as un
    # THE USER'S OWN NOTES ONLY: never the request text, whose declaration a reviewer took for the user's (13 Dec)
    words = un.words_block(state.get("user_notes") or [], consumer="simplify_reviewer")
    result = await review(sheets, shown, facts=facts, words=words, job_id=job_id)
    reviewed.update({"posture": posture, "sheets": len(sheets), **result.to_record()})
    return result.kept(float(scfg.CAD_SIMPLIFY_REVIEWER_MIN_CONFIDENCE)) if posture == "live" else []


async def _attempt(state: PipelineState, *, started: list, made: list, planned: dict | None = None,
                   reviewed: dict | None = None) -> dict:
    """OFF TOUCHES NOTHING: with CAD_SIMPLIFY_ENABLED off this records the decline and returns before
    any kernel import. simplify_step_file checks the same switch again before its first kernel call.
    """
    import asyncio

    from meshpipeline.pipeline.geometry_state import materialized as _materialized

    job_id = str(state.get("job_id", "unknown"))
    if not scfg.CAD_SIMPLIFY_ENABLED:
        return _declined("CAD simplification is switched off in this deployment", outcome="off")
    # THE RUN'S OWN CHOICE. The deployment switch says simplification is AVAILABLE; the customer
    # turns it on per run ("Simplify for faster solves" on the FEA form). Not asked is the run as it
    # was, so a deployment that turns the switch on changes no run nobody opted into.
    if state.get("simplify_requested") is not True:
        return _declined("simplification was not asked for on this run", outcome="not_requested")
    if meshed_as_shell(state):
        return _declined("the part is meshed as a shell, and simplification rewrites a solid", outcome="shell")
    # the file before the inspection's answer: a file no simplification rewrites says so, never "could not be
    # inspected" or "no inspection" (node_simplify_inspect does not inspect one)
    original = _materialized(state)
    if original is None or not original.path or not Path(original.path).exists():
        return _declined("there is no materialised geometry to simplify", outcome="no_geometry")
    source = Path(original.path)
    if source.suffix.lower() not in _SIMPLIFIABLE_SUFFIXES:
        return _declined(f"simplification does not rewrite {source.suffix.lower()} files",
                         outcome="format")
    report = dict(state.get("simplify_report") or {})
    if not report:
        return _declined("this run carries no simplification inspection to act on", outcome="no_report")
    status = str(state.get("simplify_status", "") or "")
    if status == "inconclusive":
        # inspection fell over or ran out of time: it says nothing about the part, so never "nothing to remove"
        return _declined("the simplification inspection did not reach an answer",
                         outcome="inspection_inconclusive", status="inconclusive")
    if status != "candidates":
        return _declined("inspection found no feature a simplification could remove",
                         outcome="no_candidates")

    candidates = (report.get("report") or {}).get("candidates") or []
    feature_ids = [str(c.get("id")) for c in candidates if isinstance(c, dict) and c.get("removable")]
    if not feature_ids:
        # CANDIDATES, NONE REMOVABLE: said as nothing to remove - never handed on as an empty set, which the simplifier
        # refuses as `no_candidates` in words that blame inside fillets, the load's zones or marked faces
        return _declined("inspection found no feature a simplification could remove", outcome="no_candidates")
    removable = [c for c in candidates if isinstance(c, dict) and c.get("removable")]
    kept_by_review = await _review(state, source, removable, job_id=str(state.get("job_id", "unknown")),
                                   reviewed=reviewed if reviewed is not None else {})
    priority = await _plan(state, removable, job_id=str(state.get("job_id", "unknown")),
                           planned=planned if planned is not None else {})
    engine = str(state.get("engine", "") or "")
    # beside the geometry it replaces, in the job's own workspace, so it survives for the builder - UNDER A NAME OF
    # THIS ATTEMPT'S OWN, written there and promoted from there, never moved onto a name another attempt in the
    # workspace (a redelivery, a retry, an abandoned thread) could write: the bytes a promoted identity hashed stay
    # its bytes. The customer's name for it is `<stem>-simplified<suffix>` (_derived_source; delivery keys it by digest)
    import uuid

    destination = source.with_name(f"{source.stem}-simplified.{uuid.uuid4().hex[:12]}{source.suffix}")
    made.append(destination)

    import threading
    import time

    from meshpipeline.cad.simplify.simplify import (
        SimplifyRefused,
        SimplifyUnavailable,
        simplify_step_file,
    )

    abandoned = threading.Event()
    started.append(True)
    await _progress(job_id, "Simplifying the part: small holes, fillets and chamfers that barely change the result are "
                            "removed, each checked first with a local simulation (up to "
                            f"{max(1, round(scfg.CAD_SIMPLIFY_TIMEOUT_S / 60))} minutes).", op="started")
    t_simplify = time.monotonic()
    # ONE CLOCK for the simplification and its staging proof: CAD_SIMPLIFY_TIMEOUT_S is the most the run waits
    deadline = t_simplify + float(scfg.CAD_SIMPLIFY_TIMEOUT_S)
    try:
        # OFF THE EVENT LOOP AND ON A CLOCK, as the repair is: defeaturing and the verification
        # solves are seconds to minutes with no await points. The thread is abandoned on expiry
        # (the kernel has no interruption point); the solver children carry the same deadline.
        simplified_report = await asyncio.wait_for(
            on_daemon(_simplify_into, destination, abandoned, simplify_step_file, source, thread_name="simplify-attempt",
                              feature_ids=feature_ids,
                              picks=dict(state.get("simplify_faces") or {}) or None,
                              priority=priority,
                              keep=kept_by_review or None,
                              # ONE CLOCK: the simplifier's deadline is measured from this node's start, never from
                              # when its thread got going
                              started_at=t_simplify),
            timeout=scfg.CAD_SIMPLIFY_TIMEOUT_S)
    except asyncio.CancelledError:
        # THE RUN WAS CANCELLED (the job's cancel, a guard above): the thread is told it is abandoned, as on the clock -
        # it deletes its own file when it ends, never left in the workspace - and the cancel goes on up
        abandoned.set()
        destination.unlink(missing_ok=True)
        raise
    except TimeoutError as exc:
        if time.monotonic() < deadline - 1.0:
            # NOT THE CLOCK: a TimeoutError raised INSIDE the simplification (a store's or a helper's own) ended it
            # well before its deadline - a failure of ours, never said as "ran past its time limit"
            destination.unlink(missing_ok=True)
            logger.warning("node_simplify_attempt: the simplification failed (%s inside it, not the clock) - "
                           "continuing on the geometry it had - job_id=%s", type(exc).__name__, job_id)
            return _declined(f"the simplification failed: {type(exc).__name__}", outcome="failed",
                             status="inconclusive")
        # the thread runs on: told it is abandoned, it deletes its own file when it ends; one already ended left it here
        abandoned.set()
        destination.unlink(missing_ok=True)
        logger.warning("node_simplify_attempt: the simplification exceeded %.1fs - continuing on "
                       "the geometry it had - job_id=%s", scfg.CAD_SIMPLIFY_TIMEOUT_S, job_id)
        from meshpipeline.contracts.work_limits import TIME_SIMPLIFY_CLOCK
        from meshpipeline.engines.determinism import note_time_limit
        note_time_limit("cad_simplify", "the simplification ran past its time limit: the geometry "
                        "it had is meshed", rule=TIME_SIMPLIFY_CLOCK,
                        budget_s=float(scfg.CAD_SIMPLIFY_TIMEOUT_S))
        return _declined(f"the simplification exceeded {scfg.CAD_SIMPLIFY_TIMEOUT_S:.0f}s",
                         outcome="timeout", status="inconclusive")
    except SimplifyUnavailable as exc:
        destination.unlink(missing_ok=True)
        # OUR limitation, never a verdict on the file.
        return _declined(f"the simplification could not run here: {exc}", outcome="unavailable",
                         status="inconclusive")
    except SimplifyRefused as exc:
        destination.unlink(missing_ok=True)
        logger.info("node_simplify_attempt: simplification refused (%s) - continuing on the "
                    "geometry it had - job_id=%s", exc, job_id)
        # A DECLINE IS STILL A TRAINING ROW: every feature's estimate and verdict travels in it.
        exc.measurements.setdefault("seconds", {})["simplify"] = round(time.monotonic() - t_simplify, 1)
        _log(job_id, {"outcome": "refused", "refused_because": str(exc),
                      "operations": [dict(op) for op in exc.measurements.get("operations", [])],
                      "measurements": dict(exc.measurements)})
        return _declined(f"the simplification was refused: {exc}", outcome="refused",
                         status="refused", detail={"measurements": exc.measurements})
    except Exception as exc:  # noqa: BLE001 - a simplification that breaks is never the file's fault
        destination.unlink(missing_ok=True)
        logger.warning("node_simplify_attempt: the simplification failed (%s) - continuing on the "
                       "geometry it had - job_id=%s", type(exc).__name__, job_id)
        return _declined(f"the simplification failed: {type(exc).__name__}", outcome="failed",
                         status="inconclusive")

    measured = dict(simplified_report.diagnostics)
    seconds = {**dict(measured.get("seconds") or {}), "simplify": round(time.monotonic() - t_simplify, 1)}
    verification = dict(measured.get("verification") or {})
    kept = tuple(str(c.id) for c in simplified_report.candidates)
    from meshpipeline.pipeline.simplify_promote import PromotionRefused, ProofOutOfTime, promote
    # every decline below deletes the simplified file: nothing reads it unless it is promoted (an abandoned proof that
    # then finds it gone only fails, and its answer is not waited for)
    unstarted = False   # no proof was started: too little of the clock was left (PROOF_MIN_S)
    try:
        # hashed off the event loop: a simplified STEP can be large, and heartbeats and lease renewals run on it
        simplified = await on_daemon(_derived_source, original, destination, thread_name="simplify-hash",
                                     name=f"{source.stem}-simplified{source.suffix}")
        t_promote = time.monotonic()
        # THE PROOF GETS WHAT IS LEFT, and is told so: a staging ladder sized for the whole clock would spend all of
        # it on its first rung and never reach the cheaper ones (repair_promote.stages_for)
        left = max(1.0, deadline - t_promote)
        if deadline - t_promote < PROOF_MIN_S:
            # NO TIME LEFT TO PROVE IT: the removal and the check spent the clock - not proved, as a proof that ran out
            unstarted = True
            raise ProofOutOfTime(f"only {max(0.0, deadline - t_promote):.1f}s was left for the staging proof")
        try:
            update = await asyncio.wait_for(
                on_daemon(promote, state, thread_name="simplify-proof", simplified=simplified, engine=engine,
                                  attempt=int(state.get("retry_count", 0) or 0), features=kept,
                                  estimated_change=_estimate(verification.get("estimated_change")),
                                  budget_s=left),
                timeout=left)
        except asyncio.CancelledError:
            destination.unlink(missing_ok=True)     # cancelled while proved: nothing will read it - the cancel goes on
            raise
        except TimeoutError:
            # A PROOF THAT DID NOT FINISH IS NOT A REFUSAL (repair_attempt says why); the run still
            # stays on the geometry it had, because bytes we never proved may not be promoted.
            from meshpipeline.contracts.work_limits import TIME_SIMPLIFY_CLOCK
            from meshpipeline.engines.determinism import note_time_limit
            # the time it HAD: what was left of the simplification's clock, not the whole of it
            note_time_limit("cad_simplify_promote", "the staging proof ran past its time limit: "
                            "the geometry it had is meshed", rule=TIME_SIMPLIFY_CLOCK, budget_s=float(left))
            _log_unproved(job_id, simplified_report, measured, f"the staging proof ran past the {left:.0f}s left")
            destination.unlink(missing_ok=True)
            return _declined(f"the staging proof did not finish in the {left:.0f}s left of the simplification's "
                             f"{scfg.CAD_SIMPLIFY_TIMEOUT_S:.0f}s, so it was not proved", outcome="not_proved",
                             status="inconclusive")
    except asyncio.CancelledError:
        # CANCELLED ANYWHERE BEFORE PROMOTION (the hash, the proof): nothing will read the file - deleted, the cancel goes on
        destination.unlink(missing_ok=True)
        raise
    except ProofOutOfTime as exc:
        # a rung of the ladder ran past its share of the clock (an earlier one is said with the last reason): not
        # proved, as the wait running out is - never the simplified part refused
        logger.info("node_simplify_attempt: %s - job_id=%s", exc, job_id)
        _log_unproved(job_id, simplified_report, measured, str(exc))
        destination.unlink(missing_ok=True)
        if unstarted:
            # none ran: never "did not finish in the 1s left" of a proof that was not started
            return _declined(f"no staging proof was started: the simplification's "
                             f"{scfg.CAD_SIMPLIFY_TIMEOUT_S:.0f}s had {max(0.0, deadline - t_promote):.1f}s left, "
                             f"so it was not proved", outcome="not_proved", status="inconclusive")
        return _declined(f"the staging proof did not finish in the {left:.0f}s left of the simplification's "
                         f"{scfg.CAD_SIMPLIFY_TIMEOUT_S:.0f}s, so it was not proved", outcome="not_proved",
                         status="inconclusive")
    except PromotionRefused as exc:
        logger.info("node_simplify_attempt: promotion refused (%s) - job_id=%s", exc, job_id)
        _log(job_id, {"outcome": "not_promoted", "refused_because": str(exc),
                      "operations": [dict(op) for op in simplified_report.operations],
                      "measurements": measured})
        destination.unlink(missing_ok=True)
        return _declined(f"the simplified geometry was not promoted: {exc}", outcome="not_promoted",
                         status="refused")
    except Exception as exc:  # noqa: BLE001
        logger.warning("node_simplify_attempt: the simplified file could not be adopted (%s) - "
                       "job_id=%s", type(exc).__name__, job_id)
        destination.unlink(missing_ok=True)
        return _declined(f"the simplified file could not be adopted: {type(exc).__name__}",
                         outcome="not_promoted", status="inconclusive")

    seconds["promote"] = round(time.monotonic() - t_promote, 1)
    operations = [dict(op) for op in simplified_report.operations]
    logger.info("node_simplify_attempt: simplified and promoted for engine=%s - kept=%d - "
                "estimated change=%s - job_id=%s", engine, len(kept),
                verification.get("estimated_change"), job_id)
    _log(job_id, {"outcome": "simplified", "operations": operations, "measurements": measured,
                  "report": simplified_report.to_dict(),
                  # identities only: the lineage's materialised geometries carry this worker's paths
                  "lineage": {k: v for k, v in (update.get("simplify_lineage") or {}).items()
                              if k not in ("replaced_geometry", "simplified_geometry")}})

    # `simplify_status` IS NOT TOUCHED: it is the inspection's verdict on the geometry as it
    # arrived, and `simplify_report` beside it is that inspection (as repair_status is kept).
    return {
        **update,
        "simplify_attempt": {
            "attempted": True,
            "status": "simplified",
            "outcome": "simplified",
            # what was removed and kept, what was removed and put back, and what was never tried
            "operations": operations,
            "features_kept": list(kept),
            # every feature's estimate, the driver solve, the budget and what the package spends
            "verification": verification,
            "t0": dict(measured.get("t0") or {}),
            # the customer's marked supports and loads ("user"), or the standard test load and why
            "load_source": str(measured.get("load_source") or "standard"),
            "load_note": str(measured.get("load_note") or ""),
            "load_note_kind": str(measured.get("load_note_kind") or ""),
            "marks_lost": bool(measured.get("marks_lost")),
            "summary": simplified_report.summary,
            # where the attempt's time went: removal, check, the whole simplification and the staging proof
            "seconds": seconds,
        },
    }
