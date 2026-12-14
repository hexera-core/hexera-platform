# Responsibility: The job API's `simplification` section: whether the run asked for CAD simplification, whether it ran,
#                 what it removed and what the local simulation check estimated - in the customer's words.
# Owns: the shape of that section, built from the run's `simplify_requested` and `simplify_attempt`.
# Boundaries: a pure view of state. It decides nothing and never raises; a record it cannot read gives a smaller section.
#             The twin of pipeline/repair_result.section.
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

#: what each feature kind is called on the page
KIND_WORDS = {"hole": "hole", "blend": "fillet", "chamfer": "chamfer", "slot_end": "slot end"}
#: the kinds a sentence counts by name, in this order ("2 holes, 1 fillet and 3 chamfers"); any other is "other"
COUNTED = ("hole", "fillet", "chamfer")

#: why a run that asked did not simplify, for the outcomes a customer can act on or should know; the rest say only that
#: the part was meshed as uploaded
OUTCOME_WORDS = {
    "off": "Simplification is not available here yet, so the part was meshed as uploaded.",
    # the stored choice could not be read at approval nor at run start (application/pipeline_run): whether the box was
    # ticked is not known, so it is said either way - never a ticked run whose card is silent
    "choice_unread": ("Whether you asked to simplify this part could not be read when the run started, so the part "
                      "was meshed as uploaded."),
    "not_requested": "",
    "no_report": "The part was meshed as uploaded.",
    # inspection fell over, ran out of time, or the file was no solid it could read: nothing is said of the part
    "inspection_inconclusive": ("The part could not be inspected for small holes, fillets or chamfers, so it was meshed "
                                "as uploaded."),
    "no_candidates": ("No small holes, fillets or chamfers were found that could be removed, so the part was meshed as "
                      "uploaded."),
    "no_geometry": "The part was meshed as uploaded.",
    "format": "Only STEP files can be simplified, so the part was meshed as uploaded.",
    # the attempt's whole clock (reading, recognising, the removal and the check - simplify_attempt): never said to be
    # the check's alone, which has its own clock and words (_out_of_time_said)
    "timeout": "Simplification ran past its time limit, so the part was meshed as uploaded.",
    "unavailable": "The simplification check could not run, so the part was meshed as uploaded.",
    # a refusal with nothing measured and no code it can be said by (a measured one says its sizes, _refused_said; a
    # coded one its cause, REFUSAL_WORDS): no stiffness verdict is claimed
    "refused": "The features could not be removed safely, so the part was meshed as uploaded.",
    # any exception the attempt did not expect (simplify_attempt): ours, never said to be the features'
    "failed": "Simplification ran into a problem on our side, so the part was meshed as uploaded.",
    "not_promoted": "The simplified part could not be used, so the part was meshed as uploaded.",
    "not_proved": "The simplified part could not be proved in time, so the part was meshed as uploaded.",
    "as_uploaded": "Not simplified: you chose to mesh your file as uploaded.",
    # the run ended before simplification (it waits for a review, was a standalone repair, or failed first): it was
    # never meshed, so "meshed as uploaded" would be untrue
    "shell": "Not simplified: the part is meshed as a shell, and simplification works on solid parts.",
    "not_reached": "Not simplified: the run stopped before simplification.",
    # "Repair CAD only" chosen after the box was ticked (the chat's choice wins, application/intake_brief): nothing is
    # meshed, so there is nothing to simplify for - the customer's choice, not a stop
    "repair_only": "Not simplified: you chose to repair the CAD only, so nothing was meshed.",
    # a dispute's rebuild meshes the run's own geometry - the upload - and passes no simplification (pipeline/graph.py:
    # the dispute goes reviewer -> classifier -> builder): said, so features back in the mesh are never a surprise
    "rebuilt": "Not simplified: this mesh was rebuilt from your part as uploaded.",
    "rebuilt_after_removal": ("Not simplified: this mesh was rebuilt from your part as uploaded, so the features removed "
                              "from the earlier mesh are back in it."),
}


#: the check gave no answer at all (the part needs a finer solve than it runs), which says nothing about the features
ABSTAINED_WORDS = ("The part is too large for the simplification check to measure within its limits, so it was "
                   "meshed as uploaded.")


