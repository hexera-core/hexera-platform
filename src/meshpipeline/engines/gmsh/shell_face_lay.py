"""CLEAN-1: flat face layouts for the shell route's region tools - rows from a face's edges, a square lattice in
its middle, only the band between paved.

`lay` takes the closed lines of a flat area (its outline, then its holes and inner lines) in 2D and returns points,
quads and triangles; the points of the lines themselves stay, in the order given. Nothing here knows about a part,
a face of the CAD or a mesh: `shell_clean_tools` cuts an area out of a shell mesh, lays it flat, calls `lay` and puts
the result back.

  offset_row     one row of quads along a closed front, where there is room
  pave2d         the region between closed lines filled by gmsh's quad mesher (the edge points kept)
  pair_trias     two triangles a few cells apart joined into quads by turning the quads between them
  even_core      the new points evened out (the edge points stay)
  lattice_core   a lattice of square cells in the middle, turned the way most of the face's edges run
  lay            the whole layout
"""
from __future__ import annotations

import itertools
import math

import numpy as np

h = 1.0                 # the cell size of the layout in hand: set by lay()
ROW_CORNER = 50.0
CORE_ALGO = 8
PAIR_REACH, PAIR_SHAPE = 8, 30.0
LAT_GAP = 0.75
CORED = [0, 0]


def _area2(U):
    return 0.5 * float(np.sum(U[:, 0] * np.roll(U[:, 1], -1) - np.roll(U[:, 0], -1) * U[:, 1]))


def _simple2(U):
    """True when the closed line through U does not cross itself"""
    m = len(U)
    A_, B_ = U, np.roll(U, -1, axis=0)

    def orient(p, q, r):
        return (q[..., 0] - p[..., 0]) * (r[..., 1] - p[..., 1]) - (q[..., 1] - p[..., 1]) * (r[..., 0] - p[..., 0])

    P1, P2, P3, P4 = A_[:, None, :], B_[:, None, :], A_[None, :, :], B_[None, :, :]
    hit = (orient(P3, P4, P1) * orient(P3, P4, P2) < 0) & (orient(P1, P2, P3) * orient(P1, P2, P4) < 0)
    i, j = np.indices((m, m))
    hit[(np.abs(i - j) <= 1) | (np.abs(i - j) == m - 1)] = False
    return not bool(hit.any())


