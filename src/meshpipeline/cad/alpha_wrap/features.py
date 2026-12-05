# Responsibility: LAD-cfd-tmp18 - put the file's sharp edges back into a wrapped skin after the projection: thin edges
# (a fin's trailing edge) and the lines where two parts meet (a fin on a hull) as rows of skin edges lying on them.
# Owns: the file's smooth patches (split at sharp edges and between separate parts), which patch each skin point lies
# on, the edge points where two patches meet, the split triangles, the points pulled onto their own patch next to an
# edge, and the put-backs that keep the skin from folding or crossing.
# Boundaries: millimetres; the skin stays closed (triangles are only split); moves undone where they fold or cross.
# Collaborates with: cad/alpha_wrap/project.py (runs before it), cad/alpha_wrap/stage.py (calls it), cad/alpha_wrap/
# remesh.py (mmgs keeps the edges found here as ridges: they turn far more than its ridge angle).
"""LAD-cfd-tmp18: THE FILE'S SHARP EDGES BACK ON A WRAPPED WALL.

The wrap rounds every edge by about its size, and the projection back (WRAP-3) pulls each skin point onto the nearest
face of the file: on a smooth face that is exact, but a thin edge stays rounded (its skin points face neither side,
so they are not moved) and the line where a fin meets a hull comes out ragged (each point goes to whichever face is
nearer). Seen on a 1.7 m underwater vehicle (lab, 4 Dec): the fins' and the sail's trailing edges blunt by up to about
a millimetre and saw-toothed, the fin roots notched.

Here the file is split into smooth patches (at edges turning more than SHARP_DEG, and between separate parts), every
skin point is given the patch it lies on, and every skin edge whose ends lie on two patches that meet at an angle
gets a point ON the line where they meet (the two faces' planes intersected, nearest the edge, a few rounds); its
triangles are split there, so the skin carries a row of edges along every sharp edge and every junction. The skin
points next to those rows are pulled onto their own patch (the rounded edge flattened back onto its faces). Every
move that would fold a triangle (turn it more than FLIP_DEG from the skin before) or make the skin cross itself is
undone. mmgs then keeps the rows as ridges (they turn far more than its ridge angle)."""
from __future__ import annotations

import time

import numpy as np

RULE = "LAD-cfd-tmp18"
#: two neighbouring file triangles whose faces turn more than this belong to separate patches (a tessellated round
#: face turns far less from facet to facet; a fin's edge, a groove's corner, a junction far more)
SHARP_DEG = 50.0
#: the meeting line is found in this many rounds (projections onto the two patches, their planes intersected)
ROUNDS = 5
#: an edge point counts as on the meeting line when both patches lie within this share of the skin edge's length
CONVERGED_SHARE = 0.05
#: ...and it may lie at most this many skin-edge lengths (or `reach`) from the edge's middle
REACH_EDGES = 2.0
#: two patches whose planes are nearer parallel than this (1 - cos^2) do not meet at an edge (a flush seam, faces
#: lying on each other)
PARALLEL = 1e-3
#: a move that turns a triangle more than this from the skin before is undone (as WRAP-3)
FLIP_DEG = 75.0
CROSS_ROUNDS = 6
#: the stage hands `reach` as this many wrap sizes: a skin point that far from the file is still read on a patch (a thin
#: edge's rounded cap stands about one wrap size off the edge)
REACH_ALPHAS = 2.0