#: why a refusal made BEFORE the check measured anything was made (cad/simplify/simplify.py `refusal`): no estimate
#: was made, so none is claimed
REFUSAL_WORDS = {
    "no_candidates": ("None of the small holes or rounded edges found may be removed (each is an inside fillet, sits "
                      "where the check holds or loads the part, is on a face you marked or picked, holds another "
                      "part such as a screw, pin or rod, or is a fastener's seat - a counterbored or countersunk "
                      "hole, a bolt's path through two parts, or the round at such a hole's mouth), so the part was "
                      "meshed as uploaded."),
    "too_large": ABSTAINED_WORDS,
    # the load case's end trim did not finish (cad/simplify/verify.TRIM_TIMEOUT_S) or failed: nothing was measured
    "check_trim": ("The simplification check could not prepare the part for its test load in time, so it was meshed "
                   "as uploaded."),
    # a solid of an assembly the kernel could not measure for the check (cad/simplify/simplify._prepare_solids)
    "check_prepare": ("The simplification check could not measure the part for its test load, so it was meshed as "
                      "uploaded."),
    "inside_corner": ("Removing the features would leave sharp inside corners, which spoil stress results, so the part "
                      "was meshed as uploaded."),
    "removal_failed": "The features could not be removed cleanly, so the part was meshed as uploaded.",
    # an assembly whose every removal would have pushed one solid into another (a hole filled round its pin)
    "overlap": ("Removing the features would push one of the part's solids into another (a hole filled round the "
                "part that sits in it), so the part was meshed as uploaded."),
    # the removal's clock ran out (cad/simplify/simplify.py) and its limit was not recorded: said by section's late branch,
    # which names the limit when it was
    "late": "The features could not be removed within the removal's time limit, so the part was meshed as uploaded.",
    "shape": "Removing the features did not leave a valid solid, so the part was meshed as uploaded.",
    # the part's own volume read as nothing (an inside-out solid): the material moved cannot be bounded - never said to
    # be the simplified part's fault (cad/simplify/simplify.t0_checks)
    "unmeasured": ("The part's volume could not be measured, and without it the material removing the features "
                   "moves cannot be checked, so the part was meshed as uploaded."),
    "volume": ("Removing the features would change the part's volume by more than simplification allows, so the part "
               "was meshed as uploaded."),
    "write": "The simplified part could not be written, so the part was meshed as uploaded.",
    # a face picked in the notes could not be found on the part as checked now (application/pipeline_run
    # ._with_noted_faces): its features could not be kept, so none was removed
    "noted_lost": ("A face you picked in your notes could not be found on the part as checked now, and a face you ask "
                   "to be meshed finely keeps its features, so the part was meshed as uploaded."),
    # ...or the faces picked in the notes could not be read at all when the run started (the store, read again)
    "noted_unread": ("The faces you picked in your notes could not be read when the run started, and a face you ask "
                     "to be meshed finely keeps its features, so the part was meshed as uploaded."),
    # a face marked on the stage or picked in the notes came without what places it - the part's size or the face
    # itself (cad/simplify/simplify.pick_boxes): its features could not be kept, so none was removed
    "marks_unplaced": ("A face you marked or picked could not be placed on the part as checked now, and a face you "
                       "mark keeps its features, so the part was meshed as uploaded."),
}


#: a refused check that measured no feature at all (every solve failed for a reason that is not the clock: the mesher, a
#: solver that died, a cut whose faces were not found): nothing was measured, so nothing is claimed of the features
UNMEASURED_WORDS = ("The simplification check could not measure the features on this part, so it was meshed as "
                    "uploaded.")


#: no solid joins where the check holds the part to where it loads it: the load strains nothing it could measure
JOINED_WORDS = ("The simplification check's test load does not pass through this part (where it is held and where it is "
                "loaded are not joined through material), so it was meshed as uploaded.")


#: the check abstained for a reason that is not the part's size (verify._abstain): read by its opening words
ABSTAINED_BY_WHY = (
    ("the standard test load could not be placed",
     "The simplification check could not place its standard test load on this part, so it was meshed as uploaded. "
     "Marking where the part is held and where it is loaded lets the check use your load instead."),
    ("the driver solve failed: the load does not strain the part", JOINED_WORDS),
    # the same fact read from the mesh before any solve (cad/simplify/verify.NOT_JOINED)
    ("the driver solve failed: the held and moved faces are not joined through material", JOINED_WORDS),
    # every feature found is on a solid the test load does not reach (cad/simplify/verify.UNREACHED)
    ("the test load does not reach it",
     "The simplification check's test load does not reach any of the features found: each is on a solid not joined "
     "to both where the part is held and where it is loaded, so the part was meshed as uploaded."),
    # an assembly's solids could not be told apart after the removal (cad/simplify/verify.SOLIDS_CHANGED)
    ("the removal changed the part's solids",
     "Removing the features changed how the part's separate solids are made up, so the simplification check could not "
     "judge each solid on its own, and the part was meshed as uploaded."),
    ("the driver solve failed",
     "The simplification check's own simulation of the part failed, so it was meshed as uploaded."),
)


def _abstained_said(why: str) -> str:
    """Why the check gave no answer, in the customer's words: its own size limit unless it said otherwise."""
    return next((words for start, words in ABSTAINED_BY_WHY if why.startswith(start)), ABSTAINED_WORDS)


