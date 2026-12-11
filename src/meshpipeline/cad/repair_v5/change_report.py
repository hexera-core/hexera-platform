# Responsibility: CHANGE AND REPORT (owner, 2026-12-04): what a delivered CRS output changed, in numbers for the
#                 admin run log and the eval, and in plain lines for the customer's report - which features were
#                 removed, thickened or merged and how big they were, the part's size, volume and body-count deltas,
#                 and the same-part verdict (the verifier's, else the metrics') with its reasons.
# Owns: `build` (the internal record), `plain_lines` / `plain_check` / `plain_reasons` (the customer's words),
#       `OP_KINDS` (which kind of change each repair op is), `outcome_of` (repaired / delivered_with_reported_change).
# Boundaries: no geometry, no kernel, no model. A pure function of what the delivery step already measured: the
#             `verdict.same_part` row (`SamePartResult.row()`), the verifier's `Judgment.row()`, the delivered
#             lineage's op names and layer 3's ratios. Shared by the product engine (repair_v5/engine.py) and the
#             eval (devtools/validation/v4_eval/report.py), so both say the same thing about the same output.
# Collaborates with: repair_v5/engine.py, repair_v5/result.py (`RepairResultV5.changes` / `check`),
#                    pipeline/repair_result.py and render/repair_report.py (the customer's report).
"""What a delivered repair changed, and whether it is still the same part.

THE OWNER'S RULE (2026-12-04): "the AI verifier's verdict should decide yes, and then I think it should make the
change and then report it rather than failing with no changes." A CLEAN output (valid, and it meshes with Hexera) whose
same-part check fails and that the verifier does not rescue is still DELIVERED, with this report saying exactly what
changed; it is counted on its own (`delivered_with_reported_change`), never folded into "repaired".
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

#: the outcomes of a delivered output, as the eval and the run log name them
REPAIRED = "repaired"                                       # clean AND the same part (verifier, else metrics)
DELIVERED_WITH_CHANGE = "delivered_with_reported_change"    # clean, NOT the same part: delivered, change reported
NOT_CLEAN = "not_clean"                                     # delivered, but it does not mesh with Hexera yet
NOTHING_DELIVERED = "nothing_delivered"

#: the kind of change each repair op makes (anything not named is `other`; an op name holding "thicken" thickens)
OP_KINDS: dict[str, str] = {
    "remove_small": "removed_feature", "defeature": "removed_feature", "fragment_drop_small": "removed_feature",
    "remove_duplicate_faces": "removed_feature", "remove_face": "removed_feature",
    "drop_solid": "removed_body", "drop_sheet": "removed_body", "drop_duplicate_body": "removed_body",
    "merge_sliver": "merged", "fuse": "merged", "boolean_by_volume": "merged", "unify_same_domain": "merged",
    "fill_gap": "gap_closed", "fill_loop": "gap_closed", "sew_gap": "gap_closed", "sew": "gap_closed",
    "open_gap": "moved_apart",
    "rebuild_face": "rebuilt", "rebuild_seam": "rebuilt", "rebuild_boundary_edge": "rebuilt",
    "rebuild_edge_as_intersection": "rebuilt", "refit_cluster": "rebuilt", "reapproximate": "rebuilt",
    "resolve_cluster": "rebuilt", "tweak": "rebuilt", "collapse_edge": "rebuilt", "fix_poles": "rebuilt",
}
#: the order kinds are reported in (the ones that change the shape most first)
KIND_ORDER = ("removed_body", "removed_feature", "merged", "thickened", "gap_closed", "moved_apart", "rebuilt",
              "other")
#: how many sizes one kind lists
MAX_SIZES = 10
#: how many of the verifier's reasons the customer reads
MAX_REASONS = 3


def kind_of(op: str) -> str:
    op = str(op or "")
    if "thicken" in op:
        return "thickened"
    if op.startswith("split") or op in ("tighten_tolerances", "to_canonical", "orient_and_close", "make_volume",
                                        "conformalise", "imprint_crossing", "trim_unbounded", "rescale",
                                        "cut_knife", "split_non_manifold"):
        return "bookkeeping"            # no shape change a customer would see: not reported as a change
    return OP_KINDS.get(op, "other")


def _num(x: Any) -> float | None:
    try:
        f = None if x is None or isinstance(x, bool) else float(x)
    except (TypeError, ValueError):
        return None
    return f if f is not None and math.isfinite(f) else None


def _metric(sp: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    return next((m for m in sp.get("metrics") or () if isinstance(m, Mapping) and m.get("name") == name), {})


def final_same_part(sp: Mapping[str, Any] | None, verifier: Mapping[str, Any] | None) -> tuple[bool, str]:
    """(same part?, who decided). The verifier's verdict when it gave one (owner 2026-12-04: it decides, an
    unreliable metric verdict included); else the metrics, where only an outright pass is the same part."""
    v = verifier or {}
    if v.get("decided_by", "verifier") == "verifier":
        if isinstance(v.get("same_part"), bool):
            return bool(v["same_part"]), "verifier"
        verdict = str(v.get("verdict") or "").lower()
        if verdict in ("same_part", "same"):
            return True, "verifier"
        if verdict in ("not_same_part", "not_same"):
            return False, "verifier"
    return str((sp or {}).get("verdict") or "") == "pass", "metrics"


def outcome_of(*, delivered: bool, clean: bool, same_part: bool) -> str:
    if not delivered:
        return NOTHING_DELIVERED
    if not clean:
        return NOT_CLEAN
    return REPAIRED if same_part else DELIVERED_WITH_CHANGE


def _changes(sp: Mapping[str, Any], ops: Sequence[str]) -> list[dict[str, Any]]:
    by_kind: dict[str, dict[str, Any]] = {}

    def slot(kind: str) -> dict[str, Any]:
        return by_kind.setdefault(kind, {"kind": kind, "count": 0, "ops": {}, "sizes_mm": [], "over_limit": 0,
                                         "limit_mm": None, "removed_area_mm2": None})

    sized_ops: dict[str, int] = {}
    for s in sp.get("sites") or ():
        if not isinstance(s, Mapping):
            continue
        op = str(s.get("op") or "")
        kind = "removed_body" if s.get("kind") == "body" else kind_of(op)
        if kind in ("bookkeeping", "other"):
            kind = "removed_feature"         # a sized removal is a removal, whatever op made it
        row = slot(kind)
        row["count"] += 1
        row["ops"][op] = row["ops"].get(op, 0) + 1
        sized_ops[op] = sized_ops.get(op, 0) + 1
        d = _num(s.get("diag_mm"))
        if d is not None:
            row["sizes_mm"].append(round(d, 4))
        a = _num(s.get("area_mm2"))
        if a is not None:
            row["removed_area_mm2"] = round((row["removed_area_mm2"] or 0.0) + a, 4)
        lim = _num(s.get("limit_mm"))
        if lim is not None:
            row["limit_mm"] = round(lim, 4)
        if s.get("status") == "fail":
            row["over_limit"] += 1
    # the lineage's other edits (the sized removals are counted above, once per site)
    seen: dict[str, int] = {}
    for op in ops:
        op = str(op or "")
        seen[op] = seen.get(op, 0) + 1
        if seen[op] <= sized_ops.get(op, 0) or not op:
            continue
        kind = kind_of(op)
        if kind == "bookkeeping":
            continue
        row = slot(kind)
        row["count"] += 1
        row["ops"][op] = row["ops"].get(op, 0) + 1
    out = []
    for kind in KIND_ORDER:
        if kind not in by_kind:
            continue
        row = by_kind[kind]
        sizes = sorted(row["sizes_mm"], reverse=True)
        row["largest_mm"] = sizes[0] if sizes else None
        row["sizes_mm"] = sizes[:MAX_SIZES]
        out.append(row)
    return out


def _size(sp: Mapping[str, Any], bbox_ratio: float | None) -> dict[str, Any] | None:
    value = _metric(sp, "bbox").get("value") or {}
    before, after = value.get("extent_before_mm"), value.get("extent_after_mm")
    if isinstance(before, (list, tuple)) and isinstance(after, (list, tuple)) and len(before) == len(after) == 3:
        b = [round(float(x), 4) for x in before]
        a = [round(float(x), 4) for x in after]
        return {"before_mm": b, "after_mm": a, "delta_mm": [round(y - x, 4) for x, y in zip(b, a, strict=True)],
                "axis_change": dict(value.get("axis_change") or {})}
    ratio = _num(value.get("diag_ratio")) if value else None
    ratio = ratio if ratio is not None else bbox_ratio
    return None if ratio is None else {"diag_ratio": round(ratio, 6)}


def _volume(sp: Mapping[str, Any], volume_ratio: float | None) -> dict[str, Any] | None:
    value = _metric(sp, "union_volume").get("value") or {}
    low, high = _num(value.get("low")), _num(value.get("high"))
    if low is not None and high is not None and abs(low - high) < 1e-9:
        return {"ratio": round(low, 6), "change": round(low - 1.0, 6), "source": value.get("source")}
    if volume_ratio is not None:
        return {"ratio": round(volume_ratio, 6), "change": round(volume_ratio - 1.0, 6), "source": "faithful"}
    return None


def _bodies(sp: Mapping[str, Any], before: int | None, after: int | None) -> dict[str, Any] | None:
    value = _metric(sp, "body_count").get("value") or {}
    b = value.get("before", before)
    a = value.get("after", after)
    return None if b is None or a is None else {"before": int(b), "after": int(a)}


def _verifier_reasons(verifier: Mapping[str, Any] | None) -> list[str]:
    v = (verifier or {}).get("verifier") or {}
    out = [str(r) for r in v.get("reasons") or () if r]
    out += [f"{s.get('id')}: {s.get('reason')}" for s in v.get("sites") or ()
            if isinstance(s, Mapping) and s.get("reason")]
    return out


def build(*, same_part_row: Mapping[str, Any] | None, verifier_row: Mapping[str, Any] | None, delivered: bool,
          clean: bool, ops: Iterable[str] = (), max_change_mm: float | None = None,
          volume_ratio: float | None = None, bbox_ratio: float | None = None, bodies_before: int | None = None,
          bodies_after: int | None = None) -> dict[str, Any]:
    """The internal change report of one delivered output (run log, admin trace, eval). JSON-safe. Never raises on
    missing pieces: what was not measured is None."""
    sp = dict(same_part_row or {})
    v = dict(verifier_row or {})
    same, by = final_same_part(sp, v) if delivered else (False, "metrics")
    metric_reasons = [f"{m.get('name')}: {r}" for m in sp.get("metrics") or ()
                      if isinstance(m, Mapping) and m.get("status") != "pass" for r in m.get("reasons") or ()]
    return {
        "outcome": outcome_of(delivered=delivered, clean=clean, same_part=same),
        "delivered": bool(delivered), "clean": bool(clean),
        "same_part": {"final": same if delivered else None, "decided_by": by,
                      "metric_verdict": sp.get("verdict"),
                      "verifier_verdict": (None if not v else "same_part" if v.get("same_part") is True
                                           else "not_same_part" if v.get("same_part") is False else v.get("verdict")),
                      "override": v.get("override"), "confidence": v.get("confidence"),
                      "metric_reasons": metric_reasons[:12], "verifier_reasons": _verifier_reasons(v)[:12],
                      "verifier_error": v.get("error")},
        "changes": _changes(sp, list(ops)) if delivered else [],
        "size": _size(sp, _num(bbox_ratio)) if delivered else None,
        "volume": _volume(sp, _num(volume_ratio)) if delivered else None,
        "bodies": _bodies(sp, bodies_before, bodies_after) if delivered else None,
        "max_change_mm": _num(max_change_mm) if delivered else None,
    }


# --------------------------------------------------------------------------- the customer's words

_KIND_WORDS = {
    "removed_body": ("Removed {n} separate piece", "Removed {n} separate pieces"),
    "removed_feature": ("Removed {n} small feature", "Removed {n} small features"),
    "merged": ("Merged {n} thin or touching area into its neighbour", "Merged {n} thin or touching areas into their "
                                                                      "neighbours"),
    "thickened": ("Thickened {n} thin wall", "Thickened {n} thin walls"),
    "gap_closed": ("Closed {n} gap", "Closed {n} gaps"),
    "moved_apart": ("Moved {n} pair of almost-touching surfaces apart", "Moved {n} pairs of almost-touching surfaces "
                                                                         "apart"),
    "rebuilt": ("Rebuilt {n} damaged surface or edge", "Rebuilt {n} damaged surfaces or edges"),
    "other": ("Made {n} other local edit", "Made {n} other local edits"),
}


def _mm(x: float) -> str:
    return f"{x:.3g} mm"


def plain_lines(report: Mapping[str, Any]) -> tuple[str, ...]:
    """What changed, one plain line each: the edits by kind with their sizes, then the part's size, volume and body
    count when they changed. Every line passes the customer guard (`result.is_plain`); one that does not is left
    out, never shown."""
    from meshpipeline.cad.repair_v5.result import is_plain

    lines: list[str] = []
    for c in report.get("changes") or ():
        words = _KIND_WORDS.get(str(c.get("kind")))
        n = int(c.get("count") or 0)
        if not words or n <= 0:
            continue
        line = (words[0] if n == 1 else words[1]).format(n=n)
        largest = _num(c.get("largest_mm"))
        if largest is not None:
            line += f" (about {_mm(largest)} across)" if n == 1 else f" (the largest about {_mm(largest)} across)"
        lines.append(line)
    size = report.get("size") or {}
    if size.get("before_mm") and size.get("after_mm"):
        moved = [(ax, b, a) for ax, b, a in zip("XYZ", size["before_mm"], size["after_mm"], strict=False)
                 if abs(a - b) > max(1e-3, 1e-4 * abs(b))]
        if moved:
            lines.append("Overall size changed: " + ", ".join(f"{ax} {_mm(b)} to {_mm(a)}" for ax, b, a in moved))
    elif _num(size.get("diag_ratio")) is not None and abs(float(size["diag_ratio"]) - 1.0) > 1e-4:
        lines.append(f"Overall size changed: the diagonal is {float(size['diag_ratio']):.4g} times the original")
    vol = report.get("volume") or {}
    change = _num(vol.get("change"))
    if change is not None and abs(change) > 1e-4:
        lines.append(f"Volume {'grew' if change > 0 else 'shrank'} by {abs(change) * 100:.2g} percent")
    bodies = report.get("bodies") or {}
    if bodies and bodies.get("before") != bodies.get("after"):
        lines.append(f"Number of separate bodies changed from {bodies['before']} to {bodies['after']}")
    return tuple(x for x in lines if is_plain(x))


SAME_PART_TEXT = "Our final check found the repaired part is still your part"
CHANGED_TEXT = ("Our final check found these changes may be significant: we delivered the repaired part so it can "
                "be meshed; please check it against your design before you use it")


def plain_check(report: Mapping[str, Any]) -> str:
    """The same-part verdict in the customer's words ("" when nothing was delivered)."""
    final = (report.get("same_part") or {}).get("final")
    return "" if final is None else SAME_PART_TEXT if final else CHANGED_TEXT


