# Responsibility: WALL-tmp37 - flat folds and needle slivers on the wall: found, named by place, and mended where they
# are (a point taken out and its ring laid again), so the wall never goes on with a triangle folded onto its neighbour.
# Owns: the two definitions (FOLD_DEG, NEEDLE_Q / NEEDLE_AREA), their census and the local mend.
# Boundaries: millimetres; counts only (no clock): the mend runs at most MEND_ROUNDS rounds over the spots it finds.
# Collaborates with: cad/alpha_wrap/gate.py (its checks and its last pass), cad/alpha_wrap/graft.py (a stitched spot
# left with them is cut wider), engines/bodyfit/bodyfit_mesh.wall_crossings and mend.coplanar_overlaps (the local
# crossing test on every re-laid ring).
"""WALL-tmp37: NO FLAT FOLD AND NO NEEDLE ON THE WALL.

The crossing test (a segment through a triangle) and the in-plane overlap test (WALL-tmp11, parallel within 1 degree
and overlapping by more than a millionth of their size) both miss two cases the tetrahedral filler stops on ("a segment
and a facet intersect"): a near-zero-area sliver lying folded flat on its neighbour (its own normal is noise, its
overlap is a line), and a triangle turned over between its neighbours at a few degrees. Lab, the vehicle's 238,756-
triangle wall (joined tree 3, 5 Dec): 8 slivers with quality 1e-13..1e-11 on the ring faces where the stitching of
WALL-tmp19 met a flat face, and a triangle folded at 2.5 degrees on two of its edges on a side fin; the fill failed 3
of 3 runs on them.

Definitions (shared with the fill's own second net):
- a FLAT FOLD is an edge whose two triangles' unit normals n1, n2 have n1.n2 <= -cos(FOLD_DEG): the two triangles lie
  within FOLD_DEG degrees of lying on each other (the dihedral angle between them under FOLD_DEG);
- a NEEDLE is a triangle with quality 2 r_in / R_circ under NEEDLE_Q, or area under NEEDLE_AREA x the wall's median
  edge length squared.
"""
from __future__ import annotations

import numpy as np

RULE = "WALL-tmp37"
FOLD_DEG = 5.0
NEEDLE_Q = 1e-3
NEEDLE_AREA = 1e-6
#: the mend's rounds over the spots (each round re-lays every bad point's ring it can, one ring apart)
MEND_ROUNDS = 6
#: a re-laid ring is kept only when the point taken out lies within this share of the ring's mean edge of the new
#: triangles (a fold or a needle is a speck; a real corner is never flattened for it)
MEND_DEV_SHARE = 0.5
#: the places named in the record, at most
SPOTS_NAMED = 20


def _unit_normals(V: np.ndarray, F: np.ndarray) -> np.ndarray:
    P = V[F]
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    return n / np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]


