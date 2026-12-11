# Responsibility: a flat plate (one face of a shell, laid flat) meshed DIRECTLY in sections, from nothing but its
# outline, its holes and the cell size h - general rules only, nothing here knows the part:
#   1. rows round every big hole (bore) - right through to the outline where the outline runs round the bore, else a
#      few rows; a bore inside a wide area is boxed like a hole instead;
#   2. a straight grid at every square-ish corner of the outline (rows along the two edges that meet there); a wide
#      area with no corner gets a grid on its nearest edge; a grid row that lands on the outline is the outline's row;
#   3. every hole (round, slot, any size) in a box of the rows it lies in, with ONE ring whose outer edge follows the
#      hole; two holes close together get thinner round rings with a row between, or share an edge;
#   4. the row between a section's stepped side and the outline zipped up as quads; what is left between sections
#      joined by one row, a triangle only where a row has to end;
#   5. the result's own verdict: "ok", or "keep the first mesh: <why>" - the caller swaps a face only on "ok".
# conform() then fits the built plate to loops whose nodes are shared with neighbouring faces (their nodes kept
# exactly: a node too few or too many costs one triangle there).
from __future__ import annotations

import os

import numpy as np
from scipy.spatial import cKDTree

#: the step on (0: every face keeps the first mesh's cells, and the washers step's)
PLATE_BUILD = os.environ.get("HEXERA_SHELL_PLATE_BUILD", "1") != "0"
#: a face is flat when no node of it is further than this many cells from its plane
FLAT_CELLS = 0.05
#: a built face is taken when it has no more triangles than the first mesh had there, plus this share of its cells
TRI_ROOM = 0.01
#: a plate is not "ok" with more than this share of its quads skewed (an angle outside 45-135 degrees) ...
SKEW_SHARE = 0.06
#: ... or more than this share of its edges under half or over one and a half times the size asked (ring cells apart:
#: they are small by design) ...
SIZE_SHARE = 0.08
#: ... or more than this share of its ring cells with an angle outside 30-150 degrees
RING_SKEW_SHARE = 0.25
#: a face with more cells than this is left as it is
PLATE_MAX = 6000
#: the row between a grid's stepped side and the outline zipped up as quads (0: one node per h and a free fill)
ZIP = os.environ.get("HEXERA_SHELL_PLATE_ZIP", "1") != "0"
#: half-cell triangles in a grid's steps (only without the zip)
NOTCH = not ZIP
#: two triangles up to this many cells apart become quads (one walks through the cells between); -1: off
WALK_BETWEEN = 2
#: ... when no corner of the new quads is further than this from square (degrees)
WALK_DEV = 50.0


class _Poly:
    """A closed polygon: which points lie inside it (even-odd)."""

    def __init__(self, V):
        self.V = np.asarray(V, dtype=float)

    def contains_points(self, F) -> np.ndarray:
        F = np.atleast_2d(np.asarray(F, dtype=float))
        A, B = self.V, np.roll(self.V, -1, axis=0)
        out = np.zeros(len(F), dtype=bool)
        for s in range(0, len(F), 4000):
            G = F[s:s + 4000]
            y = G[:, 1][:, None]
            cross = (A[None, :, 1] > y) != (B[None, :, 1] > y)
            dy = np.where(np.abs(B[:, 1] - A[:, 1]) < 1e-300, 1e-300, B[:, 1] - A[:, 1])
            xi = A[None, :, 0] + (y - A[None, :, 1]) * (B[:, 0] - A[:, 0])[None, :] / dy[None, :]
            out[s:s + 4000] = (np.sum(cross & (G[:, 0][:, None] < xi), axis=1) % 2) == 1
        return out

    def contains_point(self, p) -> bool:
        return bool(self.contains_points(np.asarray(p, dtype=float)[None, :])[0])


def build_plate(U, loops, h: float, keep=()) -> dict:
    """The plate built (see _build_plate) with its corner grids turning along an edge that bends gently and, where a
    grid did turn and the plate is not clean, once more with straight grids only: a turning grid suits a strip that
    bends, a straight one a wide panel. The better plate is returned - verdict ok first, then fewer triangles, then
    fewer skewed cells."""
    def rank(r):
        st = r["stats"]
        return (st["verdict"] != "ok", st["triangles"], st.get("skewed_pct_outside_rings", 0.0))

    first = err = None
    try:
        first = _build_plate(U, loops, h, keep, True)
    except Exception as exc:  # noqa: BLE001 - the straight build below may still stand
        err = exc
    if first is not None and (not first["turned"] or rank(first) == (False, 0, 0.0)):
        return first
    try:
        second = _build_plate(U, loops, h, keep, False)
    except Exception:  # noqa: BLE001
        if first is None:
            raise
        return first
    if first is None:
        second["said"].append(f"the turning grids failed ({type(err).__name__}): straight grids only")
        return second
    best, other = (first, second) if rank(first) <= rank(second) else (second, first)
    best["said"].append(("grids turning with the bending edge" if best is first else "straight grids") + " kept: "
                        f"{best['stats']['triangles']} triangles against {other['stats']['triangles']} the other way")
    return best


