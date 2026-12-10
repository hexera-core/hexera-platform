# Responsibility: "Better quality here" on a solid (VER-mark18): the straight tetrahedra inside a mark's ball reshaped in place - each inner node moved only when the worst element round it gets better - and the worst element there measured before and after, with the mark's row in plain words.
# Boundaries: the current gmsh model only, in-process inside the FEA adapter, before the elements are curved; it moves corner nodes inside the ball that lie in a volume (never a node on a face, a curve or a corner of the CAD), adds and removes nothing. Never raises out of improve(): a step that cannot run leaves the mesh as it was, said.
# Collaborates with: engines/gmsh/fea_adapter.py (calls it after the fill, records it in quality.json), engines/mark_rework.py (the marks, read_asks; the rows, add_results), engines/fea_driver.py (writes the marks before the mesh, adds the rows after), docs/RULES.md VER-mark18.
"""BETTER QUALITY AT A MARK, ON A SOLID.

The ball is the mark's (its centre and radius, metres; the model is meshed `scale` times the metre one). Its inner
nodes are visited in a fixed order, SWEEPS times; each tries two places - the middle of its neighbours and the mean
of the places that would make each element round it regular - at a full, a half and a quarter step, and keeps the
first that raises the worst element round it. The same mesh in gives the same mesh out.
"""
from __future__ import annotations

import sys
from collections.abc import Mapping

import numpy as np

RULE = "VER-mark18"
#: the asks of a mark this step answers
KINDS = ("quality", "look")
#: passes over the ball's nodes
SWEEPS = 6
#: the steps tried towards each place
STEPS = (1.0, 0.5, 0.25)
#: a move is kept only when the worst element round the node rises by more than this
GAIN_MIN = 1e-6
#: the row says done when the worst element at the mark rose by at least this (SICN, 0..1)
DONE_GAIN = 0.02


def quality_marks(asks: list[dict]) -> list[dict]:
    """The marks (engines/mark_rework.read_asks) asking better quality or a better look, as {ordinal, centre_m,
    radius_m}."""
    from meshpipeline.application.mark_asks import asks_of
    out = []
    for mk in asks or ():
        r = float(mk.get("radius_m") or 0.0)
        if r <= 0 or not mk.get("center_m"):
            continue
        if any(a.get("kind") in KINDS for a in asks_of(mk.get("ask"))):
            out.append({"ordinal": mk.get("ordinal"), "centre_m": [float(v) for v in mk["center_m"]], "radius_m": r})
    return out


def mean_ratio(P: np.ndarray) -> np.ndarray:
    """Each tetrahedron's shape (n, 4, 3 corners): 12 (3 V)^(2/3) / sum of squared edges - 1 for a regular one, 0
    flat, negative inside out."""
    a, b, c, d = P[:, 0], P[:, 1], P[:, 2], P[:, 3]
    v = np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a) / 6.0
    e2 = sum(np.einsum("ij,ij->i", q - p, q - p) for p, q in ((a, b), (a, c), (a, d), (b, c), (b, d), (c, d)))
    return np.sign(v) * 12.0 * np.cbrt(3.0 * np.abs(v)) ** 2 / np.maximum(e2, 1e-300)


