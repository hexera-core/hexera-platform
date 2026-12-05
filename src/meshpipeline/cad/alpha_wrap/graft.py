# Responsibility: WALL-tmp19 - a wall that will not come clean at a few spots is mended there only: a patch round each
# spot cut out and the skin it was made from stitched in along the cut's rim, the patch grown ring by ring.
# Owns: the spots (crossing triangles and edges shared three ways), the cuts, the patches, the stitching strip, the
# record and the words.
# Boundaries: millimetres; the result is closed when the cut and the patch are each one simple disc (else not used).
# Collaborates with: cad/alpha_wrap/stage.py, engines/bodyfit/internal_mesh.py (call it), cad/alpha_wrap/mend.py (the
# crossing test, the rings).
"""WALL-tmp19: SHARP EDGES KEPT EXCEPT AT N SPOTS.

A wall with the file's sharp edges traced on it (LAD-cfd-tmp18) may still cross itself at a few narrow places after
the mend (WALL-tmp5) and the local re-make (WALL-tmp16). Before, one such spot sent the whole wall to the plain
version (made without traced edges), and every sharp edge of the part was lost for it. Here the plain wall is used
only round the spots: the edged wall's triangles within a few rings of each spot are cut out, the plain wall's
triangles over the same place (one ring less, so a seam is left) are cut from it, and the two are stitched along
their rims by a strip of triangles. A spot still crossed is cut again with more rings (GRAFT_RINGS); a spot crossed
with the most rings leaves the whole edged wall unused (the caller keeps the plain wall, as before).
"""
from __future__ import annotations

import time

import numpy as np

RULE = "WALL-tmp19"
#: WALL-tmp19: each stuck spot's ring grows through these (rings of triangles round its seeds); 32 and 64 added 5 Dec so a
#: spot still crossed at 16 keeps growing on its own instead of every traced edge on the wall being dropped for it
GRAFT_RINGS = (1, 2, 4, 8, 16, 32, 64)
#: a plain-wall triangle belongs to the patch when the nearest edged-wall triangle facing its way is cut out
FACING_COS = 0.2


