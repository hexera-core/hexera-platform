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
KIND_WORDS = {"hole": "hole", "blend": "fillet", "slot_end": "slot end"}

#: why a run that asked did not simplify, for the outcomes a customer can act on or should know; the rest say only that
#: the part was meshed as uploaded
OUTCOME_WORDS = {
    "off": "Simplification is not available here yet, so the part was meshed as uploaded.",
    "not_requested": "",
    "no_report": "The part was meshed as uploaded.",
    "no_candidates": "No small holes or fillets were found that could be removed, so the part was meshed as uploaded.",
    "no_geometry": "The part was meshed as uploaded.",
    "format": "Only STEP files can be simplified, so the part was meshed as uploaded.",
    "timeout": "The simplification check ran out of time, so the part was meshed as uploaded.",
    "unavailable": "The simplification check could not run, so the part was meshed as uploaded.",
    "refused": "Removing the features would change the result too much, so the part was meshed as uploaded.",
    "failed": "The features could not be removed cleanly, so the part was meshed as uploaded.",
    "not_promoted": "The simplified part could not be used, so the part was meshed as uploaded.",
    "not_proved": "The simplified part could not be proved in time, so the part was meshed as uploaded.",
}


def _pct(x: Any) -> float | None:
    try:
        return round(abs(float(x)) * 100.0, 4)
    except (TypeError, ValueError):
        return None


def section(state: Mapping) -> dict:
    """The `simplification` section for a finished run. NEVER RAISES."""
    try:
        return _section(state)
    except Exception:  # noqa: BLE001 - the section is a view; a broken one is a smaller one
        logger.warning("simplify result: the section could not be built", exc_info=True)
        return {"asked": state.get("simplify_requested") is True, "ran": False}


def _section(state: Mapping) -> dict:
    asked = state.get("simplify_requested") is True
    attempt = state.get("simplify_attempt")
    attempt = attempt if isinstance(attempt, Mapping) else {}
    out: dict[str, Any] = {"asked": asked, "ran": False}
    if not asked:
        return out
    outcome = str(attempt.get("outcome") or "")
    if not attempt.get("attempted"):
        out.update(outcome=outcome or "not_run",
                   said=OUTCOME_WORDS.get(outcome, "The part was meshed as uploaded."))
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
    count = {k: sum(1 for r in removed if r["kind"] == k) for k in ("hole", "fillet")}
    out.update(ran=True, outcome="simplified", removed=removed, removed_count=len(removed),
               holes=count["hole"], fillets=count["fillet"],
               estimated_change_pct=_pct(verification.get("estimated_change")),
               budget_pct=_pct(verification.get("budget")),
               volume_change_pct=(None if t0.get("volume_change") is None
                                  else round(float(t0["volume_change"]) * 100.0, 4)),
               said=_said(len(removed), count, verification))
    return out


def _said(n: int, count: dict, verification: Mapping) -> str:
    est, budget = _pct(verification.get("estimated_change")), _pct(verification.get("budget"))
    parts = [f"{count['hole']} hole{'s' if count['hole'] != 1 else ''}" if count["hole"] else "",
             f"{count['fillet']} fillet{'s' if count['fillet'] != 1 else ''}" if count["fillet"] else ""]
    what = " and ".join(p for p in parts if p) or f"{n} feature{'s' if n != 1 else ''}"
    moved = (f" A local simulation estimates the stiffness changes by {est:.3f}% (limit {budget:.2f}%)."
             if est is not None and budget is not None else "")
    return f"Removed {what} to make the mesh smaller and the solve faster.{moved}"


__all__ = ["KIND_WORDS", "OUTCOME_WORDS", "section"]
