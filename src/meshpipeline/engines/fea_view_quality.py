# Responsibility: The per-element quality an FEA result's viewer colours its surface with - a solid's tetrahedra (aspect ratio, scaled Jacobian, angle between faces) and a shell's plate elements (aspect ratio, warp, skew, corner angles, Jacobian, taper) - packed in the viewer's one heatmap form (render/face_quality's `quality_fields`).
# Boundaries: measurement and packing only. It decides nothing about the mesh: the figures are engines/fea_quality's and engines/shell_quality's own, the limits the ones the result and the verdict read (the user's own limit where they typed one), and the counts the result's own. Nothing that goes wrong here may cost the user the mesh: every failure is logged and the view ships without a heatmap.
# Collaborates with: engines/gmsh/spec.py (the FEA viewer hook attaches it), engines/gmsh/viewer_surface.read_msh (the surface and the tetrahedra), ui/js/viewer/viewer.js (draws it - the same control as a flow mesh's).
"""THE FEA HEATMAP, ONE VALUE PER DRAWN ELEMENT.

* A SOLID: every surface triangle carries the figure of the tetrahedron behind it; where two
  tetrahedra share it (a face between two bonded solids) the worse of the two. Bad elements inside the
  volume, which no surface triangle shows, ship as `hotspots` (the worst MAX_HOTSPOTS_PER_METRIC per
  measure, by how far past the limit) and the viewer makes a problem area of each.
* A SHELL: every drawn polygon is one element (a quad is one cell), carrying its own figure. A figure an
  element shape does not have (a triangle's warp or taper) ships as NaN: the viewer leaves it calm.
* WHAT SHIPS: one float32 per drawn face per measure - never one per element. A 10-million-tetrahedron
  mesh draws about a million surface triangles: 3 measures x 4 bytes x 1M = 12 MB, a third of the
  surface's own coordinates. The whole-mesh pass that finds the interior hot spots runs only up to
  MAX_ELEMENTS_MEASURED; past it the surface's own elements are measured and the counts are the
  result's.
* THE LIMIT: the user's own (a typed or saved limit on that measure, as the result's row reads it),
  else the verdict's. `low` marks a measure where lower is worse (the viewer turns its scale over);
  `best` is a perfect element's value. `n_over` is the result's own count of elements past it.
"""
from __future__ import annotations

import base64
import logging
import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: the whole-mesh pass (interior hot spots) runs up to this many elements: ~10 us an element in
#: fea_quality.element_measures, so about a minute of the worker at the cap
MAX_ELEMENTS_MEASURED = 5_000_000
MAX_HOTSPOTS_PER_METRIC = 60
_CHUNK = 50_000
#: a regular tetrahedron's dihedral angle, the best the smallest one can be
PERFECT_DIHEDRAL = math.degrees(math.acos(1.0 / 3.0))
#: a tetrahedron's faces by corner (engines/gmsh/abaqus_deck.TET_FACE_CORNERS)
_TET_FACES = ((0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0))
_TRI = np.dtype([("a", "<i8"), ("b", "<i8"), ("c", "<i8")])
#: who the limit is from, as the result says it
FROM_YOU = "your limit"
FROM_RESULT = "the result's limit"


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a, dtype="<f4").tobytes()).decode("ascii")


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def user_limit(quality: Mapping | None, measure: str, op: str | None = None) -> Mapping | None:
    """The result's row of the user's own limit on `measure` (a `limit:<measure>` requirement row that
    was applied and measured), or None. `op`: only a row in that direction (a skew can be limited either
    way; a row that does not say its direction is taken only when the measure has one)."""
    rows = (((quality or {}).get("requirements") or {}).get("rows")) or []
    for r in rows:
        if not (isinstance(r, Mapping) and r.get("field") == f"limit:{measure}"
                and r.get("applied") is not False and _num(r.get("limit_target")) is not None):
            continue
        if op is not None and r.get("op") not in (None, op):
            continue
        return r
    return None


def _metric(label: str, unit: str, limit: float, values: np.ndarray, n_over: int, n: int, *,
            low: bool, best: float | None = None, floor: float | None = None, source: str) -> dict:
    v = values[np.isfinite(values)]
    out: dict = {"label": label, "unit": unit, "limit": float(limit), "n_over": int(n_over),
                 "n_faces": int(n), "from": source}
    if low:
        out.update(low=True, best=float(best if best is not None else 0.0),
                   min=float(v.min()) if len(v) else float(limit))
    else:
        out["max"] = float(v.max()) if len(v) else 0.0
        if floor is not None:
            out["floor"] = float(floor)
    return out


#: the value a degenerate element's endless figure (an aspect ratio of a flat tetrahedron) ships as: JSON holds
#: no infinity, and the element must still read as the worst there is
ENDLESS = 1.0e30


def _hot(metric: str, values: np.ndarray, centres: np.ndarray, limit: float, low: bool, best: float) -> list[dict]:
    values = np.nan_to_num(np.asarray(values, dtype=np.float64), nan=best if low else 0.0,
                           posinf=ENDLESS, neginf=-ENDLESS)
    past = np.nonzero(values < limit if low else values > limit)[0]
    if not len(past):
        return []
    excess = ((best - values[past]) / max(best - limit, 1e-12)) if low else values[past] / max(limit, 1e-12)
    pick = past[np.argsort(-excess, kind="stable")][:MAX_HOTSPOTS_PER_METRIC]
    return [{"metric": metric, "value": float(values[i]), "x": float(centres[i, 0]), "y": float(centres[i, 1]),
             "z": float(centres[i, 2]), "patch": None} for i in pick]


# ------------------------------------------------------------------------------- the solid ----