#: a refusal made AFTER the check accepted features (cad/simplify/simplify.py, the rebuild of only those): the check's
#: verdict is not the reason, so it is never reworded as one
AFTER_CHECK_WORDS = {
    "inside_corner": "removing only those would leave a sharp inside corner, which spoils stress results",
    "overlap": "removing only those would push one of the part's solids into another",
    "late": "they could not be removed again within {limit}",
    "removal_failed": "they could not be removed again on their own",
    "volume": "removing only those would change the part's volume by more than simplification allows",
    "shape": "removing only those did not leave a valid solid",
    "write": "the simplified part could not be written",
}


def _after_check_said(c: dict) -> str:
    n = int(c.get("accepted_count") or 0)
    limit = f"the {c['remove_s']:.0f} s removal limit" if c.get("remove_s") else "the removal's time limit"
    why = AFTER_CHECK_WORDS[c["refusal"]].format(limit=limit)
    return (f"The simulation check passed {n} feature{'s' if n != 1 else ''}, but {why}, so the part was meshed as "
            "uploaded.")


def _out_of_time_said(c: dict) -> str:
    """The check's own clock (CAD_SIMPLIFY_CHECK_S) stopped it: it says nothing about the features it did not reach."""
    limit = f"its {c['check_s']:.0f} s limit" if c.get("check_s") else "its time limit"
    return f"The simplification check could not finish within {limit}, so the part was meshed as uploaded."


def _limit(budget: float) -> str:
    """The budget in percent as every sentence says it: to 2 decimals ("0.10%"), and to as many as 4 when it needs them
    - a small budget is never said as "0.00%" beside an estimate above it (the card: simplify_result.js limit())."""
    b = float(budget)
    return f"{b:.2f}%" if abs(b - round(b, 2)) < 1e-9 else f"{round(b, 4):g}%"


def _over(x: float, budget: float) -> str:
    """An estimate over the budget, in percent, to as few decimals (2 to 4) as keep it over: 0.1003% beside a 0.10%
    limit is never said as "0.10%", which reads as a pass refused anyway (_pct keeps 4, so 4 always does)."""
    for d in (2, 3):
        if round(x, d) > budget:
            return f"{x:.{d}f}%"
    return f"{x:.4f}%"


def _pct(x: Any) -> float | None:
    """A change as an unsigned percentage to 4 decimals, or None - for a NaN or an infinity too: no size is claimed."""
    import math
    try:
        v = abs(float(x)) * 100.0
    except (TypeError, ValueError):
        return None
    return round(v, 4) if math.isfinite(v) else None


def _seconds(seconds: Any, verification: Any) -> dict:
    """Where the attempt's time went - removal, check, the whole simplification, the staging proof - and the check's
    whole-part solves (the driver's, and the original's with whether it ran beside the driver: tets, meshing and solving
    seconds). {} when nothing was timed."""
    out: dict[str, Any] = {k: v for k, v in (seconds.items() if isinstance(seconds, Mapping) else ())
                           if isinstance(v, (int, float))}
    driver = verification.get("driver") if isinstance(verification, Mapping) else None
    if isinstance(driver, Mapping) and driver.get("solve_s") is not None:
        out["driver"] = {"tets": driver.get("elements"), "mesh": round(float(driver.get("mesh_s") or 0.0), 1),
                         "solve": round(float(driver.get("solve_s") or 0.0), 1)}
        original = driver.get("original")
        if isinstance(original, Mapping) and original.get("solve_s") is not None:
            out["original"] = {"tets": original.get("elements"), "mesh": round(float(original.get("mesh_s") or 0.0), 1),
                               "solve": round(float(original.get("solve_s") or 0.0), 1),
                               "beside_driver": bool(original.get("side_by_side"))}
    package = verification.get("package") if isinstance(verification, Mapping) else None
    again = package.get("remeasured") if isinstance(package, Mapping) else None
    if isinstance(again, list) and again:
        # the package read against its sign and was measured again at other mesh sizes: each pair's seconds
        out["remeasure"] = [{"scale": r.get("scale"), "seconds": r.get("seconds"), "change_pct": _pct(r.get("change"))}
                            for r in again if isinstance(r, Mapping)]
    return out


