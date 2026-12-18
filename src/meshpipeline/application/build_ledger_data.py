# Responsibility: THE DATA BEHIND THE WORKSPACE'S PLOTS AND PANELS (workspace A1): which facts a part's plots can use
#   (/fields), the points of one plot from the ledger's facts and checks (/series), one measure's histogram from the
#   delivered mesh's stored spread (/histogram), and a build's downloads (/outputs).
# Owns: the field catalogue (labels, units, setting or measure, which way is better), the series rules (a point per build
#   that has both numbers, the limits drawn from the checks, the spread of repeats), the histogram bands, the output kinds.
# Boundaries: pure - it reads the rows and payloads it is handed, and decides nothing: which plot to draw is Opus's (plot)
#   or the user's. Never a number that is not in the record; a fact a build does not have makes no point.
# Collaborates with: application/build_ledger.py (the rows as Builds), api/v1/workspace/builds.py (serves these),
#   render/quality_spread.py (the spread a histogram is read from), contracts/workspace.py (the shapes).
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

#: key -> (label, unit, kind, better). A fact a build has that is not listed here is still offered, as a measure.
FIELDS: dict[str, tuple[str, str, str, str | None]] = {
    "base_size_mm": ("Base size", "mm", "setting", None),
    "growth": ("Growth", "", "setting", None),
    "layers": ("Layers", "", "setting", None),
    "first_layer_mm": ("First layer", "mm", "setting", None),
    "layer_growth": ("Layer growth", "", "setting", None),
    "layer_total_mm": ("Layer total height", "mm", "setting", None),
    "count_target": ("Count aimed at", "", "setting", None),
    "element_kind": ("Element kind", "", "setting", None),
    "element_order": ("Element order", "", "setting", None),
    "volume_mesher": ("Volume mesher", "", "setting", None),
    "local_sizes": ("Local sizes", "", "setting", None),
    "cells": ("Cells", "", "measure", "low"),
    "nodes": ("Nodes", "", "measure", "low"),
    "worst_shape": ("Worst shape", "", "measure", "high"),
    "under_floor": ("Cells under the shape floor", "", "measure", "low"),
    "inverted": ("Inverted elements", "", "measure", "low"),
    "size_min_mm": ("Smallest size", "mm", "measure", None),
    "size_median_mm": ("Median size", "mm", "measure", None),
    "size_max_mm": ("Largest size", "mm", "measure", None),
    "growth_max": ("Largest growth", "", "measure", "low"),
    "layers_built": ("Layers built", "", "measure", "high"),
    "layer_cover_pct": ("Layer cover", "%", "measure", "high"),
    "first_layer_built_mm": ("First layer built", "mm", "measure", None),
    "y_plus_est_max": ("y+ estimate, highest", "", "measure", None),
    "y_plus_est_min": ("y+ estimate, lowest", "", "measure", None),
    "cad_gap_max_mm": ("Distance to CAD, largest", "mm", "measure", "low"),
    "cells_across_min": ("Fewest cells across a wall", "", "measure", "high"),
    "max_non_ortho": ("Worst non-orthogonality", "°", "measure", "low"),
    "max_skewness": ("Worst skewness", "", "measure", "low"),
    "seconds": ("Build time", "s", "measure", "low"),
}
#: the pseudo-field a plot may put on an axis: the build's own number
BUILD_FIELD = "build"
#: the share of the way to the limit where a histogram bar turns "near" (the viewer's NEAR, ui/js/viewer/viewer.js)
NEAR = 0.8


def field_info(key: str) -> dict[str, Any]:
    label, unit, kind, better = FIELDS.get(key) or (key.replace("_", " ").capitalize(), "", "measure", None)
    out: dict[str, Any] = {"key": key, "label": label, "unit": unit, "kind": kind}
    if better:
        out["better"] = better
    return out


def fields_of(builds: Iterable[Mapping]) -> list[dict[str, Any]]:
    """The facts plots can use on this part: every key at least one build has, settings first, in the catalogue's
    order and then by name."""
    have: set[str] = set()
    for b in builds:
        have.update(k for k, v in (b.get("facts") or {}).items() if v is not None)
    order = {k: i for i, k in enumerate(FIELDS)}
    keys = sorted(have, key=lambda k: (0 if field_info(k)["kind"] == "setting" else 1, order.get(k, 10_000), k))
    return [field_info(k) for k in keys]