def cad_patches(T: np.ndarray, sharp_deg: float = SHARP_DEG) -> np.ndarray:
    """The patch of every file triangle (n, 3, 3): neighbours sharing an edge stay in one patch unless their faces turn
    more than `sharp_deg` (orientation read across the edge, so a file wound either way per part reads the same); an
    edge shared by one or by three or more triangles separates; separate parts are separate patches."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    T = np.asarray(T, np.float64).reshape(-1, 3, 3)
    n = len(T)
    if not n:
        return np.zeros(0, np.int64)
    P = T.reshape(-1, 3)
    span = float(np.ptp(P, axis=0).max()) or 1.0
    _u, vid = np.unique(np.round(P / (1e-7 * span)).astype(np.int64), axis=0, return_inverse=True)
    vid = vid.reshape(-1, 3)
    nv = int(vid.max()) + 1
    a, b = vid.ravel(), vid[:, [1, 2, 0]].ravel()
    f = np.repeat(np.arange(n), 3)
    key = np.minimum(a, b).astype(np.int64) * nv + np.maximum(a, b)
    order = np.argsort(key, kind="stable")
    ks = key[order]
    start = np.flatnonzero(np.r_[True, ks[1:] != ks[:-1]])
    count = np.diff(np.r_[start, len(ks)])
    two = start[count == 2]
    o1, o2 = order[two], order[two + 1]
    f1, f2 = f[o1], f[o2]
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    L = np.linalg.norm(N, axis=1)
    N = N / np.maximum(L, 1e-300)[:, None]
    # two triangles wound alike run their shared edge in opposite directions; the same direction: one is turned over
    same_way = (a[o1] < b[o1]) == (a[o2] < b[o2])
    cos = np.einsum("ij,ij->i", N[f1], N[f2]) * np.where(same_way, -1.0, 1.0)
    flat = (L[f1] <= 1e-12 * span * span) | (L[f2] <= 1e-12 * span * span)
    smooth = flat | (cos >= np.cos(np.radians(sharp_deg)))
    g = coo_matrix((np.ones(int(smooth.sum())), (f1[smooth], f2[smooth])), shape=(n, n))
    _k, lab = connected_components(g, directed=False)
    return lab.astype(np.int64)


#: WALL-tmp21: a patch of at most this many triangles is searched whole, all such patches at once (a faceted triangle
#: file is thousands of two-triangle patches: lab 063, 8,069 of them - one distance structure and one search each took
#: 400 of the edges' 509 s)
SMALL_PATCH = 24
_CHUNK = 40_000


class _Patches:
    """The closest point on one patch of the file, with that face's normal; small patches searched whole together,
    each larger one by its own distance structure, built when first asked."""

    def __init__(self, T: np.ndarray, lab: np.ndarray, spacing: float) -> None:
        self.T, self.lab, self.spacing = T, lab, float(spacing)
        order = np.argsort(lab, kind="stable")
        ls = lab[order]
        cut = np.flatnonzero(np.r_[True, ls[1:] != ls[:-1], True])
        self.members = {int(ls[cut[i]]): order[cut[i]:cut[i + 1]] for i in range(len(cut) - 1)}
        self.sd: dict = {}
        N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
        self.N = N / np.maximum(np.linalg.norm(N, axis=1), 1e-300)[:, None]
        # every small patch's triangles in one padded table (-1 past its end)
        nlab = int(lab.max()) + 1 if len(lab) else 0
        size = np.bincount(lab, minlength=nlab) if nlab else np.zeros(0, np.int64)
        self.small = size <= SMALL_PATCH
        k = int(size[self.small].max()) if self.small.any() else 0
        self.pad = np.full((nlab, max(k, 1)), -1, np.int64)
        for p, mem in self.members.items():
            if self.small[p]:
                self.pad[p, :len(mem)] = mem

    def _closest_small(self, X: np.ndarray, L: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        from meshpipeline.cad.inside_space import _closest_on_triangles
        Q, Nq = np.empty_like(X), np.empty_like(X)
        K = self.pad.shape[1]
        for s in range(0, len(X), _CHUNK):
            x, tri = X[s:s + _CHUNK], self.pad[L[s:s + _CHUNK]]
            m = len(x)
            valid = tri >= 0
            tt = np.where(valid, tri, tri[:, :1])
            P = np.repeat(x, K, axis=0)
            C = _closest_on_triangles(P, self.T[tt.ravel()])
            d = np.linalg.norm(C - P, axis=1).reshape(m, K)
            d[~valid] = np.inf
            b = np.argmin(d, axis=1)
            Q[s:s + m] = C.reshape(m, K, 3)[np.arange(m), b]
            Nq[s:s + m] = self.N[tt[np.arange(m), b]]
        return Q, Nq

    def closest(self, X: np.ndarray, L: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(closest points, unit normals) of each X[i] on patch L[i]."""
        from meshpipeline.cad.inside_space import _closest_on_triangles
        from meshpipeline.cad.surface_wrap import SurfaceDistance
        Q, Nq = np.empty_like(X), np.empty_like(X)
        L = np.asarray(L, np.int64)
        sm = self.small[L] if len(L) else np.zeros(0, bool)
        if sm.any():
            Q[sm], Nq[sm] = self._closest_small(X[sm], L[sm])
        for p in np.unique(L[~sm]):
            i = np.flatnonzero(L == p)
            mem = self.members[int(p)]
            if int(p) not in self.sd:
                self.sd[int(p)] = SurfaceDistance(self.T[mem], self.spacing)
            _d, j = self.sd[int(p)].query(X[i])
            t = mem[j]
            Q[i] = _closest_on_triangles(X[i], self.T[t])
            Nq[i] = self.N[t]
        return Q, Nq


