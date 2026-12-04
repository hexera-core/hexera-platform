# Responsibility: INT-tmp12 - THE FLOOD LEAK TEST OF A STAGED FLUID BOUNDARY on a grid that is never coarser than the
# openings it is closed at, and a leak always named with its place and its width.
# Owns: the coarse grid with finer windows (round every lid narrower than LID_CUBES cubes, round the seed when it
# stands closer than SEED_CUBES cubes to a wall, round a narrow way out once found), the flood across them, where the
# seed's flood starts, and the way out's place, width and the passage beside it.
# Boundaries: numpy and scipy over triangles, in the triangles' own units. No engine, no storage, nothing about what the
# part is. cad/inside_space.leak_test is its one caller (INS-5's leak test, shared by every internal engine).
"""INT-tmp12, IN ONE PARAGRAPH.

The leak test floods a closed fluid boundary from a point inside it. On a 9 m part its 2 M cubes are about 50 mm wide,
wider than a 25 mm outlet's lid: the cube that holds the seed may hold a wall too, and the old test then started from
the free cube nearest the seed by count - on whichever side of the wall that was. From outside the part the flood
reaches the grid's edge, and the run stopped on a "leak" with no width (b001_026). Now the cubes are split finer where
it matters - round every lid narrower than LID_CUBES cubes, round the seed when it is closer than SEED_CUBES cubes to a
wall, and once round a narrow way out - and the flood runs across the coarse cubes and the fine ones together. A seed
in a wall cube starts from the nearest free cube the straight line from the seed reaches without crossing a triangle,
never one across a wall. A way out is the narrowest place of the widest way from the seed to the outside (the largest
clearance t at which the two still join, INS-8's definition): its place is where that way is narrowest, its width
about 2 t plus one cube, and the passage it leaves is the clearance of the seed's side beside it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

#: docs/RULES.md id
RULE = "INT-tmp12"
#: a lid is crossed by at least this many cubes (its narrower side): the cubes round it are split until it is
LID_CUBES = 4.0
#: the seed stands at least this many cubes clear of every wall (its cube then holds no triangle)
SEED_CUBES = 2.0
#: a narrow way out (under this many coarse cubes wide) is measured again on cubes split round it, once
NECK_REFINE_CUBES = 8.0
#: ...with the way out at least this many fine cubes wide
NECK_CUBES = 4.0
#: coarse cubes kept round each window's subject
PAD = 2
#: a coarse cube is split at most this many ways a side
MAX_SPLIT = 16
#: the fine cubes of all windows together (a few seconds, well under 1 GB)
WINDOW_CELLS = 8_000_000
#: a seed in a wall cube looks this many cubes round it for a free cube on its own side
SEED_REACH = 3
#: the throat between the two sides is grown at most this many cubes deep
THROAT_STEPS = 64
_ST = None


def _st():
    global _ST
    if _ST is None:
        from scipy import ndimage
        _ST = ndimage.generate_binary_structure(3, 1)
    return _ST


@dataclass
class Found:
    """What the test found: None leak when the flood stays in."""
    point: np.ndarray | None = None
    width: float = math.inf
    passage: float = math.nan
    facts: dict = field(default_factory=dict)


@dataclass
class _Win:
    lo: np.ndarray                      # coarse cube index, inclusive
    hi: np.ndarray                      # coarse cube index, exclusive
    n: int                              # fine cubes per coarse cube, a side
    why: str = ""
    origin: np.ndarray | None = None
    h: float = 0.0
    W: np.ndarray | None = None         # the fine wall
    D: np.ndarray | None = None         # the free cubes' clearance (units)


# ---------------------------------------------------------------------------------------------- geometry ----
def clearance(p, T: np.ndarray, chunk: int = 400_000) -> float:
    """The exact distance from p to the nearest triangle of T (n, 3, 3)."""
    from meshpipeline.cad.inside_space import _closest_on_triangles
    p = np.asarray(p, float)
    best = math.inf
    for s in range(0, len(T), chunk):
        Tc = T[s:s + chunk]
        q = _closest_on_triangles(np.broadcast_to(p, (len(Tc), 3)).copy(), Tc)
        best = min(best, float(np.min(np.linalg.norm(q - p, axis=1))))
    return best


def crosses(a, b, T: np.ndarray, tlo: np.ndarray, thi: np.ndarray) -> bool:
    """Whether the segment a-b passes through a triangle of T (Moller-Trumbore, the triangles whose box meets it)."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    sel = np.flatnonzero(np.all((thi >= lo) & (tlo <= hi), axis=1))
    if not len(sel):
        return False
    t = T[sel]
    d = b - a
    e1, e2 = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
    pv = np.cross(np.broadcast_to(d, e2.shape), e2)
    det = np.einsum("ij,ij->i", e1, pv)
    ok = np.abs(det) > 1e-30
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    tv = a - t[:, 0]
    u = np.einsum("ij,ij->i", tv, pv) * inv
    qv = np.cross(tv, e1)
    v = np.einsum("j,ij->i", d, qv) * inv
    s = np.einsum("ij,ij->i", e2, qv) * inv
    hit = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (s >= -1e-9) & (s <= 1 + 1e-9)
    return bool(hit.any())