def section(state: Mapping, *, delivered: bool = True) -> dict:
    """The `simplification` section for a finished run. NEVER RAISES. `delivered`: whether the run ended delivering its
    mesh - one that did not was meshed as nothing, so its reasons end "not simplified" instead."""
    try:
        out = _section(state)
        if isinstance(out.get("said"), str):
            out["said"] = _as_meshed(out["said"], state) if delivered else _unmeshed(out["said"])
            if out.get("ran") and _reverted(state):
                # THE SIMPLIFIED PART FAILED and the run went back to the part as it was (pipeline/simplify_revert):
                # nothing of the removal is this mesh's - said so, and why, before anything a resume would say
                out = {"asked": out.get("asked", True), "ran": False, "outcome": "reverted",
                       "said": REVERTED_WORDS if delivered else REVERTED_UNDELIVERED_WORDS}
            elif not delivered and out.get("ran") and _meshed_other(state):
                # resumed elsewhere (the upload meshed, below), and then the run failed: none of the removal was this
                # run's part - said so, never "removed before meshing"
                out = {"asked": out.get("asked", True), "ran": False, "outcome": "resumed",
                       "said": RESUMED_UNDELIVERED_WORDS}
            elif not delivered and out.get("ran"):
                # simplified, then the run failed: no claim of a smaller mesh or a faster solve. "Signed off", not "no
                # mesh": a run the reviewer would not pass can still show the mesh it built
                out["said"] = out["said"].replace("to make the mesh smaller and the solve faster.", UNDELIVERED_ENDING)
            if delivered and out.get("ran") and _meshed_other(state) and not _reverted(state):
                # RESUMED ELSEWHERE: a run restarted from its checkpoint on another worker fetches its geometry again
                # - the upload (application/fenced_checkpointer) - and the simplified file stayed on the first
                # worker, so the mesh is of the part as uploaded
                # nothing of the removal is shown as this mesh's: no "simplified" heading, meter or removed list
                out = {"asked": out.get("asked", True), "ran": False, "outcome": "resumed", "said": RESUMED_WORDS}
            elif delivered and out.get("ran") and _repaired_after(state):
                # where the part went: a handback repaired it, and it is handed back as the repaired STEP
                out["said"] = f"{out['said']} {REPAIRED_AFTER_WORDS}"
            if not delivered and out.get("outcome") in ("rebuilt", "rebuilt_after_removal"):
                # the rebuild itself failed: no "this mesh was rebuilt" of a mesh the run did not deliver
                out["said"] = REBUILD_UNDELIVERED
        return out
    except Exception:  # noqa: BLE001 - the section is a view; a broken one is a smaller one
        logger.warning("simplify result: the section could not be built", exc_info=True)
        # never "meshed as uploaded" of a run that meshed simplified geometry: whether it did is the lineage's - and
        # never "simplified" of a run resumed elsewhere, which meshed the upload (as the main path says it)
        asked = state.get("simplify_requested") is True
        ran = _ran_by_lineage(state)
        if ran and delivered and _meshed_other_safe(state):
            return {"asked": asked, "ran": False, "outcome": "resumed", "said": RESUMED_WORDS}
        return {"asked": asked, "ran": ran, "said": FALLBACK_SAID if ran else ""}


#: how a simplified run that then failed ends its sentence
UNDELIVERED_ENDING = "before meshing, but the run ended without a signed-off mesh."
#: a simplified part a mesher's handback then repaired: what was meshed, handed back as the repaired STEP
REPAIRED_AFTER_WORDS = ("The simplified part then needed a repair before it would mesh; the repaired STEP handed "
                        "back is that part, without the removed features.")


#: a simplified run resumed from its checkpoint, which fetches the upload again (on the same worker or another one) and
#: meshed that: no claim about which machine it ran on
RESUMED_WORDS = ("The features were removed, but the run then restarted and meshed your part as uploaded, so this "
                 "mesh still has them.")
#: ...and then ended without a signed-off mesh
RESUMED_UNDELIVERED_WORDS = ("The features were removed, but the run then restarted, worked on your part as uploaded, "
                             "and ended without a signed-off mesh.")


#: the simplified part failed to mesh or solve, and the run meshed the part as it was before the simplification
REVERTED_WORDS = ("The features were removed, but the simplified part did not mesh, so the run went back to your part "
                  "with every feature and meshed that.")
#: ...and that failed too
REVERTED_UNDELIVERED_WORDS = ("The features were removed, but the simplified part did not mesh, so the run went back "
                              "to your part with every feature; that ended without a signed-off mesh too.")


def _reverted(state: Mapping) -> bool:
    from meshpipeline.pipeline.simplify_promote import simplify_reverted
    return simplify_reverted(state)


def _meshed_other(state: Mapping) -> bool:
    """Whether a run that promoted a simplification meshed other geometry (not the simplified file, nor a handback's
    repair of it): a resume fetched the upload again."""
    from meshpipeline.pipeline.simplify_promote import simplified_part_in_use
    return bool(state.get("simplify_lineage")) and not simplified_part_in_use(state)


def _repaired_after(state: Mapping) -> bool:
    from meshpipeline.pipeline.simplify_promote import handback_repair_in_use
    return handback_repair_in_use(state)


#: a dispute's rebuild that failed
REBUILD_UNDELIVERED = ("Not simplified: the mesh was to be rebuilt from your part as uploaded, but the run ended "
                       "without a signed-off mesh.")


#: the card's words when a simplified run's section could not be built (an unsimplified one then says nothing)
FALLBACK_SAID = "The part was simplified before meshing; the details could not be shown just now."


def _meshed_other_safe(state: Mapping) -> bool:
    try:
        return _meshed_other(state)
    except Exception:  # noqa: BLE001 - the fallback never raises; unknown keeps the lineage's word
        return False


