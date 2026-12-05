# Responsibility: WRAP-5 - the wall gate: the wall a body-fitted mesh may stand on is one closed outward piece (in
# external flow: one or more, none inside another) that crosses nowhere, with no sliver triangle and no triangle far
# under the size it should have.
# Owns: the targeted sliver / undersize pass (edge collapse, edge flip, cap removal - each move guarded), the checks
# and the gate's verdict with its record.
# Boundaries: local moves on a closed, outward triangle surface in millimetres; the surface never moves more than a
# tolerance; it decides only whether the wall passes. Pure Python / numpy.
# Collaborates with: cad/alpha_wrap/remesh.py (the size field), engines/bodyfit/bodyfit_mesh.wall_crossings (the
# crossing test), cad/alpha_wrap/stage.py.
"""WRAP-5: THE WALL GATE.

Prism layers and a tetrahedral filler fail on a wall's slivers (lab: every skew face left after the bare-column rounds
stood on a wall triangle of quality under 0.1, or on one far smaller than its neighbours). The pass works only on
those triangles (q = 2 r_in / R_circ, 1 equilateral). FIRST per sliver every local move is tried - an edge collapse (kept point at either end or the middle, the link condition holding so the wall stays
a closed 2-manifold), an edge flip (the new diagonal must not exist yet) and a cap removal (a flat cap's apex dropped
on its long edge) - and the one whose worst new triangle is best is kept, when it beats the worst triangle it removes.
A move is refused when the surface would move more than its tolerance (min(tol, LMAX_SHARE x the sliver's longest
edge)), when a kept triangle's normal turns more than about 45 degrees, or when a new triangle crosses the wall (a local
test per move); leftovers get one more pass with a 70-degree turn that may chamfer a crease up to 2 x the wall's Hausdorff bound.
THEN, in the time left, every edge shorter than UNDERSIZE x the size field at its ends is collapsed (the worst new
triangle no worse than min(QBAD, the worst it removes)). A crossing found after the pass freezes its triangles'
points and a ring, and the pass is redone from the input. The gate: closed, one outward piece, no crossing; slivers and
undersize triangles left are counted and said (the bare-column rounds of LAD-cfd-30 deal with what remains).
SEVERAL PIECES IN EXTERNAL FLOW (`several`): separate parts of a body in the open air (a propeller's loose blades,
a car's wheels) wrap into separate closed skins, and each is a wall: the gate then passes one or more pieces when each
is closed and outward, no two cross and none lies inside another (a skin inside another would be a hollow, not air).
The inside wrap and every internal wall keep to one piece.
"""
from __future__ import annotations

import heapq
import time

import numpy as np

# WALL-tmp12's pieces out of the flow's reach live in cad/alpha_wrap/enclosed.py (named here as before)
from meshpipeline.cad.alpha_wrap.enclosed import (  # noqa: F401
    RULE_ENCLOSED,
    drop_enclosed,
    enclosed_pieces,
    enclosed_words,
    nested_pieces,
)

RULE = "WRAP-5"
QBAD = 0.1
UNDERSIZE = 0.25
COS_TURN = 0.70
RELAX_COS = 0.34
LMAX_SHARE = 0.25
#: the leftover pass (70-degree turn): the surface may move RELAX_TOL x the tolerance (the tolerance is half the wall's
#: Hausdorff bound, so 2 x the bound) and RELAX_LMAX_SHARE of the sliver's longest edge
RELAX_TOL = 4.0
RELAX_LMAX_SHARE = 0.5
REDO_ROUNDS = 6
#: the pass's time, ONLY for a caller that still passes `seconds` (the external wrap stage): the gate stops making moves
#: past it. INT-tmp48: the hex core's own callers pass none - the passes are bounded by their COUNTS of moves and
#: watched (a stall or a crawl stops them, never a clock)
GATE_SECONDS = 1200.0
#: INT-tmp48: the gate is a step of the wrap (progress_watch "wrap": the gate's longest single step was measured there)
GATE_KIND = "wrap"
GATE_PLAIN = "clean-up of the wall"
#: REPEATABLE: the undersize pass is bounded by a COUNT of moves, never by the clock (a pass cut by its deadline gave
#: two different glider walls from the same file on a busy and a quiet machine: 31,941 and 32,359 collapses); about 6
#: minutes of moves in pure Python.
UNDERSIZE_MAX_OPS = 20_000
#: ...and so is the sliver pass (its own count bound, as before: 30 x the slivers + 1000)