def _edge_faces(F: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(face pairs sharing an edge (k, 2), sorted edges (3n, 2) with their face in `fid`) - manifold pairs only."""
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    fid = np.tile(np.arange(len(F)), 3)
    o = np.lexsort((E[:, 1], E[:, 0]))
    Es, fs = E[o], fid[o]
    same = np.flatnonzero(np.all(Es[1:] == Es[:-1], axis=1))
    return np.stack([fs[same], fs[same + 1]], axis=1), Es


def _components(mask: np.ndarray, adj: np.ndarray) -> np.ndarray:
    """A component number per face in `mask` (-1 elsewhere), faces joined across shared edges."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    n = len(mask)
    a = adj[mask[adj[:, 0]] & mask[adj[:, 1]]]
    g = coo_matrix((np.ones(len(a)), (a[:, 0], a[:, 1])), shape=(n, n))
    _k, lab = connected_components(g, directed=False)
    out = np.full(n, -1, np.int64)
    if mask.any():
        _u, inv = np.unique(lab[mask], return_inverse=True)
        out[mask] = inv
    return out


def _fill_holes(mask: np.ndarray, adj: np.ndarray) -> np.ndarray:
    """`mask` with every face it encloses added: of the faces outside it, all but the largest connected set."""
    rest = _components(~mask, adj)
    if rest.max(initial=-1) < 1:
        return mask
    big = np.argmax(np.bincount(rest[rest >= 0]))
    return mask | ((rest >= 0) & (rest != big))


def _loops(F: np.ndarray) -> list[np.ndarray] | None:
    """The boundary loops of a triangle set, each as its points in the triangles' own winding; None when a point has
    two boundary edges leaving it (not a simple rim)."""
    E = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    key = np.sort(E, axis=1)
    _u, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    B = E[cnt[inv.ravel()] == 1]
    if not len(B):
        return []
    nxt: dict[int, int] = {}
    for a, b in B.tolist():
        if a in nxt:
            return None
        nxt[a] = b
    loops, seen = [], set()
    for s in list(nxt):
        if s in seen:
            continue
        loop, p = [], s
        while p not in seen:
            seen.add(p)
            loop.append(p)
            p = nxt.get(p, -1)
            if p < 0:
                return None
        if p != s:
            return None
        loops.append(np.asarray(loop, np.int64))
    return loops


def _zip(P: np.ndarray, A: np.ndarray, B: np.ndarray) -> np.ndarray:
    """A strip of triangles between two closed rims running the same way round (points P): A's edges a_i -> a_i+1
    and B's edges b_j+1 -> b_j are the strip's (so A is the kept wall's rim reversed, B the patch's rim as wound);
    each step adds the shorter of the two diagonals."""
    n, m = len(A), len(B)
    j0 = int(np.argmin(np.linalg.norm(P[B] - P[A[0]], axis=1)))
    B = np.roll(B, -j0)
    T = []
    i = j = 0
    while i < n or j < m:
        a, an = A[i % n], A[(i + 1) % n]
        b, bn = B[j % m], B[(j + 1) % m]
        if j >= m or (i < n and np.linalg.norm(P[an] - P[b]) <= np.linalg.norm(P[a] - P[bn])):
            T.append((a, an, b))
            i += 1
        else:
            T.append((a, bn, b))
            j += 1
    return np.asarray(T, np.int64)


def _patches(We, Fe, Wp, Fp, region_lab: np.ndarray, adj_p: np.ndarray) -> np.ndarray:
    """A patch number per plain-wall triangle (-1: not in a patch): the cut-out place it lies over (its nearest
    edged triangle facing its way), one ring in from the patch's rim, the largest piece of each, its holes filled."""
    from scipy.spatial import cKDTree
    ne = np.cross(We[Fe[:, 1]] - We[Fe[:, 0]], We[Fe[:, 2]] - We[Fe[:, 0]])
    ne /= np.maximum(np.linalg.norm(ne, axis=1), 1e-300)[:, None]
    npl = np.cross(Wp[Fp[:, 1]] - Wp[Fp[:, 0]], Wp[Fp[:, 2]] - Wp[Fp[:, 0]])
    npl /= np.maximum(np.linalg.norm(npl, axis=1), 1e-300)[:, None]
    Cp = Wp[Fp].mean(axis=1)
    k = 6
    _d, jj = cKDTree(We[Fe].mean(axis=1)).query(Cp, k=k)
    jj = np.asarray(jj).reshape(len(Cp), k)
    ok = np.einsum("ijk,ik->ij", ne[jj], npl) > FACING_COS
    first = np.where(ok.any(axis=1), jj[np.arange(len(Cp)), np.argmax(ok, axis=1)], jj[:, 0])
    lab = region_lab[first]
    out = np.full(len(Fp), -1, np.int64)
    for q in np.unique(lab[lab >= 0]):
        m = lab == q
        # one ring in: no triangle touching a point of a triangle outside the patch
        rim_pts = np.unique(Fp[~m].ravel())
        m &= ~np.isin(Fp, rim_pts).any(axis=1)
        if not m.any():
            continue
        comp = _components(m, adj_p)
        big = np.argmax(np.bincount(comp[comp >= 0]))
        m = _fill_holes(comp == big, adj_p) & (out < 0)
        out[m] = q
    return out


def _assemble(We, Fe, Wp, Fp, region: np.ndarray, adj_e: np.ndarray, adj_p: np.ndarray):
    """(result, cut pieces, the cut pieces that are not simple discs): result = (points, triangles, cut piece number
    per edged triangle, source per triangle) of the edged wall with `region` cut out and the plain wall's patches
    stitched in, None while any cut or patch is not a simple disc - those pieces (one rim each, a patch with one rim,
    no two cuts touching at a point) are named, so only they are cut wider."""
    region = _fill_holes(region, adj_e)
    comp = _components(region, adj_e)
    nq = int(comp.max(initial=-1)) + 1
    if nq == 0:
        return None, comp, np.zeros(0, np.int64)
    bad: set[int] = set()
    rims: dict[int, np.ndarray] = {}
    for q in range(nq):
        lq = _loops(Fe[comp == q])
        if lq is None or len(lq) != 1:
            bad.add(q)
        else:
            rims[q] = lq[0]
    # two cuts meeting at a point (the kept wall pinched there): both cut wider
    owner = np.full(len(We), -1, np.int64)
    for q, r in rims.items():
        hit = owner[r] >= 0
        if hit.any():
            bad.update(int(x) for x in np.unique(owner[r][hit]))
            bad.add(q)
        owner[r] = q
    pl = _patches(We, Fe, Wp, Fp, comp, adj_p)
    pats: dict[int, np.ndarray] = {}
    for q in range(nq):
        mq = pl == q
        if not mq.any():
            bad.add(q)
            continue
        Bl = _loops(Fp[mq])
        if Bl is None or len(Bl) != 1:
            bad.add(q)
        else:
            pats[q] = Bl[0]
    if bad:
        return None, comp, np.asarray(sorted(bad), np.int64)
    keep = ~region
    P = np.vstack([We, Wp])
    off = len(We)
    parts = [Fe[keep]]
    # where each triangle came from: (0, edged triangle), (1, plain triangle), (2, -1) the stitching strip
    src = [np.stack([np.zeros(int(keep.sum()), np.int64), np.flatnonzero(keep)], axis=1)]
    for q in range(nq):
        mq = pl == q
        parts.append(Fp[mq] + off)
        src.append(np.stack([np.ones(int(mq.sum()), np.int64), np.flatnonzero(mq)], axis=1))
        # the cut's rim as the cut winds it is the kept wall's hole rim run backwards
        Z = _zip(P, rims[q], pats[q] + off)
        parts.append(Z)
        src.append(np.stack([np.full(len(Z), 2, np.int64), np.full(len(Z), -1, np.int64)], axis=1))
    F = np.vstack(parts)
    used, Fc = np.unique(F, return_inverse=True)
    return (P[used], Fc.reshape(-1, 3).astype(np.int64), comp, np.vstack(src)), comp, np.zeros(0, np.int64)


def _bad(W: np.ndarray, F: np.ndarray) -> np.ndarray:
    """The triangles that keep a wall from passing: those crossing another, and those on an edge shared by three or
    more triangles."""
    from meshpipeline.cad.alpha_wrap import mend as MD
    c = MD.crossings(W, F)
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    _u, inv, cnt = np.unique(E, axis=0, return_inverse=True, return_counts=True)
    many = np.flatnonzero(cnt[inv.ravel()] > 2) % len(F)
    return np.unique(np.concatenate([np.asarray(c, np.int64), many]))


def _clusters(W: np.ndarray, F: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """A place number per crossing triangle: centres nearer than twice their median edge are one place."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    Pt = W[F[tris]]
    e = max(float(np.median(np.linalg.norm(Pt - np.roll(Pt, 1, axis=1), axis=2))), 1e-300)
    pr = cKDTree(Pt.mean(axis=1)).query_pairs(2.0 * e, output_type="ndarray")
    n = len(tris)
    g = coo_matrix((np.ones(len(pr)), (pr[:, 0], pr[:, 1])), shape=(n, n)) if len(pr) else coo_matrix((n, n))
    return connected_components(g, directed=False)[1]


def graft(We: np.ndarray, Fe: np.ndarray, Wp: np.ndarray, Fp: np.ndarray, *, seconds: float = 600.0,
          labels: np.ndarray | None = None, plabels: np.ndarray | None = None
          ) -> tuple[np.ndarray, np.ndarray, dict]:
    """WALL-tmp19: (points, triangles, record) - the wall (We, Fe) with the plain wall's triangles (Wp, Fp) stitched in
    round each place it crosses itself or has an edge shared by three or more triangles, each place's cut grown through
    GRAFT_RINGS until no such triangle is left. record["passes"]: none left (the caller gates the result; else it keeps
    what it had). `labels` (one per triangle of Fe) / `plabels` (of Fp): the patch each triangle belongs to - the
    result's are in record["labels"] (the strip's from its nearest kept triangle; a plain triangle's from `plabels`, or
    its nearest kept triangle's)."""
    from meshpipeline.cad.alpha_wrap import mend as MD
    t0 = time.monotonic()
    We, Fe = np.asarray(We, np.float64), np.asarray(Fe, np.int64)
    Wp, Fp = np.asarray(Wp, np.float64), np.asarray(Fp, np.int64)
    c = _bad(We, Fe)
    rec: dict = {"rule": RULE, "crossing_before": int(len(c)), "tries": []}
    if not len(c):
        rec.update(passes=True, places=0)
        if labels is not None:
            rec["labels"] = np.asarray(labels)
        return We, Fe, rec
    lab = _clusters(We, Fe, c)
    nq = int(lab.max()) + 1
    level = np.zeros(nq, np.int64)
    rec["places"] = nq
    adj_e, _ = _edge_faces(Fe)
    adj_p, _ = _edge_faces(Fp)
    seeds = [np.unique(Fe[c[lab == q]].ravel()) for q in range(nq)]
    seed_tris = [c[lab == q] for q in range(nq)]
    a0 = float(0.5 * np.linalg.norm(np.cross(We[Fe[:, 1]] - We[Fe[:, 0]], We[Fe[:, 2]] - We[Fe[:, 0]]), axis=1).sum())
    best = None
    from meshpipeline.cad.alpha_wrap import watched as WA
    # WATCH-1 (the owner, 5 Dec): under the progress watch no clock ends the stitching - its tries are bounded by the
    # rings (every try widens a place or ends); it stops only when the watch finds a try stuck
    loop = WA.Loop("the stitching round the spots", plain="clean-up of the wall") if WA.on() else None
    if loop is not None:
        seconds = float("inf")
    while time.monotonic() - t0 < seconds:
        if loop is not None and loop.tick():
            rec["watch"] = loop.facts(then="so the wall was kept as it was")
            break
        region = np.zeros(len(Fe), bool)
        for q in range(nq):
            pts = seeds[q]
            for _ in range(GRAFT_RINGS[level[q]]):
                pts = MD._ring(Fe, pts)
            region |= np.isin(Fe, pts).all(axis=1)
        out, comp, not_disc = _assemble(We, Fe, Wp, Fp, region, adj_e, adj_p)
        step: dict = {"rings": [int(GRAFT_RINGS[k]) for k in level], "cut_triangles": int(region.sum())}
        if out is None:
            # only the places whose cut or patch is not a simple disc are cut wider (every place, when none is named)
            step["why"] = "a cut or a patch was not a simple disc"
            hit = (np.zeros(nq, bool) if len(not_disc) else np.ones(nq, bool))
            for q in range(nq):
                cq = comp[seed_tris[q]]
                hit[q] |= bool(np.isin(cq[cq >= 0], not_disc).any())
            step["not_disc"] = int(hit.sum())
            rec["tries"].append(step)
            if (level[hit] >= len(GRAFT_RINGS) - 1).all():
                break
            level[hit] = np.minimum(level[hit] + 1, len(GRAFT_RINGS) - 1)
            continue
        W, F, comp, src = out
        c2 = _bad(W, F)
        step["crossing"] = int(len(c2))
        rec["tries"].append(step)
        if not len(c2):
            best = (W, F, region, src)
            break
        # the places still crossed are cut wider (by where the crossings are, against each place's seeds)
        from scipy.spatial import cKDTree
        S = np.vstack([We[s] for s in seeds])
        owner = np.concatenate([np.full(len(s), q) for q, s in enumerate(seeds)])
        _d, j = cKDTree(S).query(W[F[c2]].mean(axis=1))
        bad = np.unique(owner[j])
        if (level[bad] >= len(GRAFT_RINGS) - 1).all():
            break
        level[bad] = np.minimum(level[bad] + 1, len(GRAFT_RINGS) - 1)
    rec["seconds"] = round(time.monotonic() - t0, 1)
    if best is None and time.monotonic() - t0 >= seconds:
        rec["stopped_for_time"] = True           # (the caller's safety stop fired: said as such)
    if best is None:
        rec.update(passes=False, crossing_after=int(rec["tries"][-1].get("crossing", -1)) if rec["tries"] else -1)
        return We, Fe, rec
    W, F, region, src = best
    cut = float(0.5 * np.linalg.norm(np.cross(We[Fe[region, 1]] - We[Fe[region, 0]],
                                              We[Fe[region, 2]] - We[Fe[region, 0]]), axis=1).sum())
    # where: each place's centre and how many triangles were cut there
    rec.update(passes=True, crossing_after=0, plain_area_share=round(cut / max(a0, 1e-300), 6),
               triangles=int(len(F)),
               spots=[{"at_mm": np.round(We[seeds[q]].mean(axis=0), 1).tolist(), "rings": int(GRAFT_RINGS[level[q]])}
                      for q in range(nq)])
    if labels is not None:
        from scipy.spatial import cKDTree
        Le = np.asarray(labels)
        out_l = np.empty(len(F), Le.dtype)
        kept = src[:, 0] == 0
        out_l[kept] = Le[src[kept, 1]]
        pl = src[:, 0] == 1
        if plabels is not None:
            out_l[pl] = np.asarray(plabels)[src[pl, 1]]
        near = ~kept if plabels is None else src[:, 0] == 2
        if near.any():
            C = W[F].mean(axis=1)
            _d, j = cKDTree(C[kept]).query(C[near])
            out_l[near] = out_l[kept][j]
        rec["labels"] = out_l
    return W, F, rec


def words(rec: dict, *, edges: bool = True) -> str:
    """WALL-tmp19 in plain words, said with the delivered mesh (`edges`: the wall carried the traced sharp edges)."""
    if not isinstance(rec, dict) or not rec.get("passes") or not rec.get("places"):
        return ""
    n = int(rec["places"])
    share = 100.0 * float(rec.get("plain_area_share") or 0.0)
    if not edges:
        return (f"At {n} small spot{'s' if n != 1 else ''} ({share:.2g}% of the wall) the wall would have crossed "
                "itself; there it is the wrapped surface as laid onto your part, everywhere else the even re-meshed "
                "wall.")
    return (f"Your part's sharp edges are kept on the wall except at {n} small spot{'s' if n != 1 else ''} "
            f"({share:.2g}% of the wall), where the wall would have crossed itself; there the wall follows the "
            "wrapped surface without them.")


__all__ = ["GRAFT_RINGS", "RULE", "graft", "words"]