def _ran_by_lineage(state: Mapping) -> bool:
    try:
        lineage = state.get("simplify_lineage")
        return isinstance(lineage, Mapping) and bool(lineage.get("simplified") or lineage.get("inherited_from"))
    except Exception:  # noqa: BLE001 - the fallback never raises
        return False


def _repair_only(state: Mapping) -> bool:
    from meshpipeline.pipeline import repair_goal
    try:
        return repair_goal.choice_of(state) == "standalone"
    except Exception:  # noqa: BLE001 - an unreadable choice is no choice
        return False


def _as_uploaded(state: Mapping) -> bool:
    from meshpipeline.pipeline import repair_goal
    return repair_goal.repair_off(state)        # never raises: an unreadable choice is no choice


def _unmeshed(said: str) -> str:
    """A reason on a run that delivered no mesh: never "meshed as uploaded" (nothing was meshed)."""
    return (said.replace("so the part was meshed as uploaded.", "so the part was not simplified.")
                .replace("so it was meshed as uploaded.", "so it was not simplified.")
                .replace("The part was meshed as uploaded.", "The part was not simplified."))


def _as_meshed(said: str, state: Mapping) -> str:
    """Every reason a part was not simplified ends "meshed as uploaded"; on a run whose repair was promoted the part
    meshed is the repaired one (simplification runs after repair), so the ending says that instead."""
    from meshpipeline.pipeline.simplify_promote import repair_in_use
    if not repair_in_use(state):
        # no repair, or a resume fetched the upload again: what was meshed is the part as uploaded
        return said
    return (said.replace("so the part was meshed as uploaded.", "so the repaired part was meshed without simplification.")
                .replace("so it was meshed as uploaded.", "so the repaired part was meshed without simplification.")
                .replace("The part was meshed as uploaded.", "The repaired part was meshed without simplification."))


def _section(state: Mapping) -> dict:
    asked = state.get("simplify_requested") is True
    attempt = state.get("simplify_attempt")
    attempt = attempt if isinstance(attempt, Mapping) else {}
    out: dict[str, Any] = {"asked": asked, "ran": False}
    faces = state.get("simplify_faces")
    # ...never on a dispute: it redelivers or rebuilds a mesh, and "meshed as uploaded" would be false of it
    if (not asked and isinstance(faces, Mapping) and faces.get("choice_unread") is True
            and not state.get("user_dispute")):
        out.update(outcome="choice_unread", said=OUTCOME_WORDS["choice_unread"])
        return out
    if not asked:
        return out
    outcome = str(attempt.get("outcome") or "")
    if not attempt and _as_uploaded(state):
        # "Mesh my file as uploaded" routes the run past repair and simplification alike (pipeline/graph.py
        # route_after_engine_select): the run says that was the customer's choice, not a failure of the check
        outcome = "as_uploaded"
    if not attempt and state.get("repair_review_wait"):
        # PARKED for a person's review of the repair (pipeline/repair_attempt.py): the run has not stopped, it resumes
        # through simplification once reviewed - so nothing is said of it yet
        out.update(outcome="waiting_for_review", said="")
        return out
    dispute = state.get("user_dispute") if isinstance(state.get("user_dispute"), Mapping) else {}
    if not attempt and dispute and int(state.get("retry_count", 0) or 0) > 0:
        outcome = "rebuilt_after_removal" if dispute.get("parent_simplify_lineage") else "rebuilt"
        out.update(outcome=outcome, said=OUTCOME_WORDS[outcome])
        return out
    if not attempt and not outcome and _repair_only(state):
        outcome = "repair_only"
    if not attempt and outcome not in ("as_uploaded", "repair_only"):
        # every path to the mesher passes the simplify nodes (pipeline/graph.py), so no record means the run never got
        # there; a dispute re-reviews a mesh delivered before, and says nothing of it here
        out.update(outcome="not_reached", said="" if state.get("user_dispute") else OUTCOME_WORDS["not_reached"])
        return out
    if not attempt.get("attempted"):
        out.update(outcome=outcome or "not_run",
                   said=OUTCOME_WORDS.get(outcome, "The part was meshed as uploaded."))
        if outcome == "refused":
            checked = _checked(attempt)
            out.update(checked)
            detail = attempt.get("detail")
            m = detail.get("measurements") if isinstance(detail, Mapping) else None
            if isinstance(m, Mapping) and (timed := _seconds(m.get("seconds"), m.get("verification"))):
                out["seconds"] = timed
            if checked["refusal"] in AFTER_CHECK_WORDS and checked["accepted_count"]:
                out["said"] = _after_check_said(checked)
            elif (checked["remove_late"] or checked["refusal"] == "late") and not checked["checked_count"]:
                limit = (f"the {checked['remove_s']:.0f} s removal limit" if checked.get("remove_s")
                         else "the removal's time limit")
                if isinstance(m, Mapping) and m.get("refusal") == "inside_corner":
                    # THE CORNERS ARE THE CAUSE: the late ones were only put back for the redo the corners forced
                    # (simplify_step_file) - never said as a removal that merely ran out of time
                    out["said"] = ("Removing some of the features would leave sharp inside corners, which spoil stress "
                                   f"results, and the rest could not be removed again within {limit}, so the part was "
                                   "meshed as uploaded.")
                    out["refusal"] = "inside_corner"
                elif checked.get("remove_s"):
                    out["said"] = (f"The features could not be removed within {limit}, so the part was meshed as "
                                   "uploaded.")
                else:
                    out["said"] = REFUSAL_WORDS["late"]
            elif checked["stopped"] or (checked["out_of_time"] and not checked["checked_count"]):
                out["said"] = _out_of_time_said(checked)
            elif checked["abstained"]:
                out["said"] = _abstained_said(checked["abstained_why"])
            elif checked["checked_count"]:
                out["said"] = _refused_said(checked)
            elif isinstance(m, Mapping) and str(m.get("refusal") or "") in REFUSAL_WORDS:
                out["said"] = REFUSAL_WORDS[str(m["refusal"])]
                out["refusal"] = str(m["refusal"])
            elif checked["tried_count"]:
                # features were offered to the check and none was measured: never "would change the result too much"
                out["said"] = UNMEASURED_WORDS
        return out
    verification = attempt.get("verification")
    verification = verification if isinstance(verification, Mapping) else {}
    rows = [r for r in (attempt.get("operations") or []) if isinstance(r, Mapping)]
    removed = [{"feature": str(r.get("feature") or ""),
                "kind": KIND_WORDS.get(str(r.get("kind") or ""), str(r.get("kind") or "feature")),
                "estimated_change_pct": _pct(r.get("estimate"))}
               for r in rows if r.get("status") == "kept"]
    t0_raw = attempt.get("t0")
    t0: Mapping[str, Any] = t0_raw if isinstance(t0_raw, Mapping) else {}
    count = {k: sum(1 for r in removed if r["kind"] == k) for k in COUNTED}
    load = "user" if attempt.get("load_source") == "user" else "standard"
    out.update(ran=True, outcome="simplified", removed=removed, removed_count=len(removed), load_source=load,
               holes=count["hole"], fillets=count["fillet"], chamfers=count["chamfer"],
               estimated_change_pct=_pct(verification.get("estimated_change")),
               budget_pct=_pct(verification.get("budget")),
               volume_change_pct=(None if t0.get("volume_change") is None
                                  else round(float(t0["volume_change"]) * 100.0, 4)),
               said=_said(len(removed), count, verification, load,
                          str(attempt.get("load_note_kind") or ("picks_lost" if attempt.get("load_note") else "")),
                          marks_lost=bool(attempt.get("marks_lost"))))
    seats = sum(1 for r in rows if r.get("reason") in SEAT_REASONS)
    if seats:
        out["seats_count"] = seats
        out["said"] += _seats_said(seats)
    if timed := _seconds(attempt.get("seconds"), verification):
        out["seconds"] = timed
    return out


