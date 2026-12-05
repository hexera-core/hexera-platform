# Responsibility: WALL-tmp5 - a wrapped wall that crosses itself at a few places after its remesh and gate is mended
# there only: the points round each crossing are held on the skin the remesh was made from (which does not cross
# itself), the ring widening until no crossing is left.
# Owns: which points are held, the rings, the record and the words.
# Boundaries: moves points only - the wall's triangles are never changed, so a closed wall stays closed; millimetres.
# Collaborates with: cad/alpha_wrap/stage.py (_clean_wall calls hold_crossings after the gate),
# engines/bodyfit/bodyfit_mesh.wall_crossings (the crossing test the gate uses).
"""WALL-tmp5: A CROSSING IS MENDED WHERE IT IS.

The remesh (mmgs) can fold the wall over itself at a few places - a thin edge, a tight corner - where the skin it was
given did not cross itself. Before, three crossing triangles on a wall of a million refused the whole wall after
27 minutes of work (lab sweep, 4 Dec). Now the points of the crossing triangles, and a ring of their neighbours, are
put on the nearest point of that skin; the crossing test is run again and the ring widened (MEND_ROUNDS) until no
crossing is left. The rest of the wall is untouched, and how many places, how much of the wall and how far the points
moved are recorded and said.
"""
from __future__ import annotations

import numpy as np

RULE = "WALL-tmp5"
#: the rings of neighbours held round the crossings, one more each round
MEND_ROUNDS = 5
#: a point is held on the nearest skin triangle that faces its own way (a thin part's other side faces away: the
#: nearest triangle there is the wrong side), among the MEND_CANDIDATES triangles whose centres are nearest
MEND_FACING_COS = 0.0
MEND_CANDIDATES = 32


#: WALL-tmp11: two wall triangles lying in one plane and overlapping there (a triangle folded flat onto its neighbour,
#: or two flat pieces laid over each other) - the crossing test (a segment through a triangle) cannot see them, as no
#: segment crosses a plane it lies in, while the tetrahedral filler stops on them ("Invalid boundary mesh (overlapping
#: facets)", b001_021, lab 4 Dec). Parallel within COPLANAR_DEG, apart by at most COPLANAR_GAP of their size, and
#: overlapping in the plane by more than OVERLAP_EPS of their size.
COPLANAR_DEG = 1.0
COPLANAR_GAP = 1e-3
OVERLAP_EPS = 1e-6
COPLANAR_PAIRS_MAX = 50_000_000


def coplanar_overlaps(X: np.ndarray, T: np.ndarray) -> np.ndarray:
    """WALL-tmp11: indices of the triangles (points X, triangles T) that overlap another one lying in their plane."""
    from scipy.spatial import cKDTree
    none = np.zeros(0, dtype=np.int64)
    X = np.asarray(X, np.float64)
    T = np.asarray(T, np.int64)
    if len(T) < 2:
        return none
    P = X[T]
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    nn = np.linalg.norm(n, axis=1)
    good = nn > 0
    nu = n / np.maximum(nn, 1e-300)[:, None]
    c = P.mean(axis=1)
    r = np.linalg.norm(P - c[:, None, :], axis=2).max(axis=1)
    r0 = max(float(r[r > 0].min()) if (r > 0).any() else 1.0, 1e-300)
    level = np.floor(np.log2(np.maximum(r, r0) / r0)).astype(np.int64)
    classes = [np.where((level == v) & good)[0] for v in np.unique(level)]
    classes = [i for i in classes if len(i)]
    trees = [cKDTree(c[i]) for i in classes]
    cos = float(np.cos(np.radians(COPLANAR_DEG)))
    hit: list[np.ndarray] = []
    total = 0
    for x, (ia, ta) in enumerate(zip(classes, trees, strict=True)):
        ra = float(r[ia].max())
        for ib, tb in zip(classes[x:], trees[x:], strict=True):
            d = ra + float(r[ib].max())
            if ib is ia:
                q = ta.query_pairs(d, output_type="ndarray")
                a_, b_ = ia[q[:, 0]], ia[q[:, 1]]
            else:
                m = ta.sparse_distance_matrix(tb, d, output_type="ndarray")
                a_, b_ = ia[m["i"]], ib[m["j"]]
            total += len(a_)
            if total > COPLANAR_PAIRS_MAX:
                return np.unique(np.concatenate(hit)) if hit else none
            for s in range(0, len(a_), COPLANAR_BLOCK):
                got = _overlap_block(P, c, r, nu, a_[s:s + COPLANAR_BLOCK], b_[s:s + COPLANAR_BLOCK], cos)
                if len(got):
                    hit.append(got)
    return np.unique(np.concatenate(hit)) if hit else none


#: candidate pairs judged at once (memory: about 1 KB a pair)
COPLANAR_BLOCK = 500_000