def _qtri(p0, p1, p2) -> float:
    a = float(np.linalg.norm(p1 - p0))
    b = float(np.linalg.norm(p2 - p1))
    c = float(np.linalg.norm(p0 - p2))
    s = 0.5 * (a + b + c)
    ar2 = max(s * (s - a) * (s - b) * (s - c), 0.0)
    d = s * a * b * c
    return 8.0 * ar2 / d if d > 1e-300 else 0.0


def _nrm(p0, p1, p2):
    n = np.cross(p1 - p0, p2 - p0)
    ln = float(np.linalg.norm(n))
    return n / ln if ln > 0 else None


def _seg_seg(P1, Q1, P2, Q2) -> float:
    d1, d2, r = Q1 - P1, Q2 - P2, P1 - P2
    a, e, f = float(d1 @ d1), float(d2 @ d2), float(d2 @ r)
    if a <= 1e-300 or e <= 1e-300:
        return float(np.linalg.norm(r))
    c, b = float(d1 @ r), float(d1 @ d2)
    den = a * e - b * b
    s = min(max((b * f - c * e) / den, 0.0), 1.0) if den > 1e-300 * a * e else 0.0
    t = (b * s + f) / e
    if t < 0:
        t, s = 0.0, min(max(-c / a, 0.0), 1.0)
    elif t > 1:
        t, s = 1.0, min(max((b - c) / a, 0.0), 1.0)
    return float(np.linalg.norm(P1 + d1 * s - (P2 + d2 * t)))


def _seg_tri(A, B, P0, P1, P2) -> np.ndarray:
    """Segments AB cross triangles P0P1P2 (rows; touching counts)."""
    e1, e2, d = P1 - P0, P2 - P0, B - A
    h = np.cross(d, e2)
    a = np.einsum("ij,ij->i", e1, h)
    sc = np.linalg.norm(d, axis=1) * np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1)
    ok = np.abs(a) > 1e-12 * np.maximum(sc, 1e-300)
    f = np.where(ok, 1.0 / np.where(ok, a, 1.0), 0.0)
    s = A - P0
    u = f * np.einsum("ij,ij->i", s, h)
    q = np.cross(s, e1)
    v = f * np.einsum("ij,ij->i", d, q)
    t = f * np.einsum("ij,ij->i", e2, q)
    e = 1e-7
    return ok & (u >= -e) & (v >= -e) & (u + v <= 1 + e) & (t >= -e) & (t <= 1 + e)


