# Responsibility: INT-tmp5 - the rim clean of a wrapped internal wall: the sliver triangles the wall gate leaves where
# the wall meets an opening's lid are taken out by moves that keep every patch and every rim exactly where it is.
# Owns: the patch-aware edge collapse, rim slide, point move, edge flip and relabel; their checks; the record.
# Boundaries: a closed triangle wall in millimetres with one patch label per triangle; a rim point (on triangles of two
# patches) only ever slides along its own rim, a corner never moves; the caller judges the result with the wall gate's
# checks and keeps the wall it had when they get worse.
# Collaborates with: engines/bodyfit/internal_mesh.surface_from_wrap (the caller), cad/alpha_wrap/gate (QBAD, checks).
"""INT-tmp5: A CLEAN RING AT EVERY OPENING RIM.

The inside wrap's wall meets each opening's lid at a sharp crease. The remesh keeps the crease, and a wall point a few
hundredths of a millimetre from it leaves a flat wall triangle whose corner is nearly 180 degrees (lab: a 6.3 mm bore,
13 such triangles at its two rims, the worst of quality 0.0004; every fill and layer route then failed). The wall gate
cannot take them out: each of its moves near the crease is refused, as the new triangles touch the lid's.

Here each sliver is taken out by the best of
- an edge collapse that removes a point which is not on a rim (every triangle round it of one patch) onto a neighbour,
  moving it at most MOVE_SHARE of the wall size there;
- a rim point slid along its own rim onto the next rim point, when that rim segment is under RIM_SLIDE_SHARE of the
  wall size (the rim stays one curve between the same two patches; a corner of three patches never moves);
- a point that is not on a rim moved to the middle of its neighbours (a wall point folded flat into a lid's plane goes
  back onto the wall); and
- an edge flip between two triangles of one patch lying nearly in one plane (FLIP_COS),
kept only when no triangle turns more than TURN_COS (a sliver is held to the mean normal of the sound triangles round
it, as its own normal says little), the link condition holds (the wall stays a closed 2-manifold), and the worst
triangle made beats the worst one removed. A sliver with two edges on one lid, facing the lid's way, or a small island of
one patch inside another's outline joins that patch (no point moves).
"""
from __future__ import annotations

import numpy as np

RULE = "INT-tmp5"
#: a point removed by a collapse may move at most this share of the wall size there
MOVE_SHARE = 0.5
#: a rim point may slide along its rim onto the next rim point at most this share of the wall size there (a segment of
#: the rim far shorter than the wall size, which leaves a sliver whatever the rest does)
RIM_SLIDE_SHARE = 0.25
#: a triangle kept by a move may turn at most about 45 degrees
TURN_COS = 0.70
#: an edge is flipped only between two triangles of one patch whose normals are within about 25 degrees
FLIP_COS = 0.90
#: passes over the slivers left
PASSES = 6
#: a triangle under this quality is a sliver here: its own normal is not trusted (the gate's QBAD)
SLIVER_Q = 0.1
#: a patch island of at most this many triangles inside another patch's outline joins that patch
ISLAND_MAX = 8


def _q(p0: np.ndarray, p1: np.ndarray, p2: np.ndarray) -> float:
    """2 r_in / R_circ (1 for an equilateral triangle, 0 for a flat one)."""
    a, b, c = np.linalg.norm(p1 - p2), np.linalg.norm(p2 - p0), np.linalg.norm(p0 - p1)
    area = 0.5 * np.linalg.norm(np.cross(p1 - p0, p2 - p0))
    d = a * b * c * (a + b + c)
    return float(16.0 * area * area / d) if d > 0 else 0.0


def _n(p0: np.ndarray, p1: np.ndarray, p2: np.ndarray) -> np.ndarray:
    n = np.cross(p1 - p0, p2 - p0)
    s = float(np.linalg.norm(n))
    return n / s if s > 0 else n


