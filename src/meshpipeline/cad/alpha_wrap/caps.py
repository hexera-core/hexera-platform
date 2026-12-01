# Responsibility: WRAP-1 - before the wrap, close the file's small flaw holes and bridge its facing rims, so the wrap
# stays outside the body instead of falling in through a pin hole or a crack.
# Owns: what an opening is (a connected set of open edges), its size, the cap and the zipper bridge, and their record.
# Boundaries: pure numpy / scipy on a welded soup (V, F) in millimetres; a real slot between closed parts has no open
# edges and is never touched; nothing here decides whether the wrap runs.
# Collaborates with: cad/alpha_wrap/stage.py (calls cap_and_bridge before wrap.run_wrap).
"""WRAP-1: CAPS AND BRIDGES.

A flaw hole shows as a loop of open edges; a real slot or opening between closed parts has none. Each connected set of
open edges is one opening, its size the hydraulic diameter 4 A / P (a round hole of diameter d reads d, a slit of
width w about 2 w). An opening up to `cap_mm` gets a cap (an ear fill on a simple loop, a fan from its centre
otherwise). A bigger opening is left - an open sheet or a missing panel - except where its rim faces ANOTHER opening's
rim within `cap_mm` (a crack, a seam left open between parts): those edges are bridged to the facing rim by a zipper
strip of triangles. The wrap reads a triangle soup, so caps and bridges need not be manifold; they only have to keep
the wrap out.
"""
from __future__ import annotations

from typing import Any

import numpy as np

RULE = "WRAP-1"
#: the openings kept in the record, largest first
MAX_LISTED = 40


def _ear_fill(V: np.ndarray, loop: list[int]) -> list[tuple[int, int, int]]:
    """Triangles closing a simple loop: repeatedly cut the ear whose closing edge is shortest (deterministic)."""
    L = list(loop)
    tris: list[tuple[int, int, int]] = []
    while len(L) > 3:
        n = len(L)
        idx = np.array(L)
        d = np.linalg.norm(V[idx[(np.arange(n) + 1) % n]] - V[idx[np.arange(n) - 1]], axis=1)
        k = int(np.argmin(d))
        a, b = L[k - 1], L[(k + 1) % n]
        tris.append((a, b, L[k]))
        L.pop(k)
    tris.append((L[0], L[2], L[1]))
    return tris


def _loop_of(be: np.ndarray) -> list[int] | None:
    """The opening's vertices in order when its open edges form one simple directed loop, else None."""
    nxt: dict[int, int] = {}
    for i, j in be.tolist():
        if i in nxt:
            return None
        nxt[i] = j
    if len(nxt) != len(be):
        return None
    s0 = int(be[0, 0])
    v = s0
    loop: list[int] = []
    for _ in range(len(be) + 1):
        loop.append(v)
        v = nxt.get(v, -1)
        if v == s0 or v < 0:
            break
    return loop if (v == s0 and len(loop) == len(be) and len(loop) >= 3) else None


