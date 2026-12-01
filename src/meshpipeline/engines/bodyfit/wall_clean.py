# Responsibility: Mend the wall triangles a CAD face narrower than the wall cell leaves behind - thin triangles (needles, one edge far shorter than the others; caps, three corners nearly on a line) - before any layer or cell stands on them: thin triangles collapsed along an edge, then edge pairs flipped to their Delaunay diagonal, each step only where the wall's shape moves by no more than a small share of the wall cell.
# Owns: the wall cleanup's rule numbers (THIN_DEG, MOVE_SHARE, FLIP_DEG, TURN_DEG, SHARP_DEG) and its record keys (wall_thin_collapsed, wall_edges_flipped, wall_clean_off_max, wall_pairs_past_70/85).
# Boundaries: pure numpy on (points, triangles); it never adds or moves a point (a collapsed node is left unused) and never moves a fixed node. bodyfit_mesh.surface keeps the wall as meshed when the mended one fails its fold, crossing or open-edge check.
# Collaborates with: engines/bodyfit/bodyfit_mesh.py (the wall's stage calls clean() before it writes the wall), engines/bodyfit/prism_layers.py (whose prisms inherit the wall pair's angle).
"""THE WALL'S THIN TRIANGLES.

gmsh meshes the wall one CAD face at a time. A face narrower than the wall cell (a thin chamfer, a rim strip, a small
step, a sliver face the CAD left between two others) comes out one triangle across: needles, whose short edge crosses
the strip and whose long edges run along it, and caps, whose three corners lie nearly on a line. Every cell standing
on two such triangles that share an edge is out of square by the wall pair's own angle - the line between their
centres runs almost along the edge - and no layer height mends it. Board census, 1 Dec: on 00000645 341 of the 421
faces past 85 degrees were prism side faces over wall pairs already past 70 (needles 1-3 degrees sharp, 2.7 mm long,
0.05 mm across); on 00039005, 00063879, 00011034 and the grounded 00061861 nearly every face past 85 was between two
tetrahedra standing on such a pair where the layers had been taken off. So, before any cell is built:

1. THIN TRIANGLES. A triangle with a corner under THIN_DEG has an edge collapsed - its shortest first; one end goes
   onto the other, the end on more sharp edges staying so a corner keeps its place - when the old place of the moved
   end lies within MOVE_SHARE of the wall cell of the triangles it moves into (the wall's shape moves no more), no
   triangle round it turns by more than TURN_DEG or comes out with a corner under THIN_DEG that it did not have, and
   the wall does not pinch (the two ends share no neighbour but the two triangles' third corners). A narrow strip's
   two rims become one.
2. FLIPS. Two triangles on one edge whose opposite angles sum past 180 degrees swap the edge for the other diagonal
   (Delaunay) when their planes are within FLIP_DEG, or the new diagonal passes within MOVE_SHARE of the wall cell of
   the old one and neither new triangle turns by more than TURN_DEG.
"""
from __future__ import annotations

import numpy as np

#: a thin triangle has a corner under this many degrees (a needle whose short edge is a tenth of its long ones: 5.7)
THIN_DEG = 6.0
#: the most a step may move the wall's shape, as a share of the wall cell
MOVE_SHARE = 0.1
#: a triangle round the moved end, or a flipped pair's new triangle, may turn by at most this many degrees
TURN_DEG = 60.0
#: an edge whose two triangles' planes differ by more than this is a sharp edge (its corner kept in a collapse)
SHARP_DEG = 30.0
#: a pair whose two planes are within this many degrees flips whatever the move (the wall's shape barely moves)
FLIP_DEG = 5.0
PASSES = 30


def _normals(X: np.ndarray, T: np.ndarray) -> np.ndarray:
    n = np.cross(X[T[:, 1]] - X[T[:, 0]], X[T[:, 2]] - X[T[:, 0]])
    return n / np.maximum(np.linalg.norm(n, axis=1)[:, None], 1e-300)