def _overlap_block(P: np.ndarray, c: np.ndarray, r: np.ndarray, nu: np.ndarray, a_: np.ndarray, b_: np.ndarray,
                   cos: float) -> np.ndarray:
    """The triangles of the candidate pairs (a_, b_) that lie in one plane and overlap there."""
    none = np.zeros(0, dtype=np.int64)
    k = np.einsum("ij,ij->i", c[a_] - c[b_], c[a_] - c[b_]) <= (r[a_] + r[b_]) ** 2
    k &= np.abs(np.einsum("ij,ij->i", nu[a_], nu[b_])) >= cos
    a_, b_ = a_[k], b_[k]
    if not len(a_):
        return none
    size = r[a_] + r[b_]
    off = np.abs(np.einsum("ikj,ij->ik", P[b_] - P[a_, :1], nu[a_])).max(axis=1)
    k = off <= COPLANAR_GAP * size
    a_, b_, size = a_[k], b_[k], size[k]
    if not len(a_):
        return none
    # in the plane of a: two axes, then the six edge normals - an axis that separates them (or meets them only along an
    # edge or at a corner) means no overlap
    e1 = P[a_, 1] - P[a_, 0]
    e1 /= np.maximum(np.linalg.norm(e1, axis=1), 1e-300)[:, None]
    e2 = np.cross(nu[a_], e1)
    A2 = np.stack([np.einsum("ikj,ij->ik", P[a_], e1), np.einsum("ikj,ij->ik", P[a_], e2)], axis=2)
    B2 = np.stack([np.einsum("ikj,ij->ik", P[b_], e1), np.einsum("ikj,ij->ik", P[b_], e2)], axis=2)
    sep = np.zeros(len(a_), bool)
    for S in (A2, B2):
        for j in range(3):
            ed = S[:, (j + 1) % 3] - S[:, j]
            ax = np.stack([-ed[:, 1], ed[:, 0]], axis=1)
            ax /= np.maximum(np.linalg.norm(ax, axis=1), 1e-300)[:, None]
            pa = np.einsum("ikj,ij->ik", A2, ax)
            pb = np.einsum("ikj,ij->ik", B2, ax)
            gap = np.minimum(pa.max(axis=1), pb.max(axis=1)) - np.maximum(pa.min(axis=1), pb.min(axis=1))
            sep |= gap <= OVERLAP_EPS * size
    return np.concatenate([a_[~sep], b_[~sep]])


