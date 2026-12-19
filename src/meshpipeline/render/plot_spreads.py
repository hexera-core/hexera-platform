# Responsibility: THE PLOT VIEW'S SPREADS OF ONE MESH - how many elements sit at each value of each number measured on
#   them (shape, size, angles, the step in size between neighbours, and on a flow mesh's walls the layers) - counted on
#   the worker where the values are, and read back for the page as counts only.
# Owns: `quality_fields.spreads` (one record per measure), the bars every mesh shares (so two builds lie over each other
#   bar on bar), the step in size between neighbours, the words and order of the measures, and what an older mesh's
#   stored arrays still give.
# Boundaries: counting and packing only. It judges nothing: a limit and which elements are past it are the caller's, the
#   ones the result reads. Today's `metrics` and their spreads are never changed. A measure not taken is absent, never
#   zero, and nothing that goes wrong here may cost the user the mesh or the heatmap.
# Collaborates with: render/face_quality.py (a flow mesh's faces and cells), engines/fea_view_quality.py (an FEA mesh's
#   elements), render/surface_extras.py (the walls' layers), render/grid_payload.py (the stored payload),
#   api/v1/workspace/builds.py (serves them), engineer/ws_tools/chat_screen.py (Opus's plot).
from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: where the worker keeps the records, beside `metrics` (never in it)
KEY = "spreads"
#: the version of the record kept beside the stored mesh: one written by an older rule is made again
VERSION = 1
NAME = "viewer_spreads.json"
#: the most bars of one measure
MAX_BARS = 40
#: the step in size is counted up to this many elements (about 100 bytes an element while it runs)
MAX_ELEMENTS = 5_000_000

#: measure -> (the words in the picker, the unit shown). Order is the picker's: how good the elements are, then their
#: size and how it changes, then the walls.
MEASURES: dict[str, tuple[str, str]] = {
    "scaled_jacobian": ("Element shape", ""),
    "solid_scaled_jacobian_tet": ("Element shape, tetrahedra", ""),
    "jacobian": ("Element shape", ""),
    "non_ortho": ("Non-orthogonality", "°"),
    "skewness": ("Skewness", ""),
    "size": ("Element size", "mm"),
    "size_step": ("Growth between neighbours", ""),
    "max_dihedral": ("Largest angle", "°"),
    "max_angle": ("Largest angle", "°"),
    "solid_max_angle_quad": ("Largest angle, four-sided faces", "°"),
    "solid_max_angle_tria": ("Largest angle, three-sided faces", "°"),
    "min_dihedral": ("Smallest angle", "°"),
    "min_angle": ("Smallest angle", "°"),
    "solid_min_angle_quad": ("Smallest angle, four-sided faces", "°"),
    "solid_min_angle_tria": ("Smallest angle, three-sided faces", "°"),
    "aspect_ratio": ("Aspect ratio", ""),
    "solid_aspect": ("Edge ratio", ""),
    "warp": ("Warp", "°"),
    "solid_warp_deg": ("Warp", "°"),
    "skew": ("Skew", "°"),
    "taper": ("Taper", ""),
    "first_layer_mm": ("First layer height", "mm"),
    "layer_stack_mm": ("Wall layer thickness", "mm"),
    "layer_step": ("Growth along the wall layers", ""),
    "layers": ("Layers on the wall", ""),
    "y_plus_est": ("y+ estimate", ""),
}
#: the plot a mesh opens on: the first of these it has
DEFAULTS = ("scaled_jacobian", "solid_scaled_jacobian_tet", "jacobian", "non_ortho", "min_angle", "skewness",
            "aspect_ratio", "size")
#: measures read off stored per-face arrays when the mesh was finished before its spreads were counted
_FROM_FACES = ("size", "first_layer_mm", "layers", "y_plus_est")
_ON_WALL = ("first_layer_mm", "layer_stack_mm", "layer_step", "layers", "y_plus_est")


def label_of(key: str) -> str:
    return MEASURES[key][0] if key in MEASURES else str(key).replace("_", " ").strip().capitalize()


# ------------------------------------------------------------------------------------------------------- the bars ----

