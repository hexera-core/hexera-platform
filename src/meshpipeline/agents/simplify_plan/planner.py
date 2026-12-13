# Responsibility: Order the features a simplification tries - turn the recognised, removable candidates, the part's facts and the customer's own words into a ranked list of feature ids.
# Owns: the planner prompt, per-proposal validation and the decline record.
# Boundaries: it NEVER removes or judges anything. It only ORDERS candidates the rules already found removable; the removal and the simulation check (cad/simplify) decide every feature exactly as they do for the rule order, and a feature it leaves out keeps its rule place behind the ones it names.
# Total: no router, a timeout, an unparseable reply or an invalid proposal leave the rule order.
# Collaborates with: agents/repair_review/planner.py (the pattern this mirrors, and its model route), pipeline/simplify_attempt.py (asks it, records the plan, and in `live` passes the order on), settings/cad_simplify.py (posture, calls, timeout, minimum confidence).
from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from meshpipeline.settings import cad_simplify as scfg

logger = logging.getLogger(__name__)

SOURCE = "llm-simplify-planner"
#: the most candidates and characters shown: a part with hundreds of features is clipped, the costliest first
CANDIDATES_MAX = 80
TEXT_MAX = 600

PLANNER_SYSTEM = (
    "you help an engineer simplify a CAD part before a structural (FEA) simulation. small features - holes, "
    "fillets, chamfers - make the mesh larger and the solve slower; each one you suggest is then removed and checked "
    "with a local simulation, and kept only when the part's stiffness answer moves by less than the limit. the check "
    "has a time limit, so the features tried first are the ones that get checked. you are shown every removable "
    "candidate (id, kind, size relative to the part, estimated surface mesh cells it costs, which solid it is on), "
    "the part's facts, and the customer's own words about their analysis. order the candidates most worth trying "
    "first: features that cost many mesh cells and that sit away from where the customer says the part is held, "
    "loaded or of interest. leave out a candidate the customer's words say matters (a bolt hole they load, a fillet "
    "they want stresses at).\n"
    "reply with one JSON object and nothing else: "
    '{"proposals": [{"feature_id": "<an id from the candidates>", "confidence": <number from 0 to 1>, '
    '"rationale": "<one lowercase sentence, under 160 characters>"}], "leave_out": ["<ids the customer\'s words '
    'say matter>"]}. never invent an id; order proposals most worth trying first; reply with empty lists when '
    "nothing stands out.")


@dataclass
class PlanResult:
    order: list[str] = field(default_factory=list)          # proposed ids, most worth trying first
    leave_out: list[str] = field(default_factory=list)      # ids the customer's words say matter
    rationales: dict[str, str] = field(default_factory=dict)
    declines: list[dict] = field(default_factory=list)
    called: int = 0


def _clip(value: object, limit: int = TEXT_MAX) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def context(candidates: Sequence[Mapping], facts: Mapping, words: str) -> str:
    """What the model is shown: the candidates (the costliest first, clipped), the part's facts and the words."""
    rows = sorted((c for c in candidates if isinstance(c, Mapping) and c.get("id")),
                  key=lambda c: (-float(c.get("est_surface_cells") or 0), str(c.get("id"))))[:CANDIDATES_MAX]
    shown = []
    for c in rows:
        row = {k: c.get(k) for k in ("id", "kind", "radius_ratio", "est_surface_cells", "concave")
               if c.get(k) is not None}
        if isinstance(c.get("centroid"), (list, tuple)):
            row["centroid"] = [round(float(v), 3) for v in c["centroid"]]
        shown.append(row)
    return json.dumps({"candidates": shown, "part": dict(facts), "customer_words": _clip(words)}, default=str)


def validate(reply: object, ids: set[str], *, min_confidence: float) -> PlanResult:
    """The model's reply, checked proposal by proposal against the candidates: unknown ids, repeats, missing or
    out-of-range confidences are declined (and recorded), never guessed at."""
    out = PlanResult()
    if not isinstance(reply, Mapping):
        out.declines.append({"reason": "no usable reply"})
        return out
    for raw in reply.get("leave_out") or []:
        fid = str(raw)
        if fid in ids and fid not in out.leave_out:
            out.leave_out.append(fid)
    for p in reply.get("proposals") or []:
        if not isinstance(p, Mapping):
            out.declines.append({"reason": "proposal is not an object"})
            continue
        fid = str(p.get("feature_id") or "")
        conf = _number(p.get("confidence"))
        if fid not in ids:
            out.declines.append({"reason": "unknown feature id", "feature_id": _clip(fid, 60)})
        elif fid in out.order or fid in out.leave_out:
            out.declines.append({"reason": "repeated or left out", "feature_id": fid})
        elif conf is None or not 0.0 <= conf <= 1.0:
            out.declines.append({"reason": "confidence missing or out of range", "feature_id": fid})
        elif conf < min_confidence:
            out.declines.append({"reason": f"confidence {conf:g} below the minimum", "feature_id": fid})
        else:
            out.order.append(fid)
            out.rationales[fid] = _clip(p.get("rationale"), 160)
    return out


def ranks(plan: PlanResult) -> dict[str, int]:
    """Each named id's place for the simplifier's order (cad/simplify/simplify.eligible `priority`): the plan's ids
    first in its order, every unnamed candidate after them in the rule order, a left-out id last - still a candidate
    the check may reach, so leaving it out never removes it and never protects it either."""
    out = {fid: n for n, fid in enumerate(plan.order)}
    out.update({fid: len(plan.order) + 1 for fid in plan.leave_out if fid not in out})
    return out


async def plan(candidates: Sequence[Mapping], *, facts: Mapping, words: str, job_id: str = "") -> PlanResult:
    """Ask the model, within the calls and the timeout; total - any failure leaves an empty plan (the rule order)."""
    import asyncio

    result = PlanResult()
    try:
        from meshpipeline.contracts import model_inference
        if model_inference._router is None:
            result.declines.append({"reason": "no model router"})
            return result
        ids = {str(c.get("id")) for c in candidates if isinstance(c, Mapping) and c.get("id")}
        if not ids:
            return result
        messages = [{"role": "system", "content": PLANNER_SYSTEM},
                    {"role": "user", "content": context(candidates, facts, words)}]
        for _ in range(max(1, int(scfg.CAD_SIMPLIFY_LLM_PLANNER_CALLS_MAX))):
            result.called += 1
            try:
                reply = await asyncio.wait_for(
                    model_inference.call_repair_review_model(messages, job_id=job_id, name="SimplifyPlan"),
                    timeout=float(scfg.CAD_SIMPLIFY_LLM_PLANNER_TIMEOUT_S))
            except Exception as exc:  # noqa: BLE001 - total: a failed call is a decline
                result.declines.append({"reason": f"call failed: {type(exc).__name__}"})
                continue
            text = getattr(reply, "assistant_text", "") or ""
            start, end = text.find("{"), text.rfind("}")
            try:
                parsed = json.loads(text[start:end + 1]) if 0 <= start < end else None
            except ValueError:
                parsed = None
            if isinstance(parsed, Mapping) and isinstance(parsed.get("proposals"), list):
                checked = validate(parsed, ids, min_confidence=float(scfg.CAD_SIMPLIFY_LLM_PLANNER_MIN_CONFIDENCE))
                checked.called, checked.declines = result.called, result.declines + checked.declines
                return checked
            result.declines.append({"reason": "no usable reply"})
    except Exception as exc:  # noqa: BLE001 - total
        logger.warning("simplify planner failed: %s", type(exc).__name__)
        result.declines.append({"reason": f"planner failed: {type(exc).__name__}"})
    return result