def offset_row(U, others=None, held=None):
    """one row of quads laid on the left of the closed front U (2D), where there is room: (the new points, the new
    front as [("o", i) | ("n", j)], quads as 4 x ("o", i) | ("n", j), the row's height), or None when no stretch of
    the front takes a row. A corner that turns left takes one corner quad (the row loses two points), one that turns
    right takes three (it gains two). Where a point is held back (no room, `held`) the front stays, and the row ends
    on a plain point either side of it."""
    m = len(U)
    prev, nxt = np.roll(U, 1, axis=0), np.roll(U, -1, axis=0)
    a, b = U - prev, nxt - U
    la, lb = np.linalg.norm(a, axis=1), np.linalg.norm(b, axis=1)
    if float(min(la.min(), lb.min())) <= 0:
        return None
    din, dout = a / la[:, None], b / lb[:, None]
    turn = np.degrees(np.arctan2(din[:, 0] * dout[:, 1] - din[:, 1] * dout[:, 0], (din * dout).sum(axis=1)))
    d = 0.5 * (la + lb)
    for _ in range(4):
        d = (np.roll(d, 1) + d + np.roll(d, -1)) / 3.0
    nin, nout = np.c_[-din[:, 1], din[:, 0]], np.c_[-dout[:, 1], dout[:, 0]]
    den = np.maximum(1.0 + (nin * nout).sum(axis=1), 0.3)
    mit = U + d[:, None] * (nin + nout) / den[:, None]
    conv, refl = turn > ROW_CORNER, turn < -ROW_CORNER
    act = np.ones(m, bool) if held is None else ~np.asarray(held, bool)
    act &= ~(conv & (np.roll(conv, 1) | np.roll(conv, -1) | np.roll(conv, 2) | np.roll(conv, -2)))
    gap = np.linalg.norm(mit[:, None, :] - U[None, :, :], axis=2)        # the far side of this front too near
    i_, j_ = np.indices((m, m))
    near = np.minimum(np.abs(i_ - j_), m - np.abs(i_ - j_)) <= 3
    gap[near] = np.inf
    act &= gap.min(axis=1) > 1.3 * d
    if others is not None and len(others):
        act &= np.linalg.norm(mit[:, None, :] - others[None, :, :], axis=2).min(axis=1) > 1.6 * d
    for _ in range(m):                             # a corner needs both neighbours; a row ends on a plain point
        corner = conv | refl
        drop = act & corner & ~(np.roll(act, 1) & np.roll(act, -1))
        runs_end = act & ~(np.roll(act, 1) & np.roll(act, -1))
        lone = act & ~np.roll(act, 1) & ~np.roll(act, -1)
        drop |= lone | (runs_end & corner)
        if not bool(drop.any()):
            break
        act &= ~drop
    if not bool(act.all()):                        # a stretch under four points long is not worth a row
        idx = np.flatnonzero(~act)
        for k in range(len(idx)):
            lo, hi = idx[k], idx[(k + 1) % len(idx)]
            n_run = (hi - lo - 1) % m
            if 0 < n_run < 4:
                for q in range(1, n_run + 1):
                    act[(lo + q) % m] = False
    if not bool(act.any()):
        return None
    V, off = [], []
    for i in range(m):
        if not act[i] or conv[i]:
            off.append([])
        elif refl[i]:
            V.extend([U[i] + d[i] * nin[i], mit[i], U[i] + d[i] * nout[i]])
            off.append([len(V) - 3, len(V) - 2, len(V) - 1])
        else:
            V.append(mit[i])
            off.append([len(V) - 1])
    quads = []
    for i in range(m):
        if act[i] and conv[i]:
            V.append(mit[i])
            k = len(V) - 1
            off[i - 1][-1] = k
            off[(i + 1) % m][0] = k
            quads.append([("o", (i - 1) % m), ("o", i), ("o", (i + 1) % m), ("n", k)])
    for i in range(m):
        j = (i + 1) % m
        if act[i] and refl[i]:
            quads.append([("o", i), ("n", off[i][2]), ("n", off[i][1]), ("n", off[i][0])])
        if not (act[i] and act[j]) or conv[i] or conv[j]:
            continue
        quads.append([("o", i), ("o", j), ("n", off[j][0]), ("n", off[i][-1])])
    front = []

    def put(x):
        if not front or front[-1] != x:
            front.append(x)

    for i in range(m):
        if not act[i]:
            put(("o", i))
            continue
        if not act[i - 1]:
            put(("o", i))                          # the row starts here: the old point stays, its new one follows
        for k in off[i]:
            put(("n", k))
        if not act[(i + 1) % m]:
            put(("o", i))                          # ... and ends here
    if len(front) > 1 and front[0] == front[-1]:
        front.pop()
    if len(set(front)) != len(front) or not quads:
        return None
    return np.asarray(V, float).reshape(-1, 2), front, quads, float(np.median(d[act]))