class _Wall:
    def __init__(self, V: np.ndarray, F: np.ndarray, L: np.ndarray, size: np.ndarray, wall: int = 0):
        self.wall = int(wall)
        self.V = np.asarray(V, np.float64)
        self.F = [list(map(int, f)) for f in np.asarray(F, np.int64)]
        self.L = [int(x) for x in np.asarray(L)]
        self.alive = [True] * len(self.F)
        self.size = np.asarray(size, np.float64)
        self.vf: list[set[int]] = [set() for _ in range(len(self.V))]
        for i, f in enumerate(self.F):
            for v in f:
                self.vf[v].add(i)
        self.moves = {"collapse": 0, "flip": 0}
        self.refused: dict[str, int] = {}

    def _no(self, why: str) -> tuple[float, list] | None:
        self.refused[why] = self.refused.get(why, 0) + 1
        return None

    def q(self, f: list[int]) -> float:
        return _q(*self.V[f])

    def rim(self, v: int) -> bool:
        return len({self.L[i] for i in self.vf[v]}) > 1

    def nbrs(self, v: int) -> set[int]:
        return {w for i in self.vf[v] for w in self.F[i] if w != v}

    def edge_faces(self, a: int, b: int) -> list[int]:
        return sorted(self.vf[a] & self.vf[b])

    def sound_normal(self, u: int) -> np.ndarray:
        """The mean normal (area weighted) of the sound triangles round u - a sliver's own normal says little, and a
        sliver folded flat against a lid points the wrong way; all of them when none is sound."""
        fs = [i for i in self.vf[u] if self.q(self.F[i]) >= SLIVER_Q] or list(self.vf[u])
        s = np.sum([np.cross(*(self.V[self.F[i][1:]] - self.V[self.F[i][0]])) for i in fs], axis=0)
        return s / max(float(np.linalg.norm(s)), 1e-300)

    # -- move u to the middle of its neighbours ---------------------------------------------------------------------
    def try_move(self, u: int) -> tuple[float, list] | None:
        if self.rim(u):
            return self._no("rim point")
        nb = sorted(self.nbrs(u))
        p = self.V[nb].mean(axis=0)
        if np.linalg.norm(p - self.V[u]) > MOVE_SHARE * float(self.size[u]):
            return self._no("too far")
        ref = self.sound_normal(u)
        worst_old = min(self.q(self.F[i]) for i in self.vf[u])
        worst_new = 1.0
        for i in self.vf[u]:
            P = self.V[self.F[i]].copy()
            P[self.F[i].index(u)] = p
            n1 = _n(*P)
            r = ref if self.q(self.F[i]) < SLIVER_Q else _n(*self.V[self.F[i]])
            if float(r @ n1) < TURN_COS:
                return self._no("turn")
            worst_new = min(worst_new, _q(*P))
        if worst_new <= worst_old:
            return self._no("no better")
        return worst_new, ["move", u, p]

    # -- collapse u onto v -------------------------------------------------------------------------------------
    def try_collapse(self, u: int, v: int) -> tuple[float, list] | None:
        if self.rim(u):
            # a rim point may only slide along its own rim onto the next one (the rim stays one curve between the
            # same two patches, a segment shorter): never off it, never at a corner of three patches
            ef = self.edge_faces(u, v)
            labs_u = {self.L[i] for i in self.vf[u]}
            if (len(labs_u) != 2 or labs_u != {self.L[i] for i in self.vf[v]} or len(ef) != 2
                    or self.L[ef[0]] == self.L[ef[1]]
                    or np.linalg.norm(self.V[u] - self.V[v]) > RIM_SLIDE_SHARE * float(self.size[u])):
                return self._no("rim point")
        if np.linalg.norm(self.V[u] - self.V[v]) > MOVE_SHARE * float(self.size[u]):
            return self._no("too far")
        gone = self.edge_faces(u, v)
        if len(gone) != 2:
            return self._no("not two faces")
        opp = {w for i in gone for w in self.F[i] if w not in (u, v)}
        if self.nbrs(u) & self.nbrs(v) != opp:
            return self._no("link")
        worst_old = min(self.q(self.F[i]) for i in self.vf[u])
        worst_new = 1.0
        new = []
        star = self.sound_normal(u)
        for i in self.vf[u] - set(gone):
            f = self.F[i]
            g = [v if w == u else w for w in f]
            n0, n1 = _n(*self.V[f]), _n(*self.V[g])
            ref = star if self.q(f) < SLIVER_Q else n0
            if float(ref @ n1) < TURN_COS:
                return self._no("turn")
            qq = self.q(g)
            worst_new = min(worst_new, qq)
            new.append((i, g))
        if worst_new <= worst_old:
            return self._no("no better")
        return worst_new, ["collapse", u, v, gone, new]

    # -- flip the edge a-b -------------------------------------------------------------------------------------
    def try_flip(self, a: int, b: int) -> tuple[float, list] | None:
        fs = self.edge_faces(a, b)
        if len(fs) != 2 or self.L[fs[0]] != self.L[fs[1]]:
            return None
        f1, f2 = self.F[fs[0]], self.F[fs[1]]
        # orient: f1 holds a -> b, f2 holds b -> a
        k = f1.index(a)
        if f1[(k + 1) % 3] != b:
            f1, f2 = f2, f1
            fs = fs[::-1]
            k = f1.index(a)
            if f1[(k + 1) % 3] != b:
                return None
        c = f1[(k + 2) % 3]
        j = f2.index(b)
        if f2[(j + 1) % 3] != a:
            return None
        d = f2[(j + 2) % 3]
        if c == d or d in self.nbrs(c):
            return None
        n1, n2 = _n(*self.V[f1]), _n(*self.V[f2])
        if float(n1 @ n2) < FLIP_COS:
            return None
        t1, t2 = [a, d, c], [d, b, c]
        for t in (t1, t2):
            nt = _n(*self.V[t])
            if float(nt @ n1) < TURN_COS or float(nt @ n2) < TURN_COS:
                return None
        worst_old = min(self.q(f1), self.q(f2))
        worst_new = min(self.q(t1), self.q(t2))
        if worst_new <= worst_old:
            return None
        return worst_new, ["flip", fs, t1, t2]

    def apply(self, mv: list) -> None:
        if mv[0] == "collapse":
            _, u, v, gone, new = mv
            for i in gone:
                self.alive[i] = False
                for w in self.F[i]:
                    self.vf[w].discard(i)
            for i, g in new:
                self.F[i] = g
                self.vf[v].add(i)
            self.vf[u] = set()
            self.moves["collapse"] += 1
        elif mv[0] == "move":
            _, u, p = mv
            self.V[u] = p
            self.moves["move"] = self.moves.get("move", 0) + 1
        else:
            _, fs, t1, t2 = mv
            for i, t in zip(fs, (t1, t2), strict=True):
                for w in self.F[i]:
                    self.vf[w].discard(i)
                self.F[i] = t
                for w in t:
                    self.vf[w].add(i)
            self.moves["flip"] += 1

    def relabel(self, i: int) -> bool:
        """A wall sliver with two of its edges on one lid, facing the lid's way (a notch of the wall in the lid's
        outline), joins that lid: no point moves, and the rim runs straight past it. A lid's triangle never leaves it."""
        f = self.F[i]
        if self.L[i] != self.wall:
            return False
        other = []
        for k in range(3):
            fs = [j for j in self.edge_faces(f[k], f[(k + 1) % 3]) if j != i]
            other.append(self.L[fs[0]] if len(fs) == 1 else None)
        n_i = _n(*self.V[f])
        for p in {x for x in other if x is not None and x != self.L[i]}:
            nbr = [j for k in range(3) for j in self.edge_faces(f[k], f[(k + 1) % 3]) if j != i and self.L[j] == p]
            # a triangle folded back over the lid (facing the other way) is not part of it
            if other.count(p) >= 2 and all(float(n_i @ _n(*self.V[self.F[j]])) > 0.0 for j in nbr):
                self.L[i] = p
                self.moves["relabel"] = self.moves.get("relabel", 0) + 1
                return True
        # an island: a few triangles of one patch whose whole outline borders one other patch (a fan of wall slivers
        # round a point inside a lid's outline) are that patch's
        lab, group, todo, outline = self.L[i], {i}, [i], set()
        while todo and len(group) <= ISLAND_MAX:
            j = todo.pop()
            g = self.F[j]
            for k in range(3):
                for m in self.edge_faces(g[k], g[(k + 1) % 3]):
                    if m == j:
                        continue
                    if self.L[m] == lab:
                        if m not in group:
                            group.add(m)
                            todo.append(m)
                    else:
                        outline.add(self.L[m])
        if len(group) <= ISLAND_MAX and len(outline) == 1:
            p = outline.pop()
            for j in group:
                self.L[j] = p
            self.moves["relabel"] = self.moves.get("relabel", 0) + len(group)
            return True
        return False

    def best_move(self, i: int) -> list | None:
        f = self.F[i]
        best: tuple[float, list] | None = None
        for k in range(3):
            a, b = f[k], f[(k + 1) % 3]
            for got in (self.try_collapse(a, b), self.try_collapse(b, a), self.try_flip(a, b), self.try_move(a)):
                if got is not None and (best is None or got[0] > best[0]):
                    best = got
        return None if best is None else best[1]

    def result(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        keep = [i for i, a in enumerate(self.alive) if a]
        F = np.asarray([self.F[i] for i in keep], np.int64).reshape(-1, 3)
        L = np.asarray([self.L[i] for i in keep], np.int64)
        used = np.unique(F.ravel())
        remap = np.full(len(self.V), -1, np.int64)
        remap[used] = np.arange(len(used))
        return self.V[used], remap[F], L


def clean(V: np.ndarray, F: np.ndarray, L: np.ndarray, size: np.ndarray, *, qbad: float, wall: int = 0
          ) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """INT-tmp5: (V, F, L, record) with the slivers (quality under `qbad`) taken out where a move allows; `size` is the
    wall size wanted at each point (mm); `wall` the wall's patch label (only wall triangles ever change patch). A rim
    point only slides along its own rim."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import quality
    q0 = quality(np.asarray(V, np.float64), np.asarray(F, np.int64))
    rec: dict = {"rule": RULE, "slivers_before": int((q0 < qbad).sum())}
    if not rec["slivers_before"]:
        rec.update(moves={"collapse": 0, "flip": 0}, slivers_after=0)
        return V, F, L, rec
    W = _Wall(V, F, L, size, wall)
    look = {int(i) for i in np.where(q0 < qbad)[0]}
    for _ in range(PASSES):
        bad = sorted((W.q(W.F[i]), i) for i in look if W.alive[i] and W.q(W.F[i]) < qbad)
        look = set()
        done = 0
        for _qq, i in bad:
            if not W.alive[i] or W.q(W.F[i]) >= qbad:
                continue
            if W.relabel(i):
                done += 1
                look |= {j for w in W.F[i] for j in W.vf[w]}
            mv = W.best_move(i)
            if mv is None:
                look.add(i)
                continue
            W.apply(mv)
            done += 1
            # the triangles the move touched are looked at again
            touched: list[int] = ([int(mv[2])] if mv[0] == "collapse" else [int(mv[1])] if mv[0] == "move"
                                  else sorted({int(w) for t in mv[2:] for w in t}))
            for w in touched:
                look |= W.vf[w]
        if not done:
            break
    V2, F2, L2 = W.result()
    rec["moves"] = dict(W.moves)
    rec["refused"] = dict(W.refused)
    qs = quality(V2, F2) if len(F2) else np.ones(0)
    rec["slivers_after"] = int((qs < qbad).sum())
    rec["q_min_after"] = round(float(qs.min()), 6) if len(qs) else None
    return V2, F2, L2, rec


__all__ = ["FLIP_COS", "ISLAND_MAX", "MOVE_SHARE", "PASSES", "RIM_SLIDE_SHARE", "RULE", "SLIVER_Q", "TURN_COS", "clean"]