def _clip_box(T: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """The triangles T clipped to the box [lo, hi] (Sutherland-Hodgman, then fanned): only the parts inside it, so a
    long triangle is drawn into a small window at the window's cost."""
    inside = np.all((T.min(axis=1) >= lo) & (T.max(axis=1) <= hi), axis=1)
    out = [T[inside]]
    for tri in T[~inside]:
        poly = list(tri)
        for ax in range(3):
            for bound, keep_ge in ((lo[ax], True), (hi[ax], False)):
                if not poly:
                    break
                nxt = []
                for i in range(len(poly)):
                    p, q = poly[i], poly[(i + 1) % len(poly)]
                    pin = p[ax] >= bound if keep_ge else p[ax] <= bound
                    qin = q[ax] >= bound if keep_ge else q[ax] <= bound
                    if pin:
                        nxt.append(p)
                    if pin != qin:
                        den = q[ax] - p[ax]
                        f = (bound - p[ax]) / den if den else 0.0
                        nxt.append(p + f * (q - p))
                poly = nxt
        if len(poly) >= 3:
            P = np.asarray(poly)
            out.append(np.stack([np.broadcast_to(P[0], (len(P) - 2, 3)), P[1:-1], P[2:]], axis=1))
    return np.concatenate(out) if out else np.zeros((0, 3, 3))


def _lid_pieces(V: np.ndarray, F: np.ndarray, lids: np.ndarray) -> list[tuple[np.ndarray, np.ndarray, float]]:
    """Each lid (a joined group of lid triangles): (its box low, high, its narrower side across)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    idx = np.flatnonzero(np.asarray(lids, bool)[: len(F)])
    if not len(idx):
        return []
    Fl = F[idx]
    nv = len(V)
    rows = np.repeat(np.arange(len(Fl)), 3)
    g = coo_matrix((np.ones(len(rows)), (rows, Fl.ravel() + len(Fl))), shape=(len(Fl) + nv, len(Fl) + nv))
    _n, lab = connected_components(g, directed=False)
    out = []
    for c in np.unique(lab[: len(Fl)]):
        P = V[np.unique(Fl[lab[: len(Fl)] == c])]
        if len(P) < 3:
            continue
        Q = P - P.mean(axis=0)
        _u, _s, vt = np.linalg.svd(Q, full_matrices=False)
        ext = [float(np.ptp(Q @ vt[k])) for k in range(2)]
        w = min(ext)
        if w > 0:
            out.append((P.min(axis=0), P.max(axis=0), w))
    return out


# ---------------------------------------------------------------------------------------------- the windows ----
def _merge(wins: list[_Win], shape) -> list[_Win]:
    """Windows that overlap or touch made one (their box, the finer split), clipped to the grid."""
    shp = np.asarray(shape)
    ws = [_Win(np.maximum(w.lo, 0), np.minimum(w.hi, shp), w.n, w.why) for w in wins]
    ws = [w for w in ws if np.all(w.hi > w.lo) and w.n > 1]
    changed = True
    while changed:
        changed = False
        for i in range(len(ws)):
            for j in range(i + 1, len(ws)):
                a, b = ws[i], ws[j]
                if np.all(a.lo <= b.hi) and np.all(b.lo <= a.hi):
                    ws[i] = _Win(np.minimum(a.lo, b.lo), np.maximum(a.hi, b.hi), max(a.n, b.n),
                                 ",".join(sorted(set((a.why + "," + b.why).strip(",").split(",")))))
                    del ws[j]
                    changed = True
                    break
            if changed:
                break
    # THE BUDGET: the dearest window split less first, never under 2 ways (then it is no window)
    def cost(w: _Win) -> int:
        return int(np.prod(w.hi - w.lo)) * w.n ** 3
    while ws and sum(cost(w) for w in ws) > WINDOW_CELLS:
        k = max(range(len(ws)), key=lambda i: cost(ws[i]))
        ws[k].n -= 1
        if ws[k].n < 2:
            del ws[k]
    return sorted(ws, key=lambda w: tuple(w.lo.tolist()))


def _draw(w: _Win, grid, T: np.ndarray, tlo: np.ndarray, thi: np.ndarray) -> None:
    """The window's fine wall and clearance: drawn with one coarse cube of margin round it (so the clearance near its
    faces sees the walls just outside), then cropped to the window."""
    from scipy import ndimage

    from meshpipeline.cad.inside_space import Grid, raster
    w.h = grid.h / w.n
    pad = w.n + 1
    w.origin = grid.origin + w.lo * grid.h
    o_p = w.origin - pad * w.h
    shape_p = tuple(int(v) for v in (w.hi - w.lo) * w.n + 2 * pad)
    lo, hi = o_p - w.h, o_p + (np.asarray(shape_p) + 1) * w.h
    sel = np.flatnonzero(np.all((thi >= lo) & (tlo <= hi), axis=1))
    g = Grid(origin=o_p, h=w.h, shape=shape_p)  # type: ignore[arg-type]
    Wp = np.zeros(int(np.prod(shape_p)), bool)
    if len(sel):
        Wp[raster(_clip_box(T[sel], lo, hi), g)] = True
    Wp = Wp.reshape(shape_p)
    Dp = ndimage.distance_transform_edt(~Wp) * w.h
    crop = tuple(slice(pad, s - pad) for s in shape_p)
    w.W, w.D = Wp[crop], Dp[crop]


class _Flood:
    """The coarse grid and its fine windows, flooded together."""

    def __init__(self, T: np.ndarray, grid, Wc: np.ndarray, Dc: np.ndarray, wins: list[_Win]):
        self.T, self.grid, self.Wc, self.Dc, self.wins = T, grid, Wc, Dc, wins
        self.tlo, self.thi = T.min(axis=1), T.max(axis=1)
        self.inwin = np.zeros(grid.shape, bool)
        for w in wins:
            _draw(w, grid, T, self.tlo, self.thi)
            self.inwin[tuple(slice(a, b) for a, b in zip(w.lo, w.hi))] = True

    # where a point is: (-1, coarse ijk) or (window k, fine ijk)
    def locate(self, p) -> tuple[int, tuple[int, int, int]]:
        p = np.asarray(p, float)
        c = np.floor((p - self.grid.origin) / self.grid.h).astype(int)
        c = np.clip(c, 0, np.asarray(self.grid.shape) - 1)
        for k, w in enumerate(self.wins):
            if np.all(c >= w.lo) and np.all(c < w.hi):
                assert w.W is not None and w.origin is not None
                f = np.clip(np.floor((p - w.origin) / w.h).astype(int), 0, np.asarray(w.W.shape) - 1)
                return k, (int(f[0]), int(f[1]), int(f[2]))
        return -1, (int(c[0]), int(c[1]), int(c[2]))

    def arrays(self, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
        """(free, clearance, origin, h) of the coarse grid (k = -1) or window k."""
        if k < 0:
            return ~self.Wc & ~self.inwin, self.Dc, self.grid.origin, self.grid.h
        w = self.wins[k]
        assert w.W is not None and w.D is not None and w.origin is not None
        return ~w.W, w.D, w.origin, w.h

    def centre(self, k: int, ijk) -> np.ndarray:
        _f, _d, o, h = self.arrays(k)
        return o + (np.asarray(ijk, float) + 0.5) * h

    def components(self, t: float = 0.0):
        """The joined spaces of the cubes at least t clear: (root of each node, coarse labels, window labels, the
        outside's node). Node ids: the coarse labels, then each window's, then the outside."""
        from scipy import ndimage
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
        free_c = ~self.Wc & ~self.inwin & (self.Dc >= t)
        lab_c, total = ndimage.label(free_c, structure=_st())
        labs_w = []
        for w in self.wins:
            assert w.W is not None and w.D is not None
            lw, nw = ndimage.label(~w.W & (w.D >= t), structure=_st())
            labs_w.append(np.where(lw > 0, lw + total, 0))
            total += int(nw)
        out = total + 1
        a: list[np.ndarray] = []
        b: list[np.ndarray] = []
        shape = self.grid.shape
        for ax in range(3):
            for sl in (0, -1):
                u = np.unique(np.take(lab_c, sl, axis=ax))
                u = u[u > 0]
                a.append(u)
                b.append(np.full(len(u), out))
        for w, lw in zip(self.wins, labs_w):
            for ax in range(3):
                oth = [x for x in range(3) if x != ax]
                for side in (0, 1):
                    face = np.take(lw, 0 if side == 0 else -1, axis=ax)
                    at_edge = w.lo[ax] == 0 if side == 0 else w.hi[ax] == shape[ax]
                    if at_edge:
                        u = np.unique(face)
                        u = u[u > 0]
                        a.append(u)
                        b.append(np.full(len(u), out))
                        continue
                    slab = np.take(lab_c, w.lo[ax] - 1 if side == 0 else w.hi[ax], axis=ax)
                    C = slab[w.lo[oth[0]]:w.hi[oth[0]], w.lo[oth[1]]:w.hi[oth[1]]]
                    Cu = np.repeat(np.repeat(C, w.n, axis=0), w.n, axis=1)
                    m = (face > 0) & (Cu > 0)
                    if m.any():
                        pr = np.unique(np.stack([face[m], Cu[m]], axis=1), axis=0)
                        a.append(pr[:, 0])
                        b.append(pr[:, 1])
        A = np.concatenate(a) if a else np.zeros(0, np.int64)
        B = np.concatenate(b) if b else np.zeros(0, np.int64)
        g = coo_matrix((np.ones(len(A)), (A, B)), shape=(out + 1, out + 1))
        _n, root = connected_components(g, directed=False)
        return root, lab_c, labs_w, out

    def node(self, labs: tuple, k: int, ijk) -> int:
        lab_c, labs_w = labs
        return int(lab_c[ijk] if k < 0 else labs_w[k][ijk])


# ---------------------------------------------------------------------------------------------- the seed ----
def _place_seed(fl: _Flood, seed) -> tuple[int, tuple[int, int, int]] | None:
    """The cube the flood starts in: the seed's own when free, else the nearest free cube the straight line from the
    seed reaches without crossing a triangle (never one across a wall); None when none is within SEED_REACH cubes."""
    k, ijk = fl.locate(seed)
    free, _d, o, h = fl.arrays(k)
    got = start_cube(free, o, h, ijk, seed, fl.T, fl.tlo, fl.thi)
    return None if got is None else (k, got)


def start_cube(free: np.ndarray, origin, h: float, ijk, seed, T: np.ndarray, tlo: np.ndarray,
               thi: np.ndarray) -> tuple[int, int, int] | None:
    """The seed's cube when free, else the nearest free cube within SEED_REACH cubes that the straight line from the
    seed reaches without crossing a triangle of T; None when there is none."""
    ijk = tuple(int(v) for v in ijk)
    if free[ijk]:
        return ijk
    seed = np.asarray(seed, float)
    lo = np.maximum(np.asarray(ijk) - SEED_REACH, 0)
    hi = np.minimum(np.asarray(ijk) + SEED_REACH + 1, np.asarray(free.shape))
    cand = np.argwhere(free[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]]) + lo
    if not len(cand):
        return None
    cen = np.asarray(origin, float) + (cand + 0.5) * h
    order = np.lexsort((cand[:, 2], cand[:, 1], cand[:, 0], np.round(np.linalg.norm(cen - seed, axis=1) / h, 6)))
    for i in order[:200]:
        if not crosses(seed, cen[i], T, tlo, thi):
            return int(cand[i, 0]), int(cand[i, 1]), int(cand[i, 2])
    return None


def _climb(fl: _Flood, k: int, ijk) -> tuple[int, int, int]:
    free, D, _o, _h = fl.arrays(k)
    return climb(free, D, ijk)


def climb(free: np.ndarray, D: np.ndarray, ijk) -> tuple[int, int, int]:
    """From the start cube up the clearance to its local top (each step to the clearest of the six neighbours, while
    it is clearer; ties by grid order): the middle of the seed's passage, where the widest way out is measured from."""
    cur = tuple(int(v) for v in ijk)
    shape = free.shape
    for _ in range(100_000):
        best, bd = cur, D[cur] if free[cur] else -1.0
        for di, dj, dk in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            q = (cur[0] + di, cur[1] + dj, cur[2] + dk)
            if min(q) < 0 or q[0] >= shape[0] or q[1] >= shape[1] or q[2] >= shape[2] or not free[q]:
                continue
            if D[q] > bd:
                best, bd = q, float(D[q])
        if best == cur:
            break
        cur = best
    return (int(cur[0]), int(cur[1]), int(cur[2]))


# ---------------------------------------------------------------------------------------------- the test ----
def leak_flood(V: np.ndarray, F: np.ndarray, seed, *, cells: int, lids=None) -> Found:
    """INT-tmp12: flood the closed boundary (V, F) from the seed on the coarse grid of `cells` cubes with its fine
    windows. Found(point=None) when the flood stays in (or cannot start: facts say so), else the way out's place,
    width and the passage beside it (the triangles' units)."""
    from scipy import ndimage

    from meshpipeline.cad.inside_space import Grid, raster
    V = np.asarray(V, float)
    F = np.asarray(F, np.int64)
    T = V[F]
    seed = np.asarray(seed, float)
    grid = Grid.around(V.min(axis=0), V.max(axis=0), cells=cells)
    Wc = np.zeros(grid.n, bool)
    Wc[raster(T, grid)] = True
    Wc = Wc.reshape(grid.shape)
    Dc = ndimage.distance_transform_edt(~Wc) * grid.h
    facts: dict = {"rule": RULE, "cell_m": round(grid.h, 9), "grid": list(grid.shape)}
    asks: list[_Win] = []

    def ask(plo, phi, n: int, why: str, pad: int = PAD) -> None:
        lo = np.floor((np.asarray(plo) - grid.origin) / grid.h).astype(int) - pad
        hi = np.floor((np.asarray(phi) - grid.origin) / grid.h).astype(int) + 1 + pad
        asks.append(_Win(lo, hi, int(min(max(n, 2), MAX_SPLIT)), why))

    lid_n = 0
    if lids is not None and len(F):
        for plo, phi, w in _lid_pieces(V, F, lids):
            if grid.h * LID_CUBES > w:
                ask(plo, phi, math.ceil(grid.h * LID_CUBES / w), "lid")
                lid_n += 1
    c = clearance(seed, T) if len(T) else math.inf
    facts["seed_clearance"] = round(c, 9)
    if c < SEED_CUBES * grid.h:
        ask(seed, seed, math.ceil(SEED_CUBES * grid.h / max(c, grid.h / MAX_SPLIT)), "seed")
    facts["lids_refined"] = lid_n

    def run(asks_: list[_Win]) -> tuple[_Flood, Found | None, dict]:
        wins = _merge(asks_, grid.shape)
        fl = _Flood(T, grid, Wc, Dc, wins)
        info: dict = {"windows": len(wins), "fine_cells": int(sum(int(np.prod(w.hi - w.lo)) * w.n ** 3 for w in wins)),
                      "finest_m": round(min([w.h for w in wins] + [grid.h]), 9)}
        start = _place_seed(fl, seed)
        if start is None:
            info["seed_unplaced"] = True
            return fl, Found(facts=info), info
        k0, s0 = start
        if fl.locate(seed) != start:
            info["seed_moved"] = True
        root, lab_c, labs_w, out = fl.components(0.0)
        me = fl.node((lab_c, labs_w), k0, s0)
        info["sealed"] = bool(root[me] != root[out])
        if info["sealed"]:
            return fl, None, info
        return fl, _way_out(fl, k0, _climb(fl, k0, s0), seed), info

    fl, got, info = run(asks)
    facts.update(info)
    if got is None or got.point is None:
        if got is not None:
            facts.update(got.facts)
        return Found(facts=facts)
    # A NARROW WAY OUT FOUND ON COARSE CUBES is measured again on cubes split round it (once)
    if got.facts.get("on_coarse") and got.width < NECK_REFINE_CUBES * grid.h and not got.facts.get("wide"):
        n = math.ceil(NECK_CUBES * grid.h / max(got.width, grid.h))
        span = int(math.ceil(got.width / grid.h)) + PAD
        ask(got.point, got.point, max(n, 4), "neck", pad=span)
        fl2, got2, info2 = run(asks)
        if got2 is not None and got2.point is not None:
            got, info = got2, info2
            facts.update(info2, refined=True)
    facts.update({k: v for k, v in got.facts.items() if k != "on_coarse"})
    got.facts = facts
    return got


def _across(fl: _Flood, w: _Win, Mc: np.ndarray) -> np.ndarray:
    """The window's face cubes whose coarse neighbour across the face is in the coarse mask Mc."""
    assert w.W is not None
    out = np.zeros(w.W.shape, bool)
    shape = fl.grid.shape
    for ax in range(3):
        oth = [x for x in range(3) if x != ax]
        for side in (0, 1):
            at = w.lo[ax] - 1 if side == 0 else w.hi[ax]
            if at < 0 or at >= shape[ax]:
                continue
            C = np.take(Mc, at, axis=ax)[w.lo[oth[0]]:w.hi[oth[0]], w.lo[oth[1]]:w.hi[oth[1]]]
            Cu = np.repeat(np.repeat(C, w.n, axis=0), w.n, axis=1)
            idx = [slice(None)] * 3
            idx[ax] = 0 if side == 0 else -1  # type: ignore[call-overload]
            out[tuple(idx)] |= Cu
    return out


def _way_out(fl: _Flood, k0: int, s: tuple[int, int, int], seed) -> Found:
    """The widest way from the start cube s to the outside: the largest clearance t at which they still join, and
    the cubes at that clearance between the seed's side and the outside's once t is raised one step."""
    free0, D0, _o, h0 = fl.arrays(k0)
    top = float(D0[s])
    vals = [fl.Dc[~fl.Wc & ~fl.inwin & (fl.Dc <= top)]]
    for w in fl.wins:
        assert w.W is not None and w.D is not None
        vals.append(w.D[~w.W & (w.D <= top)])
    levels = np.unique(np.concatenate(vals))
    levels = levels[levels > 0]

    def joined(t: float):
        comp = fl.components(t)
        root, lab_c, labs_w, out = comp
        me = fl.node((lab_c, labs_w), k0, s)
        return (me > 0 and root[me] == root[out]), comp

    if not len(levels):
        return Found(facts={"located": False})
    lo_i, hi_i = 0, len(levels) - 1
    if not joined(float(levels[0]))[0]:
        return Found(point=fl.centre(k0, s), width=h0, passage=top, facts={"located": False})
    while lo_i < hi_i:
        mid = (lo_i + hi_i + 1) // 2
        if joined(float(levels[mid]))[0]:
            lo_i = mid
        else:
            hi_i = mid - 1
    t = float(levels[lo_i])
    _ok, (root_t, lab_ct, labs_wt, out_t) = joined(t)
    if lo_i + 1 >= len(levels):
        # THE PASSAGE ITSELF REACHES OUT: the way out is at least as wide as the passage at the seed - where the
        # seed's space at that clearance crosses the boundary's box, nearest the seed
        me = fl.node((lab_ct, labs_wt), k0, s)
        pts = np.argwhere((lab_ct > 0) & (root_t[lab_ct] == root_t[me]))
        p = fl.centre(k0, s)
        if len(pts):
            cen = fl.centre(-1, pts)
            h = fl.grid.h
            lo, hi = fl.T.reshape(-1, 3).min(axis=0), fl.T.reshape(-1, 3).max(axis=0)
            inb = np.all((cen >= lo - 0.5 * h) & (cen <= hi + 0.5 * h), axis=1)
            on_box = inb & np.any((cen <= lo + h) | (cen >= hi - h), axis=1)
            c = cen[on_box] if on_box.any() else cen
            p = c[int(np.argmin(np.linalg.norm(c - seed, axis=1)))]
        return Found(point=p, width=2.0 * top + h0, passage=top, facts={"wide": True, "on_coarse": True})
    t_up = float(levels[lo_i + 1])
    root_u, lab_cu, labs_wu, out_u = fl.components(t_up)
    me_u = fl.node((lab_cu, labs_wu), k0, s)
    me_t = fl.node((lab_ct, labs_wt), k0, s)
    st = _st()
    from scipy import ndimage
    pts_all: list[np.ndarray] = []
    hs: list[float] = []
    side_pts: list[np.ndarray] = []
    side_d: list[np.ndarray] = []
    near_out: list[tuple[np.ndarray, float]] = []
    grids = [(-1, lab_ct, lab_cu)] + [(k, labs_wt[k], labs_wu[k]) for k in range(len(fl.wins))]
    S_c = O_c = None
    for k, lt, lu in grids:
        free, D, o, h = fl.arrays(k)
        S = (lu > 0) & (root_u[lu] == root_u[me_u]) if me_u > 0 else np.zeros(lu.shape, bool)
        O = (lu > 0) & (root_u[lu] == root_u[out_u])
        if k < 0:
            S_c, O_c = S, O
        # THE THROAT: the cubes that join the two sides at t (in the way's space, on neither side once t is raised),
        # grown from the seed's side a layer at a time; the first ones that touch the outside's side are the way out
        # (a sheet's hole is a throat a few cubes thick: no one cube touches both sides). A window's faces touch the
        # coarse sides across them.
        G = free & (lt > 0) & (root_t[lt] == root_t[me_t]) & ~S & ~O
        target = ndimage.binary_dilation(O, st)
        front = ndimage.binary_dilation(S, st)
        if k >= 0 and S_c is not None and O_c is not None:
            target |= _across(fl, fl.wins[k], O_c)
            front |= _across(fl, fl.wins[k], S_c)
        front &= G
        reached = front.copy()
        neck = reached & target
        for _ in range(THROAT_STEPS):
            if neck.any() or not front.any():
                break
            front = ndimage.binary_dilation(front, st) & G & ~reached
            reached |= front
            neck = front & target
        if neck.any():
            q = np.argwhere(neck)
            pts_all.append(o + (q + 0.5) * h)
            hs.extend([h] * len(q))
        elif (G & target).any():
            q = np.argwhere(G & target)
            near_out.append((o + (q + 0.5) * h, h))
        if S.any():
            q = np.argwhere(S)
            side_pts.append(o + (q + 0.5) * h)
            side_d.append(D[S])
    located = bool(pts_all)
    if not pts_all and near_out:
        # no throat grown from the seed's side (it lies across a window's face): the way's cubes beside the outside's
        # side, the one nearest the seed
        C = np.concatenate([c for c, _h in near_out])
        Hs = np.concatenate([np.full(len(c), hh) for c, hh in near_out])
        i = int(np.argmin(np.linalg.norm(C - seed, axis=1)))
        pts_all, hs = [C[i:i + 1]], [float(Hs[i])]
    if not pts_all:
        return Found(point=fl.centre(k0, s), width=2.0 * t + h0, passage=top, facts={"located": False})
    P = np.concatenate(pts_all)
    p = P.mean(axis=0)
    h_n = float(min(hs))
    width = 2.0 * t + h_n
    passage = top
    if side_pts:
        # THE PASSAGE BESIDE IT: the widest ball of the seed's side that reaches back to the way out (its clearance
        # about its distance from it) - the wall's own passage radius there, as the plan reads it
        SP, SD = np.concatenate(side_pts), np.concatenate(side_d)
        near = np.linalg.norm(SP - p, axis=1) <= SD + width + h_n
        if near.any():
            passage = float(SD[near].max())
    on_coarse = bool(h_n >= fl.grid.h * 0.999)
    return Found(point=p, width=width, passage=passage, facts={"neck_cubes": int(len(P)), "neck_cell": round(h_n, 9),
                                                              "on_coarse": on_coarse, "throat": located})


__all__ = ["Found", "LID_CUBES", "NECK_REFINE_CUBES", "RULE", "SEED_CUBES", "SEED_REACH", "clearance", "climb",
           "crosses", "leak_flood", "start_cube"]