def pave2d(loops2, algo=None):
    """the flat region between closed lines (the first the outside), its edge points kept as they are, filled by
    the quad mesher: (new points, quads, triangles); an index below the number of edge points is an edge point"""
    import gmsh

    main = gmsh.model.getCurrent()
    algo_was = gmsh.option.getNumber("Mesh.Algorithm")
    gmsh.model.add("shell_face_lay_core")
    try:
        ptags, lines, cl = [], [], []
        for U in loops2:
            pt = [gmsh.model.geo.addPoint(float(x), float(y), 0.0) for x, y in U]
            ln = [gmsh.model.geo.addLine(pt[i], pt[(i + 1) % len(pt)]) for i in range(len(pt))]
            cl.append(gmsh.model.geo.addCurveLoop(ln))
            ptags.extend(pt)
            lines.extend(ln)
        sf = gmsh.model.geo.addPlaneSurface(cl)
        gmsh.model.geo.synchronize()
        for ln_ in lines:
            gmsh.model.mesh.setTransfiniteCurve(ln_, 2)
        gmsh.model.mesh.setRecombine(2, sf)
        gmsh.option.setNumber("Mesh.Algorithm", CORE_ALGO if algo is None else algo)
        try:
            gmsh.model.mesh.generate(2)
        finally:
            gmsh.option.setNumber("Mesh.Algorithm", algo_was)
        tg, co, _ = gmsh.model.mesh.getNodes()
        co = np.asarray(co, float).reshape(-1, 3)[:, :2]
        pos = {int(v): i for i, v in enumerate(tg)}
        bmap = {int(gmsh.model.mesh.getNodes(0, p)[0][0]): i for i, p in enumerate(ptags)}
        nB, newmap, newpts = len(ptags), {}, []

        def idx(v):
            v = int(v)
            if v in bmap:
                return bmap[v]
            if v not in newmap:
                newmap[v] = nB + len(newpts)
                newpts.append(co[pos[v]])
            return newmap[v]

        qs, ts = [], []
        for et, _e, nodes in zip(*gmsh.model.mesh.getElements(2, sf)):
            k = {2: 3, 3: 4}.get(int(et))
            if k:
                for r in np.asarray(nodes, dtype=np.int64).reshape(-1, k):
                    (qs if k == 4 else ts).append([idx(v) for v in r])
        return np.asarray(newpts, float).reshape(-1, 2), qs, ts
    finally:
        gmsh.model.remove()
        gmsh.model.setCurrent(main)


def _shape2(P, q):
    """how well shaped a quad is, flat: the smaller of its least corner and 180 less its greatest (degrees);
    below zero when it folds"""
    worst = 180.0
    for i in range(4):
        a, b, c = P[q[i - 1]], P[q[i]], P[q[(i + 1) % 4]]
        u, v = a - b, c - b
        ang = math.degrees(math.atan2(float(u[0] * v[1] - u[1] * v[0]), float(u @ v)))
        ang = -ang if ang < 0 else 360.0 - ang                 # inner corner of a counter-clockwise quad
        if ang >= 180.0:
            return -1.0
        worst = min(worst, ang, 180.0 - ang)
    return worst


def _join(P, t1, t2):
    """two triangles that share an edge, as one quad (counter-clockwise), or None"""
    sh = [v for v in t1 if v in t2]
    if len(sh) != 2:
        return None
    w1 = next(v for v in t1 if v not in sh)
    w2 = next(v for v in t2 if v not in sh)
    q = [w1, sh[0], w2, sh[1]]
    if _area2(np.asarray([P[v] for v in q])) < 0:
        q = q[::-1]
    return q


def pair_trias(P, quads, trias, reach=PAIR_REACH, least=PAIR_SHAPE):
    """(quads, triangles) with as many triangle pairs as possible turned into quads"""
    els = [list(q) for q in quads] + [list(t_) for t_ in trias]
    for e in els:                                  # all counter-clockwise
        if _area2(np.asarray([P[v] for v in e])) < 0:
            e.reverse()
    alive = [True] * len(els)
    failed = set()
    while True:
        tri = [i for i, e in enumerate(els) if alive[i] and len(e) == 3]
        if len(tri) < 2:
            break
        emap = {}
        for i, e in enumerate(els):
            if alive[i]:
                for j in range(len(e)):
                    emap.setdefault(frozenset((e[j], e[(j + 1) % len(e)])), []).append(i)
        best = None
        for t0 in tri:
            par, layer, found = {t0: None}, [t0], None
            for _depth in range(reach + 1):
                nxt = []
                for i in layer:
                    e = els[i]
                    for j in range(len(e)):
                        for o in emap[frozenset((e[j], e[(j + 1) % len(e)]))]:
                            if o in par:
                                continue
                            par[o] = i
                            if len(els[o]) == 3:
                                if (min(t0, o), max(t0, o)) not in failed:
                                    found = o
                                    break
                                continue
                            nxt.append(o)
                        if found is not None:
                            break
                    if found is not None:
                        break
                if found is not None or not nxt:
                    break
                layer = nxt
            if found is None:
                continue
            path = [found]
            while par[path[-1]] is not None:
                path.append(par[path[-1]])
            if best is None or len(path) < len(best):
                best = path
                if len(path) == 2:
                    break
        if best is None:
            break
        path = best[::-1]
        key = (min(path[0], path[-1]), max(path[0], path[-1]))
        mids = path[1:-1]
        opts = []
        for k_, qi in enumerate(mids):
            q = els[qi]
            a_ = set(els[path[k_]]) & set(q)
            b_ = set(els[path[k_ + 2]]) & set(q)
            cuts = []
            for d0 in (0, 1):                      # the two diagonals
                ta = [q[d0], q[d0 + 1], q[(d0 + 2) % 4]]
                tb = [q[(d0 + 2) % 4], q[(d0 + 3) % 4], q[d0]]
                for x, y in ((ta, tb), (tb, ta)):
                    if a_ <= set(x) and b_ <= set(y) and not (b_ <= set(x)) and not (a_ <= set(y)):
                        cuts.append((x, y))
            opts.append(cuts)
        pick = None
        if all(opts) or not mids:
            for combo in (itertools.product(*opts) if mids else [()]):
                cur, made, ok = els[path[0]], [], True
                for x, y in combo:
                    q = _join(P, cur, x)
                    if q is None:
                        ok = False
                        break
                    made.append(q)
                    cur = y
                q = _join(P, cur, els[path[-1]]) if ok else None
                if q is None:
                    continue
                made.append(q)
                score = min(_shape2(P, q_) for q_ in made)
                if score >= least and (pick is None or score > pick[0]):
                    pick = (score, made)
        if pick is None:
            failed.add(key)
            continue
        for i in path:
            alive[i] = False
        for q in pick[1]:
            els.append(q)
            alive.append(True)
    return ([e for i, e in enumerate(els) if alive[i] and len(e) == 4],
            [e for i, e in enumerate(els) if alive[i] and len(e) == 3])