def _keys(rows: np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(np.sort(np.asarray(rows, dtype=np.int64)[:, :3], axis=1)).view(_TRI).ravel()


def behind(tets: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(first, second): the tetrahedron behind every triangle of `tris` (point indices), and the one on its
    other side where it is shared (-1 where none; -1 in `first` too for a triangle no tetrahedron has).
    Only the tetrahedra with three corners on the drawn surface are looked at, so a big mesh's interior
    costs one boolean pass."""
    tets4 = np.asarray(tets, dtype=np.int64)[:, :4]
    tris = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    first = np.full(len(tris), -1, dtype=np.int64)
    second = first.copy()
    if not len(tris) or not len(tets4):
        return first, second
    on = np.zeros(int(max(tets4.max(), tris.max())) + 1, dtype=bool)
    on[tris.ravel()] = True
    cand = np.nonzero(on[tets4].sum(axis=1) >= 3)[0]
    fk = _keys(tets4[cand][:, list(_TET_FACES)].reshape(-1, 3))
    owner = np.repeat(cand, 4)
    order = np.lexsort((fk["c"], fk["b"], fk["a"]))
    fk, owner = fk[order], owner[order]
    q = _keys(tris)
    pos = np.searchsorted(fk, q, side="left")
    ok = pos < len(fk)
    ok[ok] = fk[pos[ok]] == q[ok]
    first[ok] = owner[pos[ok]]
    nxt = pos + 1
    two = ok & (nxt < len(fk))
    two[two] = fk[nxt[two]] == q[two]
    second[two] = owner[nxt[two]]
    return first, second


def _solid_specs(quality: Mapping, order: int) -> list[dict]:
    """The three measures the map offers on tetrahedra: the figure of fea_quality.element_measures each
    reads, its limit, and the result's count past it."""
    from meshpipeline.engines.fea_quality import limits_for

    lim = {k: v for k, _l, _o, v, _s in limits_for(order)}
    fea = quality.get("fea") if isinstance(quality.get("fea"), Mapping) else {}
    shape = (fea or {}).get("quality") if isinstance((fea or {}).get("quality"), Mapping) else {}
    over = (shape or {}).get("over_limit") or quality.get("over_limit") or {}
    specs = []
    asked = user_limit(quality, "aspect_ratio")
    # the user's aspect-ratio limit is measured as longest edge over shortest (engines/fea_requirements):
    # the map then reads that figure, so its count is their row's count
    specs.append({"key": "aspect_ratio", "label": "aspect ratio", "unit": "", "low": False, "floor": 1.0,
                  "figure": "edge_ratio" if asked else "aspect",
                  "limit": float(asked["limit_target"]) if asked else lim["fea_max_aspect_ratio"],
                  "n_over": (asked.get("outside") if asked else over.get("fea_max_aspect_ratio")),
                  "source": FROM_YOU if asked else FROM_RESULT})
    specs.append({"key": "scaled_jacobian", "label": "scaled Jacobian", "unit": "", "low": True, "best": 1.0,
                  "figure": "scaled_jacobian", "limit": lim["fea_min_scaled_jacobian"],
                  "n_over": over.get("fea_min_scaled_jacobian"), "source": FROM_RESULT})
    specs.append({"key": "min_dihedral", "label": "angle between faces", "unit": "°", "low": True,
                  "best": PERFECT_DIHEDRAL, "figure": "min_dihedral", "limit": lim["fea_min_dihedral_deg"],
                  "n_over": over.get("fea_min_dihedral_deg"), "source": FROM_RESULT})
    return specs


def solid_fields(points, tets: Sequence[np.ndarray] | np.ndarray, patches: Sequence[tuple[str, Sequence]],
                 quality: Mapping | None, patch_names: Sequence[str] | None = None,
                 keep: dict | None = None, unit_mm: float = 1000.0) -> dict | None:
    """`quality_fields` for an FEA solid: `points` (P, 3), `tets` the tetrahedra (E, 4|10) in solver order
    (or a list of such blocks), `patches` the drawn surface [(name, triangles as point indices)] in drawn
    order. None when there is nothing to colour. `keep`: given, it gets every element's figure of each measure
    ("values", in the order of `tets`) - the section view colours the inside with them (engines/fea_section)."""
    from meshpipeline.engines.fea_quality import element_measures

    blocks = [np.asarray(b, dtype=np.int64) for b in (tets if isinstance(tets, (list, tuple)) else [tets]) if len(b)]
    if not blocks:
        return None
    # one block of one order (a mixed-order mesh is measured at its corners)
    T = blocks[0] if len(blocks) == 1 else (
        np.concatenate(blocks) if len({b.shape[1] for b in blocks}) == 1 else np.concatenate([b[:, :4] for b in blocks]))
    P = np.asarray(points, dtype=np.float64)
    q = quality or {}
    specs = _solid_specs(q, 2 if T.shape[1] == 10 else 1)
    wanted = set(patch_names) if patch_names else None
    drawn = [(n, np.asarray(polys, dtype=np.int64).reshape(-1, 3)) for n, polys in patches
             if polys and (wanted is None or n in wanted) and all(len(p) == 3 for p in polys)]
    if not drawn:
        return None
    tris = np.concatenate([t for _n, t in drawn])
    first, second = behind(T, tris)
    used = np.unique(np.concatenate([first[first >= 0], second[second >= 0]]))
    if not len(used):
        return None
    m = element_measures(P[T[used]])
    at = np.full(len(T), -1, dtype=np.int64)
    at[used] = np.arange(len(used))
    per_face: dict[str, np.ndarray] = {}
    for s in specs:
        vals = np.asarray(m[s["figure"]], dtype=np.float64)
        a = np.where(first >= 0, vals[at[np.maximum(first, 0)]], np.nan)
        b = np.where(second >= 0, vals[at[np.maximum(second, 0)]], np.nan)
        # the worse of the two sides
        per_face[s["key"]] = np.fmin(a, b) if s["low"] else np.fmax(a, b)
    # THE WHOLE MESH: the interior's worst elements as hot spots, and the counts where the result has none
    hot: list[dict] = []
    counted: dict[str, int] = {}
    # RESULT-4: every element's value of each measure, kept (4 bytes an element a measure) for its spread
    whole_vals: dict[str, np.ndarray] = {}
    # ... and of each figure a limit the user typed reads, past somewhere (engines/fea_requirements.FIGURES)
    from meshpipeline.engines.fea_requirements import FIGURES, ask_figures
    from meshpipeline.render.quality_spread import typed_asks
    asks = [a for a in typed_asks(q) if (a["measure"], a["op"]) in FIGURES]
    ask_vals: dict[str, np.ndarray] = {}
    largest = None                                          # each element's largest angle between faces, for its plot
    if len(T) <= MAX_ELEMENTS_MEASURED:
        ask_vals = {FIGURES[(a["measure"], a["op"])]: np.empty(len(T), dtype=np.float64) for a in asks}
        cand: dict[str, list] = {s["key"]: [] for s in specs}
        whole_vals = {s["key"]: np.empty(len(T), dtype=np.float32) for s in specs}
        largest = np.empty(len(T), dtype=np.float32)
        for s0 in range(0, len(T), _CHUNK):
            X = P[T[s0:s0 + _CHUNK]]
            mm = element_measures(X)
            cen = X[:, :4].mean(axis=1)
            largest[s0:s0 + len(X)] = mm["max_dihedral"]
            if ask_vals:
                af = ask_figures(X)
                for fig, arr in ask_vals.items():
                    arr[s0:s0 + len(X)] = af[fig]
            for s in specs:
                v = np.asarray(mm[s["figure"]], dtype=np.float64)
                whole_vals[s["key"]][s0:s0 + len(v)] = np.nan_to_num(v, nan=np.nan, posinf=ENDLESS, neginf=-ENDLESS)
                past = v < s["limit"] if s["low"] else v > s["limit"]
                counted[s["key"]] = counted.get(s["key"], 0) + int(np.count_nonzero(past))
                cand[s["key"]].extend(_hot(s["key"], v, cen, s["limit"], s["low"], s.get("best", 0.0)))
        for s in specs:
            rows = cand[s["key"]]
            v = np.array([h["value"] for h in rows])
            if len(rows):
                c = np.array([[h["x"], h["y"], h["z"]] for h in rows])
                hot += _hot(s["key"], v, c, s["limit"], s["low"], s.get("best", 0.0))
    metrics = {}
    for s in specs:
        n_over = s["n_over"] if isinstance(s["n_over"], int) and not isinstance(s["n_over"], bool) else counted.get(
            s["key"], int(np.count_nonzero(per_face[s["key"]] < s["limit"] if s["low"] else per_face[s["key"]] > s["limit"])))
        whole = per_face[s["key"]]
        if s["low"]:
            worst_hot = [h["value"] for h in hot if h["metric"] == s["key"]]
            whole = np.concatenate([whole, np.asarray(worst_hot, dtype=np.float64)])
        else:
            whole = np.concatenate([whole, np.asarray([h["value"] for h in hot if h["metric"] == s["key"]])])
        # the worst is the whole mesh's, every element measured: an element inside the part that is not past the limit
        # (so no hot spot) is still the worst one (#1130: at 0.1 the shaft's interior 0.153 read as the surface's 0.194)
        if s["key"] in whole_vals:
            whole = np.concatenate([whole, whole_vals[s["key"]].astype(np.float64)])
        metrics[s["key"]] = _metric(s["label"], s["unit"], s["limit"], whole, n_over, len(T), low=s["low"],
                                    best=s.get("best"), floor=s.get("floor"), source=s["source"])
    # EACH ELEMENT'S SIZE, the panel's own figure (its mean corner edge, engineer/gmsh_facts._edge_lengths), in the
    # mesh's unit: "Colour by size" colours the faces by the element behind them and the section's cut by the element
    # itself, over the elements' range (live run 3, 15 Dec: size coloured nothing on a cut, and the faces' own edges
    # read 0.18-2.34 mm beside a panel saying 0.243-3.71)
    size_all = None
    if len(T) <= MAX_ELEMENTS_MEASURED:
        size_all = np.empty(len(T), dtype=np.float32)
        pairs = ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3))
        for s0 in range(0, len(T), _CHUNK):
            X = P[T[s0:s0 + _CHUNK, :4]]
            size_all[s0:s0 + len(X)] = sum(np.linalg.norm(X[:, a] - X[:, b], axis=1) for a, b in pairs) / 6.0
        whole_vals["size"] = size_all
    if keep is not None and whole_vals:
        keep["values"] = whole_vals
    _spreads_of_solid(metrics, specs, whole_vals, per_face, P, T, tris)
    typed = _asks_of_solid(asks, ask_vals, specs, P, T)
    out_patches: dict[str, dict] = {}
    at0 = 0
    for name, t in drawn:
        n = len(t)
        out_patches[name] = {**{f"{s['key']}_b64": _b64(per_face[s["key"]][at0:at0 + n]) for s in specs}, "count": n}
        if size_all is not None:
            own = np.where(first[at0:at0 + n] >= 0, first[at0:at0 + n], second[at0:at0 + n])
            out_patches[name]["size_b64"] = _b64(np.where(own >= 0, size_all[np.maximum(own, 0)], np.nan))
        at0 += n
    logger.info("FEA viewer quality fields: %d tetrahedra, %d surface triangles, %d hot spot(s)",
                len(T), len(tris), len(hot))
    plots: dict = {}
    if largest is not None and size_all is not None:
        # THE PLOT VIEW'S SPREADS (render/plot_spreads): every element, the limits the result reads
        from meshpipeline.engines.fea_quality import limits_for
        from meshpipeline.render import plot_spreads as PS
        seen = PS.on_surface(len(T), first, second)
        for s in specs:
            PS.add(plots, s["key"], whole_vals[s["key"]], limit=s["limit"], low=s["low"], seen=seen)
        PS.add(plots, "max_dihedral", largest, seen=seen,
               limit=next(r[3] for r in limits_for(1) if r[0] == "fea_max_dihedral_deg"))
        PS.add(plots, "size", size_all, scale=unit_mm, seen=seen)
        PS.add_step(plots, size_all, [(T[:, :4], _TET_FACES)], seen)
    return {"basis": "element_behind", "noun": "element", "metrics": metrics, "patches": out_patches,
            "hotspots": hot, **({"asks": typed} if typed else {}), **plots,
            **({"element_size": {"min": float(size_all.min()), "max": float(size_all.max())}}
               if size_all is not None and len(size_all) else {})}