def _what(n: int, count: dict) -> str:
    named = sum(count.get(k, 0) for k in COUNTED)
    if not named:
        return f"{n} feature{'s' if n != 1 else ''}"
    parts = [f"{count[k]} {k}{'s' if count[k] != 1 else ''}" for k in COUNTED if count.get(k)]
    rest = n - named
    if rest > 0:
        parts.append(f"{rest} other feature{'s' if rest != 1 else ''}")
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


#: why the customer's marked faces did not become the load case (cad/simplify/simplify.py NOTE_*). "Matched", not
#: "found": a mark is also not used when it and a mark of the other role land on one face (resolve_picks)
MARKS_FELL_BACK = {
    "picks_lost": " The faces you marked could not all be matched on the part, so the standard load was used.",
    "one_role": (" You marked only where the part is held or only where it is loaded, so the standard load was used; "
                 "no feature on or next to a face you marked was removed."),
    "load_case_invalid": (" A load could not be made from the faces you marked, so the standard load was used; no "
                          "feature on or next to a face you marked was removed."),
}


#: beside a fallback with its own cause, when some marks were also not found
MARKS_ALSO_LOST = " Some of the faces you marked could not be matched on the part."


def _amount(pct: float) -> str:
    """A stiffness change for the card: to three places, or "less than 0.001%" when it rounds to nothing (a change the
    check measured as 0.0002% is not none, and "0.000%" reads as a missing number)."""
    return "less than 0.001%" if abs(pct) < 0.0005 else f"{pct:.3f}%"


def _by_solid(verification: Mapping) -> bool:
    """Whether the check judged the part solid by solid (an assembly: cad/simplify/verify.verify_by_solid)."""
    driver = verification.get("driver")
    return isinstance(driver, Mapping) and bool(driver.get("by_solid"))