def cap_and_bridge(V: np.ndarray, F: np.ndarray, cap_mm: float) -> tuple[np.ndarray, np.ndarray, dict]:
    """(V2, F2, record): the soup with caps on openings up to `cap_mm` and bridges across facing rims within `cap_mm`.
    The record lists the openings (size, extent, centre, what was done), the counts and the largest capped size."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree

    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    E = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    _u, inv, cnt = np.unique(np.sort(E, axis=1), axis=0, return_inverse=True, return_counts=True)
    B = E[cnt[inv.ravel()] == 1]                       # directed open edges, as their faces run
    rec: dict = {"rule": RULE, "cap_mm": float(cap_mm), "open_edges": int(len(B)),
                 "shared_edges": int((cnt > 2).sum()), "capped": 0, "bridged": 0, "left": 0,
                 "cap_triangles": 0, "bridge_triangles": 0, "openings": []}
    if not len(B) or cap_mm <= 0:
        rec["largest_capped_mm"] = 0.0
        return V, F, rec
    nv = len(V)
    g = coo_matrix((np.ones(len(B)), (B[:, 0], B[:, 1])), shape=(nv, nv))
    _n, lab = connected_components(g, directed=False)
    comp = lab[B[:, 0]]
    bv = np.unique(B.ravel())
    bl = lab[bv]
    nb = len(bv)
    tree = cKDTree(V[bv])

    def partner(vids: np.ndarray, c: int) -> np.ndarray:
        """The nearest open-edge vertex of ANOTHER opening within cap_mm, per vertex (-1 when none)."""
        k = min(32, nb)
        d, ii = tree.query(V[vids], k=k, distance_upper_bound=cap_mm)
        ii = np.asarray(ii).reshape(len(vids), k)
        valid = ii < nb
        other = valid & (np.where(valid, bl[np.minimum(ii, nb - 1)], c) != c)
        first = np.argmax(other, axis=1)
        has = other.any(axis=1)
        return np.where(has, bv[ii[np.arange(len(vids)), first]], -1)

    added: list[tuple[int, int, int]] = []
    newV: list[np.ndarray] = []
    openings: list[dict[str, Any]] = []
    for c in np.unique(comp).tolist():
        be = B[comp == c]
        P = float(np.linalg.norm(V[be[:, 1]] - V[be[:, 0]], axis=1).sum())
        A = float(np.linalg.norm(0.5 * np.cross(V[be[:, 0]], V[be[:, 1]]).sum(axis=0)))
        size = 4.0 * A / max(P, 1e-30)
        pts = V[np.unique(be)]
        o: dict[str, Any] = {"edges": int(len(be)), "size_mm": round(size, 4),
             "extent_mm": round(float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))), 4),
             "centre_mm": [round(float(x), 3) for x in pts.mean(axis=0)]}
        if size <= cap_mm:
            loop = _loop_of(be)
            if loop is not None:
                tris = _ear_fill(V, loop)
                o["fill"] = "cap"
            else:
                ci = nv + len(newV)
                newV.append(pts.mean(axis=0))
                tris = [(int(j), int(i), ci) for i, j in be.tolist()]
                o["fill"] = "fan"
            added.extend(tris)
            o["capped"] = True
            rec["capped"] += 1
            rec["cap_triangles"] += len(tris)
        else:
            o["capped"] = False
            pi, pj = partner(be[:, 0], c), partner(be[:, 1], c)
            use_i = pi >= 0
            use_j = (~use_i) & (pj >= 0)
            tris = [(int(j), int(i), int(k)) for (i, j), k in zip(be[use_i].tolist(), pi[use_i].tolist(), strict=True)]
            tris += [(int(j), int(i), int(k)) for (i, j), k in zip(be[use_j].tolist(), pj[use_j].tolist(), strict=True)]
            if tris:
                added.extend(tris)
                o["fill"] = "bridge"
                o["bridged_edge_share"] = round(len(tris) / len(be), 3)
                rec["bridged"] += 1
                rec["bridge_triangles"] += len(tris)
            else:
                rec["left"] += 1
        openings.append(o)
    openings.sort(key=lambda x: -x["size_mm"])
    rec["openings"] = openings[:MAX_LISTED]
    rec["openings_total"] = len(openings)
    rec["largest_capped_mm"] = max([x["size_mm"] for x in openings if x["capped"]], default=0.0)
    left = [x["size_mm"] for x in openings if not x["capped"] and x.get("fill") != "bridge"]
    rec["smallest_left_mm"] = min(left) if left else None
    V2 = np.vstack([V, np.array(newV)]) if newV else V
    F2 = np.vstack([F, np.array(added, np.int64).reshape(-1, 3)]) if added else F
    return V2, F2, rec


__all__ = ["RULE", "cap_and_bridge"]