def _edges(F: np.ndarray) -> np.ndarray:
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    return np.unique(np.sort(e, axis=1), axis=0)


def _meeting_points(pa: _Patches, X: np.ndarray, A: np.ndarray, B: np.ndarray, tol: np.ndarray,
                    sharp_deg: float) -> tuple[np.ndarray, np.ndarray]:
    """(points, found): for each X[i], the point nearest it on the line where patches A[i] and B[i] meet - their
    closest faces' planes intersected, ROUNDS times; found where both patches then lie within tol[i] of it and their
    faces turn more than sharp_deg there."""
    x = X.copy()
    ok = np.ones(len(X), bool)
    for _ in range(ROUNDS):
        a, na = pa.closest(x, A)
        b, nb = pa.closest(x, B)
        c = np.einsum("ij,ij->i", na, nb)
        det = 1.0 - c * c
        ok &= det > PARALLEL
        r1 = np.einsum("ij,ij->i", na, a - x)
        r2 = np.einsum("ij,ij->i", nb, b - x)
        d = np.where(ok, det, 1.0)
        l1 = (r1 - c * r2) / d
        l2 = (r2 - c * r1) / d
        x = np.where(ok[:, None], x + l1[:, None] * na + l2[:, None] * nb, x)
    a, na = pa.closest(x, A)
    b, nb = pa.closest(x, B)
    turn = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", na, nb), -1.0, 1.0)))
    found = (ok & (np.linalg.norm(a - x, axis=1) <= tol) & (np.linalg.norm(b - x, axis=1) <= tol)
             & (turn > sharp_deg))
    return x, found


def _split(V: np.ndarray, F: np.ndarray, cross: np.ndarray, X: np.ndarray
           ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int, int]:
    """The skin (V, F) with every edge in `cross` split by a new point X[k]: (points with X and any triangle-centre
    points appended, every point's place before a move - X put back on its own edge -, triangles, parent of each
    triangle in F, triangles split on all three edges, triangles split)."""
    # the point's place on its own edge (where it goes back to if a move must be undone)
    uvec = V[cross[:, 1]] - V[cross[:, 0]]
    s = np.clip(np.einsum("ij,ij->i", X - V[cross[:, 0]], uvec) / np.maximum(np.einsum("ij,ij->i", uvec, uvec),
                                                                             1e-300), 0.05, 0.95)
    on_edge = V[cross[:, 0]] + s[:, None] * uvec
    nV = len(V)
    new_id = {(int(a), int(b)): nV + k for k, (a, b) in enumerate(cross.tolist())}
    V1 = np.vstack([V, X])
    V0 = np.vstack([V, on_edge])                                  # every point's place before any move
    tris: list[list] = []
    par: list[int] = []
    corners: list[np.ndarray] = []
    triples = 0
    ends = np.zeros(len(V), bool)
    ends[cross.ravel()] = True
    cand = np.flatnonzero(ends[F].sum(axis=1) >= 2)
    for fi, (p, q, r) in zip(cand.tolist(), F[cand].tolist()):
        m = [new_id.get((min(p, q), max(p, q))), new_id.get((min(q, r), max(q, r))),
             new_id.get((min(r, p), max(r, p)))]
        k = sum(x is not None for x in m)
        if k == 0:
            continue
        par_n = len(tris)
        c = (p, q, r)
        if k == 1:
            i = [x is not None for x in m].index(True)
            a_, b_, o_ = c[i], c[(i + 1) % 3], c[(i + 2) % 3]
            tris += [[a_, m[i], o_], [m[i], b_, o_]]
        elif k == 2:
            i = [x is None for x in m].index(True)               # the edge not split: c[i] -> c[i+1]
            a_, b_, o_ = c[i], c[(i + 1) % 3], c[(i + 2) % 3]   # o_ is the corner between the two split edges
            m_bo, m_oa = m[(i + 1) % 3], m[(i + 2) % 3]
            tris += [[o_, m_oa, m_bo], [a_, b_, m_bo], [a_, m_bo, m_oa]]
        else:
            triples += 1
            ctr = len(V1) + len(corners)
            m0, m1, m2 = (int(x) for x in m if x is not None)
            corners.append(np.mean(V1[[m0, m1, m2]], axis=0))
            tris += [[p, m0, ctr], [m0, q, ctr], [q, m1, ctr], [m1, r, ctr], [r, m2, ctr], [m2, p, ctr]]
        par += [fi] * (len(tris) - par_n)
    if corners:
        C = np.asarray(corners)
        V1 = np.vstack([V1, C])
        V0 = np.vstack([V0, C])
    split = np.zeros(len(F), bool)
    split[np.unique(par)] = True
    F1 = np.vstack([F[~split], np.asarray(tris, np.int64).reshape(-1, 3)])
    parent = np.concatenate([np.flatnonzero(~split), np.asarray(par, np.int64)])
    return V1, V0, F1, parent, triples, int(split.sum())