def _value(build: Mapping, key: str | None) -> Any:
    if not key:
        return None
    if key == BUILD_FIELD:
        return build.get("number")
    return (build.get("facts") or {}).get(key)


def _fmt(v: Any) -> str:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return str(v)
    if abs(v) >= 1_000_000:
        return f"{v / 1_000_000:.3g} M"
    if float(v).is_integer():
        return f"{int(v):,}"
    if abs(v) < 1:
        two = f"{v:.2f}"            # "limit 0.10", as the contract's example says it; more places only when needed
        return two if float(two) == v else f"{v:.3g}"
    return f"{v:.4g}"


#: the check results that do not pass: a check not measured is no pass (as the study's judge reads it)
NOT_PASSING = ("failed", "not_measured")


def series_of(spec: Mapping, builds: Sequence[Mapping]) -> dict[str, Any]:
    """THE POINTS OF ONE PLOT (PlotSpec -> Series): one point per chosen build (every build when none is named) that
    has the numbers the plot needs, its colour and line keys, and the names of the checks it does not pass; the limits
    of the plotted fields from the builds' checks; and, when the same settings were built more than once, the spread
    of y. A check that was not measured does not pass (a study's judge never passes one), so it is in `fails` too, and
    named again in `unmeasured` (only when there is one) so a page can tell "not measured" from "failed"."""
    kind = str(spec.get("kind") or "scatter")
    want = {int(n) for n in spec.get("builds") or [] if isinstance(n, int) and not isinstance(n, bool)}
    chosen = [b for b in builds if not want or int(b.get("number") or 0) in want]
    x_key, y_key = spec.get("x"), spec.get("y")
    if kind == "bar" and not x_key:
        x_key = BUILD_FIELD
    with_checks = spec.get("checks", True) is not False
    points: list[dict[str, Any]] = []
    for b in sorted(chosen, key=lambda b: int(b.get("number") or 0)):
        x, y = _value(b, x_key), _value(b, y_key)
        if x is None or (kind != "histogram" and y is None):
            continue
        checks = list(b.get("checks") or []) if with_checks else []
        point = {"build": int(b["number"]), "x": x, "y": y if kind != "histogram" else None,
                 "c": _value(b, spec.get("colour_by")), "line": _value(b, spec.get("lines_by")),
                 "fails": [str(c.get("name")) for c in checks if c.get("result") in NOT_PASSING]}
        unmeasured = [str(c.get("name")) for c in checks if c.get("result") == "not_measured"]
        if unmeasured:
            point["unmeasured"] = unmeasured
        points.append(point)
    out: dict[str, Any] = {"points": points, "limits": limits_of(chosen, (x_key, y_key)) if with_checks else []}
    spread = spread_of(chosen, x_key, y_key) if kind in ("scatter", "line") else []
    if spread:
        out["spread"] = spread
    return out


def limits_of(builds: Iterable[Mapping], keys: Iterable[str | None]) -> list[dict[str, Any]]:
    """The limits to draw on a plot: each check of the chosen builds on a plotted field, once."""
    fields = {k for k in keys if k}
    seen: set[tuple] = set()
    out: list[dict[str, Any]] = []
    for b in builds:
        for c in b.get("checks") or []:
            f, op, lim = c.get("field"), c.get("op"), c.get("limit")
            if f not in fields or isinstance(lim, bool) or not isinstance(lim, (int, float)):
                continue
            key = (f, op, lim)
            if key in seen:
                continue
            seen.add(key)
            out.append({"field": f, "op": op, "value": lim, "label": f"limit {_fmt(lim)}"})
    return out


def _settings(build: Mapping) -> tuple:
    facts = build.get("facts") or {}
    return tuple(sorted((k, v) for k, v in facts.items() if field_info(k)["kind"] == "setting"))