def even_core(P, nfix, quads, trias, passes=12):
    """the middle's own points (index >= nfix) moved to the mean of their neighbours, kept only if no quad gets
    worse than the worst there was"""
    if len(P) <= nfix:
        return P
    nb = {}
    for e in list(quads) + list(trias):
        for j in range(len(e)):
            a, b = e[j], e[(j + 1) % len(e)]
            nb.setdefault(a, set()).add(b)
            nb.setdefault(b, set()).add(a)
    before = min((_shape2(P, q) for q in quads), default=0.0)
    Pn = P.copy()
    for _ in range(passes):
        for i in range(nfix, len(Pn)):
            if i in nb:
                Pn[i] = 0.5 * Pn[i] + 0.5 * np.mean([Pn[j] for j in nb[i]], axis=0)
    after = min((_shape2(Pn, q) for q in quads), default=0.0)
    return Pn if after >= min(before, 30.0) else P


def _lat_tidy(C, least=6):
    """the kept cells with no piece under `least` cells and no cell hanging by a corner or by one side"""
    from scipy import ndimage
    C = C.copy()
    while True:
        lab, n = ndimage.label(C)
        if n == 0:
            return C
        sizes = np.atleast_1d(ndimage.sum(C, lab, range(1, n + 1)))
        small = np.isin(lab, [k + 1 for k in range(n) if sizes[k] < least])
        Cp = np.pad(C, 1).astype(int)
        nb = Cp[:-2, 1:-1] + Cp[2:, 1:-1] + Cp[1:-1, :-2] + Cp[1:-1, 2:]
        dang = C & (nb <= 1)
        d1 = C[:-1, :-1] & C[1:, 1:] & ~C[1:, :-1] & ~C[:-1, 1:]
        d2 = C[1:, :-1] & C[:-1, 1:] & ~C[:-1, :-1] & ~C[1:, 1:]
        if not small.any() and not dang.any() and not d1.any() and not d2.any():
            return C
        C &= ~small
        C &= ~dang
        C[1:, 1:][d1] = False
        C[1:, :-1][d2] = False