def _build_plate(U, loops, h: float, keep=(), turn: bool = True) -> dict:
    """The plate with outline loops[0] and holes loops[1:] (node rows of U, any direction) built at cell size h.
    turn: a corner grid may turn with an edge that bends gently (else every grid is straight).
    keep: the loops (indices into loops) whose nodes are shared with a neighbouring face - the plate is built ON those
    nodes (a grid's edge row is the outline's own nodes, a line from a bore ends on one) and comes back conform()ed.
    Returns {"P": (n, 2) points, "cells": node lists (3 or 4, counter-clockwise), "tags": each cell's section
    ("band", "grid", "ring", "join"), "fixed": nodes on the outline or a hole's rim, "outline": [(arclength, node)],
    "rims": edges on a hole's rim, "stats": numbers and the verdict, "said": what was done, in words}."""
    U = np.asarray(U, dtype=float)
    loops = [np.asarray(lp, dtype=int) for lp in loops]
    h = float(h)
    kept = {int(k_) for k_ in keep}
    KEEP0 = 0 in kept
    turned: list[bool] = []

    def area(Q):
        Q = np.asarray(Q)
        return 0.5 * float(np.sum(Q[:, 0] * np.roll(Q[:, 1], -1) - np.roll(Q[:, 0], -1) * Q[:, 1]))


    def ccw(Q):
        return Q if area(Q) > 0 else Q[::-1]


    O = ccw(U[loops[0]])
    n_o = len(O)
    def perim(Q):
        return float(np.sum(np.linalg.norm(np.roll(Q, -1, axis=0) - Q, axis=1)))


    def as_hole(Q, mr=1):
        """A hole to be boxed: its loop, centre, half its short width, half its long width, rows round it."""
        c_ = Q.mean(axis=0)
        rr = np.linalg.norm(Q - c_, axis=1)
        if rr.std() < 0.04 * rr.mean():
            t_ = np.arange(64) * 2 * np.pi / 64
            Q = c_ + rr.mean() * np.stack([np.cos(t_), np.sin(t_)], axis=1)
            rr = np.full(64, rr.mean())
        return {"Q": Q, "c": c_, "rs": float(rr.min()), "rb": float(rr.max()), "mr": mr, "per": perim(Q)}


    all_loops = [ccw(U[lp]) for lp in loops[1:]]
    bores = [Q for Q in all_loops if perim(Q) >= 20 * h]
    bore_kept = [j_ + 1 in kept for j_, Q in enumerate(all_loops) if perim(Q) >= 20 * h]
    small = [as_hole(Q) for Q in all_loops if perim(Q) < 20 * h]
    washers = [(H_["c"], H_["rb"]) for H_ in small]
    seg = np.linalg.norm(np.roll(O, -1, axis=0) - O, axis=1)
    Sv = np.concatenate([[0.0], np.cumsum(seg)])
    Lt = float(Sv[-1])
    opath = _Poly(O)


    def pt_at(S):
        S = S % Lt
        k = min(int(np.searchsorted(Sv, S, side="right")) - 1, n_o - 1)
        return O[k] + (S - Sv[k]) / seg[k] * (O[(k + 1) % n_o] - O[k])


    gtaken: dict = {}                                                 # (outline node -> the plate's node on it)

    def gk(S):
        """The outline's own node nearest the place S along it."""
        S = S % Lt
        k = int(np.searchsorted(Sv, S))
        return min(((k - 1) % n_o, k % n_o), key=lambda q_: abs((float(Sv[q_]) - S + Lt / 2) % Lt - Lt / 2))

    def on_line(Q, F):
        """The nearest places on the closed line Q to the points F: (the places, their arclength along Q)."""
        E = np.roll(Q, -1, axis=0) - Q
        sg = np.linalg.norm(E, axis=1)
        cs = np.concatenate([[0.0], np.cumsum(sg)])
        out, S = np.zeros((len(F), 2)), np.zeros(len(F))
        for q_, p in enumerate(F):
            f = np.clip(np.sum((p - Q) * E, axis=1) / np.maximum(sg * sg, 1e-18), 0, 1)
            C = Q + f[:, None] * E
            k_ = int(np.argmin(np.linalg.norm(p - C, axis=1)))
            out[q_], S[q_] = C[k_], cs[k_] + f[k_] * sg[k_]
        return out, S

    def dist_poly(F, Q):
        """Distance of points F to the closed line Q."""
        F = np.atleast_2d(F)
        E = np.roll(Q, -1, axis=0) - Q
        L2 = np.maximum(np.sum(E * E, axis=1), 1e-18)
        out = np.empty(len(F))
        for s in range(0, len(F), 2000):
            G = F[s:s + 2000]
            f = np.clip(np.einsum("pkj,kj->pk", G[:, None, :] - Q[None, :, :], E) / L2, 0, 1)
            out[s:s + 2000] = np.min(np.linalg.norm(G[:, None, :] - Q[None, :, :] - f[:, :, None] * E[None, :, :], axis=2), axis=1)
        return out


    def nearest_S(p):
        E = np.roll(O, -1, axis=0) - O
        f = np.clip(np.sum((p - O) * E, axis=1) / np.maximum(np.sum(E * E, axis=1), 1e-18), 0, 1)
        k = int(np.argmin(np.linalg.norm(p - O - f[:, None] * E, axis=1)))
        return float(Sv[k] + f[k] * seg[k])


    def ray(p, u):
        e = np.roll(O, -1, axis=0) - O
        w_ = O - p
        den = u[0] * e[:, 1] - u[1] * e[:, 0]
        den = np.where(np.abs(den) < 1e-12, 1e-12, den)
        t = (w_[:, 0] * e[:, 1] - w_[:, 1] * e[:, 0]) / den
        s = (w_[:, 0] * u[1] - w_[:, 1] * u[0]) / den
        ok = (t > 1e-6) & (s >= -1e-9) & (s <= 1 + 1e-9)
        k = int(np.argmin(np.where(ok, t, 1e18)))
        return float(t[k]), float(Sv[k] + s[k] * seg[k])


    def turn_at(k, m):
        a, b = O[k] - O[(k - m) % n_o], O[(k + m) % n_o] - O[k]
        return float(np.degrees(np.arctan2(a[0] * b[1] - a[1] * b[0], a @ b)))


    tw = np.asarray([turn_at(k, 2) for k in range(n_o)])
    corners = [k for k in range(n_o) if abs(tw[k]) > 35 and abs(tw[k]) >= max(abs(tw[(k + m) % n_o]) for m in (-3, -2, -1, 1, 2, 3))]
    corners = sorted({max(((k + m) % n_o for m in (-2, -1, 0, 1, 2)), key=lambda q: abs(turn_at(q, 1))) for k in corners})
    cS = [float(Sv[k]) for k in corners]


    def sdiff(a, b):
        """Signed arclength from b to a, the short way."""
        return (a - b + Lt / 2) % Lt - Lt / 2


    # ---- the mesh being built --------------------------------------------------------------------------------------------
    P: list = []
    fixed: set = set()
    cells: list = []                                                  # node lists (3 or 4), or None when taken out
    ctag: list = []
    cell_of: dict = {}
    out_reg: list = []                                                # (arclength, node) of nodes on the outline
    linked: set = set()                                               # edges that lie along the outline
    real_bnd: set = set()                                             # edges on a hole's rim


    def new(p, fix=False):
        P.append(np.asarray(p, dtype=float).copy())
        if fix:
            fixed.add(len(P) - 1)
        return len(P) - 1


    def add_cell(ids, tg, key=None):
        ids = [int(v) for v in ids]
        if area([P[v] for v in ids]) < 0:
            ids = ids[::-1]
        cells.append(ids)
        ctag.append(tg)
        if key is not None:
            cell_of[key] = len(cells) - 1


    # ---- 1. rows round every bore ----------------------------------------------------------------------------------------
    def runs_round(w, R):
        """Rows (a count) when the outline follows the bore at one width for a quarter turn or more, else 0."""
        close = w[w <= 1.2 * R]
        if len(close) < 0.25 * len(w):
            return 0
        ref = float(np.median(close))
        m = np.abs(w - ref) <= 0.12 * ref
        best = cur = 0
        for v in np.concatenate([m, m]):
            cur = cur + 1 if v else 0
            best = max(best, cur)
        return max(2, int(round(ref / h))) if min(best, len(w)) >= 0.25 * len(w) else 0


    def replan(Q):
        N = len(Q)
        t = np.roll(Q, -1, axis=0) - np.roll(Q, 1, axis=0)
        t /= np.linalg.norm(t, axis=1)[:, None]
        nrm = np.stack([t[:, 1], -t[:, 0]], axis=1)
        w = np.asarray([ray(Q[i], nrm[i])[0] for i in range(N)])
        K = max(range(2, 13), key=lambda k_: (int(np.sum(np.abs(w - k_ * h) <= 0.25 * k_ * h)), k_))
        sg = np.linalg.norm(np.roll(Q, -1, axis=0) - Q, axis=1)
        per = float(sg.sum())
        R = per / (2 * np.pi)
        if w.max() <= 1.2 * R and w.max() <= 1.35 * w.min():
            D = float(np.median(w))
        elif runs_round(w, R):
            D = runs_round(w, R) * h
        else:
            D = min(K, max(2, int(0.5 * R / h / 1.3))) * h
        Nn = max(N, min(int(round(2 * np.pi * (R + 0.5 * D) / h)), int(per / (0.65 * h))))
        cs = np.concatenate([[0.0], np.cumsum(sg)])
        out = []
        for x in np.arange(Nn) * per / Nn:
            k_ = min(int(np.searchsorted(cs, x, side="right")) - 1, N - 1)
            out.append(Q[k_] + (x - cs[k_]) / sg[k_] * (Q[(k_ + 1) % N] - Q[k_]))
        return np.asarray(out)


    bands = []
    bigs = []                                                         # (centre, radius, box cells a side, rows, outer radius)
    said = []
    bores_raw = list(bores)
    bores = [Q if bore_kept[bi] else replan(Q) for bi, Q in enumerate(bores)]
    def depth(Q, fit):
        """A bore's lines: their directions, where each meets the outline, the rows (K) and which lines reach the
        outline. fit: {line: the outline node it ends on}."""
        N = len(Q)
        t = np.roll(Q, -1, axis=0) - np.roll(Q, 1, axis=0)
        t /= np.linalg.norm(t, axis=1)[:, None]
        nrm = np.stack([t[:, 1], -t[:, 0]], axis=1)
        hit = [ray(Q[i], nrm[i]) for i in range(N)]
        w = np.asarray([a for a, _b in hit])
        HS = np.asarray([b for _a, b in hit])
        for i, kq in fit.items():
            w[i], HS[i] = float(np.linalg.norm(O[kq] - Q[i])), float(Sv[kq])
        K = max(range(2, 13), key=lambda k_: (int(np.sum(np.abs(w - k_ * h) <= 0.25 * k_ * h)), k_))
        if int(np.sum(np.abs(w - K * h) <= 0.25 * K * h)) < 3:
            K = int(np.clip(round(float(np.min(w)) / h), 2, 5))
        R_eff = float(np.sum(np.linalg.norm(np.roll(Q, -1, axis=0) - Q, axis=1))) / (2 * np.pi)
        ringlike = bool(w.max() <= 1.2 * R_eff and w.max() <= 1.35 * w.min())
        if ringlike:
            K = max(2, int(round(float(np.median(w)) / h)))
        elif runs_round(w, R_eff):
            K = runs_round(w, R_eff)
        else:
            K = min(K, max(2, int(0.5 * R_eff / h / 1.3)))
        through = w <= 1.3 * K * h
        through[list(fit)] = True
        return t, nrm, w, HS, K, R_eff, ringlike, through

    def fit_lines(Qraw, Q, through, T):
        """The outline's nodes are given, the bore's are ours: along each stretch where the lines reach the outline,
        ONE line from each outline node there straight to the bore, so no row has to end at the outline. Returns the
        bore's points again and {line: outline node}; a stretch whose cells at the bore would be under 0.4 h wide
        (or that folds back) keeps its own lines."""
        per_ = perim(Qraw)
        sgr = np.linalg.norm(np.roll(Qraw, -1, axis=0) - Qraw, axis=1)
        csr = np.concatenate([[0.0], np.cumsum(sgr)])

        def at_len(x):
            x = x % per_
            k_ = min(int(np.searchsorted(csr, x, side="right")) - 1, len(Qraw) - 1)
            return Qraw[k_] + (x - csr[k_]) / sgr[k_] * (Qraw[(k_ + 1) % len(Qraw)] - Qraw[k_])

        Qm, Sm = on_line(Qraw, O)
        wm = np.linalg.norm(O - Qm, axis=1)
        _qq, Sq = on_line(Qraw, Q)
        gapq = np.abs((Sm[:, None] - Sq[None, :] + per_ / 2) % per_ - per_ / 2)
        reach = (wm <= 1.3 * T) & through[np.argmin(gapq, axis=1)]
        if not reach.any():
            return Q, {}
        runs = []
        if reach.all():
            runs.append((list(range(n_o)), True))
        else:
            k0 = next(k_ for k_ in range(n_o) if reach[k_] and not reach[k_ - 1])
            cur: list = []
            for m in range(n_o + 1):
                k_ = (k0 + m) % n_o
                if reach[k_] and m < n_o:
                    cur.append(k_)
                elif cur:
                    runs.append((cur, False))
                    cur = []
        fitted = []                                                   # (arclength on the bore, outline node)
        spans = []
        for run, closed in runs:
            if len(run) < 3:
                continue
            a = [float(Sm[run[0]])]
            bad = False
            for k1, k2 in zip(run[:-1], run[1:]):
                st_ = float((Sm[k2] - Sm[k1]) % per_)
                bad |= st_ > 0.5 * per_
                a.append(a[-1] + (0.0 if st_ > 0.5 * per_ else st_))
            a = np.asarray(a)
            if closed:
                st_ = np.diff(np.concatenate([a, [a[0] + per_]]))
                bad |= bool((st_ < 0).any())
                for _ in range(12):
                    st_ = 0.25 * np.roll(st_, 1) + 0.5 * st_ + 0.25 * np.roll(st_, -1)
                a = a[0] + np.concatenate([[0.0], np.cumsum(st_)[:-1]])
                lo_ = float(st_.min())
            else:
                for _ in range(12):
                    a[1:-1] = 0.25 * a[:-2] + 0.5 * a[1:-1] + 0.25 * a[2:]
                lo_ = float(np.diff(a).min())
            if bad or lo_ < 0.4 * h or a[-1] - a[0] > per_:
                continue
            fitted += [(float(x), int(k_)) for x, k_ in zip(a, run)]
            spans.append((float(a[0]), float(a[-1]) if not closed else float(a[0]) + per_))
        if not fitted:
            return Q, {}
        pad = 0.6 * per_ / len(Q)
        rows = [(x % per_, k_) for x, k_ in fitted]
        for x in Sq.tolist():
            if not any((x - (a0 - pad)) % per_ <= (a1 - a0) + 2 * pad for a0, a1 in spans):
                rows.append((x % per_, -1))
        rows.sort()
        return np.asarray([at_len(x) for x, _k in rows]), {i: k_ for i, (_x, k_) in enumerate(rows) if k_ >= 0}

    for bi, Q in enumerate(bores):
        fit: dict = {}
        t, nrm, w, HS, K, R_eff, ringlike, through = depth(Q, fit)
        if KEEP0 and not bore_kept[bi] and through.any():
            Qf, fit_f = fit_lines(bores_raw[bi], Q, through, K * h)
            if fit_f:
                Q, fit = Qf, fit_f
                t, nrm, w, HS, K, R_eff, ringlike, through = depth(Q, fit)
        N = len(Q)
        T = K * h
        if not ringlike and not through.any():
            m_ = int(np.clip(int(0.3 * R_eff / h), 1, 3))
            if float(dist_poly(Q, O).min()) >= m_ * h + 2.0 * h:
                bigs.append(as_hole(Q, m_))
                said.append(f"bore {bi}: inside a wide area - boxed with {m_} row(s)")
                continue
        T = min(K, max(2, int(0.3 * R_eff / h))) * h if not ringlike else T
        top = np.where(through, w, T)
        # free-topped rows: ONE depth along each stretch (a tidy joining line), 2 clear cells short of any bolt hole's box
        lim = np.full(N, float(T))
        for hc_, rh_ in washers:
            along = np.einsum("ij,ij->i", hc_ - Q, t)
            out_ = np.einsum("ij,ij->i", hc_ - Q, nrm)
            reach = max(1.7 * rh_, rh_ + 0.4 * h) + 3.6 * h
            near = ~through & (np.abs(along) < reach) & (out_ > 0)
            lim = np.where(near, np.minimum(lim, out_ - reach), lim)
        if (~through).any():
            lab = np.cumsum(through != np.roll(through, 1))
            lab[lab == lab.max()] = lab[0] if through[0] == through[-1] else lab.max()
            for g_ in set(lab[~through]):
                m_ = (lab == g_) & ~through
                top[m_] = max(2 * h, float(lim[m_].min()))
        for _ in range(N):
            nb_top = np.maximum(np.roll(top, 1), np.roll(top, -1)) - 0.5 * h
            top = np.where(through, top, np.maximum(top, np.minimum(nb_top, 1.3 * K * h)))
        k = np.zeros(N, dtype=int)
        i_s = int(np.argmin(top))
        cur = max(1, int(round(top[i_s] / h)))
        for st in range(2 * N):
            i = (i_s + st) % N
            if not 0.78 * h <= top[i] / cur <= 1.28 * h:
                cur = max(1, int(round(top[i] / h)))
            k[i] = cur
        for _ in range(N):
            k = np.minimum(k, np.minimum(np.roll(k, 1), np.roll(k, -1)) + 1)
        TP = Q + nrm * top[:, None]
        own: dict = {kq: i for i, kq in fit.items()}
        for i, kq in fit.items():
            TP[i] = O[kq]
        for Sc, kc_ in zip(cS, corners):                               # (an outline corner between two lines: one takes it)
            dd = np.abs([sdiff(Sc, s_) for s_ in HS])
            i = int(np.argmin(np.where(through, dd, 1e18)))
            if i not in fit and kc_ not in own and through[i] and dd[i] < 0.75 * h and np.linalg.norm(O[kc_] - TP[i]) < 0.75 * h:
                TP[i], HS[i] = O[kc_], Sc
                own[kc_] = i
        if KEEP0:                                                      # (a line that reaches the outline ends ON a node of it)
            for i in np.nonzero(through)[0].tolist():
                kq = gk(float(HS[i]))
                if i in own.values() or kq in own or kq in gtaken or np.linalg.norm(O[kq] - TP[i]) > 0.75 * h:
                    continue
                own[kq] = i
                TP[i], HS[i] = O[kq], float(Sv[kq])
        # (lines that spread on their way out - a bore's rows out to a round edge - : each row as much deeper than
        # the one before as its cells are wider, so the cells stay near square from the bore to the edge)
        s_in = 0.5 * np.linalg.norm(np.roll(Q, -1, axis=0) - np.roll(Q, 1, axis=0), axis=1)
        s_out = 0.5 * np.linalg.norm(np.roll(TP, -1, axis=0) - np.roll(TP, 1, axis=0), axis=1)
        thr3 = through & np.roll(through, 1) & np.roll(through, -1)
        rho = np.where(thr3, np.clip(s_out / np.maximum(s_in, 1e-9), 0.6, 2.5), 1.0)
        for _ in range(4):
            rho = 0.25 * np.roll(rho, 1) + 0.5 * rho + 0.25 * np.roll(rho, -1)

        def frac(i, j, rho=rho, k=k):
            x = j / k[i]
            return x if abs(rho[i] - 1.0) < 0.05 else float((rho[i] ** x - 1.0) / (rho[i] - 1.0))

        g = []
        for i in range(N):
            col = [new(Q[i] + (TP[i] - Q[i]) * frac(i, j), fix=(j == 0 or (j == k[i] and bool(through[i])))) for j in range(k[i] + 1)]
            if through[i]:
                out_reg.append((float(HS[i]) % Lt, col[-1]))
            g.append(col)
        for kq, i in own.items():
            if through[i]:
                gtaken[kq] = g[i][-1]
        for i in range(N):
            i2 = (i + 1) % N
            km = min(k[i], k[i2])
            real_bnd.add(frozenset((g[i][0], g[i2][0])))
            if through[i] and through[i2]:
                linked.add(frozenset((g[i][-1], g[i2][-1])))
            for j in range(km):
                add_cell([g[i][j], g[i2][j], g[i2][j + 1], g[i][j + 1]], "band", ("o", bi, i, j))
            for j in range(km, k[i]):
                add_cell([g[i][j], g[i2][km], g[i][j + 1]], "band")
            for j in range(km, k[i2]):
                add_cell([g[i][km], g[i2][j], g[i2][j + 1]], "band")
        bands.append({"g": g, "k": k, "N": N, "TP": TP.copy(), "path": _Poly(TP), "through": through, "Q": Q})
        said.append(f"bore {bi}: {K} rows; {int(through.sum())} of {N} lines reach the edge"
                    f"{f' ({len(fit)} of them from the edge nodes)' if fit else ''}; "
                    f"{int(np.sum(k != np.roll(k, 1)))} row ends")


    def in_band(F, m=0.45):
        F = np.atleast_2d(F)
        out = np.zeros(len(F), dtype=bool)
        for b in bands:
            out |= b["path"].contains_points(F) | (dist_poly(F, b["TP"]) < m * h)
        return out


    # ---- 2. straight grids: at square-ish corners, then wherever a wide area is left --------------------------------------
    blocks = []
    block_pts: list = []


    def near_blocks(F):
        if not block_pts:
            return np.zeros(len(F), dtype=bool)
        dd, _ = cKDTree(np.asarray(block_pts)).query(F)
        return dd < 0.9 * h


    def extent(kc_, sgn, sweep=False):
        """Cells along the outline from the corner kc_ (one way): as far as the edge runs straight (22 deg), or - with
        sweep - as far as it bends gently (8 deg a cell, 40 in all). Returns (cells, their length, its turn in deg)."""
        S0 = float(Sv[kc_])
        d0 = pt_at(S0 + sgn * 1.5 * h) - O[kc_]
        d0 /= np.linalg.norm(d0)

        def off(dd, ref):
            return float(np.degrees(np.arccos(np.clip(dd @ ref / (np.linalg.norm(dd) * np.linalg.norm(ref) + 1e-12), -1, 1))))

        prev, n = d0, 0
        if KEEP0:                                                     # (counted in the outline's own nodes)
            for m in range(1, n_o):
                kq = (kc_ + sgn * m) % n_o
                dd = O[kq] - O[(kc_ + sgn * (m - 1)) % n_o]
                if off(dd, d0) > (40 if sweep else 22) or (sweep and off(dd, prev) > 8):
                    break
                n, prev = m, dd
                if kq in corners:
                    break
            return n, h, off(prev, d0)
        stop = min([abs(sdiff(s_, S0)) for s_ in cS if 1e-6 < sgn * sdiff(s_, S0)] + [400 * h])
        for m in range(1, 401):
            if m * h > stop + 0.5 * h:
                break
            dd = pt_at(S0 + sgn * m * h) - pt_at(S0 + sgn * (m - 1) * h)
            if off(dd, d0) > (40 if sweep else 22) or (sweep and off(dd, prev) > 8):
                break
            n, prev = m, dd
        if n >= 1 and abs(n * h - stop) <= 0.5 * h:                   # (the edge ends at a corner: the count fits it)
            return n, stop / n, off(prev, d0)
        return n, h, off(prev, d0)




    def snap_of(X, edge_a, edge_b):
        """Grid nodes that land on the outline (within 0.3 h): the mask, and each one's place along the outline."""
        F = X.reshape(-1, 2)
        dO = dist_poly(F, O)
        sn = dO < 0.3 * h
        S = np.full(len(F), np.nan)
        seen: dict = {}
        for q in np.nonzero(sn)[0]:
            S_ = float(nearest_S(F[q]))
            cn = [s_ for s_ in cS if abs(sdiff(s_, S_)) < 0.5 * h]
            if cn:
                S_ = float(min(cn, key=lambda s_: abs(sdiff(s_, S_))))
            if KEEP0:                                                 # (onto a node of the outline, if a free one is near)
                kq = gk(S_)
                if kq in gtaken or np.linalg.norm(O[kq] - F[q]) > 0.62 * h:
                    sn[q] = False
                    continue
                S_ = float(Sv[kq])
            S[q] = S_ % Lt
            key = round(float(S[q]), 3)
            if key in seen:                                           # (two nodes for one place: the nearer one has it)
                q0 = seen[key]
                if dO[q] < dO[q0]:
                    sn[q0] = False
                    seen[key] = q
                else:
                    sn[q] = False
            else:
                seen[key] = q
        sn = sn.reshape(X.shape[0], X.shape[1])
        if edge_a is not None:
            sn[:, 0] = False
            sn[0, :] = False
        return sn, S.reshape(X.shape[0], X.shape[1])


    def grow(X, edge_a, edge_b, seed, tg, swept=None):
        """Keep the cells of the node grid X that fit; edge_a / edge_b: the rows that lie on the outline (or None);
        swept: the grid's axis that runs along a bending edge (None: a straight grid)."""
        n1, n2 = X.shape[0] - 1, X.shape[1] - 1
        F = X.reshape(-1, 2)
        sn, _S = snap_of(X, edge_a, edge_b)
        ok = opath.contains_points(F) & (dist_poly(F, O) >= 0.45 * h)
        ok = ok.reshape(n1 + 1, n2 + 1)
        if edge_a is not None:
            ok[:, 0] |= edge_a
            ok[0, :] |= edge_b
        ok |= sn
        ok &= ~in_band(F).reshape(n1 + 1, n2 + 1) & ~near_blocks(F).reshape(n1 + 1, n2 + 1)
        cok = ok[:-1, :-1] & ok[1:, :-1] & ok[1:, 1:] & ok[:-1, 1:]
        C = 0.25 * (X[:-1, :-1] + X[1:, :-1] + X[1:, 1:] + X[:-1, 1:]).reshape(-1, 2)
        far = (dist_poly(C, O) >= 1.0 * h).reshape(n1, n2)
        if edge_a is not None:                                        # (cells on the grid's own two edges sit on the outline)
            far[:, 0] |= edge_a[:-1] & edge_a[1:]
            far[0, :] |= edge_b[:-1] & edge_b[1:]
        ea = sn[:-1, :] & sn[1:, :]
        eb = sn[:, :-1] & sn[:, 1:]
        ea &= (dist_poly(0.5 * (X[:-1, :] + X[1:, :]).reshape(-1, 2), O) < 0.3 * h).reshape(n1, n2 + 1)
        eb &= (dist_poly(0.5 * (X[:, :-1] + X[:, 1:]).reshape(-1, 2), O) < 0.3 * h).reshape(n1 + 1, n2)
        far |= (ea[:, :-1] | ea[:, 1:] | eb[:-1, :] | eb[1:, :]) & opath.contains_points(C).reshape(n1, n2)
        cok &= far & ~in_band(C, 1.0).reshape(n1, n2)
        # (a cell that has shrunk, grown or folded - a grid swept round a bend, on its inside - is not a grid cell)
        d1, d2 = X[1:, 1:] - X[:-1, :-1], X[:-1, 1:] - X[1:, :-1]
        ar = 0.5 * (d1[..., 0] * d2[..., 1] - d1[..., 1] * d2[..., 0])
        ar0 = (np.linalg.norm(X[1:, 0] - X[:-1, 0], axis=1)[:, None] * np.linalg.norm(X[0, 1:] - X[0, :-1], axis=1)[None, :])
        fits = (ar * np.sign(float(np.median(ar)) or 1.0) >= 0.45 * ar0) & (np.abs(ar) <= 2.2 * ar0)
        if swept is not None:
            # (past a cell that shrank or folded, the swept sheet has crossed over itself: nothing behind it along
            # the bending edge is taken - it would lie on top of the cells before the bend)
            fits &= ~np.logical_or.accumulate(~fits, axis=swept)
        cok &= fits
        if not cok[seed]:
            return None
        keep = np.zeros_like(cok)
        stack = [seed]
        keep[seed] = True
        while stack:
            a, b = stack.pop()
            for a2, b2 in ((a + 1, b), (a - 1, b), (a, b + 1), (a, b - 1)):
                if 0 <= a2 < n1 and 0 <= b2 < n2 and cok[a2, b2] and not keep[a2, b2]:
                    keep[a2, b2] = True
                    stack.append((a2, b2))
        while True:                                                   # (no one-cell tails)
            pad = np.pad(keep, 1)
            nbc = pad[2:, 1:-1].astype(int) + pad[:-2, 1:-1] + pad[1:-1, 2:] + pad[1:-1, :-2]
            tail = keep & (nbc <= 1)
            if not tail.any() or keep.sum() - tail.sum() < 4:
                break
            keep &= ~tail
        return keep


    def lay(X, keep, edge_a, edge_b, S_of, tg):
        kb = len(blocks)
        ids = {}
        sn, Ssn = snap_of(X, edge_a, edge_b)
        onset = set()
        n1, n2 = keep.shape
        for a in range(n1):
            for b in range(n2):
                if keep[a, b]:
                    crn = ((a, b), (a + 1, b), (a + 1, b + 1), (a, b + 1))
                    for a2, b2 in crn:
                        if (a2, b2) not in ids:
                            on = edge_a is not None and bool((b2 == 0 and edge_a[a2]) or (a2 == 0 and edge_b[b2]))
                            if not on and sn[a2, b2]:
                                ids[(a2, b2)] = new(pt_at(float(Ssn[a2, b2])), fix=True)
                                out_reg.append((float(Ssn[a2, b2]) % Lt, ids[(a2, b2)]))
                                gtaken[gk(float(Ssn[a2, b2]))] = ids[(a2, b2)]
                                onset.add((a2, b2))
                            else:
                                ids[(a2, b2)] = new(X[a2, b2], fix=on)
                                if on:
                                    out_reg.append((S_of(a2, b2) % Lt, ids[(a2, b2)]))
                                    gtaken[gk(S_of(a2, b2))] = ids[(a2, b2)]
                                    onset.add((a2, b2))
                            block_pts.append(X[a2, b2])
                    add_cell([ids[c_] for c_ in crn], tg, ("b", kb, a, b))
                    for c1, c2 in zip(crn, crn[1:] + crn[:1]):
                        if c1 in onset and c2 in onset:
                            mid = 0.5 * (np.asarray(P[ids[c1]], float) + np.asarray(P[ids[c2]], float))
                            if float(dist_poly(mid[None, :], O)[0]) < 0.3 * h:
                                linked.add(frozenset((ids[c1], ids[c2])))
        kp = np.pad(keep, 1)
        for a in range(n1):
            for b in range(n2):
                if kp[a + 1, b + 1]:
                    continue
                got = [(da, db) for da in (0, 1) for db in (0, 1)
                       if kp[a + 2 * da, b + 1] and kp[a + 1, b + 2 * db] and kp[a + 2 * da, b + 2 * db]]
                if len(got) == 1 and NOTCH:
                    da, db = got[0]
                    add_cell([ids[(a + da, b + db)], ids[(a + 1 - da, b + db)], ids[(a + da, b + 1 - db)]], "grid")
        blocks.append({"ids": ids, "keep": keep})


    cand = []
    for kc_ in corners:
        if not 55 <= tw[kc_] <= 125:
            continue
        (n1, s1, _b1), (n2, s2, _b2) = extent(kc_, +1), extent(kc_, -1)
        (m1, t1, b1), (m2, t2, b2) = extent(kc_, +1, True), extent(kc_, -1, True)
        # (an edge that bends, however little: the grid turns with the one that bends more)
        sweep = 0 if not turn or max(b1, b2) < 3 else (1 if b1 >= b2 else 2)
        if sweep == 1:
            n1, s1 = m1, t1
        elif sweep == 2:
            n2, s2 = m2, t2
        if n1 < 2 or n2 < 2:
            continue
        if KEEP0:                                                     # (the grid's two edge rows ARE the outline's nodes)
            E1 = [O[(kc_ + a) % n_o].copy() for a in range(n1 + 1)]
            E2 = [O[(kc_ - b) % n_o].copy() for b in range(n2 + 1)]
        else:
            E1 = [pt_at(Sv[kc_] + a * s1) for a in range(n1 + 1)]
            E2 = [pt_at(Sv[kc_] - b * s2) for b in range(n2 + 1)]
        for E_ in (E1, E2):
            dv = E_[-1] - E_[-2]
            E_ += [E_[-1] + (m + 1) * dv for m in range(14)]
        E1, E2 = np.asarray(E1), np.asarray(E2)
        onA, onB = np.arange(len(E1)) <= n1, np.arange(len(E2)) <= n2
        X = E1[:, None, :] + E2[None, :, :] - O[kc_]
        if sweep:
            # (one edge bends gently: the other edge's row is SWEPT along it, turning with it - the columns stay square
            # to the bending edge instead of leaning over more and more)
            Ea, Eb = (E1, E2) if sweep == 1 else (E2, E1)
            tg_e = np.gradient(Ea, axis=0)
            ang = np.unwrap(np.arctan2(tg_e[:, 1], tg_e[:, 0]))
            ang -= ang[0]
            V = Eb - O[kc_]
            co, si = np.cos(ang)[:, None], np.sin(ang)[:, None]
            Xs = Ea[:, None, :] + np.stack([co * V[None, :, 0] - si * V[None, :, 1], si * V[None, :, 0] + co * V[None, :, 1]], axis=2)
            X = Xs if sweep == 1 else Xs.transpose(1, 0, 2)
        cand.append((n1 * n2, kc_, X, s1, s2, onA, onB, (sweep - 1) if sweep else None))
    for _sz, kc_, X, s1, s2, onA, onB, swept in sorted(cand, key=lambda c_: -c_[0]):
        keep = grow(X, onA, onB, (0, 0), "grid", swept)
        if keep is None or keep.sum() < 4:
            continue
        turned.append(swept is not None)
        lay(X, keep, onA, onB, lambda a, b, kc_=kc_, s1=s1, s2=s2: (
            float(Sv[(kc_ + a) % n_o] if b == 0 else Sv[(kc_ - b) % n_o]) if KEEP0
            else float(Sv[kc_]) + (a * s1 if b == 0 else -b * s2)), "grid")
        said.append(f"corner grid at outline node {kc_} (turn {round(tw[kc_])} deg): {int(keep.sum())} cells")

    lo, hi = O.min(axis=0), O.max(axis=0)
    gx, gy = np.meshgrid(np.arange(lo[0], hi[0], h), np.arange(lo[1], hi[1], h))
    LAT = np.stack([gx.ravel(), gy.ravel()], axis=1)
    LAT = LAT[opath.contains_points(LAT)]
    for _ in range(8):                                                # (a wide area with no corner: a grid along its edge)
        if not len(LAT):
            break
        dep = dist_poly(LAT, O)
        for b_ in bands:
            dep = np.where(b_["path"].contains_points(LAT), 0.0, np.minimum(dep, dist_poly(LAT, b_["TP"])))
        if block_pts:
            dep = np.minimum(dep, cKDTree(np.asarray(block_pts)).query(LAT)[0])
        q = int(np.argmax(dep))
        if dep[q] < 1.7 * h:
            break
        S0 = nearest_S(LAT[q])
        sT = h
        if KEEP0:                                                     # (the grid starts on a node of the outline, at its spacing)
            kq = gk(S0)
            S0 = float(Sv[kq])
            sp_ = float(np.median([seg[(kq + m_) % n_o] for m_ in range(-4, 4)]))
            sT = sp_ if 0.6 * h <= sp_ <= 1.5 * h else h
        tg_ = pt_at(S0 + 0.5 * h) - pt_at(S0 - 0.5 * h)
        tg_ /= np.linalg.norm(tg_)
        nr_ = np.array([-tg_[1], tg_[0]])
        m = int(np.linalg.norm(hi - lo) / min(h, sT)) + 2
        ab = np.arange(-m, m + 1)
        p0 = pt_at(S0)
        if (LAT[q] - p0) @ nr_ < 0:
            nr_ = -nr_
        sN = h
        Wf, Sf = ray(p0 + 0.05 * h * nr_, nr_)
        Wf += 0.05 * h
        tf_ = pt_at(Sf + 0.5 * h) - pt_at(Sf - 0.5 * h)
        if 2 * h <= Wf < 1e6 and abs(tf_ @ tg_) / (np.linalg.norm(tf_) + 1e-12) > 0.985:
            sN = Wf / max(1, int(round(Wf / h)))
        X = p0 + ab[:, None, None] * sT * tg_ + ab[None, :, None] * sN * nr_
        sd = (m + int(np.floor((LAT[q] - p0) @ tg_ / sT)), m + int(np.floor((LAT[q] - p0) @ nr_ / sN)))
        keep = grow(X, None, None, sd, "grid")
        if keep is None or keep.sum() < 4:
            LAT = np.delete(LAT, q, axis=0)
            continue
        lay(X, keep, None, None, None, "grid")
        said.append(f"free grid along the nearest edge: {int(keep.sum())} cells")

    # ---- 3. every hole in a box of the rows it lies in, with its ring(s): any shape (round, slot), any size ---------------
    def push_out(Q, W):
        t = np.roll(Q, -1, axis=0) - np.roll(Q, 1, axis=0)
        t /= np.linalg.norm(t, axis=1)[:, None]
        return Q + W * np.stack([t[:, 1], -t[:, 0]], axis=1)


    def along(Qc, npts, s0, sg):
        """npts points evenly along the closed line Qc from arclength s0, direction sg: (points, vertex parameter)."""
        sl = np.linalg.norm(np.roll(Qc, -1, axis=0) - Qc, axis=1)
        cs = np.concatenate([[0.0], np.cumsum(sl)])
        x = (s0 + sg * np.arange(npts) * cs[-1] / npts) % cs[-1]
        k_ = np.minimum(np.searchsorted(cs, x, side="right") - 1, len(Qc) - 1)
        f = (x - cs[k_]) / sl[k_]
        return Qc[k_] + f[:, None] * (Qc[(k_ + 1) % len(Qc)] - Qc[k_]), k_ + f


    def at_par(Qc, tpar):
        k_ = np.floor(tpar).astype(int) % len(Qc)
        f = tpar - np.floor(tpar)
        return Qc[k_] + f[:, None] * (Qc[(k_ + 1) % len(Qc)] - Qc[k_])


    def ring_cells(rows_, small_):
        npq = len(rows_[0])
        for q in range(npq):
            q2 = (q + 1) % npq
            real_bnd.add(frozenset((rows_[0][q], rows_[0][q2])))
            for j in range(len(rows_) - 1):
                add_cell([rows_[j][q], rows_[j][q2], rows_[j + 1][q2], rows_[j + 1][q]], "ring" if small_ else "band")


    placed, unplaced = [], []
    ring_tgt: dict = {}
    items = sorted(bigs + small, key=lambda H_: -H_["per"])
    for H in items:
        Hq, hc, mr = H["Q"], H["c"], H["mr"]
        is_small = H["per"] < 20 * h
        clear_out = min([float(dist_poly(Hq, O).min())] + [float(dist_poly(Hq, b_["Q"]).min()) for b_ in bands])
        gap = min([float(dist_poly(Hq, H2["Q"]).min()) for H2 in items if H2 is not H] + [1e9])
        W0 = max(0.7 * H["rs"], 0.4 * h) if is_small else mr * h
        near_other = gap < 2.1 * h                                    # (no room for ring + row + ring: the rings share an edge)
        W_gap = 0.5 * gap if near_other else (gap / 3 if gap < 2 * W0 + 0.7 * h else W0)
        W = max(0.3 * h, min(W0, max(0.35 * h, clear_out - 0.5 * h), W_gap))
        want_touch = bool(clear_out < 0.85 * h or near_other)
        Ho = push_out(Hq, W)
        best = None
        for kb, B in enumerate(blocks):
            ids = B["ids"]
            kk = [key for key in cell_of if key[0] == "b" and key[1] == kb and cells[cell_of[key]] is not None]
            if not kk:
                continue
            cen = np.asarray([np.mean([P[v] for v in cells[cell_of[key]]], axis=0) for key in kk])
            q = int(np.argmin(np.linalg.norm(cen - hc, axis=1)))
            a, b = kk[q][2], kk[q][3]
            va, vb = P[ids[(a + 1, b)]] - P[ids[(a, b)]], P[ids[(a, b + 1)]] - P[ids[(a, b)]]
            ha, hb = float(np.linalg.norm(va)), float(np.linalg.norm(vb))
            na0 = max(3, int(round(0.9 * float(np.ptp(Ho @ (va / ha))) / ha)))
            nb0 = max(3, int(round(0.9 * float(np.ptp(Ho @ (vb / hb))) / hb)))
            sizes = [(na0, nb0)] + ([(na0 + 1, nb0), (na0, nb0 + 1)] if want_touch else [])
            for vi, (na_, nb_) in enumerate(sizes):
                for a0 in range(a - (na_ - 1) // 2 - 2, a - (na_ - 1) // 2 + 3):
                    for b0 in range(b - (nb_ - 1) // 2 - 2, b - (nb_ - 1) // 2 + 3):
                        keys = [("b", kb, a0 + x, b0 + y) for x in range(na_) for y in range(nb_)]
                        if not all(key in cell_of and cells[cell_of[key]] is not None for key in keys):
                            continue
                        G = np.asarray([[ids[(a0 + x, b0 + y)] for y in range(nb_ + 1)] for x in range(na_ + 1)])
                        edge_ = set(G[0, :]) | set(G[-1, :]) | set(G[:, 0]) | set(G[:, -1])
                        touch = any(int(v) in fixed for v in edge_)
                        clear = all(("b", kb, a0 + x, b0 + y) in cell_of and cells[cell_of[("b", kb, a0 + x, b0 + y)]] is not None
                                    for x in range(-1, na_ + 1) for y in range(-1, nb_ + 1))
                        dd = (float(np.linalg.norm(np.mean([P[v] for v in G.ravel()], axis=0) - hc))
                              + (h if touch != want_touch else 0.0) + (0.0 if clear or touch else 0.4 * h) + 0.3 * h * vi)
                        if best is None or dd < best[0]:
                            best = (dd, G, keys, (kb, a0, b0))
        for B in (bands if is_small and H["rb"] < 1.15 * H["rs"] else []):
            g, k, N = B["g"], B["k"], B["N"]
            bi = bands.index(B)
            i = int(np.argmin(np.linalg.norm(B["TP"] - hc, axis=1) + np.linalg.norm(B["Q"] - hc, axis=1)))
            for i0 in (i - 1, i - 2, i):
                cols = [(i0 + x) % N for x in range(4)]
                if len({int(k[c_]) for c_ in cols}) != 1 or k[cols[0]] < 3:
                    continue
                for j0 in range(0, k[cols[0]] - 2):
                    keys = [("o", bi, cols[x], j0 + y) for x in range(3) for y in range(3)]
                    if not all(key in cell_of and cells[cell_of[key]] is not None for key in keys):
                        continue
                    G = np.asarray([[g[cols[x]][j0 + y] for y in range(4)] for x in range(4)])
                    touch = any(int(v) in fixed for v in G.ravel())
                    dd = float(np.linalg.norm(np.mean([P[v] for v in G.ravel()], axis=0) - hc)) + (h if touch != want_touch else 0.0)
                    if best is None or dd < best[0]:
                        best = (dd, G, keys, None)
        if best is None or best[0] > 3.0 * h:
            # NO HOLE IS EVER MESHED OVER: it keeps its ring(s); the cells under it go and the joining row closes the gap
            npq = max(8, int(round(perim(Ho) / h)))
            under = _Poly(push_out(Hq, W + 0.9 * h))
            for ci, cl in enumerate(cells):
                if cl is not None and under.contains_point(np.mean([P[v] for v in cl], axis=0)):
                    cells[ci] = None
            tgt, tpar = along(Ho, npq, 0.0, 1.0)
            rimp = at_par(Hq, tpar)
            ring_cells([[new(rimp[q] + (tgt[q] - rimp[q]) * j / mr, fix=True) for q in range(npq)] for j in range(mr + 1)], is_small)
            unplaced.append(H)
            placed.append(Ho)
            continue
        _dd, G, keys, home = best
        na_, nb_ = G.shape[0] - 1, G.shape[1] - 1
        per = [int(v) for v in ([G[x, 0] for x in range(na_)] + [G[na_, y] for y in range(nb_)]
                                 + [G[na_ - x, nb_] for x in range(na_)] + [G[0, nb_ - y] for y in range(nb_)])]
        npq = len(per)
        for key in keys:
            cells[cell_of[key]] = None
        PP = np.asarray(P)
        dl = hc - PP[per].mean(axis=0)
        wgt = np.clip(1.6 * (1 - np.linalg.norm(PP - PP[per].mean(axis=0), axis=1) / ((0.5 * max(na_, nb_) + 3) * h)), 0, 1)
        for v in range(len(P)):
            if v not in fixed and wgt[v] > 0:
                P[v] = P[v] + wgt[v] * dl
        cur = np.asarray([P[v] for v in per])
        fit = None
        for sg in (1.0, -1.0):
            for s0 in np.linspace(0, perim(Ho), 4 * npq, endpoint=False):
                pts, tp = along(Ho, npq, float(s0), sg)
                e_ = float(np.sum((pts - cur) ** 2))
                if fit is None or e_ < fit[0]:
                    fit = (e_, pts, tp)
        _e, tgt, tpar = fit
        for q in range(npq):                                          # (an edge shared with an earlier ring: half way)
            if per[q] in ring_tgt:
                P[per[q]] = 0.5 * (ring_tgt[per[q]] + tgt[q])
        disp = {per[q]: tgt[q] - P[per[q]] for q in range(npq) if per[q] not in fixed}
        for q in range(npq):
            if per[q] not in fixed:
                ring_tgt[per[q]] = tgt[q]
        if home is not None:                                          # (the rows round the box ease back to straight)
            kb, a0, b0 = home
            Z = max(3, int(round(0.4 * max(na_, nb_))))
            bid = blocks[kb]["ids"]
            for (a2, b2), v in bid.items():
                if v in fixed:
                    continue
                ca, cb = min(max(a2, a0), a0 + na_), min(max(b2, b0), b0 + nb_)
                dch = max(abs(a2 - ca), abs(b2 - cb))
                if dch == 0 or dch > Z:
                    continue
                pv = bid.get((ca, cb))
                if pv in disp:
                    hold = float(np.clip((dist_poly(np.asarray(P[v], float)[None, :], O)[0] - 1.5 * h) / (2.0 * h), 0, 1))
                    P[v] = P[v] + hold * (1 - dch / (Z + 1)) ** 2 * disp[pv]
        for v, dv in disp.items():
            P[v] = P[v] + dv
            fixed.add(v)
        rimp = at_par(Hq, tpar)
        rows_ = [[new(rimp[q] + (P[per[q]] - rimp[q]) * j / mr, fix=True) for q in range(npq)] for j in range(mr)]
        rows_.append(per)
        ring_cells(rows_, is_small)
        placed.append(Ho)

    # ---- 4. the outline's own nodes between sections, then ONE joining row --------------------------------------------------
    out_reg.sort()
    dedup = []
    for S, v in out_reg:
        if not dedup or v != dedup[-1][1]:
            dedup.append((S, v))
    out_reg = dedup if dedup else [(0.0, new(pt_at(0.0), fix=True))]
    gap_edges = []
    # The row between a section's stepped side and the outline is ZIPPED UP as quads: the outline gets as many nodes as the
    # steps need (not one per h), a step's inner corner closes with one quad, and a triangle is used only where no fair quad fits.
    ec0: dict = {}
    for cl in cells:
        if cl is not None:
            for a, b in zip(cl, cl[1:] + cl[:1]):
                ec0.setdefault(frozenset((a, b)), []).append((a, b))
    back: dict = {}
    for e, lst in ec0.items():
        if len(lst) == 1 and e not in linked and e not in real_bnd:
            back.setdefault(lst[0][1], []).append(lst[0][0])
    reg_nodes = {v for _S, v in out_reg}
    n_zip = [0, 0]


    def cell_cost(pts):
        n = len(pts)
        e = np.roll(pts, -1, axis=0) - pts
        ep = np.roll(e, 1, axis=0)
        L = np.linalg.norm(e, axis=1)
        if L.min() < 0.3 * h:
            return None
        if ((ep[:, 0] * e[:, 1] - ep[:, 1] * e[:, 0]) <= 0).any():
            return None
        ang = np.degrees(np.arccos(np.clip(-(ep * e).sum(axis=1) / (np.roll(L, 1) * L), -1, 1)))
        if n == 3:
            return 6.0 if ang.min() >= 22 else None
        dev = float(np.abs(ang - 90).max())
        if dev > 62 or L.max() / L.min() > 3.5:
            return None
        return (dev / 30.0) ** 2


    MOVES = ((1, 1), (2, 0), (0, 2), (2, 1), (1, 2), (1, 0), (0, 1))


    def zip_gap(S1, v1, v2, span):
        ch, cur = [v2], v2
        while cur != v1:
            opts = back.get(cur, [])
            if len(opts) != 1 or len(ch) > 300:
                return False
            cur = opts[0]
            if cur in ch or (cur != v1 and cur in reg_nodes):
                return False
            ch.append(cur)
        M = len(ch) - 1
        if M < 2:
            return False
        Cp = np.asarray([P[v] for v in ch], float)
        xs = sorted(x for x in ((s_ - S1) % Lt for s_ in cS) if 0.4 * h < x < span - 0.4 * h)
        brk = [0.0] + xs + [span]
        xc = []
        for q_ in range(M + 1):
            x_ = (float(nearest_S(Cp[q_])) - S1) % Lt
            xc.append(min(x_, span) if x_ <= span + 0.5 * (Lt - span) else 0.0)
        xm = [0.5 * (a_ + b_) for a_, b_ in zip(xc[:-1], xc[1:])]
        facing = [max(1, sum(1 for x_ in xm if b0 <= x_ < b1 or (b1 == span and x_ >= span))) for b0, b1 in zip(brk[:-1], brk[1:])]
        best = None
        xg = sorted(x for x in ((float(Sv[k_]) - S1) % Lt for k_ in range(n_o)) if 1e-6 < x < span - 1e-6)
        for Mo_try in ([len(xg) + 1] if KEEP0 else range(max(1, M - 8), M + 3)):
            Mo = Mo_try
            if KEEP0:                                                 # (the outline's own nodes, as they are)
                xv = [0.0] + xg + [span]
            else:
                if not 0.45 * h <= span / Mo <= 1.5 * h:
                    continue
                cnt = [max(1, int(round(f_ * Mo / sum(facing)))) for f_ in facing]
                k_ = int(np.argmax(cnt))
                cnt[k_] += Mo - sum(cnt)
                if cnt[k_] < 1:
                    continue
                xv = [0.0]
                for b0, b1, n_ in zip(brk[:-1], brk[1:], cnt):
                    xv += [b0 + (b1 - b0) * m / n_ for m in range(1, n_ + 1)]
                if min(np.diff(xv)) < 0.45 * h or max(np.diff(xv)) > 1.6 * h:
                    continue
            xv = xv[::-1]                                             # (p_0 = v2 at the far end ... p_Mo = v1)
            Pp = np.asarray([pt_at(S1 + x) for x in xv])

            def ref(kind, k, Mo=Mo):
                if kind == "p" and k == 0:
                    return ("c", 0)
                if kind == "p" and k == Mo:
                    return ("c", M)
                return (kind, k)

            f = {(0, 0): (0.0, None, None)}
            for tot in range(0, M + Mo):
                for i in range(max(0, tot - Mo), min(M, tot) + 1):
                    j = tot - i
                    if (i, j) not in f or abs(j - i * Mo / M) > 6:
                        continue
                    for di, dj in MOVES:
                        i2, j2 = i + di, j + dj
                        if i2 > M or j2 > Mo:
                            continue
                        seq = [ref("p", j2 - k) for k in range(dj + 1)] + [ref("c", i + k) for k in range(di + 1)]
                        cell = [r_ for q_, r_ in enumerate(seq) if r_ != seq[q_ - 1]]
                        if len(cell) not in (3, 4) or len(set(cell)) != len(cell):
                            continue
                        c_ = cell_cost(np.asarray([Cp[k] if kind == "c" else Pp[k] for kind, k in cell]))
                        if c_ is None:
                            continue
                        tot_c = f[(i, j)][0] + c_
                        if (i2, j2) not in f or tot_c < f[(i2, j2)][0]:
                            f[(i2, j2)] = (tot_c, (i, j), cell)
            if (M, Mo) not in f:
                continue
            score = f[(M, Mo)][0] + 0.5 * M * (span / Mo / h - 1.0) ** 2
            if best is None or score < best[0]:
                out_, st = [], (M, Mo)
                while f[st][1] is not None:
                    out_.append(f[st][2])
                    st = f[st][1]
                best = (score, Mo, Pp, out_)
        if best is None:
            return False
        _sc, Mo, Pp, out_ = best
        pid = [v2] + [new(Pp[j], fix=True) for j in range(1, Mo)] + [v1]
        for j in range(Mo):
            linked.add(frozenset((pid[j], pid[j + 1])))
        for cell in out_:
            add_cell([ch[k] if kind == "c" else pid[k] for kind, k in cell], "join")
            n_zip[len(cell) - 3] += 1
        return True


    for q, (S1, v1) in enumerate(out_reg):
        S2, v2 = out_reg[(q + 1) % len(out_reg)]
        if frozenset((v1, v2)) in linked and len(out_reg) > 2:
            continue
        span = (S2 - S1) % Lt or Lt
        if ZIP and v1 != v2 and zip_gap(S1, v1, v2, span):
            continue
        stops = [0.0] + sorted(x for x in ((s_ - S1) % Lt for s_ in cS) if 0.4 * h < x < span - 0.4 * h) + [span]
        chain = [v1]
        if KEEP0:                                                     # (the outline's own nodes between the two)
            xg = sorted(x for x in ((float(Sv[k_]) - S1) % Lt for k_ in range(n_o)) if 1e-6 < x < span - 1e-6)
            chain += [new(pt_at(S1 + x), fix=True) for x in xg] + [v2]
            stops = []
        for x0, x1 in zip(stops[:-1], stops[1:]):
            n = max(1, int(round((x1 - x0) / h)))
            for m in range(1, n):
                chain.append(new(pt_at(S1 + x0 + (x1 - x0) * m / n), fix=True))
            chain.append(v2 if x1 == span else new(pt_at(S1 + x1), fix=True))
        for a, b in zip(chain[:-1], chain[1:]):
            gap_edges.append((a, b))
            linked.add(frozenset((a, b)))

    ecount: dict = {}
    for cl in cells:
        if cl is None:
            continue
        for a, b in zip(cl, cl[1:] + cl[:1]):
            ecount.setdefault(frozenset((a, b)), []).append((a, b))
    nxt: dict = {}
    for e, lst in ecount.items():
        if len(lst) == 1 and e not in linked and e not in real_bnd:
            a, b = lst[0]
            nxt.setdefault(b, []).append(a)
    for a, b in gap_edges:
        nxt.setdefault(a, []).append(b)
    PP = np.asarray(P)
    loops_left = []
    while any(nxt.values()):
        s = next(a for a, lst in nxt.items() if lst)
        cur, prev, lp = s, None, []
        while True:
            lp.append(cur)
            opts = nxt.get(cur, [])
            if not opts:
                break
            if prev is None or len(opts) == 1:
                b = opts[0]
            else:
                r = np.arctan2(*(PP[prev] - PP[cur])[::-1])
                b = min(opts, key=lambda o_: (r - np.arctan2(*(PP[o_] - PP[cur])[::-1])) % (2 * np.pi) or 9)
            opts.remove(b)
            prev, cur = cur, b
            if cur == s:
                break
        if len(lp) >= 3:
            loops_left.append(lp)
    outer = [lp for lp in loops_left if area(PP[lp]) > 0]
    for isl in [lp for lp in loops_left if area(PP[lp]) <= 0]:      # (an island joins the loop round it by a bridge)
        best = None
        for qo, lo_ in enumerate(outer):
            if not _Poly(PP[lo_]).contains_point(PP[isl[0]]):
                continue
            D = np.linalg.norm(PP[lo_][:, None, :] - PP[isl][None, :, :], axis=2)
            a, b = np.unravel_index(int(np.argmin(D)), D.shape)
            if best is None or D[a, b] < best[0]:
                best = (float(D[a, b]), qo, int(a), int(b))
        if best is not None:
            _d, qo, a, b = best
            lo_ = outer[qo]
            outer[qo] = lo_[:a + 1] + isl[b:] + isl[:b + 1] + lo_[a:]


    def triangulate(poly):
        idx = list(poly)
        tris = []
        while len(idx) > 3:
            A = PP[idx]
            pv, nx = np.roll(A, 1, axis=0), np.roll(A, -1, axis=0)
            cr = (A[:, 0] - pv[:, 0]) * (nx[:, 1] - A[:, 1]) - (A[:, 1] - pv[:, 1]) * (nx[:, 0] - A[:, 0])
            dg = np.linalg.norm(nx - pv, axis=1)
            pick = None
            n = len(idx)
            for i in np.argsort(dg):
                if cr[i] <= 1e-9:
                    continue
                a, b, c_ = pv[i], A[i], nx[i]
                ids3 = {idx[i - 1], idx[i], idx[(i + 1) % n]}
                msk = np.asarray([v not in ids3 for v in idx])
                Fo = A[msk]
                if len(Fo):
                    s1 = (b[0] - a[0]) * (Fo[:, 1] - a[1]) - (b[1] - a[1]) * (Fo[:, 0] - a[0])
                    s2 = (c_[0] - b[0]) * (Fo[:, 1] - b[1]) - (c_[1] - b[1]) * (Fo[:, 0] - b[0])
                    s3 = (a[0] - c_[0]) * (Fo[:, 1] - c_[1]) - (a[1] - c_[1]) * (Fo[:, 0] - c_[0])
                    if np.any((s1 > 1e-9) & (s2 > 1e-9) & (s3 > 1e-9)):
                        continue
                pick = int(i)
                break
            if pick is None:
                pick = int(np.argmax(cr))
            tris.append([idx[pick - 1], idx[pick], idx[(pick + 1) % n]])
            idx.pop(pick)
        tris.append(idx)
        return [t_ for t_ in tris if len(set(t_)) == 3 and abs(area(PP[t_])) > 1e-9]


    def qangles(ids):
        Q = PP[ids]
        n = len(ids)
        out = []
        for i in range(n):
            a, b = Q[i - 1] - Q[i], Q[(i + 1) % n] - Q[i]
            cr = b[0] * a[1] - b[1] * a[0]
            ang = np.degrees(np.arccos(np.clip(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12), -1, 1)))
            out.append(ang if cr >= 0 else 360 - ang)
        return out


    def flip_pass(tris):
        """Swap a shared edge of two triangles when that makes their smallest angle bigger."""
        for _ in range(4):
            emap = {}
            for ti, t_ in enumerate(tris):
                for a, b in zip(t_, t_[1:] + t_[:1]):
                    emap.setdefault(frozenset((a, b)), []).append(ti)
            done = False
            used = set()
            for e, tl in emap.items():
                if len(tl) != 2 or tl[0] in used or tl[1] in used:
                    continue
                t1, t2 = tris[tl[0]], tris[tl[1]]
                a, b = tuple(e)
                c1 = next(v for v in t1 if v not in e)
                c2 = next(v for v in t2 if v not in e)
                i1 = t1.index(c1)
                a, b = t1[(i1 + 1) % 3], t1[(i1 + 2) % 3]
                quad = [c1, a, c2, b]
                if max(qangles(quad)) >= 175 or area(PP[quad]) <= 0:
                    continue
                old = min(min(qangles(t1)), min(qangles(t2)))
                n1_, n2_ = [c1, a, c2], [c1, c2, b]
                if min(min(qangles(n1_)), min(qangles(n2_))) > old + 1.0:
                    tris[tl[0]], tris[tl[1]] = n1_, n2_
                    used |= set(tl)
                    done = True
            if not done:
                break
        return tris


    def pair_up(tris):
        """Triangles in twos make squares; a triangle stays only where a row has to end."""
        emap = {}
        for ti, t_ in enumerate(tris):
            for a, b in zip(t_, t_[1:] + t_[:1]):
                emap.setdefault(frozenset((a, b)), []).append(ti)
        opts = {ti: {} for ti in range(len(tris))}
        for e, tl in emap.items():
            if len(tl) != 2:
                continue
            t1, t2 = tris[tl[0]], tris[tl[1]]
            c1 = next(v for v in t1 if v not in e)
            c2 = next(v for v in t2 if v not in e)
            i1 = t1.index(c1)
            quad = [c1, t1[(i1 + 1) % 3], c2, t1[(i1 + 2) % 3]]
            an = qangles(quad)
            L = [float(np.linalg.norm(PP[x] - PP[y])) for x, y in zip(quad, quad[1:] + quad[:1])]
            if min(an) < 38 or max(an) > 148 or max(L) > 3.2 * min(L):
                continue
            sc = 1 - max(abs(x - 90) for x in an) / 90
            opts[tl[0]][tl[1]] = (sc, quad)
            opts[tl[1]][tl[0]] = (sc, quad)
        out, alive = [], set(range(len(tris)))
        while alive:
            live = {ti: {o_: v for o_, v in opts[ti].items() if o_ in alive} for ti in alive}
            lone = [ti for ti in alive if not live[ti]]
            for ti in lone:
                out.append(tris[ti])
                alive.discard(ti)
            if lone:
                continue
            one = [ti for ti in alive if len(live[ti]) == 1]
            if one:
                ti = max(one, key=lambda x: next(iter(live[x].values()))[0])
                tj = next(iter(live[ti]))
            else:
                ti, tj = max(((x, y) for x in alive for y in live[x]), key=lambda p_: live[p_[0]][p_[1]][0])
            out.append(live[ti][tj][1])
            alive -= {ti, tj}
        return out


    for lp in outer:
        for cl in pair_up(flip_pass(triangulate(lp))):
            add_cell(cl, "join")

    # ---- 5. fewer triangles: two triangles a cell or two apart become quads (one walks through the cells between) ---------


    def q_ok(ids):
        """How far a quad's corners are from square (deg), or None when it is not a fair cell."""
        Qp = np.asarray([P[v] for v in ids], float)
        e = np.roll(Qp, -1, axis=0) - Qp
        L = np.linalg.norm(e, axis=1)
        if area(Qp) <= 0 or L.min() < 1e-9 or L.max() / L.min() > 3.2:
            return None
        dev = 0.0
        for i in range(len(ids)):
            if e[i - 1][0] * e[i][1] - e[i - 1][1] * e[i][0] <= 0:
                return None
            dev = max(dev, abs(90 - np.degrees(np.arccos(np.clip(-e[i - 1] @ e[i] / (L[i - 1] * L[i]), -1, 1)))))
        return dev if dev <= WALK_DEV else None


    def try_path(path):
        tri, out = list(cells[path[0]]), []
        for k in range(1, len(path) - 1):
            Qc, Nc = list(cells[path[k]]), cells[path[k + 1]]
            sh = set(tri) & set(Qc)
            en = set(Qc) & set(Nc)
            if len(sh) != 2 or len(en) != 2 or en == sh:
                return None
            t = next(v for v in tri if v not in sh)
            i = next(i for i in range(4) if {Qc[i], Qc[(i + 1) % 4]} == sh)
            pen = Qc[:i + 1] + [t] + Qc[i + 1:]
            j = next(j for j in range(5) if {pen[j], pen[(j + 1) % 5]} == en)
            best = None
            for ear in (j, (j + 1) % 5):
                tr = [pen[(ear - 1) % 5], pen[ear], pen[(ear + 1) % 5]]
                qd = [pen[(ear + m_) % 5] for m_ in (1, 2, 3, 4)]
                d = q_ok(qd)
                if d is None or area(np.asarray([P[v] for v in tr], float)) <= 0:
                    continue
                if best is None or d < best[0]:
                    best = (d, tr, qd)
            if best is None:
                return None
            out.append(best[2])
            tri = best[1]
        T1 = list(cells[path[-1]])
        sh = set(tri) & set(T1)
        if len(sh) != 2:
            return None
        t1 = next(v for v in T1 if v not in sh)
        i = next(i for i in range(3) if {tri[i], tri[(i + 1) % 3]} == sh)
        qd = tri[:i + 1] + [t1] + tri[i + 1:]
        if q_ok(qd) is None:
            return None
        return out + [qd]


    def walk_out():
        npairs, tried = 0, set()
        while True:
            emap: dict = {}
            for ci, cl in enumerate(cells):
                if cl is not None:
                    for a, b in zip(cl, cl[1:] + cl[:1]):
                        emap.setdefault(frozenset((a, b)), []).append(ci)
            cand = []
            for t0, cl0 in enumerate(cells):
                if cl0 is None or len(cl0) != 3:
                    continue
                paths = [[t0]]
                for depth in range(WALK_BETWEEN + 1):
                    nx = []
                    for path in paths:
                        cl = cells[path[-1]]
                        for a, b in zip(cl, cl[1:] + cl[:1]):
                            for c2 in emap[frozenset((a, b))]:
                                if c2 in path:
                                    continue
                                if len(cells[c2]) == 3:
                                    cand.append(path + [c2])
                                elif ctag[c2] in ("grid", "join") and depth < WALK_BETWEEN:
                                    nx.append(path + [c2])
                    paths = nx
            cand = sorted((c for c in cand if tuple(c) not in tried), key=len)
            for path in cand:
                res = try_path(path)
                if res is None:
                    tried.add(tuple(path))
                    continue
                for c in path:
                    cells[c] = None
                for qd in res:
                    add_cell(qd, "join")
                npairs += 1
                break
            else:
                return npairs


    n_walk = walk_out() if WALK_BETWEEN >= 0 else 0
    said.append(f"edge rows zipped up: {n_zip[1]} quads, {n_zip[0]} triangles")
    said.append(f"triangle pairs turned into quads: {n_walk}")

    # ---- ease, measure, draw -------------------------------------------------------------------------------------------
    live = [(cl, tg_) for cl, tg_ in zip(cells, ctag) if cl is not None]
    nbrs: dict = {}
    for cl, _tg in live:
        for a, b in zip(cl, cl[1:] + cl[:1]):
            nbrs.setdefault(a, set()).add(b)
            nbrs.setdefault(b, set()).add(a)
    ec2: dict = {}
    for cl, _tg in live:
        for a, b in zip(cl, cl[1:] + cl[:1]):
            ec2[frozenset((a, b))] = ec2.get(frozenset((a, b)), 0) + 1
    bnd = {v for e, n_ in ec2.items() if n_ == 1 for v in e}
    free = [v for v in nbrs if v not in fixed and v not in bnd]
    lk: dict = {}
    if not KEEP0:                                                     # (a node on a free outer edge may slide along it)
        for e in linked:
            a, b = tuple(e)
            if a in nbrs and b in nbrs:
                lk.setdefault(a, []).append(b)
                lk.setdefault(b, []).append(a)
    Sof = {v: float(nearest_S(np.asarray(P[v], float))) for v in lk}
    slide = [v for v in lk if len(lk[v]) == 2 and all(abs(sdiff(s_, Sof[v])) > 0.05 * h for s_ in cS)]
    for _ in range(15):
        for v in free:
            P[v] = 0.5 * P[v] + 0.5 * np.mean([P[x] for x in nbrs[v]], axis=0)
        for v in slide:                                               # (never past a corner, never near its neighbour)
            tgt = 0.5 * np.asarray(P[v], float) + 0.5 * np.mean([P[x] for x in nbrs[v]], axis=0)
            ds = sdiff(float(nearest_S(tgt)), Sof[v])
            offs = [sdiff(Sof[x], Sof[v]) for x in lk[v]]
            lo_, hi_ = 0.4 * min(offs + [0.0]), 0.4 * max(offs + [0.0])
            for s_ in cS:
                dc = sdiff(s_, Sof[v])
                if dc > 0:
                    hi_ = min(hi_, 0.9 * dc)
                else:
                    lo_ = max(lo_, 0.9 * dc)
            Sof[v] = (Sof[v] + float(np.clip(ds, lo_, hi_))) % Lt
            P[v] = pt_at(Sof[v])
    PP = np.asarray(P)
    quads = [cl for cl, _t in live if len(cl) == 4]
    trias = [cl for cl, _t in live if len(cl) == 3]
    E = np.asarray([float(np.linalg.norm(PP[a] - PP[b])) for e in ec2 for a, b in [tuple(e)]])
    val: dict = {}
    for cl, _t in live:
        for v in cl:
            val[v] = val.get(v, 0) + 1
    tri_nodes = {v for t_ in trias for v in t_}
    knots = [v for v in val if v not in bnd and val[v] != 4 and v not in tri_nodes]
    own = sum(1 for v in knots if any(float(dist_poly(PP[v], Ho_)[0]) < 0.25 * h for Ho_ in placed))
    ANG = np.asarray([qangles(q) for q in quads])
    open_in = sum(1 for e, n_ in ec2.items() if n_ == 1 and e not in linked and e not in real_bnd)
    stats = {"cells": len(live), "triangles": len(trias), "triangle_pct": round(100 * len(trias) / max(len(live), 1), 2),
             "knots_away_from_triangles": len(knots), "of_those_the_rings_own_four": own,
             "edge_mm": [round(float(E.min()), 2), round(float(np.median(E)), 2), round(float(E.max()), 2)],
             "edges_outside_half_to_1.5_h_pct": round(100 * float(((E < 0.5 * h) | (E > 1.5 * h)).mean()), 1),
             "quad_angles_deg": [round(float(ANG.min())), round(float(ANG.max()))],
             "quads_with_angle_outside_45_135": int(np.sum((ANG.min(axis=1) < 45) | (ANG.max(axis=1) > 135))),
             "folded": int(sum(1 for cl, _t in live if area(PP[cl]) <= 0)), "open_edges_inside": open_in,
             "holes_ringed": len(placed), "of_those_without_a_box": len(unplaced), "join_loops": [len(lp) for lp in outer]}
    st2, why = _measure(PP, [list(cl) for cl, _t in live], h, [t_ for _cl, t_ in live])
    stats.update(st2)
    if stats["open_edges_inside"]:
        why.append(f"{stats['open_edges_inside']} open edges")
    stats["verdict"] = "ok" if not why else "keep the first mesh: " + ", ".join(why)
    res = {"P": PP, "cells": [list(cl) for cl, _t in live], "tags": [t_ for _cl, t_ in live], "fixed": set(fixed),
           "outline": list(out_reg), "linked": set(linked), "rims": set(real_bnd), "stats": stats, "said": list(said),
           "h": h, "O": O, "holes": [np.asarray(Q_) for Q_ in all_loops], "turned": any(turned)}
    return conform(res, U, loops, sorted(kept)) if kept else res


def _measure(PP: np.ndarray, cells: list[list[int]], h: float, tags=None) -> tuple[dict, list[str]]:
    """The numbers a built plate is judged by, and what is wrong with it (if anything). A hole's ring cells (tag
    "ring") are small and fan out by design: the rows and grids are judged on skew and size without them, the rings
    on their own, wider, limit."""
    tags = list(tags) if tags is not None else ["grid"] * len(cells)
    quads = np.asarray([c for c in cells if len(c) == 4], dtype=int).reshape(-1, 4)
    q_ring = np.asarray([t == "ring" for c, t in zip(cells, tags) if len(c) == 4], dtype=bool)
    trias = np.asarray([c for c in cells if len(c) == 3], dtype=int).reshape(-1, 3)
    plain: dict = {}                                                  # (edge -> it has a cell that is not a ring's)
    for c, t in zip(cells, tags):
        for a, b in zip(c, c[1:] + c[:1]):
            e = frozenset((a, b))
            plain[e] = plain.get(e, False) or t != "ring"
    keys = list(plain)
    E = np.asarray([float(np.linalg.norm(PP[a] - PP[b])) for a, b in (tuple(e) for e in keys)] or [h])
    Ep = np.asarray([x for x, e in zip(E, keys) if plain[e]] or [h])
    folded = 0
    ang = np.zeros((0, 4))
    if len(quads):
        V = PP[quads]
        e = np.roll(V, -1, axis=1) - V
        ep = np.roll(e, 1, axis=1)
        L = np.maximum(np.linalg.norm(e, axis=2), 1e-12)
        ang = np.degrees(np.arccos(np.clip(-(ep * e).sum(axis=2) / (np.roll(L, 1, axis=1) * L), -1, 1)))
        a2 = 0.5 * np.sum(V[:, :, 0] * np.roll(V[:, :, 1], -1, axis=1) - np.roll(V[:, :, 0], -1, axis=1) * V[:, :, 1], axis=1)
        folded += int(((a2 <= 0) | ((ep[:, :, 0] * e[:, :, 1] - ep[:, :, 1] * e[:, :, 0]) <= 0).any(axis=1)).sum())
    if len(trias):
        V = PP[trias]
        folded += int((0.5 * np.sum(V[:, :, 0] * np.roll(V[:, :, 1], -1, axis=1)
                                    - np.roll(V[:, :, 0], -1, axis=1) * V[:, :, 1], axis=1) <= 0).sum())
    n = len(cells)
    lo, hi = (ang.min(axis=1), ang.max(axis=1)) if len(quads) else (np.zeros(0), np.zeros(0))
    skew = (lo < 45) | (hi > 135)
    n_plain, n_ring = int((~q_ring).sum()), int(q_ring.sum())
    st = {"cells": n, "triangles": len(trias), "triangle_pct": round(100 * len(trias) / max(n, 1), 2),
          "edge_mm": [round(float(E.min()), 2), round(float(np.median(E)), 2), round(float(E.max()), 2)],
          "edges_outside_half_to_1.5_h_pct": round(100 * float(((Ep < 0.5 * h) | (Ep > 1.5 * h)).mean()), 1),
          "quad_angles_deg": [round(float(ang.min())), round(float(ang.max()))] if len(quads) else [90, 90],
          "quads_with_angle_outside_45_135": int(skew.sum()),
          "skewed_pct_outside_rings": round(100 * float(skew[~q_ring].sum()) / max(n_plain, 1), 1),
          "ring_cells_outside_30_150_pct": round(100 * float(((lo < 30) | (hi > 150))[q_ring].sum()) / max(n_ring, 1), 1),
          "folded": folded}
    why = []
    if folded:
        why.append(f"{folded} folded cells")
    if st["edge_mm"][2] > 3.0 * h:
        why.append(f"an edge {st['edge_mm'][2]} mm long")
    if len(quads) and (st["quad_angles_deg"][0] < 20 or st["quad_angles_deg"][1] > 160):
        why.append(f"quad angles {st['quad_angles_deg']}")
    if st["triangle_pct"] > 8.0:
        why.append(f"{st['triangle_pct']} % triangles")
    if st["skewed_pct_outside_rings"] > 100 * SKEW_SHARE:
        why.append(f"{st['skewed_pct_outside_rings']} % of its quads skewed (an angle outside 45-135)")
    if st["ring_cells_outside_30_150_pct"] > 100 * RING_SKEW_SHARE:
        why.append(f"{st['ring_cells_outside_30_150_pct']} % of its ring cells skewed (an angle outside 30-150)")
    if st["edges_outside_half_to_1.5_h_pct"] > 100 * SIZE_SHARE:
        why.append(f"{st['edges_outside_half_to_1.5_h_pct']} % of its edges far off the size asked")
    return st, why


def _edge_count(cells: list[list[int]]) -> dict:
    cnt: dict = {}
    for c in cells:
        for a, b in zip(c, c[1:] + c[:1]):
            cnt[frozenset((a, b))] = cnt.get(frozenset((a, b)), 0) + 1
    return cnt


def _line_S(G: np.ndarray, F: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Points F on the closed line G: (arclength of the nearest place, distance to it)."""
    E = np.roll(G, -1, axis=0) - G
    seg = np.linalg.norm(E, axis=1)
    cs = np.concatenate([[0.0], np.cumsum(seg)])
    L2 = np.maximum(seg * seg, 1e-18)
    S, D = np.zeros(len(F)), np.zeros(len(F))
    for q, p in enumerate(np.atleast_2d(F)):
        f = np.clip(np.sum((p - G) * E, axis=1) / L2, 0, 1)
        dd = np.linalg.norm(p - G - f[:, None] * E, axis=1)
        k = int(np.argmin(dd))
        S[q], D[q] = cs[k] + f[k] * seg[k], dd[k]
    return S, D


def conform(res: dict, U, loops, keep) -> dict:
    """The built plate `res` fitted to the given nodes of the loops `keep` (indices into loops; 0 is the outline): a
    face's edge that it shares with a neighbour keeps the neighbour's nodes exactly. Each built node on such a loop
    is moved onto the given node it matches (in order along the loop); a given node with no match is put into the
    cell edge it lies on (that cell becomes a quad and a triangle), a built node with no match is merged into the
    next one (its cell becomes a triangle). Adds "given": {loop index: the plate's node at each given node}."""
    U = np.asarray(U, dtype=float)
    loops = [np.asarray(lp, dtype=int) for lp in loops]
    h = float(res["h"])
    P = [np.asarray(p, dtype=float) for p in res["P"]]
    cells = [list(c) for c in res["cells"]]
    tags = list(res["tags"])
    fixed = set(res["fixed"])
    said = list(res["said"])
    stats = dict(res["stats"])
    given: dict[int, list[int]] = {}
    moved = added = merged = 0

    def fail(why_: str) -> dict:
        stats["verdict"] = "keep the first mesh: " + why_
        return {**res, "stats": stats, "said": said + [why_], "given": {}}

    def cycles() -> list[list[int]]:
        cnt: dict = {}
        for c in cells:
            for a, b in zip(c, c[1:] + c[:1]):
                cnt.setdefault(frozenset((a, b)), []).append((a, b))
        nxt = {}
        for lst in cnt.values():
            if len(lst) == 1:
                nxt.setdefault(lst[0][0], []).append(lst[0][1])
        out = []
        while any(nxt.values()):
            s = next(a for a, l_ in nxt.items() if l_)
            cyc, cur = [], s
            while True:
                cyc.append(cur)
                if not nxt.get(cur):
                    break
                cur = nxt[cur].pop()
                if cur == s:
                    break
            out.append(cyc)
        return out

    for k in keep:
        G = U[loops[k]]
        ng = len(G)
        best = None
        for cyc in cycles():
            S_, D_ = _line_S(G, np.asarray([P[v] for v in cyc]))
            if float(D_.max()) < 0.35 * h and (best is None or len(cyc) > len(best[0])):
                best = (cyc, S_)
        if best is None:
            return fail(f"loop {k}: no edge of the built plate lies on it")
        cyc, Sb = best
        if np.sum((np.roll(Sb, -1) - Sb) > 0) < 0.5 * len(cyc):     # (the built edge taken the way the given loop runs)
            cyc, Sb = cyc[::-1], Sb[::-1]
        seg = np.linalg.norm(np.roll(G, -1, axis=0) - G, axis=1)
        Sg = np.concatenate([[0.0], np.cumsum(seg)])[:-1]
        Lt = float(seg.sum())
        nb = len(cyc)
        B = np.asarray([P[v] for v in cyc])
        D = np.linalg.norm(B[:, None, :] - G[None, :, :], axis=2)
        i0, j0 = np.unravel_index(int(np.argmin(D)), D.shape)       # (the pair that already agrees best starts both)
        cyc = cyc[i0:] + cyc[:i0]
        sb = (np.concatenate([Sb[i0:], Sb[:i0]]) - Sg[j0]) % Lt
        sb[0] = 0.0
        gi = [(j0 + j) % ng for j in range(ng)]
        sg = (Sg[gi] - Sg[j0]) % Lt
        sb = np.where((np.arange(nb) > 0.5 * nb) & (sb < 0.25 * Lt), sb + Lt, sb)
        # in-order matching of built nodes 1..nb-1 with given nodes 1..ng-1 (a match costs the slide, in cells, squared)
        INF, SKIP = 1e18, 0.7
        f = np.full((nb + 1, ng + 1), INF)
        bk = np.zeros((nb + 1, ng + 1), dtype=np.int8)
        f[1, 1] = 0.0
        for i in range(1, nb + 1):
            jc = 1 + (i - 1) * (ng - 1) / max(nb - 1, 1)
            for j in range(max(1, int(jc) - 40), min(ng, int(jc) + 41) + 1):
                if i == 1 and j == 1:
                    continue
                c0 = INF
                if i > 1 and j > 1 and f[i - 1, j - 1] < INF:
                    c0, b0 = f[i - 1, j - 1] + ((sb[i - 1] - sg[j - 1]) / h) ** 2, 0
                if i > 1 and f[i - 1, j] + SKIP < c0:
                    c0, b0 = f[i - 1, j] + SKIP, 1
                if j > 1 and f[i, j - 1] + SKIP < c0:
                    c0, b0 = f[i, j - 1] + SKIP, 2
                if c0 < INF:
                    f[i, j], bk[i, j] = c0, b0
        if f[nb, ng] >= INF:
            return fail(f"loop {k}: its nodes could not be matched in order")
        ops, i, j = [], nb, ng
        while (i, j) != (1, 1):
            if bk[i, j] == 0:
                ops.append(("m", i - 1, j - 1))
                i, j = i - 1, j - 1
            elif bk[i, j] == 1:
                ops.append(("d", i - 1, -1))
                i -= 1
            else:
                ops.append(("i", -1, j - 1))
                j -= 1
        ops.append(("m", 0, 0))
        ops.reverse()
        match_b = {i_: j_ for o_, i_, j_ in ops if o_ == "m"}
        # a built node with no given node: merged into the nearer matched neighbour along the loop
        mb = sorted(match_b)
        rep: dict[int, int] = {}
        for o_, i_, _j in ops:
            if o_ != "d":
                continue
            lo_ = max([x for x in mb if x < i_], default=mb[-1])
            hi_ = min([x for x in mb if x > i_], default=mb[0])
            to = lo_ if abs(sb[i_] - sb[lo_]) <= abs((sb[hi_] if hi_ > i_ else Lt) - sb[i_]) else hi_
            rep[cyc[i_]] = cyc[to]
            merged += 1
        if rep:
            new_cells, new_tags = [], []
            for c, t_ in zip(cells, tags):
                c2 = [rep.get(v, v) for v in c]
                c2 = [v for q, v in enumerate(c2) if v != c2[q - 1]]
                if len(set(c2)) >= 3 and len(set(c2)) == len(c2):
                    new_cells.append(c2)
                    new_tags.append(t_ if len(c2) == len(c) else "edge")
            cells, tags = new_cells, new_tags
        ids = [-1] * ng
        for i_, j_ in match_b.items():
            v = cyc[i_]
            if float(np.linalg.norm(P[v] - G[gi[j_]])) > 1e-9:
                moved += 1
            P[v] = G[gi[j_]].copy()
            fixed.add(v)
            ids[gi[j_]] = v
        # a given node with no built node: put into the cell edge it lies on
        for j_ in range(ng):
            g = gi[j_]
            if ids[g] >= 0:
                continue
            a = next(ids[gi[x]] for x in range(j_ - 1, -1, -1) if ids[gi[x]] >= 0)
            b = next(ids[gi[x % ng]] for x in range(j_ + 1, ng + 1) if ids[gi[x % ng]] >= 0)
            hit = next((q for q, c in enumerate(cells)
                        if any({c[m], c[(m + 1) % len(c)]} == {a, b} for m in range(len(c)))), None)
            if hit is None:
                return fail(f"loop {k}: no cell edge to take a given node")
            c = cells[hit]
            m = next(m for m in range(len(c)) if {c[m], c[(m + 1) % len(c)]} == {a, b})
            c = c[m:] + c[:m]                                       # (c[0], c[1] is the edge)
            P.append(G[g].copy())
            n_ = len(P) - 1
            fixed.add(n_)
            ids[g] = n_
            added += 1
            if len(c) == 3:
                parts = [[c[0], n_, c[2]], [n_, c[1], c[2]]]
            else:
                o1 = [[c[0], n_, c[2], c[3]], [n_, c[1], c[2]]]
                o2 = [[n_, c[1], c[2], c[3]], [c[0], n_, c[3]]]

                def worst(q4):
                    V = np.asarray([P[v] for v in q4])
                    e = np.roll(V, -1, axis=0) - V
                    ep = np.roll(e, 1, axis=0)
                    L = np.maximum(np.linalg.norm(e, axis=1), 1e-12)
                    a_ = np.degrees(np.arccos(np.clip(-(ep * e).sum(axis=1) / (np.roll(L, 1) * L), -1, 1)))
                    return float(np.abs(a_ - 90).max())

                parts = o1 if worst(o1[0]) <= worst(o2[0]) else o2
                if worst(parts[0]) > 75:
                    parts = [[c[0], n_, c[3]], [n_, c[2], c[3]], [n_, c[1], c[2]]]
            cells[hit] = parts[0]
            t_old = tags[hit]
            tags[hit] = "edge"
            for extra in parts[1:]:
                cells.append(extra)
                tags.append("edge" if t_old != "ring" else "ring")
        given[int(k)] = ids
        one = {e for e, lst in _edge_count(cells).items() if lst == 1}
        if any(frozenset((a, b)) not in one for a, b in zip(ids, ids[1:] + ids[:1])):
            return fail(f"loop {k}: its edge did not come back whole")
    # ease the inside, measure, and give the verdict again
    nbrs: dict = {}
    cnt: dict = {}
    for c in cells:
        for a, b in zip(c, c[1:] + c[:1]):
            nbrs.setdefault(a, set()).add(b)
            nbrs.setdefault(b, set()).add(a)
            cnt[frozenset((a, b))] = cnt.get(frozenset((a, b)), 0) + 1
    bnd = {v for e, n_ in cnt.items() if n_ == 1 for v in e}
    free = [v for v in nbrs if v not in fixed and v not in bnd]
    for _ in range(10):
        for v in free:
            P[v] = 0.5 * P[v] + 0.5 * np.mean([P[x] for x in nbrs[v]], axis=0)
    PP = np.asarray(P)
    st, why = _measure(PP, cells, h, tags)
    stats.update(st)
    if stats.get("open_edges_inside"):
        why.append(f"{stats['open_edges_inside']} open edges")
    stats["edge_nodes"] = {"moved": moved, "added": added, "merged": merged}
    stats["verdict"] = "ok" if not why else "keep the first mesh: " + ", ".join(why)
    said.append(f"shared edge nodes kept: {moved} built nodes moved onto them, {added} put in, {merged} merged away")
    return {**res, "P": PP, "cells": cells, "tags": tags, "fixed": fixed, "stats": stats, "said": said, "given": given}


#: PLATE-9: a curved face is built only where its flat map keeps the edge lengths: the 2nd and 98th percentile of
#: flat length over true length stay inside this band (a face that cannot unroll - a dome, a saddle - is refused)
FLAT_STRETCH = (0.9, 1.1)


def lay_flat(P: np.ndarray, cells: list[list[int]]) -> tuple[np.ndarray, tuple[float, float]]:
    """PLATE-9: a curved face's own mesh (points P (n, 3), cells of local node indices) laid flat: a least-squares
    conformal map (each quad cut both ways, two far nodes pinned), scaled so the flat edges are as long as the true
    ones. Returns ((n, 2) flat points, (2nd, 98th percentile of flat / true edge length))."""
    from scipy.sparse import bmat, coo_matrix
    from scipy.sparse.linalg import lsqr

    tris: list[list[int]] = []
    for c in cells:
        if len(c) == 3:
            tris.append(list(c))
        else:
            a, b, c_, d = c
            tris += [[a, b, c_], [a, c_, d], [a, b, d], [b, c_, d]]
    T = np.asarray(tris, dtype=np.int64)
    A, B, C = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    l1 = np.linalg.norm(B - A, axis=1)
    nrm = np.cross(B - A, C - A)
    a2 = np.linalg.norm(nrm, axis=1)
    ok = (l1 > 1e-12) & (a2 > 1e-12)
    T, A, B, C, l1, nrm, a2 = T[ok], A[ok], B[ok], C[ok], l1[ok], nrm[ok], a2[ok]
    x1 = (B - A) / l1[:, None]
    y1 = np.cross(nrm / a2[:, None], x1)
    xc, yc = np.einsum("ij,ij->i", C - A, x1), np.einsum("ij,ij->i", C - A, y1)
    zero = np.zeros(len(T))
    w = 1.0 / np.sqrt(a2)
    Wr = np.stack([xc - l1, -xc, l1], axis=1) * w[:, None]
    Wi = np.stack([yc, -yc, zero], axis=1) * w[:, None]
    m, n = len(T), len(P)
    rows = np.repeat(np.arange(m), 3)
    Mr = coo_matrix((Wr.ravel(), (rows, T.ravel())), shape=(m, n)).tocsc()
    Mi = coo_matrix((Wi.ravel(), (rows, T.ravel())), shape=(m, n)).tocsc()
    p0 = int(np.argmax(np.linalg.norm(P - P.mean(axis=0), axis=1)))
    p1 = int(np.argmax(np.linalg.norm(P - P[p0], axis=1)))
    free = np.asarray([i for i in range(n) if i not in (p0, p1)], dtype=np.int64)
    d = float(np.linalg.norm(P[p1] - P[p0]))
    up = np.zeros(n)
    up[p1] = d
    rhs = -np.concatenate([Mr @ up, Mi @ up])
    sol = lsqr(bmat([[Mr[:, free], -Mi[:, free]], [Mi[:, free], Mr[:, free]]]).tocsr(), rhs,
               atol=1e-12, btol=1e-12, iter_lim=20000)[0]
    U = np.zeros((n, 2))
    U[free, 0], U[free, 1] = sol[:len(free)], sol[len(free):]
    U[p1] = (d, 0.0)
    E = np.asarray(sorted({(min(a, b), max(a, b)) for c in cells for a, b in zip(c, list(c[1:]) + [c[0]], strict=True)}))
    l3 = np.linalg.norm(P[E[:, 0]] - P[E[:, 1]], axis=1)
    l2 = np.linalg.norm(U[E[:, 0]] - U[E[:, 1]], axis=1)
    U *= float((l3 * l2).sum() / max(float((l2 * l2).sum()), 1e-30))
    r = np.linalg.norm(U[E[:, 0]] - U[E[:, 1]], axis=1) / np.maximum(l3, 1e-12)
    return U, (float(np.percentile(r, 2)), float(np.percentile(r, 98)))


def lift(P2: np.ndarray, uv: np.ndarray, cells: list[list[int]], P3: np.ndarray) -> np.ndarray:
    """PLATE-9: each flat point's place on the face: in the first mesh's cell it lies in (each quad cut in two), by
    its weights there; a point outside every cell (on a rim laid again) takes the nearest cell's edge."""
    from scipy.spatial import cKDTree

    tris: list[list[int]] = []
    for c in cells:
        tris.append(list(c[:3]))
        if len(c) == 4:
            tris.append([c[0], c[2], c[3]])
    T = np.asarray(tris, dtype=np.int64)
    A, B, C = uv[T[:, 0]], uv[T[:, 1]], uv[T[:, 2]]
    P2 = np.asarray(P2, dtype=float).reshape(-1, 2)
    if not len(P2):
        return np.zeros((0, 3))
    near = cKDTree((A + B + C) / 3.0).query(P2, k=min(16, len(T)))[1].reshape(len(P2), -1)
    a = A[near]
    v0, v1, v2 = B[near] - a, C[near] - a, P2[:, None, :] - a
    den = v0[..., 0] * v1[..., 1] - v0[..., 1] * v1[..., 0]
    den = np.where(np.abs(den) < 1e-30, 1e-30, den)
    w1 = (v2[..., 0] * v1[..., 1] - v2[..., 1] * v1[..., 0]) / den
    w2 = (v0[..., 0] * v2[..., 1] - v0[..., 1] * v2[..., 0]) / den
    w0 = 1.0 - w1 - w2
    pick = np.argmax(np.minimum(np.minimum(w0, w1), w2), axis=1)
    i = np.arange(len(P2))
    Wt = np.clip(np.stack([w0[i, pick], w1[i, pick], w2[i, pick]], axis=1), 0.0, None)
    Wt /= Wt.sum(axis=1, keepdims=True)
    return (Wt[:, :, None] * P3[T[near[i, pick]]]).sum(axis=1)


def build_one(X: np.ndarray, conn: list[list[int]], reg: list[int], ee: dict, *, low_mm: float | None = None,
              wished=(), judge_triangles: bool = True, judge_size: bool = True, need_hole: bool = True,
              flat_only: bool = True):
    """One FLAT face (its elements `reg` of the mesh X / conn; ee: edge -> elements) built again in sections.
    Returns the why it keeps its cells (a string), or {"new_pts": (n, 3) rows for nodes numbered len(X), len(X)+1,
    ..., "quads", "trias" (node indices, the face's own way round), "stats", "holes", "shared_loops",
    "triangles_before"}. judge_triangles=False: a plate with more triangles than the first mesh is returned too
    (whoever asked judges it). judge_size=False: so is a plate whose ONLY fault is the share of its edges off the
    size asked (cells graded out from a shared edge with its own spacing); "off_size_pct" says how many.
    PLATE-9: need_hole=False builds a face with no hole too; flat_only=False builds a gently curved face - laid flat
    (lay_flat), built, its new nodes lifted back onto the first mesh (lift; "curved" True: whoever asked puts them
    on the CAD) - and refuses one that does not lie flat without stretching or folding."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    if len(reg) > PLATE_MAX:
        return f"{len(reg)} cells, over the {PLATE_MAX} this step takes"
    nodes = sorted({v for e in reg for v in conn[e]})
    loc = {v: i for i, v in enumerate(nodes)}
    Pk = X[nodes]
    c = Pk.mean(axis=0)
    vt = np.linalg.svd(Pk - c, full_matrices=False)[2]
    e1, e2, nrm = vt[0], vt[1], vt[2]
    h = float(np.median([np.linalg.norm(X[conn[e][i]] - X[conn[e][i - 1]]) for e in reg for i in range(len(conn[e]))]))
    off = float(np.abs((Pk - c) @ nrm).max())
    curved = off > FLAT_CELLS * h
    cells_loc = [[loc[v] for v in conn[e]] for e in reg]
    if curved and flat_only:
        return f"not flat ({off:.2f} mm off its plane)"
    if curved:
        try:
            uv, stretch = lay_flat(Pk, cells_loc)
        except Exception as exc:  # noqa: BLE001 - said: the face keeps its cells
            return f"it could not be laid flat ({type(exc).__name__})"
        if not np.isfinite(uv).all() or stretch[0] < FLAT_STRETCH[0] or stretch[1] > FLAT_STRETCH[1]:
            return (f"it is curved two ways: laid flat its edges would be {100 * stretch[0]:.0f}-{100 * stretch[1]:.0f} % "
                    "of their true length")
    else:
        uv = np.stack([(Pk - c) @ e1, (Pk - c) @ e2], axis=1)

    def area2(ids):
        V = uv[ids]
        return 0.5 * float(np.sum(V[:, 0] * np.roll(V[:, 1], -1) - np.roll(V[:, 0], -1) * V[:, 1]))

    if sum(area2([loc[v] for v in conn[e]]) for e in reg) < 0:         # (counter-clockwise in the plane = the face's own way)
        e2 = -e2
        uv[:, 1] *= -1
    if curved and any(area2(cl) <= 0 for cl in cells_loc):
        return "it folds over itself when laid flat"
    loops = RT._loops(conn, frozenset(reg))
    loops.sort(key=lambda lp: -abs(area2([loc[v] for v in lp])))
    if not loops:
        return "no edge found round it"
    if len(loops) < 2 and need_hole:
        return "no hole found in it"
    for lp in loops[1:]:
        c_h = X[lp].mean(axis=0)
        r_h = float(np.linalg.norm(X[lp] - c_h, axis=1).mean())
        if any(float(np.linalg.norm(np.asarray(at, dtype=float) - c_h)) < 0.5 * r_h for at in wished):
            return "a hole of it has rings asked for: laid as asked by the washers step"
    shared = [i for i, lp in enumerate(loops)
              if any(len(ee[(min(a, b), max(a, b))]) > 1 for a, b in zip(lp, lp[1:] + lp[:1]))]
    res = build_plate(uv, [[loc[v] for v in lp] for lp in loops], h, keep=shared)
    st = res["stats"]
    tri_old = sum(1 for e in reg if len(conn[e]) == 3)
    off = st.get("edges_outside_half_to_1.5_h_pct", 0.0)
    size_only = st["verdict"] == f"keep the first mesh: {off} % of its edges far off the size asked"
    if st["verdict"] != "ok" and not (size_only and not judge_size):
        return st["verdict"].replace("keep the first mesh: ", "the built plate had ")
    if judge_triangles and st["triangles"] > tri_old + max(2.0, TRI_ROOM * st["cells"]):
        return f"the built plate had {st['triangles']} triangles, the first mesh {tri_old}"
    if low_mm and st["edge_mm"][0] < 0.98 * float(low_mm):
        return f"the built plate had an edge of {st['edge_mm'][0]} mm, under the shortest edge asked ({low_mm:g} mm)"
    gid: dict[int, int] = {}
    for i_lp, ids in res.get("given", {}).items():
        for v, pid in zip(loops[i_lp], ids):
            gid[int(pid)] = int(v)
    if len(set(gid.values())) != len(gid) or any(i not in res.get("given", {}) for i in shared):
        return "a shared edge node could not be kept"
    P3 = lift(res["P"], uv, cells_loc, Pk) if curved else c + res["P"][:, :1] * e1 + res["P"][:, 1:2] * e2
    fresh = [v for v in sorted({int(v) for cl in res["cells"] for v in cl}) if v not in gid]
    for j, v in enumerate(fresh):
        gid[v] = len(X) + j
    cells = [[gid[int(v)] for v in cl] for cl in res["cells"]]
    return {"new_pts": np.asarray([P3[v] for v in fresh], dtype=float).reshape(-1, 3),
            "quads": [cl for cl in cells if len(cl) == 4], "trias": [cl for cl in cells if len(cl) == 3],
            "stats": st, "holes": sum(1 for i in range(1, len(loops)) if i not in shared),
            "shared_loops": len(shared), "triangles_before": tri_old,
            "off_size_pct": off if size_only else 0.0, "h": h,
            "cells_before": len(reg), "curved": bool(curved)}


def build_faces(xyz, Q, T, face_of, *, log=None, low_mm: float | None = None, skip=None, wished=()):
    """Every FLAT face of the first mesh with holes in it, built again directly in sections (build_plate) in place of
    its first-mesh cells. A loop of the face that it shares with a neighbouring face keeps its nodes exactly; a free
    loop (a hole's rim, a free outer edge) is given the plate's own nodes. A face is taken only when the plate's
    verdict is "ok" and it has no more triangles than the first mesh had there (plus TRI_ROOM of its cells); any
    other face keeps its cells, and the run says why - one bad face never ends a run. wished: the centres (mm) of
    holes the plan or the user's words ask something of (two rings, a washer so wide): a face with one of those is
    left to the washers step, which lays what was asked.
    Returns (xyz, Q, T, face_of, info); info["remap"] is shell_first_washer.carry's."""
    from meshpipeline.engines.gmsh import shell_first_washer as SFW
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    X = np.asarray(xyz, dtype=float)
    Q = np.asarray(Q, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(T, dtype=np.int64).reshape(-1, 3)
    F = np.asarray(face_of, dtype=np.int64)
    info: dict = {"faces": 0, "built": [], "kept": [], "n_in": len(X), "remap": np.arange(len(X))}
    conn = SFW._elements(Q, T)
    todo = SFW.holes_of(conn, F)
    skip = set(skip or ())
    if not todo:
        return X, Q, T, F, info
    ee = RT._edge_elems(conn)
    nq = len(Q)
    new_pts: list = []
    drop: set[int] = set()
    add_q: list = []
    add_t: list = []
    fq: list = []
    ft: list = []
    for k in sorted(todo):
        if int(k) in skip:
            continue
        info["faces"] += 1
        try:
            reg = np.flatnonzero(F == k).tolist()
            got = build_one(X, conn, reg, ee, low_mm=low_mm, wished=wished)
        except Exception as exc:  # noqa: BLE001 - one face never ends the run: it keeps its cells, told
            got = f"the plate build failed here ({type(exc).__name__}: {str(exc)[:160]})"
            if os.environ.get("HEXERA_SHELL_PLATE_DEBUG"):
                raise
        if isinstance(got, str):
            info["kept"].append({"face": int(k), "why": got})
            if log is not None:
                log.append(f"plate build, face {int(k)}: keeps its first-mesh cells ({got})")
            continue
        st = got["stats"]
        shift = len(new_pts)                                          # (this face's new nodes come after the others')
        n0 = len(X)
        add_q += [[v + shift if v >= n0 else v for v in cl] for cl in got["quads"]]
        add_t += [[v + shift if v >= n0 else v for v in cl] for cl in got["trias"]]
        fq += [int(k)] * len(got["quads"])
        ft += [int(k)] * len(got["trias"])
        new_pts += list(got["new_pts"])
        drop |= set(reg)
        info["built"].append({"face": int(k), "holes": got["holes"], "cells": int(st["cells"]),
                              "cells_before": got["cells_before"], "triangles": int(st["triangles"]),
                              "triangles_before": got["triangles_before"], "edge_mm": st["edge_mm"],
                              "quad_angles_deg": st["quad_angles_deg"], "shared_loops": got["shared_loops"],
                              "edge_nodes": st.get("edge_nodes", {})})
        if log is not None:
            log.append(f"plate build, face {int(k)}: built in sections - {st['cells']} cells ({got['cells_before']} "
                       f"before), {st['triangles']} triangles ({got['triangles_before']} before), {got['holes']} "
                       f"hole(s) each in one ring")
    if not drop:
        return X, Q, T, F, info
    X = np.vstack([X, np.asarray(new_pts, dtype=float).reshape(-1, 3)])
    keep_q = [e for e in range(nq) if e not in drop]
    keep_t = [e for e in range(len(T)) if nq + e not in drop]
    F = np.concatenate([F[:nq][keep_q], np.asarray(fq, dtype=np.int64), F[nq:][keep_t], np.asarray(ft, dtype=np.int64)])
    Q = np.vstack([Q[keep_q], np.asarray(add_q, dtype=np.int64).reshape(-1, 4)])
    T = np.vstack([T[keep_t], np.asarray(add_t, dtype=np.int64).reshape(-1, 3)])
    used = np.zeros(len(X), dtype=bool)
    used[Q.ravel()] = True
    used[T.ravel()] = True
    remap = -np.ones(len(X), dtype=np.int64)
    remap[used] = np.arange(int(used.sum()))
    info["remap"] = remap
    return X[used], remap[Q], remap[T], F, info