def _asks_of_solid(asks: list, ask_vals: Mapping[str, np.ndarray], specs: list[dict], P: np.ndarray,
                   T: np.ndarray) -> dict:
    """RESULT-4: each limit the user typed, past somewhere, counted and placed over every tetrahedron by the figure it
    reads - the report's own count; the map's aspect ratio colours it when the map reads the user's limit. {} past the
    whole-mesh cap (the row stays words with the report's count). Never raises."""
    from meshpipeline.engines.fea_requirements import FIGURES
    from meshpipeline.render.quality_spread import ask_spread
    out: dict = {}
    try:
        for a in asks:
            fig = FIGURES[(a["measure"], a["op"])]
            if fig not in ask_vals:
                continue
            spec = next((s for s in specs if s["figure"] == fig and s["source"] == FROM_YOU
                         and abs(float(s["limit"]) - a["limit"]) <= 1e-9 * max(1.0, abs(a["limit"]))), None)
            got = ask_spread(ask_vals[fig], a, centres=lambda ix: P[T[ix, :4]].mean(axis=1), noun="element",
                             metric=spec["key"] if spec else None)
            if got:
                out[a["id"]] = got
    except Exception:  # noqa: BLE001 - a typed limit's places are never worth the heatmap
        logger.warning("typed limits not placed", exc_info=True)
    return out