def edge_pairs(F: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(fa, fb): the two triangles of every edge used by exactly two."""
    F = np.asarray(F, np.int64)
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    fid = np.tile(np.arange(len(F)), 3)
    o = np.lexsort((E[:, 1], E[:, 0]))
    _u, first, cnt = np.unique(E[o], axis=0, return_index=True, return_counts=True)
    # (an edge used three or more times is not a pair: the gate's shared-edge count names it)
    i = first[cnt == 2]
    return fid[o[i]], fid[o[i + 1]]


def fold_angles(V: np.ndarray, F: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(fa, fb, angle in degrees) per two-triangle edge: 0 when the two lie folded flat on each other."""
    fa, fb = edge_pairs(F)
    nu = _unit_normals(np.asarray(V, np.float64), np.asarray(F, np.int64))
    c = np.clip(-np.einsum("ij,ij->i", nu[fa], nu[fb]), -1.0, 1.0)
    return fa, fb, np.degrees(np.arccos(c))


def needles(V: np.ndarray, F: np.ndarray, h: float | None = None) -> np.ndarray:
    """The needle triangles: quality under NEEDLE_Q or area under NEEDLE_AREA x h^2 (h: the wall's median edge)."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import areas, quality
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    if not len(F):
        return np.zeros(0, np.int64)
    if h is None:
        h = median_edge(V, F)
    return np.flatnonzero((quality(V, F) < NEEDLE_Q) | (areas(V, F) < NEEDLE_AREA * float(h) ** 2))


def median_edge(V: np.ndarray, F: np.ndarray) -> float:
    P = np.asarray(V, np.float64)[np.asarray(F, np.int64)]
    return max(float(np.median(np.linalg.norm(P - np.roll(P, 1, axis=1), axis=2))), 1e-300)


def bad_triangles(V: np.ndarray, F: np.ndarray, h: float | None = None) -> tuple[np.ndarray, int, int]:
    """(the triangles on a flat fold or needles, the flat-fold edges, the needles)."""
    fa, fb, ang = fold_angles(V, F)
    k = ang < FOLD_DEG
    nd = needles(V, F, h)
    bad = np.unique(np.concatenate([fa[k], fb[k], nd])).astype(np.int64)
    return bad, int(k.sum()), int(len(nd))


def spots(V: np.ndarray, F: np.ndarray, tris: np.ndarray, most: int = SPOTS_NAMED) -> list[list[float]]:
    """The places (mm, rounded to 0.1) of `tris`: centres nearer than twice their median edge are one place."""
    from meshpipeline.cad.alpha_wrap.graft import _clusters
    tris = np.asarray(tris, np.int64)
    if not len(tris):
        return []
    lab = _clusters(np.asarray(V, np.float64), np.asarray(F, np.int64), tris)
    C = np.asarray(V, np.float64)[np.asarray(F, np.int64)[tris]].mean(axis=1)
    out = [np.round(C[lab == q].mean(axis=0), 1).tolist() for q in range(int(lab.max()) + 1)]
    return out[: int(most)]


def census(V: np.ndarray, F: np.ndarray, h: float | None = None) -> dict:
    """{flat_folds, needles, fold_spots}: what the gate's checks count and name (WALL-tmp37)."""
    bad, nf, nn = bad_triangles(V, F, h)
    return {"flat_folds": nf, "needles": nn, "fold_spots": spots(V, F, bad) if len(bad) else []}


def _faces_of(F: np.ndarray, nv: int) -> tuple[np.ndarray, np.ndarray]:
    """CSR (start, faces) of the triangles round each point."""
    flat = np.asarray(F, np.int64).ravel()
    order = np.argsort(flat, kind="stable")
    cnt = np.bincount(flat, minlength=nv)
    start = np.concatenate([[0], np.cumsum(cnt)])
    return start, order // 3


def _ring(v: int, fs: np.ndarray, F: np.ndarray) -> list[int] | None:
    """The points round v in order (the fan's own turn), or None when its triangles are not one closed simple fan."""
    nxt: dict[int, int] = {}
    for f in fs.tolist():
        t = F[f].tolist()
        k = t.index(v)
        a, b = t[(k + 1) % 3], t[(k + 2) % 3]
        if a in nxt:
            return None
        nxt[a] = b
    if len(nxt) < 3:
        return None
    a0 = min(nxt)
    ring = [a0]
    while True:
        b = nxt.get(ring[-1])
        if b is None:
            return None
        if b == a0:
            break
        if b in ring or len(ring) > len(nxt):
            return None
        ring.append(b)
    return ring if len(ring) == len(nxt) else None


def _fans(ring: list[int]) -> list[list[tuple[int, int, int]]]:
    """Every fan of the ring polygon from one of its points (the ring's own turn kept)."""
    n = len(ring)
    out = []
    for k in range(n):
        r = ring[k:] + ring[:k]
        out.append([(r[0], r[i], r[i + 1]) for i in range(1, n - 1)])
    return out


def _ears(ring: list[int], V: np.ndarray, nref: np.ndarray) -> list[tuple[int, int, int]] | None:
    """The ring polygon cut ear by ear, the best-shaped ear facing `nref` first (None when no ear faces it)."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import quality
    r = list(ring)
    tris: list[tuple[int, int, int]] = []
    while len(r) > 3:
        cand = [(r[i - 1], r[i], r[(i + 1) % len(r)]) for i in range(len(r))]
        T = np.array(cand, np.int64)
        P = V[T]
        n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
        q = quality(V, T)
        q[n @ nref <= 0] = -1.0
        i = int(np.argmax(q))
        if q[i] <= 0:
            return None
        tris.append(cand[i])
        r.pop(i)
    tris.append((r[0], r[1], r[2]))
    return tris


def mend(V: np.ndarray, F: np.ndarray, *, keep: np.ndarray | None = None, h: float | None = None,
         rounds: int = MEND_ROUNDS) -> tuple[np.ndarray, np.ndarray, dict]:
    """WALL-tmp37: (V, F, record) with each flat fold and needle mended where it is: a corner point of a bad triangle
    taken out and the ring of points round it laid again (the best-shaped of its fans and its ear cut) - kept only when
    the new triangles face the way the surface round them does, fold on nothing, are no needles, cross nothing near
    them, make no edge the wall already has, and the point taken out lies within MEND_DEV_SHARE of their mean edge of
    them. `keep`: points never taken out. Points stay where they are; only triangles change. Counts only: at most
    `rounds` rounds, each over the bad triangles found at its start, rings one apart."""
    from scipy.spatial import cKDTree

    from meshpipeline.cad.alpha_wrap.mend import coplanar_overlaps
    from meshpipeline.cad.alpha_wrap.mesh_ops import quality
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    h = median_edge(V, F) if h is None and len(F) else h
    frozen = set() if keep is None else {int(x) for x in np.asarray(keep).ravel()}
    bad, nf0, nn0 = bad_triangles(V, F, h)
    rec: dict = {"rule": RULE, "before": {"flat_folds": nf0, "needles": nn0}, "points_out": 0, "rounds": 0}
    cos_fold = float(np.cos(np.radians(FOLD_DEG)))
    for rnd in range(int(rounds)):
        if not len(bad):
            break
        rec["rounds"] = rnd + 1
        start, faces = _faces_of(F, len(V))
        C = V[F].mean(axis=1)
        tree = cKDTree(C)
        nu = _unit_normals(V, F)
        alive = np.ones(len(F), bool)
        new: list[tuple[int, int, int]] = []
        used: set = set()
        changed = 0
        cand = sorted({int(x) for x in F[bad].ravel()} - frozen)
        for v in cand:
            fs = faces[start[v]:start[v + 1]]
            if not alive[fs].all():
                continue
            ring = _ring(v, fs, F)
            if ring is None or used & (set(ring) | {v}):
                continue
            # the triangles round the fan across its rim: the surface the new ones must face with
            rim = set(ring)
            outer = []
            for a in ring:
                for g in faces[start[a]:start[a + 1]].tolist():
                    if alive[g] and v not in F[g] and len(rim & set(F[g].tolist())) >= 2:
                        outer.append(g)
            outer = sorted(set(outer))
            if not outer:
                continue
            nref = nu[outer].sum(axis=0)
            if np.linalg.norm(nref) <= 1e-12:
                continue
            nref /= np.linalg.norm(nref)
            # the edges the ring's points already have (a new edge must not be one of them, off the fan)
            have: set = set()
            for a in ring:
                for g in faces[start[a]:start[a + 1]].tolist():
                    if v in F[g]:
                        continue
                    t = F[g].tolist()
                    for k in range(3):
                        have.add((min(t[k], t[(k + 1) % 3]), max(t[k], t[(k + 1) % 3])))
            ring_e = {(min(ring[i], ring[(i + 1) % len(ring)]), max(ring[i], ring[(i + 1) % len(ring)]))
                      for i in range(len(ring))}
            options = _fans(ring)
            ear = _ears(ring, V, nref)
            if ear is not None:
                options.append(ear)
            rad = float(np.linalg.norm(V[ring] - V[v], axis=1).max())
            near = np.array(sorted(set(tree.query_ball_point(V[v], 3.0 * rad + 1e-9)) - set(fs.tolist())), np.int64)
            near = near[alive[near]] if len(near) else near
            best = None
            for tris in options:
                T = np.array(tris, np.int64)
                P = V[T]
                n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
                nn = np.linalg.norm(n, axis=1)
                if (nn <= 0).any():
                    continue
                un = n / nn[:, None]
                if (un @ nref <= 0).any():
                    continue
                q = quality(V, T)
                if (q < NEEDLE_Q).any() or (0.5 * nn < NEEDLE_AREA * float(h) ** 2).any():
                    continue
                diag = {(min(t[k], t[(k + 1) % 3]), max(t[k], t[(k + 1) % 3])) for t in tris for k in range(3)} - ring_e
                if diag & have:
                    continue
                # no fold among the new ones nor with the triangles across the rim
                ok = True
                for i in range(len(tris)):
                    for j in range(i + 1, len(tris)):
                        if len(set(tris[i]) & set(tris[j])) == 2 and un[i] @ un[j] <= -cos_fold:
                            ok = False
                    for g in outer:
                        if len(set(tris[i]) & set(F[g].tolist())) == 2 and un[i] @ nu[g] <= -cos_fold:
                            ok = False
                if not ok:
                    continue
                # the point taken out lies near the new triangles (a speck, never a corner flattened)
                e_mean = float(np.mean(np.linalg.norm(P - np.roll(P, 1, axis=1), axis=2)))
                dev = float(np.min(np.abs((V[v] - P[:, 0]) @ un.T)))
                if dev > MEND_DEV_SHARE * e_mean:
                    continue
                # nothing crossed near them
                if len(near):
                    Ts = np.vstack([F[near], T])
                    u, inv = np.unique(Ts, return_inverse=True)
                    Vs, Fs = V[u], inv.reshape(-1, 3)
                    hit = np.concatenate([wall_crossings(Vs, Fs), coplanar_overlaps(Vs, Fs)])
                    if (hit >= len(near)).any():
                        continue
                score = float(q.min())
                if best is None or score > best[0] + 1e-12:
                    best = (score, tris)
            if best is None:
                continue
            alive[fs] = False
            new.extend(best[1])
            used |= set(ring) | {v}
            changed += 1
        if not changed:
            break
        rec["points_out"] += changed
        F = np.vstack([F[alive], np.array(new, np.int64).reshape(-1, 3)])
        bad, _nf, _nn = bad_triangles(V, F, h)
    # points no triangle uses any more are dropped (the caller's arrays are re-indexed)
    used_pts = np.unique(F)
    if len(used_pts) < len(V):
        remap = -np.ones(len(V), np.int64)
        remap[used_pts] = np.arange(len(used_pts))
        V, F = V[used_pts], remap[F]
        rec["kept_points"] = used_pts
    _b, nf1, nn1 = bad_triangles(V, F, h)
    rec["after"] = {"flat_folds": nf1, "needles": nn1}
    rec["passes"] = nf1 == 0 and nn1 == 0
    if len(_b):
        rec["left_at"] = spots(V, F, _b)
    return V, F, rec


def words(rec: dict) -> str:
    """WALL-tmp37 in plain words: the folded specks mended, or where some are left."""
    if not isinstance(rec, dict):
        return ""
    before = int((rec.get("before") or {}).get("flat_folds") or 0) + int((rec.get("before") or {}).get("needles") or 0)
    if not before:
        return ""
    left = rec.get("left_at") or []
    if not left:
        return (f"At {int(rec.get('points_out') or 0)} point{'s' if int(rec.get('points_out') or 0) != 1 else ''} the "
                "wall had a triangle folded flat onto its neighbour; the triangles there were laid again.")
    at = "; ".join(f"({p[0]:g}, {p[1]:g}, {p[2]:g}) mm" for p in left[:5])
    return (f"The wall still has a triangle folded onto its neighbour at {len(left)} place"
            f"{'s' if len(left) != 1 else ''}: {at}.")


__all__ = ["FOLD_DEG", "NEEDLE_AREA", "NEEDLE_Q", "RULE", "bad_triangles", "census", "fold_angles", "mend",
           "needles", "words"]