def min_angles(X: np.ndarray, T: np.ndarray) -> np.ndarray:
    """Each triangle's smallest corner, degrees."""
    out = np.full(len(T), 180.0)
    for i in range(3):
        u = X[T[:, (i + 1) % 3]] - X[T[:, i]]
        v = X[T[:, (i + 2) % 3]] - X[T[:, i]]
        c = np.einsum("ij,ij->i", u, v) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1), 1e-300)
        out = np.minimum(out, np.degrees(np.arccos(np.clip(c, -1.0, 1.0))))
    return out


def edge_pairs(T: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(t1, t2, edge (a, b) as wound in t1, t1's third corner, t2's third corner) of every edge two triangles share."""
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    third = np.concatenate([T[:, 2], T[:, 0], T[:, 1]])
    tri = np.tile(np.arange(len(T)), 3)
    key = np.sort(E, axis=1)
    o = np.lexsort((tri, key[:, 1], key[:, 0]))
    ks, ts, es, th = key[o], tri[o], E[o], third[o]
    i = np.where(np.all(ks[1:] == ks[:-1], axis=1))[0]
    return ts[i], ts[i + 1], es[i], th[i], th[i + 1]


def pair_angles(X: np.ndarray, T: np.ndarray) -> np.ndarray:
    """Per edge two triangles share (edge_pairs' order): the wall pair's own out-of-square angle in degrees - the line
    between the two centroids against the edge's normal in the wall. Every prism standing on the pair has about it."""
    t1, t2, e, _c, _d = edge_pairs(T)
    if not len(t1):
        return np.zeros(0)
    cen = X[T].mean(axis=1)
    n = _normals(X, T)
    ne = np.cross(X[e[:, 1]] - X[e[:, 0]], n[t1] + n[t2])
    dd = cen[t2] - cen[t1]
    c = np.abs(np.einsum("ij,ij->i", dd, ne)) / np.maximum(np.linalg.norm(dd, axis=1) * np.linalg.norm(ne, axis=1),
                                                           1e-300)
    return np.degrees(np.arccos(np.clip(c, 0.0, 1.0)))


def _point_triangles(p: np.ndarray, P: np.ndarray) -> float:
    """The distance from point p to the nearest of triangles P (k, 3, 3)."""
    best = np.inf
    for a, b, c in P:
        ab, ac, ap = b - a, c - a, p - a
        n = np.cross(ab, ac)
        nn = float(n @ n)
        if nn > 0:
            # inside the triangle's prism: the distance to its plane
            q = p - (ap @ n) / nn * n
            v0, v1, v2 = ac, ab, q - a
            d00, d01, d11, d20, d21 = v0 @ v0, v0 @ v1, v1 @ v1, v2 @ v0, v2 @ v1
            den = d00 * d11 - d01 * d01
            if den > 0:
                u = (d11 * d20 - d01 * d21) / den
                w = (d00 * d21 - d01 * d20) / den
                if u >= 0 and w >= 0 and u + w <= 1:
                    best = min(best, abs(float(ap @ n)) / np.sqrt(nn))
                    continue
        for s, e in ((a, b), (b, c), (c, a)):
            se = e - s
            t = float(np.clip((p - s) @ se / max(float(se @ se), 1e-300), 0.0, 1.0))
            best = min(best, float(np.linalg.norm(p - (s + t * se))))
    return best


def collapse_thin(X: np.ndarray, T: np.ndarray, h: float, fixed: np.ndarray | None = None,
                  rec: dict | None = None, frozen: np.ndarray | None = None) -> np.ndarray:
    """T with its thin triangles collapsed (1.); rows of collapsed triangles removed, X unchanged (a collapsed node is
    no longer used). `h`: the wall cell (X's units). `fixed` (bool per node): nodes that never move (another node may
    come onto them); `frozen`: nodes no collapse touches at all."""
    rec = {} if rec is None else rec
    X = np.asarray(X, float)
    T = np.asarray(T, np.int64).copy()
    nv = len(X)
    fixed = np.zeros(nv, bool) if fixed is None else np.asarray(fixed, bool)
    frozen = np.zeros(nv, bool) if frozen is None else np.asarray(frozen, bool)
    turn = np.cos(np.radians(TURN_DEG))
    sharp_cos = np.cos(np.radians(SHARP_DEG))
    tol = MOVE_SHARE * float(h)
    total, off_max = 0, 0.0
    for _ in range(PASSES):
        ma = min_angles(X, T)
        cand = np.where(ma < THIN_DEG)[0]
        if not len(cand):
            break
        cand = cand[np.lexsort((cand, ma[cand]))]
        n = _normals(X, T)
        flat_idx = T.ravel()
        order = np.argsort(flat_idx, kind="stable")
        tri_of = order // 3
        start = np.searchsorted(flat_idx[order], np.arange(nv + 1))
        t1, t2, e, _c, _d = edge_pairs(T)
        sh = np.einsum("ij,ij->i", n[t1], n[t2]) < sharp_cos
        deg = np.bincount(e[sh].ravel(), minlength=nv)
        busy = np.zeros(nv, bool)
        dead = np.zeros(len(T), bool)
        done = 0
        for t in cand.tolist():
            if dead[t]:
                continue
            L = [float(np.linalg.norm(X[T[t, (k + 1) % 3]] - X[T[t, k]])) for k in range(3)]
            for k in sorted(range(3), key=lambda q: (L[q], q)):
                a0, b0 = int(T[t, k]), int(T[t, (k + 1) % 3])
                if busy[a0] or busy[b0]:
                    break
                if frozen[a0] or frozen[b0]:
                    continue
                # the end on more sharp edges stays (a fixed end always); then the other way round
                first = (a0, b0) if (fixed[b0] or (not fixed[a0] and (deg[a0], -a0) <= (deg[b0], -b0))) else (b0, a0)
                tried = False
                for a, b in (first, first[::-1]):
                    if fixed[a]:
                        continue
                    ra = tri_of[start[a]:start[a + 1]]
                    rb = tri_of[start[b]:start[b + 1]]
                    ra, rb = ra[~dead[ra]], rb[~dead[rb]]
                    both = np.intersect1d(ra, rb)
                    if len(both) != 2:
                        continue
                    third = np.setdiff1d(np.unique(T[both]), [a, b])
                    na = np.setdiff1d(np.unique(T[ra]), [a])
                    nb = np.setdiff1d(np.unique(T[rb]), [b])
                    if len(np.intersect1d(na, nb)) != len(third):
                        continue                                   # the wall would pinch there
                    moved = np.setdiff1d(ra, both)
                    if not len(moved):
                        continue
                    Tm = T[moved].copy()
                    Tm[Tm == a] = b
                    if (np.einsum("ij,ij->i", _normals(X, Tm), n[moved]) < turn).any():
                        continue
                    if (min_angles(X, Tm) < np.minimum(min_angles(X, T[moved]), THIN_DEG)).any():
                        continue                                   # it would make a thin triangle of its own
                    off = _point_triangles(X[a], X[Tm])
                    if off > tol:
                        continue
                    T[moved] = Tm
                    dead[both] = True
                    busy[np.unique(T[np.concatenate([ra, rb])])] = True
                    off_max = max(off_max, off)
                    done += 1
                    tried = True
                    break
                if tried:
                    break
        T = T[~dead]
        total += done
        if not done:
            break
    rec["wall_thin_collapsed"] = int(total)
    rec["wall_clean_off_max"] = round(off_max, 6)
    return T


def flip_pairs(X: np.ndarray, T: np.ndarray, h: float, rec: dict | None = None,
               frozen: np.ndarray | None = None) -> np.ndarray:
    """T with every pair that is not Delaunay (opposite angles past 180 degrees) flipped to its other diagonal (2.),
    the worst first, passes until none is left; no edge made twice; no pair with a `frozen` corner flipped."""
    rec = {} if rec is None else rec
    X = np.asarray(X, float)
    T = np.asarray(T, np.int64).copy()
    cosd = np.cos(np.radians(FLIP_DEG))
    turn = np.cos(np.radians(TURN_DEG))
    tol = MOVE_SHARE * float(h)
    nv = len(X)
    total = 0

    def ang(p, q, r):
        u, v = X[q] - X[p], X[r] - X[p]
        cs = np.einsum("ij,ij->i", u, v) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1), 1e-300)
        return np.arccos(np.clip(cs, -1.0, 1.0))
    for _ in range(PASSES):
        t1, t2, e, c, d = edge_pairs(T)
        a, b = e[:, 0], e[:, 1]
        n = _normals(X, T)
        viol = ang(c, a, b) + ang(d, a, b) - np.pi
        nn = n[t1] + n[t2]
        n1 = np.cross(X[a] - X[c], X[d] - X[c])
        n2 = np.cross(X[b] - X[d], X[c] - X[d])
        # how far the new diagonal passes from the old: the most the flip moves the wall
        m = np.cross(X[b] - X[a], X[d] - X[c])
        gap = np.abs(np.einsum("ij,ij->i", X[c] - X[a], m)) / np.maximum(np.linalg.norm(m, axis=1), 1e-300)
        u1 = n1 / np.maximum(np.linalg.norm(n1, axis=1)[:, None], 1e-300)
        u2 = n2 / np.maximum(np.linalg.norm(n2, axis=1)[:, None], 1e-300)
        kept = np.minimum.reduce([np.einsum("ij,ij->i", u, w) for u in (u1, u2) for w in (n[t1], n[t2])])
        ok = (np.einsum("ij,ij->i", n[t1], n[t2]) >= cosd) | ((gap <= tol) & (kept >= turn))
        ok &= (viol > 1e-9) & (np.einsum("ij,ij->i", n1, nn) > 0) & (np.einsum("ij,ij->i", n2, nn) > 0)
        if frozen is not None:
            ok &= ~(frozen[a] | frozen[b] | frozen[c] | frozen[d])
        cand = np.where(ok)[0]
        if not len(cand):
            break
        cand = cand[np.lexsort((cand, -viol[cand]))]
        E = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
        have = set((E[:, 0] * nv + E[:, 1]).tolist())
        busy = np.zeros(len(T), bool)
        done = 0
        for i in cand.tolist():
            if busy[t1[i]] or busy[t2[i]]:
                continue
            k = min(c[i], d[i]) * nv + max(c[i], d[i])
            if k in have:
                continue
            T[t1[i]] = [c[i], a[i], d[i]]
            T[t2[i]] = [d[i], b[i], c[i]]
            busy[t1[i]] = busy[t2[i]] = True
            have.add(k)
            done += 1
        total += done
        if not done:
            break
    rec["wall_edges_flipped"] = int(rec.get("wall_edges_flipped", 0)) + int(total)
    return T


