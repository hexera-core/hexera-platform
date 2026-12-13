# Responsibility: THE SPREAD OF ONE QUALITY MEASURE (RESULT-4) - how many elements fall in each band of it, how many are past the limit, and where the worst of those are - measured once on the worker from the values the heatmap is already measured from, and stored with the result.
# Boundaries: pure numpy over the arrays it is handed. It judges nothing: the limit, which side is worse and which elements are past (`past`, when a measure has more than one limit) are the caller's - the same ones the result reads. Memory stays a block of values at a time, so a mesh at the heatmap's own cap costs a few passes over arrays already in memory.
# Collaborates with: render/face_quality.py (a flow mesh's cells and faces), engines/fea_view_quality.py (a solid's tetrahedra, a shell's elements), engines/solid_shape.py (a model's solid elements), engines/gmsh/spec.py (links the result's rows to their measure), ui/js/viewer/viewer.js (the histogram and the jump to the worst), application/run_context.py (the same counts for the chat).
"""THE SPREAD OF A MEASURE.

`spread(values, limit, low=...)` gives, for one measure of one mesh:

* `n`: the elements (or faces) measured; `past`: how many are past the limit - the true total, never capped;
* `edges` / `counts` / `past_counts`: BINS bars from the best value to the worst (left to right whichever way the
  measure runs), with the limit always on a bar edge (`limit_at`, the edge's index; None when the limit is outside
  what the mesh has); a measure with a tail far past its limit keeps its bars readable by holding the tail in the
  last bar (`open_top`);
* `worst`: the worst past-the-limit elements, at most WORST_CAP, worst first, as [x, y, z, value] at the element's
  centre in the mesh's own coordinates.

Nothing here is words for the user.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import numpy as np

RULE = "RESULT-4"
#: bars per measure
BINS = 16
#: the worst elements past the limit kept per measure (the count past it is always the true total)
WORST_CAP = 500
#: the bars the chat is told (its lists hold eight: application/run_context.LIST_MAX)
CHAT_BARS = 8
#: values handled at a time: the temporaries of one block, never of the whole mesh
_BLOCK = 4_000_000
#: a tail past the limit further than this many limit-spans is held in the last bar
_TAIL_SPANS = 3.0


def _sig(v: float, n: int = 5) -> float:
    v = float(v)
    return float(f"{v:.{n}g}") if np.isfinite(v) else v


def _blocks(n: int):
    for s in range(0, n, _BLOCK):
        yield s, min(n, s + _BLOCK)


def spread(values, limit: float, *, low: bool = False, past: np.ndarray | None = None,
           centres: np.ndarray | Callable[[np.ndarray], np.ndarray] | None = None, noun: str = "element",
           bins: int = BINS, cap: int = WORST_CAP) -> dict | None:
    """The spread of one measure. `values`: one per element (NaN for an element the measure does not apply to: a
    triangle's warp). `low`: lower is worse. `past`: which elements are past their limit, when that is not simply
    the one `limit` (a flow mesh's boundary faces have their own skewness bar); by default every element worse than
    `limit`. `centres`: the elements' centres, (N, 3), or a function giving the centres of the indices it is handed
    (only the worst ever need one). None when nothing finite was measured. Never raises on odd input."""
    try:
        v = np.asarray(values).reshape(-1)
        lim = float(limit)
        n_all = len(v)
        if not n_all or not np.isfinite(lim):
            return None
        sign = -1.0 if low else 1.0
        lim_w = sign * lim                                   # in "badness": higher is worse whichever way it runs
        # PASS 1: how many, the range
        n, lo, hi = 0, np.inf, -np.inf
        for a, b in _blocks(n_all):
            w = sign * np.asarray(v[a:b], dtype=np.float64)
            w = w[np.isfinite(w)]
            if len(w):
                n += len(w)
                lo, hi = min(lo, float(w.min())), max(hi, float(w.max()))
        if not n:
            return None
        # THE BARS: from the best value to the worst, the limit on an edge; a far tail held in the last bar
        top, open_top = hi, False
        if lo < lim_w < hi:
            span = lim_w - lo
            if hi > lim_w + _TAIL_SPANS * span:
                top, open_top = lim_w + _TAIL_SPANS * span, True
        bins = max(2, int(bins))
        if top <= lo:
            edges = np.array([lo, lo + max(abs(lo) * 1e-9, 1e-12)])
            limit_at = 0 if lim_w <= lo else None
        elif lo < lim_w < top:
            k = int(min(bins - 1, max(1, round(bins * (lim_w - lo) / (top - lo)))))
            edges = np.concatenate([np.linspace(lo, lim_w, k + 1), np.linspace(lim_w, top, bins - k + 1)[1:]])
            limit_at = k
        else:
            edges = np.linspace(lo, top, bins + 1)
            limit_at = 0 if lim_w <= lo else (bins if lim_w == top else None)
        nb = len(edges) - 1
        counts = np.zeros(nb, dtype=np.int64)
        past_counts = np.zeros(nb, dtype=np.int64)
        # PASS 2: the bars, the count past, and the worst candidates (a block's worst `cap`, merged as it goes)
        n_past = 0
        best_w = np.zeros(0)
        best_i = np.zeros(0, dtype=np.int64)
        for a, b in _blocks(n_all):
            w = sign * np.asarray(v[a:b], dtype=np.float64)
            ok = np.isfinite(w)
            if past is None:
                gone = ok & (w > lim_w)
            else:
                gone = ok & np.asarray(past[a:b], dtype=bool)
            idx = np.clip(np.searchsorted(edges, w[ok], side="left") - 1, 0, nb - 1)
            counts += np.bincount(idx, minlength=nb)[:nb]
            pidx = np.clip(np.searchsorted(edges, w[gone], side="left") - 1, 0, nb - 1)
            past_counts += np.bincount(pidx, minlength=nb)[:nb]
            k = int(gone.sum())
            n_past += k
            if k and cap > 0:
                gi = np.nonzero(gone)[0]
                gw = w[gi]
                if len(gi) > cap:
                    keep = np.argpartition(-gw, cap - 1)[:cap]
                    gi, gw = gi[keep], gw[keep]
                best_w = np.concatenate([best_w, gw])
                best_i = np.concatenate([best_i, gi + a])
                if len(best_i) > cap:
                    keep = np.argpartition(-best_w, cap - 1)[:cap]
                    best_w, best_i = best_w[keep], best_i[keep]
        order = np.argsort(-best_w, kind="stable")
        best_i, best_w = best_i[order], best_w[order]
        worst: list[list[float]] = []
        if len(best_i) and centres is not None:
            c = centres(best_i) if callable(centres) else np.asarray(centres)[best_i]
            c = np.asarray(c, dtype=np.float64).reshape(-1, 3)
            worst = [[_sig(c[j, 0], 7), _sig(c[j, 1], 7), _sig(c[j, 2], 7), _sig(sign * best_w[j])]
                     for j in range(len(best_i))]
        nat = sign * edges                                    # the edges in the measure's own values, best to worst
        return {"rule": RULE, "noun": str(noun), "n": int(n), "past": int(n_past),
                "edges": [_sig(e) for e in nat], "counts": [int(x) for x in counts],
                "past_counts": [int(x) for x in past_counts], "limit_at": limit_at, "open_top": bool(open_top),
                "worst": worst}
    except Exception:  # noqa: BLE001 - a spread is never worth the heatmap or the delivery
        import logging
        logging.getLogger(__name__).warning("quality spread not measured", exc_info=True)
        return None


# ------------------------------------------------------------------------------- a limit the user typed ----

#: the typed measures (engines/mesh_requirements.MEASURES) whose limit is a least: past it is under it
_LEAST = ("jacobian", "min_angle", "determinant", "min_volume", "orthogonal_quality")


def typed_asks(quality: Mapping | None) -> list[dict]:
    """The limits the user typed on a quality measure that the built mesh is past somewhere (the requirement report's
    "limit:<measure>" rows, applied, measured, with elements outside): [{id, measure, op, limit, outside, said}].
    [] with none. Pure."""
    out = []
    rep = (quality or {}).get("requirements") if isinstance(quality, Mapping) else None
    for r in (rep.get("rows") if isinstance(rep, Mapping) else None) or []:
        if not isinstance(r, Mapping) or not str(r.get("field") or "").startswith("limit:"):
            continue
        lim, outside = _num(r.get("limit_target")), r.get("outside")
        if r.get("applied") is False or lim is None or not isinstance(outside, int) or outside <= 0:
            continue
        measure = str(r["field"]).split(":", 1)[1]
        op = str(r.get("op") or (">=" if measure in _LEAST else "<="))
        from meshpipeline.engines.mesh_requirements import line
        out.append({"id": str(r.get("id")), "measure": measure, "op": op, "limit": lim, "outside": int(outside),
                    "said": str(r.get("asked") or ""), "line": line(r)})
    return out


def ask_spread(values, ask: Mapping, *, centres=None, noun: str = "element", metric: str | None = None) -> dict | None:
    """RESULT-4: one typed limit's spread - the elements past the user's own limit, counted by the report's own rule
    (engines/mesh_requirements.past_target: a value at the limit is inside it), with the worst of them placed.
    `metric`: the heatmap measure that colours these same elements by this figure, if any. None on no figure."""
    from meshpipeline.engines.mesh_requirements import past_target
    v = np.asarray(values, dtype=np.float64).reshape(-1)
    low = ask["op"] == ">="
    sp = spread(v, float(ask["limit"]), low=low, past=past_target(v, ask["op"], float(ask["limit"])),
                centres=centres, noun=noun)
    if sp is None:
        return None
    return {"id": str(ask["id"]), "measure": ask["measure"], "op": ask["op"], "limit": float(ask["limit"]),
            "said": str(ask.get("said") or ""), "line": str(ask.get("line") or ""), "metric": metric, "spread": sp}


# ------------------------------------------------------------------ the result's rows, linked to their measure ----

#: a row of the result (its key) and the heatmap measure that reads the same figure - linked only when the measure's
#: limit is the row's own (the user's limit and ours can differ: a colour must be judged against the row's number)
ROW_METRIC: dict[str, str] = {
    # a solid of tetrahedra (engines/fea_quality.LIMITS)
    "fea_max_aspect_ratio": "aspect_ratio", "fea_min_scaled_jacobian": "scaled_jacobian",
    "fea_min_dihedral_deg": "min_dihedral",
    # an analysis model's solid elements (engines/solid_shape.rows; its hexahedra's scaled Jacobian is the header's
    # fea_min_scaled_jacobian above), measured element by element by engines/fea_view_quality.model_fields
    "solid_aspect": "solid_aspect", "solid_scaled_jacobian_tet": "solid_scaled_jacobian_tet",
    "solid_min_angle_quad": "solid_min_angle_quad", "solid_max_angle_quad": "solid_max_angle_quad",
    "solid_min_angle_tria": "solid_min_angle_tria", "solid_max_angle_tria": "solid_max_angle_tria",
    "solid_warp_deg": "solid_warp_deg",
    # a shell (engines/shell_delivery.row_key of shell_quality.LIMITS)
    "shell_aspect": "aspect_ratio", "shell_warp_deg": "warp", "shell_skew_deg": "skew", "shell_taper": "taper",
    "shell_min_angle_quad": "min_angle", "shell_min_angle_tria": "min_angle",
    "shell_max_angle_quad": "max_angle", "shell_max_angle_tria": "max_angle",
    "shell_jacobian_ratio": "jacobian",
    # a flow mesh (render/face_quality)
    "max_non_ortho": "non_ortho", "max_skewness": "skewness",
}


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v) else None


def link_rows(rows: list, metrics: Mapping | None, places: Mapping | None = None, asks: Mapping | None = None) -> int:
    """Each of the result's rows that a measure of the heatmap reads at the same limit gets `metric` (the measure's
    key); a row whose own places were measured with it (`places`: row key -> {"past", "worst", "unit"}, a model's
    solid elements) gets those. `past_count`: the row's own count past its limit, when it has one - else the
    measure's. A row of a limit the user typed ("asked_<id>") gets its own count and places past THAT limit
    (`asks`: id -> ask_spread), its limit (`ask`), the measure that colours it, and - when that measure's own line is
    another limit - the typed limit's spread to draw (`spread`). Changes the rows in place; returns how many were
    linked. Never raises."""
    n = 0
    try:
        ms = metrics if isinstance(metrics, Mapping) else {}
        own = places if isinstance(places, Mapping) else {}
        typed = asks if isinstance(asks, Mapping) else {}
        for r in rows or ():
            if not isinstance(r, dict):
                continue
            key = str(r.get("key") or "")
            a = typed.get(key[len("asked_"):]) if key.startswith("asked_") else None
            if isinstance(a, Mapping) and isinstance(a.get("spread"), Mapping):
                _link_ask(r, a, ms)
                n += 1
                continue
            p = own.get(key)
            if isinstance(p, Mapping) and p.get("worst") is not None:
                r["places"] = {"worst": list(p.get("worst") or []), "unit": str(p.get("unit") or "mm")}
                if isinstance(p.get("past"), int):
                    r["past_count"] = int(p["past"])
                n += 1
            mk = ROW_METRIC.get(key)
            m = ms.get(mk) if mk else None
            if not isinstance(m, Mapping):
                continue
            rl, ml = _num(r.get("limit")), _num(m.get("limit"))
            if rl is None or ml is None or abs(rl - ml) > 1e-9 * max(1.0, abs(rl)):
                continue
            r["metric"] = mk
            if "past_count" not in r:
                # ONE NUMBER: the measure's stored spread counts it (the count the scale, the areas and the chat say),
                # in the spread's own word; the row's own count, then the map's, only without one
                sp = m.get("spread") if isinstance(m.get("spread"), Mapping) else {}
                if isinstance(sp.get("past"), int):
                    r["past_count"] = int(sp["past"])
                    r["past_noun"] = str(sp.get("noun") or "element")
                elif isinstance(r.get("past"), int):
                    r["past_count"] = int(r["past"])
                elif isinstance(m.get("n_over"), int):
                    r["past_count"] = int(m["n_over"])
            n += 1
    except Exception:  # noqa: BLE001 - a link is a convenience; the rows stand without it
        import logging
        logging.getLogger(__name__).warning("result rows not linked to their measures", exc_info=True)
    return n


def _link_ask(r: dict, a: Mapping, ms: Mapping) -> None:
    sp = a["spread"]
    r["past_count"] = int(sp.get("past") or 0)
    r["past_noun"] = str(sp.get("noun") or "element")
    r["past_of"] = "yours"
    r["ask"] = {"limit": float(a["limit"]), "op": str(a["op"])}
    r["places"] = {"worst": list(sp.get("worst") or [])}
    mk = a.get("metric")
    m = ms.get(mk) if mk else None
    if isinstance(m, Mapping):
        r["metric"] = mk
        ml = _num(m.get("limit"))
        if ml is None or abs(ml - float(a["limit"])) > 1e-9 * max(1.0, abs(ml)):
            r["spread"] = dict(sp)


def counts_for_chat(fields: Mapping | None) -> dict:
    """Each measure's counts as the chat is told them: past the limit, within it, of how many and what - and the
    bars as (from, to, how many) - from the spreads stored with the result. {} with none. Pure."""
    out: dict[str, dict] = {}
    ms = (fields or {}).get("metrics") if isinstance(fields, Mapping) else None
    for key, m in (ms or {}).items():
        if not isinstance(m, Mapping) or not isinstance(m.get("spread"), Mapping):
            continue
        s = m["spread"]
        noun = str(s.get("noun") or "element")
        e, c = list(s.get("edges") or []), list(s.get("counts") or [])
        # the bars two by two (the chat's lists hold eight), best first: "from to: how many"
        step = max(1, -(-len(c) // CHAT_BARS))
        bars = [f"{e[i]:g} to {e[min(i + step, len(e) - 1)]:g}: {sum(c[i:i + step])}" for i in range(0, len(c), step)]
        out[str(m.get("label") or key)] = {
            "past_the_limit": s.get("past"), "within_the_limit": int(s.get("n") or 0) - int(s.get("past") or 0),
            "of": s.get("n"), "counted": f"{noun}s", "limit": m.get("limit"),
            **({"measured_on": s["measured_on"]} if s.get("measured_on") else {}),
            "bars_best_to_worst": bars}
    # each limit the user typed that the mesh is past somewhere: the same count the row, the footer and the report say
    for a in ((fields or {}).get("asks") or {}).values() if isinstance(fields, Mapping) else ():
        s = a.get("spread") if isinstance(a, Mapping) else None
        if not isinstance(s, Mapping):
            continue
        noun = str(s.get("noun") or "element")
        out[f"your limit: {a.get('said') or a.get('measure')}"] = {
            "past_your_limit": s.get("past"), "within_your_limit": int(s.get("n") or 0) - int(s.get("past") or 0),
            "of": s.get("n"), "counted": f"{noun}s", "limit": a.get("limit")}
    return out


__all__ = ["BINS", "ROW_METRIC", "RULE", "WORST_CAP", "ask_spread", "counts_for_chat", "link_rows", "spread",
           "typed_asks"]