def _spreads_of_solid(metrics: dict, specs: list[dict], whole_vals: Mapping[str, np.ndarray],
                      per_face: Mapping[str, np.ndarray], P: np.ndarray, T: np.ndarray, tris: np.ndarray) -> None:
    """RESULT-4: each measure's spread - over every tetrahedron when the whole mesh was measured, else over the
    drawn surface's elements (said: `measured_on` "surface"). Never raises."""
    from meshpipeline.render.quality_spread import spread
    try:
        for s in specs:
            key = s["key"]
            if key not in metrics:
                continue
            if key in whole_vals:
                got = spread(whole_vals[key], s["limit"], low=s["low"],
                             centres=lambda ix: P[T[ix, :4]].mean(axis=1), noun="element")
            else:
                vals = per_face[key]
                got = spread(vals, s["limit"], low=s["low"],
                             centres=lambda ix: P[tris[ix]].mean(axis=1), noun="surface triangle")
                if got:
                    got["measured_on"] = "surface"
            if got:
                metrics[key]["spread"] = got
    except Exception:  # noqa: BLE001 - a spread is never worth the heatmap
        logger.warning("FEA quality spreads not measured", exc_info=True)


# ------------------------------------------------------------------------------- the shell ----

#: (key, label, unit, quad figure, triangle figure, verdict figure of shell_quality.LIMITS, low, best, floor,
#: requirement measure, its op) - the shell's measures as the result names them (engines/shell_delivery.LABELS)
_SHELL: tuple[tuple[Any, ...], ...] = (
    ("aspect_ratio", "aspect ratio", "", "aspect", "aspect", "aspect", False, None, 1.0, "aspect_ratio", "<="),
    ("warp", "warp", "°", "warp_deg", None, "warp_deg", False, None, 0.0, "warpage", "<="),
    ("skew", "skew", "°", "skew_deg", "skew_deg", "skew_deg", True, 90.0, None, "skew", ">="),
    ("min_angle", "smallest corner angle", "°", "min_angle_quad", "min_angle_tria", "min_angle", True, None, None,
     "min_angle", ">="),
    ("max_angle", "largest corner angle", "°", "max_angle_quad", "max_angle_tria", "max_angle", False, None, None,
     "max_angle", "<="),
    # (the one shell Jacobian, shell_quality.JACOBIAN: the verdict's figure and the user's own limit's alike)
    ("jacobian", "Jacobian", "", "jacobian", None, "jacobian", True, 1.0, None, "jacobian", ">="),
    ("taper", "taper", "", "taper", None, "taper", False, None, 0.0, "taper", "<="),
)


def shell_fields(points, patches: Sequence[tuple[str, Sequence]], quality: Mapping | None,
                 patch_names: Sequence[str] | None = None, shell_quality: Mapping | None = None, *,
                 skin: bool = False, unit_mm: float = 1000.0) -> dict | None:
    """`quality_fields` for a delivered shell: `patches` the drawn elements [(name, polygons of 3 or 4 point
    indices)] in drawn order - each polygon one element. `shell_quality`: the measured record the result
    reads (quality.json's `shell_quality` when not given). `skin`: the model has solid elements, so some drawn
    polygons are the faces of solids, not elements (said so by the spreads)."""
    from meshpipeline.engines.shell_quality import LIMITS, quad_measures, tria_measures

    P = np.asarray(points, dtype=np.float64)
    q = quality or {}
    sq = shell_quality if isinstance(shell_quality, Mapping) else (q.get("shell_quality") or {})
    past = sq.get("past_limits") or {}
    verdict = {k: (op, lim) for k, op, lim, _s in LIMITS}
    wanted = set(patch_names) if patch_names else None
    drawn = [(n, list(polys)) for n, polys in patches if polys and (wanted is None or n in wanted)]
    if not drawn:
        return None
    polys = [p for _n, ps in drawn for p in ps]
    sizes = np.fromiter((len(p) for p in polys), dtype=np.int64, count=len(polys))
    is_q, is_t = sizes == 4, sizes == 3
    quads = np.asarray([p for p in polys if len(p) == 4], dtype=np.int64).reshape(-1, 4)
    trias = np.asarray([p for p in polys if len(p) == 3], dtype=np.int64).reshape(-1, 3)
    asks = {spec[0]: user_limit(q, spec[9], spec[10]) for spec in _SHELL}
    extra = any(asks.values())
    qm = quad_measures(P, quads, extra=True) if len(quads) else {}     # (the Jacobian is an extra figure)
    tm = tria_measures(P, trias, extra=extra) if len(trias) else {}
    n = len(polys)
    metrics: dict[str, dict] = {}
    per_face: dict[str, np.ndarray] = {}
    plots: dict = {}                                        # the plot view's spreads (render/plot_spreads)
    from meshpipeline.render import plot_spreads as PS
    on = {"noun": "surface face", "where": "surface"} if skin else {}
    for key, label, unit, qk, tk, vk, low, best, floor, measure, op in _SHELL:
        asked = asks[key]
        corner = vk in ("min_angle", "max_angle")
        # the corner angles: a quad and a triangle have their own limits; one map line holds one, so the map
        # reads the quads' (the triangles' figures are the result's own rows) - unless the user's limit holds
        # both shapes, or the shell has no quads
        use_t = tk is not None and (not corner or asked is not None or not len(quads))
        use_q = qk is not None and len(quads) > 0
        if corner:
            vk = (vk + "_quad") if len(quads) else (vk + "_tria")
        if asked is not None:
            from meshpipeline.engines.shell_requirements import figures_of
            fig = figures_of({"measure": measure, "op": op, "shape": asked.get("shape") or "any"})
            qk = fig.get("quad") if use_q else None
            tk = fig.get("tria") if use_t else None
            limit = float(asked["limit_target"])
            n_over = asked.get("outside")
            source = FROM_YOU
        else:
            if vk not in verdict:
                continue
            limit = verdict[vk][1]
            n_over = past.get(vk)
            source = FROM_RESULT
            if not use_t:
                tk = None
        vals = np.full(n, np.nan)
        if use_q and qk and qk in qm:
            vals[is_q] = qm[qk]
        if tk and tk in tm:
            vals[is_t] = tm[tk]
        if not np.isfinite(vals).any():
            continue
        if corner:
            ideal = 90.0 if len(quads) else 60.0
            best, floor = (ideal, None) if low else (None, ideal)
        if not isinstance(n_over, int) or isinstance(n_over, bool):
            n_over = int(np.count_nonzero(vals < limit if low else vals > limit))
        per_face[key] = vals
        metrics[key] = _metric(label, unit, limit, vals, n_over, n, low=low, best=best, floor=floor, source=source)
        # RESULT-4: the spread over the drawn elements - a plate element each on a shell; on a model's solid
        # parts a drawn face is the skin of an element, measured as a plate (its own rows are the solid's)
        from meshpipeline.render.quality_spread import spread
        got = spread(vals, limit, low=low, centres=lambda ix: _centres(P, [polys[i] for i in ix]),
                     noun="surface face" if skin else "element")
        if got:
            if skin:
                got["measured_on"] = "surface"
            metrics[key]["spread"] = got
        PS.add(plots, key, vals, limit=limit, low=low, **on)
    if not metrics:
        return None
    if not skin:
        PS.add_plates(plots, P, polys, unit_mm=unit_mm)
    out_patches: dict[str, dict] = {}
    at = 0
    for name, ps in drawn:
        k = len(ps)
        out_patches[name] = {**{f"{key}_b64": _b64(v[at:at + k]) for key, v in per_face.items()}, "count": k}
        at += k
    return {"basis": "element", "noun": "element", "metrics": metrics, "patches": out_patches, "hotspots": [], **plots}



