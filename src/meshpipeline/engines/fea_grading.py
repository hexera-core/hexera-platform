"""PLAN-fea-6 MEASURED: HOW SMOOTHLY THE ELEMENT SIZE CHANGES between neighbours on the delivered mesh.

Fine at the features is right; a BAND where the size jumps (fine elements beside coarse ones, no fade between) is
not - stress there reads the mesh, not the part. The plan grows sizes by at most GROWTH per element layer away from
every zone (fea_plan.GROWTH); this measures what the mesh holds:

* each node's size is the mean length of its edges, then averaged once with its neighbours' (one ring), so the
  ordinary spread of a tetrahedral mesh of one size does not read as a jump;
* each edge's JUMP is the larger of its two nodes' sizes over the smaller - one element layer;
* the figure is the jump that 99.9% of edges stay under (`p999`) and the largest; past NOTE_AT the result
  carries a note, never a refusal.

Calibrated on gmsh meshes of a 1 x 1 x 0.2 box (lab, 6 Dec): one size everywhere reads p999 1.15 (the noise);
sizes growing by 1.3 per layer read p999 1.49; an 8x step with no fade reads p999 1.99, largest 2.9.
"""
from __future__ import annotations

import numpy as np

from meshpipeline.engines.fea_plan import GROWTH

RULE = "PLAN-fea-6"
#: NEIGHBOURING ELEMENT SIZES GROW BY AT MOST THIS PER ELEMENT LAYER: the plan's own growth (fea_plan.GROWTH, the
#: one setting both the size fields and this check read)
GRADE_LIMIT = GROWTH
#: a mesh of one size everywhere reads this p99.9 jump (the measure's own noise, lab 6 Dec)
NOISE = 1.15
#: the p99.9 jump past which the result notes a band: the growth limit with the measure's noise on it
NOTE_AT = round(GRADE_LIMIT * NOISE, 3)
#: at most this many places past NOTE_AT are named
PLACES = 8
_EDGES = np.array([[0, 1], [0, 2], [0, 3], [1, 2], [1, 3], [2, 3]])


def node_sizes(xyz: np.ndarray, tets: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(each node's size, smoothed over its neighbours once; the unique edges as node pairs)."""
    e = np.unique(np.sort(np.asarray(tets, dtype=np.int64)[:, _EDGES].reshape(-1, 2), axis=1), axis=0)
    n = len(xyz)
    length = np.linalg.norm(xyz[e[:, 0]] - xyz[e[:, 1]], axis=1)
    count = np.bincount(e[:, 0], minlength=n) + np.bincount(e[:, 1], minlength=n)
    h = (np.bincount(e[:, 0], length, n) + np.bincount(e[:, 1], length, n)) / np.maximum(count, 1)
    hs = (np.bincount(e[:, 0], h[e[:, 1]], n) + np.bincount(e[:, 1], h[e[:, 0]], n) + h) / (count + 1)
    return hs, e


def size_jumps(xyz: np.ndarray, tets: np.ndarray, *, unit_mm: float = 1000.0, names_of=None,
               scale: float = 1.0) -> dict:
    """The size-jump figures of a tetrahedral mesh (corner nodes, 0-based into `xyz`; `unit_mm`: mm per metre-unit
    of `xyz`). `scale`: a model built `scale` times its metres (MESH-4, as engines/fea_mend.mend_model takes it) - its
    places and sizes are divided back to millimetres. `names_of(points) -> list[str]`, when given: the CAD face
    nearest each place (points in `xyz`'s own units), so the note says where in the CAD's words. {} for no
    element."""
    tets = np.asarray(tets, dtype=np.int64)
    if not len(tets):
        return {}
    used = np.unique(tets)
    local = np.zeros(int(used.max()) + 1, dtype=np.int64)
    local[used] = np.arange(len(used))
    p = np.asarray(xyz, dtype=float)[used]
    h, e = node_sizes(p, local[tets])
    a, b = h[e[:, 0]], h[e[:, 1]]
    jump = np.maximum(a, b) / np.maximum(np.minimum(a, b), 1e-300)
    over = np.flatnonzero(jump > NOTE_AT)
    p999 = float(np.percentile(jump, 99.9))
    out = {"rule": RULE, "limit": GRADE_LIMIT, "note_at": NOTE_AT,
           "p99": round(float(np.percentile(jump, 99.0)), 3), "p999": round(p999, 3),
           "max": round(float(jump.max()), 3), "over": int(len(over)),
           "over_share": round(float(len(over) / len(jump)), 6), "edges": int(len(jump)),
           "smooth": bool(p999 <= NOTE_AT)}
    # mm per unit of `xyz`: a model built `scale` times its metres reads back in millimetres (MESH-4)
    mm = float(unit_mm) / float(scale or 1.0)
    if len(over):
        worst = over[np.argsort(-jump[over], kind="stable")]
        mid = 0.5 * (p[e[worst, 0]] + p[e[worst, 1]])
        # the worst jumps gathered into places (the coarse side's size apart): each place once
        places: list[dict] = []
        for k, m in zip(worst.tolist(), mid, strict=True):
            r = float(max(a[k], b[k]))
            if any(np.linalg.norm(m - np.asarray(q["_at"])) < 3.0 * max(r, q["_r"]) for q in places):
                continue
            places.append({"_at": m.tolist(), "_r": r, "jump": round(float(jump[k]), 2),
                           "at_mm": [round(float(v) * mm, 3) for v in m],
                           "sizes_mm": [round(float(min(a[k], b[k])) * mm, 4), round(r * mm, 4)]})
            if len(places) >= PLACES:
                break
        if names_of is not None and places:
            # WHERE, in the CAD's words: the face nearest each place - a name that cannot be read leaves the place as is
            try:
                for q, name in zip(places, names_of([q["_at"] for q in places]), strict=False):
                    if name:
                        q["face"] = str(name)
            except Exception:  # noqa: BLE001 - the figure stands without its face names
                pass
        out["places"] = [{k: v for k, v in q.items() if not k.startswith("_")} for q in places]
    return out


def words(fig: dict) -> str:
    """The figure in plain words, with the note when a band is past the limit ('' for no figure)."""
    if not fig:
        return ""
    said = (f"Element sizes change smoothly: 99.9% of neighbours differ by at most {fig['p999']:.2f}x "
            f"(limit {fig['limit']}x a layer, read up to {fig['note_at']}x with the measure's own spread; "
            f"largest {fig['max']:.2f}x).")
    if fig.get("smooth"):
        return said
    where = fig.get("places") or []
    at = "; ".join(f"{q['sizes_mm'][0]:g} mm beside {q['sizes_mm'][1]:g} mm at "
                   + ", ".join(f"{v:g}" for v in q["at_mm"]) + " mm" for q in where[:3])
    return (f"Note: the element size jumps faster than {fig['limit']}x a layer in places - 99.9% of neighbours "
            f"differ by up to {fig['p999']:.2f}x, the largest {fig['max']:.2f}x" + (f" ({at})" if at else "")
            + ". The mesh is valid; results right at such a band are less smooth than elsewhere.")


__all__ = ["GRADE_LIMIT", "NOISE", "NOTE_AT", "RULE", "node_sizes", "size_jumps", "words"]