#: WALL-tmp15, A FACE THE SKIN SKIPPED: a face of the file narrower than the skin's edges (a collar's step, a groove's
#: side - lab vehicle, 4 Dec: the two collars round the hull, 2-4 mm steps under 1.3 mm-1.7 mm skin edges) gets no skin
#: point; the skin's edges then run straight from the face above to the face below - two patches that are parallel and
#: never meet - so neither the step's outer rim nor its foot (the inside corner) is put back, the step comes out as a
#: ragged strip of steep triangles, and the re-mesh folds there (the 149-163 crossing triangles that threw the traced
#: edges away). Such an edge is split first by a point on the face nearest its middle when that face is a third patch
#: within the edge's reach; the rim and the foot are then found as any other meeting line
SKIPPED_FACE_RULE = "WALL-tmp15"


def recover(V: np.ndarray, F: np.ndarray, T_in: np.ndarray, wet: np.ndarray, *, reach: float,
            pinned: np.ndarray | None = None, sharp_deg: float = SHARP_DEG, seconds: float | None = None,
            snap_share: float = 0.0) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """LAD-cfd-tmp18: (points, triangles, parent of each triangle in F, record) - the projected skin (V, F) with the
    file's sharp edges and junctions put back as rows of edges (see the module notes). `T_in[wet]`: the file's wetted
    triangles (mm); `reach`: how far a point may move (the wrap's rounding); `pinned`: points never moved or split
    next to (a floor's cap). `seconds` (WALL-tmp21): past it the skin is handed back as it came (record
    "stopped_for_time"), or its put-backs end where they are."""
    from meshpipeline.cad.alpha_wrap import watched as WA
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    t0 = time.monotonic()
    # WATCH-1 (the owner, 5 Dec): under the progress watch no clock cuts the tracing - its rounds are bounded by counts
    # (CROSS_ROUNDS); a step the watch finds stuck hands the skin back as it came / ends the put-backs, said
    loop = WA.Loop("tracing the sharp edges", plain="clean-up of the wall") if WA.on() else None
    stop = float("inf") if loop is not None else t0 + (float(seconds) if seconds is not None else float("inf"))
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    Vin, Fin = V, F
    T_in = np.asarray(T_in, np.float64).reshape(-1, 3, 3)
    Tw = T_in[np.asarray(wet, bool)]
    rec: dict = {"rule": RULE, "sharp_deg": sharp_deg, "reach_mm": round(float(reach), 4)}
    parent = np.arange(len(F))
    if not len(Tw) or not len(F):
        rec["why"] = "no wetted faces"
        return V, F, parent, rec
    lab = cad_patches(Tw, sharp_deg)
    rec["patches"] = int(lab.max()) + 1
    spacing = max(float(reach), float(np.ptp(Tw.reshape(-1, 3), axis=0).max()) / 300.0)
    d, j = SurfaceDistance(Tw, spacing).query(V)
    vlab = np.where(d <= reach, lab[j], -1)
    pin = np.zeros(len(V), bool) if pinned is None else np.asarray(pinned, bool)
    vlab[pin] = -1
    E = _edges(F)
    # a lone point on another patch than all its neighbours (a stray nearest face) takes theirs
    for _ in range(2):
        u, v = np.concatenate([E[:, 0], E[:, 1]]), np.concatenate([E[:, 1], E[:, 0]])
        same = np.bincount(u, weights=(vlab[u] == vlab[v]) & (vlab[u] >= 0), minlength=len(V))
        lone = np.flatnonzero((same == 0) & (vlab >= 0))
        if not len(lone):
            break
        m = np.isin(u, lone) & (vlab[v] >= 0)
        uu, ll = u[m], vlab[v[m]]
        if not len(uu):
            break
        kk, cnt = np.unique(np.column_stack([uu, ll]), axis=0, return_counts=True)
        best = np.lexsort((-cnt, kk[:, 0]))
        kk = kk[best]
        first = np.r_[True, kk[1:, 0] != kk[:-1, 0]]
        vlab[kk[first, 0]] = kk[first, 1]
    cross = E[(vlab[E[:, 0]] >= 0) & (vlab[E[:, 1]] >= 0) & (vlab[E[:, 0]] != vlab[E[:, 1]])]
    rec["crossing_edges"] = int(len(cross))
    if not len(cross):
        rec["seconds"] = round(time.monotonic() - t0, 1)
        return V, F, parent, rec
    pa = _Patches(Tw, lab, spacing)
    parent0 = np.arange(len(F))

    def meet(cross: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        elen = np.linalg.norm(V[cross[:, 1]] - V[cross[:, 0]], axis=1)
        mid = 0.5 * (V[cross[:, 0]] + V[cross[:, 1]])
        X, found = _meeting_points(pa, mid, vlab[cross[:, 0]], vlab[cross[:, 1]], CONVERGED_SHARE * elen, sharp_deg)
        found &= np.linalg.norm(X - mid, axis=1) <= np.maximum(REACH_EDGES * elen, float(reach))
        return X, found, mid, elen
    X, found, mid, elen = meet(cross)
    # WALL-tmp15: an edge whose two patches never meet, with a third patch (a face the skin skipped) nearest its
    # middle, is split there first; the rim and the foot of that face are then found as any other meeting line
    miss = np.flatnonzero(~found)
    if len(miss):
        from meshpipeline.cad.inside_space import _closest_on_triangles
        dm, jm = SurfaceDistance(Tw, spacing).query(mid[miss])
        C3 = lab[jm]
        A3, B3 = vlab[cross[miss, 0]], vlab[cross[miss, 1]]
        sel = (C3 != A3) & (C3 != B3) & (dm <= np.minimum(float(reach), elen[miss]))
        if sel.any():
            Q = _closest_on_triangles(mid[miss][sel], Tw[jm[sel]])
            _V1, _V0, F2, par2, _tr, n2 = _split(V, F, cross[miss][sel], Q)
            # the new points stay ON their edges (V0) until the rows are put back below; they read the skipped face
            V, F = _V0, F2
            parent0 = parent0[par2]
            vlab = np.concatenate([vlab, C3[sel], np.full(len(V) - len(vlab) - int(sel.sum()), -1)])
            pin = np.concatenate([pin, np.zeros(len(V) - len(pin), bool)])
            rec["skipped_faces"] = {"rule": SKIPPED_FACE_RULE, "edges_split": int(sel.sum()), "triangles_split": n2}
            E = _edges(F)
            cross = E[(vlab[E[:, 0]] >= 0) & (vlab[E[:, 1]] >= 0) & (vlab[E[:, 0]] != vlab[E[:, 1]])]
            rec["crossing_edges"] = int(len(cross))
            X, found, mid, elen = meet(cross)
    if loop is not None and loop.tick():
        # WATCH-1: the meeting lines took past the watch's window - the skin as it came, said
        rec.update(edge_points=0, watch=loop.facts(then="so the wall was made without the traced sharp edges"),
                   seconds=round(time.monotonic() - t0, 1))
        return Vin, Fin, np.arange(len(Fin)), rec
    if time.monotonic() > stop:
        # WALL-tmp21: out of its time - the skin as it came, said
        rec.update(edge_points=0, stopped_for_time=True, seconds=round(time.monotonic() - t0, 1))
        return Vin, Fin, np.arange(len(Fin)), rec
    rec["edge_points"] = int(found.sum())
    cross, X = cross[found], X[found]
    if not len(cross):
        rec["seconds"] = round(time.monotonic() - t0, 1)
        return V, F, parent0, rec
    Vorig = V
    snapped = np.zeros(0, np.int64)
    if snap_share > 0:
        # WALL-tmp36: an end lying near its edge's meeting point is moved onto the line instead of the edge being split
        # there (a split that near a point leaves a sliver); its other edges across the line are then not split
        e0, e1 = cross[:, 0], cross[:, 1]
        el = np.linalg.norm(V[e1] - V[e0], axis=1)
        da, db = np.linalg.norm(V[e0] - X, axis=1), np.linalg.norm(V[e1] - X, axis=1)
        who = np.where(da <= db, e0, e1)
        dist = np.minimum(da, db)
        cand = np.flatnonzero((dist <= float(snap_share) * el) & ~pin[who])
        if len(cand):
            o = cand[np.lexsort((dist[cand], who[cand]))]
            first = np.r_[True, who[o][1:] != who[o][:-1]]
            snapped, to = who[o][first], X[o][first]
            V = V.copy()
            V[snapped] = to
            keep = ~(np.isin(e0, snapped) | np.isin(e1, snapped))
            cross, X = cross[keep], X[keep]
        rec["snapped"] = int(len(snapped))
    nV = len(V)
    V1, V0, F1, parent_s, triples, split_n = _split(V, F, cross, X)
    if len(snapped):
        V0[snapped] = Vorig[snapped]          # (a snapped point's place before any move: where it was)
    parent = parent0[parent_s]
    rec.update(split_triangles=split_n, corner_points=triples)
    # the points next to the new rows onto their own patch: the rounded edge laid back onto its two faces
    near = np.zeros(len(V1), bool)
    touch = np.isin(F1, np.arange(nV, len(V1))).any(axis=1)
    near[F1[touch].ravel()] = True
    near[nV:] = False
    near[snapped] = False
    idx = np.flatnonzero(near[:nV] & (vlab >= 0) & ~pin)
    if len(idx):
        Q, _n = pa.closest(V1[idx], vlab[idx])
        ok = np.linalg.norm(Q - V1[idx], axis=1) <= float(reach)
        if snap_share > 0:
            # WALL-tmp36: a point whose nearest place on its face is that face's rim (past the line: a thin edge's
            # rounded cap) stays - laid there it would sit on the line with its neighbours and flatten them
            off = V1[idx] - Q
            dn = np.linalg.norm(off, axis=1)
            rim = (dn > 1e-9) & (np.abs(np.einsum("ij,ij->i", off, _n)) < RIM_COS * dn)
            ok &= ~rim
            rec["rim_kept"] = int(rim.sum())
        V1[idx[ok]] = Q[ok]
        rec["laid_back"] = int(ok.sum())
    moved = np.linalg.norm(V1 - V0, axis=1) > 0
    # undo what folds: a triangle turned more than FLIP_DEG from its parent before any move
    n0 = np.cross(Vorig[F[:, 1]] - Vorig[F[:, 0]], Vorig[F[:, 2]] - Vorig[F[:, 0]])[parent_s]
    put = 0
    for _ in range(20):
        n1 = np.cross(V1[F1[:, 1]] - V1[F1[:, 0]], V1[F1[:, 2]] - V1[F1[:, 0]])
        cosv = np.einsum("ij,ij->i", n0, n1) / np.maximum(np.linalg.norm(n0, axis=1) * np.linalg.norm(n1, axis=1),
                                                         1e-300)
        bad = cosv < np.cos(np.radians(FLIP_DEG))
        back = np.unique(F1[bad].ravel())
        back = back[moved[back]]
        if not len(back):
            break
        V1[back] = V0[back]
        moved[back] = False
        put += int(len(back))
    crossing_rounds: list[int] = []
    for _ in range(CROSS_ROUNDS):
        if loop is not None and loop.tick():
            # WATCH-1: a round took past the watch's window - the put-backs end where they are, said
            rec["watch"] = loop.facts(then="so the traced edges were kept as far as they had been checked")
            break
        if crossing_rounds and time.monotonic() > stop:
            rec["crossing_rounds_cut_for_time"] = True
            break
        cr = wall_crossings(V1, F1)
        crossing_rounds.append(int(len(cr)))
        if not len(cr):
            break
        back = np.unique(F1[cr].ravel())
        back = back[moved[back]]
        if not len(back):
            break
        V1[back] = V0[back]
        moved[back] = False
        put += int(len(back))
    rec.update(put_back=put, crossing_rounds=crossing_rounds, on_edges=int(moved[nV:].sum()),
               triangles=int(len(F1)), seconds=round(time.monotonic() - t0, 1))
    return V1, F1, parent, rec


#: WALL-tmp22: INSIDE CORNERS ON THE MADE WALL. The wrap fills an inside corner (a fin's root on a hull, a step's foot)
#: with a round of about its own size, and the re-meshed wall's triangles there run straight across from one face to the
#: other: the corner comes out chamfered (lab vehicle, fin root: about 2 mm at three stations, 1.69 mm wrap). After the
#: re-mesh, every wall edge whose two ends lie on two patches of the file that meet at an inside corner has its end
#: nearer the line where they meet moved onto it (the meeting point found as LAD-cfd-tmp18 finds it), when that end is
#: within CORNER_MOVE_SHARE of the edge of it; each point once, the nearest line taking it. Moves that fold or flatten a
#: triangle or make the wall cross itself are undone. Inside corners only (each face lies on the other's flow side);
#: outside edges are the traced rows' work
CORNER_RULE = "WALL-tmp22"
CORNER_MOVE_SHARE = 0.75


def _point_normals(V: np.ndarray, F: np.ndarray) -> np.ndarray:
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    vn = np.zeros_like(V)
    for k in range(3):
        np.add.at(vn, F[:, k], n)
    return vn / np.maximum(np.linalg.norm(vn, axis=1), 1e-300)[:, None]


def snap_corners(W: np.ndarray, WF: np.ndarray, T_in: np.ndarray, wet: np.ndarray, *, reach: float,
                 pinned: np.ndarray | None = None, sharp_deg: float = SHARP_DEG, seconds: float = 120.0
                 ) -> tuple[np.ndarray, dict]:
    """WALL-tmp22: (points, record) - the made wall (W, WF; outward) with a point of every edge across an inside corner
    of the file moved onto the corner's line (see CORNER_RULE's notes). Triangles never change; `reach`: how far a
    wall point may lie from the file and still be read on a patch; `pinned`: points never moved."""
    from meshpipeline.cad.alpha_wrap import watched as WA
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    t0 = time.monotonic()
    # WATCH-1 (the owner, 5 Dec): under the progress watch no clock cuts the corner rounds (bounded by CROSS_ROUNDS);
    # a round the watch finds stuck ends them (every move undone, as when they cannot finish), said
    loop = WA.Loop("setting the inside corners", plain="clean-up of the wall") if WA.on() else None
    if loop is not None:
        seconds = float("inf")
    W = np.asarray(W, np.float64)
    F = np.asarray(WF, np.int64)
    T_in = np.asarray(T_in, np.float64).reshape(-1, 3, 3)
    Tw = T_in[np.asarray(wet, bool)]
    rec: dict = {"rule": CORNER_RULE, "moved": 0}
    if not len(Tw) or not len(F):
        return W, rec
    lab = cad_patches(Tw, sharp_deg)
    spacing = max(float(reach), float(np.ptp(Tw.reshape(-1, 3), axis=0).max()) / 300.0)
    d, j = SurfaceDistance(Tw, spacing).query(W)
    vlab = np.where(d <= reach, lab[j], -1)
    if pinned is not None:
        vlab[np.asarray(pinned, bool)] = -1
    E = _edges(F)
    cross = E[(vlab[E[:, 0]] >= 0) & (vlab[E[:, 1]] >= 0) & (vlab[E[:, 0]] != vlab[E[:, 1]])]
    rec["corner_edges"] = int(len(cross))
    if not len(cross):
        return W, rec
    pa = _Patches(Tw, lab, spacing)
    e0, e1 = cross[:, 0], cross[:, 1]
    elen = np.linalg.norm(W[e1] - W[e0], axis=1)
    mid = 0.5 * (W[e0] + W[e1])
    A, B = vlab[e0], vlab[e1]
    X, found = _meeting_points(pa, mid, A, B, CONVERGED_SHARE * elen, sharp_deg)
    # inside corners only: each end's place on its own face lies on the other face's flow side (the wall's own outward
    # normals - the file may be wound either way)
    nw = _point_normals(W, F)
    qa = pa.closest(W[e0], A)[0]
    qb = pa.closest(W[e1], B)[0]
    inside = (np.einsum("ij,ij->i", nw[e1], qa - X) > 0) & (np.einsum("ij,ij->i", nw[e0], qb - X) > 0)
    rec["inside_corner_edges"] = int((found & inside).sum())
    da = np.linalg.norm(W[e0] - X, axis=1)
    db = np.linalg.norm(W[e1] - X, axis=1)
    who = np.where(da <= db, e0, e1)
    dist = np.minimum(da, db)
    ok = found & inside & (dist <= CORNER_MOVE_SHARE * elen) & (dist > 0)
    if not ok.any():
        rec["seconds"] = round(time.monotonic() - t0, 1)
        return W, rec
    o = np.lexsort((dist[ok], who[ok]))
    w_s, x_s = who[ok][o], X[ok][o]
    first = np.r_[True, w_s[1:] != w_s[:-1]]
    pts, to = w_s[first], x_s[first]
    W1 = W.copy()
    W1[pts] = to
    moved = np.zeros(len(W), bool)
    moved[pts] = True
    n0 = np.cross(W[F[:, 1]] - W[F[:, 0]], W[F[:, 2]] - W[F[:, 0]])
    a0 = np.linalg.norm(n0, axis=1)
    for _ in range(20):
        n1 = np.cross(W1[F[:, 1]] - W1[F[:, 0]], W1[F[:, 2]] - W1[F[:, 0]])
        a1 = np.linalg.norm(n1, axis=1)
        cosv = np.einsum("ij,ij->i", n0, n1) / np.maximum(a0 * a1, 1e-300)
        bad = (cosv < np.cos(np.radians(FLIP_DEG))) | (a1 < 0.05 * a0)
        back = np.unique(F[bad].ravel())
        back = back[moved[back]]
        if not len(back):
            break
        W1[back] = W[back]
        moved[back] = False
    before = set(np.asarray(wall_crossings(W, F), np.int64).tolist())
    rounds: list[int] = []
    for _ in range(CROSS_ROUNDS):
        cr = np.asarray(wall_crossings(W1, F), np.int64)
        new = cr[~np.isin(cr, list(before))] if before else cr
        rounds.append(int(len(new)))
        if not len(new):
            break
        if loop is not None and loop.tick():
            rec["watch"] = loop.facts(then="so the inside corners were left as the re-meshing made them")
            break
        if time.monotonic() - t0 > float(seconds):
            rec["stopped_for_time"] = True            # (the caller's safety stop: said as a trip)
            break
        back = np.unique(F[new].ravel())
        back = back[moved[back]]
        if not len(back):
            break
        W1[back] = W[back]
        moved[back] = False
    if rounds and rounds[-1]:
        # crossings of its making left (its time ran out): every move undone
        W1, moved = W.copy(), np.zeros(len(W), bool)
        rec["undone"] = True
    rec.update(moved=int(moved.sum()), crossing_rounds=rounds, seconds=round(time.monotonic() - t0, 1))
    return W1, rec


#: WALL-tmp36, EVERY SHARP LINE OF THE FILE ONE CHAIN OF WALL EDGES ON THE MADE WALL. The re-mesher keeps the rows
#: traced before it only as ridges it may move, split and swap, and the inside corners were then set by moving each
#: crossing edge's nearer end onto the line (WALL-tmp22): ends from both sides landed on it in turn - a sawtooth of
#: thin spiky triangles dipping under the faces (the vehicle, 5 Dec: part-to-part junctions carried a chain on 17.6% of
#: their length, 1,110 points under the surface, 2.4 mm deep). Now the tracing itself (recover) runs again on the made
#: wall, after the re-mesh: every wall edge whose ends lie on two patches that meet at a sharp line (a sharp edge, an
#: inside corner, two parts' faces cut against each other) gets its point ON the line - the edge split there, or, when
#: the line passes within LAY_SNAP_SHARE of the edge of one of its ends, that end moved onto it instead (a split that
#: near a point is a sliver) - so the line is one connected chain of wall edges; the points beside it go onto their own
#: face; moves that fold, flatten or cross are undone. Counts only. LAY_AFTER_REMESH = [False] restores WALL-tmp22.
LAY_RULE = "WALL-tmp36"
LAY_SNAP_SHARE = 0.3
LAY_AFTER_REMESH = [True]
#: ...a point whose way to its nearest place on its face turns more than about 25 degrees from that face's normal is
#: past the face's rim and stays where it is
RIM_COS = 0.9


__all__ = ["CORNER_RULE", "LAY_AFTER_REMESH", "LAY_RULE", "LAY_SNAP_SHARE", "REACH_ALPHAS", "RULE", "SHARP_DEG",
           "cad_patches", "recover", "snap_corners"]