# ------------------------------------------------------------------------------- an analysis model's solids ----

#: the analysis model's solid elements, kept beside its viewer surface by engines/model_route (its mesh.msh holds only
#: the solids' outer skin): every node (mm) and each solid block's 0-based corner rows, so the view can measure EVERY
#: element - the counts the result, the card and the report say are of the whole mesh, never of its skin
MODEL_SOLID_FILE = "model_solid.npz"
#: (solid_shape.LIMITS key, metric key, label, unit, low, best, floor) - the model's measures, keyed as the result's rows
#: link them (render/quality_spread.ROW_METRIC); the label's part in brackets only when the model has both shapes
_MODEL: tuple[tuple[Any, ...], ...] = (
    ("aspect", "solid_aspect", "edge ratio", "", False, None, 1.0),
    ("scaled_jacobian_brick", "scaled_jacobian", "scaled Jacobian (hexahedra and wedges)", "", True, 1.0, None),
    ("scaled_jacobian_tet", "solid_scaled_jacobian_tet", "scaled Jacobian (tetrahedra and pyramids)", "", True, 1.0,
     None),
    ("min_angle_quad", "solid_min_angle_quad", "smallest corner angle (four-sided faces)", "°", True, 90.0, None),
    ("max_angle_quad", "solid_max_angle_quad", "largest corner angle (four-sided faces)", "°", False, None, 90.0),
    ("min_angle_tria", "solid_min_angle_tria", "smallest corner angle (three-sided faces)", "°", True, 60.0, None),
    ("max_angle_tria", "solid_max_angle_tria", "largest corner angle (three-sided faces)", "°", False, None, 60.0),
    ("warp_deg", "solid_warp_deg", "warp", "°", False, None, 0.0),
)
#: a limit the user typed on a model's solid elements, coloured as a measure of its own when no measure of the result
#: reads the same elements by the same figure (a mixed model's edge ratio): measure -> (label, unit, best, floor)
_MODEL_ASKED: dict[str, tuple[str, str, float | None, float | None]] = {
    "aspect_ratio": ("edge ratio", "", None, 1.0), "jacobian": ("scaled Jacobian", "", 1.0, None),
    "min_angle": ("smallest corner angle", "°", 90.0, None), "max_angle": ("largest corner angle", "°", None, 60.0),
    "warpage": ("warp", "°", None, 0.0)}
_QUAD = np.dtype([("a", "<i8"), ("b", "<i8"), ("c", "<i8"), ("d", "<i8")])


def save_model_solid(workspace, model, *, view_scale: float = 1.0e-3) -> bool:
    """Keep the solid elements of an analysis model (engines/model_deck.Model, nodes in mm) beside its viewer surface;
    `view_scale`: the viewer's length per mm (model_route writes the surface in metres). False when the model has no
    solid element or the file could not be written (logged) - the view then measures its skin as before."""
    from pathlib import Path

    from meshpipeline.engines.solid_shape import KINDS
    try:
        blocks = [(b.kind, np.asarray(b.conn, dtype=np.int64) - 1) for b in model.blocks
                  if b.kind in KINDS and len(b.conn)]
        if not blocks:
            return False
        arrays: dict[str, np.ndarray] = {"x_mm": np.asarray(model.nodes, dtype=np.float64),
                                         "view_scale": np.asarray(float(view_scale))}
        for i, (kind, conn) in enumerate(blocks):
            arrays[f"b{i}_{kind}"] = conn.astype(np.int32 if conn.max(initial=0) < 2**31 - 1 else np.int64)
        np.savez_compressed(Path(workspace) / MODEL_SOLID_FILE, **arrays)
        return True
    except Exception:  # noqa: BLE001 - the view falls back to its skin; the model is made
        logger.warning("model solid elements not kept for the view", exc_info=True)
        return False


def load_model_solid(workspace) -> dict | None:
    """{"x_mm", "view_scale", "blocks": [(kind, 0-based corner rows)]} of MODEL_SOLID_FILE, or None."""
    from pathlib import Path
    f = Path(workspace) / MODEL_SOLID_FILE
    if not f.is_file():
        return None
    with np.load(f) as z:
        names = sorted((k for k in z.files if k.startswith("b") and "_" in k), key=lambda k: int(k[1:k.index("_")]))
        return {"x_mm": np.asarray(z["x_mm"], dtype=np.float64), "view_scale": float(z["view_scale"]),
                "blocks": [(k[k.index("_") + 1:], np.asarray(z[k], dtype=np.int64)) for k in names]}