def _ideal(P: np.ndarray, k: np.ndarray) -> np.ndarray:
    """Per tetrahedron (n, 4, 3) with its moving corner at index k, the place that corner makes it regular: over the
    middle of the opposite face, on its side, the regular height of that face's mean edge."""
    rows = np.arange(len(P))
    opp = np.array([[1, 2, 3], [0, 2, 3], [0, 1, 3], [0, 1, 2]])[k]
    F = P[rows[:, None], opp]
    mid = F.mean(axis=1)
    n = np.cross(F[:, 1] - F[:, 0], F[:, 2] - F[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    side = np.sign(np.einsum("ij,ij->i", P[rows, k] - mid, n))
    side[side == 0] = 1.0
    edge = (np.linalg.norm(F[:, 0] - F[:, 1], axis=1) + np.linalg.norm(F[:, 1] - F[:, 2], axis=1)
            + np.linalg.norm(F[:, 2] - F[:, 0], axis=1)) / 3.0
    return mid + (side * np.sqrt(2.0 / 3.0) * edge)[:, None] * n


def smooth(X: np.ndarray, T: np.ndarray, movable: np.ndarray, sweeps: int = SWEEPS) -> tuple[np.ndarray, int]:
    """(the node coordinates with the `movable` nodes (indices) moved, how many moves were kept). `T` (m, 4) the
    tetrahedra by node index. Each move raises the worst element round its node; nothing else moves."""
    X = np.array(X, float)
    movable = np.unique(np.asarray(movable, int))
    if not len(movable):
        return X, 0
    has = np.isin(T, movable)
    rows, cols = np.nonzero(has)
    inc: dict[int, list[tuple[int, int]]] = {}
    for t, k in zip(rows.tolist(), cols.tolist(), strict=True):
        inc.setdefault(int(T[t, k]), []).append((t, k))
    kept = 0
    for _ in range(int(sweeps)):
        moved = 0
        for v in movable.tolist():
            tk = inc.get(int(v))
            if not tk:
                continue
            ts = np.array([t for t, _k in tk])
            ks = np.array([k for _t, k in tk])
            cur = float(mean_ratio(X[T[ts]]).min())
            nb = np.unique(T[ts])
            nb = nb[nb != v]
            goals = (X[nb].mean(axis=0), _ideal(X[T[ts]], ks).mean(axis=0))
            here = X[v].copy()
            best, at = cur, None
            for g in goals:
                for s in STEPS:
                    X[v] = here + s * (g - here)
                    q = float(mean_ratio(X[T[ts]]).min())
                    if q > best + GAIN_MIN:
                        best, at = q, X[v].copy()
                        break
                X[v] = here
            if at is not None:
                X[v] = at
                moved += 1
        kept += moved
        if not moved:
            break
    return X, kept


def improve(gmsh, marks: list[dict], scale: float = 1.0) -> list[dict]:
    """Each mark's ball reshaped in the current model (straight tetrahedra): per mark {ordinal, rule, elements,
    worst_before, worst_after (gmsh's minSICN over the tetrahedra with their middle in the ball), moved, why?}. Never
    raises: a mark that cannot be worked is recorded with why, the mesh there as it was."""
    out: list[dict] = []
    for mk in marks or ():
        rec: dict = {"ordinal": mk.get("ordinal"), "rule": RULE}
        try:
            rec.update(_one(gmsh, mk, float(scale)))
        except Exception as exc:  # noqa: BLE001 - one mark that cannot be worked leaves the mesh there as it was
            print(f"[GMSH-FEA] the elements at mark {mk.get('ordinal')} were not reshaped ({RULE}): {exc}",
                  file=sys.stderr)
            rec["why"] = f"the step could not run there ({type(exc).__name__})"
        out.append(rec)
    return out


def _one(gmsh, mk: Mapping, scale: float) -> dict:
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    X = np.asarray(xyz, float).reshape(-1, 3)
    tags = np.asarray(tags, np.int64)
    row = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, np.int64)
    row[tags] = np.arange(len(tags))
    etags, enodes = gmsh.model.mesh.getElementsByType(4)
    if not len(etags):
        return {"elements": 0, "why": "no straight tetrahedra to reshape"}
    T = row[np.asarray(enodes, np.int64)].reshape(-1, 4)
    c = np.asarray(mk["centre_m"], float) * scale
    r = float(mk["radius_m"]) * scale
    mid = X[T].mean(axis=1)
    ball = np.linalg.norm(mid - c, axis=1) <= r
    if not ball.any():
        return {"elements": 0, "why": "no element of the mesh lies inside the mark"}
    inner_tags, _x, _pp = gmsh.model.mesh.getNodes(3, -1, False, False)
    inner = np.zeros(len(tags), bool)
    inner[row[np.asarray(inner_tags, np.int64)]] = True
    near = np.linalg.norm(X - c, axis=1) <= r
    movable = np.where(inner & near)[0]
    bt = np.asarray(etags, np.int64)[ball]
    q0 = np.asarray(gmsh.model.mesh.getElementQualities(bt.tolist(), "minSICN"), float)
    before = float(q0.min())
    Y, moved = smooth(X, T, movable)
    if moved:
        changed = np.where(np.any(Y != X, axis=1))[0]
        for i in changed.tolist():
            gmsh.model.mesh.setNode(int(tags[i]), Y[i].tolist(), [])
    q1 = np.asarray(gmsh.model.mesh.getElementQualities(bt.tolist(), "minSICN"), float)
    after = float(q1.min())
    # the worst element there: does it stand on the CAD's faces (a corner no step here moves)?
    worst = T[np.where(ball)[0][int(np.argmin(q1))]]
    on_face = bool((~(inner[worst] & near[worst])).any())
    if after < before:
        # never worse than it was (the measure the moves were judged on is not gmsh's): put the nodes back
        for i in np.where(np.any(Y != X, axis=1))[0].tolist():
            gmsh.model.mesh.setNode(int(tags[i]), X[i].tolist(), [])
        return {"elements": int(ball.sum()), "worst_before": round(before, 4), "worst_after": round(before, 4),
                "moved": 0, "why": "moving the points there made the worst element worse, so they were left"}
    return {"elements": int(ball.sum()), "inner_nodes": int(len(movable)), "worst_before": round(before, 4),
            "worst_after": round(after, 4), "mean_before": round(float(q0.mean()), 4),
            "mean_after": round(float(q1.mean()), 4), "worst_on_face": on_face, "moved": int(moved)}


def rows(recs: list[dict]) -> list[dict]:
    """The marks' rows (engines/mark_rework.RESULTS): done when the worst element there rose by DONE_GAIN or more."""
    out = []
    for r in recs or ():
        if r.get("ordinal") is None:
            continue
        b, a = r.get("worst_before"), r.get("worst_after")
        if b is None or a is None:
            said = r.get("why") or "the elements there could not be reshaped"
            out.append({"ordinal": int(r["ordinal"]), "kind": "quality", "status": "not_done", "said": said,
                        "why": said, "measured": [], "rule": RULE})
            continue
        gain = float(a) - float(b)
        mb, ma = r.get("mean_before"), r.get("mean_after")
        avg = (f"; on average {mb:.2f} -> {ma:.2f}" if mb is not None and ma is not None else "")
        held = (" - the worst one touches the part's surface, where no point is moved" if r.get("worst_on_face")
                else "")
        if gain >= DONE_GAIN:
            status = "done"
            said = (f"the elements at the mark were reshaped in place: the worst one there went from {b:.2f} to "
                    f"{a:.2f} (1 is a perfect shape){avg}; the rest of the mesh is as it was")
        elif gain > 0:
            status = "partly"
            said = (f"the elements at the mark were reshaped in place, but the worst one there only went from "
                    f"{b:.2f} to {a:.2f} (1 is a perfect shape){avg}{held}")
        else:
            status = "not_done"
            said = (r.get("why") or "moving the points there did not make the worst element better") + (
                f"; the worst element there stays at {b:.2f} (1 is a perfect shape){held}")
        out.append({"ordinal": int(r["ordinal"]), "kind": "quality", "status": status, "said": said,
                    "measured": [{"what": "worst element shape at the mark", "before": float(b), "after": float(a),
                                  "unit": "SICN"}], "rule": RULE,
                    **({"why": said} if status == "not_done" else {})})
    return out


__all__ = ["KINDS", "RULE", "improve", "mean_ratio", "quality_marks", "rows", "smooth"]