#: measure -> (from, to, step): the bars every mesh shares, in the measure's own values. A value outside them is held
#: in the end bar, and the record says so.
_LINEAR: dict[str, tuple[float, float, float]] = {
    "jacobian": (0.0, 1.0, 0.05), "non_ortho": (0.0, 90.0, 5.0), "skewness": (0.0, 6.0, 0.25),
    "size_step": (1.0, 3.0, 0.1), "layer_step": (0.5, 3.0, 0.1), "dihedral": (0.0, 180.0, 5.0),
    "angle": (0.0, 180.0, 5.0), "warp": (0.0, 40.0, 1.0), "skew": (0.0, 90.0, 5.0), "taper": (0.0, 1.0, 0.05),
}
#: bars per factor of ten, finest first: the finest that keeps a measure under MAX_LOG bars. Each is a part of the one
#: before, so two meshes' bars still meet.
_PER_TEN = (40, 20, 10, 5)
MAX_LOG = 26


def _linear_rule(key: str) -> tuple[float, float, float] | None:
    if key in _LINEAR:
        return _LINEAR[key]
    for part in ("jacobian", "dihedral", "angle", "warp"):
        if part in key:
            return _LINEAR[part]
    return None


def _edges(key: str, lo: float, hi: float) -> tuple[np.ndarray, str]:
    """(the bar edges covering lo..hi, "linear" | "log")."""
    if key == "layers":
        return np.arange(math.floor(lo), min(math.ceil(hi), math.floor(lo) + MAX_BARS - 1) + 2) - 0.5, "linear"
    rule = _linear_rule(key)
    if rule is not None:
        a, b, step = rule
        n = int(round((b - a) / step))
        i0 = min(n - 1, max(0, int(math.floor((lo - a) / step + 1e-9))))
        i1 = max(i0 + 1, min(n, int(math.ceil((hi - a) / step - 1e-9))))
        return np.round(a + step * np.arange(i0, i1 + 1), 10), "linear"
    # a length or a ratio: equal factors, not equal steps
    lo = lo if lo > 0 else hi * 1e-6
    for per in _PER_TEN:
        i0, i1 = math.floor(math.log10(lo) * per + 1e-9), math.ceil(math.log10(hi) * per - 1e-9)
        if i1 - i0 <= MAX_LOG or per == _PER_TEN[-1]:
            break
    i1 = max(i1, i0 + 1)
    i0 = max(i0, i1 - MAX_BARS)
    return 10.0 ** (np.arange(i0, i1 + 1) / per), "log"


def _sig(v: float) -> float:
    return float(f"{float(v):.6g}")


def count(key: str, values, *, noun: str = "element", where: str = "whole", scale: float = 1.0,
          limit: float | None = None, low: bool = False, past: np.ndarray | None = None,
          seen: np.ndarray | None = None) -> dict | None:
    """One measure's record: {noun, where, n, past, limit, low, scale, edges, counts, past_counts, held_low, held_high}.
    `seen`: which elements are on the drawn surface (the rest are inside the part): adds "seen_counts", one per bar.
    `values`: one per element (NaN where the measure does not apply); `scale`: to the unit shown. `past`: which are past
    the limit, when that is not simply `limit` (a boundary face has its own skewness bar). `where`: "whole" mesh, its
    "wall", or only its "surface". None when nothing was measured. Never raises."""
    try:
        v = np.asarray(values).reshape(-1).astype(np.float64) * float(scale)
        ok = np.isfinite(v)
        if key not in ("jacobian", "scaled_jacobian", "solid_scaled_jacobian_tet", "layers"):
            ok &= v >= 0.0
        gone = None if past is None else np.asarray(past, dtype=bool).reshape(-1)[ok]
        on = None if seen is None else np.asarray(seen, dtype=bool).reshape(-1)[ok]
        v = v[ok]
        if not len(v):
            return None
        lim = None if limit is None else float(limit) * float(scale)
        if gone is None:
            gone = np.zeros(len(v), dtype=bool) if lim is None else (v < lim if low else v > lim)
        # (a figure past any use - an endless aspect ratio - never sets the bars)
        top = float(v.max())
        if top > 1e6:
            top = float(np.percentile(v, 99.9))
        edges, kind = _edges(key, float(v.min()), max(top, 1e-12))
        nb = len(edges) - 1
        # (a value a float's last digit under an edge belongs to the bar that starts there: 0.1 stored in 32 bits)
        at = np.clip(np.searchsorted(edges, v + np.abs(v) * 2e-7, side="right") - 1, 0, nb - 1)
        counts, past_counts = np.bincount(at, minlength=nb), np.bincount(at[gone], minlength=nb)
        used = np.flatnonzero(counts)                           # (no empty bars at either end)
        i0, i1 = int(used[0]), int(used[-1]) + 1
        edges = edges[i0:i1 + 1]
        return {"noun": noun, "where": where, "n": int(len(v)), "past": int(gone.sum()),
                "limit": None if lim is None else _sig(lim), "low": bool(low), "scale": kind,
                "edges": [_sig(e) for e in edges], "counts": counts[i0:i1].tolist(),
                "past_counts": past_counts[i0:i1].tolist(),
                **({} if on is None else {"seen_counts": np.bincount(at[on], minlength=nb)[i0:i1].tolist()}),
                "held_low": bool(v.min() < edges[0] * (1 - 1e-6) - 1e-12),
                "held_high": bool(v.max() > edges[-1] * (1 + 1e-6))}
    except Exception:  # noqa: BLE001 - a plot is never worth the mesh
        logger.warning("the spread of %s was not counted", key, exc_info=True)
        return None


