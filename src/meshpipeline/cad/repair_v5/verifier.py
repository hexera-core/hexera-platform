# Responsibility: The CRS v5 VERIFIER AGENT: one model judgment per delivered file of whether the repaired output is
#                 still the customer's part, which wins over the same-part metrics, plus the per-file model budget
#                 ($2-5 by part complexity) it shares with the repair search, with a reserved slice for itself.
# Owns: `file_budget_usd`, `search_cap_usd`, `VERIFIER_RESERVE_USD`, `VERIFIER_VERSION`, the verifier's inputs
#       (`Site`, `MetricRow`, `VerifierInputs`; the pictures are PR D1's `SiteRenders`), its answer (`VerifierVerdict`), the final judgment
#       (`Judgment`, `combine`), the verdict cache (`VerdictCache`, `output_key`) and the customer paragraph's guard
#       (`customer_text`).
# Boundaries: no geometry and no kernel. It reads what the loop recorded (matches, history, the delivered workspace's
#             diffs) and what the same-part metrics and the renderer hand it; the model call goes through
#             `model_route.metered_call` on the file's ledger, so it is admitted, settled and capped like every CRS
#             call. It never raises out of `verify`: a refused, failed or unreadable call leaves the metrics to decide.
#             It runs ONCE, on the final delivered output, never on a partial step (plan 2026-12-02 section 4).
# Collaborates with: repair_v5/engine.py (product delivery), devtools/validation/v4_eval/arms.py (the eval's v5 arm),
#                    repair_v4/verdict/same_part.py (the metrics), repair_v4/site_renders.py (the pictures),
#                    contracts/run_log.py (the internal verdict reaches the run log as the `v5_verifier` event).
"""The verifier agent (docs/superpowers/specs/2026-12-02-crs-v5-lenient-rules-plan.md, sections 3, 4 and 13)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

#: bumped whenever the prompt, the tool or the way a verdict is combined changes: a cached verdict is keyed by it
VERIFIER_VERSION = "crs-v5-verifier/1"

# --------------------------------------------------------------------------- the budget

#: the per-file model budget (owner, 2026-12-02): $2 for a small single-body part, up to $5 for a large multi-body one
BUDGET_MIN_USD = 2.0
BUDGET_MAX_USD = 5.0
#: kept back from the repair search so the verifier always has room for its one call
VERIFIER_RESERVE_USD = 0.60
#: the verifier's output allowance. With `MAX_SITES` close-up pairs and the whole views, one call's reservation on the
#: dearest CRS route ($10 / $50 per 1M) stays under the reserve (pinned by a test)
VERIFIER_MAX_OUTPUT_TOKENS = 2000
#: complexity anchors: at or above each of these the part counts as fully complex on that axis
BODIES_FULL = 16
FACES_FLOOR = 50
FACES_FULL = 2000
DEFECTS_FULL = 20
#: how much bodies, faces and defects each weigh in the complexity score
WEIGHTS = (0.4, 0.3, 0.3)


def _unit(x: float) -> float:
    return 0.0 if not math.isfinite(x) else max(0.0, min(1.0, x))


def complexity(*, bodies: int | None, faces: int | None, defects: int | None) -> float:
    """The part's complexity in [0, 1]: bodies, faces and defects, each scaled between its floor and its anchor (log
    scale for faces), weighted by `WEIGHTS`. An unknown count weighs as the simplest part."""
    b = _unit(((bodies or 1) - 1) / (BODIES_FULL - 1))
    f = _unit(math.log((max(faces or 0, FACES_FLOOR)) / FACES_FLOOR) / math.log(FACES_FULL / FACES_FLOOR))
    d = _unit(((defects or 1) - 1) / (DEFECTS_FULL - 1))
    wb, wf, wd = WEIGHTS
    return wb * b + wf * f + wd * d


def file_budget_usd(*, bodies: int | None, faces: int | None, defects: int | None,
                    ceiling_usd: float = BUDGET_MAX_USD) -> float:
    """The file's model budget in USD: $2 for a small single-body part, rising with complexity to $5, never above
    `ceiling_usd` (the product's `CRS_V5_FILE_USD_CAP`, itself under `proposer.FILE_USD_CEILING`)."""
    raw = BUDGET_MIN_USD + (BUDGET_MAX_USD - BUDGET_MIN_USD) * complexity(bodies=bodies, faces=faces, defects=defects)
    return round(min(raw, float(ceiling_usd)), 2)


def search_cap_usd(budget_usd: float) -> float:
    """What the repair search may spend of `budget_usd`: all of it but the verifier's reserve (half the budget at most,
    for a budget an operator lowered below $1)."""
    return round(budget_usd - min(VERIFIER_RESERVE_USD, budget_usd / 2.0), 4)


def defect_count(verdict: Any) -> int:
    """How many problems the input verdict shows: layer 1's hard findings plus the panel members that fail."""
    valid = getattr(verdict, "valid", None)
    hard = len(getattr(valid, "hard", None) or ())
    panel = sum(1 for m in getattr(verdict, "panel", None) or () if getattr(m, "status", None) != "pass")
    return hard + panel


# --------------------------------------------------------------------------- inputs

METRIC_STATUSES = ("pass", "fail", "unreliable")


@dataclass(frozen=True)
class MetricRow:
    """One same-part metric: `status` pass | fail | unreliable, and why."""

    name: str
    status: str
    reason: str = ""
    value: Any = None


def _status(raw: Any) -> str:
    s = str(getattr(raw, "value", raw) or "").strip().lower()
    return s if s in METRIC_STATUSES else "unreliable"


def same_part_row(same_part: Any) -> dict[str, Any]:
    """PR C's `SamePartResult` as its JSON row (`SamePartResult.row()`: verdict, metrics with their `reasons`, removed
    sites, removed area), whatever shape it came in: the result, its row, or the plan's `(verdict, reasons)` pair.
    None or something unreadable is {} - every metric unreliable, the verifier decides."""
    if same_part is None:
        return {}
    if isinstance(same_part, tuple) and len(same_part) == 2 and not hasattr(same_part, "verdict"):
        verdict, reasons = same_part
        return {"verdict": verdict, "metrics": [{"name": "same_part", "status": verdict,
                                                 "reasons": [str(r) for r in reasons or ()]}]}
    if isinstance(same_part, Mapping):
        return dict(same_part)
    row = getattr(same_part, "row", None)
    if callable(row):
        try:
            got = row()
            if isinstance(got, Mapping):
                return dict(got)
        except Exception:  # noqa: BLE001 - an unreadable result is "unreliable", never a crash
            pass
    return {"verdict": getattr(same_part, "verdict", None), "metrics": [
        {"name": getattr(m, "name", ""), "status": getattr(m, "status", None),
         "reasons": list(getattr(m, "reasons", None) or ()), "value": getattr(m, "value", None)}
        for m in getattr(same_part, "metrics", None) or ()]}


def metric_rows(same_part: Any) -> tuple[str, tuple[MetricRow, ...]]:
    """(overall verdict, one row per metric) from PR C's metric check (see `same_part_row`)."""
    row = same_part_row(same_part)
    if not row:
        return "unreliable", ()
    rows: list[MetricRow] = []
    for m in row.get("metrics") or ():
        if not isinstance(m, Mapping):
            continue
        reasons = m.get("reasons")
        reason = "; ".join(str(r) for r in reasons) if isinstance(reasons, (list, tuple)) else str(
            m.get("reason") or "")
        value = m.get("value")
        rows.append(MetricRow(name=str(m.get("name") or ""), status=_status(m.get("status")), reason=reason[:300],
                              value={str(k): _plain_value(v) for k, v in value.items()}
                              if isinstance(value, Mapping) else _plain_value(value)))
    return _status(row.get("verdict")), tuple(rows)


def _plain_value(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return round(v, 6) if math.isfinite(v) else str(v)
    return str(v)[:120]


@dataclass(frozen=True)
class Site:
    """One repaired defect site: what was wrong, what was done there, and how much it changed."""

    id: str
    defect_class: str
    op: str
    params: tuple[dict, ...] = ()
    deviation_mm: float | None = None
    volume_change: float | None = None
    points: tuple[tuple[float, float, float], ...] = ()
    entities: tuple[str, ...] = ()

    def brief(self) -> dict[str, Any]:
        return {"site": self.id, "defect_class": self.defect_class, "op": self.op,
                "params": [_short_params(p) for p in self.params][:4],
                "moved_up_to_mm": None if self.deviation_mm is None else round(self.deviation_mm, 4),
                "volume_change": None if self.volume_change is None else round(self.volume_change, 5),
                "where_mm": [list(p) for p in self.points[:3]], "entities": list(self.entities[:12])}


def _short_params(p: Any) -> dict[str, Any]:
    if not isinstance(p, Mapping):
        return {}
    out: dict[str, Any] = {}
    for k, v in list(p.items())[:12]:
        if isinstance(v, (list, tuple)):
            out[str(k)] = list(v[:8]) + ([f"...{len(v) - 8} more"] if len(v) > 8 else [])
        else:
            out[str(k)] = _plain_value(v)
    return out


#: the most sites shown: each is a before/after close-up pair, and the pictures are most of a call's cost
MAX_SITES = 6


def _diff_matches(diff: Any, op: str, params: Any) -> bool:
    if str(getattr(diff, "op", "")) != op:
        return False
    have = getattr(diff, "params", None)
    if not isinstance(params, Mapping) or not params or not isinstance(have, Mapping):
        return True
    return all(have.get(k) == v for k, v in params.items() if k in have)


def _in_lineage(op: str, params: Sequence[Any], diffs: Sequence[Any] | None) -> bool:
    """Whether the delivered lineage (`Workspace.history`) holds this candidate's edits. A candidate of several
    operations names them joined by `+` (`sew_gap+make_volume`) with one parameter dict each; the history records
    each operation on its own, so every one must be found, in order. None: no lineage given (everything counts)."""
    if diffs is None:
        return True
    ops = [o for o in op.split("+") if o]
    at = 0
    for i, name in enumerate(ops):
        want = params[i] if i < len(params) else None
        while at < len(diffs) and not _diff_matches(diffs[at], name, want):
            at += 1
        if at >= len(diffs):
            return False
        at += 1
    return bool(ops)


def sites_from(matches: Iterable[Any], history: Iterable[Mapping[str, Any]] = (),
               diffs: Sequence[Any] | None = None) -> tuple[Site, ...]:
    """The repaired sites of the delivered part: every tournament candidate that WON (one per defect it repaired)
    AND whose edit is in the delivered lineage `diffs` (a broader repair may have won from an earlier start, leaving
    a tournament's edit out of the delivered file), located by the latest diagnosis of its defect, at most
    `MAX_SITES`."""
    where: dict[str, Any] = {}
    for entry in history:
        d = entry.get("defect") if isinstance(entry, Mapping) else None
        if d is not None:
            where[str(getattr(d, "id", ""))] = d
    out: list[Site] = []
    seen: set[str] = set()
    for m in matches:
        if getattr(m, "result", None) != "won" or not _in_lineage(
                str(getattr(m, "op", "") or ""), list(getattr(m, "params", None) or ()), diffs):
            continue
        did = str(getattr(m, "defect_id", ""))
        key = f"{did}|{getattr(m, 'op', '')}"
        if key in seen:
            continue
        seen.add(key)
        d = where.get(did)
        pts = tuple(tuple(float(c) for c in p)[:3] for p in (getattr(d, "xyz", ()) or ())[:3]) if d else ()
        ents = tuple(str(e) for e in (getattr(d, "entities", ()) or ())) if d else ()
        out.append(Site(id=f"S{len(out) + 1}", defect_class=str(getattr(m, "defect_class", "") or ""),
                        op=str(getattr(m, "op", "") or ""), params=tuple(getattr(m, "params", None) or ()),
                        deviation_mm=_opt(getattr(m, "deviation_mm", None)),
                        volume_change=_opt(getattr(m, "volume_change", None)),
                        points=tuple((p[0], p[1], p[2]) for p in pts if len(p) == 3), entities=ents))
        if len(out) >= MAX_SITES:
            break
    return tuple(out)


def problem_words(history: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    """The plain words for each kind of problem the loop found (`result.type_words`), first seen first."""
    from meshpipeline.cad.repair_v5.result import type_words

    out: list[str] = []
    for entry in history:
        d = entry.get("defect") if isinstance(entry, Mapping) else None
        w = type_words(getattr(d, "cls", None)) if d is not None else ""
        if w and w not in out:
            out.append(w)
    return tuple(out)


def edits_from(diffs: Iterable[Any], limit: int = 40) -> tuple[dict[str, Any], ...]:
    """Every edit on the delivered part's lineage (its workspace `history`), short: the op, its parameters and how
    many entities it removed. Context for edits no tournament made (the broader repair's)."""
    out = []
    for d in list(diffs)[:limit]:
        out.append({"op": str(getattr(d, "op", "")), "params": _short_params(getattr(d, "params", None)),
                    "removed": len(getattr(d, "removed", None) or ())})
    return tuple(out)


def _opt(x: Any) -> float | None:
    try:
        f = None if x is None else float(x)
    except (TypeError, ValueError):
        return None
    return f if f is not None and math.isfinite(f) else None


def repaired_sites(sites: Sequence[Site], *, pad_mm: float = 1.0) -> list[Any]:
    """PR D1's `site_renders.RepairedSite` for each site, framed on a box around its diagnosed points (padded by
    `pad_mm`). Never by face ids: a stable id minted after a split or merge is not an index into the input, so a site
    with no point is left to the renderer's `skipped_sites` rather than framed on the wrong face."""
    from meshpipeline.cad.repair_v4.site_renders import RepairedSite

    out = []
    for s in sites:
        bbox = None
        if s.points:
            xs, ys, zs = zip(*s.points, strict=True)
            bbox = (min(xs) - pad_mm, min(ys) - pad_mm, min(zs) - pad_mm,
                    max(xs) + pad_mm, max(ys) + pad_mm, max(zs) + pad_mm)
        out.append(RepairedSite(s.id, defect_class=s.defect_class, op=s.op, bbox=bbox))
    return out


#: the whole-part views shown, before and after each: with `MAX_SITES` pairs this keeps a call inside the reserve
MAX_WHOLE_VIEWS = 3


def images_of(renders: Any) -> list[Any]:
    """The labelled `ModelImage`s of PR D1's `SiteRenders`: each site's before and after close-up, then the first
    `MAX_WHOLE_VIEWS` whole-part views before and after. [] when nothing was drawn."""
    if renders is None or not getattr(renders, "ok", False):
        return []
    try:
        from meshpipeline.cad.repair_v4.model_route import ModelImage

        out = list(renders.model_images(whole=False))[:2 * MAX_SITES]
        for view in list(getattr(renders, "whole", ()) or ())[:MAX_WHOLE_VIEWS]:
            for side, png in (("before", view.before_png), ("after", view.after_png)):
                if png:
                    out.append(ModelImage(png, "auto", f"whole part, {view.name} view, {side} the repair"))
        return out
    except Exception:  # noqa: BLE001 - no pictures: no model call, the metrics decide
        return []


@dataclass(frozen=True)
class VerifierInputs:
    """Everything the verifier is shown, targeted per site; the whole-part views and global metrics are context."""

    output_key: str
    mesh_valid: bool
    metric_verdict: str
    metrics: tuple[MetricRow, ...] = ()
    sites: tuple[Site, ...] = ()
    edits: tuple[dict[str, Any], ...] = ()
    global_metrics: Mapping[str, Any] = field(default_factory=dict)
    #: PR D1's `site_renders.SiteRenders` (None: nothing drawn)
    renders: Any = None
    #: the problems the customer was told about, in their plain words (for the summary's fallback)
    problem_words: tuple[str, ...] = ()


# --------------------------------------------------------------------------- the model call

_SYSTEM = """You are the final check of an automatic CAD repair service. A customer uploaded a CAD part that could \
not be meshed; the service edited its geometry so it can be. Repairs that remove small fillets, slivers, notches and \
fins, merge or reshape faces, and fuse overlapping bodies are NORMAL and expected. Your job is to decide whether the \
repaired output is still the customer's part: would the engineer who designed it accept it as the same design, with \
only the local edits a mesh needs?

You see, for each repaired site, a close-up of the region before and after, the problem found there, the repair \
applied with its parameters, and how much that site changed. You also see whole-part views and the automatic \
same-part metrics. The metrics are often UNRELIABLE (volume on broken or open input, bounding boxes moved by fusing, \
body counts changed by intended joins, face counts that swing with merges); each says whether it passed, failed or is \
unreliable, and why. Your judgment WINS over the metrics: you may accept a part a metric failed, or reject a part \
every metric passed. Judge from the images first.

Answer by calling judge_repair exactly once:
- same_part: your verdict for the whole part; confidence in [0, 1].
- sites: one entry per site id, same_part and a one-sentence reason.
- reasons: the few facts your verdict rests on. relied_on / overrode: the metric names you agreed with / overruled.
- customer_summary: ONE short paragraph (2 to 4 sentences) for the customer, in plain words: what changed on their \
part and why it is still their part (or, when it is not, that some changes may be significant and they should check \
it). Never name a metric, a threshold or percentage limit, a repair operation's internal name, a file path, a \
software tool, or any model or AI. Do not list every feature."""

VERDICT_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "judge_repair",
        "description": "The verdict on the repaired part.",
        "parameters": {
            "type": "object",
            "properties": {
                "same_part": {"type": "boolean"},
                "confidence": {"type": "number"},
                "sites": {"type": "array", "items": {
                    "type": "object",
                    "properties": {"id": {"type": "string"}, "same_part": {"type": "boolean"},
                                   "reason": {"type": "string"}},
                    "required": ["id", "same_part", "reason"], "additionalProperties": False}},
                "reasons": {"type": "array", "items": {"type": "string"}},
                "relied_on": {"type": "array", "items": {"type": "string"}},
                "overrode": {"type": "array", "items": {"type": "string"}},
                "customer_summary": {"type": "string"},
            },
            "required": ["same_part", "confidence", "sites", "reasons", "relied_on", "overrode", "customer_summary"],
            "additionalProperties": False,
        },
    },
}


def messages_for(inputs: VerifierInputs) -> list[dict[str, Any]]:
    """The one conversation: the system turn and the brief (sites, metrics, edits, global metrics). The pictures ride
    on the call's `images=` (each site's before and after, then the whole views, each labelled), appended to the
    user turn by `model_route.metered_call`."""
    brief = {"sites": [s.brief() for s in inputs.sites],
             "metric_verdict": inputs.metric_verdict,
             "metrics": [{"name": m.name, "status": m.status, "reason": m.reason, "value": m.value}
                         for m in inputs.metrics],
             "all_edits": list(inputs.edits),
             "global_metrics": dict(inputs.global_metrics)}
    text = ("The repair:\n" + json.dumps(brief, default=str, separators=(",", ":"))
            + "\n\nThe pictures follow, each labelled with its site (S1, S2, ...) and side (before / after).")
    return [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": [{"type": "text", "text": text}]}]


REASON_CHARS = 300


@dataclass(frozen=True)
class SiteJudgment:
    id: str
    same_part: bool
    reason: str


@dataclass(frozen=True)
class VerifierVerdict:
    """The model's answer, as cached and logged (internal: it may name metrics, ops and the model)."""

    same_part: bool
    confidence: float
    sites: tuple[SiteJudgment, ...]
    reasons: tuple[str, ...]
    relied_on: tuple[str, ...]
    overrode: tuple[str, ...]
    customer_summary: str
    model: str = ""
    cost_usd: float = 0.0
    version: str = VERIFIER_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> VerifierVerdict:
        return cls(same_part=bool(d["same_part"]), confidence=float(d.get("confidence") or 0.0),
                   sites=tuple(SiteJudgment(id=str(s["id"]), same_part=bool(s["same_part"]),
                                            reason=str(s.get("reason") or "")) for s in d.get("sites") or ()),
                   reasons=tuple(str(r) for r in d.get("reasons") or ()),
                   relied_on=tuple(str(r) for r in d.get("relied_on") or ()),
                   overrode=tuple(str(r) for r in d.get("overrode") or ()),
                   customer_summary=str(d.get("customer_summary") or ""), model=str(d.get("model") or ""),
                   cost_usd=float(d.get("cost_usd") or 0.0), version=str(d.get("version") or VERIFIER_VERSION))


def parse_reply(reply: Any) -> VerifierVerdict | str:
    """The verdict from the model's reply, or why there is none (in words)."""
    if getattr(reply, "failure_marker", None):
        return f"provider failure: {reply.failure_marker}"
    calls = [c for c in getattr(reply, "tool_calls", None) or () if getattr(c, "name", None) == "judge_repair"]
    if not calls:
        return "the model did not call judge_repair"
    try:
        args = json.loads(calls[0].arguments)
    except (ValueError, TypeError, AttributeError):
        return "the model's arguments were not JSON"
    if not isinstance(args, dict) or not isinstance(args.get("same_part"), bool):
        return "the model's answer has no same_part verdict"
    try:
        conf = float(args.get("confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    sites = tuple(SiteJudgment(id=str(s.get("id")), same_part=bool(s.get("same_part")),
                               reason=str(s.get("reason") or "")[:REASON_CHARS])
                  for s in args.get("sites") or () if isinstance(s, dict))

    def strs(key: str) -> tuple[str, ...]:
        v = args.get(key) or ()
        return tuple(str(x)[:REASON_CHARS] for x in v if x is not None)[:12] if isinstance(v, list) else ()

    return VerifierVerdict(same_part=bool(args["same_part"]), confidence=_unit(conf), sites=sites,
                           reasons=strs("reasons"), relied_on=strs("relied_on"), overrode=strs("overrode"),
                           customer_summary=str(args.get("customer_summary") or ""))


# --------------------------------------------------------------------------- the customer paragraph

SUMMARY_MAX_CHARS = 900
#: words the customer paragraph may never contain, on top of `result.is_plain` (internal words, paths, snake_case
#: keys, meshers, models): the metrics, the checks and anything that says how the judgment was made
CUSTOMER_FORBIDDEN = (
    "metric", "metrics", "threshold", "tolerance", "volume ratio", "union volume", "bbox", "bounding box",
    "body count", "faithful", "deviation", "max_dev", "unreliable", "verifier", "verdict", "confidence", "model",
    "ai", "a.i.", "llm", "gpt", "openai", "anthropic", "claude", "gemini", "prompt", "panel", "mesher", "meshers",
    "gmsh", "netgen", "tetgen", "ansys", "brep", "b-rep", "step file", "op", "ops", "heat", "tournament", "ladder",
)
_PERCENT = re.compile(r"\d\s*%|\bper ?cent\b", re.I)


def _forbidden_re(extra: Iterable[str]) -> re.Pattern[str]:
    terms = set(CUSTOMER_FORBIDDEN)
    for t in extra:
        t = str(t or "").strip().lower()
        if len(t) >= 3:
            terms.add(t)
            terms.add(t.replace("_", " "))
    alts = "|".join(sorted((re.escape(t) for t in terms if t), key=len, reverse=True))
    return re.compile(rf"(?<![\w-])(?:{alts})(?![\w-])", re.I)


def customer_problems(text: str, *, internal_terms: Iterable[str] = ()) -> list[str]:
    """Why `text` may not reach the customer (empty when it may): not one paragraph of plain words, too long, or
    naming a metric, threshold, op, path or model."""
    from meshpipeline.cad.repair_v5.result import is_plain

    out: list[str] = []
    line = " ".join(str(text or "").split())
    if not line:
        return ["empty"]
    if len(line) > SUMMARY_MAX_CHARS:
        out.append("too long")
    if not is_plain(line):
        out.append("internal words")
    hit = _forbidden_re(internal_terms).search(line)
    if hit:
        out.append(f"names {hit.group(0)!r}")
    if _PERCENT.search(line):
        out.append("a percentage")
    return out


def fallback_summary(*, same_part: bool, problem_words: Sequence[str]) -> str:
    """The paragraph when the model's is missing or not plain: built from the problem types the customer already
    reads, and nothing else."""
    kinds = list(dict.fromkeys(w for w in problem_words if w))[:4]
    found = (f"We repaired the problems found on your part ({', '.join(kinds)}) so that it can be meshed."
             if kinds else "We repaired the problems found on your part so that it can be meshed.")
    if same_part:
        return (found + " The changes are small, local edits where the problems were; the overall shape, size and "
                "design of your part are unchanged.")
    return (found + " Some of the changes may be significant, so please check the repaired part against your design "
            "before you use it.")


def customer_text(raw: str, *, same_part: bool, problem_words: Sequence[str] = (),
                  internal_terms: Iterable[str] = ()) -> str:
    """The one paragraph the customer reads: the model's, as one paragraph, if it is plain; else the fallback."""
    line = " ".join(str(raw or "").split())
    terms = list(internal_terms)
    if not customer_problems(line, internal_terms=terms):
        return line
    fb = fallback_summary(same_part=same_part, problem_words=problem_words)
    return fb if not customer_problems(fb, internal_terms=terms) else fallback_summary(same_part=same_part,
                                                                                      problem_words=())


# --------------------------------------------------------------------------- the cache


class VerdictCache(Protocol):
    def get(self, key: str) -> dict[str, Any] | None: ...

    def put(self, key: str, value: dict[str, Any]) -> None: ...


class MemoryVerdictCache:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        got = self.rows.get(key)
        return dict(got) if got is not None else None

    def put(self, key: str, value: dict[str, Any]) -> None:
        self.rows[key] = dict(value)


class FileVerdictCache:
    """One JSON file per key under `root`. Never raises: a cache that cannot be read or written is a miss."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        return self.root / (hashlib.sha256(key.encode()).hexdigest() + ".json")

    def get(self, key: str) -> dict[str, Any] | None:
        try:
            got = json.loads(self._path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return got if isinstance(got, dict) and got.get("key") == key else None

    def put(self, key: str, value: dict[str, Any]) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = self._path(key).with_suffix(".tmp")
            tmp.write_text(json.dumps({**value, "key": key}, default=str), encoding="utf-8")
            tmp.replace(self._path(key))
        except OSError:
            pass


def default_cache() -> FileVerdictCache:
    """The process's cache: a directory under the temp dir, so a rerun on the same machine reuses its verdicts."""
    return FileVerdictCache(Path(tempfile.gettempdir()) / "crs-v5-verifier-cache")


#: the STEP header's FILE_NAME carries the write time, so two writes of the same geometry differ there only
_FILE_NAME = re.compile(rb"FILE_NAME\s*\(.*?\)\s*;", re.S)


def output_key(step_path: str | Path, version: str = VERIFIER_VERSION) -> str:
    """The cache key of a delivered output: the STEP's sha256 (its header's write time blanked) and the verifier
    version (plan section 13: "keyed by the output STEP hash plus the verifier version")."""
    data = Path(step_path).read_bytes()
    head, sep, body = data.partition(b"ENDSEC;")
    data = _FILE_NAME.sub(b"FILE_NAME();", head, count=1) + sep + body
    return f"{hashlib.sha256(data).hexdigest()}:{version}"


# --------------------------------------------------------------------------- the final judgment

#: the `decided_by` values
BY_VERIFIER, BY_METRICS = "verifier", "metrics"
#: the `override` values: the verifier accepted a part the metrics failed / rejected a part they passed
RESCUE, VETO = "rescue", "veto"


@dataclass(frozen=True)
class Judgment:
    """The final word on one delivered output: whether it is the same part, whether it counts as REPAIRED (mesh-valid
    AND the same part: the only hard floor is a mesh-invalid output), who decided, and what the customer reads."""

    same_part: bool
    repaired: bool
    decided_by: str
    override: str | None
    metric_verdict: str
    mesh_valid: bool
    customer_summary: str
    metrics: tuple[MetricRow, ...] = ()
    verdict: VerifierVerdict | None = None
    error: str | None = None
    cached: bool = False
    output_key: str = ""

    @property
    def changes_significant(self) -> bool:
        """Deliver with the "changes may be significant" flag (owner, 2026-12-02 decision 5)."""
        return not self.same_part

    def row(self) -> dict[str, Any]:
        """The internal record (run log, admin trace, eval row): everything, model and cost included."""
        v = self.verdict
        return {"version": VERIFIER_VERSION, "same_part": self.same_part, "repaired": self.repaired,
                "verdict": "same_part" if self.same_part else "not_same_part",
                "rescued": self.override == RESCUE, "vetoed": self.override == VETO,
                "confidence": round(v.confidence, 3) if v is not None else None,
                "cost_usd": round(v.cost_usd, 5) if v is not None and not self.cached else 0.0,
                "decided_by": self.decided_by, "override": self.override, "metric_verdict": self.metric_verdict,
                "mesh_valid": self.mesh_valid, "changes_significant": self.changes_significant,
                "metrics": [asdict(m) for m in self.metrics],
                "verifier": None if v is None else {
                    "same_part": v.same_part, "confidence": round(v.confidence, 3),
                    "sites": [asdict(s) for s in v.sites], "reasons": list(v.reasons),
                    "relied_on": list(v.relied_on), "overrode": list(v.overrode), "model": v.model,
                    "cost_usd": round(v.cost_usd, 5), "model_summary": v.customer_summary},
                "error": self.error, "cached": self.cached, "output_key": self.output_key,
                "customer_summary": self.customer_summary}


def combine(*, metric_verdict: str, mesh_valid: bool, verdict: VerifierVerdict | None) -> tuple[bool, bool, str,
                                                                                                    str | None]:
    """(same_part, repaired, decided_by, override). The verifier's verdict wins when there is one; without it the
    metrics decide, and only an outright pass is the same part. A mesh-invalid output is never repaired and is never
    called rescued, whatever the verifier says.

    AN UNRELIABLE METRIC VERDICT IS THE VERIFIER'S TO SETTLE (owner, 2026-12-04): it is no longer provisional. The
    verifier's "same part" on a metric verdict that did not pass (fail OR unreliable) is a RESCUE (repaired); its "not
    the same part" on one that did not fail (pass OR unreliable) is a VETO (not repaired)."""
    if verdict is not None:
        same, by = verdict.same_part, BY_VERIFIER
        override = (RESCUE if same and metric_verdict != "pass" else VETO if not same and metric_verdict != "fail"
                    else None)
    else:
        same, by, override = metric_verdict == "pass", BY_METRICS, None
    if not mesh_valid:
        override = None if override == RESCUE else override
    return same, bool(mesh_valid and same), by, override


ModelCall = Callable[..., Any]


def verify(inputs: VerifierInputs, *, call: ModelCall | None, route: str, cache: VerdictCache | None = None,
           job_id: str = "", timeout_s: float | None = None) -> Judgment:
    """The verifier's judgment of one delivered output. NEVER RAISES.

    A cached verdict for the same output and verifier version is reused at no cost. Otherwise ONE call is made through
    `call` (`model_route.metered_call(ledger, file_id, budget, kind="v5_verifier", ...)`), with the site images - the
    owner ruled out a text-only verdict, so with no image the call is not made and the metrics decide. `timeout_s`
    bounds the call (the file's remaining time): a call cut there is released unbilled and the metrics decide."""
    terms = [*(s.op for s in inputs.sites), *(e.get("op", "") for e in inputs.edits),
             *(s.defect_class for s in inputs.sites), *(m.name for m in inputs.metrics)]
    verdict: VerifierVerdict | None = None
    error: str | None = None
    cached = False
    hit = cache.get(inputs.output_key) if cache is not None and inputs.output_key else None
    if hit is not None and hit.get("version") == VERIFIER_VERSION:
        try:
            verdict, cached = VerifierVerdict.from_dict(hit), True
        except (KeyError, TypeError, ValueError):
            verdict = None
    if verdict is None:
        if call is None or not route:
            error = "no model route"
        elif not (images := images_of(inputs.renders)):
            why = getattr(inputs.renders, "error", None)
            error = "no renders of the repaired sites (no text-only verdict)" + (f": {why}" if why else "")
        else:
            try:
                sent = call(messages_for(inputs), [VERDICT_TOOL], route=route, job_id=job_id, images=images,
                            tool_choice="required", cache_key="v5_verifier")
                priced = asyncio.run(sent if timeout_s is None else asyncio.wait_for(sent, timeout=max(1.0, timeout_s)))
                got = parse_reply(priced.reply)
                if isinstance(got, str):
                    error = got
                else:
                    verdict = VerifierVerdict(**{**asdict(got), "sites": got.sites,
                                                 "reasons": got.reasons, "relied_on": got.relied_on,
                                                 "overrode": got.overrode,
                                                 "model": str(getattr(priced, "model", "") or ""),
                                                 "cost_usd": float(getattr(priced, "cost_usd", 0.0) or 0.0)})
                    if cache is not None and inputs.output_key:
                        cache.put(inputs.output_key, verdict.to_dict())
            except Exception as exc:  # noqa: BLE001 - LedgerRefused, provider errors, timeouts: the metrics decide
                error = f"{type(exc).__name__}: {exc}"[:REASON_CHARS]
    same, repaired, by, override = combine(metric_verdict=inputs.metric_verdict, mesh_valid=inputs.mesh_valid,
                                           verdict=verdict)
    summary = customer_text(verdict.customer_summary if verdict is not None else "", same_part=same,
                            problem_words=inputs.problem_words, internal_terms=terms)
    return Judgment(same_part=same, repaired=repaired, decided_by=by, override=override,
                    metric_verdict=inputs.metric_verdict, mesh_valid=inputs.mesh_valid, customer_summary=summary,
                    metrics=inputs.metrics, verdict=verdict, error=error, cached=cached,
                    output_key=inputs.output_key)


# --------------------------------------------------------------------------- the metrics and the pictures


def same_part_check(faithful: Any, loss: Any, history: Any, *, part_diag_mm: float | None = None) -> Any:
    """The metric check (`repair_v4.verdict.same_part.same_part`) on the delivered output, or None when it raised (a
    metric check that fails is "unreliable" for the verifier, never a crash at delivery)."""
    from meshpipeline.cad.repair_v4.verdict.same_part import same_part

    try:
        return same_part(faithful, loss, list(history or ()), part_diag_mm=part_diag_mm)
    except Exception:  # noqa: BLE001
        return None


#: the wall for drawing every site and whole view of one delivered file
RENDER_BUDGET_S = 120.0
#: the renders' share of the time the file has left for the verifier (the call gets the rest)
RENDER_SHARE = 0.4
#: with less than this left on the file's wall, the verifier draws nothing and calls nothing
MIN_TIME_S = 30.0


def render(input_path: str, output_path: str, sites: Sequence[Site], *,
           budget_s: float = RENDER_BUDGET_S) -> Any:
    """PR D1's `render_sites` on the input and the delivered output (STEP or BREP paths). Never raises: a failure is
    a `SiteRenders` with `ok=False`, and the verifier then does not call the model."""
    from meshpipeline.cad.repair_v4.site_renders import SiteRenders, render_sites

    try:
        return render_sites(input_path, output_path, repaired_sites(sites), budget_s=budget_s)
    except Exception as exc:  # noqa: BLE001
        return SiteRenders(ok=False, error=f"{type(exc).__name__}: {exc}"[:REASON_CHARS])


def global_metrics(faithful: Any, loss: Any) -> dict[str, Any]:
    """The whole-part numbers shown as context: layer 3's ratios and counts and the loss measurement."""
    out: dict[str, Any] = {}
    for k in ("max_dev_mm", "volume_ratio", "area_ratio", "bbox_ratio", "bodies_before", "bodies_after"):
        v = getattr(faithful, k, None)
        if v is not None:
            out[k] = _plain_value(v)
    row = getattr(loss, "row", None)
    if callable(row):
        try:
            out["loss"] = {k: _plain_value(v) for k, v in dict(row()).items()}
        except Exception:  # noqa: BLE001
            pass
    return out


def part_counts(ws: Any) -> tuple[int, int]:
    """(faces, bodies) of a workspace, from its stable ids (`F<k>`, `B<k>`)."""
    names = [str(sid) for sid in (getattr(ws, "ids", None) or ())]
    return sum(n.startswith("F") for n in names), sum(n.startswith("B") for n in names)


def judge_delivery(*, input_path: str, output_path: str, delivered: Any, out_v: Any, loss: Any,
                   matches: Iterable[Any], history: Iterable[Mapping[str, Any]], ledger: Any, file_id: str,
                   budget_usd: float, route: str | None, job_id: str = "", cache: VerdictCache | None = None,
                   render_fn: Callable[..., Any] | None = None, call: ModelCall | None = None,
                   time_left_s: float | None = None, same_part_result: Any = None) -> Judgment | None:
    """The whole delivery step, shared by the product engine and the eval's v5 arm: the metric check on the delivered
    output, its repaired sites and their renders, then ONE metered verifier call on the file's ledger (at the full
    `budget_usd`, so it reaches the reserve the search left), logged as the `v5_verifier` event.

    `output_path` is the delivered STEP (the product) or BREP (the eval); its bytes key the cache. `render_fn` and
    `call` are for tests. `time_left_s` is what the file's wall has left for this step: the renders get a share of it
    and the call the rest, and with under `MIN_TIME_S` left nothing is drawn or sent (the metrics decide). A cached
    verdict is looked up BEFORE anything is drawn. NEVER RAISES: anything unexpected is logged as
    `v5_verifier_failed` and returns None, and the delivery goes ahead on the metrics."""
    import time

    t0 = time.monotonic()
    from meshpipeline.cad.repair_v5 import events as EV

    try:
        EV.enter("verify", **EV.NO_DEFECT)
        history = list(history)
        faithful = getattr(out_v, "faithful", None)
        diffs = list(getattr(delivered, "history", None) or ())
        sp = (same_part_result if same_part_result is not None
              else same_part_check(faithful, loss, diffs, part_diag_mm=getattr(delivered, "part_diag_mm", None)))
        metric_verdict, metrics = metric_rows(sp)
        sites = sites_from(matches, history, diffs)
        key = output_key(output_path)
        cache = cache if cache is not None else default_cache()
        hit = cache.get(key)
        fresh = hit is None or hit.get("version") != VERIFIER_VERSION
        renders: Any = None
        if fresh and (time_left_s is None or time_left_s >= MIN_TIME_S):
            budget_s = RENDER_BUDGET_S if time_left_s is None else min(RENDER_BUDGET_S, RENDER_SHARE * time_left_s)
            renders = (render_fn or render)(input_path, output_path, sites, budget_s=budget_s)
        elif fresh:
            from meshpipeline.cad.repair_v4.site_renders import SiteRenders

            renders = SiteRenders(ok=False, error=f"under {MIN_TIME_S:.0f} s of the file's wall left")
        inputs = VerifierInputs(
            output_key=key, mesh_valid=bool(getattr(out_v, "clean", False)),
            metric_verdict=metric_verdict, metrics=metrics, sites=sites, edits=edits_from(diffs),
            global_metrics={**global_metrics(faithful, loss),
                            "removed_sites": list(same_part_row(sp).get("sites") or [])[:20]},
            renders=renders, problem_words=problem_words(history))
        if call is None and route:
            from meshpipeline.cad.repair_v4.model_route import metered_call

            call = metered_call(ledger, file_id, budget_usd, kind="v5_verifier",
                                max_output_tokens=VERIFIER_MAX_OUTPUT_TOKENS)
        left = None if time_left_s is None else time_left_s - (time.monotonic() - t0)
        if left is not None and left < 1.0 and fresh:
            call = None      # no time for the call: the metrics decide, and the run log says so
        judgment = verify(inputs, call=call, route=route or "", cache=cache, job_id=job_id, timeout_s=left)
        EV.emit("v5_verifier", severity="INFO" if judgment.same_part and judgment.error is None else "WARNING",
                **judgment.row())
        return judgment
    except Exception as exc:  # noqa: BLE001 - the verifier never costs the customer their repaired part
        EV.failure("v5_verifier_failed", exc, severity="WARNING")
        return None


__all__ = ["BUDGET_MAX_USD", "BUDGET_MIN_USD", "BY_METRICS", "BY_VERIFIER", "CUSTOMER_FORBIDDEN", "FileVerdictCache",
           "Judgment", "MemoryVerdictCache", "MetricRow", "RESCUE", "Site", "SiteJudgment", "VERDICT_TOOL",
           "VERIFIER_RESERVE_USD", "VERIFIER_VERSION", "VETO", "VerdictCache", "VerifierInputs", "VerifierVerdict",
           "combine", "complexity", "customer_problems", "customer_text", "default_cache", "defect_count",
           "edits_from", "fallback_summary", "file_budget_usd", "global_metrics", "images_of", "judge_delivery", "messages_for",
           "metric_rows", "output_key", "parse_reply", "part_counts", "problem_words", "render", "repaired_sites",
           "same_part_check", "same_part_row", "search_cap_usd", "sites_from", "verify"]