def spread_of(builds: Iterable[Mapping], x_key: str | None, y_key: str | None) -> list[dict[str, Any]]:
    """Where the same settings were built more than once: the lowest and highest y at that x, and how many."""
    groups: dict[tuple, list[Mapping]] = {}
    for b in builds:
        s = _settings(b)
        if s and _value(b, x_key) is not None and isinstance(_value(b, y_key), (int, float)):
            groups.setdefault(s, []).append(b)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        ys = [float(_value(b, y_key)) for b in members]
        out.append({"x": _value(members[0], x_key), "y_min": min(ys), "y_max": max(ys), "n": len(members)})
    return out


# ------------------------------------------------------------------------------------------------------- histogram
def _band(mid: float, limit: float | None, *, low: bool, best: float | None, past: bool) -> str:
    """past / near / ok, as the viewer colours its bars: past the limit (or holding elements past it), within the last
    fifth of the way to it, else ok."""
    if past:
        return "past"
    if limit is None:
        return "ok"
    if low:
        if mid <= limit:
            return "past"
        if best is not None:
            bad, lim_bad = best - mid, best - limit
            return "near" if lim_bad > 0 and bad >= NEAR * lim_bad else "ok"
        return "near" if mid <= limit / NEAR else "ok"
    if mid >= limit:
        return "past"
    return "near" if mid >= NEAR * limit else "ok"


def histogram_of(surface: Mapping | None, measure: str) -> dict[str, Any] | None:
    """ONE MEASURE'S HISTOGRAM from the delivered mesh's stored spread (render/quality_spread, RESULT-4: the same bars
    the viewer draws), low to high, each bar's band. None when the build has no spread of that measure."""
    qf = (surface or {}).get("quality_fields") if isinstance((surface or {}).get("quality_fields"), Mapping) else {}
    metrics = qf.get("metrics") if isinstance(qf.get("metrics"), Mapping) else {}
    md = metrics.get(measure) if isinstance(metrics.get(measure), Mapping) else None
    sp = (md or {}).get("spread") if isinstance((md or {}).get("spread"), Mapping) else None
    if md is None or sp is None:
        return None
    edges, counts = list(sp.get("edges") or []), list(sp.get("counts") or [])
    past_counts = list(sp.get("past_counts") or [0] * len(counts))
    if len(edges) != len(counts) + 1:
        return None
    limit = md.get("limit") if isinstance(md.get("limit"), (int, float)) and not isinstance(md.get("limit"), bool) \
        else None
    low = bool(md.get("low")) or (len(edges) > 1 and float(edges[0]) > float(edges[-1]))
    best = md.get("best") if isinstance(md.get("best"), (int, float)) else None
    bins = []
    for i, c in enumerate(counts):
        a, b = float(edges[i]), float(edges[i + 1])
        lo, hi = min(a, b), max(a, b)
        bins.append({"from": lo, "to": hi, "count": int(c),
                     "band": _band((lo + hi) / 2, limit, low=low, best=best,
                                   past=bool(i < len(past_counts) and past_counts[i]))})
    bins.sort(key=lambda r: r["from"])
    return {"measure": measure, "limit": limit, "n": int(sp.get("n") or sum(counts)), "bins": bins}


# ------------------------------------------------------------------------------------------------------- outputs
#: artifact type -> output kind (contracts/workspace.Output); a type not here is not a download
_OUTPUT_KIND = {"mesh": "mesh", "mesh_bundle": "bundle", "repair_report": "report", "signoff_report": "report",
                "mesh_hints": "settings", "repaired_cad": "mesh", "returned_cad": "mesh"}


def output_kind(artifact_type: str, logical_key: str = "") -> str | None:
    """Which output a stored file is: a solver export is a mesh; the viewer's own payloads are never offered."""
    t = str(artifact_type or "")
    if t in ("viewer_data", "repair_viewer"):
        return None
    if "export" in str(logical_key or "") and t == "mesh":
        return "mesh"
    return _OUTPUT_KIND.get(t)


__all__ = ["BUILD_FIELD", "FIELDS", "field_info", "fields_of", "histogram_of", "limits_of", "output_kind",
           "series_of", "spread_of"]