def _face_keys(rows: np.ndarray) -> np.ndarray:
    """Sorted corner ids of faces of 3 or 4 corners (a triangle padded with -1), as one comparable record each."""
    r = np.asarray(rows, dtype=np.int64)
    if r.shape[1] == 3:
        r = np.concatenate([np.full((len(r), 1), -1, dtype=np.int64), r], axis=1)
    return np.ascontiguousarray(np.sort(r, axis=1)).view(_QUAD).ravel()


def model_fields(mesh: Mapping, workspace, quality: Mapping | None, names: Sequence[str] | None = None) -> dict | None:
    """`quality_fields` of an analysis model with solid elements: EVERY solid element measured as the result measures
    it (engines/solid_shape, the same limits and the same "at its limit is not past"), each drawn skin face carrying the
    figure of the element behind it, each measure's spread and count over all the elements it is read on (noun
    "element", never "surface face"), interior elements past a limit as hot spots. A plate body's drawn elements are
    measured as a shell's (shell_fields). None without MODEL_SOLID_FILE, or with nothing to colour."""
    from scipy.spatial import cKDTree

    from meshpipeline.engines import solid_shape as SS
    from meshpipeline.render.quality_spread import spread

    ms = load_model_solid(workspace)
    if not ms or not mesh or not mesh.get("patches"):
        return None
    wanted = set(names) if names else None
    drawn = [(n, list(polys)) for n, polys in mesh["patches"] if polys and (wanted is None or n in wanted)]
    if not drawn:
        return None
    s = ms["view_scale"]
    xv = ms["x_mm"] * s                                     # the model's nodes where the viewer draws them
    P = np.asarray(mesh["points"], dtype=np.float64)
    diag = float(np.linalg.norm(xv.max(axis=0) - xv.min(axis=0))) or 1.0
    d, node = cKDTree(xv).query(P)
    node = np.where(d <= 1e-6 * diag, node, -1)             # each drawn point's model node (-1: none)
    # every element's figures, one array per LIMITS key over all solid elements (NaN where it is not read)
    n_el = sum(len(c) for _k, c in ms["blocks"])
    vals = {key: np.full(n_el, np.nan) for key, *_r in SS.LIMITS}
    cen = np.empty((n_el, 3))
    owner_keys, owner_ids = [], []
    on = np.zeros(len(xv), dtype=bool)
    on[node[node >= 0]] = True
    at0 = 0
    for kind, conn in ms["blocks"]:
        corners = conn[:, :SS._CORNER_NODES[kind]]
        m = SS.element_measures(ms["x_mm"], corners, kind)
        for key, _label, kinds, _op, _limit, _src in SS.LIMITS:
            if kind in kinds:
                vals[key][at0:at0 + len(conn)] = np.asarray(m[SS._FIGURE.get(key, key)], dtype=np.float64)
        cen[at0:at0 + len(conn)] = xv[corners].mean(axis=1)
        near = np.nonzero(on[corners].sum(axis=1) >= 3)[0]  # only an element with a face on the skin can be behind it
        for f in SS.faces_of(kind):
            owner_keys.append(_face_keys(corners[near][:, list(f)]))
            owner_ids.append(near + at0)
        at0 += len(conn)
    fk = np.concatenate(owner_keys) if owner_keys else np.empty(0, dtype=_QUAD)
    fo = np.concatenate(owner_ids) if owner_ids else np.empty(0, dtype=np.int64)
    order = np.argsort(fk, kind="stable")
    fk, fo = fk[order], fo[order]
    # which element is behind each drawn face (-1: a plate, or a face no solid element has)
    solid_patches, plate_patches, behind_of = [], [], {}
    for name, polys in drawn:
        el = np.full(len(polys), -1, dtype=np.int64)
        for k in (3, 4):
            ix = [i for i, p in enumerate(polys) if len(p) == k]
            if not ix:
                continue
            ids = node[np.asarray([polys[i] for i in ix], dtype=np.int64)]
            ok = (ids >= 0).all(axis=1)
            if not ok.any() or not len(fk):
                continue
            q = _face_keys(ids[ok])
            pos = np.minimum(np.searchsorted(fk, q), len(fk) - 1)
            hit = fk[pos] == q
            sel = np.asarray(ix)[ok][hit]
            el[sel] = fo[pos[hit]]
        behind_of[name] = el
        (solid_patches if (el >= 0).any() else plate_patches).append((name, polys))
    if not solid_patches:
        return None
    metrics: dict[str, dict] = {}
    plots: dict = {}                                        # the plot view's spreads (render/plot_spreads)
    from meshpipeline.render import plot_spreads as PS
    seen = PS.on_surface(n_el, *behind_of.values())
    per_patch: dict[str, dict] = {name: {"count": len(polys)} for name, polys in drawn}
    hot: list[dict] = []
    has = {key: bool(np.isfinite(v).any()) for key, v in vals.items()}
    for (key, mkey, label, unit, low, best, floor), lim in zip(
            _MODEL, (next(r for r in SS.LIMITS if r[0] == k) for k, *_x in _MODEL), strict=True):
        v = vals[key]
        if not has[key]:
            continue
        op, limit = lim[3], float(lim[4])
        # (a value AT its limit is not past it, as the result reads it: shipped as the limit, so the view's own
        # comparison and the count agree)
        v = np.where(np.abs(v - limit) <= SS._eps(limit), limit, v)
        past = SS._past(v, op, limit)
        twin = {"scaled_jacobian_brick": "scaled_jacobian_tet", "scaled_jacobian_tet": "scaled_jacobian_brick",
                "min_angle_quad": "min_angle_tria", "min_angle_tria": "min_angle_quad",
                "max_angle_quad": "max_angle_tria", "max_angle_tria": "max_angle_quad"}.get(key)
        said = label if twin and has.get(twin) else label.split(" (")[0]
        live = np.isfinite(v)
        metrics[mkey] = _metric(said, unit, limit, v, int(past.sum()), int(live.sum()), low=low, best=best,
                                floor=floor, source=FROM_RESULT)
        got = spread(v, limit, low=low, past=past, centres=lambda ix: cen[ix], noun="element")
        if got:
            metrics[mkey]["spread"] = got
        PS.add(plots, mkey, v, limit=limit, low=low, past=past, seen=seen)
        hot += _hot(mkey, v, cen, limit, low, best if best is not None else 0.0)
        for name, _polys in solid_patches:
            el = behind_of[name]
            per_patch[name][f"{mkey}_b64"] = _b64(np.where(el >= 0, v[np.maximum(el, 0)], np.nan))
    if plate_patches:
        plates = shell_fields(P, plate_patches, quality)
        for key, md in ((plates or {}).get("metrics") or {}).items():
            metrics.setdefault(key, md)
        for name, row in ((plates or {}).get("patches") or {}).items():
            per_patch[name].update({k: v for k, v in row.items() if k != "count"})
    solids = [(c[:, :SS._CORNER_NODES[k]], SS.faces_of(k)) for k, c in ms["blocks"]]
    sizes = np.concatenate([np.mean([np.linalg.norm(ms["x_mm"][c[:, a]] - ms["x_mm"][c[:, b]], axis=1)
                                     for a, b in SS._EDGES[k]], axis=0) for k, c in ms["blocks"]])
    PS.add(plots, "size", sizes, seen=seen)
    PS.add_step(plots, sizes, solids, seen)
    asks = _asks_of_model(quality, ms, vals, metrics, per_patch, solid_patches, behind_of, cen)
    # every patch carries every measure (NaN where it does not apply: the view leaves it calm)
    for name, polys in drawn:
        for key in metrics:
            per_patch[name].setdefault(f"{key}_b64", _b64(np.full(len(polys), np.nan)))
    # the rows no measure reads (the elements past any of Nastran's own checks): their elements' places, in the view's
    # lengths
    places = {}
    try:
        from types import SimpleNamespace

        from meshpipeline.render.quality_spread import WORST_CAP
        got = SS.places(SimpleNamespace(nodes=ms["x_mm"], blocks=[SimpleNamespace(kind=k, conn=c + 1)
                                                                   for k, c in ms["blocks"]]), cap=WORST_CAP)
        p = got.get("solid_nastran_past")
        if p and p.get("past"):
            places["solid_nastran_past"] = {"past": int(p["past"]), "unit": "view",
                                            "worst": [[w[0] * s, w[1] * s, w[2] * s, w[3]] for w in p["worst"]]}
    except Exception:  # noqa: BLE001 - places are a convenience
        logger.warning("model solid places not measured", exc_info=True)
    logger.info("FEA viewer quality fields: a model of %d solid elements, %d drawn patches", n_el, len(drawn))
    out = {"basis": "element_behind", "noun": "element", "metrics": metrics, "patches": per_patch, "hotspots": hot,
           "elements": int(n_el), **plots}
    if places:
        out["row_places"] = places
    if asks:
        out["asks"] = asks
    checks = _solver_checks_of_model(ms, xv, P, plate_patches)
    if checks:
        out["solver_checks"] = checks
    return out