def _lat_loops(C):
    """the kept cells' own edge as closed loops of lattice points, the cells on the left; None where it pinches"""
    nx, ny = C.shape
    nxt = {}
    for i, j in zip(*np.nonzero(C)):
        i, j = int(i), int(j)
        for di, dj, a, b in ((0, -1, (i, j), (i + 1, j)), (1, 0, (i + 1, j), (i + 1, j + 1)),
                             (0, 1, (i + 1, j + 1), (i, j + 1)), (-1, 0, (i, j + 1), (i, j))):
            ii, jj = i + di, j + dj
            if not (0 <= ii < nx and 0 <= jj < ny and C[ii, jj]):
                if a in nxt:
                    return None
                nxt[a] = b
    loops = []
    while nxt:
        a0 = next(iter(nxt))
        lp, a = [a0], nxt.pop(a0)
        while a != a0:
            lp.append(a)
            if a not in nxt:
                return None
            a = nxt.pop(a)
        loops.append(lp)
    return loops


def _shoelace(U):
    U = np.asarray(U, float)
    V = np.roll(U, -1, axis=0)
    return 0.5 * float(np.sum(U[:, 0] * V[:, 1] - V[:, 0] * U[:, 1]))


def lattice_core(loops2, P0, seg0):
    """the middle of a face that has rows round it: a lattice of square cells where there is room, turned the way
    most of the face's own edges run; only the band between the lattice and the rows is left to the quad mesher.
    loops2: the middle's edge (first the outside); P0, seg0: the face's own outline points and segments.
    -> (new points, quads, triangles) numbered as pave2d numbers them, or None when no lattice is worth laying"""
    from matplotlib.path import Path as MPath
    from scipy import ndimage
    from scipy.spatial import cKDTree
    d0 = P0[seg0[:, 1]] - P0[seg0[:, 0]]
    w0, ang = np.linalg.norm(d0, axis=1), np.arctan2(d0[:, 1], d0[:, 0])
    th = math.atan2(float(np.sum(w0 * np.sin(4 * ang))), float(np.sum(w0 * np.cos(4 * ang)))) / 4.0
    R = np.array([[math.cos(th), -math.sin(th)], [math.sin(th), math.cos(th)]])
    L2 = [np.asarray(U, float) @ R / h for U in loops2]
    room = _shoelace(L2[0]) - sum(abs(_shoelace(U)) for U in L2[1:])
    if room < 30.0:
        return None
    dense = []
    for U in L2:
        for a, b in zip(U, np.roll(U, -1, axis=0)):
            k = max(1, int(math.ceil(float(np.linalg.norm(b - a)) / 0.2)))
            dense.append(a + (b - a) * (np.arange(k) / k)[:, None])
    tree = cKDTree(np.vstack(dense))
    paths = [MPath(U) for U in L2]
    lo, hi = np.floor(L2[0].min(axis=0)) - 1.0, np.ceil(L2[0].max(axis=0)) + 1.0
    best = None
    for ox in (0.0, 0.25, 0.5, 0.75):
        for oy in (0.0, 0.25, 0.5, 0.75):
            xs, ys = np.arange(lo[0] + ox, hi[0] + 1.0), np.arange(lo[1] + oy, hi[1] + 1.0)
            I, J = np.meshgrid(xs, ys, indexing="ij")
            pts = np.c_[I.ravel(), J.ravel()]
            ok = paths[0].contains_points(pts)
            for p_ in paths[1:]:
                ok &= ~p_.contains_points(pts)
            idx = np.nonzero(ok)[0]
            if len(idx):
                ok[idx[tree.query(pts[idx])[0] < LAT_GAP]] = False
            ok = ok.reshape(len(xs), len(ys))
            C = _lat_tidy(ok[:-1, :-1] & ok[1:, :-1] & ok[1:, 1:] & ok[:-1, 1:])
            if best is None or int(C.sum()) > best[0]:
                best = (int(C.sum()), C, xs, ys)
    n, C, xs, ys = best
    if n < 12 or n < 0.2 * room:
        return None

    def inside_of(lp):
        poly = MPath(np.array([[xs[i], ys[j]] for i, j in lp]))
        return [k for k in range(1, len(L2)) if poly.contains_point(L2[k][0])]

    for _round in range(8):                    # a gap in the lattice with an odd number of edge points in it cannot be
        loops = _lat_loops(C)                  # all quads: a corridor one cell wide joins it to the next gap
        if loops is None:
            return None
        odd = [lp for lp in loops if _shoelace([(xs[i], ys[j]) for i, j in lp]) < 0
               and (len(lp) + sum(len(L2[k]) for k in inside_of(lp))) % 2]
        if not odd:
            break
        bg, _nb = ndimage.label(np.pad(~C, 1))
        bg = bg[1:-1, 1:-1]
        (i0, j0), (i1, j1) = odd[0][0], odd[0][1]
        di, dj = i1 - i0, j1 - j0              # the cell on the right of the loop's first edge is in the gap
        gi, gj = ((i0, j0 - 1) if di > 0 else (i0, j0) if dj > 0 else (i0 - 1, j0) if di < 0 else (i0 - 1, j0 - 1))
        if not (0 <= gi < C.shape[0] and 0 <= gj < C.shape[1]) or C[gi, gj]:
            break
        me = bg[gi, gj]
        seen, front, goal = {}, [], None
        for i, j in zip(*np.nonzero(C)):
            i, j = int(i), int(j)
            if any(0 <= i + a < C.shape[0] and 0 <= j + b < C.shape[1] and bg[i + a, j + b] == me
                   for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1))):
                seen[(i, j)] = None
                front.append((i, j))
        while front and goal is None:
            nxt_ = []
            for i, j in front:
                for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    q = (i + a, j + b)
                    if not (0 <= q[0] < C.shape[0] and 0 <= q[1] < C.shape[1]):
                        goal = (i, j)
                        break
                    if not C[q]:
                        if bg[q] != me:
                            goal = (i, j)
                            break
                    elif q not in seen:
                        seen[q] = (i, j)
                        nxt_.append(q)
                if goal is not None:
                    break
            front = nxt_
        if goal is None:
            break
        while goal is not None:
            C[goal] = False
            goal = seen[goal]
        C = _lat_tidy(C)
    loops = _lat_loops(C)
    if loops is None or int(C.sum()) < 12:
        return None
    nE = sum(len(U) for U in loops2)
    node, newpts = {}, []

    def nid(i, j):
        if (i, j) not in node:
            node[(i, j)] = nE + len(newpts)
            newpts.append((np.array([xs[i], ys[j]]) * h) @ R.T)
        return node[(i, j)]

    quads = [[nid(i, j), nid(i + 1, j), nid(i + 1, j + 1), nid(i, j + 1)]
             for i, j in ((int(a), int(b)) for a, b in zip(*np.nonzero(C)))]
    offs = np.cumsum([0] + [len(U) for U in loops2])
    used, regions = set(), []
    for lp in loops:
        if _shoelace([(xs[i], ys[j]) for i, j in lp]) < 0:
            ins = [k for k in inside_of(lp) if k not in used]
            used.update(ins)
            regions.append([("lat", lp)] + [("core", k) for k in ins])
    regions.append([("core", 0)] + [("lat", lp) for lp in loops if _shoelace([(xs[i], ys[j]) for i, j in lp]) > 0]
                   + [("core", k) for k in range(1, len(L2)) if k not in used])
    trias = []
    for reg in regions:
        polys, gids = [], []
        for kind, v in reg:
            if kind == "core":
                polys.append(np.asarray(loops2[v], float))
                gids += list(range(int(offs[v]), int(offs[v + 1])))
            else:
                ids_ = [nid(i, j) for i, j in v]
                polys.append(np.array([newpts[q - nE] for q in ids_]))
                gids += ids_
        pp, qs, ts = pave2d(polys)
        for algo_ in (6, 5):
            if len(ts) < 2:
                break
            try:
                alt_ = pave2d(polys, algo_)
            except Exception:  # noqa: BLE001, S112 - this way of meshing gives nothing here: the next one
                continue
            if len(alt_[2]) < len(ts):
                pp, qs, ts = alt_
        base = nE + len(newpts)
        newpts.extend(np.asarray(pp, float).reshape(-1, 2))
        quads += [[(gids[i] if i < len(gids) else base + i - len(gids)) for i in q] for q in qs]
        trias += [[(gids[i] if i < len(gids) else base + i - len(gids)) for i in t_] for t_ in ts]
    CORED[0] += 1
    CORED[1] += int(C.sum())
    return np.asarray(newpts, float).reshape(-1, 2), quads, trias