def plain_reasons(report: Mapping[str, Any], *, internal_terms: Iterable[str] = ()) -> tuple[str, ...]:
    """The verifier's reasons a customer may read: each must pass the verifier's own customer guard
    (`verifier.customer_problems`: no metric, threshold, op or model named); the rest stay in the run log."""
    from meshpipeline.cad.repair_v5.verifier import customer_problems

    sp = report.get("same_part") or {}
    if sp.get("decided_by") != "verifier":
        return ()
    terms = [*internal_terms, *(op for c in report.get("changes") or () for op in (c.get("ops") or {}))]
    out: list[str] = []
    for r in sp.get("verifier_reasons") or ():
        text = str(r)
        if ":" in text and text.split(":", 1)[0].strip().startswith("S"):
            text = text.split(":", 1)[1]          # a site reason: "S1: ..." -> "..."
        text = " ".join(text.split())
        if text and not customer_problems(text, internal_terms=terms) and text not in out:
            out.append(text)
        if len(out) >= MAX_REASONS:
            break
    return tuple(out)


__all__ = ["CHANGED_TEXT", "DELIVERED_WITH_CHANGE", "KIND_ORDER", "NOTHING_DELIVERED", "NOT_CLEAN", "OP_KINDS",
           "REPAIRED", "SAME_PART_TEXT", "build", "final_same_part", "kind_of", "outcome_of", "plain_check",
           "plain_lines", "plain_reasons"]