def _asks_of_model(quality: Mapping | None, ms: Mapping, vals: Mapping[str, np.ndarray], metrics: dict,
                   per_patch: dict, solid_patches: list, behind_of: Mapping[str, np.ndarray], cen: np.ndarray) -> dict:
    """RESULT-4: each limit the user typed, past somewhere, counted and placed over EVERY solid element by the figure
    it reads (engines/solid_shape.asked_values - the report's own count, engines/promises.model_limit_rows). Coloured
    by the result's measure of the same elements by the same figure when there is one (a model of hexahedra's edge
    ratio: its line moves to the user's limit while the row is chosen), else by a measure of its own at the user's
    limit ("edge ratio (your limit)": a mixed model's edge ratio reads its tetrahedra too). Never raises."""
    from meshpipeline.engines import solid_shape as SS
    from meshpipeline.engines.mesh_requirements import AT_LIMIT_TOL
    from meshpipeline.render.quality_spread import ask_spread, typed_asks
    out: dict = {}
    try:
        for a in typed_asks(quality):
            v = SS.asked_values(ms["x_mm"], ms["blocks"], a["measure"], a["op"])
            live = np.flatnonzero(np.isfinite(v)) if v is not None else np.zeros(0, dtype=np.int64)
            if not len(live):
                continue
            same = np.isfinite(v)
            mk = next((k for key, k, *_r in _MODEL if k in metrics and np.array_equal(np.isfinite(vals[key]), same)
                       and np.allclose(vals[key][live], v[live], rtol=1e-12, atol=0.0)), None)
            got = ask_spread(v[live], a, centres=lambda ix, live=live: cen[live[ix]], noun="element",
                             metric=mk)
            if not got:
                continue
            if mk is None and a["measure"] in _MODEL_ASKED:
                label, unit, best, floor = _MODEL_ASKED[a["measure"]]
                lim, low = float(a["limit"]), a["op"] == ">="
                # (a value AT the user's limit is inside it, as the report reads it: shipped as the limit)
                shown = np.where(np.abs(v - lim) <= AT_LIMIT_TOL * max(1.0, abs(lim)), lim, v)
                mk = f"solid_asked_{a['id']}"
                metrics[mk] = _metric(f"{label} (your limit)", unit, lim, shown, int(got["spread"]["past"]),
                                      len(live), low=low, best=best, floor=floor, source=FROM_YOU)
                metrics[mk]["spread"] = got["spread"]
                for name, _polys in solid_patches:
                    el = behind_of[name]
                    per_patch[name][f"{mk}_b64"] = _b64(np.where(el >= 0, shown[np.maximum(el, 0)], np.nan))
                got["metric"] = mk
            out[a["id"]] = got
    except Exception:  # noqa: BLE001 - a typed limit's places are never worth the heatmap
        logger.warning("typed limits on the model not placed", exc_info=True)
    return out


def _solver_checks_of_model(ms: Mapping, xv: np.ndarray, P: np.ndarray, plate_patches: list) -> dict | None:
    """RESULT-7: the model's EVERY solid element (and its plates) counted against each solver's own default limits -
    never the skin's drawn faces read as plates. Places in the view's lengths. None on failure."""
    try:
        from meshpipeline.render.solver_checks import fea
        kinds = {"CHEXA": "hex", "CPENTA": "wedge", "CTETRA": "tet", "CPYRAM": "pyr"}
        polys = [p for _n, ps in plate_patches for p in ps]
        off = len(xv)
        q = np.asarray([p for p in polys if len(p) == 4], dtype=np.int64).reshape(-1, 4) + off
        t = np.asarray([p for p in polys if len(p) == 3], dtype=np.int64).reshape(-1, 3) + off
        return fea(np.concatenate([xv, np.asarray(P, dtype=np.float64)]),
                   solids=[(kinds[k], c) for k, c in ms["blocks"] if k in kinds], plates=[("quad", q), ("tria", t)])
    except Exception:  # noqa: BLE001 - the choice is a convenience; the heatmap stands without it
        logger.warning("model solver checks not counted", exc_info=True)
        return None