def lay(loops2, rows, size, lattice=True):
    """a flat area between closed lines (the first the outside, counter-clockwise or not; the rest its holes and
    inner lines) laid as rows from its edges (rows[k] rows from line k), a square lattice in the middle and the band
    between paved. Returns (points 2D: first every line's points in the order given, then the new ones; quads;
    triangles; {"rows", "lattice_cells"}), or a string saying why not."""
    global h
    h = float(size)
    n0 = [len(U) for U in loops2]
    if n0[0] < 8 or any(n < 3 for n in n0):
        return "too few points on an outline"
    all2 = np.vstack([np.asarray(U, float) for U in loops2])
    cyc, k0 = [], 0
    for n in n0:
        cyc.extend((k0 + i, k0 + (i + 1) % n) for i in range(n))
        k0 += n
    cyc = np.asarray(cyc)
    flip = _area2(all2[:n0[0]]) < 0
    if flip:
        all2 = all2 * np.array([1.0, -1.0])
    loc2, fronts, k0 = [], [], 0
    for k, n in enumerate(n0):
        U = all2[k0:k0 + n]
        gl = list(range(k0, k0 + n))
        k0 += n
        if (k == 0) != (_area2(U) > 0):            # the area on the left of every front
            gl, U = gl[::-1], U[::-1]
        fronts.append({"U": U, "ids": gl, "rows": int(rows[k])})
    loc2 = list(all2)
    quads, laid, going = [], 0, True
    while going:
        going = False
        for k, fr in enumerate(fronts):
            if fr["rows"] <= 0:
                continue
            U = fr["U"]
            rest = [o_["U"] for j, o_ in enumerate(fronts) if j != k]
            rest = np.vstack(rest) if rest else None
            held, got = np.zeros(len(U), bool), None
            for _try in range(4):
                got = offset_row(U, rest, held)
                if got is None:
                    break
                V, front, qs, d = got
                both = {"o": U, "n": V}
                bad = set()
                for q in qs:
                    if _area2(np.asarray([both[kind][i] for kind, i in q])) < 0.05 * d * d:
                        bad.update(i for kind, i in q if kind == "o")
                if not bad:
                    newU = np.asarray([both[kind][i] for kind, i in front])
                    if len(newU) >= 4 and _simple2(newU) and (_area2(newU) > 0) == (k == 0):
                        break
                    bad = set(range(len(U)))
                held[list(bad)] = True
                got = None
            if got is None:
                fr["rows"] = 0
                continue
            new_ids = []
            for v in V:
                loc2.append(v)
                new_ids.append(len(loc2) - 1)
            look = {"o": fr["ids"], "n": new_ids}
            quads.extend([look[kind][i] for kind, i in q] for q in qs)
            fr.update(U=newU, ids=[look[kind][i] for kind, i in front], rows=fr["rows"] - 1)
            laid += 1
            going = True
    CORED[0] = CORED[1] = 0
    core_ = None
    if lattice:
        try:
            core_ = lattice_core([fr["U"] for fr in fronts], all2, cyc)
        except Exception:  # noqa: BLE001
            core_ = None
    try:
        newpts, cq, ct = core_ if core_ is not None else pave2d([fr["U"] for fr in fronts])
    except Exception as exc:  # noqa: BLE001
        return f"the middle could not be filled ({type(exc).__name__})"
    edge = [i for fr in fronts for i in fr["ids"]]
    if len(ct) >= 2:
        Pc = np.vstack([fr["U"] for fr in fronts] + ([newpts] if len(newpts) else []))
        cq, ct = pair_trias(Pc, cq, ct)
        if len(newpts):
            newpts = even_core(Pc, len(edge), cq, ct)[len(edge):]
    first_new = len(loc2)
    loc2.extend(newpts)

    def loc(i):
        return edge[i] if i < len(edge) else first_new + (i - len(edge))

    quads = [list(q) for q in quads] + [[loc(i) for i in q] for q in cq]
    trias = [[loc(i) for i in t_] for t_ in ct]
    P = np.asarray(loc2, float)
    if flip:
        P = P * np.array([1.0, -1.0])
        quads = [q[::-1] for q in quads]
        trias = [t_[::-1] for t_ in trias]
    return P, quads, trias, {"rows": laid, "lattice_cells": int(CORED[1]) if core_ is not None else 0}