def _said(n: int, count: dict, verification: Mapping, load: str = "standard", why: str = "", *,
          marks_lost: bool = False) -> str:
    est, budget = _pct(verification.get("estimated_change")), _pct(verification.get("budget"))
    if est is None or budget is None:
        moved = ""
    elif load == "user":
        moved = (f" Under the supports and loads you marked, a local simulation estimates the stiffness changes by "
                 f"{_amount(est)} (limit {_limit(budget)}).")
        if why == "picks_lost":
            moved += (" Some of the faces you marked could not be matched on the part; no feature where they were marked "
                      "was removed.")
    elif _by_solid(verification):
        # an assembly is checked solid by solid, each against its own limit (cad/simplify/verify.verify_by_solid): the
        # figure is the solid that changed most, and is said to be
        moved = (f" Each of the part's separate solids was checked under its own standard test load; a local simulation "
                 f"estimates the stiffness of the one that changes most changes by {_amount(est)} (limit "
                 f"{_limit(budget)} for each solid); loads on or next to a removed feature can move your result more.")
        moved += MARKS_FELL_BACK.get(why, "")
        if marks_lost and why in ("one_role", "load_case_invalid"):
            moved += MARKS_ALSO_LOST
    else:
        moved = (f" Under a standard test load a local simulation estimates the stiffness changes by {_amount(est)} "
                 f"(limit {_limit(budget)}); loads on or next to a removed feature can move your result more.")
        moved += MARKS_FELL_BACK.get(why, "")
        if marks_lost and why in ("one_role", "load_case_invalid"):
            moved += MARKS_ALSO_LOST
    return f"Removed {_what(n, count)} to make the mesh smaller and the solve faster.{moved}"


def _checked(attempt: Mapping) -> dict:
    """What a refused check measured: each feature it solved for, and how many it left alone because they sit
    where the check holds or loads the part."""
    detail = attempt.get("detail")
    measurements = detail.get("measurements") if isinstance(detail, Mapping) else None
    measurements = measurements if isinstance(measurements, Mapping) else {}
    verification = measurements.get("verification")
    verification = verification if isinstance(verification, Mapping) else {}
    rows = [r for r in (measurements.get("operations") or []) if isinstance(r, Mapping)]
    checked = [{"feature": str(r.get("feature") or ""),
                "kind": KIND_WORDS.get(str(r.get("kind") or ""), str(r.get("kind") or "feature")),
                "estimated_change_pct": _pct(r.get("estimate"))}
               for r in rows if r.get("estimate") is not None and _pct(r.get("estimate")) is not None]
    # features the check was given but measured nothing for (verify.judge `not_verified`, no estimate)
    tried = sum(1 for r in rows if r.get("reason") in ("not_verified", "cut_mismatch") or r.get("estimate") is not None)
    # estimates the check itself called too small to judge (verify.judge `cut_mismatch`): shown, never claimed as a size
    unjudged = sum(1 for r in rows if r.get("reason") == "cut_mismatch" and r.get("estimate") is not None)
    # every checked feature was under the limit but past the screen margin's share of it (verify.judge)
    screened = bool(checked) and all(r.get("reason") == "over_screen" for r in rows if r.get("estimate") is not None)
    held = sum(1 for r in rows if r.get("reason") == "near_boundary_condition")
    marked = sum(1 for r in rows if r.get("reason") == "on_marked_face")
    seats = sum(1 for r in rows if r.get("reason") in SEAT_REASONS)
    reasons = {r.get("reason") for r in rows}
    package_raw = verification.get("package")
    package: Mapping[str, Any] = package_raw if isinstance(package_raw, Mapping) else {}
    # what the whole-part check of the passing features, removed together, made of them
    together = ("over" if "package_over_budget" in reasons
                else ("noise" if package.get("noise") else "unmeasured") if "package_not_verified" in reasons
                else "")
    return {"checked": checked, "checked_count": len(checked), "held_count": held, "marked_count": marked,
            "seats_count": seats,
            "tried_count": tried, "unjudged_count": unjudged,
            "screened": screened,
            "together": together, "together_pct": _pct(package.get("change")) if together else None,
            # how many other mesh sizes a package read against its sign was measured again at (verify._remeasure)
            "together_again": len(package.get("remeasured") or []) if together else 0,
            "budget_pct": _pct(verification.get("budget", measurements.get("budget"))),
            "abstained": bool(verification.get("abstained")),
            "abstained_why": str(verification.get("abstained") or ""),
            # what the check passed, and a refusal made after it (the rebuild of only those): _after_check_said
            "accepted_count": len(verification.get("accepted") or []),
            "refusal": str(measurements.get("refusal") or ""),
            "out_of_time": int(measurements.get("check_out_of_time") or 0),
            # the clock stopped a whole-part solve (the driver, or the package that every judged feature rode on)
            "stopped": str(measurements.get("check_stopped") or ""),
            # the removal's clock (CAD_SIMPLIFY_REMOVE_S) stopped before any feature came off
            "remove_late": int(measurements.get("remove_out_of_time") or 0),
            "remove_s": measurements.get("remove_s"),
            "check_s": measurements.get("check_s")}