# ------------------------------------------------------------------------------- the hook ----

def fields_for(mesh: Mapping | None, workspace, *, shell: bool, names: Sequence[str] | None = None,
               keep: dict | None = None) -> dict | None:
    """The fields of a mesh in read_msh's by-face form (a solid needs its `tets`), against the workspace's
    quality.json; None when there is nothing to colour."""
    if not mesh or not mesh.get("patches"):
        return None
    import json
    from pathlib import Path

    try:
        quality = json.loads((Path(workspace) / "quality.json").read_text())
    except (OSError, ValueError):
        quality = {}
    if shell:
        # AN ANALYSIS MODEL WITH SOLID ELEMENTS (engines/model_route): its every element measured, the skin coloured
        # by the element behind each face - its plates as a shell's
        got = model_fields(mesh, workspace, quality, names)
        if got:
            return got
        return shell_fields(mesh["points"], mesh["patches"], quality, names,
                            skin=any(len(c) for c in mesh.get("cells") or ()))
    if not mesh.get("tets"):
        return None
    return solid_fields(mesh["points"], mesh["tets"], mesh["patches"], quality, names, keep=keep)


def _centres(points: np.ndarray, polys: Sequence) -> np.ndarray:
    return np.asarray([points[np.asarray(p, dtype=np.int64)].mean(axis=0) for p in polys], dtype=np.float64)


def remap(fields: Mapping, full: Mapping, shown: Mapping) -> dict:
    """`fields` of the `full` surface carried onto a thinned copy of it (`shown`, engines/gmsh/viewer_surface
    .downsample): every drawn triangle takes the WORST value of the full surface's elements nearest it, so a
    bad element is never thinned out of sight - the stand-in view of a mesh kept in the bucket."""
    from scipy.spatial import cKDTree

    full_p = np.asarray(full["points"], dtype=np.float64)
    shown_p = np.asarray(shown["points"], dtype=np.float64)
    full_by = dict(full["patches"])
    metrics = fields.get("metrics") or {}
    # the workspace's measures beside them (render/surface_extras.WS_METRICS: a CAD distance by its worst, as these)
    metrics = {**metrics, **{k: v for k, v in (fields.get("workspace_metrics") or {}).items() if k not in metrics}}
    out_patches: dict[str, dict] = {}
    for name, polys in shown["patches"]:
        src = (fields.get("patches") or {}).get(name)
        fpolys = full_by.get(name)
        if not src or not fpolys or not polys:
            continue
        near = cKDTree(_centres(shown_p, polys)).query(_centres(full_p, fpolys))[1]
        row: dict = {"count": len(polys)}
        for key, md in metrics.items():
            b = src.get(f"{key}_b64")
            if not b:
                continue
            vals = np.frombuffer(base64.b64decode(b), dtype="<f4").astype(np.float64)
            got = np.full(len(polys), np.nan)
            (np.fmin if md.get("low") else np.fmax).at(got, near, vals)
            row[f"{key}_b64"] = _b64(got)
        if src.get("size_b64"):
            # each element's size, carried as the mean of the full surface's elements nearest a drawn triangle (a
            # size is no problem to keep in sight: the range stays the elements' own, fields["element_size"])
            vals = np.frombuffer(base64.b64decode(src["size_b64"]), dtype="<f4").astype(np.float64)
            tot, cnt = np.zeros(len(polys)), np.zeros(len(polys))
            ok = np.isfinite(vals)
            np.add.at(tot, near[ok], vals[ok])
            np.add.at(cnt, near[ok], 1.0)
            row["size_b64"] = _b64(np.where(cnt > 0, tot / np.maximum(cnt, 1.0), np.nan))
        out_patches[name] = row
    return {**fields, "patches": out_patches, "thinned": True}


def attach(resp: dict, mesh: Mapping | None, workspace, *, shell: bool, keep: dict | None = None) -> None:
    """Add `quality_fields` to an FEA viewer response, or leave it untouched (a heatmap is never worth the
    mesh: every failure is logged and swallowed). A mesh kept in the bucket brings the fields its stand-in was
    written with (engines/bucket_files.write_stand_ins)."""
    try:
        if not resp or not mesh or not mesh.get("patches"):
            return
        fields = mesh.get("quality_fields")
        kept = keep if keep is not None else {}
        if not fields:
            names = [str(p["name"]) for p in (resp.get("patches") or []) if isinstance(p, dict) and p.get("name")]
            fields = fields_for(mesh, workspace, shell=shell, names=names, keep=kept)
        if fields and "summary" not in fields:
            # the workspace's size-type measures (render/surface_extras): new keys only, never a reason to lose the map
            from meshpipeline.render import surface_extras
            surface_extras.fea(fields, mesh, workspace, shell=shell, unit=str(resp.get("mesh_units") or "m"),
                               element_sizes=(kept.get("values") or {}).get("size"))
        if fields:
            # RESULT-7: the elements counted against each solver's own default limits, for "Check against"
            if "solver_checks" not in fields:
                try:
                    from meshpipeline.render.solver_checks import attach_fea
                    attach_fea(fields, mesh, shell=shell)
                except Exception:  # noqa: BLE001 - the choice is a convenience; the heatmap stands without it
                    logger.exception("solver checks unavailable - the result offers only its own limits")
            resp["quality_fields"] = fields
    except Exception:  # noqa: BLE001 - a heatmap is never worth a delivery
        logger.exception("FEA viewer quality fields unavailable - the mesh ships without a heatmap")


__all__ = ["MAX_ELEMENTS_MEASURED", "MAX_HOTSPOTS_PER_METRIC", "MODEL_SOLID_FILE", "PERFECT_DIHEDRAL", "attach",
           "behind", "fields_for", "load_model_solid", "model_fields", "remap", "save_model_solid", "shell_fields",
           "solid_fields", "user_limit"]
