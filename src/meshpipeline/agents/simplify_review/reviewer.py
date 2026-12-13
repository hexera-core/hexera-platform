# Responsibility: Look at the recognised candidates as an engineer would - pictures of each, its facts and the customer's own words - and say what each one really is, and which to keep in the part.
# Owns: the reviewer prompt, per-review validation and the record of what it was shown and said.
# Boundaries: it NEVER removes or judges a removal. A `keep` only holds a feature in the part (never makes one safe to remove); the simulation check (cad/simplify/verify) still decides every removal. It draws nothing (cad/simplify/views draws the sheets) and calls the model only through the injected or contract call.
# Total: no router, a timeout, an unparseable reply or an invalid review leave that feature unreviewed - as if there were no reviewer.
# Collaborates with: cad/simplify/views.py (the sheets), pipeline/simplify_attempt.py (asks it, records it, in `live` keeps what it keeps), cad/repair_v4/model_route.py (the image route's turn shape), settings/cad_simplify.py (posture, calls, timeout, confidence), docs/simplification/RECOGNISER-REVIEW.md (why).
"""WHAT EACH CANDIDATE REALLY IS.

The rules name a feature by its surface types; on real assemblies a fifth of what they name is not that feature at all
- a valve's flow bore called a hole, gear tooth roots called holes, a pin header's bent legs called fillets, a hinge's
pin barrel called a slot (docs/simplification/RECOGNISER-REVIEW.md). A model shown the part can tell; so it is shown
each candidate, drawn along the feature and from an oblique with its faces in orange, and asked for its role.
"""
from __future__ import annotations

import json
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field

from meshpipeline.settings import cad_simplify as scfg

logger = logging.getLogger(__name__)

SOURCE = "vision-simplify-reviewer"
#: what a candidate may be. Only `cosmetic` is a feature simplification is for; the rest the part needs or are not
#: features at all
ROLES = ("cosmetic", "functional", "fastener_seat", "passage", "misread", "unsure")

REVIEWER_SYSTEM = (
    "you are a mechanical engineer checking which small features of a CAD part may be removed before a structural "
    "(FEA) simulation. a removal is only ever kept after a local simulation shows the stiffness answer moves by less "
    "than 0.1%, so your job is not to judge stiffness: it is to say what each candidate REALLY is, so that features "
    "the part needs, or that are not small features at all, are never tried. each candidate is drawn twice: along "
    "the feature and from an oblique, its faces in orange, the rest of the part see-through.\n"
    "roles: cosmetic (a small hole, edge round or chamfer the analysis does not need - the kind of feature to "
    "simplify); functional (it carries or locates something: a bearing seat, a locating feature, a sealing face); "
    "fastener_seat (a hole a screw, bolt, pin, rod or insert goes through or into); passage (a main bore or flow "
    "passage - the part's purpose, never a small feature); misread (it is not the feature it is called: a gear "
    "tooth, a bent wire, a spline, a thread, a cut through the part); unsure.\n"
    "keep a candidate when its role is anything but cosmetic, or when the customer's words say it matters. "
    "answer by calling review_candidates once, with one review for every candidate shown; never invent an id; "
    "each why is one lowercase sentence under 160 characters.")

#: the answer's shape, forced (tool_choice "required"), as CRS's describer forces its own (cad/repair_v5/describe_ai)
REVIEW_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "review_candidates",
        "description": "Say what each candidate shown really is, and whether to keep it in the part.",
        "parameters": {
            "type": "object",
            "properties": {"reviews": {"type": "array", "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "role": {"type": "string", "enum": list(ROLES)},
                               "keep": {"type": "boolean"}, "confidence": {"type": "number"},
                               "why": {"type": "string"}},
                "required": ["id", "role", "keep", "confidence", "why"], "additionalProperties": False}}},
            "required": ["reviews"],
            "additionalProperties": False,
        },
    },
}


@dataclass
class Review:
    role: str
    keep: bool
    confidence: float
    why: str


@dataclass
class ReviewResult:
    reviews: dict[str, Review] = field(default_factory=dict)
    declines: list[dict] = field(default_factory=list)
    called: int = 0
    cost_usd: float = 0.0
    unreviewed: list[str] = field(default_factory=list)

    def kept(self, min_confidence: float) -> list[str]:
        """The ids it keeps in the part at or above `min_confidence`."""
        return [i for i, r in self.reviews.items() if r.keep and r.confidence >= min_confidence]

    def to_record(self) -> dict:
        return {"reviews": {i: {"role": r.role, "keep": r.keep, "confidence": r.confidence, "why": r.why}
                            for i, r in self.reviews.items()},
                "declines": self.declines[:20], "called": self.called, "cost_usd": round(self.cost_usd, 4),
                "unreviewed": self.unreviewed}