#: why a candidate was kept as part of how the part is fastened (cad/simplify/simplify.eligible): a hole a modelled
#: screw, pin or rod passes through, and a fastener's seat by its geometry (owner, 13 Dec: fastener holes are kept)
SEAT_REASONS = ("occupied", "fastener_seat")


def _seats_said(n: int) -> str:
    """One sentence for the features kept because the part is fastened there; '' for none."""
    if not n:
        return ""
    return (f" {n} other feature{'s' if n != 1 else ''} {'are' if n != 1 else 'is'} where the part is fastened (a hole a "
            f"screw, bolt or pin goes through, a counterbore or countersink, or the round at such a hole's mouth), so "
            f"{'they were' if n != 1 else 'it was'} left alone.")


def _refused_said(c: dict) -> str:
    rows, budget, n = c["checked"], c["budget_pct"], c["checked_count"]
    count = {k: sum(1 for r in rows if r["kind"] == k) for k in COUNTED}
    smallest = min(r["estimated_change_pct"] for r in rows)
    limit = f" (limit {_limit(budget)})" if budget is not None else ""
    # the features the package was of: those under the limit alone (one over it on its own was never in it)
    alone_under = [r for r in rows if budget is not None and abs(r["estimated_change_pct"]) <= budget]
    if c.get("together") and alone_under:
        largest = max(abs(r["estimated_change_pct"]) for r in alone_under)
        if len(alone_under) == n:
            each = ("It changes" if n == 1 else "Each changes") + f" stiffness by less than {_limit(budget)} on its own"
        else:
            each = f"{len(alone_under)} of them change stiffness by less than {_limit(budget)} each on their own"
        said = f"Checked {_what(n, count)} with a local simulation. {each} (largest {largest:.4f}%), but "
        if c["together"] == "over" and c.get("together_pct") is not None:
            # unsigned, as every percentage here (_pct): the size of the change is what the limit is about
            said += f"removed together they changed stiffness by {c['together_pct']:.4f}%{limit}."
        elif c["together"] == "over":
            # measured over, its size not recorded: never "could not be measured" of a package the check measured
            said += f"removed together they changed stiffness by more than {_limit(budget)}."
        elif c["together"] == "noise":
            again = ", even measured again at two other mesh sizes" if c.get("together_again", 0) >= 2 else ""
            said += ("the whole-part check of them removed together is not precise enough on this part to confirm "
                     f"it{again}.")
        else:
            said += "removed together they could not be measured."
    elif c.get("screened") and budget is not None and max(abs(r["estimated_change_pct"]) for r in rows) <= budget:
        # UNDER THE LIMIT, NOT CLEARLY ENOUGH (verify.judge `over_screen`: past the screen margin's share of it), so
        # never "none could be shown to change stiffness by less than" the limit each was shown under
        largest = max(abs(r["estimated_change_pct"]) for r in rows)
        each = "It changes" if n == 1 else "Each changes"
        said = (f"Checked {_what(n, count)} with a local simulation. {each} stiffness by less than {_limit(budget)} "
                f"(largest {largest:.4f}%), but not clearly enough under that limit to be removed.")
    elif budget is not None and smallest > budget and not c.get("unjudged_count"):
        # every estimate one the check could judge: a size is claimed only of those (a `cut_mismatch` estimate is the
        # check's own "too small to judge", so a refusal with one falls to the sentence below)
        which = "it" if n == 1 else "any of them"
        at_least = "" if n == 1 else "at least "
        said = (f"Checked {_what(n, count)} with a local simulation: removing {which} would change stiffness by "
                f"{at_least}{_over(smallest, budget)}{limit}.")
    else:
        under = f"{_limit(budget)}" if budget is not None else "the limit"
        said = (f"Checked {_what(n, count)} with a local simulation; none could be shown to change stiffness "
                f"clearly less than {under}.")
    late = int(c.get("out_of_time") or 0)
    if late:
        limit = f"its {c['check_s']:.0f} s limit" if c.get("check_s") else "its time limit"
        said += (f" {late} other feature{'s' if late != 1 else ''} could not be checked within {limit}, so "
                 f"{'they were' if late != 1 else 'it was'} left alone.")
    held = c["held_count"]
    if held:
        said += (f" {held} other feature{'s' if held != 1 else ''} {'sit' if held != 1 else 'sits'} where the check "
                 f"holds or loads the part, so {'they were' if held != 1 else 'it was'} left alone.")
    marked = int(c.get("marked_count") or 0)
    if marked:
        said += (f" {marked} other feature{'s' if marked != 1 else ''} {'sit' if marked != 1 else 'sits'} on or next to "
                 f"a face you marked or picked, so {'they were' if marked != 1 else 'it was'} left alone.")
    said += _seats_said(int(c.get("seats_count") or 0))
    return said + " The part was meshed as uploaded."


__all__ = ["KIND_WORDS", "OUTCOME_WORDS", "section"]