def clean(X: np.ndarray, T: np.ndarray, h: float, fixed: np.ndarray | None = None,
          rec: dict | None = None, frozen: np.ndarray | None = None) -> np.ndarray:
    """The wall's triangles with its thin triangles collapsed and its pairs flipped (1. and 2.), then collapsed and
    flipped once more (a flip can turn two caps into two needles). `frozen`: nodes no step touches."""
    rec = {} if rec is None else rec
    rec["wall_edges_flipped"] = 0
    before = pair_angles(X, T)
    T2 = collapse_thin(X, T, h, fixed, rec, frozen)
    T2 = flip_pairs(X, T2, h, rec, frozen)
    r2: dict = {}
    T2 = flip_pairs(X, collapse_thin(X, T2, h, fixed, r2, frozen), h, rec, frozen)
    rec["wall_thin_collapsed"] += r2["wall_thin_collapsed"]
    rec["wall_clean_off_max"] = max(rec["wall_clean_off_max"], r2["wall_clean_off_max"])
    after = pair_angles(X, T2)
    rec["wall_pairs_past_70"] = [int((before > 70).sum()), int((after > 70).sum())]
    rec["wall_pairs_past_85"] = [int((before > 85).sum()), int((after > 85).sum())]
    return T2


__all__ = ["clean", "collapse_thin", "edge_pairs", "flip_pairs", "min_angles", "pair_angles"]