def crossings(X: np.ndarray, T: np.ndarray) -> np.ndarray:
    """The wall's crossing triangles: those the crossing test finds (bodyfit_mesh.wall_crossings) and those lying
    over another in its plane (WALL-tmp11)."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    a = wall_crossings(X, T)
    b = coplanar_overlaps(X, T)
    return np.unique(np.concatenate([np.asarray(a, np.int64), b])) if len(b) else np.asarray(a, np.int64)


def _ring(F: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """The points of every triangle that touches one of `pts`."""
    touch = np.isin(F, pts).any(axis=1)
    return np.unique(F[touch].ravel())


def _normals(V: np.ndarray, F: np.ndarray) -> np.ndarray:
    """Area-weighted point normals of a triangle surface (unit; zero where none)."""
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    vn = np.zeros_like(V)
    for k in range(3):
        np.add.at(vn, F[:, k], n)
    return vn / np.maximum(np.linalg.norm(vn, axis=1), 1e-300)[:, None]


def _held_points(P: np.ndarray, nP: np.ndarray, T: np.ndarray, tree) -> np.ndarray:
    """The nearest point of the skin triangles T to each point P whose triangle faces the point's own normal nP (the
    plain nearest where none does)."""
    from meshpipeline.cad.inside_space import _closest_on_triangles
    k = min(MEND_CANDIDATES, len(T))
    _d, idx = tree.query(P, k=k)
    idx = np.asarray(idx).reshape(len(P), k)
    Q = _closest_on_triangles(np.repeat(P, k, axis=0), T[idx.ravel()]).reshape(len(P), k, 3)
    d = np.linalg.norm(Q - P[:, None, :], axis=2)
    tn = np.cross(T[idx, 1] - T[idx, 0], T[idx, 2] - T[idx, 0])
    tn /= np.maximum(np.linalg.norm(tn, axis=2), 1e-300)[:, :, None]
    facing = np.einsum("ijk,ik->ij", tn, nP) > MEND_FACING_COS
    dd = np.where(facing, d, np.inf)
    j = np.where(facing.any(axis=1), dd.argmin(axis=1), d.argmin(axis=1))
    return Q[np.arange(len(P)), j]


def hold_crossings(W: np.ndarray, WF: np.ndarray, Vs: np.ndarray, Fs: np.ndarray, *,
                   keep: np.ndarray | None = None,
                   wrap: tuple[np.ndarray, np.ndarray] | None = None,
                   seconds: float | None = None) -> tuple[np.ndarray, dict]:
    """(points, record): the wall (W, WF) with the points round its crossing triangles put on the nearest point of the
    skin (Vs, Fs) it was remeshed from, one ring wider each round until none crosses (MEND_ROUNDS). `wrap` (WALL-tmp11):
    the wrapped surface before it was laid onto the file (which never crosses itself) - where the laid skin crosses
    itself too, the points still crossing are held on it instead, MEND_ROUNDS more. `keep`: points never moved (a
    grounded wall's cap and contact). record["crossing_after"] is 0 when mended. `seconds` (WALL-tmp21): no round
    started past it (the stage's clock)."""
    import time

    from scipy.spatial import cKDTree
    stop = None if seconds is None else time.monotonic() + float(seconds)
    W = np.asarray(W, np.float64)
    WF = np.asarray(WF, np.int64)
    c = crossings(W, WF)
    rec: dict = {"rule": RULE, "crossing_before": int(len(c)), "rounds": []}
    if not len(c):
        rec["crossing_after"] = 0
        return W, rec
    skins = [(np.asarray(Vs, np.float64)[np.asarray(Fs, np.int64)], "laid")]
    if wrap is not None:
        skins.append((np.asarray(wrap[0], np.float64)[np.asarray(wrap[1], np.int64)], "wrapped"))
    nW = _normals(W, WF)
    fixed = np.zeros(len(W), bool)
    if keep is not None and len(keep):
        fixed[np.asarray(keep, np.int64)] = True
    W2 = W.copy()
    first = np.asarray(c, np.int64)
    region = np.unique(WF[c].ravel())
    held = np.zeros(len(W), bool)
    for T, which in skins:
        tree = cKDTree(T.mean(axis=1))
        on = np.zeros(len(W), bool)
        if which == "wrapped":
            rec["wrapped_skin"] = True
        for _k in range(MEND_ROUNDS):
            if stop is not None and time.monotonic() > stop:
                rec["stopped_for_time"] = True
                break
            region = _ring(WF, region)
            move = region[~fixed[region]]
            new = move[~on[move]]
            if len(new):
                W2[new] = _held_points(W[new], nW[new], T, tree)
                on[new] = True
            c = crossings(W2, WF)
            rec["rounds"].append({"skin": which, "held_points": int((held | on).sum()), "crossing": int(len(c))})
            if not len(c):
                break
            region = np.unique(np.concatenate([region, WF[c].ravel()]))
        held |= on
        if not len(c) or rec.get("stopped_for_time"):
            break
        region = np.unique(WF[c].ravel())
    dist = np.linalg.norm(W2 - W, axis=1)
    scale = float(np.ptp(W, axis=0).max()) if len(W) else 1.0
    moved_pts = held & (dist > 1e-9 * scale)
    tri_moved = moved_pts[WF].any(axis=1)
    a = 0.5 * np.linalg.norm(np.cross(W[WF[:, 1]] - W[WF[:, 0]], W[WF[:, 2]] - W[WF[:, 0]]), axis=1)
    rec.update(crossing_after=int(len(c)), held_points=int(held.sum()), moved_points=int(moved_pts.sum()),
               places=_places(W, WF, first),
               held_area_share=round(float(a[tri_moved].sum() / max(a.sum(), 1e-300)), 6),
               moved_max_mm=round(float(dist[moved_pts].max()), 5) if moved_pts.any() else 0.0)
    return W2, rec


def _places(W: np.ndarray, WF: np.ndarray, tris: np.ndarray) -> int:
    """How many separate places the crossing triangles `tris` were at: their centres grouped when nearer than twice
    their median edge (the two sides of one fold are one place)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    if not len(tris):
        return 0
    P = W[WF[tris]]
    e = max(float(np.median(np.linalg.norm(P - np.roll(P, 1, axis=1), axis=2))), 1e-300)
    pr = cKDTree(P.mean(axis=1)).query_pairs(2.0 * e, output_type="ndarray")
    n = len(tris)
    g = coo_matrix((np.ones(len(pr)), (pr[:, 0], pr[:, 1])), shape=(n, n)) if len(pr) else coo_matrix((n, n))
    return int(connected_components(g, directed=False)[0])


def words(rec: dict) -> str:
    """WALL-tmp5 in plain words, said with the delivered mesh."""
    if not isinstance(rec, dict) or not rec.get("moved_points") or rec.get("crossing_after"):
        return ""
    from meshpipeline.cad.alpha_wrap.words import _mm
    n = int(rec.get("places") or 1)
    share = 100.0 * float(rec.get("held_area_share") or 0.0)
    return (f"At {n} small place{'s' if n != 1 else ''} the wall would have crossed itself; there "
            f"({share:.2g}% of the wall) it was kept on the wrapped surface, its points moved at most "
            f"{_mm(rec.get('moved_max_mm') or 0.0)}.")


__all__ = ["MEND_ROUNDS", "RULE", "hold_crossings", "words"]