def add(fields: dict, key: str, values, **how: Any) -> None:
    """Count `key` into the fields' own records; nothing is added when nothing was measured."""
    got = count(key, values, **how)
    if got:
        fields.setdefault(KEY, {})[key] = got


# ------------------------------------------------------------------------------------- the step between neighbours ----

def on_surface(n: int, *behind: np.ndarray) -> np.ndarray:
    """Which of `n` elements are on the surface, from the element behind each drawn face (-1: none)."""
    out = np.zeros(int(n), dtype=bool)
    for ids in behind:
        ids = np.asarray(ids, dtype=np.int64)
        out[ids[ids >= 0]] = True
    return out


def step_between(sizes: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Per element, the larger size over the smaller between it and the neighbour it differs from most (1: they are the
    same). `a`, `b`: the two elements of every shared side. NaN for an element with no neighbour."""
    h = np.asarray(sizes, dtype=np.float64)
    out = np.full(len(h), -np.inf)
    ha, hb = h[a], h[b]
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.maximum(ha, hb) / np.minimum(ha, hb)
    r[~np.isfinite(r)] = -np.inf
    np.maximum.at(out, a, r)
    np.maximum.at(out, b, r)
    out[~np.isfinite(out)] = np.nan
    return out


def shared_sides(blocks: Sequence[tuple[np.ndarray, Sequence[Sequence[int]]]]) -> tuple[np.ndarray, np.ndarray] | None:
    """The pairs of elements that share a side. `blocks`: (corner rows, each side as corner positions) - a solid's faces
    (3 or 4 corners) or a plate's edges (2). None past MAX_ELEMENTS or with more corners than a side's key holds."""
    blocks = [(np.asarray(c, dtype=np.int64), s) for c, s in blocks if len(c)]
    total = sum(len(c) for c, _s in blocks)
    if not total or total > MAX_ELEMENTS:
        return None
    top = max(int(c.max()) for c, _s in blocks) + 1
    used = np.zeros(top, dtype=bool)
    for c, _s in blocks:
        used[c] = True
    small = np.cumsum(used) - 1                                  # each corner's number among the corners used
    if int(used.sum()) >= 1 << 21:
        return None
    keys, owner, at = [], [], 0
    for c, sides in blocks:
        ids = np.arange(at, at + len(c), dtype=np.int32)
        for s in sides:
            # three corners name a face, two an edge (a four-sided face by its three smallest)
            k = np.sort(small[c[:, list(s)]], axis=1)[:, :3]
            keys.append(k[:, 0] if k.shape[1] == 1 else (k[:, 0] << 42) | (k[:, 1] << 21) | (k[:, 2] if k.shape[1] > 2 else 0))
            owner.append(ids)
        at += len(c)
    K, O = np.concatenate(keys), np.concatenate(owner)
    del keys, owner
    order = np.argsort(K, kind="stable")
    K, O = K[order], O[order]
    same = np.flatnonzero(K[1:] == K[:-1])
    return (O[same], O[same + 1]) if len(same) else None


def add_step(fields: dict, sizes: np.ndarray, blocks: Sequence[tuple[np.ndarray, Sequence[Sequence[int]]]],
             seen: np.ndarray | None = None) -> None:
    """Count the step in size between neighbours of a solid's elements or a shell's. Never raises."""
    try:
        pairs = shared_sides(blocks)
        if pairs is not None:
            add(fields, "size_step", step_between(sizes, *pairs), seen=seen)
    except Exception:  # noqa: BLE001 - a plot is never worth the mesh
        logger.warning("the step in size between neighbours was not counted", exc_info=True)


def add_plates(fields: dict, points: np.ndarray, polys: Sequence[Sequence[int]], *, unit_mm: float) -> None:
    """A shell's element sizes (each element's mean edge) and the step between neighbours. Never raises."""
    try:
        P = np.asarray(points, dtype=np.float64)
        blocks, sizes = [], []
        for n in (3, 4):
            rows = np.asarray([p for p in polys if len(p) == n], dtype=np.int64).reshape(-1, n)
            if not len(rows):
                continue
            sides = tuple((i, (i + 1) % n) for i in range(n))
            blocks.append((rows, sides))
            sizes.append(sum(np.linalg.norm(P[rows[:, i]] - P[rows[:, j]], axis=1) for i, j in sides) / n)
        if blocks:
            h = np.concatenate(sizes)
            add(fields, "size", h, scale=unit_mm)
            add_step(fields, h, blocks)
    except Exception:  # noqa: BLE001
        logger.warning("a shell's sizes were not counted for the plots", exc_info=True)


# ------------------------------------------------------------------------------------------------ read for the page ----

def _bars(r: Mapping) -> list[dict]:
    e, c, p, on = r["edges"], r["counts"], r["past_counts"], r.get("seen_counts")
    return [{"from": float(e[i]), "to": float(e[i + 1]), "count": int(c[i]), "past": int(p[i]),
             "band": "past" if p[i] else "ok", **({"seen": int(on[i])} if on else {})} for i in range(len(c))]


def _measure(key: str, r: Mapping, drawn: bool) -> dict:
    label, unit = MEASURES.get(key, (label_of(key), ""))
    return {"measure": key, "label": label, "unit": unit, "noun": str(r["noun"]), "where": str(r["where"]),
            "limit": r["limit"], "n": int(r["n"]), "past": int(r["past"]), "scale": str(r["scale"]),
            "held_low": bool(r["held_low"]), "held_high": bool(r["held_high"]), "drawn": bool(drawn), "bins": _bars(r)}


def _of_spread(md: Mapping) -> dict | None:
    """A stored RESULT-4 spread (render/quality_spread) as a record: its own bars, low to high."""
    sp = md.get("spread")
    if not isinstance(sp, Mapping):
        return None
    e, c = [float(x) for x in sp.get("edges") or ()], [int(x) for x in sp.get("counts") or ()]
    p = [int(x) for x in sp.get("past_counts") or [0] * len(c)]
    if len(e) != len(c) + 1 or len(p) != len(c) or not c:
        return None
    back = e[0] > e[-1]
    if back:
        e, c, p = e[::-1], c[::-1], p[::-1]
    held = bool(sp.get("open_top"))
    lim = md.get("limit")
    return {"noun": str(sp.get("noun") or "element"), "where": "surface" if sp.get("measured_on") else "whole",
            "n": int(sp.get("n") or sum(c)), "past": int(sp.get("past") or 0),
            "limit": float(lim) if isinstance(lim, (int, float)) and not isinstance(lim, bool) else None,
            "low": bool(md.get("low")), "scale": "linear", "edges": e, "counts": c, "past_counts": p,
            "held_low": held and back, "held_high": held and not back}


def _faces(qf: Mapping, key: str) -> np.ndarray | None:
    """The stored per-face values of a measure over every drawn patch, or None."""
    import base64
    got = []
    for row in (qf.get("patches") or {}).values():
        b = row.get(f"{key}_b64") if isinstance(row, Mapping) else None
        if b:
            got.append(np.frombuffer(base64.b64decode(b), dtype="<f4"))
    return np.concatenate(got) if got else None


def spreads_of(surface: Mapping | None) -> dict:
    """EVERY SPREAD A STORED MESH HAS, counts only: {"default": key | None, "measures": [one histogram each, in the
    picker's order], "note": "" | one line}. A mesh finished before its spreads were counted gives the ones its stored
    bars and faces hold, and the note says which are missing. Pure."""
    qf = (surface or {}).get("quality_fields")
    if not isinstance(qf, Mapping):
        return {"default": None, "measures": [], "note": "Its elements were not measured, so there is nothing to plot."}
    kept = qf.get(KEY) if isinstance(qf.get(KEY), Mapping) else {}
    metrics = qf.get("metrics") if isinstance(qf.get("metrics"), Mapping) else {}
    records: dict[str, Mapping] = {k: r for k, r in kept.items() if isinstance(r, Mapping) and r.get("counts")}
    for k, md in metrics.items():
        if k not in records and isinstance(md, Mapping):
            r = _of_spread(md)
            if r:
                records[k] = r
    flow = "non_ortho" in metrics
    if not kept and not qf.get("thinned"):
        from meshpipeline.render.surface_extras import mm_per
        for k in _FROM_FACES:
            v = _faces(qf, k) if k not in records else None
            if v is not None:
                wall = k in _ON_WALL
                r = count(k, v, noun="wall face" if wall else "surface face", where="wall" if wall else "surface",
                          scale=mm_per((surface or {}).get("mesh_units")) if k == "size" else 1.0)
                if r:
                    records[k] = r
    held = [p for p in (qf.get("patches") or {}).values() if isinstance(p, Mapping)]
    order = [k for k in MEASURES if k in records] + [k for k in records if k not in MEASURES]
    measures = [_measure(k, records[k], any(p.get(f"{k}_b64") for p in held)) for k in order]
    if flow:
        for m in measures:
            if m["measure"] == "size":
                m["label"] = "Cell size"
    note = ""
    if not kept:
        gone = ["growth between neighbours"]
        if flow and "layers" in records:
            gone += ["wall layer thickness", "growth along the wall layers"]
        elif not flow and "max_angle" not in records and "solid_aspect" not in records:
            gone.insert(0, "largest angle")
        note = (f"Made before {gone[0] if len(gone) == 1 else ', '.join(gone[:-1]) + ' and ' + gone[-1]} "
                f"{'was' if len(gone) == 1 else 'were'} counted: mesh again to see {'it' if len(gone) == 1 else 'them'}.")
    return {"default": next((k for k in DEFAULTS if k in records), order[0] if order else None),
            "measures": measures, "note": note if measures else "Its elements were not measured, so there is nothing to plot."}


# ------------------------------------------------------------------------------------- kept beside the stored mesh ----

async def stored(key: str, surface: Mapping | None = None, read=None) -> dict | None:
    """The spreads kept at `key` in the object store, else made now from `surface` (or what `read()` gives) and kept:
    a mesh of millions of elements is read once, never again for each plot. None when there is no mesh to read."""
    import asyncio
    import json

    from meshpipeline.contracts.object_storage import get_object_store
    from meshpipeline.render.grid_payload import _put_json
    store = get_object_store()
    try:
        if await asyncio.to_thread(lambda: store.exists(object_key=key)):
            got = json.loads(await asyncio.to_thread(lambda: store.get_bytes(object_key=key)))
            if isinstance(got, dict) and got.get("v") == VERSION:
                return {k: got[k] for k in ("default", "measures", "note")}
    except Exception:  # noqa: BLE001 - a copy that cannot be read is made again
        logger.info("kept spreads unreadable at %s", key, exc_info=True)
    if surface is None and read is not None:
        surface = await read()
    if not surface:
        return None
    got = await asyncio.to_thread(spreads_of, surface)
    try:
        await asyncio.to_thread(_put_json, key, {"v": VERSION, **got})
    except Exception:  # noqa: BLE001 - served all the same; the next ask makes them again
        logger.warning("spreads not kept at %s", key, exc_info=True)
    return got


def job_key(job_id: str) -> str:
    return f"jobs/{job_id}/{NAME}"


async def of_job(job_id: str, *, surface: Mapping | None = None) -> dict | None:
    """A job's spreads: the kept ones, else from its stored viewer payload. Raises only on a store it cannot read."""
    async def read():
        from meshpipeline.render.grid_payload import viewer_payload
        return ((await viewer_payload(str(job_id))) or {}).get("surface")
    return await stored(job_key(str(job_id)), surface, read)


__all__ = ["DEFAULTS", "KEY", "MEASURES", "NAME", "VERSION", "add", "add_plates", "add_step", "count", "job_key",
           "label_of", "of_job", "on_surface", "shared_sides", "spreads_of", "step_between", "stored"]