class _Wall:
    """A closed triangle surface under local edits (collapse, flip, cap), with a local crossing test."""

    def __init__(self, V: np.ndarray, F: np.ndarray, frozen: set, tgt: np.ndarray | None) -> None:
        from scipy.spatial import cKDTree
        n, m = len(V), len(F)
        spare_v, spare_f = max(1000, n // 2), max(2000, m // 2)
        self.tgt = np.full(n + spare_v, np.inf)
        if tgt is not None:
            self.tgt[:n] = tgt
        self.V = np.zeros((n + spare_v, 3))
        self.V[:n] = V
        self.nv = n
        self.F = np.zeros((m + spare_f, 3), np.int64)
        self.F[:m] = F
        self.nf = m
        self.alive = np.zeros(len(self.F), bool)
        self.alive[:m] = True
        self.vf: list[set] = [set() for _ in range(len(self.V))]
        for i, f in enumerate(F.tolist()):
            for v in f:
                self.vf[v].add(i)
        self.parent: dict[int, tuple[int, int]] = {}
        self.frozen = frozen
        self.moves = {"collapse": 0, "flip": 0, "cap": 0, "undersize": 0}
        self.maxmove = 0.0
        P = V[F]
        C0 = P.mean(axis=1)
        self.tree = cKDTree(C0)
        self.rmax = float(np.linalg.norm(P - C0[:, None], axis=2).max()) if len(F) else 0.0
        el = np.linalg.norm(P[:, 1] - P[:, 0], axis=1)
        self.hs = 2.0 * float(np.median(el)) if len(el) else 1.0
        self.grid: dict[tuple[int, int, int], set] = {}
        self.big: set = set()
        self.refused_crossing = 0
        self.cos_turn = COS_TURN

    def full(self) -> bool:
        return self.nf + 8 >= len(self.F) or self.nv + 4 >= len(self.V)

    def mark(self, faces) -> None:
        for f in faces:
            P = self.V[self.F[f]]
            lo = np.floor(P.min(axis=0) / self.hs).astype(int)
            hi = np.floor(P.max(axis=0) / self.hs).astype(int)
            if np.prod(hi - lo + 1) > 512:
                self.big.add(f)
                continue
            for i in range(lo[0], hi[0] + 1):
                for j in range(lo[1], hi[1] + 1):
                    for k in range(lo[2], hi[2] + 1):
                        self.grid.setdefault((i, j, k), set()).add(f)

    def crosses(self, removed, newtris, pos) -> bool:
        ids = np.array(newtris, np.int64)
        Pn = np.array([[pos[v] if v in pos else self.V[v] for v in t] for t in newtris])
        lo, hi = Pn.reshape(-1, 3).min(axis=0), Pn.reshape(-1, 3).max(axis=0)
        cen, rad = 0.5 * (lo + hi), 0.5 * float(np.linalg.norm(hi - lo))
        cand = set(self.tree.query_ball_point(cen, rad + self.rmax + 1e-9))
        a = np.floor(lo / self.hs).astype(int)
        b = np.floor(hi / self.hs).astype(int)
        if np.prod(b - a + 1) <= 4096:
            for i in range(a[0], b[0] + 1):
                for j in range(a[1], b[1] + 1):
                    for k in range(a[2], b[2] + 1):
                        cand |= self.grid.get((i, j, k), set())
        cand |= self.big
        cl = np.array([f for f in cand if f < self.nf and self.alive[f] and f not in removed], np.int64)
        if not len(cl):
            return False
        Fc = self.F[cl]
        Pc = self.V[Fc]
        eps = 1e-9 * max(1.0, float(np.abs(hi).max()))
        for t, P in zip(ids, Pn, strict=True):
            tl, th = P.min(axis=0) - eps, P.max(axis=0) + eps
            m = np.all((Pc.max(axis=1) >= tl) & (Pc.min(axis=1) <= th), axis=1)
            if not m.any():
                continue
            fc, pc = Fc[m], Pc[m]
            sh = fc[:, :, None] == t[None, None, :]
            ns = sh.any(axis=2).sum(axis=1)
            for k3 in range(3):
                A, B = P[k3], P[(k3 + 1) % 3]
                use = (ns == 0) | ((ns == 1) & sh[:, :, (k3 + 2) % 3].any(axis=1))
                if use.any() and _seg_tri(np.broadcast_to(A, (use.sum(), 3)), np.broadcast_to(B, (use.sum(), 3)),
                                          pc[use, 0], pc[use, 1], pc[use, 2]).any():
                    return True
                cA, cB = pc[:, k3], pc[:, (k3 + 1) % 3]
                use = (ns == 0) | ((ns == 1) & sh[:, (k3 + 2) % 3, :].any(axis=1))
                if use.any() and _seg_tri(cA[use], cB[use], np.broadcast_to(P[0], (use.sum(), 3)),
                                          np.broadcast_to(P[1], (use.sum(), 3)),
                                          np.broadcast_to(P[2], (use.sum(), 3))).any():
                    return True
        return False

    def q(self, f: int) -> float:
        a, b, c = self.F[f]
        return _qtri(self.V[a], self.V[b], self.V[c])

    def nb(self, v: int) -> set:
        s: set = set()
        for f in self.vf[v]:
            s.update(self.F[f].tolist())
        s.discard(v)
        return s

    def good_normals(self, faces, qbad: float) -> list:
        out = []
        for f in faces:
            if self.q(f) >= qbad:
                a, b, c = self.F[f]
                n = _nrm(self.V[a], self.V[b], self.V[c])
                if n is not None:
                    out.append(n)
        return out

    def isfrozen(self, v: int) -> bool:
        if v in self.parent:
            return any(p in self.frozen for p in self.parent[v])
        return v in self.frozen

    def _check(self, removed, newtris, parents, refs, pos, qbad, tol, dev):
        if dev > tol:
            return None

        def P(v):
            return pos[v] if v in pos else self.V[v]
        seen: set = set()
        qn = 1.0
        for t, par in zip(newtris, parents, strict=True):
            if len(set(t)) < 3:
                return None
            key = tuple(sorted(t))
            if key in seen:
                return None
            seen.add(key)
            p0, p1, p2 = P(t[0]), P(t[1]), P(t[2])
            qq = _qtri(p0, p1, p2)
            if qq < 1e-9:
                return None
            n = _nrm(p0, p1, p2)
            if n is None:
                return None
            if par is not None and self.q(par) >= qbad:
                a, b, c = self.F[par]
                n0 = _nrm(self.V[a], self.V[b], self.V[c])
                ok = n0 is not None and float(n @ n0) >= self.cos_turn
            else:
                ok = any(float(n @ r) >= self.cos_turn for r in refs)
            if not ok:
                return None
            qn = min(qn, qq)
        qo = min(self.q(f) for f in removed)
        return qn, qo

    def _faces_with(self, a: int, b: int) -> set:
        return self.vf[a] & self.vf[b]

    def cand_collapse(self, u, v, qbad, tol) -> list:
        out: list = []
        sh = self._faces_with(u, v)
        if len(sh) != 2 or self.isfrozen(u) or self.isfrozen(v):
            return out
        opp: set = set()
        for f in sh:
            opp.update(self.F[f].tolist())
        opp -= {u, v}
        if (self.nb(u) & self.nb(v)) != opp:
            return out
        O = self.vf[u] | self.vf[v]
        refs = self.good_normals(O | set().union(*[self.vf[w] for w in opp]), qbad)
        for keep, drop in ((v, u), (u, v)):
            for where in ("keep", "drop", "mid"):
                p = (self.V[keep] if where == "keep" else self.V[drop] if where == "drop"
                     else 0.5 * (self.V[u] + self.V[v])).copy()
                dev = max(float(np.linalg.norm(self.V[u] - p)), float(np.linalg.norm(self.V[v] - p)))
                newt, pars = [], []
                for f in O - sh:
                    newt.append([keep if x == drop else int(x) for x in self.F[f]])
                    pars.append(f)
                r = self._check(O, newt, pars, refs, {keep: p}, qbad, tol, dev)
                if r is None:
                    continue

                def apply(keep=keep, drop=drop, p=p, sh=sh, dev=dev):
                    for f in sh:
                        self.kill(f)
                    for f in list(self.vf[drop]):
                        self.F[f] = [keep if x == drop else x for x in self.F[f]]
                        self.vf[keep].add(f)
                    self.vf[drop] = set()
                    self.V[keep] = p
                    self.tgt[keep] = min(self.tgt[keep], self.tgt[drop])
                    self.mark(self.vf[keep])
                    self.moves["collapse"] += 1
                    self.maxmove = max(self.maxmove, dev)
                    return [keep]
                out.append((r[0], r[1], dev, apply, O, newt, {keep: p}))
        return out

    def oriented(self, f: int, a: int, b: int):
        t = self.F[f].tolist()
        for k in range(3):
            if t[k] == a and t[(k + 1) % 3] == b:
                return t[(k + 2) % 3]
        return None

    def cand_flip(self, f, a, b, qbad, tol) -> list:
        c = self.oriented(f, a, b)
        if c is None:
            a, b = b, a
            c = self.oriented(f, a, b)
        g = self._faces_with(a, b) - {f}
        if c is None or len(g) != 1:
            return []
        g0 = g.pop()
        d = self.oriented(g0, b, a)
        if d is None or d == c or d in self.nb(c) or any(self.isfrozen(x) for x in (a, b, c, d)):
            return []
        dev = _seg_seg(self.V[a], self.V[b], self.V[c], self.V[d])
        O = {f, g0}
        refs = self.good_normals(O | self.vf[a] | self.vf[b] | self.vf[c] | self.vf[d], qbad)
        newt = [[a, d, c], [d, b, c]]
        r = self._check(O, newt, [None, None], refs, {}, qbad, tol, dev)
        if r is None:
            return []

        def apply():
            self.kill(f)
            self.kill(g0)
            self.mark([self.add([a, d, c]), self.add([d, b, c])])
            self.moves["flip"] += 1
            self.maxmove = max(self.maxmove, dev)
            return [a, b, c, d]
        return [(r[0], r[1], dev, apply, O, newt, {})]

    def cand_cap(self, f, qbad, tol) -> list:
        t = self.F[f].tolist()
        P = [self.V[x] for x in t]
        cosang = []
        for k in range(3):
            u, w = P[(k + 1) % 3] - P[k], P[(k + 2) % 3] - P[k]
            cosang.append(float(u @ w) / max(float(np.linalg.norm(u) * np.linalg.norm(w)), 1e-300))
        k = int(np.argmin(cosang))
        c, a, b = t[k], t[(k + 1) % 3], t[(k + 2) % 3]
        if self.isfrozen(c):
            return []
        g = self._faces_with(a, b) - {f}
        if len(g) != 1:
            return []
        g0 = g.pop()
        d = self.oriented(g0, b, a)
        if d is None or d in self.nb(c) or any(self.isfrozen(x) for x in (a, b, d)):
            return []
        A, B, C = self.V[a], self.V[b], self.V[c]
        s = float((C - A) @ (B - A)) / max(float((B - A) @ (B - A)), 1e-300)
        if not 0.05 < s < 0.95:
            return []
        m_pos = A + s * (B - A)
        dev = float(np.linalg.norm(C - m_pos))
        O = self.vf[c] | {g0}
        refs = self.good_normals(O | self.vf[a] | self.vf[b] | self.vf[d], qbad)
        M = -1
        newt, pars = [], []
        for h in self.vf[c] - {f}:
            newt.append([M if x == c else int(x) for x in self.F[h]])
            pars.append(h)
        newt += [[b, M, d], [M, a, d]]
        pars += [None, None]
        r = self._check(O, newt, pars, refs, {M: m_pos}, qbad, tol, dev)
        if r is None:
            return []

        def apply():
            mid = self.nv
            self.nv += 1
            self.V[mid] = m_pos
            self.parent[mid] = (a, b)
            self.tgt[mid] = min(self.tgt[a], self.tgt[b])
            self.kill(f)
            self.kill(g0)
            for h in list(self.vf[c]):
                self.F[h] = [mid if x == c else x for x in self.F[h]]
                self.vf[mid].add(h)
            self.vf[c] = set()
            self.add([b, mid, d])
            self.add([mid, a, d])
            self.mark(self.vf[mid])
            self.moves["cap"] += 1
            self.maxmove = max(self.maxmove, dev)
            return [mid, a, b, d]
        return [(r[0], r[1], dev, apply, O, newt, {M: m_pos})]

    def kill(self, f: int) -> None:
        self.alive[f] = False
        for v in self.F[f]:
            self.vf[v].discard(f)

    def add(self, t) -> int:
        f = self.nf
        self.nf += 1
        self.F[f] = t
        self.alive[f] = True
        for v in t:
            self.vf[v].add(f)
        return f

    def _best(self, C: list):
        for c in sorted(C, key=lambda c: (-c[0], c[2])):
            if not self.crosses(c[4], c[5], c[6]):
                return c
            self.refused_crossing += 1
        return None

    def run(self, qbad: float, tol_abs: float, max_ops: int, deadline: float, lmax_share: float = LMAX_SHARE,
            loop=None) -> int:
        from meshpipeline.cad.alpha_wrap.mesh_ops import quality
        qa = quality(self.V, self.F[:self.nf])
        qa[~self.alive[:self.nf]] = 1.0
        heap = [(float(qa[i]), int(i)) for i in np.flatnonzero(qa < qbad)]
        heapq.heapify(heap)
        tried: set = set()
        ops = 0
        while heap and ops < max_ops and time.monotonic() < deadline and not self.full():
            if loop is not None and loop.tick():
                break                      # WATCH-1: stuck (never a clock) - the wall is judged as it is
            _qf, f = heapq.heappop(heap)
            if not self.alive[f]:
                continue
            qf = self.q(f)
            if qf >= qbad or (f, round(qf, 12)) in tried:
                continue
            tried.add((f, round(qf, 12)))
            t = self.F[f].tolist()
            P = [self.V[x] for x in t]
            lmax = max(float(np.linalg.norm(P[1] - P[0])), float(np.linalg.norm(P[2] - P[1])),
                       float(np.linalg.norm(P[0] - P[2])))
            tol = min(tol_abs, lmax_share * lmax)
            C: list = []
            for k in range(3):
                u, v = t[k], t[(k + 1) % 3]
                C += self.cand_collapse(u, v, qbad, tol)
                C += self.cand_flip(f, u, v, qbad, tol)
            C += self.cand_cap(f, qbad, tol)
            best = self._best([c for c in C if c[0] > c[1] + 1e-12])
            if best is None:
                continue
            touched = best[3]()
            ops += 1
            ring: set = set()
            for v in touched:
                for g in self.vf[v]:
                    ring.add(g)
                    for w in self.F[g]:
                        ring |= self.vf[w]
            for g in ring:
                qg = self.q(g)
                if qg < qbad:
                    heapq.heappush(heap, (qg, g))
        return ops

    def run_undersize(self, ratio: float, qbad: float, tol_abs: float, max_ops: int, deadline: float,
                      loop=None) -> int:
        F0 = self.F[:self.nf][self.alive[:self.nf]]
        E = np.unique(np.sort(np.vstack([F0[:, [0, 1]], F0[:, [1, 2]], F0[:, [2, 0]]]), axis=1), axis=0)
        r = np.linalg.norm(self.V[E[:, 1]] - self.V[E[:, 0]], axis=1) / np.minimum(self.tgt[E[:, 0]], self.tgt[E[:, 1]])
        heap = [(float(r[i]), int(E[i, 0]), int(E[i, 1])) for i in np.flatnonzero(r < ratio)]
        heapq.heapify(heap)
        ops = 0
        seen: set = set()
        while heap and ops < max_ops and time.monotonic() < deadline and not self.full():
            if loop is not None and loop.tick():
                break                      # WATCH-1: stuck (never a clock) - the wall is judged as it is
            _r, u, v = heapq.heappop(heap)
            if len(self.vf[u] & self.vf[v]) != 2:
                continue
            L = float(np.linalg.norm(self.V[u] - self.V[v]))
            rr = L / min(self.tgt[u], self.tgt[v])
            if rr >= ratio or (u, v, round(L, 12)) in seen:
                continue
            seen.add((u, v, round(L, 12)))
            C = [c for c in self.cand_collapse(u, v, qbad, min(tol_abs, 1.01 * L)) if c[0] >= min(qbad, c[1])]
            best = self._best(C)
            if best is None:
                continue
            keep = best[3]()[0]
            ops += 1
            self.moves["collapse"] -= 1
            self.moves["undersize"] += 1
            for w in self.nb(keep):
                L2 = float(np.linalg.norm(self.V[keep] - self.V[w]))
                r2 = L2 / min(self.tgt[keep], self.tgt[w])
                if r2 < ratio:
                    heapq.heappush(heap, (r2, keep, w))
        return ops

    def compact(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        fid = np.flatnonzero(self.alive[:self.nf])
        F = self.F[fid]
        used = np.unique(F)
        remap = -np.ones(self.nv, np.int64)
        remap[used] = np.arange(len(used))
        return self.V[used].copy(), remap[F], used


def checks(V: np.ndarray, F: np.ndarray, *, several: bool = False) -> dict:
    """The gate's facts: open / shared edges, pieces, enclosed volume, crossing triangles, quality. `several`
    (external flow): one or more pieces pass, each outward and none inside another; otherwise exactly one."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import open_and_shared, pieces, quality, volumes
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    op, sh = open_and_shared(F)
    lab = pieces(F, len(V))
    vol = volumes(V, F, lab)
    q = quality(V, F)
    from meshpipeline.cad.alpha_wrap.mend import crossings
    # (WALL-tmp11: with the triangles lying over another in its plane - the filler stops on them as on a crossing)
    c = crossings(V, F) if len(F) else wall_crossings(V, F)
    nested = nested_pieces(V, F, lab) if several and len(vol) > 1 else 0
    inward = int((vol <= 0).sum())
    count_ok = len(vol) == 1 or (several and len(vol) > 1 and nested == 0)
    # WALL-tmp37: a triangle folded flat onto its neighbour, or a needle - the filler stops on them as on a crossing,
    # and neither crossing test sees them (vehicle, 5 Dec: 7 places, the fill failed 3 of 3)
    from meshpipeline.cad.alpha_wrap import folds as FO
    fo = FO.census(V, F) if len(F) else {"flat_folds": 0, "needles": 0, "fold_spots": []}
    sound = op == 0 and sh == 0 and count_ok and inward == 0 and float(vol.sum()) > 0 and len(c) == 0
    return {
            # WALL-join1: closed, one way out, no crossing - only flat folds or needles may keep it from passing
            "sound_but_folds": bool(sound),"triangles": int(len(F)), "open_edges": op, "shared_edges": sh, "pieces": int(len(vol)),
            "inward_pieces": inward, "nested_pieces": nested,
            "volume_mm3": float(vol.sum()), "crossing_triangles": int(len(c)), "q_min": round(float(q.min()), 6),
            "slivers": int((q < QBAD).sum()), "flat_folds": int(fo["flat_folds"]), "needles": int(fo["needles"]),
            **({"fold_spots": fo["fold_spots"]} if fo["fold_spots"] else {}),
            "passes": op == 0 and sh == 0 and count_ok and inward == 0 and float(vol.sum()) > 0 and len(c) == 0
            and not fo["flat_folds"] and not fo["needles"]}


#: WALL-join1, ONE BAD SPOT NEVER ENDS THE RUN (the owner): a wall that is closed, faces one way and crosses nowhere but
#: holds flat folds or needles (WALL-tmp37) goes on with them placed and told - the outside wall stage
#: (stage._folds_handed_on) and the inside one (internal_mesh, inside.py: their rim clean INT-tmp5 and the fill's fold
#: mend LAD-cfd-tmp76 take them where they are). FOLDS_REFUSE = [True] restores the old refusal everywhere.
FOLDS_REFUSE = [False]


def only_folds(ck: dict) -> bool:
    """WALL-join1: the gate's verdict is held back by flat folds or needles alone (closed, one way out, no crossing)."""
    if not ck.get("sound_but_folds") or any(int(ck.get(k) or 0) for k in (
            "open_edges", "shared_edges", "crossing_triangles", "inward_pieces", "nested_pieces")):
        return False
    return int(ck.get("flat_folds") or 0) + int(ck.get("needles") or 0) > 0


def handed_on(ck: dict) -> bool:
    """WALL-join1: the wall goes on although the gate did not pass it (only folds or needles left, switch off)."""
    return not FOLDS_REFUSE[0] and not ck.get("passes") and only_folds(ck)


def crossing_spots(V: np.ndarray, F: np.ndarray, most: int = 20_000) -> list[list[float]]:
    """The centres (mm) of the wall's crossing triangles, at most `most` (LAD-cfd-tmp18: where the recovered edges are
    left off when the wall is made again)."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    c = wall_crossings(V, F)[: int(most)]
    return np.asarray(V, float)[np.asarray(F, np.int64)[c]].mean(axis=1).round(4).tolist()


def gate(V: np.ndarray, F: np.ndarray, *, tol: float, target: np.ndarray | None = None,
         seconds: float | None = None, several: bool = False,
         keep: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, dict]:
    """THE WALL GATE: (V, F, record) after the undersize pass (when `target`, the size per point, is given) and the
    sliver pass; record["checks"]["passes"] is the verdict. `tol`: the most the surface may move (mm). `keep`: points
    the gate never moves, merges or flips round (LAD-cfd-tmp14: a grounded wall's flat cap and its contact with the
    floor, which must stay exactly in the floor). `seconds`: the legacy clock only (the wall stage's clock tests,
    WATCHED off). Under the progress watch (WATCH-1, the wall line; INT-tmp48, the internal line - one watch decides) no
    clock ends the gate: its moves are bounded by counts and it is stopped only when the watch finds it stuck (then the
    wall is judged as it is, said: record["watch"], also record["stopped"]); with no `seconds` there is no clock at
    all."""
    from meshpipeline.cad.alpha_wrap import watched as WA
    from meshpipeline.cad.alpha_wrap.mesh_ops import quality
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    t0 = time.monotonic()
    loop = WA.Loop("the gate", every=256, plain=GATE_PLAIN) if WA.on() else None
    deadline = float("inf") if (loop is not None or seconds is None) else t0 + float(seconds)
    V0 = np.asarray(V, np.float64)
    F0 = np.asarray(F, np.int64)
    q0 = quality(V0, F0)
    rec: dict = {"rule": RULE, "tol_mm": float(tol), "qbad": QBAD, "undersize": UNDERSIZE if target is not None else None,
                 "before": {"triangles": int(len(F0)), "slivers": int((q0 < QBAD).sum()), "q_min": round(float(q0.min()), 6)},
                 "rounds": []}
    E = np.vstack([F0[:, [0, 1]], F0[:, [1, 2]], F0[:, [2, 0]]])
    frozen: set = set() if keep is None else {int(x) for x in np.asarray(keep).ravel()}
    n_bad = max(1, int((q0 < QBAD).sum()))
    Vn, Fn = V0, F0
    W = None
    for rnd in range(REDO_ROUNDS + 1):
        W = _Wall(V0, F0, frozen, target)
        # the slivers first: they are what breaks the layers (the undersize pass is the costlier one on a big wall -
        # the Camaro's took 70 minutes in the lab - and takes only the time left)
        ops = W.run(QBAD, tol, 30 * n_bad + 1000, deadline, loop=loop)
        W.cos_turn = RELAX_COS
        # the leftovers sit on sharp creases: they go only by chamfering the crease a little - up to RELAX_TOL x the
        # tolerance (2 x the wall's Hausdorff bound) and half the sliver's longest edge (lab: the 381-shell car passed
        # every check only with it; without, one face at skew 4.27)
        ops_r = W.run(QBAD, RELAX_TOL * tol, 30 * n_bad + 1000, deadline, lmax_share=RELAX_LMAX_SHARE,
                      loop=loop)
        W.cos_turn = COS_TURN
        ops_u = (W.run_undersize(UNDERSIZE, QBAD, tol, UNDERSIZE_MAX_OPS, deadline, loop=loop)
                 if target is not None else 0)
        Vn, Fn, used = W.compact()
        c = wall_crossings(Vn, Fn)
        rec["rounds"].append({"round": rnd, "undersize_ops": ops_u, "ops": ops, "relaxed_ops": ops_r,
                              "moves": dict(W.moves), "crossing_triangles": int(len(c)),
                              "refused_crossing": W.refused_crossing, "seconds": round(time.monotonic() - t0, 1)})
        if not len(c) or time.monotonic() >= deadline or (loop is not None and (loop.tick() or loop.verdict)):
            break
        if rnd >= 1 and len(c) >= int(rec["rounds"][-2]["crossing_triangles"]):
            # WALL-tmp21: a round that left no fewer crossings than the one before will not be helped by another -
            # they are the wall's own, for the mend (a count, not the clock: owner shape B, lab 5 Dec, ran all seven
            # rounds in 396 s on a wall whose crossings the gate did not make)
            rec["stopped_no_progress"] = rnd
            break
        bad = used[np.unique(Fn[c].ravel())]
        orig: set = set()
        for v in bad.tolist():
            orig.update(W.parent.get(v, (v,)))
        o = np.array(sorted(x for x in orig if x < len(V0)), np.int64)
        ring = np.unique(np.concatenate([o, E[np.isin(E[:, 0], o), 1], E[np.isin(E[:, 1], o), 0]]))
        frozen |= set(ring.tolist())
    if W is not None:
        rec["moves"] = dict(W.moves)
        rec["max_surface_move_mm"] = round(W.maxmove, 6)
    rec["timed_out"] = time.monotonic() >= deadline
    # WALL-tmp37: the last pass - every flat fold and needle left is mended where it is (the points the gate keeps are
    # never taken out); what cannot be is named by place in the checks below
    from meshpipeline.cad.alpha_wrap import folds as FO
    keep_n = (np.flatnonzero(np.isin(used, np.asarray(keep, np.int64).ravel())) if keep is not None and W is not None
              else None)
    if len(Fn) and FO.bad_triangles(Vn, Fn)[0].size:
        Vn, Fn, frec = FO.mend(Vn, Fn, keep=keep_n)
        frec.pop("kept_points", None)
        rec["folds"] = frec
    if loop is not None:
        loop.done()
        if loop.verdict is not None:
            rec["watch"] = loop.facts(then="so the wall was judged as it was")
            rec["stopped"] = rec["watch"]
    rec["checks"] = checks(Vn, Fn, several=several)
    if not rec["checks"]["passes"] and checks(V0, F0, several=several)["passes"]:
        # the pass never hands on a wall worse than the one it was given
        rec["undone"] = True
        Vn, Fn = V0, F0
        rec["checks"] = checks(Vn, Fn, several=several)
    rec["seconds"] = round(time.monotonic() - t0, 1)
    return Vn, Fn, rec


__all__ = ["crossing_spots", "QBAD", "RULE", "UNDERSIZE", "checks", "gate", "nested_pieces"]