def _clip(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def facts_text(batch: Sequence[Mapping], facts: Mapping, words: str) -> str:
    """The text the model reads beside one sheet: each candidate's facts, the part's, and the customer's words."""
    rows = []
    for c in batch:
        row = {k: c.get(k) for k in ("id", "kind", "radius", "radius_ratio", "concave", "est_surface_cells")
               if c.get(k) is not None}
        for k in ("occupied_by_solid", "coaxial_with"):
            if c.get(k) is not None:
                row[k] = c.get(k)
        rows.append(row)
    return json.dumps({"candidates": rows, "part": dict(facts), "customer_words": _clip(words, 600)}, default=str)


def validate(reply: object, ids: Sequence[str]) -> tuple[dict[str, Review], list[dict]]:
    """The model's reviews of one sheet, each checked against the ids on it; anything else declined and recorded."""
    out: dict[str, Review] = {}
    declines: list[dict] = []
    if not isinstance(reply, Mapping) or not isinstance(reply.get("reviews"), list):
        return out, [{"reason": "no usable reply"}]
    for r in reply["reviews"]:
        if not isinstance(r, Mapping):
            declines.append({"reason": "review is not an object"})
            continue
        fid, role = str(r.get("id") or ""), str(r.get("role") or "")
        conf = r.get("confidence")
        if fid not in ids:
            declines.append({"reason": "unknown id", "id": _clip(fid, 60)})
        elif fid in out:
            declines.append({"reason": "reviewed twice", "id": fid})
        elif role not in ROLES:
            declines.append({"reason": f"unknown role {_clip(role, 30)!r}", "id": fid})
        elif not isinstance(r.get("keep"), bool):
            declines.append({"reason": "keep is not true or false", "id": fid})
        elif isinstance(conf, bool) or not isinstance(conf, (int, float)) or not math.isfinite(conf) \
                or not 0.0 <= conf <= 1.0:
            declines.append({"reason": "confidence missing or out of range", "id": fid})
        else:
            out[fid] = Review(role, bool(r["keep"]), float(conf), _clip(r.get("why"), 160))
    return out, declines


def answer_of(reply: object) -> object:
    """The arguments of the reply's review_candidates call, parsed; None when it made none or they do not parse."""
    if getattr(reply, "failure_marker", None):
        return None
    calls = [c for c in (getattr(reply, "tool_calls", None) or []) if getattr(c, "name", "") == "review_candidates"]
    if not calls:
        return None
    try:
        return json.loads(calls[0].arguments)
    except (ValueError, AttributeError, TypeError):
        return None


#: one model round: the messages -> (the parsed answer, its cost in USD)
ModelCall = Callable[[list[dict]], Awaitable[tuple[object, float]]]


async def _contract_call(messages: list[dict], *, job_id: str) -> tuple[object, float]:
    """One round on the CRS image route (contracts.model_inference.call_repair_v4_propose, its strongest route), the
    answer forced through REVIEW_TOOL."""
    from meshpipeline.contracts.model_inference import REPAIR_V4_PROPOSE_ROUTES, call_repair_v4_propose
    priced = await call_repair_v4_propose(messages, [REVIEW_TOOL], route=REPAIR_V4_PROPOSE_ROUTES[0], job_id=job_id,
                                          tool_choice="required", cache_key="simplify_review",
                                          max_output_tokens=2048)
    return answer_of(priced.reply), float(priced.cost_usd or 0.0)


async def review(sheets: Sequence[tuple[Sequence[str], bytes]], candidates: Sequence[Mapping], *, facts: Mapping,
                 words: str, job_id: str = "", call: ModelCall | None = None) -> ReviewResult:
    """Each sheet to the model once, within the calls and the timeout; total - any failure leaves its features
    unreviewed."""
    import asyncio

    from meshpipeline.cad.repair_v4.model_route import image_part

    result = ReviewResult()
    by_id = {str(c.get("id")): c for c in candidates if isinstance(c, Mapping)}
    for ids, png in sheets:
        batch_ids = [i for i in ids if i in by_id]
        if not batch_ids:
            continue
        if result.called >= max(1, int(scfg.CAD_SIMPLIFY_REVIEWER_CALLS_MAX)):
            result.unreviewed.extend(batch_ids)
            continue
        messages: list[dict] = [{"role": "system", "content": REVIEWER_SYSTEM},
                    {"role": "user", "content": [
                        {"type": "text", "text": facts_text([by_id[i] for i in batch_ids], facts, words)},
                        image_part(png, detail="high")]}]
        result.called += 1
        try:
            if call is not None:
                answer, cost = await asyncio.wait_for(call(messages),
                                                      timeout=float(scfg.CAD_SIMPLIFY_REVIEWER_TIMEOUT_S))
            else:
                answer, cost = await asyncio.wait_for(_contract_call(messages, job_id=job_id),
                                                      timeout=float(scfg.CAD_SIMPLIFY_REVIEWER_TIMEOUT_S))
        except Exception as exc:  # noqa: BLE001 - total: a failed call leaves its sheet unreviewed
            result.declines.append({"reason": f"call failed: {type(exc).__name__}"})
            result.unreviewed.extend(batch_ids)
            continue
        result.cost_usd += float(cost or 0.0)
        reviews, declines = validate(answer, batch_ids)
        result.reviews.update(reviews)
        result.declines.extend(declines)
        result.unreviewed.extend(i for i in batch_ids if i not in reviews)
    return result
