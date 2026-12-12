# Responsibility: CLEAN FREE FACES (SHMESH-110/111): a face no structured step took (no washer grid, no mapped grid,
# no strip) is meshed again by gmsh's quasi-structured quad algorithm (11) - the cross-field quad mesher whose
# elements run in rows along the face's edges with few irregular nodes, as an engineer's hand mesh looks - in place
# of the Frontal-Delaunay triangles Blossom paired into quads ("crazy paving"). Only the face's inside changes: its
# boundary keeps every node the main mesh put on it (the faces beside it, gridded or free, are untouched), and the
# face keeps its new mesh only where that mesh has about as many elements, no more poor ones, and fewer irregular
# nodes; otherwise its first mesh stands.
# How: gmsh's algorithm 11 works on a whole model and splits every edge in two at its end (a triangle mesh cut into
# quads at its midpoints, every curve's count made odd first), so the chosen faces are meshed in a model of their
# own: the main model's geometry is written once (BREP) and read into a second model with only those faces kept;
# each boundary curve there is given half the main mesh's segments on it (a curve of 4k cut in two at a node; an odd
# curve one segment more, its extra node taken out after: one triangle), and each boundary node is set exactly onto
# the main mesh's node of its place. The faces' new elements then replace their first mesh in the main model, before
# anything reads it.
# Boundaries: works on the gmsh session the shell adapter built (engines/gmsh/shell_adapter.py), in that process;
# writes one temporary BREP file, removed after. Deterministic with QQS_TOPO = 110 (gmsh's cavity remeshing, left
# out, stops at a clock). Never raises: a failure keeps the first mesh.
# Collaborates with: engines/gmsh/shell_adapter.py (calls even_curves before the 2D mesh, remesh after it).
from __future__ import annotations

import logging
import math
import os
import pickle
import re
import select
import signal
import tempfile
import time
import traceback
from collections import Counter, defaultdict

import numpy as np

logger = logging.getLogger(__name__)

#: SHMESH-110: free faces meshed again as quasi-structured quads (SHMESH-114: region by region when REGION). ON since
#: round 4 (SHMESH-120..136: the whole part in the model, SHMESH-136's safety net). Before, off: on six public sheet
#: parts (2 Dec) it took the irregular inside nodes 20.9 -> 18.9% on a flanged pan, 21.6 -> 21.2% on a hat rail,
#: 19.3 -> 20.0% on a beaded panel and left three others as they were, for 5% to 60% more seconds; with gmsh's
#: cavity remeshing (QQS_TOPO None, not the same mesh every time) a slotted bracket went 10.6 -> 2.2%
CLEAN_FREE = True
#: the quad mesher's elements come out about this share of the size it is given (measured: 0.47 on a flat plate at a
#: uniform 8 mm, 0.38 with gmsh's curvature sizing on, about 0.6 from the first mesh's own local sizes): it is given
#: the sizes over this, and a face whose count still comes out off is meshed once more with the sizes scaled
QQS_SHRINK = 0.6
#: a face keeps its new mesh only with its element count within this share of its first mesh's
COUNT_BAND = (0.7, 1.45)
#: ... no element with a scaled Jacobian under MIN_JACOBIAN, and no more elements under POOR_JACOBIAN than the first
#: mesh had, give or take POOR_SPARE or POOR_SHARE of its elements (the clean-up after the mesh still works on them)
MIN_JACOBIAN = 0.2
POOR_JACOBIAN = 0.5
POOR_SPARE = 2
POOR_SHARE = 0.01
#: ... and its irregular inside nodes at most this share of the first mesh's
IRREGULAR_SHARE = 0.8
#: faces under this many elements in their first mesh are left as they are (nothing to clean)
MIN_ELEMENTS = 12
#: the quad mesher slides a boundary node along its curve; it is set back onto its main node when it moved at most
#: this share of the segments beside it (else the face keeps its first mesh)
SLIDE_MAX = 0.75
#: the inside nodes are then evened this many times (each to the middle of its neighbours, back onto the face)
SMOOTH_ROUNDS = 4
#: the seconds the re-meshes of one shell mesh may take in all, and one copy's mesh at most: each copy is meshed in a
#: forked process stopped at its time (gmsh's mesher can hang on a face with no way back to Python), its faces then
#: keeping their first mesh
CLEAN_BUDGET_S = 180.0
COPY_MAX_S = 90.0
#: a flat face's inside nodes placed afresh from its new elements (`_place`), the same every time
PLACE_FLAT = True
#: faces meshed once more alone when the mesher changed a curve's count in the copy of them all, or its count came out
#: off its first mesh's (then at most COUNT_TRIES times, its sizes scaled by the root of the counts' ratio each time)
ALONE_MAX = 40
COUNT_TRIES = 3
#: gmsh's Mesh.QuadqsTopologyOptimizationMethods: 110 = its patterns on simple faces and its disk remeshing, without
#: its cavity remeshing. The cavity remeshing leaves the fewest irregular nodes (a plate with three holes: 10 against
#: 82 of 2,011 quads; Frontal-Delaunay paired: 164 of 716) but stops at a clock inside gmsh, so the same face comes
#: out differently on a busy machine (6 runs side by side: 6 different node places, 1 of 6 other elements); without
#: it the mesh is the same every time. None: gmsh's own (all three)
QQS_TOPO: int | None = 110
#: the quad mesher's sizes: "local" its first mesh's own local sizes (each node its edges' mean length); "constant"
#: each face one size, its first mesh's mean; None: the sizes come in from its edges (the mesher halves what it is
#: given, and its edges are given half their counts) under the face's own size
QQS_FIELD: str | None = "local"
#: gmsh's Mesh.QuadqsSizemapMethod (None: gmsh's own, which reads the sizes off the first triangulation)
QQS_SIZEMAP: int | None = None
#: at most this many faces a mesh (the rest keep their first mesh, said)
MAX_FACES = 400


def even_curves(gmsh, faces: list[int], fixed: set[int], floor: dict[int, float]
                ) -> tuple[list[int], set[int], dict[str, int]]:
    """SHMESH-111: the faces to clean take an even count on every curve where they can (their boundary is handed to
    the quad mesher at half its nodes; an odd curve costs the face one triangle, SHMESH-110). After the 1D mesh each
    odd curve of these faces takes one segment more, unless it is in `fixed` (a count another step set), its
    segments would come out under the floor of a face it bounds, or a face across it that is not to be cleaned keeps
    its count. Returns (the faces whose curves are now all even, the curves given a segment more, {why a curve was
    left odd: count}). The 1D mesh is cleared when any curve changed."""
    gmsh.model.mesh.generate(1)
    seg: dict[int, int] = {}
    length: dict[int, float] = {}
    for _d, c in gmsh.model.getEntities(1):
        _t, _tags, nodes = gmsh.model.mesh.getElements(1, c)
        n = int(sum(len(x) for x in nodes) // 2) if nodes else 0
        seg[c] = n
        length[c] = float(gmsh.model.occ.getMass(1, c)) if n else 0.0
    bound = {t: sorted({abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False)}) for t in faces}
    faces_of: dict[int, list[int]] = defaultdict(list)
    for t in sorted(gmsh.model.getEntities(2)):
        for _d, c in gmsh.model.getBoundary([t], oriented=False):
            faces_of[abs(int(c))].append(int(t[1]))
    cand = set(faces)
    new: dict[int, int] = {}
    why: dict[int, str] = {}
    for c in sorted({c for t in faces for c in bound[t]}):
        if seg.get(c, 0) % 2 == 0:
            continue
        if c in fixed or seg.get(c, 0) <= 0:
            why[c] = "another step set its count"
        elif length[c] / (seg[c] + 1) < max(floor.get(f, 0.0) for f in faces_of[c]):
            why[c] = "too short for one segment more"
        elif not all(f in cand or f not in floor for f in faces_of[c]):
            why[c] = "the face across keeps its count"
        else:
            new[c] = seg[c] + 1
    bumped = set(new)
    for c in sorted(bumped):
        gmsh.model.mesh.setTransfiniteCurve(c, new[c] + 1)
    if bumped:
        gmsh.model.mesh.clear()
    out_why: dict[str, int] = {}
    for w in why.values():
        out_why[w] = out_why.get(w, 0) + 1
    return sorted(t for t in faces if not any(c in why for c in bound[t])), bumped, out_why


def _chain(gmsh, c: int) -> tuple[list[int], np.ndarray] | None:
    """The main mesh's nodes along curve c, end to end (tags, xyz model units); None when its segments do not make
    one open or closed chain."""
    _t, _tags, nodes = gmsh.model.mesh.getElements(1, c)
    if not nodes:
        return None
    seg = np.concatenate([np.asarray(x, dtype=np.int64) for x in nodes]).reshape(-1, 2)
    nxt = {int(a): int(b) for a, b in seg}
    if len(nxt) != len(seg):
        return None
    heads = set(nxt) - set(nxt.values())
    s = min(heads) if heads else int(seg[0][0])
    if not heads:
        # a closed curve: its chain starts and ends at the node of its one point
        ends = [abs(int(p)) for _d, p in gmsh.model.getBoundary([(1, c)], oriented=False)]
        if ends:
            pn, _x, _p = gmsh.model.mesh.getNodes(0, ends[0])
            if len(pn) and int(pn[0]) in nxt:
                s = int(pn[0])
    order = [s]
    while order[-1] in nxt and len(order) <= len(seg):
        order.append(nxt[order[-1]])
        if order[-1] == s:
            break
    if len(order) != len(seg) + 1:
        return None
    tags, xyz, _p = gmsh.model.mesh.getNodes(1, c, includeBoundary=True)
    at = {int(t): i for i, t in enumerate(tags)}
    p = np.asarray(xyz, dtype=float).reshape(-1, 3)
    if any(t not in at for t in order):
        return None
    return order, p[[at[t] for t in order]]


def _jac(P: np.ndarray, normal: np.ndarray) -> float:
    """The smallest scaled Jacobian of a quad (corner cross products over edge lengths), signed by `normal`."""
    worst = 1.0
    for i in range(4):
        a = P[(i + 1) % 4] - P[i]
        b = P[(i - 1) % 4] - P[i]
        cr = np.cross(a, b)
        den = float(np.linalg.norm(a) * np.linalg.norm(b))
        val = float(cr @ normal) / den if den > 0 else -1.0
        worst = min(worst, val)
    return worst


def _normals(gmsh, t: int, pts: np.ndarray) -> np.ndarray:
    """The face's unit normals at the points nearest `pts` (model units) on it."""
    if not len(pts):
        return np.zeros((0, 3))
    _on, uv = gmsh.model.getClosestPoint(2, t, np.asarray(pts, dtype=float).ravel().tolist())
    n = np.asarray(gmsh.model.getNormal(t, list(uv)), dtype=float).reshape(-1, 3)
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-300)


def _project_near(gmsh, t: int, uv: np.ndarray, Y: np.ndarray, steps: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """SHMESH-129: the points Y (k, 3) put onto face t from parameters uv (k, 2) near them - a few Newton steps on the
    face's own derivatives (gmsh's getClosestPoint starts from nothing each time: most of a curved panel's time).
    Returns (points on the face, their parameters)."""
    U = np.asarray(uv, dtype=float).reshape(-1, 2).copy()
    if not len(U):
        return np.zeros((0, 3)), U
    lo, hi = (np.asarray(b, dtype=float) for b in gmsh.model.getParametrizationBounds(2, int(t)))
    span = np.maximum(hi - lo, 1e-300)
    for _k in range(steps):
        S = np.asarray(gmsh.model.getValue(2, int(t), U.ravel().tolist()), dtype=float).reshape(-1, 3)
        D = np.asarray(gmsh.model.getDerivative(2, int(t), U.ravel().tolist()), dtype=float).reshape(-1, 6)
        Su, Sv = D[:, :3], D[:, 3:]
        r = Y - S
        a, b, c = (Su * Su).sum(1), (Su * Sv).sum(1), (Sv * Sv).sum(1)
        e, f = (Su * r).sum(1), (Sv * r).sum(1)
        det = a * c - b * b
        ok = np.abs(det) > 1e-300
        du = np.where(ok, (c * e - b * f) / np.where(ok, det, 1.0), 0.0)
        dv = np.where(ok, (a * f - b * e) / np.where(ok, det, 1.0), 0.0)
        # (a step at most a tenth of the parameter range: a far point is not pulled across the face)
        step = np.column_stack([du, dv])
        step = np.clip(step, -0.1 * span, 0.1 * span)
        U = U + step
    P = np.asarray(gmsh.model.getValue(2, int(t), U.ravel().tolist()), dtype=float).reshape(-1, 3)
    return P, U


def _quad_normals(gmsh, t: int, quads: list, xyz, uv: dict) -> np.ndarray:
    """SHMESH-129: the face's unit normal for each quad (node tags), cheaply: a plane's one normal; else the mean of the
    normals at its inside nodes' own parameters (uv: tag -> (u, v), no projection), and only a quad with no inside
    node projected (_normals). It was each quad's centre projected onto the face - a third of a curved panel's time."""
    if not quads:
        return np.zeros((0, 3))
    P = np.asarray([[xyz[v] for v in q] for q in quads], dtype=float)
    if gmsh.model.getType(2, int(t)) == "Plane":
        n0 = _normals(gmsh, t, P[:1].mean(axis=1))
        return np.repeat(n0, len(quads), axis=0)
    tags = sorted({v for q in quads for v in q if v in uv})
    N: dict = {}
    if tags:
        nn = np.asarray(gmsh.model.getNormal(int(t), [float(x) for v in tags for x in uv[v]]), dtype=float)
        N = dict(zip(tags, nn.reshape(-1, 3), strict=True))
    out = np.zeros((len(quads), 3))
    miss = []
    for i, q in enumerate(quads):
        got = [N[v] for v in q if v in N]
        if got:
            out[i] = np.sum(got, axis=0)
        else:
            miss.append(i)
    if miss:
        out[miss] = _normals(gmsh, t, P[miss].mean(axis=1))
    return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-300)


def _jacs(P: np.ndarray, N: np.ndarray) -> np.ndarray:
    """Each quad's smallest scaled Jacobian (P: (k, 4, 3) corners, N: (k, 3) unit normals)."""
    a = np.roll(P, -1, axis=1) - P
    b = np.roll(P, 1, axis=1) - P
    cr = np.einsum("kij,kj->ki", np.cross(a, b), N)
    den = np.linalg.norm(a, axis=2) * np.linalg.norm(b, axis=2)
    return np.where(den > 0, cr / np.maximum(den, 1e-300), -1.0).min(axis=1)


def _place(X: np.ndarray, lq: list, lt: list, nb_: int) -> np.ndarray | None:
    """The inside nodes (X[nb_:]) each at the mean of the nodes it shares an element edge with, the boundary
    nodes (X[:nb_]) fixed: one sparse solve, so the same elements give the same places every time."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import spsolve

    n = len(X)
    m = n - nb_
    pairs = set()
    for e in list(lq) + list(lt):
        k = len(e)
        for i in range(k):
            a, b = int(e[i]), int(e[(i + 1) % k])
            pairs.add((min(a, b), max(a, b)))
    rows, cols, vals = [], [], []
    deg = np.zeros(m)
    rhs = np.zeros((m, 3))
    for a, b in sorted(pairs):
        for u, w in ((a, b), (b, a)):
            if u >= nb_:
                deg[u - nb_] += 1.0
                if w >= nb_:
                    rows.append(u - nb_)
                    cols.append(w - nb_)
                    vals.append(-1.0)
                else:
                    rhs[u - nb_] += X[w]
    if not m or (deg <= 0).any():
        return None
    rows += list(range(m))
    cols += list(range(m))
    vals += deg.tolist()
    A = coo_matrix((vals, (rows, cols)), shape=(m, m)).tocsc()
    try:
        sol = np.column_stack([spsolve(A, rhs[:, k]) for k in range(3)])
    except Exception:  # noqa: BLE001 - the mesher's own places stand
        return None
    if not np.isfinite(sol).all():
        return None
    Y = X.copy()
    Y[nb_:] = sol
    return Y


def _unfolded(gmsh, t: int, X: np.ndarray, lq: list, lt: list) -> bool:
    """Whether no quad's corner and no triangle turns against the face."""
    if lq:
        Q = np.asarray(lq, dtype=np.int64)
        if float(_jacs(X[Q], _normals(gmsh, t, X[Q].mean(axis=1))).min()) <= 0:
            return False
    if lt:
        T = np.asarray(lt, dtype=np.int64)
        N = _normals(gmsh, t, X[T].mean(axis=1))
        cr = np.cross(X[T[:, 1]] - X[T[:, 0]], X[T[:, 2]] - X[T[:, 0]])
        if float(np.einsum("ij,ij->i", cr, N).min()) <= 0:
            return False
    return True


def _smooth(gmsh, t: int, X: np.ndarray, lq: list, nb_: int, rounds: int, hold: set | None = None,
            until: float | None = None, uv: np.ndarray | None = None) -> None:
    """The inside nodes (X[nb_:]) evened in place: each moved to the middle of the nodes it shares an edge with, back
    onto the face, only where the worst of its quads is no worse after (a plain average folds quads in a concave
    corner). uv (SHMESH-129): the inside nodes' parameters on the face (X[nb_:]), updated in place - each moved
    node is put back onto the face from its own parameter, not projected from nothing."""
    Q = np.asarray(lq, dtype=np.int64)
    if uv is not None:
        uvd = {nb_ + i: tuple(uv[i]) for i in range(len(uv))}
        N = _quad_normals(gmsh, t, [tuple(q) for q in lq], X, uvd)
    else:
        N = _normals(gmsh, t, X[Q].mean(axis=1))
    nbr: dict[int, set[int]] = defaultdict(set)
    quads_of: dict[int, list[int]] = defaultdict(list)
    for k, q in enumerate(lq):
        for i in range(4):
            nbr[q[i]].update((q[(i + 1) % 4], q[(i - 1) % 4]))
            quads_of[q[i]].append(k)
    # (a node on no quad has nothing to judge a move by: it stays)
    ins = np.asarray([i for i in range(nb_, len(X)) if i not in (hold or set()) and quads_of.get(i)], dtype=np.int64)
    if not len(ins):
        return
    # (the neighbours as one flat list and where each node's begins: every node's mean in one step)
    lists = [np.asarray(sorted(nbr[i]), dtype=np.int64) for i in ins]
    flat = np.concatenate(lists)
    starts = np.concatenate([[0], np.cumsum([len(ls) for ls in lists])[:-1]]).astype(np.int64)
    counts = np.asarray([len(ls) for ls in lists], dtype=float)[:, None]
    groups = _apart(ins, [quads_of[int(i)] for i in ins], len(lq))
    for _r in range(rounds):
        if until is not None and time.monotonic() > until:
            break
        Y = np.add.reduceat(X[flat], starts, axis=0) / counts
        if uv is not None:
            Y, Uy = _project_near(gmsh, t, uv[ins - nb_], Y)
        else:
            on, _uv = gmsh.model.getClosestPoint(2, t, Y.ravel().tolist())
            Y = np.asarray(on, dtype=float).reshape(-1, 3)
        moved = 0
        for g, kk, at in groups:
            # (SHMESH-148: the nodes of a group share no quad, so each is judged on its own quads exactly as one at a
            # time - all at once; it was a Python step per node, a minute of a 28,000-element pan)
            nodes = ins[g]
            before = np.minimum.reduceat(_jacs(X[Q[kk]], N[kk]), at)
            old = X[nodes].copy()
            X[nodes] = Y[g]
            worse = np.minimum.reduceat(_jacs(X[Q[kk]], N[kk]), at) < before
            X[nodes[worse]] = old[worse]
            moved += int((~worse).sum())
            if uv is not None:
                ok = g[~worse]
                uv[ins[ok] - nb_] = Uy[ok]
        if not moved:
            break


def _apart(ins: np.ndarray, quads_of: list, n_quads: int) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """SHMESH-148: the nodes `ins` (each on the quads quads_of[j]) in groups no two of which share a quad, in order (a
    node joins the first group none of whose quads it is on): per group (its places in ins, its nodes' quads one after
    another, where each node's begin)."""
    used: list[np.ndarray] = []
    members: list[list[int]] = []
    for j in range(len(ins)):
        kk = np.asarray(quads_of[j], dtype=np.int64)
        for c, u in enumerate(used):
            if not u[kk].any():
                u[kk] = True
                members[c].append(j)
                break
        else:
            u = np.zeros(n_quads, dtype=bool)
            u[kk] = True
            used.append(u)
            members.append([j])
    out = []
    for m in members:
        per = [np.asarray(quads_of[j], dtype=np.int64) for j in m]
        at = np.concatenate([[0], np.cumsum([len(k) for k in per])[:-1]]).astype(np.int64)
        out.append((np.asarray(m, dtype=np.int64), np.concatenate(per), at))
    return out


def _face_measures(gmsh, t: int, xyz: np.ndarray, quads: list, trias: list, boundary: set
                   ) -> tuple[float, int, int, int]:
    """(worst scaled Jacobian of the quads against the face's own normal - signed, so a folded or flipped quad is
    negative -, inside nodes not on exactly four quads, +1/-1 the side the elements face, quads under POOR_JACOBIAN
    and triangles)."""
    worst = 1.0
    side = 0.0
    poor = len(trias)
    if quads:
        Q = np.asarray(quads, dtype=np.int64)
        N = _normals(gmsh, t, xyz[Q].mean(axis=1))
        own = np.cross(xyz[Q[:, 2]] - xyz[Q[:, 0]], xyz[Q[:, 3]] - xyz[Q[:, 1]])
        side = float(np.sign(np.sum(np.einsum("ij,ij->i", own, N))) or 1.0)
        for q, n in zip(Q, N, strict=True):
            j_ = _jac(xyz[q], side * n)
            worst = min(worst, j_)
            poor += int(j_ < POOR_JACOBIAN)
    count: dict[int, int] = defaultdict(int)
    tri_at: set[int] = set()
    for q in quads:
        for v in q:
            count[v] += 1
    for tr in trias:
        for v in tr:
            tri_at.add(v)
            count[v] += 1
    irr = sum(1 for v, k in count.items() if v not in boundary and (k != 4 or v in tri_at))
    return worst, irr, int(side), poor


def _map_curve(gmsh, sc: int, chain: tuple[list[int], np.ndarray], rev: bool, same: dict[int, int],
               extra: int = 0) -> int | None:
    """The copy's nodes on curve sc (the quad mesher numbers every node anew) to the main chain's nodes, by their
    place along it, into `same`; raises ValueError when the curve's count changed or a node slid too far. `extra` 1:
    the copy has one segment more than the main chain (an odd main count); the copy node that fits worst is left out
    and returned (its two segments are to be one)."""
    order, P = chain
    if rev:
        order, P = order[::-1], P[::-1]
    ch = _chain(gmsh, sc)
    if ch is None or len(ch[0]) != len(order) + extra:
        raise ValueError("the quad mesher changed a curve's count")
    o2, Q2 = list(ch[0]), ch[1]
    closed = o2[0] == o2[-1]
    if closed:
        # a closed curve: the copy's chain turned to start where the main one does, the same way round
        k0 = int(np.argmin(np.linalg.norm(Q2[:-1] - P[0], axis=1)))
        idx = list(range(k0, len(o2) - 1)) + list(range(0, k0)) + [k0]
        o2, Q2 = [o2[i] for i in idx], Q2[idx]
        if len(order) > 2 and np.linalg.norm(Q2[2] - P[2]) > np.linalg.norm(Q2[-3] - P[2]):
            o2, Q2 = o2[::-1], Q2[::-1]
    elif np.linalg.norm(Q2[0] - P[0]) > np.linalg.norm(Q2[-1] - P[0]):
        o2, Q2 = o2[::-1], Q2[::-1]
    # (the quad mesher slides boundary nodes along their curve: each is set back onto the main node of its
    # place, never more than SLIDE_MAX of the main segments beside it away)
    seg_main = np.linalg.norm(np.diff(P, axis=0), axis=1)
    near = np.maximum(np.minimum(np.concatenate([seg_main, seg_main[-1:]]), np.concatenate([seg_main[:1], seg_main])),
                      1e-300)
    dropped = None
    if extra:
        # the node left out: where the copy's nodes before it on their own main nodes, and after it on the one
        # before, slide least
        left = np.linalg.norm(Q2[:-1] - P, axis=1) / near
        right = np.linalg.norm(Q2[1:] - P, axis=1) / near
        pre = np.maximum.accumulate(left)
        suf = np.maximum.accumulate(right[::-1])[::-1]
        js = range(1, len(Q2) - 1)
        j = min(js, key=lambda j_: (max(float(pre[j_ - 1]), float(suf[j_])), j_))
        dropped = o2[j]
        o2 = o2[:j] + o2[j + 1:]
        Q2 = np.vstack([Q2[:j], Q2[j + 1:]])
    if float(np.max(np.linalg.norm(Q2 - P, axis=1) / near)) > SLIDE_MAX:
        raise ValueError("the quad mesher moved a boundary node too far along its curve")
    for x, y in zip(o2, order, strict=True):
        if same.get(x, y) != y:
            raise ValueError("a node of the copy is two main nodes")
    same.update(zip(o2, order, strict=True))
    return dropped


def _merge_at(d: int, quads: list[tuple[int, ...]], s_xyz: np.ndarray, s_at: dict[int, int]
              ) -> tuple[list[tuple[int, ...]], tuple[int, ...]] | None:
    """The two quads on boundary node d made one quad and one triangle without d (the five other corners split the
    way whose worst element is best); None when d is not on exactly two quads sharing an edge, or no split is
    unfolded."""
    on = [q for q in quads if d in q]
    if len(on) != 2:
        return None
    edges = {(q[i], q[(i + 1) % 4]) for q in on for i in range(4)}
    nxt = {a: b for a, b in edges if (b, a) not in edges}
    if d not in nxt or len(nxt) != 6:
        return None
    loop = [d]
    while len(loop) < 7 and nxt.get(loop[-1]) not in (None, d):
        loop.append(nxt[loop[-1]])
    if len(loop) != 6:
        return None
    v = loop[1:]                                    # the pentagon without d, in the quads' own turn
    P = s_xyz[[s_at[x] for x in v]]
    q0 = s_xyz[[s_at[x] for x in on[0]]]
    nrm = np.cross(q0[2] - q0[0], q0[3] - q0[1])
    nrm = nrm / max(float(np.linalg.norm(nrm)), 1e-300)
    best = None
    for i in range(5):
        ix_q = [(i + 2) % 5, (i + 3) % 5, (i + 4) % 5, i]
        ix_t = [i, (i + 1) % 5, (i + 2) % 5]
        jq = float(_jacs(P[ix_q][None], nrm[None])[0])
        pt = P[ix_t]
        jt = min(float(np.cross(pt[(k + 1) % 3] - pt[k], pt[(k + 2) % 3] - pt[k]) @ nrm)
                 / max(float(np.linalg.norm(pt[(k + 1) % 3] - pt[k]) * np.linalg.norm(pt[(k + 2) % 3] - pt[k])),
                       1e-300) for k in range(3)) / math.sin(math.pi / 3)
        score = min(jq, jt)
        if best is None or score > best[0]:
            best = (score, tuple(v[k] for k in ix_q), tuple(v[k] for k in ix_t))
    if best is None or best[0] <= 0:
        return None
    return [q for q in quads if d not in q] + [best[1]], best[2]


def remesh(gmsh, faces: list[int], size: dict[int, float], *, floor: float | None = None) -> dict:
    """SHMESH-110: mesh `faces` (main-model surface tags, already meshed) again by the quasi-structured quad mesher,
    each face kept only where its new mesh is better (module notes). `size`: each face's element size (model units),
    the cap on the mesher's sizes; `floor`: its smallest size. Returns {"tried", "kept", "why": {reason: count},
    "faces": [kept tags], "placed": flat faces placed afresh, "detail": per face [elements, worst Jacobian, irregular
    inside nodes, poor elements] first and new}."""
    out: dict = {"tried": 0, "kept": 0, "why": {}, "faces": []}

    def no(why: str, k: int = 1) -> None:
        out["why"][why] = out["why"].get(why, 0) + k

    if not faces:
        return out
    main = gmsh.model.getCurrent()
    # the first mesh of each face, and its curves' chains
    first: dict[int, dict] = {}
    chains: dict[int, tuple[list[int], np.ndarray]] = {}
    node_tags, coords, _p = gmsh.model.mesh.getNodes()
    tags = np.asarray(node_tags, dtype=np.int64)
    index = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
    index[tags] = np.arange(len(tags))
    xyz_all = np.asarray(coords, dtype=float).reshape(-1, 3)
    for t in faces[:MAX_FACES]:
        types, _et, conns = gmsh.model.mesh.getElements(2, t)
        quads = [tuple(int(v) for v in c) for et, cc in zip(types, conns, strict=True) if int(et) == 3
                 for c in np.asarray(cc, dtype=np.int64).reshape(-1, 4)]
        trias = [tuple(int(v) for v in c) for et, cc in zip(types, conns, strict=True) if int(et) == 2
                 for c in np.asarray(cc, dtype=np.int64).reshape(-1, 3)]
        if len(quads) + len(trias) < MIN_ELEMENTS:
            continue
        curves = sorted({abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False)})
        bnd: set[int] = set()
        bad = False
        for c in curves:
            if c not in chains:
                ch = _chain(gmsh, c)
                if ch is None:
                    bad = True
                    break
                chains[c] = ch
            bnd.update(chains[c][0])
        if bad:
            no("a curve of the face is not one chain of segments")
            continue
        loc = {v: i for i, v in enumerate(sorted({v for e in quads + trias for v in e}))}
        X = xyz_all[index[np.asarray(sorted(loc), dtype=np.int64)]]
        w, irr, side, poor = _face_measures(gmsh, t, X, [tuple(loc[v] for v in q) for q in quads],
                                      [tuple(loc[v] for v in tr) for tr in trias], {loc[v] for v in bnd if v in loc})
        # the first mesh's own local size (each node: its edges' mean length), as triangles with their corners' sizes:
        # the quad mesher is given the plan's sizes where they are (curvature, holes, the user's), not one size
        lens: dict[int, list[float]] = {}
        for e in quads + trias:
            for i in range(len(e)):
                a_, b_ = e[i], e[(i + 1) % len(e)]
                d_ = float(np.linalg.norm(xyz_all[index[a_]] - xyz_all[index[b_]]))
                lens.setdefault(a_, []).append(d_)
                lens.setdefault(b_, []).append(d_)
        h_at = {v: float(np.mean(ls)) for v, ls in lens.items()}
        tri3 = [(q[0], q[1], q[2]) for q in quads] + [(q[0], q[2], q[3]) for q in quads] + list(trias)
        P3 = xyz_all[index[np.asarray(tri3, dtype=np.int64)]]
        H3 = np.asarray([[h_at[v] for v in tr] for tr in tri3], dtype=float)
        # (gmsh's list data: the x of the three corners, then y, then z, then the three values)
        st = np.concatenate([P3[:, :, 0], P3[:, :, 1], P3[:, :, 2], H3], axis=1)
        first[t] = {"elements": len(quads) + len(trias), "st": st, "worst": w, "irregular": irr, "side": side, "poor": poor, "curves": curves,
                    "com": np.asarray(gmsh.model.occ.getCenterOfMass(2, t), dtype=float),
                    "area": float(gmsh.model.occ.getMass(2, t))}
    if not first:
        return out
    opts = ("Mesh.Algorithm", "Mesh.RecombineAll", "Mesh.MeshSizeMax", "Mesh.MeshSizeMin",
            "Mesh.MeshSizeFromCurvature", "Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints",
            "Mesh.MeshSizeFactor", "Mesh.Smoothing", "Mesh.RecombinationAlgorithm",
            "Mesh.QuadqsTopologyOptimizationMethods", "Mesh.QuadqsSizemapMethod")
    saved = {o: gmsh.option.getNumber(o) for o in opts}
    fd, tmp = tempfile.mkstemp(prefix="shell_qqs_", suffix=".brep")
    os.close(fd)
    results: dict[int, tuple[np.ndarray, list[tuple[int, ...]], list[tuple[int, ...]]]] = {}
    sub = f"{main}_qqs"
    diag = max(1e-9, float(np.linalg.norm(np.ptp(xyz_all, axis=0)))) if len(xyz_all) else 1.0
    tol = 1e-6 * diag
    last_why: dict[int, str] = {}
    scale_of: dict[int, float] = {}
    view: list[int | None] = [None]

    def run_copy(only: set[int]) -> tuple[dict, set[int], set[int]]:
        """Mesh the faces `only` in a copy model; (their new meshes, the faces whose curve counts the mesher changed,
        the faces not found in the copy)."""
        got: dict[int, tuple[np.ndarray, list[tuple[int, ...]], list[tuple[int, ...]]]] = {}
        changed: set[int] = set()
        lost: set[int] = set()
        gmsh.model.add(sub)
        try:
            gmsh.model.occ.importShapes(tmp, highestDimOnly=False)
            gmsh.model.occ.synchronize()
            # the chosen faces in the second model: by centre and area
            sub_of: dict[int, int] = {}
            taken: set[int] = set()
            cand = [(int(s), np.asarray(gmsh.model.occ.getCenterOfMass(2, s), dtype=float),
                     float(gmsh.model.occ.getMass(2, s))) for _d, s in gmsh.model.getEntities(2)]
            for t, f in first.items():
                if t not in only:
                    continue
                hits = [s for s, c, a in cand if s not in taken and float(np.linalg.norm(c - f["com"])) <= 10 * tol
                        and abs(a - f["area"]) <= 1e-6 * max(f["area"], 1e-300) + tol * tol]
                if len(hits) == 1:
                    sub_of[t] = hits[0]
                    taken.add(hits[0])
                else:
                    no("the face was not found again in the copy")
                    lost.add(t)
            drop = [(2, s) for s, _c, _a in cand if s not in taken]
            if drop:
                gmsh.model.occ.remove(drop)
                gmsh.model.occ.synchronize()
            # the main chains the copy's curves are matched to: the mesher makes every curve's count odd before its
            # split in two, so a curve of 4k segments (its half even) is cut in the copy, for this mesh only, at a node
            # of the main chain into two pieces of 4j + 2 each (their halves odd) - the CAD is untouched
            # (an odd main count: the copy takes one segment more, `extra`, and one node of it is left out after)
            ch: dict[int, tuple[list[int], np.ndarray]] = {}
            extra: dict[int, int] = {}
            cuts = []
            for c in sorted({c for t_, f in first.items() if t_ in sub_of for c in f["curves"]}):
                if c not in chains:
                    continue
                order, P = chains[c]
                n = len(order) - 1
                if (n + n % 2) % 4 == 2 or n < 3:
                    ch[c] = chains[c]
                    extra[c] = n % 2
                    continue
                # (a piece of 4j + 2, and the rest: 4j' + 2, or 4j' + 1 taking the one more)
                h = n // 2
                k = {2: h, 0: h - 2, 1: h + 1, 3: h - 1}[h % 4]
                ch[-2 * c] = (order[:k + 1], P[:k + 1])
                ch[-2 * c - 1] = (order[k:], P[k:])
                extra[-2 * c] = 0
                extra[-2 * c - 1] = n % 2
                cuts.append(P[k])
            if cuts:
                pts = [gmsh.model.occ.addPoint(float(x), float(y), float(z)) for x, y, z in cuts]
                gmsh.model.occ.fragment([(2, s) for s in sorted(taken)], [(0, q) for q in pts])
                gmsh.model.occ.synchronize()
                # (the faces again, by centre and area: the cut renumbers them)
                cand = [(int(s), np.asarray(gmsh.model.occ.getCenterOfMass(2, s), dtype=float),
                         float(gmsh.model.occ.getMass(2, s))) for _d, s in gmsh.model.getEntities(2)]
                taken = set()
                # (the cut rebuilds the faces: their centre and area within a looser share, the nearest taken)
                for t in sorted(sub_of):
                    f = first[t]
                    near_ = sorted((float(np.linalg.norm(c - f["com"])), s) for s, c, a in cand if s not in taken
                                   and float(np.linalg.norm(c - f["com"])) <= 1e3 * tol
                                   and abs(a - f["area"]) <= 1e-3 * max(f["area"], 1e-300) + tol * tol)
                    if not near_:
                        raise ValueError("a face was not found again after its curves were cut")
                    sub_of[t] = near_[0][1]
                    taken.add(near_[0][1])
            # the copy's curves and points to the main model's: by their ends and middle
            pts_main: dict[int, np.ndarray] = {c: v[1] for c, v in ch.items()}
            sub_curves = sorted({abs(int(c)) for s in sub_of.values()
                                 for _d, c in gmsh.model.getBoundary([(2, s)], oriented=False)})
            curve_of: dict[int, tuple[int, bool]] = {}     # sub curve -> (main curve, reversed)
            for sc in sub_curves:
                lo, hi = gmsh.model.getParametrizationBounds(1, sc)
                p = np.asarray(gmsh.model.getValue(1, sc, [lo[0], 0.5 * (lo[0] + hi[0]), hi[0]]), dtype=float).reshape(3, 3)
                best = None
                for mc, P in pts_main.items():
                    if mc in {v[0] for v in curve_of.values()}:
                        continue
                    for rev in (False, True):
                        a, b = (P[-1], P[0]) if rev else (P[0], P[-1])
                        if float(np.linalg.norm(a - p[0])) <= 1e3 * tol and float(np.linalg.norm(b - p[2])) <= 1e3 * tol:
                            # the middle: the main chain passes near the copy's middle point
                            dmid = float(np.min(np.linalg.norm(P - p[1], axis=1)))
                            seglen = float(np.max(np.linalg.norm(np.diff(P, axis=0), axis=1))) if len(P) > 1 else 0.0
                            if dmid <= 0.75 * seglen + 1e3 * tol and (best is None or dmid < best[2]):
                                best = (mc, rev, dmid)
                if best is None:
                    raise ValueError("a curve of the copy was not found in the main model")
                curve_of[sc] = (best[0], best[1])
            # each copy curve is cut in half the main chain's segments (the quad mesher keeps a curve's set count; its
            # split in two gives the main count back)
            for sc, (mc, _rev) in curve_of.items():
                gmsh.model.mesh.setTransfiniteCurve(sc, (len(ch[mc][0]) - 1 + extra[mc]) // 2 + 1)
            # sizes: each face its own, over what the quad mesher makes of it
            if QQS_FIELD == "local":
                # each face's first mesh's local sizes, over what the quad mesher makes of a size
                st_all = np.vstack([np.column_stack([first[t]["st"][:, :9],
                                                     first[t]["st"][:, 9:] / QQS_SHRINK * scale_of.get(t, 1.0)])
                                    for t in sub_of])
                view[0] = gmsh.view.add("shell_qqs_size")
                gmsh.view.addListData(view[0], "ST", len(st_all), st_all.ravel().tolist())
                f_ = gmsh.model.mesh.field.add("PostView")
                gmsh.model.mesh.field.setNumber(f_, "ViewTag", view[0])
                gmsh.model.mesh.field.setNumber(f_, "UseClosest", 1)
                gmsh.model.mesh.field.setAsBackgroundMesh(f_)
            elif QQS_FIELD:
                fields = []
                for t, s in sub_of.items():
                    f_ = gmsh.model.mesh.field.add("Constant")
                    # (the size the first mesh came out at on this face - its area over its elements - so the counts
                    # agree; never past the plan's own size)
                    h_ = min(float(size[t]), math.sqrt(first[t]["area"] / max(first[t]["elements"], 1)))
                    gmsh.model.mesh.field.setNumber(f_, "VIn", h_ / QQS_SHRINK * scale_of.get(t, 1.0))
                    gmsh.model.mesh.field.setNumbers(f_, "SurfacesList", [s])
                    fields.append(f_)
                mn = gmsh.model.mesh.field.add("Min")
                gmsh.model.mesh.field.setNumbers(mn, "FieldsList", fields)
                gmsh.model.mesh.field.setAsBackgroundMesh(mn)
            gmsh.option.setNumber("Mesh.Algorithm", 11)
            gmsh.option.setNumber("Mesh.RecombineAll", 1)
            gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
            gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
            gmsh.option.setNumber("Mesh.MeshSizeFactor", 1.0)
            gmsh.option.setNumber("Mesh.Smoothing", 0)
            if QQS_TOPO is not None:
                gmsh.option.setNumber("Mesh.QuadqsTopologyOptimizationMethods", QQS_TOPO)
            gmsh.option.setNumber("Mesh.MeshSizeMax", max(float(size[t]) for t in sub_of) / QQS_SHRINK * (1.0 if QQS_FIELD is None else 4.0))
            gmsh.option.setNumber("Mesh.MeshSizeMin", (float(floor) if floor else 0.0))
            gmsh.model.mesh.generate(2)
            # the copy's nodes: main tags where they are the main mesh's, its own otherwise
            s_tags, s_xyz, _sp = gmsh.model.mesh.getNodes()
            s_tags = np.asarray(s_tags, dtype=np.int64)
            s_xyz = np.asarray(s_xyz, dtype=float).reshape(-1, 3)
            s_at = {int(t): i for i, t in enumerate(s_tags)}
            # the copy's boundary nodes (the quad mesher numbers every node anew) to the main chain's, by their place:
            # the even ones are the main nodes it was given (checked where they are), the odd ones the split's halves,
            # set exactly onto the main chain's dropped nodes
            same: dict[int, int] = {}
            dropped: set[int] = set()
            bad_curves: set[int] = set()
            why_c = ""
            for sc, (mc, rev) in curve_of.items():
                try:
                    d_ = _map_curve(gmsh, sc, ch[mc], rev, same, extra[mc])
                    if d_ is not None:
                        dropped.add(d_)
                except ValueError as exc_c:
                    bad_curves.add(sc)
                    why_c = str(exc_c)
            for t, s in sub_of.items():
                if {abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, s)], oriented=False)} & bad_curves:
                    changed.add(t)
                    last_why[t] = why_c
                    continue
                types, _et, conns = gmsh.model.mesh.getElements(2, s)
                if any(int(et) != 3 for et in types) or not types:
                    no("its new mesh is not all quads")
                    continue
                quads = [tuple(int(v) for v in c) for c in np.asarray(conns[0], dtype=np.int64).reshape(-1, 4)]
                trias: list[tuple[int, ...]] = []
                ok_ = True
                for d_ in sorted(dropped & {v for q in quads for v in q}):
                    # an odd curve: the two quads on the left-out node become a quad and a triangle
                    m_ = _merge_at(d_, quads, s_xyz, s_at)
                    if m_ is None:
                        ok_ = False
                        break
                    quads, tri_ = m_
                    trias.append(tri_)
                if not ok_:
                    no("an odd curve's extra node could not be taken out")
                    continue
                used = sorted({v for e in quads + trias for v in e})
                inside = [v for v in used if v not in same]
                at_in = {v: i for i, v in enumerate(inside)}
                # (inside nodes as -1 - their place in `inside`; boundary nodes as main tags)
                got[t] = (np.asarray([s_xyz[s_at[v]] for v in inside], dtype=float).reshape(-1, 3),
                          [tuple((same[v] if v in same else -1 - at_in[v]) for v in q) for q in quads],
                          [tuple((same[v] if v in same else -1 - at_in[v]) for v in q) for q in trias])
        finally:
            gmsh.model.remove()
            gmsh.model.setCurrent(main)
            if view[0] is not None:
                gmsh.view.remove(view[0])
                view[0] = None
        return got, changed, lost

    t_end = time.monotonic() + CLEAN_BUDGET_S

    def guarded(only: set[int]) -> tuple[dict, set[int], set[int]]:
        """run_copy in a forked process stopped at its time (TimeoutError); without fork, here."""
        left = min(COPY_MAX_S, t_end - time.monotonic())
        if left <= 0:
            raise TimeoutError
        if not hasattr(os, "fork"):
            return run_copy(only)
        r_fd, w_fd = os.pipe()
        pid = os.fork()
        if pid == 0:                                         # the copy's process: its answer down the pipe, then gone
            code = 0
            try:
                os.close(r_fd)
                try:
                    data = pickle.dumps(("ok", run_copy(only), out["why"]))
                except Exception as exc_:  # noqa: BLE001 - told to the parent
                    data = pickle.dumps(("err", f"{type(exc_).__name__}", out["why"]))
                with os.fdopen(w_fd, "wb") as fh:
                    fh.write(data)
            except BaseException:  # noqa: BLE001 - never back into the caller's code
                code = 1
            os._exit(code)
        os.close(w_fd)
        try:
            chunks = _read_child(pid, r_fd, left)
        finally:
            os.close(r_fd)
            os.waitpid(pid, 0)
        if not chunks:
            raise ValueError("the copy's process gave no answer")
        status, res, why_ = pickle.loads(b"".join(chunks))  # noqa: S301 - our own forked child's answer
        out["why"] = why_
        if status != "ok":
            raise ValueError(res)
        return res

    try:
        gmsh.write(tmp)
        # every face in one copy first; a face whose curve counts the mesher changed (it changes them on some narrow
        # strips, and a curve it shares then fails its neighbour too) is meshed once more alone
        try:
            got, changed, lost = guarded(set(first))
        except Exception:  # noqa: BLE001 - then each face alone
            got, changed, lost = {}, set(first), set()
        out["tried"] = len(first) - len(lost)
        results.update(got)
        for t in sorted(changed)[:ALONE_MAX]:
            try:
                got1, ch1, _l1 = guarded({t})
            except Exception as exc1:  # noqa: BLE001 - this face keeps its first mesh
                no(f"the quad mesher failed ({type(exc1).__name__})")
                continue
            results.update(got1)
            if ch1:
                no("the quad mesher changed a curve's count")
        if len(changed) > ALONE_MAX:
            no("the quad mesher changed a curve's count", len(changed) - ALONE_MAX)
        # a face whose count came out off its first mesh's is meshed again alone, its sizes scaled by the root of the
        # counts' ratio (the mesher's own shrink varies with the face's grading)
        def off_band(t: int) -> bool:
            n_ = len(results[t][1]) + len(results[t][2])
            return not (COUNT_BAND[0] * first[t]["elements"] <= n_ <= COUNT_BAND[1] * first[t]["elements"])

        for t in [t for t in sorted(results) if off_band(t)][:ALONE_MAX]:
            for _try in range(COUNT_TRIES):
                n_t = len(results[t][1]) + len(results[t][2])
                scale_of[t] = scale_of.get(t, 1.0) * math.sqrt(n_t / max(first[t]["elements"], 1))
                try:
                    got1, _ch1, _l1 = guarded({t})
                except Exception:  # noqa: BLE001 - the last mesh made stands to be judged
                    break
                if t not in got1:
                    break
                results[t] = got1[t]
                if not off_band(t):
                    break
    except Exception as exc:  # noqa: BLE001 - every face keeps its first mesh
        no(f"the quad mesher failed ({type(exc).__name__})")
        results = {}
    finally:
        gmsh.model.setCurrent(main)
        for o, v in saved.items():
            gmsh.option.setNumber(o, v)
        try:
            os.remove(tmp)
        except OSError:
            pass
    # judge each face against its first mesh, and put the kept ones in the main model
    max_node = int(gmsh.model.mesh.getMaxNodeTag())
    for t, (inner_xyz, quads, trias) in sorted(results.items()):
        f = first[t]
        n = len(quads) + len(trias)
        if not (COUNT_BAND[0] * f["elements"] <= n <= COUNT_BAND[1] * f["elements"]):
            no("its new mesh's element count is too far from the first")
            continue
        bnd_tags = sorted({v for q in quads + trias for v in q if v >= 0})
        X = np.vstack([xyz_all[index[np.asarray(bnd_tags, dtype=np.int64)]], inner_xyz]) if len(inner_xyz) \
            else xyz_all[index[np.asarray(bnd_tags, dtype=np.int64)]]
        pos = {v: i for i, v in enumerate(bnd_tags)}

        nbt = len(bnd_tags)
        lq = [tuple((pos[v] if v >= 0 else nbt + (-1 - v)) for v in q) for q in quads]
        lt = [tuple((pos[v] if v >= 0 else nbt + (-1 - v)) for v in q) for q in trias]
        nb_ = len(bnd_tags)
        # the first mesh's side of the face: the new elements turned to it
        _w0, _i0, side, _p0 = _face_measures(gmsh, t, X, lq, [], set(range(nb_)))
        if side != f["side"] and f["side"]:
            quads = [q[::-1] for q in quads]
            trias = [q[::-1] for q in trias]
            lq = [q[::-1] for q in lq]
            lt = [q[::-1] for q in lt]
        if PLACE_FLAT and len(inner_xyz) and gmsh.model.getType(2, t) == "Plane":
            # a flat face's inside nodes placed afresh from its new elements alone (each at the middle of its
            # neighbours, solved at once): the mesher's own placing stops at a clock, so on a busy machine the same
            # face came out with its nodes a little elsewhere; this placing is the same every time. Kept where no
            # element folds
            Xh = _place(X, lq, lt, nb_)
            if Xh is not None and _unfolded(gmsh, t, Xh, lq, lt):
                X = Xh
                inner_xyz = X[nb_:]
                out["placed"] = out.get("placed", 0) + 1
        if SMOOTH_ROUNDS and len(inner_xyz):
            # (a triangle's corners stay where they are)
            _smooth(gmsh, t, X, lq, nb_, SMOOTH_ROUNDS, hold={v for tr in lt for v in tr})
            inner_xyz = X[nb_:]
        w, irr, side, poor = _face_measures(gmsh, t, X, lq, lt, set(range(nb_)))
        out.setdefault("detail", []).append({"face": int(t), "first": [f["elements"], round(f["worst"], 3),
                                                                 f["irregular"], f["poor"]],
                                             "new": [n, round(w, 3), irr, poor]})
        if w < MIN_JACOBIAN or poor > f["poor"] + max(POOR_SPARE, POOR_SHARE * n):
            no("its new mesh has more poor elements than the first")
            continue
        if irr > IRREGULAR_SHARE * f["irregular"]:
            no("its new mesh is not cleaner than the first")
            continue
        new_tags = list(range(max_node + 1, max_node + 1 + len(inner_xyz)))
        max_node += len(inner_xyz)
        conn = [(v if v >= 0 else new_tags[-1 - v]) for q in quads for v in q]
        conn_t = [(v if v >= 0 else new_tags[-1 - v]) for q in trias for v in q]
        try:
            gmsh.model.mesh.clear([(2, t)])
            if new_tags:
                gmsh.model.mesh.addNodes(2, t, new_tags, np.asarray(inner_xyz, dtype=float).ravel().tolist())
            gmsh.model.mesh.addElementsByType(t, 3, [], conn)
            if conn_t:
                gmsh.model.mesh.addElementsByType(t, 2, [], conn_t)
        except Exception as exc:  # noqa: BLE001 - should not happen; said
            no(f"its new mesh could not be put in ({type(exc).__name__})")
            continue
        out["kept"] += 1
        out["faces"].append(int(t))
    return out


# ------------------------------------------------------------------------------------------------------ SHMESH-114
#: SHMESH-114: the free faces are meshed again TOGETHER, region by region, in place of one face at a time with every
#: curve pinned (SHMESH-110). A region is the free faces joined through the curves only free faces share; on those
#: curves (and on a free face's own rims: holes, outer edges) the quad mesher chooses its own counts, as it does on a
#: whole model, so its rows run through the CAD face boundaries; only the curves a structured step (or another step's
#: count) holds are pinned to the first mesh. Measured on whole mid-surface models (2 Dec): gmsh's own quad mesher
#: left 1.4% of the inside nodes irregular on a flanged pan (the product's mesh: 20.9%), 0.3% on a slotted bracket
#: (10.6%), 0% on a dart panel (16.7%); gmsh's compounds of smoothly joined faces made it worse (10.5%) or stopped it
REGION = True
#: SHMESH-116: the WHOLE part is one region set: the structured steps (washers, mapped faces, strips, grids) stand
#: aside and every face is meshed by the quad mesher, holes and bends held by SHMESH-115 - on the flanged pan the
#: free faces alone, boxed in by the structured faces' pinned counts, came out 19.6% irregular, the whole part 1.4%
WHOLE = True
#: ... with the washers kept (SHMESH-39's rings round holes, their curves pinned; nothing else structured)
WHOLE_WASHERS = False
#: gmsh's Mesh.QuadqsTopologyOptimizationMethods for the regions: None, gmsh's own (its cavity remeshing on: the
#: fewest irregular nodes; the same part can come out a little differently each time - not a product rule)
REGION_TOPO: int | None = None
#: the quad mesher's elements come out about this share of the local sizes it is given (the first mesh's own)
REGION_SHRINK = 0.3
#: a region keeps its new mesh only with its element count within this share of its first mesh's (else it is meshed
#: again alone, its sizes scaled by the root of the counts' ratio, at most COUNT_TRIES times)
REGION_BAND = (0.75, 1.5)
#: ... and its irregular inside nodes at most this share of the first mesh's
REGION_IRREGULAR_SHARE = 0.8
#: the sizes the quad mesher is given are held under this share of the user's longest edge (over REGION_SHRINK): its
#: elements vary round the size they are given, the longest well past it
REGION_CEIL = 0.6
#: SHMESH-114: a copy whose faces or curves are not found again in the main model is told by this word; its faces
#: are found (smallest set first) and left with their first mesh, at most MISFIT_ROUNDS times
MISFIT = "the copy does not match"
MISFIT_ROUNDS = 4
#: ... each check at most this long (a copy's import and fragment, nothing meshed: 40 s on a 90-face mid-surface)
MISFIT_TEST_S = 180.0
#: SHMESH-114: a region refused for a poor or turned-over element is meshed again with its sizes times REFUSE_STEP, at
#: most REFUSE_TRIES times
POOR_WHY = "its new mesh has more poor elements than the first"
REFUSE_TRIES = 2
REFUSE_STEP = 0.93
#: SHMESH-117: a region with more than LONG_SHARE of its elements past the user's longest edge is meshed again with
#: its sizes times LONG_STEP, at most LONG_TRIES times
LONG_SHARE = 0.005
LONG_STEP = 0.85
LONG_TRIES = 2
#: one copy's mesh at most, and all the regions' meshes of one shell mesh in all (seconds)
REGION_COPY_S = 150.0
REGION_BUDGET_S = 300.0
#: a region judged later than this past the budget keeps its first mesh (a big curved face's nodes put back on the
#: CAD surface and evened took over ten minutes on a loaded machine: the part ran past its limit)
JUDGE_GRACE_S = 30.0
JUDGE_LATE = "no time left to judge it"


#: a region whose copy crashes gmsh is halved to find the faces that crash it: each test at most this many seconds,
#: at most this many halvings deep
CRASH_TEST_S = 60.0
CRASH_DEPTH = 9


#: SHMESH-140: a forked mesher's process that has used no CPU for this long is stuck (waiting on a lock it inherited at
#: the fork, at 0% CPU until its time ran out: 150 s a try on a plain plate), not working: it is stopped then, as at its
#: time. gmsh's mesher in it never waits on anything else (None: only its time stops it)
FORK_IDLE_S: float | None = 15.0
#: SHMESH-new2: REPEATABLE (shell_adapter.repeatable): a forked try is stopped by the CPU seconds it has used, not by the
#: wall clock - on a busy machine the satellite side wall's first try ran out of its 118 wall seconds, its frame face
#: was set aside and the count loop aimed the wall coarser (2,679 quads, 1,080 triangles); quiet, it finished (6,846
#: and 232). The same work uses the same CPU seconds however busy the machine is. Its wall clock stays as a backstop
#: at CPU_WALL_X times the limit; the stall watch (FORK_IDLE_S) as before
CPU_CLOCK = [False]
CPU_WALL_X = 8.0
#: (a try's CPU seconds there: well over what a try that ends costs - the bottom plate's first try took about 180 CPU
#: seconds, so at a 180 s limit it ended in one run and was cut in the next two)
CPU_TRY_S = 600.0


def _cpu_ticks(pid: int) -> int | None:
    """The CPU clock ticks process `pid` has used (user + system), None when it cannot be read (not Linux)."""
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="ascii") as fh:
            parts = fh.read().rsplit(")", 1)[1].split()
        return int(parts[11]) + int(parts[12])
    except (OSError, ValueError, IndexError):
        return None


def _read_child(pid: int, r_fd: int, left: float, idle: float | None = None) -> list[bytes]:
    """The forked child's answer read from `r_fd` within `left` seconds (TimeoutError past it, or once the child has
    used no CPU for FORK_IDLE_S - or `idle` - seconds: stuck); the child is killed on either."""
    idle_s = FORK_IDLE_S if idle is None else idle
    chunks: list[bytes] = []
    cpu = bool(CPU_CLOCK[0])
    hz = float(os.sysconf("SC_CLK_TCK")) if cpu else 1.0
    stop = time.monotonic() + (left * CPU_WALL_X if cpu else left)
    seen = _cpu_ticks(pid)
    moved = time.monotonic()
    while True:
        wait = stop - time.monotonic()
        if wait <= 0:
            os.kill(pid, signal.SIGKILL)
            raise TimeoutError
        ready, _w, _x = select.select([r_fd], [], [], min(wait, 1.0))
        if not ready:
            if cpu and not chunks:
                used = _cpu_ticks(pid)
                if used is not None and used / hz > left:
                    os.kill(pid, signal.SIGKILL)
                    raise TimeoutError
            if idle_s and not chunks:
                now_t = _cpu_ticks(pid)
                if now_t is None or now_t != seen:
                    seen, moved = now_t, time.monotonic()
                elif time.monotonic() - moved > idle_s:
                    os.kill(pid, signal.SIGKILL)
                    raise TimeoutError("stuck: no CPU used")
            continue
        b = os.read(r_fd, 1 << 20)
        if not b:
            return chunks
        chunks.append(b)


class _NoAnswer(ValueError):
    """The forked mesher's process ended with no answer (gmsh crashed in it)."""


def _forked(fn, left: float, idle: float | None = None):
    """fn() in a forked process stopped after `left` seconds (TimeoutError; gmsh's quad mesher can hang or crash on a
    face with no way back to Python); without fork, here. Its answer comes back pickled. SHMESH-140: in a process
    found unable to fork a quad mesher (fork_poisoned), a TimeoutError ("stuck") at once; a child stuck with no CPU
    used has this process checked."""
    if left <= 0:
        raise TimeoutError
    if not hasattr(os, "fork"):
        return fn()
    if _POISONED[0]:
        raise TimeoutError(POISONED_WORDS)
    try:
        return _forked_now(fn, left, idle)
    except TimeoutError as exc:
        if fn is not _canary and str(exc).startswith("stuck") and fork_poisoned():
            raise TimeoutError(POISONED_WORDS) from exc
        raise


def _forked_now(fn, left: float, idle: float | None):
    """_forked's fork."""
    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:                                         # the copy's process: its answer down the pipe, then gone
        code = 0
        try:
            os.close(r_fd)
            try:
                data = pickle.dumps(("ok", fn()))
            except Exception as exc_:  # noqa: BLE001 - told to the parent
                tb_ = traceback.extract_tb(exc_.__traceback__)
                at_ = f" (line {tb_[-1].lineno} of {os.path.basename(tb_[-1].filename)})" if tb_ else ""
                data = pickle.dumps(("err", f"{type(exc_).__name__}: {str(exc_)[:300]}{at_}"))
            with os.fdopen(w_fd, "wb") as fh:
                fh.write(data)
        except BaseException:  # noqa: BLE001 - never back into the caller's code
            code = 1
        os._exit(code)
    os.close(w_fd)
    try:
        chunks = _read_child(pid, r_fd, left, idle)
    finally:
        os.close(r_fd)
        os.waitpid(pid, 0)
    if not chunks:
        raise _NoAnswer("the quad mesher's process stopped with no answer")
    status, res = pickle.loads(b"".join(chunks))  # noqa: S301 - our own forked child's answer
    if status != "ok":
        raise ValueError(res)
    return res


#: SHMESH-140: A PROCESS THAT CANNOT FORK A QUAD MESHER. gmsh's own triangulation of the CAD (its STL: read for its
#: tight bounds, Geometry.OCCBoundsUseStl, and by its quad mesher itself) starts OpenCASCADE's thread pool inside
#: gmsh; a process forked after that has the pool but not its threads, and gmsh's quad mesher in it waits on them
#: forever. Measured (one parent each, then a forked quad mesh of a box): gmsh's STL bounds and a quad mesh made in
#: the process stop every later fork; reading STEP (gmsh or OCP), OCP's own parallel BRepMesh, a Frontal-Delaunay
#: mesh and an 8-thread volume mesh do not. Nothing undoes it: such a process is found by a tiny forked quad mesh
#: that uses no CPU for CANARY_IDLE_S (it takes well under a second), and is then never asked to fork one again -
#: the shell run is started in a fresh process instead (shell_adapter.SPAWN_WHEN_POISONED)
CANARY_IDLE_S = 3.0
CANARY_S = 60.0
POISONED_WORDS = "stuck: this process cannot fork gmsh's quad mesher (SHMESH-140)"
#: what is true of this process only - a fresh process handed the run's settings (shell_adapter.module_state) finds
#: it out for itself (it was handed "poisoned" once, and took today's mesh for it)
PROCESS_ONLY = ("_POISONED", "_CLEAN_TIDS")
_POISONED: list[bool] = [False]
_CLEAN_TIDS: list[frozenset[str] | None] = [None]       # (the threads this process had when last found able to fork)


def _tids() -> frozenset[str] | None:
    try:
        return frozenset(os.listdir("/proc/self/task"))
    except OSError:
        return None


def _canary() -> int:
    """A unit square quad-meshed by gmsh's quad mesher in a model of its own (run forked: the parent's is untouched)."""
    import gmsh

    if not gmsh.isInitialized():
        gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("shmesh140_canary")
    gmsh.model.occ.addRectangle(0.0, 0.0, 0.0, 1.0, 1.0)
    gmsh.model.occ.synchronize()
    for k_, v_ in (("Mesh.Algorithm", 11), ("Mesh.RecombineAll", 1), ("Mesh.MeshSizeMax", 0.25),
                   ("Mesh.MeshSizeMin", 0.0), ("Mesh.MeshSizeFactor", 1.0), ("Mesh.MeshOnlyVisible", 0),
                   ("Mesh.MeshSizeFromCurvature", 0), ("Mesh.MeshSizeExtendFromBoundary", 1)):
        gmsh.option.setNumber(k_, v_)
    gmsh.model.mesh.generate(2)
    return sum(len(t) for t in gmsh.model.mesh.getElements(2)[1])


def fork_poisoned() -> bool:
    """True when a quad mesher forked from this process would wait forever (SHMESH-140; once found, for good)."""
    if _POISONED[0]:
        return True
    if not hasattr(os, "fork"):
        return False
    tids = _tids()
    if tids is not None and _CLEAN_TIDS[0] is not None and tids <= _CLEAN_TIDS[0]:
        return False                # (no thread started since it was found able: no pool can have started)
    try:
        _forked_now(_canary, CANARY_S, CANARY_IDLE_S)
        _CLEAN_TIDS[0] = tids
    except TimeoutError as exc:
        if str(exc).startswith("stuck"):
            _POISONED[0] = True
            logger.warning("this process cannot fork gmsh's quad mesher: its forked test mesh used no CPU (SHMESH-140)")
    except Exception:  # noqa: BLE001 - a test mesh that failed otherwise says nothing about the fork
        pass
    return _POISONED[0]


#: SHMESH-115: a curved face's sizes capped so its bend keeps the bend rule's rows (2-3 across)
BEND_CAP = False
#: ... only on a face curved about one axis by at least this many degrees
BEND_CAP_MIN_DEG = 15.0


def _hole_rule(d: float, h: float) -> int:
    from meshpipeline.engines.shell_clean import hole_rule

    return int(hole_rule(d, h))


def _bend_of(xyz_all: np.ndarray, index: np.ndarray, quads: list, trias: list
             ) -> tuple[float, float, np.ndarray, np.ndarray] | None:
    """A face curved about one axis, from its first mesh: (radius, the angle it turns in radians, its axis, the
    axis' point nearest the nodes' middle); None for a face that is flat, doubly curved or turns under
    BEND_CAP_MIN_DEG."""
    els = [np.asarray(e, dtype=np.int64) for e in list(quads) + list(trias)]
    if len(els) < 4:
        return None
    N = []
    for e in els:
        p = xyz_all[index[e]]
        n = np.cross(p[2] - p[0], p[3] - p[1]) if len(p) == 4 else np.cross(p[1] - p[0], p[2] - p[0])
        ln = float(np.linalg.norm(n))
        if ln > 0:
            N.append(n / ln)
    if len(N) < 4:
        return None
    N_ = np.asarray(N)
    N_ = N_ * np.sign(N_ @ N_[0] + 1e-12)[:, None]
    _u, _s, vt = np.linalg.svd(N_, full_matrices=False)
    ax = vt[2]
    if float(np.percentile(np.abs(N_ @ ax), 95)) > 0.15:
        return None
    e1 = vt[0]
    e2 = np.cross(ax, e1)
    ang = np.unwrap(np.sort(np.arctan2(N_ @ e2, N_ @ e1)))
    span = float(ang.max() - ang.min())
    if span < math.radians(BEND_CAP_MIN_DEG):
        return None
    nodes = np.unique(np.concatenate(els))
    P = xyz_all[index[nodes]]
    Q = np.column_stack([P @ e1, P @ e2])
    A = np.column_stack([2 * Q, np.ones(len(Q))])
    sol, *_r = np.linalg.lstsq(A, (Q ** 2).sum(axis=1), rcond=None)
    r = float(math.sqrt(max(sol[2] + sol[0] ** 2 + sol[1] ** 2, 0.0)))
    if not r > 0:
        return None
    centre = sol[0] * e1 + sol[1] * e2 + float(np.mean(P @ ax)) * ax
    return r, span, ax, centre


def _bend_caps(bends: dict[int, tuple], touching: dict[int, set[int]], floor: float) -> dict[int, float]:
    """SHMESH-115: each curved face's cap: the faces of one bend (curved faces that touch, about one axis at one
    radius - a bend the CAD cut in pieces) turn through their angles' sum; the bend rule's rows for that sum, each
    row at most the bend's arc over them, never under `floor` (the user's shortest edge)."""
    from meshpipeline.engines.shell_clean import bend_rule

    parent = {t: t for t in bends}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for t, (r, _sp, ax, cen) in bends.items():
        for u in touching.get(t, set()):
            if u not in bends or u <= t:
                continue
            r2, _sp2, ax2, cen2 = bends[u]
            off = cen2 - cen
            off = off - (off @ ax) * ax
            if (abs(float(ax @ ax2)) > 0.995 and abs(r - r2) <= 0.05 * max(r, r2)
                    and float(np.linalg.norm(off)) <= 0.05 * max(r, r2)):
                parent[find(u)] = find(t)
    total: dict[int, float] = defaultdict(float)
    for t, (_r, sp, _a, _c) in bends.items():
        total[find(t)] += sp
    caps = {}
    for t, (r, _sp, _a, _c) in bends.items():
        a_ = min(total[find(t)], 2 * math.pi)
        caps[t] = max(r * a_ / bend_rule(math.degrees(a_)), float(floor or 0.0))
    return caps


def _irregular(elems: list[tuple[int, ...]], boundary: set) -> int:
    """Inside nodes (not in `boundary`) not on exactly four quads."""
    count: dict[int, int] = defaultdict(int)
    tri_at: set[int] = set()
    for e in elems:
        for v in e:
            count[v] += 1
            if len(e) == 3:
                tri_at.add(v)
    return sum(1 for v, k in count.items() if v not in boundary and (k != 4 or v in tri_at))


def remesh_region(gmsh, faces: list[int], size: dict[int, float], *, pinned: set[int] | frozenset = frozenset(),
                  floor: float | None = None, ceiling: float | None = None, budget_s: float | None = None) -> dict:
    """SHMESH-114: mesh the free `faces` (main-model surface tags, already meshed) again by the quasi-structured quad
    mesher, region by region (module notes): the curves in `pinned`, and every curve a face not in `faces` bounds,
    keep the first mesh's nodes; every other curve of theirs is meshed afresh with them. A region keeps its new mesh
    only where it is cleaner and no worse (REGION_BAND, MIN_JACOBIAN, POOR_*, REGION_IRREGULAR_SHARE); otherwise its
    first mesh stands. Returns {"tried", "kept" (faces), "regions", "regions_kept", "free_curves", "pinned_curves",
    "faces": [kept tags], "why": {reason: count}, "detail": per region [faces, elements, irregular, poor, worst] first
    and new}."""
    out: dict = {"tried": 0, "kept": 0, "regions": 0, "regions_kept": 0, "free_curves": 0, "pinned_curves": 0,
                 "faces": [], "why": {}, "detail": []}

    def no(why: str, k: int = 1) -> None:
        out["why"][why] = out["why"].get(why, 0) + k

    if not faces:
        return out
    main = gmsh.model.getCurrent()
    fset = {int(t) for t in faces}
    occur: dict[int, dict[int, int]] = {}
    for t in fset:
        o_: dict[int, int] = defaultdict(int)
        for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False):
            o_[abs(int(c))] += 1
        occur[t] = dict(o_)
    bound = {t: sorted(occur[t]) for t in fset}
    curves = sorted({c for t in fset for c in bound[t]})
    adj = {c: sorted({int(x) for x in gmsh.model.getAdjacencies(1, c)[0]}) for c in curves}
    free_c = {c for c in curves if c not in pinned and all(f in fset for f in adj[c])}
    # (a rim: a curve one face bounds once - a hole, an outer edge; a seam, bounded twice by its one face, is inside)
    rim_c = {c for c in curves if len(adj[c]) == 1 and occur.get(adj[c][0], {}).get(c, 0) == 1}
    # the first mesh: every node, each face's elements, each curve's chain
    node_tags, coords, _p = gmsh.model.mesh.getNodes()
    tags = np.asarray(node_tags, dtype=np.int64)
    index = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
    index[tags] = np.arange(len(tags))
    xyz_all = np.asarray(coords, dtype=float).reshape(-1, 3)
    chains: dict[int, tuple[list[int], np.ndarray]] = {}
    for c in curves:
        ch_ = _chain(gmsh, c)
        if ch_ is not None:
            chains[c] = ch_
    first: dict[int, dict] = {}
    for t in sorted(fset):
        types, _et, conns = gmsh.model.mesh.getElements(2, t)
        quads = [tuple(int(v) for v in c) for et, cc in zip(types, conns, strict=True) if int(et) == 3
                 for c in np.asarray(cc, dtype=np.int64).reshape(-1, 4)]
        trias = [tuple(int(v) for v in c) for et, cc in zip(types, conns, strict=True) if int(et) == 2
                 for c in np.asarray(cc, dtype=np.int64).reshape(-1, 3)]
        if not quads and not trias:
            continue
        bnd = {v for c in bound[t] if c in chains for v in chains[c][0]}
        loc = {v: i for i, v in enumerate(sorted({v for e in quads + trias for v in e}))}
        X = xyz_all[index[np.asarray(sorted(loc), dtype=np.int64)]]
        w, _irr, side, poor = _face_measures(gmsh, t, X, [tuple(loc[v] for v in q) for q in quads],
                                             [tuple(loc[v] for v in tr) for tr in trias],
                                             {loc[v] for v in bnd if v in loc})
        lens: dict[int, list[float]] = {}
        for e in quads + trias:
            for i in range(len(e)):
                a_, b_ = e[i], e[(i + 1) % len(e)]
                d_ = float(np.linalg.norm(xyz_all[index[a_]] - xyz_all[index[b_]]))
                lens.setdefault(a_, []).append(d_)
                lens.setdefault(b_, []).append(d_)
        h_at = {v: float(np.mean(ls)) for v, ls in lens.items()}
        tri3 = [(q[0], q[1], q[2]) for q in quads] + [(q[0], q[2], q[3]) for q in quads] + list(trias)
        P3 = xyz_all[index[np.asarray(tri3, dtype=np.int64)]]
        H3 = np.asarray([[h_at[v] for v in tr] for tr in tri3], dtype=float)
        first[t] = {"quads": quads, "trias": trias, "worst": w, "side": side, "poor": poor,
                    "st": np.concatenate([P3[:, :, 0], P3[:, :, 1], P3[:, :, 2], H3], axis=1),
                    "com": np.asarray(gmsh.model.occ.getCenterOfMass(2, t), dtype=float),
                    "area": float(gmsh.model.occ.getMass(2, t))}
    # regions: faces joined through the free curves they share; a face with a curve that is not one chain, or not
    # meshed, is left out (its first mesh stands, and the curves it shares are pinned for the others)
    broken = {t for t in fset if t not in first or any(c not in chains for c in bound[t])}
    if broken:
        no("a face's first mesh or a curve of it could not be read", len(broken))
    free_all = set(free_c)
    pin_c: set[int] = set()
    regions: dict[tuple[int, ...], list[int]] = {}

    def build() -> None:
        """The free curves, the pinned ones and the regions, with the faces in `broken` left out (their curves
        pinned for the faces beside them)."""
        nonlocal free_c, pin_c, regions
        free_c = {c for c in free_all if not (set(adj[c]) & broken)}
        pin_c = set(curves) - free_c
        parent = {t: t for t in first if t not in broken}

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for c in sorted(free_c):
            fs_ = [f for f in adj[c] if f in parent]
            for f in fs_[1:]:
                ra, rb = find(fs_[0]), find(f)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
        groups: dict[int, list[int]] = defaultdict(list)
        for t in sorted(parent):
            groups[find(t)].append(t)
        regions = {tuple(g): g for g in groups.values()}

    build()
    if not regions:
        return out
    # SHMESH-115: the features keep their counts. A round hole's rim on a free face (a circle or arc no structured
    # step took) is given at least the first mesh's count there - the plan's hole rule, SHMESH-112 - and never fewer
    # than the rule (the quad mesher halves a curve's count and makes it odd: a rim of m in the copy comes out 2m);
    # a curved face's elements are capped at its arc across over the bend rule's rows (2-3), so a bend or fillet keeps
    # its rows whatever its neighbours' sizes
    rim_count: dict[int, int] = {}
    for c in sorted(rim_c & free_all):
        if c not in chains or gmsh.model.getType(1, c) not in ("Circle", "Ellipse"):
            continue
        n = len(chains[c][0]) - 1
        order_c, P_c = chains[c]
        if order_c[0] == order_c[-1] and len(adj[c]) == 1:
            d_ = float(np.sum(np.linalg.norm(np.diff(P_c, axis=0), axis=1))) / math.pi
            n = max(n, _hole_rule(d_, float(size.get(adj[c][0], 0.0) or d_)))
        m = max(3, math.ceil(n / 2))
        rim_count[c] = m + (1 - m % 2)
    cap_of: dict[int, float] = {}
    if BEND_CAP:
        bends_: dict[int, tuple] = {}
        for t, f in first.items():
            if gmsh.model.getType(2, t) == "Plane":
                continue
            bent = _bend_of(xyz_all, index, f["quads"], f["trias"])
            if bent is not None:
                bends_[t] = bent
        touching = {t: {u for c in bound[t] for u in adj[c] if u != t} for t in bends_}
        cap_of = _bend_caps(bends_, touching, float(floor or 0.0))
    out["hole_rims"] = len(rim_count)
    out["bend_faces"] = len(cap_of)
    out["caps"] = sorted([int(t), round(float(v), 3), round(float(np.median(f_["st"][:, 9:])), 3)]
                         for t, v in cap_of.items() for f_ in [first[t]])
    # the main model's CAD corners' nodes (a free curve's ends: the copy's corner nodes are set onto them)
    # (from the curves' chain ends: gmsh gives a closed curve no boundary point, though its chain starts at one)
    pt_tags: list[int] = sorted({int(chains[c][0][k]) for c in chains for k in (0, -1)})
    pt_xyz = xyz_all[index[np.asarray(pt_tags, dtype=np.int64)]] if pt_tags else np.zeros((0, 3))
    diag = max(1e-9, float(np.linalg.norm(np.ptp(xyz_all, axis=0)))) if len(xyz_all) else 1.0
    tol = 1e-6 * diag
    opts = ("Mesh.Algorithm", "Mesh.RecombineAll", "Mesh.MeshSizeMax", "Mesh.MeshSizeMin",
            "Mesh.MeshSizeFromCurvature", "Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints",
            "Mesh.MeshSizeFactor", "Mesh.Smoothing", "Mesh.RecombinationAlgorithm",
            "Mesh.QuadqsTopologyOptimizationMethods", "Mesh.QuadqsSizemapMethod")
    saved = {o: gmsh.option.getNumber(o) for o in opts}
    fd, tmp = tempfile.mkstemp(prefix="shell_qqr_", suffix=".brep")
    os.close(fd)
    sub = f"{main}_qqr"
    scale_of: dict[int, float] = {}

    def run_copy(only: set[int], check: bool = False) -> dict:
        """Mesh the faces `only` in a copy model: {"got": {face: (quads, trias)} as refs (a main node tag, or -1 - k
        for the k-th new node), "new": [(dim, main entity, xyz)], "lines": {free curve: [(ref, ref)]}, "changed":
        faces whose pinned counts the mesher changed, "lost": faces not found}. With `check`, only whether the copy's
        faces and curves are found again in the main model ({} or a MISFIT error), nothing meshed."""
        got: dict[int, tuple[list, list]] = {}
        changed: set[int] = set()
        lost: set[int] = set()
        newn: list[tuple[int, int, list[float]]] = []
        lines: dict[int, list[tuple[int, int]]] = {}
        view = None
        gmsh.model.add(sub)
        try:
            gmsh.model.occ.importShapes(tmp, highestDimOnly=False)
            gmsh.model.occ.synchronize()
            sub_of: dict[int, int] = {}
            taken: set[int] = set()
            cand = [(int(s), np.asarray(gmsh.model.occ.getCenterOfMass(2, s), dtype=float),
                     float(gmsh.model.occ.getMass(2, s))) for _d, s in gmsh.model.getEntities(2)]
            for t in sorted(only):
                f = first[t]
                hits = [s for s, c, a in cand if s not in taken and float(np.linalg.norm(c - f["com"])) <= 10 * tol
                        and abs(a - f["area"]) <= 1e-6 * max(f["area"], 1e-300) + tol * tol]
                if len(hits) == 1:
                    sub_of[t] = hits[0]
                    taken.add(hits[0])
                else:
                    lost.add(t)
            drop = [(2, s) for s, _c, _a in cand if s not in taken]
            if drop:
                gmsh.model.occ.remove(drop)
                gmsh.model.occ.synchronize()
            # the pinned curves as SHMESH-110 hands them over (half their segments; a curve of 4k cut at a node)
            ch: dict[int, tuple[list[int], np.ndarray]] = {}
            extra: dict[int, int] = {}
            cuts = []
            cut_faces: set[int] = set()
            for c in sorted({c for t in sub_of for c in bound[t]}):
                order, P = chains[c]
                n = len(order) - 1
                if c in free_c or (n + n % 2) % 4 == 2 or n < 3:
                    ch[c] = chains[c]
                    extra[c] = 0 if c in free_c else n % 2
                    continue
                h = n // 2
                k = {2: h, 0: h - 2, 1: h + 1, 3: h - 1}[h % 4]
                cut_faces.update(sub_of[t] for t in sub_of if c in bound[t])
                ch[-2 * c] = (order[:k + 1], P[:k + 1])
                ch[-2 * c - 1] = (order[k:], P[k:])
                extra[-2 * c] = 0
                extra[-2 * c - 1] = n % 2
                cuts.append(P[k])
            if cuts:
                pts = [gmsh.model.occ.addPoint(float(x), float(y), float(z)) for x, y, z in cuts]
                # only the faces with a cut curve: fragment also cuts the faces it is given against each other, and
                # faces that touch without sharing a curve (a mid-surface not sewn) would be cut or merged
                gmsh.model.occ.fragment([(2, s) for s in sorted(cut_faces)], [(0, q) for q in pts])
                gmsh.model.occ.synchronize()
                cand = [(int(s), np.asarray(gmsh.model.occ.getCenterOfMass(2, s), dtype=float),
                         float(gmsh.model.occ.getMass(2, s))) for _d, s in gmsh.model.getEntities(2)]
                taken = set()
                for t in sorted(sub_of):
                    f = first[t]
                    near_ = sorted((float(np.linalg.norm(c - f["com"])), s) for s, c, a in cand if s not in taken
                                   and float(np.linalg.norm(c - f["com"])) <= 1e3 * tol
                                   and abs(a - f["area"]) <= 1e-3 * max(f["area"], 1e-300) + tol * tol)
                    if not near_:
                        raise ValueError(f"{MISFIT}: a face was not found again after its curves were cut")
                    sub_of[t] = near_[0][1]
                    taken.add(near_[0][1])
            # the copy's curves to the main model's: by their ends and middle
            sub_curves = sorted({abs(int(c)) for s in sub_of.values()
                                 for _d, c in gmsh.model.getBoundary([(2, s)], oriented=False)})
            curve_of: dict[int, tuple[int, bool]] = {}
            used_mc: set[int] = set()
            for sc in sub_curves:
                lo, hi = gmsh.model.getParametrizationBounds(1, sc)
                p = np.asarray(gmsh.model.getValue(1, sc, [lo[0], 0.5 * (lo[0] + hi[0]), hi[0]]),
                               dtype=float).reshape(3, 3)
                best = None
                for mc, (_o, P) in ch.items():
                    if mc in used_mc:
                        continue
                    for rev in (False, True):
                        a, b = (P[-1], P[0]) if rev else (P[0], P[-1])
                        if float(np.linalg.norm(a - p[0])) <= 1e3 * tol and float(np.linalg.norm(b - p[2])) <= 1e3 * tol:
                            dmid = float(np.min(np.linalg.norm(P - p[1], axis=1)))
                            seglen = float(np.max(np.linalg.norm(np.diff(P, axis=0), axis=1))) if len(P) > 1 else 0.0
                            if dmid <= 0.75 * seglen + 1e3 * tol and (best is None or dmid < best[2]):
                                best = (mc, rev, dmid)
                if best is None:
                    raise ValueError(f"{MISFIT}: a curve of the copy was not found in the main model")
                curve_of[sc] = (best[0], best[1])
                used_mc.add(best[0])
            if check:
                if lost:
                    raise ValueError(f"{MISFIT}: a face was not found again in the copy")
                return {}
            for sc, (mc, _rev) in curve_of.items():
                if mc not in free_c:
                    gmsh.model.mesh.setTransfiniteCurve(sc, (len(ch[mc][0]) - 1 + extra[mc]) // 2 + 1)
                elif mc in rim_count:
                    gmsh.model.mesh.setTransfiniteCurve(sc, rim_count[mc] + 1)   # (SHMESH-115: a hole's rim)
            # sizes: the first mesh's own local sizes (the plan's: holes, bends, curvature, the user's sizes and
            # places), over what the quad mesher makes of a size; a bend's cap (SHMESH-115) under them
            st_all = np.vstack([np.column_stack([first[t]["st"][:, :9],
                                                 first[t]["st"][:, 9:] / REGION_SHRINK * scale_of.get(t, 1.0)])
                                for t in sub_of])
            if ceiling:
                # (the user's longest edge: the sizes given held under REGION_CEIL of it, over the shrink)
                st_all[:, 9:] = np.minimum(st_all[:, 9:], REGION_CEIL * float(ceiling) / REGION_SHRINK)
            view = gmsh.view.add("shell_qqr_size")
            gmsh.view.addListData(view, "ST", len(st_all), st_all.ravel().tolist())
            f_ = gmsh.model.mesh.field.add("PostView")
            gmsh.model.mesh.field.setNumber(f_, "ViewTag", view)
            gmsh.model.mesh.field.setNumber(f_, "UseClosest", 1)
            caps_ = []
            for t, s in sorted(sub_of.items()):
                if t in cap_of:
                    fc = gmsh.model.mesh.field.add("Constant")
                    gmsh.model.mesh.field.setNumber(fc, "VIn", cap_of[t] / REGION_SHRINK * min(1.0, scale_of.get(t, 1.0)))
                    gmsh.model.mesh.field.setNumbers(fc, "SurfacesList", [s])
                    caps_.append(fc)
            if caps_:
                mn_ = gmsh.model.mesh.field.add("Min")
                gmsh.model.mesh.field.setNumbers(mn_, "FieldsList", [f_] + caps_)
                f_ = mn_
            gmsh.model.mesh.field.setAsBackgroundMesh(f_)
            gmsh.option.setNumber("Mesh.Algorithm", 11)
            gmsh.option.setNumber("Mesh.RecombineAll", 1)
            gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
            gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
            gmsh.option.setNumber("Mesh.MeshSizeFactor", 1.0)
            gmsh.option.setNumber("Mesh.Smoothing", 0)
            if REGION_TOPO is not None:
                gmsh.option.setNumber("Mesh.QuadqsTopologyOptimizationMethods", REGION_TOPO)
            gmsh.option.setNumber("Mesh.MeshSizeMax", 4.0 * max(float(size.get(t, 0.0)) for t in sub_of) / REGION_SHRINK
                                  * max([scale_of.get(t, 1.0) for t in sub_of] + [1.0]))
            gmsh.option.setNumber("Mesh.MeshSizeMin", (float(floor) if floor else 0.0))
            gmsh.model.mesh.generate(2)
            same: dict[int, int] = {}
            dropped: set[int] = set()
            bad_curves: set[int] = set()
            for sc, (mc, rev) in curve_of.items():
                if mc in free_c:
                    continue
                try:
                    d_ = _map_curve(gmsh, sc, ch[mc], rev, same, extra[mc])
                    if d_ is not None:
                        dropped.add(d_)
                except ValueError:
                    bad_curves.add(sc)
            # the copy's CAD corners onto the main model's corner nodes
            if len(pt_xyz):
                for _d, p in gmsh.model.getEntities(0):
                    pn, px, _pp = gmsh.model.mesh.getNodes(0, p)
                    for v, x in zip(pn, np.asarray(px, dtype=float).reshape(-1, 3), strict=True):
                        dd = np.linalg.norm(pt_xyz - x, axis=1)
                        j = int(np.argmin(dd))
                        if float(dd[j]) <= 1e3 * tol and int(v) not in same:
                            same[int(v)] = pt_tags[j]
            new_at: dict[int, int] = {}
            for sc, (mc, _rev) in curve_of.items():
                if mc not in free_c:
                    continue
                inner, ix, _pp = gmsh.model.mesh.getNodes(1, sc, includeBoundary=False)
                for v, x in zip(inner, np.asarray(ix, dtype=float).reshape(-1, 3), strict=True):
                    if int(v) not in same and int(v) not in new_at:
                        new_at[int(v)] = -1 - len(newn)
                        newn.append((1, int(mc), x.tolist()))
                _t, _tg, conns = gmsh.model.mesh.getElements(1, sc)
                seg = (np.concatenate([np.asarray(x, dtype=np.int64) for x in conns]).reshape(-1, 2) if conns
                       else np.zeros((0, 2), dtype=np.int64))
                refs = []
                for a, b in seg:
                    ra = same.get(int(a), new_at.get(int(a)))
                    rb = same.get(int(b), new_at.get(int(b)))
                    if ra is None or rb is None:
                        miss = int(a) if ra is None else int(b)
                        _c, _pc, mdim, mtag = gmsh.model.mesh.getNode(miss)
                        raise ValueError(f"a node of a free curve was not placed (on {mdim}/{mtag}, "
                                         f"{gmsh.model.getType(1, sc)})")
                    refs.append((ra, rb))
                lines[int(mc)] = refs
            for t, s in sub_of.items():
                if {abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, s)], oriented=False)} & bad_curves:
                    changed.add(t)
                    continue
                types, _et, conns = gmsh.model.mesh.getElements(2, s)
                quads = [tuple(int(v) for v in c) for et, cc in zip(types, conns, strict=True) if int(et) == 3
                         for c in np.asarray(cc, dtype=np.int64).reshape(-1, 4)]
                trias = [tuple(int(v) for v in c) for et, cc in zip(types, conns, strict=True) if int(et) == 2
                         for c in np.asarray(cc, dtype=np.int64).reshape(-1, 3)]
                if not quads and not trias:
                    lost.add(t)
                    continue
                s_tags, s_xyz, _sp = gmsh.model.mesh.getNodes()
                s_tags = np.asarray(s_tags, dtype=np.int64)
                s_xyz = np.asarray(s_xyz, dtype=float).reshape(-1, 3)
                s_at = {int(x): i for i, x in enumerate(s_tags)}
                ok_ = True
                for d_ in sorted(dropped & {v for q in quads for v in q}):
                    m_ = _merge_at(d_, quads, s_xyz, s_at)
                    if m_ is None:
                        ok_ = False
                        break
                    quads, tri_ = m_
                    trias.append(tri_)
                if not ok_:
                    changed.add(t)
                    continue
                inner, ix, _pp = gmsh.model.mesh.getNodes(2, s, includeBoundary=False)
                for v, x in zip(inner, np.asarray(ix, dtype=float).reshape(-1, 3), strict=True):
                    if int(v) not in same and int(v) not in new_at:
                        new_at[int(v)] = -1 - len(newn)
                        newn.append((2, int(t), x.tolist()))
                try:
                    got[t] = ([tuple(same[v] if v in same else new_at[v] for v in q) for q in quads],
                              [tuple(same[v] if v in same else new_at[v] for v in q) for q in trias])
                except KeyError:
                    changed.add(t)
        finally:
            gmsh.model.remove()
            gmsh.model.setCurrent(main)
            if view is not None:
                gmsh.view.remove(view)
        return {"got": got, "new": newn, "lines": lines, "changed": changed, "lost": lost}

    t_end = time.monotonic() + (REGION_BUDGET_S if budget_s is None else min(REGION_BUDGET_S, budget_s))
    done: dict[tuple[int, ...], dict] = {}     # region -> the copy's answer holding all its faces
    changed_seen: set[int] = set()             # faces whose pinned curves the mesher would not hold
    crashed: list[tuple[int, ...]] = []        # regions whose copy stopped the mesher's process (a crash in gmsh)

    copy_s = [0.0]                             # how long the last copy took (a retry starts only if one fits)

    def room() -> bool:
        return time.monotonic() + copy_s[0] < t_end

    def attempt(roots: list[tuple[int, ...]]) -> None:
        only = {t for r in roots for t in regions[r]}
        t_copy = time.monotonic()
        try:
            res = _forked(lambda: run_copy(only), min(REGION_COPY_S, t_end - time.monotonic()))
        except TimeoutError:
            no("the quad mesher ran out of time", len(roots))
            return
        except _NoAnswer:
            if len(roots) == 1:
                crashed.append(roots[0])
            return
        except Exception as exc:  # noqa: BLE001 - these regions keep their first mesh
            no(f"the quad mesher failed ({str(exc)[:300]})", len(roots))
            return
        finally:
            copy_s[0] = time.monotonic() - t_copy
        for r in roots:
            fs_ = regions[r]
            if any(t in res["changed"] for t in fs_):
                no("the quad mesher changed a pinned curve's count")
                changed_seen.update(t for t in fs_ if t in res["changed"])
            elif any(t in res["lost"] or t not in res["got"] for t in fs_):
                no("a face was not found again in the copy")
            else:
                done[r] = res

    def misfits(fs_: list[int]) -> bool:
        """The copy of faces `fs_` does not match the main model (checked in a forked process, nothing meshed)."""
        try:
            _forked(lambda: run_copy(set(fs_), check=True), min(MISFIT_TEST_S, t_end - time.monotonic()))
        except _NoAnswer:
            return False
        except Exception as exc:  # noqa: BLE001 - a time-out or another failure is judged when meshed
            return MISFIT in str(exc)
        return False

    def smallest(part: list[int], ctx: list[int], test) -> list[int]:
        """A smallest piece of `part` that with `ctx` still fails `test` (halving; both halves kept when the failure
        needs faces from each: two faces that touch without sharing a curve)."""
        while len(part) > 1 and time.monotonic() < t_end:
            h = len(part) // 2
            a_, b_ = part[:h], part[h:]
            if test(a_ + ctx):
                part = a_
            elif test(b_ + ctx):
                part = b_
            else:
                a_min = smallest(a_, b_ + ctx, test)
                return a_min + smallest(b_, a_min + ctx, test)
        return part

    def judge(r: tuple[int, ...], note: bool = True) -> tuple[str | None, dict[int, list[float]], dict[int, bool]]:
        """Region r's copy against its first mesh: (why it is not kept, or None; its inside nodes placed; the faces
        whose copy came out the other way round). Measures only; `note` puts the counts in the record."""
        res = done[r]
        fs_ = regions[r]
        if time.monotonic() > t_end + JUDGE_GRACE_S:
            # (placing a big curved face's nodes on the CAD surface can take minutes: past the budget the region
            # keeps its first mesh)
            return JUDGE_LATE, {}, {}
        n_new, n_first = count_of(r)
        if not (REGION_BAND[0] * n_first <= n_new <= REGION_BAND[1] * n_first):
            return "its new mesh's element count is too far from the first", {}, {}
        # every new node on the region's free curves is a corner of its elements (else the curve and the faces beside
        # it would not share their nodes once put in)
        on_lines = {v for c in {c for t in fs_ for c in bound[t] if c in free_c} for ab in res["lines"].get(c, [])
                    for v in ab if v < 0}
        if on_lines - {v for t in fs_ for e in res["got"][t][0] + res["got"][t][1] for v in e if v < 0}:
            return "its new mesh has a node on a curve no element holds", {}, {}
        newn = res["new"]
        NX = np.asarray([x for _dm, _en, x in newn], dtype=float).reshape(-1, 3)

        def xyz_of(v: int, NX: np.ndarray = NX) -> np.ndarray:
            return xyz_all[index[v]] if v >= 0 else NX[-1 - v]

        # the region's edges: its pinned curves and rims (main nodes, and new nodes on a rim)
        edge_main = {v for t in fs_ for c in bound[t] if c in pin_c or c in rim_c for v in chains[c][0]}
        edge_new = {-1 - k for k, (dm, en, _x) in enumerate(newn) if dm == 1 and en in rim_c}
        irr_first = _irregular([e for t in fs_ for e in first[t]["quads"] + first[t]["trias"]], edge_main)
        poor_first = sum(int(first[t]["poor"]) for t in fs_)
        worst_new, poor_new = 1.0, 0
        placed: dict[int, list[float]] = {}
        flips: dict[int, bool] = {}
        for t in fs_:
            quads, trias = res["got"][t]
            used = sorted({v for e in quads + trias for v in e})
            on_curve = [v for v in used if v >= 0 or newn[-1 - v][0] == 1]
            inside = [v for v in used if v < 0 and newn[-1 - v][0] == 2]
            order_ = on_curve + inside
            loc = {v: i for i, v in enumerate(order_)}
            X = np.asarray([xyz_of(v) for v in order_], dtype=float).reshape(-1, 3)
            lq = [tuple(loc[v] for v in q) for q in quads]
            lt = [tuple(loc[v] for v in q) for q in trias]
            nb_ = len(on_curve)
            _w0, _i0, side, _p0 = _face_measures(gmsh, t, X, lq, [], set(range(nb_)))
            flips[t] = bool(first[t]["side"] and side and side != first[t]["side"])
            if inside and PLACE_FLAT and gmsh.model.getType(2, t) == "Plane":
                Xh = _place(X, lq, lt, nb_)
                if Xh is not None and _unfolded(gmsh, t, Xh, lq, lt):
                    X = Xh
            if inside and gmsh.model.getType(2, t) != "Plane":
                # (the quad mesher lays its nodes on its own triangulation of a curved face, a sag off it - 0.014 mm on
                # a radius of 30: each inside node set onto the CAD face)
                on_, _uv = gmsh.model.getClosestPoint(2, t, X[nb_:].ravel().tolist())
                X[nb_:] = np.asarray(on_, dtype=float).reshape(-1, 3)
            if inside and SMOOTH_ROUNDS and lq:
                _smooth(gmsh, t, X, lq, nb_, SMOOTH_ROUNDS, hold={v for tr in lt for v in tr},
                        until=t_end + JUDGE_GRACE_S)
            for v in inside:
                placed[v] = X[loc[v]].tolist()
            w, _irr, side2, poor = _face_measures(gmsh, t, X, lq, lt, set(range(nb_)))
            worst_new = min(worst_new, w if side2 == side or not side else w)
            poor_new += poor
        irr_new = _irregular([e for t in fs_ for e in res["got"][t][0] + res["got"][t][1]], edge_main | edge_new)
        worst_first = min(float(first[t]["worst"]) for t in fs_)
        if note:
            out["detail"].append({"faces": len(fs_), "first": [n_first, irr_first, poor_first, round(worst_first, 3)],
                                  "new": [n_new, irr_new, poor_new, round(worst_new, 3)]})
        if worst_new < min(MIN_JACOBIAN, worst_first) or poor_new > poor_first + max(POOR_SPARE, POOR_SHARE * n_new):
            return POOR_WHY, placed, flips
        if irr_new > REGION_IRREGULAR_SHARE * irr_first:
            return "its new mesh is not cleaner than the first", placed, flips
        return None, placed, flips

    def long_of(res: dict, fs_: list[int]) -> tuple[int, int]:
        """The elements of a region's new mesh with an edge past `ceiling`, and those with one under `floor`."""
        NX_ = np.asarray([x for _dm, _en, x in res["new"]], dtype=float).reshape(-1, 3)
        n_long, n_short = 0, 0
        for t in fs_:
            for e in res["got"][t][0] + res["got"][t][1]:
                P = np.asarray([xyz_all[index[v]] if v >= 0 else NX_[-1 - v] for v in e], dtype=float)
                L = np.linalg.norm(P - np.roll(P, 1, axis=0), axis=1)
                n_long += int(float(np.max(L)) > float(ceiling or math.inf))
                n_short += int(float(np.min(L)) < float(floor or 0.0))
        return n_long, n_short

    def count_of(r: tuple[int, ...]) -> tuple[int, int]:
        res = done[r]
        n_new = sum(len(res["got"][t][0]) + len(res["got"][t][1]) for t in regions[r])
        n_first = sum(len(first[t]["quads"]) + len(first[t]["trias"]) for t in regions[r])
        return n_new, n_first

    try:
        gmsh.write(tmp)
        roots = sorted(regions)
        # the copy is checked first, nothing meshed: faces whose copy does not match the main model (faces that
        # touch without sharing a curve, cut or merged by the copy's fragment) are found, smallest set first, and
        # keep their first mesh, their curves pinned for the faces beside them
        for _round in range(MISFIT_ROUNDS):
            bad_: list[int] = []
            for r in roots:
                if time.monotonic() < t_end and misfits(list(regions[r])):
                    bad_ += smallest(list(regions[r]), [], misfits)
            if not bad_:
                break
            broken.update(bad_)
            out["misfit_faces"] = out.get("misfit_faces", 0) + len(bad_)
            build()
            roots = sorted(regions)
        out["tried"] = sum(len(regions[r]) for r in roots)
        attempt(roots)
        # a region not made in the copy of them all is tried once alone; one whose count came out off its first
        # mesh's is meshed again alone with its sizes scaled
        if len(roots) > 1:
            for r in [r for r in roots if r not in done]:
                if time.monotonic() >= t_end:
                    break
                attempt([r])
        if crashed:
            # gmsh's quad mesher crashes on some faces even alone (a trimmed face of 141 short curves on a two-skin
            # mid-surface): the faces that crash it are found by halving the region, left with their first mesh
            # (their curves pinned for the faces beside them), and the rest is meshed again
            def crashes(fs_: list[int]) -> bool:
                try:
                    _forked(lambda: run_copy(set(fs_)) and None, min(CRASH_TEST_S, t_end - time.monotonic()))
                except _NoAnswer:
                    return True
                except Exception:  # noqa: BLE001 - no crash: a time-out or another failure is judged later
                    return False
                return False

            def culprits(fs_: list[int], depth: int) -> list[int]:
                if time.monotonic() >= t_end or depth > CRASH_DEPTH:
                    return []
                if len(fs_) == 1:
                    return list(fs_) if crashes(fs_) else []
                half = len(fs_) // 2
                a_, b_ = fs_[:half], fs_[half:]
                got_ = []
                for part in (a_, b_):
                    if crashes(part):
                        got_ += culprits(part, depth + 1)
                return got_

            for r in list(crashed):
                bad_ = culprits(list(regions[r]), 0)
                if not bad_:
                    no("the quad mesher stopped (gmsh crashed)", 1)
                    continue
                broken.update(bad_)
                out["crash_faces"] = out.get("crash_faces", 0) + len(bad_)
            old = set(regions)
            build()
            again = [r for r in sorted(regions) if r not in old and r not in done]
            for r in again:
                if time.monotonic() >= t_end:
                    break
                attempt([r])
        if changed_seen - broken and room():
            # faces whose pinned counts the mesher changed keep their first mesh (their curves pinned for the faces
            # beside them) and the rest is meshed again, once
            out["changed_faces"] = len(changed_seen - broken)
            broken.update(changed_seen)
            old = set(regions)
            build()
            for r in [r for r in sorted(regions) if r not in old and r not in done]:
                if not room():
                    break
                attempt([r])
        roots = sorted(regions)
        out["regions"] = len(roots)
        out["free_curves"], out["pinned_curves"] = len(free_c), len(pin_c)
        for r in roots:
            for _try in range(COUNT_TRIES):
                if r not in done or not room():
                    break
                n_new, n_first = count_of(r)
                out.setdefault("counts", []).append([n_first, n_new])
                if REGION_BAND[0] * n_first <= n_new <= REGION_BAND[1] * n_first:
                    break
                for t in regions[r]:
                    scale_of[t] = scale_of.get(t, 1.0) * math.sqrt(n_new / max(n_first, 1))
                keep_ = done.pop(r)
                attempt([r])
                if r not in done:
                    done[r] = keep_
                    break
        if ceiling:
            # SHMESH-117: a region with elements past the user's longest edge (the quad mesher's sizes spread round
            # its irregular nodes: big quads, not stretched ones) is meshed again with its sizes scaled down, at most
            # LONG_TRIES times; the mesh with the fewest such elements is kept, inside the count band
            for r in roots:
                for _try in range(LONG_TRIES):
                    if r not in done or not room():
                        break
                    n_long, n_short = long_of(done[r], regions[r])
                    n_new, n_first = count_of(r)
                    out.setdefault("long", []).append([n_new, n_long, n_short])
                    if n_long <= LONG_SHARE * n_new:
                        break
                    for t in regions[r]:
                        scale_of[t] = scale_of.get(t, 1.0) * LONG_STEP
                    keep_ = done.pop(r)
                    attempt([r])
                    if r not in done:
                        done[r] = keep_
                        break
                    n2, _n1 = count_of(r)
                    # (kept only when fewer elements are outside the user's edge sizes, the short ones counted too)
                    if sum(long_of(done[r], regions[r])) >= n_long + n_short or n2 > REGION_BAND[1] * n_first:
                        done[r] = keep_
                        break
        # a region refused for a poor or turned-over element is meshed again with its sizes a little smaller: the
        # quad mesher's cavity remeshing comes out differently, and one bad element is mostly not there next time
        for r in sorted(done):
            for _try in range(REFUSE_TRIES):
                if r not in regions or not room() or judge(r, note=False)[0] != POOR_WHY:
                    break
                keep_ = done.pop(r)
                for t in regions[r]:
                    scale_of[t] = scale_of.get(t, 1.0) * REFUSE_STEP
                attempt([r])
                if r not in done:
                    done[r] = keep_
                    break
                out["refused_again"] = out.get("refused_again", 0) + 1
    except Exception as exc:  # noqa: BLE001 - every face keeps its first mesh
        no(f"the quad mesher failed ({type(exc).__name__})")
        done = {}
    finally:
        gmsh.model.setCurrent(main)
        for o, v in saved.items():
            gmsh.option.setNumber(o, v)
        try:
            os.remove(tmp)
        except OSError:
            pass
    # judge each region against its first mesh; put the kept ones in the main model
    max_node = int(gmsh.model.mesh.getMaxNodeTag())
    for r in sorted(done):
        if r not in regions:
            continue
        try:
            why_, placed, flips = judge(r)
        except Exception as exc:  # noqa: BLE001 - measures only: the region keeps its first mesh
            why_, placed, flips = f"its new mesh could not be measured ({type(exc).__name__})", {}, {}
        if why_:
            no(why_)
            continue
        res = done[r]
        fs_ = regions[r]
        newn = res["new"]
        # in: the region's faces and free curves cleared, the new nodes and elements put on them
        tag_new: dict[int, int] = {}
        for t in fs_:
            for e in res["got"][t][0] + res["got"][t][1]:
                for v in e:
                    if v < 0 and v not in tag_new:
                        max_node += 1
                        tag_new[v] = max_node
        my_free = sorted({c for t in fs_ for c in bound[t] if c in free_c})
        try:
            gmsh.model.mesh.clear([(2, t) for t in fs_])
            if my_free:
                gmsh.model.mesh.clear([(1, c) for c in my_free])
            for c in my_free:
                vs = [v for v in sorted(tag_new, reverse=True) if newn[-1 - v][0] == 1 and newn[-1 - v][1] == c]
                if vs:
                    cx = np.asarray([newn[-1 - v][2] for v in vs], dtype=float).ravel().tolist()
                    par = gmsh.model.getParametrization(1, c, cx)
                    gmsh.model.mesh.addNodes(1, c, [tag_new[v] for v in vs], cx, list(par))
                conn_l = [(tag_new[v] if v < 0 else v) for ab in res["lines"].get(c, []) for v in ab]
                if conn_l:
                    gmsh.model.mesh.addElementsByType(c, 1, [], conn_l)
            for t in fs_:
                quads, trias = res["got"][t]
                if flips[t]:
                    quads = [q[::-1] for q in quads]
                    trias = [q[::-1] for q in trias]
                vs = sorted({v for e in quads + trias for v in e if v < 0 and newn[-1 - v][0] == 2}, reverse=True)
                if vs:
                    gmsh.model.mesh.addNodes(2, t, [tag_new[v] for v in vs],
                                             np.asarray([placed.get(v, newn[-1 - v][2]) for v in vs],
                                                        dtype=float).ravel().tolist())
                if quads:
                    gmsh.model.mesh.addElementsByType(t, 3, [], [(tag_new[v] if v < 0 else v) for q in quads for v in q])
                if trias:
                    gmsh.model.mesh.addElementsByType(t, 2, [], [(tag_new[v] if v < 0 else v) for q in trias for v in q])
        except Exception as exc:  # noqa: BLE001 - should not happen; said (the first mesh cannot come back here)
            no(f"its new mesh could not be put in ({type(exc).__name__})")
            raise
        out["regions_kept"] += 1
        out["kept"] += len(fs_)
        out["faces"] += [int(t) for t in fs_]
    return out


# ------------------------------------------------------------------------------------------------------ SHMESH-120
#: SHMESH-120: the whole route meshes IN THE MODEL, no copy: the structured faces' curves (washer rings and holes, the
#: counts other steps set) keep their counts, and every other face is meshed together by gmsh's quasi-structured quad
#: mesher in the main model itself (in a forked process, the parent's model untouched until the answer is in). gmsh's
#: quad mesher meshes every curve at half its count and splits every element at its edges' middles, so a held curve is
#: given half its count (the steps that hold a curve give it an even count first, SHMESH-121), and the washers' rings
#: are kept out of the quad mesher (hidden) and meshed after it from the curves it made. No copy: nothing is cut, no
#: face is lost, nothing is matched back; the forked process's nodes and elements go into the model by their own
#: entity tags
IN_MODEL = True
#: the quad mesher's elements come out about this share of the sizes it is given (measured in the model: 0.46 on a
#: flat plate with no field, 0.42 on the product's size fields); the sizes are scaled by MeshSizeFactor
IN_MODEL_SHRINK = 0.45
#: the new mesh's element count is aimed at the first mesh's (the plan's sizes) within this band; outside it the part
#: is meshed again with the sizes scaled by the root of the counts' ratio, at most IN_MODEL_TRIES meshes in all
IN_MODEL_BAND = (0.85, 1.2)
IN_MODEL_TRIES = 3
#: one forked mesh at most this long (seconds)
IN_MODEL_COPY_S = 420.0
#: a face that crashes gmsh's quad mesher (read from the forked process's log: the face it was meshing) is kept out
#: of it and meshed after by Frontal quads (IN_MODEL_AFTER_ALGO) from the curves the quad mesher made, at most this
#: many faces
IN_MODEL_CRASH_MAX = 6
IN_MODEL_AFTER_ALGO = 8
#: SHMESH-123: a face small against its element size h - under IN_MODEL_SMALL_AREA h^2, or narrower than
#: IN_MODEL_SMALL_WIDTH h (twice its area over its boundary's length) - is kept out of the quad mesher too and meshed
#: after it by IN_MODEL_SMALL_ALGO (Frontal-Delaunay, paired into quads where it can, triangles allowed) from the curves
#: it made: on the air spring mount's mid-surface the quad mesher left 261 of its 530 quads past Nastran's own limits on
#: 38 such faces (the later split made triangles of them)
IN_MODEL_SMALL = False
IN_MODEL_SMALL_AREA = 4.0
IN_MODEL_SMALL_WIDTH = 1.5
IN_MODEL_SMALL_ALGO = 6
#: SHMESH-124: a face where the quad mesher left at least IN_MODEL_PAST_MIN quads and IN_MODEL_PAST_SHARE of its quads
#: past Nastran's own limits (a fan of slivers off a B-spline face's collapsed side, a narrow face pinched between its
#: neighbours' counts) is meshed once more after it by Frontal-Delaunay like the small faces, the rest by the quad
#: mesher as before; the mesh with fewer quads past the limits is kept
IN_MODEL_REDO_PAST = True
#: SHMESH-127: LOCAL TROUBLE NEVER COSTS THE WHOLE MESH. A face the quad mesher stops (crashes) or hangs on - the last
#: face its log names - is kept out of it and meshed after it by Frontal-Delaunay, and the rest meshed again (each try
#: at most IN_MODEL_TRY_S); with no face named it runs once more without its topology optimisation. The faces it left
#: empty, folded or past Nastran's limits (SHMESH-124's share) are meshed again the same way, up to
#: IN_MODEL_REPAIR_ROUNDS times while the trouble falls. Folded or poor quads left, and held counts it changed, are told,
#: not refused: the steps after it mend or split them (a washer whose circle changed keeps gmsh's annulus, SHMESH-45),
#: and the delivered mesh is checked whole (shell_adapter: only an invalid one is refused). Before it, the route was
#: refused whole on a hat rail (a crash), a curved panel (a hang), a beaded panel (a held count) and others
IN_MODEL_REPAIR_ROUNDS = 2
#: SHMESH-130: VIRTUAL TOPOLOGY - SHORT CAD CURVES DO NOT PIN THE MESH. A model point where exactly two curves meet,
#: both bounding the same faces, the line running on smoothly (turning under IN_MODEL_VT_TURN degrees) and one of the
#: two shorter than IN_MODEL_VT_SHORT x the faces' element size, is not a place the mesh must stop: the curves through
#: such points (a chain) are meshed as one (gmsh's compound curve, IN_MODEL_VT_COMPOUND: no curve under it gets its
#: own two segments) and, once the faces are meshed, every node along the chain - the points' own nodes too - is slid
#: along it to even spacing (IN_MODEL_VT_SLIDE), the faces' inside nodes evened after (settle). The CAD is not
#: changed, every face and curve keeps its tag and name; the nodes stay on the chain (a bend, bead or sharp edge stays
#: a line of nodes); hole rims, washers' circles and every curve the route holds are left alone. Why: the mid-surface
#: of a customer part has 127 curves shorter than half the element size; each pinned two or three nodes within a
#: millimetre, the quad mesher fanned rows into them and the tapered quads there were split (the irregular nodes sat
#: near short-curve ends at twice the mesh's rate)
#: Measured OFF: on that customer part the chains took irregular nodes 16.8 -> 23.6% (compound alone) and 31.6% (with
#: the capped slide, the count fell 8161 -> 5353); on seven public panels they changed nothing (within 0.5 points)
IN_MODEL_VT = False
#: SHMESH-131: A PERFORATED STRETCH STANDS ASIDE BY FACE. A face that borders a washer's ring and is narrow for its
#: size (twice its area over its boundary's length under IN_MODEL_ASIDE_W x its element size: the webs between holes
#: of a perforated sheet) is kept out of the quad mesher and meshed after it as today (Frontal quads), the rest of the
#: part by the quad mesher. Why: on a perforated base (693 holes) the quad mesher's webs took irregular nodes
#: 43.2 -> 55.2%
IN_MODEL_ASIDE = True
IN_MODEL_ASIDE_W = 2.0
#: SHMESH-135: ... and a face with at least IN_MODEL_ASIDE_LOOPS holes in it, narrow for its size the same way, stands
#: aside without a ring round it (on this route the washer step is off, so there are no rings to border: the
#: perforated base's plate never stood aside); where such faces hold IN_MODEL_ASIDE_PART of the part's area the whole
#: route stands aside and the part keeps today's mesh (shell_adapter)
IN_MODEL_ASIDE_LOOPS = 8
IN_MODEL_ASIDE_PART = 0.5
#: SHMESH-133: A REPAIR THAT FOLDS IS TRIED AS TRIANGLES. When the faces meshed again by Frontal-Delaunay come out no
#: better as quads (recombined quads fold on a curved flange), they are meshed again as triangles; and a repair run is
#: given the time the quad mesher's own tries took (a round duct's repair ran out of time at the try limit)
IN_MODEL_REPAIR_TRI = True
#: (only the faces with at least this share of their quads folded: a face with a fold or two keeps its quads, the
#: steps after mend them - as triangles every repaired face of the beads training file took its triangles to 27%)
IN_MODEL_TRI_FOLD_SHARE = 0.05
#: (the 2D algorithm of a face meshed as triangles: Frontal-Delaunay; it meshes a periodic face after its neighbours)
IN_MODEL_TRI_ALGO = 6
#: (and at the first mesh's own sizes, not the count loop's scale)
IN_MODEL_TRI_NEUTRAL = True
#: (a narrow ring among them - a face between two closed curves, narrower than its size - is one row of quads
#: instead: its two curves held at one count, node paired with node across; its triangles could only be needles)
IN_MODEL_ROWS = True
#: SHMESH-179: a ring's kept-out curves (meshed after the quad mesher at their own counts) meshed before it is zipped
ROWS_EXACT_FIRST = True
#: SHMESH-149: at most this many faces the quad mesher could not mesh beside kept-out strips are cured by sending
#: those strips back to it; past that every strip goes back
STRIPS_RELEASE_MAX = 8
#: (how many rings of faces out from the face the quad mesher failed on are searched for strips to give back)
STRIPS_RELEASE_RINGS = 3


def _strips_near(gmsh, f: int, mapped) -> set[int]:
    """SHMESH-149: the kept-out strips nearest the face the quad mesher failed on - those sharing a curve or a corner
    point with it, else with the ring of faces round it, out to STRIPS_RELEASE_RINGS rings (a periodic face meets
    the strips only across a corner face often)."""
    def pts(t):
        return {abs(int(p)) for _d, p in gmsh.model.getBoundary([(2, t)], oriented=False, recursive=True)}

    def curves(t):
        return {abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False)}

    if f in mapped:
        return {f}
    reach = {f}
    for _ring in range(STRIPS_RELEASE_RINGS):
        c_ = set().union(*(curves(t) for t in reach))
        p_ = set().union(*(pts(t) for t in reach))
        got = {t for t in mapped if t not in reach and (curves(t) & c_ or pts(t) & p_)}
        if got:
            return got
        reach |= {int(t) for c in c_ for t in gmsh.model.getAdjacencies(1, c)[0]}
    return set()
#: SHMESH-138: a closed curve held in the quad mesher keeps at least this many (it doubles them: 8 round a hole, the
#: hole rule's floor)
IN_MODEL_RIM_MIN = 4
#: SHMESH-132: THE COUNT FOLLOWS THE SIZE. The faces meshed after the quad mesher (kept out, crashed, repaired) are
#: meshed at the same scale as the rest; before, they kept the first scale whatever the factor, and a panel whose
#: count sat in such a face stayed at 12x its first mesh's count through three tries. The scale is the factor over the
#: quad mesher's own first factor (Frontal-Delaunay does not halve and split its sizes, so the same factor made its
#: elements 2-3x too long: edges past 1.5x the size asked on 3% of a customer part)
IN_MODEL_AFTER_SCALED = True
IN_MODEL_VT_SHORT = 0.5
IN_MODEL_VT_TURN = 20.0
IN_MODEL_VT_COMPOUND = True
IN_MODEL_VT_SLIDE = True
#: (each node slid at most IN_MODEL_VT_SLIDE_CAP x the faces' element size: slid the whole way, quads beside a long
#: slide folded - 155 on a customer part)
IN_MODEL_VT_SLIDE_CAP = 0.25
#: SHMESH-128 (lab): the first mesh's sizes held at least IN_MODEL_FLOOR x the user's smallest edge
IN_MODEL_FLOOR = 0.0
#: SHMESH-163: A CAD SLIVER NEVER SEEDS A CLUSTER. A CAD edge far shorter than the user's shortest edge (under
#: IN_MODEL_TINY_EDGE of it - a fillet run out to a point, a 3-sided face of a few hundredths of a mm2, as exported
#: CAD has at its corners) makes the first mesh tiny there, and the quad mesher read those sizes as its size map: a
#: dense knot of irregular nodes, triangles from it across the face (la_air_sk's tab corner: 0.034 to 0.085 mm edges,
#: 186 triangles). The size map is held at the user's shortest edge within IN_MODEL_TINY_REACH of it round such
#: edges' ends; everywhere else it is the first mesh's, as before (held everywhere - SHMESH-128 - a cup and a tub
#: lost structure).
IN_MODEL_TINY_EDGE = 0.0
#: SHMESH-162: a cut ring's hole meshed again after the quad mesher to the count its outer loop came out at (the quad
#: mesher sets its own counts along runs of four-sided faces, over the ones held)
IN_MODEL_RING_MATCH = True
#: SHMESH-162: a cut ring's count carried along the run of four-curve faces its curve starts (_pin_runs)
IN_MODEL_PIN_RUNS = True
#: SHMESH-162: a strip beside a cut ring takes its two long sides to one count through the cut face's pieces (_fit_side)
IN_MODEL_FIT_SIDES = True
IN_MODEL_TINY_REACH = 3.0
#: SHMESH-162 (lab, off): a cut ring's curves touched by no face the quad mesher meshes meshed at full count after it
#: (the quad mesher subdivides every curve it meshes, a kept-out face's too: not needed; on lg_groove_mid it hung)
IN_MODEL_RING_EARLY = False
IN_MODEL_TRY_S = 180.0
#: SHMESH-127: and each try at most IN_MODEL_TRY_SHARE of the route's budget (not under IN_MODEL_TRY_MIN): a try that
#: hangs on one face leaves time to try again without it (a panel's first try hung its whole budget, 138 s)
IN_MODEL_TRY_SHARE = 0.35
IN_MODEL_TRY_MIN = 30.0
IN_MODEL_PAST_MIN = 3
IN_MODEL_PAST_SHARE = 0.1
#: SHMESH-125: the part's free rims (curves of one face) are held at the first mesh's counts, evened: the quad mesher's
#: own sizes made a bend six rows across where the bend rule asks two (a quarter of the quads shorter than half the
#: size asked) and grew the open faces past 1.5 times it (shell_adapter)
IN_MODEL_HOLD_RIMS = True
#: SHMESH-134: A NARROW FACE'S ENDS KEEP THEIR ROWS. Each curve no longer than IN_MODEL_NARROW_END x its face's size
#: on a face narrower than IN_MODEL_NARROW_W x that size (twice its area over its boundary's length: a bend, a flange
#: strip) is held like a free rim, at the first mesh's count evened. Why: with only its free rims held, a 10 mm bend
#: between two flanges took six rows across where the first mesh had two (quads 1.8 x 6 mm, aspect past 4 on 2% of a
#: pan). Measured OFF: the pan's aspect came inside its aim (2% -> 0.16% past 4) but on the beads training file the
#: free faces took the count cut the held strips could not (a bead panel's edges 4.0 -> 5.1 mm) and irregular nodes
#: rose 16.4 -> 30.3% (held only at two segments: the same)
IN_MODEL_NARROW_W = 0.0
IN_MODEL_NARROW_END = 3.0
#: (only an end the first mesh gave at most this many segments: the bend rule's rows across)
IN_MODEL_NARROW_ROWS = 2
#: SHMESH-126: the quad mesher is given the first mesh's own local sizes (each element's mean edge, the plan's holes,
#: bends and the user's sizes in them) as its background, gmsh's curvature and boundary sizing off, the factor still
#: aimed at the first mesh's count; with the user's longest edge (`ceiling`) the sizes are held under IN_MODEL_CEIL of
#: it. With the model's own sizing the quad mesher's size map clustered small and large elements (a channel: a quarter
#: of its quads shorter than half the size, 1% past 1.5 times it); gmsh's Mesh.MeshSizeMax does not reach it
IN_MODEL_FIRST_SIZES = True
#: SHMESH-137: THE COUNT LOOP KEEPS UNDER THE USER'S LONGEST EDGE. With the user's longest edge (`ceiling`) a try with
#: more than this share of its elements past it loses to any try without, and the factor is not raised past it. Why:
#: the quad mesher's sizes spread wider than the first mesh's; pushed to the first mesh's count, 2.6% of a customer
#: part's elements (and 3% of the beads training file's) came out past 1.5x the size asked
IN_MODEL_LONG_SHARE = 0.0
IN_MODEL_CEIL = 0.8
#: SHMESH-139: THE CLEAN LAYOUT AIMS AT THE SIZE ASKED. The count loop aims the median of each element's mean edge
#: over its face's size at 1 (within IN_MODEL_AIM_BAND), not at the first mesh's count - on the air spring that count
#: gave a 3.5 mm median at 5 mm asked, on a part in metres a 10 mm median at 6 mm; and the first mesh's sizes it is
#: given are held under IN_MODEL_AIM_CAP x its face's size (a bend or hole finer stays finer)
IN_MODEL_AIM = False
#: SHMESH-139: gmsh's Mesh.QuadqsSizemapMethod (None: gmsh's own, 3). Its default ignores a background view with a
#: warning - the first mesh's sizes reach the quad mesher only through the curves held. Method 0 (the view read) was
#: measured worse: a beaded panel asked 4 mm came out at a 1.6 mm median and the air-spring-size part ran past its 15
#: minutes; the sizes typed in one place stand aside instead (PLACE_ASIDE)
IN_MODEL_SIZEMAP: int | None = None
#: gmsh's Mesh.QuadqsScalingOnTriangulation in the model (None: gmsh's own, 0.75 - its first triangulation made at
#: three quarters of the size, so its quads come out under the size asked)
IN_MODEL_SCALING: float | None = None
#: SHMESH-139: faces carrying a size the user typed in one place (an area, a picked face, a face along a picked edge)
#: stand aside from the quad mesher and are meshed after it at the first mesh's own sizes (shell_adapter)
PLACE_ASIDE = True
IN_MODEL_AIM_BAND = (0.95, 1.05)
IN_MODEL_AIM_CAP = 1.0
#: ... the first try's factor over IN_MODEL_SHRINK's (the first mesh's mean edges are not gmsh's sizes)
IN_MODEL_FIRST_SHRINK = 1.0
#: gmsh's Mesh.QuadqsTopologyOptimizationMethods in the model (None: gmsh's own, its cavity remeshing on - the fewest
#: irregular nodes; the same part may come out a little differently each time, which the product allows)
IN_MODEL_TOPO: int | None = None
#: SHMESH-148: THE QUAD MESHER NEVER SPENDS MINUTES ON ITS CAVITY REMESHING. gmsh's option is three digits, each a
#: method on (100 patterns on simple faces, 010 disk remeshing, 001 cavity remeshing); 0 is gmsh's own - ALL of them,
#: not none. IN_MODEL_TOPO_LIGHT (110: all but the cavity remeshing) is used from the first try when the first mesh has
#: more than IN_MODEL_TOPO_BIG elements, and for the next try when a try runs out of time or sticks, before any face
#: is given up; _TOPO_OFF (100: the face patterns only) is the last. Why: a flanged pan's whole model (32k elements)
#: spent 5 min in the cavity remeshing - each try cut at its clock, a face given up, the same again, then the retry
#: "without" it ran with 0, all on again - and the route was dropped; at 40k quads the mesher alone took 66 s with
#: it and 12 s with 110 (11 s with 100), and at 148k it did not finish in 15 min
IN_MODEL_TOPO_LIGHT: int | None = 110
IN_MODEL_TOPO_BIG = 15000
_TOPO_OFF = 100
#: a new mesh with more than IN_MODEL_FOLD_SHARE of its quads (and more than the first mesh had) at a scaled Jacobian
#: under IN_MODEL_MIN_JAC (folded or flat) is not kept; fewer are left to the steps after it (the mend, the split of a
#: quad past Nastran's limits), and the mesh they deliver is checked whole (shell_adapter: a whole route that delivers
#: an invalid mesh, or one past Nastran's limits, is refused)
IN_MODEL_MIN_JAC = 0.05
IN_MODEL_FOLD_SHARE = 0.01
#: ... and with more quads under POOR_JACOBIAN than the first mesh had, give or take this share of its elements
IN_MODEL_POOR_SHARE = 0.03


def _first_sizes(gmsh, faces: list[int], ceiling: float | None, floor: float | None = None,
                 cap: dict[int, float] | None = None, tiny: tuple[np.ndarray, float, float] | None = None
                 ) -> np.ndarray | None:
    """SHMESH-126: the model's mesh on `faces` as a gmsh list view of triangles ("ST": 9 coordinates, 3 values), each
    element's value its mean edge (held under IN_MODEL_CEIL of `ceiling`); None when there is no mesh."""
    node_tags, coords, _p = gmsh.model.mesh.getNodes()
    if not len(node_tags):
        return None
    tags = np.asarray(node_tags, dtype=np.int64)
    X = np.asarray(coords, dtype=float).reshape(-1, 3)
    idx = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
    idx[tags] = np.arange(len(tags))
    rows: list[np.ndarray] = []
    for t in faces:
        types, _et, conns = gmsh.model.mesh.getElements(2, int(t))
        for ty, cc in zip(types, conns, strict=True):
            k = 4 if int(ty) == 3 else 3 if int(ty) == 2 else 0
            if not k:
                continue
            P = X[idx[np.asarray(cc, dtype=np.int64).reshape(-1, k)]]
            size = np.mean([np.linalg.norm(P[:, i] - P[:, (i + 1) % k], axis=1) for i in range(k)], axis=0)
            if ceiling:
                size = np.minimum(size, IN_MODEL_CEIL * float(ceiling))
            if cap and cap.get(int(t)):
                size = np.minimum(size, float(cap[int(t)]))     # (SHMESH-139: never coarser than asked)
            if floor:
                size = np.maximum(size, float(floor))
            if tiny is not None and len(tiny[0]):
                # (SHMESH-163: held at the shortest edge round a CAD sliver's ends)
                cen = P.mean(axis=1)
                d_ = np.min(np.linalg.norm(cen[:, None, :] - tiny[0][None, :, :], axis=2), axis=1)
                size = np.where(d_ <= tiny[2], np.maximum(size, tiny[1]), size)
            for a, b, c in ([(0, 1, 2)] if k == 3 else [(0, 1, 2), (0, 2, 3)]):
                rows.append(np.column_stack([P[:, a], P[:, b], P[:, c], size, size, size]))
    if not rows:
        return None
    out = np.vstack(rows)
    return _thin_view(out, IN_MODEL_VIEW_TO) if IN_MODEL_VIEW_MAX and len(out) > IN_MODEL_VIEW_MAX else out


#: SHMESH-148: the sizes view the quad mesher reads (by each point's closest triangle: gmsh's search goes through them
#: all, for every point it sizes - its cost grows as the square of the part) of more than IN_MODEL_VIEW_MAX triangles
#: is thinned to about IN_MODEL_VIEW_TO - in each cell of a grid sized to give that many over the part's area, the
#: triangle of the middle size, and every triangle of a cell with a fine place (_thin_view); a smaller view is read
#: whole, as before. Why: a pan's 64k-triangle view held the
#: mesher in its first step for minutes; on a 11k view, 345 samples gave the same count (44.6k against 43.7k quads)
#: in 64 s against 95 s. Thinned to 3,000, a 3,600-triangle bent sheet put a triangle in its bend's rows
IN_MODEL_VIEW_MAX = 12000
IN_MODEL_VIEW_FINE = 0.6
IN_MODEL_VIEW_TO = 6000


def _thin_view(V: np.ndarray, n: int) -> np.ndarray:
    """SHMESH-148: about n rows of the "ST" view V - per grid cell (sized to give n cells over its area) the row of
    the middle size (the smallest made a flat pan's floor 0.7x its size, with bands of 1 mm elements at 3.7 mm); a
    cell holding a size under IN_MODEL_VIEW_FINE of its middle one (a fine place) keeps every row."""
    P = V[:, :9].reshape(-1, 3, 3)
    area = float(0.5 * np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1).sum())
    if area <= 0:
        return V
    cell = math.sqrt(area / float(n))
    key = np.floor(P.mean(axis=1) / cell).astype(np.int64)
    order = np.lexsort((V[:, 9], key[:, 2], key[:, 1], key[:, 0]))
    k_sorted = key[order]
    first = np.ones(len(order), dtype=bool)
    first[1:] = (k_sorted[1:] != k_sorted[:-1]).any(axis=1)
    starts = np.flatnonzero(first)
    counts = np.diff(np.append(starts, len(order)))
    mid = starts + (counts - 1) // 2
    s = V[order, 9]
    fine = s[starts] < IN_MODEL_VIEW_FINE * s[mid]
    keep = np.zeros(len(order), dtype=bool)
    keep[mid] = True
    cell_of = np.repeat(np.arange(len(starts)), counts)
    keep |= fine[cell_of]
    return V[np.sort(order[keep])]


#: SHMESH-153: A HOLE CUT INTO ARCS KEEPS ITS RING. A free loop of the part (a hole's rim) made of several curves - a
#: hole across a cylinder's seam is two half circles - is held, all its curves together, at no fewer than
#: IN_MODEL_RIM_MIN segments in the quad mesher (each curve at least its share). Before, only a rim of ONE closed curve
#: was: a 5 mm hole on a boss's seam, two arcs held at one segment each (four after the mesher's split), was meshed
#: over by the quad mesher's patterns and the part lost its clean layout (SHMESH-146 refused it)
IN_MODEL_RIM_LOOPS = True
#: SHMESH-153: a face meshed after the quad mesher (small, crashed, set aside) that gmsh will not mesh that way goes
#: back to the quad mesher, the try made again (each face once)
IN_MODEL_PERIODIC_BACK = True


def _rim_floor(gmsh, curves: list[int]) -> dict[int, int]:
    """SHMESH-153: {curve: the fewest segments it is held at in the quad mesher} for the curves among `curves` that
    make a free loop of two or more curves (each on one face only, not a seam its face runs twice): the loop's
    IN_MODEL_RIM_MIN shared out over its curves."""
    free: list[int] = []
    for c in curves:
        try:
            up = [int(x) for x in gmsh.model.getAdjacencies(1, int(c))[0]]
            if len(up) != 1:
                continue
            runs = [abs(int(x)) for _d, x in gmsh.model.getBoundary([(2, up[0])], combined=False, oriented=True)]
        except Exception:  # noqa: BLE001, S112 - a curve not read: no floor for it
            continue
        if runs.count(int(c)) == 1:
            free.append(int(c))
    parent = {c: c for c in free}

    def root(c: int) -> int:
        while parent[c] != c:
            parent[c] = parent[parent[c]]
            c = parent[c]
        return c

    at: dict[int, list[int]] = {}
    for c in free:
        for p in gmsh.model.getAdjacencies(1, c)[1]:
            at.setdefault(int(p), []).append(c)
    for cs in at.values():
        for c in cs[1:]:
            parent[root(c)] = root(cs[0])
    loops: dict[int, list[int]] = {}
    for c in free:
        loops.setdefault(root(c), []).append(c)
    out: dict[int, int] = {}
    for cs in loops.values():
        pts = [p for c in cs for p in gmsh.model.getAdjacencies(1, c)[1]]
        # (a loop: every point of it shared by exactly two of its curves)
        if len(cs) < 2 or any(pts.count(p) != 2 for p in pts):
            continue
        share = -(-IN_MODEL_RIM_MIN // len(cs))
        for c in cs:
            out[c] = share
    return out


#: SHMESH-156: A HOLE NEAR AN EDGE GETS A RING OF QUADS. A hole's rim (a loop of curves on one face, not its outer
#: loop) held with segments longer than IN_MODEL_NECK times the narrowest gap from it to the face's other curves (a bolt
#: hole 2 mm from a groove's fillet, its rim at 4.3 mm segments) is held finer in the quad mesher: segments about that
#: gap long, at most IN_MODEL_NECK_MAX times its count. The quad mesher then lays one row of quads through the neck; with
#: the coarse rim it could only fill it with triangles (lv_boss: triangles at every bolt hole, today and before).
IN_MODEL_NECK: float | None = 1.5
IN_MODEL_NECK_MAX = 2.0
IN_MODEL_NECK_SAMPLES = 48
#: (a band as wide all round - a washer's ring, its rim a ring width from its outer loop - is no neck: its two loops
#: pair row by row as they are)
IN_MODEL_NECK_EVEN = 1.5


def _pts(gmsh, c: int, n: int) -> np.ndarray:
    lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
    ts = np.linspace(lo[0], hi[0], n + 1)
    return np.asarray(gmsh.model.getValue(1, int(c), ts.tolist()), dtype=float).reshape(-1, 3)


def _neck_floor(gmsh, hold: dict[int, int], skip: set[int] | None = None) -> dict[int, int]:
    """SHMESH-156: {curve: the fewest segments it is held at in the quad mesher (after its halving)} for the held
    curves of the hole rims that sit close to another curve of their face (module notes). The faces in `skip` - kept
    out of the quad mesher, a washer's ring among them - are left as planned: a ring's rim faces its own outer loop
    a ring width away, and doubled there its two loops no longer matched (the ring was lost)."""
    if not IN_MODEL_NECK:
        return {}
    skip = skip or set()
    out: dict[int, int] = {}
    faces: set[int] = set()
    for c in hold:
        try:
            up = [int(x) for x in gmsh.model.getAdjacencies(1, int(c))[0]]
        except Exception:  # noqa: BLE001, S112 - a curve not read: no neck for it
            continue
        if len(up) == 1 and up[0] not in skip:
            faces.add(up[0])
    for t in sorted(faces):
        try:
            loops = [[abs(int(x)) for x in cl] for cl in gmsh.model.occ.getCurveLoops(int(t))[1] if len(cl)]
        except Exception:  # noqa: BLE001, S112 - a face gmsh cannot loop: as before
            continue
        if len(loops) < 2:
            continue
        length = [sum(float(gmsh.model.occ.getMass(1, c)) for c in cl) for cl in loops]
        outer = int(np.argmax(length))
        for j, cl in enumerate(loops):
            if j == outer or not all(c in hold for c in cl):
                continue
            if any(len(gmsh.model.getAdjacencies(1, c)[0]) != 1 for c in cl):
                continue
            others = sorted({c for jj, o in enumerate(loops) if jj != j for c in o} - set(cl))
            if not others:
                continue
            try:
                R = np.vstack([_pts(gmsh, c, IN_MODEL_NECK_SAMPLES) for c in cl])
                O = np.vstack([_pts(gmsh, c, IN_MODEL_NECK_SAMPLES) for c in others])
            except Exception:  # noqa: BLE001, S112 - a rim not sampled: as held
                continue
            near_ = np.sqrt(((R[:, None, :] - O[None, :, :]) ** 2).sum(-1)).min(axis=1)
            gap = float(near_.min())
            if float(near_.max()) <= IN_MODEL_NECK_EVEN * gap:
                continue
            L = length[j]
            k_now = sum(int(hold[c]) for c in cl)
            if k_now <= 0 or gap <= 0 or L / k_now <= IN_MODEL_NECK * gap:
                continue
            k_new = min(int(math.ceil(L / gap)), int(IN_MODEL_NECK_MAX * k_now))
            for c in cl:
                share = int(math.ceil(0.5 * k_new * float(gmsh.model.occ.getMass(1, c)) / max(L, 1e-300)))
                out[c] = max(out.get(c, 1), share)
    return out


#: SHMESH-166: THE QUAD MESHER'S RUNS GET ONE COUNT FROM US. gmsh's quasi-structured mesher (Algorithm 11) makes runs of
#: four-sided faces transfinite and gives every curve across a run the mean of their counts - held curves included
#: (probe, gmsh 4.15.2: three faces in a row held at 8/10/12/14 came out 14/14/14/14; Algorithms 8 and 6 keep 8/12/16/8).
#: A washer's or a strip's held count was then lost where it met such a run. A run that touches a kept-out face (a
#: ring, a strip: meshed after with its own counts) is given that face's count before it meshes; a run whose kept-out
#: curves disagree, or that touches none, is left to gmsh. Faces join a run only across sides of like length (within
#: IN_MODEL_RUN_RATIO): with every four-sided face joined and the largest held count spread, a fan of annular strips
#: took its outer arcs' count on its inner ones (triangles 0.65 -> 7.3% on a fan with strips). OFF: measured on the
#: shell-look set (20 parts) the first form also cost a ligament plate (4.2 -> 7.4% triangles) and a boss in a groove
#: (0.96 -> 2.3%) and won nowhere by eye; the narrowed form above is not yet measured on the set.
IN_MODEL_RUN_COUNTS = False
IN_MODEL_RUN_RATIO = 1.5


def runs_of(opp: dict[int, dict[int, int]]) -> list[set[int]]:
    """SHMESH-166: the runs ("chords") of four-sided faces: {face: {curve: the curve across from it}} -> the sets of
    curves joined through faces as opposite sides."""
    parent: dict[int, int] = {}

    def root(c: int) -> int:
        parent.setdefault(c, c)
        while parent[c] != c:
            parent[c] = parent[parent[c]]
            c = parent[c]
        return c

    for o in opp.values():
        for a, b in o.items():
            ra, rb = root(int(a)), root(int(b))
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    out: dict[int, set[int]] = {}
    for c in list(parent):
        out.setdefault(root(c), set()).add(c)
    return [out[k] for k in sorted(out)]


def run_count(run: set[int], given: dict[int, int], fixed: set[int], locked: set[int] = frozenset()) -> int | None:
    """SHMESH-166: the one count a run takes (None: leave it to gmsh) - see IN_MODEL_RUN_COUNTS. `fixed`: curves of
    kept-out faces (their one count is the run's); `locked`: curves whose count is not ours to read (a joined chain's)."""
    if run & set(locked):
        return None
    held = {c: int(given[c]) for c in run if c in given}
    if not held:
        return None
    kept = {held[c] for c in held if c in fixed}
    if len(kept) != 1:
        return None
    return kept.pop()


def run_counts(gmsh, given: dict[int, int], hidden: set[int], locked: set[int] = frozenset()) -> dict[int, int]:
    """SHMESH-166: {curve: segments} to set so every run of visible four-sided faces carries one count. `given`: the
    segments already set on held curves (as the quad mesher reads them); `hidden`: faces kept out of it."""
    opp: dict[int, dict[int, int]] = {}
    fixed: set[int] = set()
    for _d, t in gmsh.model.getEntities(2):
        if int(t) in hidden:
            fixed |= {abs(int(c)) for _dd, c in gmsh.model.getBoundary([(2, int(t))], oriented=False)}
            continue
        o = _opposite(gmsh, int(t))
        if o is not None:
            L = {c: float(gmsh.model.occ.getMass(1, int(c))) for c in o}
            o = {a: b for a, b in o.items()
                 if max(L[a], L[b]) <= IN_MODEL_RUN_RATIO * max(min(L[a], L[b]), 1e-300)}
            if o:
                opp[int(t)] = o
    out: dict[int, int] = {}
    for run in runs_of(opp):
        n = run_count(run, given, fixed, locked)
        if n is None:
            continue
        for c in sorted(run):
            if c not in fixed and given.get(c) != n:
                out[c] = n
    return out


def _in_model_child(gmsh, hold: dict[int, int], hidden: set[int], factor: float, log: str,
                    small: set[int] | frozenset = frozenset(), sizes: np.ndarray | None = None,
                    topo: int | None = None, chains: list | None = None,
                    tri: set[int] | frozenset = frozenset(), chain_caps: list[float] | None = None,
                    rows: set[int] | frozenset = frozenset(), place: set[int] | frozenset = frozenset(),
                    exact: dict[int, int] | None = None, mapped: dict[int, tuple] | None = None,
                    strips: dict | None = None, early: dict[int, int] | None = None,
                    pins: set[int] | frozenset = frozenset()) -> dict:
    """In the forked process: the model's mesh cleared, the held curves at half their counts, the hidden faces kept
    out, everything else meshed by the quasi-structured quad mesher; then the hidden faces meshed by Frontal quads from
    the curves it made. Returns every entity's nodes and elements ({(dim, tag): (node tags, xyz, params, types, element
    tags, element nodes)}) and how many elements each face has."""
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    gmsh.option.setNumber("General.Terminal", 1)
    gmsh.option.setNumber("General.Verbosity", 4)
    if CPU_CLOCK[0]:
        # (SHMESH-new2: one thread - gmsh's threaded surface stage is not repeatable, and a threaded try's CPU seconds
        # grow with the machine's load)
        gmsh.option.setNumber("General.NumThreads", 1)
        gmsh.option.setNumber("Mesh.MaxNumThreads2D", 1)
    gmsh.model.mesh.clear()
    in_chain = {int(c) for ch in (chains or []) for c, _s in ch}
    rim_lo = _rim_floor(gmsh, [int(c) for c in hold]) if IN_MODEL_RIM_LOOPS else {}
    try:
        neck_lo = _neck_floor(gmsh, {int(c): int(k) for c, k in hold.items()},
                              {int(x) for x in hidden} | {int(x) for x in small})
    except Exception:  # noqa: BLE001 - the rims as held
        neck_lo = {}
    given: dict[int, int] = {}
    for c, k in sorted(hold.items()):
        if int(c) not in in_chain:
            # (SHMESH-138: a closed curve - a hole's rim - never under IN_MODEL_RIM_MIN there: halved to 2 its two
            # segments lie on each other and gmsh's patterns lay a plain grid over the hole)
            lo = IN_MODEL_RIM_MIN if len({int(x) for x in gmsh.model.getAdjacencies(1, int(c))[1]}) <= 1 else 1
            # (SHMESH-153: ... nor a hole whose rim is several curves - its loop together)
            lo = max(lo, int(rim_lo.get(int(c), 1)))
            # (SHMESH-156: ... nor a hole's rim coarse against the neck beside it)
            lo = max(lo, int(neck_lo.get(int(c), 1)))
            if int(c) in pins:
                lo = 1          # (SHMESH-162: a cut ring's curves at its own counts - the loop pairs node to node)
            given[int(c)] = max(lo, int(k) // 2)
            gmsh.model.mesh.setTransfiniteCurve(int(c), given[int(c)] + 1)
    if IN_MODEL_RUN_COUNTS and given:
        # SHMESH-166: each run of four-sided faces the quad mesher will average its counts over takes one count here
        # first, so what was held there is what it keeps
        for c, n in sorted(run_counts(gmsh, given, set(hidden) | set(small), in_chain | set(pins)).items()):
            gmsh.model.mesh.setTransfiniteCurve(int(c), int(n) + 1)
    if pins and IN_MODEL_PIN_RUNS:
        pin_given = _pin_runs(gmsh, {int(c): max(1, int(hold[c]) // 2) for c in hold if int(c) in pins}, in_chain)
        hold = dict(hold)
        hold.update({c: 2 * h_ for c, h_ in pin_given.items()})
    if chains and IN_MODEL_VT_COMPOUND:
        for ch in chains:
            gmsh.model.mesh.setCompound(1, [int(c) for c, _s in ch])
    hidden = set(hidden) | set(small)
    exact = dict(exact or {})
    for c, k in sorted(exact.items()):
        # (SHMESH-149: a feature strip's own curves - its ends - meshed after the quad mesher at their own counts)
        gmsh.model.mesh.setTransfiniteCurve(int(c), int(k) + 1)
    for t in sorted(small):
        gmsh.model.mesh.setAlgorithm(2, int(t), IN_MODEL_SMALL_ALGO)    # (SHMESH-123: meshed after, Frontal-Delaunay)
    for t in sorted(set(tri) & set(small)):
        gmsh.model.mesh.setAlgorithm(2, int(t), IN_MODEL_TRI_ALGO)      # (SHMESH-133/136: as triangles)
    early = {int(c): int(k) for c, k in (early or {}).items()}
    if hidden:
        gmsh.model.setVisibility([(2, int(t)) for t in sorted(hidden)], 0)
        if exact or early:
            gmsh.model.setVisibility([(1, int(c)) for c in sorted(set(exact) | set(early))], 0)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
    gmsh.option.setNumber("Mesh.Algorithm", 11)
    gmsh.option.setNumber("Mesh.RecombineAll", 1)
    base_f = gmsh.option.getNumber("Mesh.MeshSizeFactor")
    if sizes is not None and len(sizes):
        # (SHMESH-126: the first mesh's local sizes the background, nothing else)
        view = gmsh.view.add("shell_qqm_size")
        gmsh.view.addListData(view, "ST", len(sizes), sizes.ravel().tolist())
        f_ = gmsh.model.mesh.field.add("PostView")
        gmsh.model.mesh.field.setNumber(f_, "ViewTag", view)
        gmsh.model.mesh.field.setNumber(f_, "UseClosest", 1)
        gmsh.model.mesh.field.setAsBackgroundMesh(f_)
        if IN_MODEL_SIZEMAP is not None:
            # (SHMESH-139: gmsh's own size map, 3, ignores a background view - the first mesh's sizes were never read)
            gmsh.option.setNumber("Mesh.QuadqsSizemapMethod", IN_MODEL_SIZEMAP)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 1e22)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.0)
        base_f = 1.0
    gmsh.option.setNumber("Mesh.MeshSizeFactor", base_f * factor)
    if topo is not None:
        gmsh.option.setNumber("Mesh.QuadqsTopologyOptimizationMethods", topo)
    if IN_MODEL_SCALING is not None:
        gmsh.option.setNumber("Mesh.QuadqsScalingOnTriangulation", IN_MODEL_SCALING)
    gmsh.model.mesh.generate(2)
    zipped = []
    zip_why: dict = {}
    if early:
        # (SHMESH-162: a cut ring's curves between kept-out faces alone - its hole, its edge pieces beside a strip -
        # meshed now at their full counts: the quad mesher halves and subdivides only the curves it meshes a face of)
        from meshpipeline.engines.gmsh import shell_features as SF_e
        gmsh.model.setVisibility([(1, int(c)) for c in sorted(early)], 1)
        for c, k in sorted(early.items()):
            try:
                SF_e.mesh_curve(gmsh, int(c), int(k))
            except Exception as exc:  # noqa: BLE001 - the ring is meshed by Frontal quads after
                zip_why[f"curve {int(c)}"] = f"ring curve: {type(exc).__name__}"[:80]
    if exact and ROWS_EXACT_FIRST:
        # SHMESH-179: a kept-out curve of a ring zipped as one row (a hole's box in a strip: its curves meet kept-out
        # faces only) is meshed at its own count before the ring is zipped - after it, the ring found it empty
        from meshpipeline.engines.gmsh import shell_features as SF_r
        row_c = {abs(int(c)) for t in set(rows) & hidden for _d, c in gmsh.model.getBoundary([(2, int(t))],
                                                                                          oriented=False)}
        for c in sorted(set(exact) & row_c):
            try:
                SF_r.mesh_curve(gmsh, int(c), int(exact[c]))
            except Exception as exc:  # noqa: BLE001 - meshed with the rest below
                zip_why[f"curve {int(c)}"] = f"ring curve: {type(exc).__name__}"[:80]
                continue
            exact.pop(c)
            gmsh.model.setVisibility([(1, int(c))], 1)
    for t in sorted(set(rows) & hidden):
        if int(t) in _BOX_CORNERS and _kite_ring(gmsh, int(t), _BOX_CORNERS[int(t)], zip_why):
            zipped.append(int(t))      # (SHMESH-179: a hole's box in a strip, kite corners)
            continue
        # (SHMESH-136: a narrow ring - one row of quads across, its curves' nodes paired; else triangles below)
        if pins and IN_MODEL_RING_MATCH and any(
                abs(int(c)) in pins for _d, c in gmsh.model.getBoundary([(2, int(t))], oriented=False)):
            _match_ring(gmsh, int(t), zip_why)
        if _zip_ring(gmsh, int(t), zip_why):
            zipped.append(int(t))
    strip_done: list[int] = []
    strip_why: dict = {}
    if strips:
        # (SHMESH-141: the strips as rows of quads, before the other faces meshed after)
        strip_done = _mesh_strips(gmsh, strips, hold, hidden, strip_why)
    if hidden:
        gmsh.model.setVisibility([(2, int(t)) for t in sorted(hidden)], 1)
        only_vis = 0
        if exact or mapped:
            # (SHMESH-149: with feature strips kept out, only the kept-out faces are meshed after: a face the quad
            # mesher left empty is the quad route's own to mend, as without them)
            rest_vis = [(2, int(t)) for _d, t in gmsh.model.getEntities(2) if int(t) not in hidden]
            if rest_vis:
                gmsh.model.setVisibility(rest_vis, 0)
            only_vis = 1
        if exact or mapped:
            # (SHMESH-149: the strips' own ends meshed at their counts, then each strip as mapped rows of quads
            # between the nodes the quad mesher put on its long sides; a strip that cannot is meshed below by
            # Frontal quads, and why is told)
            from meshpipeline.engines.gmsh import shell_features as SF_
            if exact:
                gmsh.model.setVisibility([(1, int(c)) for c in sorted(exact)], 1)
            for c, k in sorted(exact.items()):
                try:
                    SF_.mesh_curve(gmsh, int(c), int(k))
                except Exception as exc:  # noqa: BLE001
                    zip_why[f"curve {int(c)}"] = f"end curve: {type(exc).__name__}"[:80]
            for t, (sides_, r_) in sorted((mapped or {}).items()):
                if int(t) in hidden:
                    if pins and IN_MODEL_FIT_SIDES:
                        _fit_side(gmsh, sides_, set(hidden))
                    why_ = SF_.mesh_strip(gmsh, int(t), sides_, int(r_))
                    if why_ is None:
                        zipped.append(int(t))
                    else:
                        zip_why[int(t)] = f"strip: {why_}"[:80]
            # (the faces made here - strips and washer rows - are kept out of the meshing below: gmsh reads a face
            # whose nodes all lie on its curves as empty and would mesh it again)
            made_ = {int(t) for t in zipped}
            if made_:
                gmsh.model.setVisibility([(2, t) for t in sorted(made_)], 0)
                hidden = set(hidden) - made_
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", only_vis)
        gmsh.option.setNumber("Mesh.MeshOnlyEmpty", 1)
        gmsh.option.setNumber("Mesh.Algorithm", IN_MODEL_AFTER_ALGO)
        # (SHMESH-132: the faces meshed after at the same scale as the rest - the factor the count was aimed by)
        gmsh.option.setNumber("Mesh.MeshSizeFactor",
                              base_f * (factor * IN_MODEL_SHRINK / IN_MODEL_FIRST_SHRINK if IN_MODEL_AFTER_SCALED else 1.0))
        if tri:
            # (SHMESH-133: these as triangles: every other face recombined as before)
            gmsh.option.setNumber("Mesh.RecombineAll", 0)
            for t in sorted(hidden - set(tri)):
                gmsh.model.mesh.setRecombine(2, int(t))
        tri_now = set(tri) & hidden
        if tri_now and IN_MODEL_TRI_NEUTRAL and hidden - tri_now:
            # (SHMESH-136: the faces meshed as triangles first, at the first mesh's own sizes - a narrow bend meshed
            # at the count's scale came out needles - the rest after them)
            gmsh.model.setVisibility([(2, int(t)) for t in sorted(hidden - tri_now)], 0)
            gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
            gmsh.option.setNumber("Mesh.MeshSizeFactor", base_f)
            print("Info    : SHMESH-136 meshing the faces made triangles", flush=True)
            gmsh.model.mesh.generate(2)
            gmsh.model.setVisibility([(2, int(t)) for t in sorted(hidden - tri_now)], 1)
            gmsh.option.setNumber("Mesh.MeshOnlyVisible", only_vis)
            gmsh.option.setNumber("Mesh.MeshSizeFactor",
                                  base_f * (factor * IN_MODEL_SHRINK / IN_MODEL_FIRST_SHRINK if IN_MODEL_AFTER_SCALED
                                            else 1.0))
        elif tri_now and IN_MODEL_TRI_NEUTRAL:
            gmsh.option.setNumber("Mesh.MeshSizeFactor", base_f)
        place_now = (set(place) & hidden) - tri_now
        if place_now:
            # (SHMESH-139: the faces sized in one place by the user first, at the first mesh's own sizes - what the
            # user asked there - the rest after them at the count's scale)
            f_now = gmsh.option.getNumber("Mesh.MeshSizeFactor")
            rest_ = hidden - place_now
            if rest_:
                gmsh.model.setVisibility([(2, int(t)) for t in sorted(rest_)], 0)
                gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
            gmsh.option.setNumber("Mesh.MeshSizeFactor", base_f)
            # (sizes carried in from their curves too, as today's mesher does: a hole edge picked at 1 mm grades out
            # into its plate - from the size view alone its rim's triangles reached 30 mm into the plate)
            ext_ = gmsh.option.getNumber("Mesh.MeshSizeExtendFromBoundary")
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
            print("Info    : SHMESH-139 meshing the faces sized in one place", flush=True)
            gmsh.model.mesh.generate(2)
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", ext_)
            if rest_:
                gmsh.model.setVisibility([(2, int(t)) for t in sorted(rest_)], 1)
                gmsh.option.setNumber("Mesh.MeshOnlyVisible", only_vis)
            gmsh.option.setNumber("Mesh.MeshSizeFactor", f_now)
        print("Info    : SHMESH-120 meshing the kept-out faces", flush=True)
        gmsh.model.mesh.generate(2)
    if chains and IN_MODEL_VT_SLIDE:
        _vt_slide(gmsh, chains, caps=chain_caps)
    ents, count = _mesh_ents(gmsh, bool(chains))
    return {"ents": ents, "count": count, "zipped": zipped, "zip_why": zip_why, "strips": strip_done,
            "strip_why": strip_why}


def _mesh_ents(gmsh, skip_discrete: bool = False) -> tuple[dict, dict[int, int]]:
    """Every entity's nodes and elements ({(dim, tag): (node tags, xyz, params, types, element tags, element nodes)})
    and how many elements each face has."""
    ents: dict = {}
    count: dict[int, int] = {}
    for dim in (0, 1, 2):
        for _d, t in gmsh.model.getEntities(dim):
            if gmsh.model.getType(dim, t).startswith("Discrete") and skip_discrete:
                continue        # (SHMESH-130: a compound's own entity, not one of the model's)
            nt, nx, npar = gmsh.model.mesh.getNodes(dim, t, includeBoundary=False, returnParametricCoord=True)
            types, etags, enodes = gmsh.model.mesh.getElements(dim, t)
            ents[(dim, int(t))] = (np.asarray(nt, dtype=np.int64), np.asarray(nx, dtype=float),
                                   np.asarray(npar, dtype=float), [int(x) for x in types],
                                   [np.asarray(x, dtype=np.int64) for x in etags],
                                   [np.asarray(x, dtype=np.int64) for x in enodes])
            if dim == 2:
                count[int(t)] = int(sum(len(x) for x in etags))
    return (_canonical(ents) if IN_MODEL_CANONICAL else ents), count


#: SHMESH-140: the forked mesh's nodes and elements put in an order of their own places, not of how they were made -
#: the same mesh then reads the same twice. Why: a strip's grid (SHMESH-141) laid from another corner on one run in
#: three gave a bent bracket the same nodes numbered otherwise (175 of 552), and the settle step then evened them
#: otherwise (0.3 mm)
IN_MODEL_CANONICAL = True


def _canonical(ents: dict) -> dict:
    """SHMESH-140: `ents` (_mesh_ents) with each face's nodes in the order of their places (rounded to a millionth of
    the model's size) and each curve's along it - each entity's own tags kept, given out in that order -, and each
    face's elements started at their least node (their turn kept) and in the order of their nodes."""
    allx = [e[1].reshape(-1, 3) for e in ents.values() if len(e[1])]
    if not allx:
        return ents
    X_all = np.vstack(allx)
    q_mm = max(float(np.ptp(X_all, axis=0).max()), 1e-300) * 1e-6
    top = int(max(int(e[0].max()) for e in ents.values() if len(e[0])))
    new_of = np.arange(top + 1, dtype=np.int64)
    out: dict = {}
    for key, (nt, nx, npar, types, etags, enodes) in ents.items():
        if len(nt) > 1:
            X = nx.reshape(-1, 3)
            q = np.round(X / q_mm)
            if key[0] == 1 and len(npar) == len(nt):
                order = np.argsort(npar, kind="stable")      # (a curve's nodes along it)
            else:
                order = np.lexsort((q[:, 2], q[:, 1], q[:, 0]))
            tags = np.sort(nt)
            new_of[nt[order]] = tags
            k = len(npar) // len(nt) if len(npar) % len(nt) == 0 else 0
            npar_ = npar.reshape(len(nt), k)[order].ravel() if k else npar
            out[key] = (tags, X[order].ravel(), npar_, types, etags, enodes)
        else:
            out[key] = (nt, nx, npar, types, etags, enodes)
    for key, (nt, nx, npar, types, etags, enodes) in out.items():
        e2, n2 = [], []
        for _ty, et, en in zip(types, etags, enodes, strict=True):
            k = len(en) // len(et) if len(et) else 0
            if not k:
                e2.append(et)
                n2.append(en)
                continue
            E = new_of[en.reshape(-1, k)]
            if key[0] < 2:
                # (a curve's elements stay in their order along it)
                e2.append(et)
                n2.append(E.ravel())
                continue
            if k > 2:
                # (each element from its least node, the same way round)
                r = E.argmin(axis=1)
                E = np.take_along_axis(E, (r[:, None] + np.arange(k)[None, :]) % k, axis=1)
            idx = np.lexsort(np.sort(E, axis=1).T[::-1])
            e2.append(np.sort(et))
            n2.append(E[idx].ravel())
        out[key] = (nt, nx, npar, types, e2, n2)
    return out


def _put_ents(gmsh, ents: dict) -> None:
    """The model's whole mesh replaced by `ents` (_mesh_ents), entity by entity (the same tags)."""
    gmsh.model.mesh.clear()
    for key in sorted(ents):
        nt, nx, npar, _ty, _et, _en = ents[key]
        if len(nt):
            # (gmsh read parametric coordinates for only some nodes of an entity - an IGES B-spline face's seam or
            # pole: addNodes takes all of them or none, so a short list is dropped and gmsh works them out)
            par = npar.tolist() if len(npar) == key[0] * len(nt) else []
            gmsh.model.mesh.addNodes(key[0], key[1], nt.tolist(), nx.tolist(), par)
    for key in sorted(ents):
        _nt, _nx, _np, types, etags, enodes = ents[key]
        if types:
            gmsh.model.mesh.addElements(key[0], key[1], types, [x.tolist() for x in etags],
                                        [x.tolist() for x in enodes])


def _log_tail(log: str, n: int = 400) -> str:
    """The last n characters of a forked quad mesher's log (what it was doing when it stopped)."""
    try:
        with open(log, encoding="utf-8", errors="replace") as fh:
            return fh.read()[-n:]
    except OSError:
        return ""


def _culprit(log: str) -> int | None:
    """The face gmsh was meshing when its process stopped (the last 'surface N' its log names), or None."""
    import re

    try:
        with open(log, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    # (its topology step names a face "Face N", its surface mesher "surface N")
    hits = re.findall(r"(?:[Ss]urface|Face) (\d+)", text[-200000:])
    return int(hits[-1]) if hits else None


def _in_model_measure(gmsh, res: dict, faces: list[int], edge: set[int]) -> dict:
    """The new mesh's measures over `faces`: elements, triangles, inside nodes (not on a curve or a corner) and the
    irregular ones among them, the worst scaled Jacobian of its quads, its quads under POOR_JACOBIAN."""
    ents = res["ents"]
    xyz: dict[int, np.ndarray] = {}
    on_edge: set[int] = set()
    for (dim, _t), (nt, nx, _np, _ty, _et, _en) in ents.items():
        X = nx.reshape(-1, 3)
        for i, v in enumerate(nt.tolist()):
            xyz[v] = X[i]
        if dim < 2:
            on_edge.update(nt.tolist())
    n_el, n_tri, poor, worst = 0, 0, 0, 1.0
    elems: list[tuple[int, ...]] = []
    folded: dict[int, list] = {}
    for t in faces:
        got = ents.get((2, int(t)))
        if got is None:
            continue
        _nt, _nx, _np, types, _et, en = got
        quads = [tuple(q) for ty, cc in zip(types, en, strict=True) if ty == 3 for q in cc.reshape(-1, 4).tolist()]
        trias = [tuple(q) for ty, cc in zip(types, en, strict=True) if ty == 2 for q in cc.reshape(-1, 3).tolist()]
        n_el += len(quads) + len(trias)
        n_tri += len(trias)
        elems += quads + trias
        if quads:
            P = np.asarray([[xyz[v] for v in q] for q in quads], dtype=float)
            nt_, _x, np_ = got[0], got[1], got[2]
            uv_ = (dict(zip(nt_.tolist(), np.asarray(np_, dtype=float).reshape(-1, 2).tolist(), strict=True))
                   if len(np_) == 2 * len(nt_) else {})
            N = _quad_normals(gmsh, int(t), quads, xyz, uv_)
            own = np.cross(P[:, 2] - P[:, 0], P[:, 3] - P[:, 1])
            side = float(np.sign(np.sum(np.einsum("ij,ij->i", own, N))) or 1.0)
            J = _jacs(P, side * N)
            worst = min(worst, float(J.min()))
            poor += int((J < POOR_JACOBIAN).sum())
            if float(J.min()) < IN_MODEL_MIN_JAC:
                folded[int(t)] = [int((J < IN_MODEL_MIN_JAC).sum()), len(quads)]
    inside = {v for e in elems for v in e} - on_edge
    irr = _irregular(elems, on_edge)
    return {"elements": n_el, "trias": n_tri, "inside": len(inside), "irregular": irr, "worst": round(worst, 3),
            "poor": poor, "folded": folded}


#: SHMESH-120: the new mesh's inside nodes settled before it goes in: on a curved face each is put back onto the CAD
#: face (the quad mesher lays them on its own triangulation of it - a sag off it, a warp in every quad there), and on
#: every face they are evened IN_MODEL_SMOOTH times (each to the middle of its neighbours, back onto the face, only
#: where no quad round it gets worse)
IN_MODEL_SETTLE = True
#: SHMESH-129: TIME. A node put back onto a curved face goes from its own parameter by Newton steps on the face's
#: derivatives, and a quad's normal is read at its nodes' parameters: gmsh's getClosestPoint (a projection from nothing,
#: per point) was ~80% of a curved panel's time on this route (py-spy: darts 710 s, swage 623 s)
IN_MODEL_NEAR = True
IN_MODEL_SMOOTH = 6


#: SHMESH-159: A FOLDED QUAD IS MENDED WHERE IT LIES. After the quad mesher (and the settle), a face with a quad folded
#: or flat (scaled Jacobian under IN_MODEL_MIN_JAC) is mended in place, nothing meshed again: its inside nodes near the
#: fold are moved, round by round, to the middle of their neighbours (back onto the face), each move kept only where
#: the worst quad round the node gets better; a fold still there is swapped with a quad beside it (the six nodes of the
#: pair split the other way: the split with the best worst corner, kept only when it is better and unfolded). Every
#: face, the strips' mapped rows and a face closed on itself too - gmsh will not mesh those again after the quad
#: mesher. Only nodes inside a face move: a strip's mapped rows have none, so a fold there is left to the swap (on
#: s05 with the wider floor count the corner strip's flat quads were not what lost the feature mesh - six long quads
#: there, 8 to 1, past the aspect limit's outer line were; SHMESH-158's round gate stays).
IN_MODEL_UNTANGLE = True
IN_MODEL_UNTANGLE_ROUNDS = 30
IN_MODEL_UNTANGLE_RINGS = 2
#: (a fold neither move nor swap mended - a small face with every node on its curves, a corner where small fillets
#: meet - is split into its two triangles across the diagonal that leaves both unfolded, each corner's sine at least
#: this: two triangles where they lie, not the whole face meshed again)
IN_MODEL_UNTANGLE_SPLIT = 0.26


def _untangle(gmsh, res: dict, faces: list[int], until: float) -> dict:
    """SHMESH-159: the folded quads of `faces` mended in place in `res` (module notes). Returns
    {"faces": n, "folded_before": k, "folded_after": k2, "moved": m, "swapped": w}."""
    ents = res["ents"]
    xyz: dict[int, np.ndarray] = {}
    for (_d, _t), (nt, nx, _np, _ty, _et, _en) in ents.items():
        X = nx.reshape(-1, 3)
        for i, v in enumerate(nt.tolist()):
            xyz[v] = X[i]
    rec = {"faces": 0, "folded_before": 0, "folded_after": 0, "moved": 0, "swapped": 0, "split": 0}
    next_tag = [1 + max((int(np.max(np.asarray(e))) for (_d, _t), v in ents.items() for e in v[4] if len(e)),
                        default=0)]
    for t in faces:
        if time.monotonic() > until:
            break
        got = ents.get((2, int(t)))
        if got is None:
            continue
        nt, nx, npar, types, etags, enodes = got
        qi = [i for i, ty in enumerate(types) if int(ty) == 3]
        if not qi:
            continue
        Qarr = enodes[qi[0]].reshape(-1, 4)
        quads = [tuple(int(v) for v in q) for q in Qarr.tolist()]
        own = nt.tolist()
        uv_ = (dict(zip(own, np.asarray(npar, dtype=float).reshape(-1, 2).tolist(), strict=True))
               if len(npar) == 2 * len(nt) else {})
        N = _quad_normals(gmsh, int(t), quads, xyz, uv_)
        P = np.asarray([[xyz[v] for v in q] for q in quads], dtype=float)
        side = float(np.sign(np.sum(np.einsum("ij,ij->i", np.cross(P[:, 2] - P[:, 0], P[:, 3] - P[:, 1]), N))) or 1.0)
        N = side * N

        def jq(k: int, q=None, quads=quads, N=N) -> float:
            q = quads[k] if q is None else q
            return float(_jacs(np.asarray([[xyz[v] for v in q]], dtype=float), N[k:k + 1])[0])

        J = np.asarray([jq(k) for k in range(len(quads))])
        bad = [k for k in range(len(quads)) if J[k] < IN_MODEL_MIN_JAC]
        if not bad:
            continue
        rec["faces"] += 1
        rec["folded_before"] += len(bad)
        inside = set(own)
        quads_of: dict[int, list[int]] = defaultdict(list)
        nbr: dict[int, set[int]] = defaultdict(set)
        for k, q in enumerate(quads):
            for i in range(4):
                quads_of[q[i]].append(k)
                nbr[q[i]].update((q[(i + 1) % 4], q[(i - 1) % 4]))
        # (the inside nodes within IN_MODEL_UNTANGLE_RINGS rings of the folds)
        near = {v for k in bad for v in quads[k]}
        for _r in range(IN_MODEL_UNTANGLE_RINGS):
            near |= {w for v in near for w in nbr[v]}
        movable = sorted(v for v in near if v in inside)
        pos = {v: i for i, v in enumerate(own)}
        X = nx.reshape(-1, 3)
        U = np.asarray(npar, dtype=float).reshape(-1, 2) if uv_ else None
        for _round in range(IN_MODEL_UNTANGLE_ROUNDS):
            if time.monotonic() > until:
                break
            moved = 0
            for v in movable:
                ks = quads_of[v]
                before = min(J[k] for k in ks)
                if before >= POOR_JACOBIAN:
                    continue
                target = np.mean([xyz[w] for w in nbr[v]], axis=0)
                if U is not None:
                    on_, uvn = _project_near(gmsh, int(t), U[pos[v]:pos[v] + 1], target[None, :])
                    cand, cand_uv = on_[0], uvn[0]
                else:
                    on_, _uv = gmsh.model.getClosestPoint(2, int(t), target.tolist())
                    cand, cand_uv = np.asarray(on_, dtype=float), None
                old = xyz[v].copy()
                xyz[v] = cand
                newJ = {k: jq(k) for k in ks}
                if min(newJ.values()) > before + 1e-9:
                    for k, j_ in newJ.items():
                        J[k] = j_
                    X[pos[v]] = cand
                    if U is not None and cand_uv is not None:
                        U[pos[v]] = cand_uv
                    moved += 1
                else:
                    xyz[v] = old
            rec["moved"] += moved
            if not moved or not any(J[k] < IN_MODEL_MIN_JAC for k in bad):
                break
        # a fold still there: swapped with a quad beside it
        edge_of: dict[tuple[int, int], list[int]] = defaultdict(list)
        for k, q in enumerate(quads):
            for i in range(4):
                a, b = q[i], q[(i + 1) % 4]
                edge_of[(min(a, b), max(a, b))].append(k)
        for k in [k for k in range(len(quads)) if J[k] < IN_MODEL_MIN_JAC]:
            q = quads[k]
            best_sw = None
            for i in range(4):
                a, b = q[i], q[(i + 1) % 4]
                pair = [m for m in edge_of[(min(a, b), max(a, b))] if m != k]
                if len(pair) != 1:
                    continue
                m = pair[0]
                pq = list(quads[m])
                j = pq.index(b)
                if pq[(j + 1) % 4] != a:
                    continue
                # the hexagon: b, c, d, a from this quad, then e, f from the other
                hexa = [q[(i + 1) % 4], q[(i + 2) % 4], q[(i + 3) % 4], q[i], pq[(j + 2) % 4], pq[(j + 3) % 4]]
                if len(set(hexa)) != 6:
                    continue
                for s0 in (1, 2):
                    q1 = (hexa[s0], hexa[s0 + 1], hexa[s0 + 2], hexa[(s0 + 3) % 6])
                    q2 = (hexa[(s0 + 3) % 6], hexa[(s0 + 4) % 6], hexa[(s0 + 5) % 6], hexa[s0])
                    worst = min(jq(k, q1), jq(m, q2))
                    if worst > min(J[k], J[m]) and worst >= IN_MODEL_MIN_JAC:
                        if best_sw is None or worst > best_sw[0]:
                            best_sw = (worst, m, q1, q2)
            if best_sw is not None:
                worst, m, q1, q2 = best_sw
                for kk in (k, m):
                    for i in range(4):
                        a, b = quads[kk][i], quads[kk][(i + 1) % 4]
                        lst = edge_of[(min(a, b), max(a, b))]
                        if kk in lst:
                            lst.remove(kk)
                quads[k], quads[m] = q1, q2
                for kk in (k, m):
                    for i in range(4):
                        a, b = quads[kk][i], quads[kk][(i + 1) % 4]
                        edge_of[(min(a, b), max(a, b))].append(kk)
                J[k], J[m] = jq(k), jq(m)
                rec["swapped"] += 1
        # a fold still there: split into two triangles where they lie
        new_tri: list[tuple[int, int, int]] = []
        gone: set[int] = set()
        if IN_MODEL_UNTANGLE_SPLIT:
            for k in [k for k in range(len(quads)) if J[k] < IN_MODEL_MIN_JAC]:
                q = quads[k]
                best_sp = None
                for d in (0, 1):
                    t1, t2 = (q[d], q[d + 1], q[(d + 2) % 4]), (q[(d + 2) % 4], q[(d + 3) % 4], q[d])
                    w_ = min(_tri_sines([xyz[v] for v in t1], N[k]) + _tri_sines([xyz[v] for v in t2], N[k]))
                    if w_ >= IN_MODEL_UNTANGLE_SPLIT and (best_sp is None or w_ > best_sp[0]):
                        best_sp = (w_, t1, t2)
                if best_sp is not None:
                    gone.add(k)
                    new_tri += [best_sp[1], best_sp[2]]
                    rec["split"] += 1
        rec["folded_after"] += int(sum(1 for k in range(len(quads)) if J[k] < IN_MODEL_MIN_JAC and k not in gone))
        enodes = list(enodes)
        etags = list(etags)
        types = list(types)
        keep_k = [k for k in range(len(quads)) if k not in gone]
        q_tags = np.asarray(etags[qi[0]]).ravel()
        enodes[qi[0]] = np.asarray([quads[k] for k in keep_k], dtype=enodes[qi[0]].dtype).reshape(-1)
        etags[qi[0]] = q_tags[keep_k] if len(q_tags) == len(quads) else q_tags
        if new_tri:
            tags_ = np.arange(next_tag[0], next_tag[0] + len(new_tri), dtype=q_tags.dtype)
            next_tag[0] += len(new_tri)
            ti = [i for i, ty in enumerate(types) if int(ty) == 2]
            T_ = np.asarray(new_tri, dtype=enodes[qi[0]].dtype).reshape(-1)
            if ti:
                enodes[ti[0]] = np.concatenate([np.asarray(enodes[ti[0]]).reshape(-1), T_])
                etags[ti[0]] = np.concatenate([np.asarray(etags[ti[0]]).reshape(-1), tags_])
            else:
                types.append(2)
                enodes.append(T_)
                etags.append(tags_)
            if res.get("count") is not None and res["count"].get(t) is not None:
                res["count"][t] = int(res["count"][t]) + len(gone)
        ents[(2, int(t))] = (nt, X.ravel().copy(), U.ravel().copy() if U is not None else npar,
                             np.asarray(types) if not isinstance(got[3], list) else types, etags, enodes)
    return rec


def _tri_sines(P: list, n: np.ndarray) -> list[float]:
    """SHMESH-159: a triangle's three corner sines, signed by the face's normal `n` (under 0: turned over)."""
    out = []
    for i in range(3):
        a, b, c = np.asarray(P[i]), np.asarray(P[(i + 1) % 3]), np.asarray(P[(i + 2) % 3])
        e1, e2 = b - a, c - a
        den = float(np.linalg.norm(e1) * np.linalg.norm(e2))
        out.append(float(np.cross(e1, e2) @ n) / den if den > 0 else -1.0)
    return out


def _in_model_settle(gmsh, res: dict, faces: list[int], until: float) -> int:
    """SHMESH-120: the forked mesh's inside nodes of `faces` put onto their CAD face and evened, in `res` in place;
    returns how many nodes were settled."""
    ents = res["ents"]
    xyz: dict[int, np.ndarray] = {}
    for (_d, _t), (nt, nx, _np, _ty, _et, _en) in ents.items():
        X = nx.reshape(-1, 3)
        for i, v in enumerate(nt.tolist()):
            xyz[v] = X[i]
    done = 0
    for t in faces:
        if time.monotonic() > until:
            break
        got = ents.get((2, int(t)))
        if got is None:
            continue
        nt, nx, npar, types, etags, enodes = got
        if not len(nt):
            continue
        quads = [tuple(q) for ty, cc in zip(types, enodes, strict=True) if ty == 3 for q in cc.reshape(-1, 4).tolist()]
        trias = [tuple(q) for ty, cc in zip(types, enodes, strict=True) if ty == 2 for q in cc.reshape(-1, 3).tolist()]
        inside = nt.tolist()
        ins_set = set(inside)
        bnd = sorted({v for e in quads + trias for v in e} - ins_set)
        order_ = bnd + inside
        loc = {v: i for i, v in enumerate(order_)}
        X = np.asarray([xyz[v] for v in order_], dtype=float).reshape(-1, 3)
        nb_ = len(bnd)
        lq = [tuple(loc[v] for v in q) for q in quads]
        own_uv = len(npar) == 2 * len(nt) and IN_MODEL_NEAR
        if own_uv:
            # SHMESH-129: from the mesher's own parameters (Newton steps), not projected from nothing
            on_, U = _project_near(gmsh, int(t), np.asarray(npar, dtype=float).reshape(-1, 2), X[nb_:])
            X[nb_:] = on_
        elif gmsh.model.getType(2, int(t)) != "Plane":
            on_, _uv = gmsh.model.getClosestPoint(2, int(t), X[nb_:].ravel().tolist())
            X[nb_:] = np.asarray(on_, dtype=float).reshape(-1, 3)
        if lq and IN_MODEL_SMOOTH:
            _smooth(gmsh, int(t), X, lq, nb_, IN_MODEL_SMOOTH, hold={loc[v] for tr in trias for v in tr}, until=until,
                    uv=U if own_uv else None)
        if own_uv:
            uv = U.ravel().tolist()
        else:
            _on, uv = gmsh.model.getClosestPoint(2, int(t), X[nb_:].ravel().tolist())
        Y = X[nb_:]
        ents[(2, int(t))] = (nt, Y.ravel().copy(), np.asarray(uv, dtype=float) if len(npar) else npar, types, etags,
                             enodes)
        for i, v in enumerate(inside):
            xyz[v] = Y[i]
        done += len(inside)
    return done


def _past_by_face(res: dict, faces: list[int]) -> dict[int, tuple[int, int]]:
    """{face: (its quads past Nastran's own limits, its quads)} of a forked mesh."""
    from meshpipeline.engines import shell_quality as SQ

    ents = res["ents"]
    xyz: dict[int, np.ndarray] = {}
    for (_d, _t), (nt, nx, _np, _ty, _et, _en) in ents.items():
        X = nx.reshape(-1, 3)
        for i, v in enumerate(nt.tolist()):
            xyz[v] = X[i]
    out: dict[int, tuple[int, int]] = {}
    for t in faces:
        got = ents.get((2, int(t)))
        if got is None:
            continue
        _nt, _nx, _np, types, _et, en = got
        quads = [q for ty, cc in zip(types, en, strict=True) if ty == 3 for q in cc.reshape(-1, 4).tolist()]
        if not quads:
            continue
        P = np.asarray([[xyz[v] for v in q] for q in quads], dtype=float).reshape(-1, 3)
        past = SQ._quad_past(SQ.quad_measures(P, np.arange(len(P)).reshape(-1, 4)), SQ.IN_FORCE)
        out[int(t)] = (int(past.sum()), len(quads))
    return out


def small_faces(gmsh, faces: list[int], size: dict[int, float]) -> set[int]:
    """SHMESH-123: the faces small against their element size (size: face -> h, model units)."""
    out: set[int] = set()
    for t in faces:
        h = float(size.get(t) or 0.0)
        if h <= 0:
            continue
        a = float(gmsh.model.occ.getMass(2, int(t)))
        per = sum(float(gmsh.model.occ.getMass(1, abs(int(c))))
                  for _d, c in gmsh.model.getBoundary([(2, int(t))], oriented=False))
        if a < IN_MODEL_SMALL_AREA * h * h or (per > 0 and 2.0 * a / per < IN_MODEL_SMALL_WIDTH * h):
            out.add(int(t))
    return out


def _offending(gmsh, res: dict, faces: list[int]) -> dict[int, str]:
    """SHMESH-127: the faces of a forked mesh that need a local repair - no elements, a folded or flat quad, or at
    least IN_MODEL_PAST_MIN quads and IN_MODEL_PAST_SHARE of its quads past Nastran's own limits: {face: why}."""
    out: dict[int, str] = {}
    for t in faces:
        if not res["count"].get(t):
            out[int(t)] = "empty"
    for t in _lost_curves(gmsh, res, [t for t in faces if int(t) not in out]):
        out[int(t)] = "lost a curve"
    live = [t for t in faces if int(t) not in out]
    m = _in_model_measure(gmsh, res, live, set())
    for t in m["folded"]:
        out[int(t)] = "folded"
    for t, (k, n) in _past_by_face(res, [t for t in live if int(t) not in out]).items():
        if k >= IN_MODEL_PAST_MIN and k >= IN_MODEL_PAST_SHARE * n:
            out[int(t)] = "past"
    return out


def _curve_dir(gmsh, c: int, at_start: bool) -> np.ndarray:
    """The unit direction a curve leaves its start (at_start) or end point by, pointing into the curve."""
    lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
    u = float(lo[0]) if at_start else float(hi[0])
    d = np.asarray(gmsh.model.getDerivative(1, int(c), [u]), dtype=float)[:3]
    d = d if at_start else -d
    n = float(np.linalg.norm(d))
    return d / n if n > 0 else d


def vt_chains(gmsh, faces: list[int], size: dict[int, float], keep: set[int]) -> list[list[tuple[int, int]]]:
    """SHMESH-130: the chains of curves the mesh may run along as one - [(curve, +1 along / -1 against), ...] in order,
    each of two curves or more - joined at points that are not real corners (module notes). size: face -> element
    size (model units); keep: curves left alone (held, washers' circles, hole rims)."""
    fset = {int(t) for t in faces}
    ok_c: dict[int, tuple[int, ...]] = {}
    for _d, c in gmsh.model.getEntities(1):
        c = int(c)
        if c in keep:
            continue
        up = tuple(sorted(int(x) for x in gmsh.model.getAdjacencies(1, c)[0]))
        if up and set(up) <= fset:
            ok_c[c] = up
    ends: dict[int, tuple[int, int]] = {}
    for c in ok_c:
        _u, down = gmsh.model.getAdjacencies(1, c)
        if len(down) == 2 and int(down[0]) != int(down[1]):
            ends[c] = (int(down[0]), int(down[1]))
    length = {c: float(gmsh.model.occ.getMass(1, c)) for c in ends}
    free_pts: set[int] = set()
    for _d, p_ in gmsh.model.getEntities(0):
        p_ = int(p_)
        up, _dn = gmsh.model.getAdjacencies(0, p_)
        cs = [int(x) for x in up]
        if len(cs) != 2 or cs[0] == cs[1] or not all(c in ends for c in cs):
            continue
        a, b = cs
        if ok_c[a] != ok_c[b]:
            continue
        h = min(float(size.get(t, 0.0) or 0.0) for t in ok_c[a]) if ok_c[a] else 0.0
        if h <= 0 or min(length[a], length[b]) >= IN_MODEL_VT_SHORT * h:
            continue
        try:
            da = _curve_dir(gmsh, a, ends[a][0] == p_)
            db = _curve_dir(gmsh, b, ends[b][0] == p_)
        except Exception:  # noqa: BLE001,S112 - no derivative: taken as a corner
            continue
        # (the two leave the point in opposite directions when the line runs straight on)
        if float(np.degrees(np.arccos(np.clip(-float(np.dot(da, db)), -1.0, 1.0)))) < IN_MODEL_VT_TURN:
            free_pts.add(p_)
    # chains: walk from each curve through free points
    seen: set[int] = set()
    chains: list[list[tuple[int, int]]] = []
    for c0 in sorted(ends):
        if c0 in seen or not any(p_ in free_pts for p_ in ends[c0]):
            continue
        # back up to a chain end
        c, start = c0, ends[c0][0]
        guard = 0
        while start in free_pts and guard < 10000:
            guard += 1
            other = [int(x) for x in gmsh.model.getAdjacencies(0, start)[0] if int(x) != c]
            if not other or other[0] == c0:
                break
            c = other[0]
            start = ends[c][1] if ends[c][0] == start else ends[c][0]
        chain: list[tuple[int, int]] = []
        p_ = start
        while c not in seen:
            seen.add(c)
            sgn = 1 if ends[c][0] == p_ else -1
            chain.append((c, sgn))
            p_ = ends[c][1] if sgn == 1 else ends[c][0]
            if p_ not in free_pts:
                break
            other = [int(x) for x in gmsh.model.getAdjacencies(0, p_)[0] if int(x) != c]
            if not other:
                break
            c = other[0]
        if len(chain) >= 2:
            chains.append(chain)
    return chains


def _vt_slide(gmsh, chains: list[list[tuple[int, int]]], samples: int = 40, caps: list[float] | None = None) -> int:
    """SHMESH-130, in the forked process after the faces are meshed: every node along each chain (its inner points'
    own nodes too) slid along the chain to even spacing; returns how many nodes moved."""
    moved = 0
    for i_ch, chain in enumerate(chains):
        cap = float(caps[i_ch]) if caps is not None and i_ch < len(caps) else None
        P_l: list[np.ndarray] = []
        for c, sgn in chain:
            lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
            u = np.linspace(float(lo[0]), float(hi[0]), samples)
            if sgn < 0:
                u = u[::-1]
            P_l.append(np.asarray(gmsh.model.getValue(1, int(c), u.tolist()), dtype=float).reshape(-1, 3))
        P = np.vstack(P_l)
        sP = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))]
        if sP[-1] <= 0:
            continue
        # the chain's nodes in order: each curve's inside nodes by its parameter, the points between
        order: list[tuple[int, int, int]] = []          # (node, dim, entity)
        p_first = None
        for k, (c, sgn) in enumerate(chain):
            _u, down = gmsh.model.getAdjacencies(1, int(c))
            a_, b_ = (int(down[0]), int(down[1])) if sgn > 0 else (int(down[1]), int(down[0]))
            if k == 0:
                p_first = a_
            nt, _nx, npar = gmsh.model.mesh.getNodes(1, int(c), includeBoundary=False, returnParametricCoord=True)
            idx = np.argsort(np.asarray(npar, dtype=float))
            if sgn < 0:
                idx = idx[::-1]
            order += [(int(nt[i]), 1, int(c)) for i in idx]
            if k < len(chain) - 1:
                pn, _px, _pp = gmsh.model.mesh.getNodes(0, b_)
                if len(pn) != 1:
                    order = []
                    break
                order.append((int(pn[0]), 0, b_))
        if not order or p_first is None:
            continue
        n_seg = len(order) + 1
        target = np.arange(1, n_seg) * (sP[-1] / n_seg)
        if cap is not None:
            # (where each node is now, as a place along the chain: moved toward its even place, at most `cap`)
            now = np.asarray([gmsh.model.mesh.getNode(v)[0] for v, _d, _e in order], dtype=float).reshape(-1, 3)
            s_now = np.empty(len(now))
            for j, x in enumerate(now):
                d2 = np.linalg.norm(P - x, axis=1)
                s_now[j] = sP[int(np.argmin(d2))]
            # (one share for the whole chain: every node the same part of its way, so the order holds and no gap
            # comes out under the smaller of before and even)
            far = float(np.abs(target - s_now).max()) if len(target) else 0.0
            target = s_now + (min(1.0, cap / far) if far > 0 else 1.0) * (target - s_now)
        X = np.column_stack([np.interp(target, sP, P[:, i]) for i in range(3)])
        for (v, dim, ent), x in zip(order, X, strict=True):
            if dim == 1:
                _on, par = gmsh.model.getClosestPoint(1, ent, x.tolist())
                gmsh.model.mesh.setNode(v, x.tolist(), [float(par[0])])
            else:
                gmsh.model.mesh.setNode(v, x.tolist(), [])
            moved += 1
    return moved


def _seamed(gmsh, t: int) -> bool:
    """A face closed on itself (a curve twice in its boundary: a cylinder's seam) - gmsh's after-pass will not mesh
    it alone ("Impossible to mesh periodic surface")."""
    cs = [abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, int(t))], combined=False, oriented=True)]
    return len(cs) != len(set(cs))


#: SHMESH-148: the local repair gives up after this many refusals in a round (each a whole quad mesh again; None: up to
#: IN_MODEL_CRASH_MAX). Why: on a pan gmsh refused six faces in turn ("Impossible to mesh periodic surface"), 36 s
#: and no repair made
IN_MODEL_REPAIR_REFUSALS: int | None = 2


def _holes_in(gmsh, t: int) -> int:
    """How many holes a face has (its curve loops past the first)."""
    try:
        return max(0, len(gmsh.model.occ.getCurveLoops(int(t))[0]) - 1)
    except Exception:  # noqa: BLE001 - a face gmsh cannot loop: none counted
        return 0


def _aside_faces(gmsh, faces: list[int], rings: set[int], size: dict[int, float]) -> set[int]:
    """SHMESH-131: the faces bordering a ring that are narrow for their size (module notes); SHMESH-135: and the faces
    with IN_MODEL_ASIDE_LOOPS holes or more, narrow the same way, ring or none."""
    ring_c = {abs(int(c)) for t in rings for _d, c in gmsh.model.getBoundary([(2, int(t))], oriented=False)}
    out: set[int] = set()
    for t in faces:
        h = float(size.get(int(t), 0.0) or 0.0)
        if h <= 0:
            continue
        cs = [abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, int(t))], oriented=False)]
        if not ring_c.intersection(cs) and not (IN_MODEL_ASIDE_LOOPS and _holes_in(gmsh, t) >= IN_MODEL_ASIDE_LOOPS):
            continue
        per = sum(float(gmsh.model.occ.getMass(1, c)) for c in cs)
        a = float(gmsh.model.occ.getMass(2, int(t)))
        if per > 0 and 2.0 * a / per < IN_MODEL_ASIDE_W * h:
            out.add(int(t))
    return out


def _ring_sides(gmsh, t: int) -> tuple[list[int], list[int]] | None:
    """SHMESH-136: a face whose boundary is just two closed loops (a ring; a loop may be several curves - a seam's
    point splits a circle): (the curves of one loop, of the other), else None."""
    cs = sorted({abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, int(t))], oriented=False)})
    ends = {c: [int(x) for x in gmsh.model.getAdjacencies(1, c)[1]] for c in cs}
    root = {c: c for c in cs}

    def find(c: int) -> int:
        while root[c] != c:
            c = root[c]
        return c

    at: dict[int, list[int]] = {}
    for c in cs:
        for p_ in set(ends[c]):
            at.setdefault(p_, []).append(c)
    for cc in at.values():
        for c in cc[1:]:
            root[find(c)] = find(cc[0])
    loops: dict[int, list[int]] = {}
    for c in cs:
        loops.setdefault(find(c), []).append(c)
    if len(loops) != 2:
        return None
    for cc in loops.values():
        deg: dict[int, int] = {}
        for c in cc:
            e = ends[c]
            if len(e) == 1 or (len(e) == 2 and e[0] == e[1]):
                deg[e[0]] = deg.get(e[0], 0) + 2
            else:
                for p_ in e:
                    deg[p_] = deg.get(p_, 0) + 1
        if any(v != 2 for v in deg.values()):
            return None
    a, b = sorted(loops.values())
    return a, b


def _loop_nodes(gmsh, curves: list[int]) -> tuple[list[int], np.ndarray]:
    """A closed loop's mesh nodes in order round it (from its curves' line elements): (tags, xyz)."""
    nbr: dict[int, list[int]] = {}
    for c in curves:
        _ty, _et, en = gmsh.model.mesh.getElements(1, int(c))
        for x in en:
            ab = np.asarray(x, dtype=np.int64).reshape(-1, 2)
            for u, v in ab.tolist():
                nbr.setdefault(int(u), []).append(int(v))
                nbr.setdefault(int(v), []).append(int(u))
    if not nbr or any(len(v) != 2 for v in nbr.values()):
        raise ValueError("not one loop")
    start = min(nbr)
    order, prev, cur = [start], None, start
    while True:
        nx_ = nbr[cur][0] if nbr[cur][0] != prev else nbr[cur][1]
        if nx_ == start:
            break
        order.append(nx_)
        prev, cur = cur, nx_
        if len(order) > len(nbr):
            raise ValueError("not one loop")
    if len(order) != len(nbr):
        raise ValueError("more than one loop")
    X = np.asarray([gmsh.model.mesh.getNode(v)[0] for v in order], dtype=float).reshape(-1, 3)
    return order, X


def _opposite(gmsh, f: int) -> dict[int, int] | None:
    """A four-curve face's curves each to the one across from it (None: not four curves, or not one loop of them)."""
    cs = sorted({abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, int(f))], oriented=False)})
    if len(cs) != 4:
        return None
    ends = {c: [int(x) for x in gmsh.model.getAdjacencies(1, c)[1]] for c in cs}
    if any(len(set(e)) != 2 for e in ends.values()):
        return None
    loop = [cs[0]]
    at = ends[cs[0]][1]
    while len(loop) < 4:
        nxt = [c for c in cs if c not in loop and at in ends[c]]
        if len(nxt) != 1:
            return None
        loop.append(nxt[0])
        at = [x for x in ends[nxt[0]] if x != at][0]
    if at != ends[cs[0]][0]:
        return None
    return {loop[i]: loop[(i + 2) % 4] for i in range(4)}


def _pin_runs(gmsh, pin_h: dict[int, int], fixed: set[int]) -> dict[int, int]:
    """SHMESH-162: the quad mesher sets one count along each run of four-curve faces (a curve, the one across its
    face, the one across the next...): the mean of what each was given, rounded up to an even number of nodes - a
    ring's curve held at 2 beside a face whose far side it sized at 4 came out 3, then 6 after its halving. Every
    curve along a pinned curve's run is given the pinned count too (a count held there by another step gives way:
    the run comes out at one count whatever is held along it), so the run's mean is the pin; a run that meets
    another pin at another count, or a curve of a joined chain (`fixed`), is left as it is. Returns the curves given
    a count (half counts, as set)."""
    faces_of: dict[int, list[int]] = {}
    opp: dict[int, dict[int, int]] = {}
    for _d, f in gmsh.model.getEntities(2):
        o = _opposite(gmsh, int(f))
        if o is None:
            continue
        opp[int(f)] = o
        for c in o:
            faces_of.setdefault(c, []).append(int(f))
    given: dict[int, int] = {}
    for c0, h in sorted(pin_h.items()):
        run, todo = {c0}, [c0]
        while todo:
            c = todo.pop()
            for f in faces_of.get(c, []):
                d = opp[f][c]
                if d not in run:
                    run.add(d)
                    todo.append(d)
        others = run - {c0}
        if any(c in fixed or pin_h.get(c, h) != h or given.get(c, h) != h for c in others):
            continue
        for c in sorted(others):
            gmsh.model.mesh.setTransfiniteCurve(int(c), int(h) + 1)
            given[c] = int(h)
    return given


def _fit_side(gmsh, sides: list[list[int]], hidden: set[int]) -> bool:
    """SHMESH-162: a strip whose long sides the quad mesher left at different counts (it lays its own count along a
    run of four-curve faces, whatever was held there) - the curves of one side that touch only faces still to be
    meshed after it (the pieces of a face cut round a hole, kept out with it) meshed afresh so that side carries the
    other's count, spread by length. True when the sides now match."""
    a, _e1, b, _e2 = sides

    def segs(c: int) -> int:
        _ty, _et, en = gmsh.model.mesh.getElements(1, int(c))
        return int(sum(len(x) for x in en) // 2) if en else 0

    na, nb = sum(segs(c) for c in a), sum(segs(c) for c in b)
    if na == nb:
        return True

    def free(c: int) -> bool:
        for f in gmsh.model.getAdjacencies(1, int(c))[0]:
            if int(f) not in hidden:
                return False
            _ty, _et, en = gmsh.model.mesh.getElements(2, int(f))
            if en and sum(len(x) for x in en):
                return False
        return True

    for side, want in ((a, nb), (b, na)):
        loose = [int(c) for c in side if free(int(c))]
        if not loose:
            continue
        left = want - sum(segs(c) for c in side if int(c) not in loose)
        if left < len(loose):
            continue
        L = np.asarray([max(float(gmsh.model.occ.getMass(1, c)), 1e-300) for c in loose])
        share = left * L / L.sum()
        k = np.maximum(1, np.floor(share).astype(int))
        while int(k.sum()) < left:
            k[int(np.argmax(share - k))] += 1
        while int(k.sum()) > left:
            j = [i for i in np.argsort(share - k) if k[i] > 1]
            if not j:
                break
            k[int(j[0])] -= 1
        if int(k.sum()) != left:
            continue
        from meshpipeline.engines.gmsh import shell_features as SF_f
        for c, n in zip(loose, k.tolist(), strict=True):
            SF_f.mesh_curve(gmsh, int(c), int(n))
        return True
    return False


def _match_ring(gmsh, t: int, why: dict | None = None) -> bool:
    """SHMESH-162: a ring whose two loops the quad mesher left at different counts (it lays its own counts along a
    run of four-sided faces, whatever was held there) - its loop that touches no other face (a hole's rim) meshed
    afresh, a node where each node of the other loop falls round the hole's centre, so its row of quads runs
    straight out from the hole. True when the loops now match."""
    why = {} if why is None else why
    sides = _ring_sides(gmsh, t)
    if sides is None:
        return False
    try:
        a, A = _loop_nodes(gmsh, sides[0])
        b, B = _loop_nodes(gmsh, sides[1])
    except Exception:  # noqa: BLE001
        return False
    def free(cs: list[int]) -> bool:
        return all({int(s) for s in gmsh.model.getAdjacencies(1, int(c))[0]} == {int(t)} for c in cs)

    if free(sides[0]) and not free(sides[1]):
        hole, O = sides[0], B
    elif free(sides[1]) and not free(sides[0]):
        hole, O = sides[1], A
    else:
        return False
    try:
        from meshpipeline.engines.gmsh import shell_features as SF_m
        samp = {}
        for c in hole:
            lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
            u = np.linspace(float(lo[0]), float(hi[0]), 721)
            samp[int(c)] = (u, np.asarray(gmsh.model.getValue(1, int(c), u.tolist()), dtype=float).reshape(-1, 3))
        P = np.vstack([x for _u, x in samp.values()])
        cen = P.mean(axis=0)
        _w, _v, vt = np.linalg.svd(P - cen)
        e1, e2 = vt[0], vt[1]

        def ang(X: np.ndarray) -> np.ndarray:
            D = np.atleast_2d(X) - cen
            return np.arctan2(D @ e2, D @ e1)

        phi = ang(O)
        taken: set[int] = set()
        verts = {}
        for c in hole:
            for p_ in gmsh.model.getAdjacencies(1, int(c))[1]:
                verts[int(p_)] = np.asarray(gmsh.model.getValue(0, int(p_), []), dtype=float)
        for _p, x in verts.items():
            d = np.abs(np.angle(np.exp(1j * (phi - ang(x)[0]))))
            for i in np.argsort(d):
                if int(i) not in taken:
                    taken.add(int(i))
                    break
        plan_: dict[int, list[float]] = {}
        for c, (u, X) in samp.items():
            th = np.unwrap(ang(X))
            lo_, hi_ = float(th.min()), float(th.max())
            us = []
            for i, f in enumerate(phi):
                if i in taken:
                    continue
                for k in (-2, -1, 0, 1, 2):
                    g = float(f) + 2.0 * np.pi * k
                    if lo_ < g < hi_:
                        order = np.argsort(th)
                        us.append(float(np.interp(g, th[order], u[order])))
                        break
            plan_[c] = us
        if sum(len(x) for x in plan_.values()) + len(verts) != len(O):
            why[int(t)] = "ring: its outer nodes did not fall one to each place round the hole"
            return False
        for c, us in plan_.items():
            SF_m.mesh_curve_at(gmsh, int(c), us)
    except Exception as exc:  # noqa: BLE001 - the ring is meshed by Frontal quads after
        why[int(t)] = f"ring: {type(exc).__name__}"[:80]
        return False
    return True


#: SHMESH-179: a hole's box in a strip (its outer loop four straight sides, `corners` its four corner points) meshed as
#: one row of quads with a kite at each corner - the corner node and its two neighbours on the box joined to one node of
#: the hole, so no corner is split in two 45-degree halves (Nastran's taper cut those quads into triangles); the hole
#: takes 8 fewer nodes than the box, each set where the box node it faces lies round the hole's centre
_BOX_CORNERS: dict[int, list[int]] = {}


def _kite_ring(gmsh, t: int, corners: list[int], why: dict | None = None) -> bool:
    """SHMESH-179: the box ring `t` meshed with kite corners (above); its hole loop meshed afresh. True when made."""
    why = {} if why is None else why
    sides = _ring_sides(gmsh, t)
    if sides is None:
        return False

    def free(cs: list[int]) -> bool:
        return all({int(s_) for s_ in gmsh.model.getAdjacencies(1, int(c))[0]} == {int(t)} for c in cs)

    if free(sides[0]) and not free(sides[1]):
        hole, outer = sides[0], sides[1]
    elif free(sides[1]) and not free(sides[0]):
        hole, outer = sides[1], sides[0]
    else:
        return False
    try:
        from meshpipeline.engines.gmsh import shell_features as SF_k
        o, O = _loop_nodes(gmsh, outer)
        c_nodes = [int(gmsh.model.mesh.getNodes(0, int(p_))[0][0]) for p_ in corners]
        ci = sorted(o.index(v) for v in c_nodes)
        n_o = len(o)
        gaps = [(ci[(k + 1) % 4] - ci[k]) % n_o for k in range(4)]
        if len(ci) != 4 or min(gaps) < 3:
            why[int(t)] = f"box ring: corners {gaps}"
            return False
        samp = {}
        for c in hole:
            lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
            u = np.linspace(float(lo[0]), float(hi[0]), 721)
            samp[int(c)] = (u, np.asarray(gmsh.model.getValue(1, int(c), u.tolist()), dtype=float).reshape(-1, 3))
        P = np.vstack([x for _u, x in samp.values()])
        cen = P.mean(axis=0)
        _w, _v, vt = np.linalg.svd(P - cen)
        e1, e2 = vt[0], vt[1]

        def ang(X: np.ndarray) -> np.ndarray:
            D = np.atleast_2d(X) - cen
            return np.arctan2(D @ e2, D @ e1)

        # (the outer nodes a hole node faces: each corner, and each side's nodes but the two next to its corners)
        partner_of: dict[int, int] = {}       # outer index -> index into `faces`
        faces: list[int] = []
        for k in range(4):
            c0, m = ci[k], gaps[k]
            faces.append(c0)
            partner_of[c0] = len(faces) - 1
            partner_of[(c0 + 1) % n_o] = len(faces) - 1
            for j in range(2, m - 1):
                faces.append((c0 + j) % n_o)
                partner_of[(c0 + j) % n_o] = len(faces) - 1
            partner_of[(c0 + m - 1) % n_o] = (len(faces)) % (sum(g - 2 for g in gaps))
        phi = ang(O[faces])
        verts = {}
        for c in hole:
            for p_ in gmsh.model.getAdjacencies(1, int(c))[1]:
                verts[int(p_)] = np.asarray(gmsh.model.getValue(0, int(p_), []), dtype=float)
        taken: set[int] = set()
        for _p, x in verts.items():
            d = np.abs(np.angle(np.exp(1j * (phi - ang(x)[0]))))
            for i in np.argsort(d):
                if int(i) not in taken:
                    taken.add(int(i))
                    break
        for c, (u, X) in samp.items():
            th = np.unwrap(ang(X))
            lo_, hi_ = float(th.min()), float(th.max())
            order = np.argsort(th)
            us = []
            for i, f in enumerate(phi):
                if i in taken:
                    continue
                for kk in (-2, -1, 0, 1, 2):
                    g = float(f) + 2.0 * np.pi * kk
                    if lo_ < g < hi_:
                        us.append(float(np.interp(g, th[order], u[order])))
                        break
            SF_k.mesh_curve_at(gmsh, int(c), us)
        h, H = _loop_nodes(gmsh, hole)
        if len(h) != len(faces):
            why[int(t)] = f"box ring: hole {len(h)} for {len(faces)}"
            return False
        # (each face index to its hole node: the nearest round the centre)
        ah = ang(H)
        hn = [h[int(np.argmin(np.abs(np.angle(np.exp(1j * (ah - f))))))] for f in phi]
        if len(set(hn)) != len(hn):
            why[int(t)] = "box ring: two box nodes face one hole node"
            return False
        quads = []
        for k in range(n_o):
            a_, b_ = k, (k + 1) % n_o
            pa, pb = partner_of[a_], partner_of[b_]
            if pa != pb:
                quads.append([o[a_], o[b_], hn[pb], hn[pa]])
        for c0 in ci:
            quads.append([o[(c0 - 1) % n_o], o[c0], o[(c0 + 1) % n_o], hn[partner_of[c0]]])
        mid = 0.5 * (O[0] + H[0])
        uv = gmsh.model.getParametrization(2, int(t), mid.tolist())
        nrm = np.asarray(gmsh.model.getNormal(int(t), uv), dtype=float)[:3]
        q0 = quads[0]
        X4 = np.asarray([gmsh.model.mesh.getNode(v)[0] for v in q0], dtype=float).reshape(-1, 3)
        flip = float(np.dot(np.cross(X4[1] - X4[0], X4[3] - X4[0]), nrm)) < 0
        gmsh.model.mesh.addElementsByType(int(t), 3, [], [v for q in quads for v in (q[::-1] if flip else q)])
    except Exception as exc:  # noqa: BLE001 - the ring as before
        why[int(t)] = f"box ring: {type(exc).__name__}: {str(exc)[:60]}"
        return False
    return True


def _zip_ring(gmsh, t: int, why: dict | None = None) -> bool:
    """SHMESH-136: a narrow ring meshed as one row of quads - node i of one loop joined to node i of the other, the
    pairing turned and started where the two lie closest; only when both loops carry the same count."""
    why = {} if why is None else why
    sides = _ring_sides(gmsh, t)
    if sides is None:
        why[int(t)] = "not a ring"
        return False
    try:
        a, A = _loop_nodes(gmsh, sides[0])
        b, B = _loop_nodes(gmsh, sides[1])
    except Exception as exc:  # noqa: BLE001 - a loop not meshed yet: the face is meshed by Frontal-Delaunay
        why[int(t)] = f"loop: {exc}"[:80]
        return False
    n = len(a)
    if n < 3 or len(b) != n:
        def per(cs: list[int]) -> str:
            out_ = []
            for c in cs:
                _ty, _et, en = gmsh.model.mesh.getElements(1, int(c))
                out_.append(f"{int(c)}:{int(sum(len(x) for x in en) // 2) if en else 0}")
            return " ".join(out_)
        why[int(t)] = f"counts {n} and {len(b)} ({per(sides[0])} | {per(sides[1])})"
        return False
    best: tuple[float, int, int] | None = None
    for d in (1, -1):
        for o in range(n):
            idx = [(o + d * i) % n for i in range(n)]
            cost = float(np.linalg.norm(A - B[idx], axis=1).sum())
            if best is None or cost < best[0]:
                best = (cost, d, o)
    assert best is not None
    _c, d, o = best
    bb = [b[(o + d * i) % n] for i in range(n)]
    BB = B[[(o + d * i) % n for i in range(n)]]
    # (turned to the face's own normal)
    mid = 0.5 * (A[0] + BB[0])
    uv = gmsh.model.getParametrization(2, int(t), mid.tolist())
    nrm = np.asarray(gmsh.model.getNormal(int(t), uv), dtype=float)[:3]
    flip = float(np.dot(np.cross(A[1 % n] - A[0], BB[0] - A[0]), nrm)) < 0
    conn: list[int] = []
    for i in range(n):
        j = (i + 1) % n
        q = [a[i], a[j], bb[j], bb[i]]
        conn += q[::-1] if flip else q
    gmsh.model.mesh.addElementsByType(int(t), 3, [], conn)
    return True


def _narrow(gmsh, t: int, h: float) -> bool:
    """SHMESH-136: a face narrower than its element size (twice its area over its boundary's length)."""
    if h <= 0:
        return False
    per = sum(float(gmsh.model.occ.getMass(1, abs(int(c)))) for _d, c in
              gmsh.model.getBoundary([(2, int(t))], oriented=False))
    return per > 0 and 2.0 * float(gmsh.model.occ.getMass(2, int(t))) / per < h


def _long_share(res: dict, faces: list[int], limit: float) -> float:
    """SHMESH-137: the share of the faces' elements with an edge longer than `limit` (model units)."""
    xyz: dict[int, np.ndarray] = {}
    for (_dim, _t), (nt, nx, _np, _ty, _et, _en) in res["ents"].items():
        X = np.asarray(nx, dtype=float).reshape(-1, 3)
        for i, v in enumerate(nt.tolist()):
            xyz[v] = X[i]
    n, past = 0, 0
    for t in faces:
        got = res["ents"].get((2, int(t)))
        if got is None:
            continue
        for ty, cc in zip(got[3], got[5], strict=True):
            k = 4 if ty == 3 else 3 if ty == 2 else 0
            if not k or not len(cc):
                continue
            P = np.asarray([[xyz[v] for v in e] for e in cc.reshape(-1, k).tolist()], dtype=float)
            L = np.linalg.norm(P[:, [*range(1, k), 0]] - P, axis=2).max(axis=1)
            n += len(L)
            past += int((L > limit).sum())
    return past / n if n else 0.0


def _size_ratio(res: dict, faces: list[int], face_size: dict[int, float]) -> float:
    """SHMESH-139: the median, over the faces' elements, of an element's mean edge over its face's size (0: none)."""
    xyz: dict[int, np.ndarray] = {}
    for (_dim, _t), (nt, nx, _np, _ty, _et, _en) in res["ents"].items():
        X = np.asarray(nx, dtype=float).reshape(-1, 3)
        for i, v in enumerate(nt.tolist()):
            xyz[v] = X[i]
    vals: list[np.ndarray] = []
    for t in faces:
        got = res["ents"].get((2, int(t)))
        h = float(face_size.get(int(t), 0.0) or 0.0)
        if got is None or h <= 0:
            continue
        for ty, cc in zip(got[3], got[5], strict=True):
            k = 4 if ty == 3 else 3 if ty == 2 else 0
            if not k or not len(cc):
                continue
            P = np.asarray([[xyz[v] for v in e] for e in cc.reshape(-1, k).tolist()], dtype=float)
            vals.append(np.linalg.norm(P[:, [*range(1, k), 0]] - P, axis=2).mean(axis=1) / h)
    return float(np.median(np.concatenate(vals))) if vals else 0.0


def _lost_curves(gmsh, res: dict, faces: list[int]) -> list[int]:
    """SHMESH-138: the faces of a forked mesh whose elements leave out a curve of their own boundary - the quad mesher
    laid a plain grid over a plate and its holes (two holes close together: no rim in the mesh at all)."""
    ents = res["ents"]
    out: list[int] = []
    for t in faces:
        got = ents.get((2, int(t)))
        if got is None:
            continue
        used = {int(v) for x in got[5] for v in np.asarray(x).ravel().tolist()}
        for _d, c in gmsh.model.getBoundary([(2, int(t))], oriented=False):
            on = ents.get((1, abs(int(c))))
            if on is None or not len(on[0]):
                continue
            if not {int(v) for v in np.asarray(on[0]).ravel().tolist()} & used:
                out.append(int(t))
                break
    return out


#: SHMESH-183: A FACE MESHED IN ELEMENTS MANY TIMES ITS SIZE IS MESHED AGAIN THERE. After the quad route, a face with an
#: element edge over IN_MODEL_LONG_X times its own size (a fan across it, a grid read out of order) is meshed again by
#: Frontal-Delaunay from its curves in the local repair (a mapped strip loses its rows there), never delivered: the
#: air spring's groove floor came out a fan of 96 mm elements at a 3 mm size. Counted as trouble with an empty face
IN_MODEL_LONG_X = 6.0


def _long_faces(res: dict, faces: list[int], face_size: dict[int, float] | None) -> list[int]:
    """SHMESH-183: the faces whose longest element edge is over IN_MODEL_LONG_X times their own size."""
    if not IN_MODEL_LONG_X or not face_size:
        return []
    xyz: dict[int, np.ndarray] = {}
    for (_dim, _t), (nt, nx, _np, _ty, _et, _en) in res["ents"].items():
        X = np.asarray(nx, dtype=float).reshape(-1, 3)
        for i, v in enumerate(nt.tolist()):
            xyz[v] = X[i]
    out: list[int] = []
    for t in faces:
        got = res["ents"].get((2, int(t)))
        h = float(face_size.get(int(t), 0.0) or 0.0)
        if got is None or h <= 0:
            continue
        worst = 0.0
        for ty, cc in zip(got[3], got[5], strict=True):
            k = 4 if ty == 3 else 3 if ty == 2 else 0
            if not k or not len(cc):
                continue
            P = np.asarray([[xyz[v] for v in e] for e in cc.reshape(-1, k).tolist()], dtype=float)
            worst = max(worst, float(np.linalg.norm(P[:, [*range(1, k), 0]] - P, axis=2).max()))
        if worst > IN_MODEL_LONG_X * h:
            out.append(int(t))
    return out


def _trouble(gmsh, res: dict, faces: list[int], face_size: dict[int, float] | None = None) -> int:
    """SHMESH-127: how much local trouble a forked mesh has (lower is better): empty faces first, then folded quads,
    then quads past Nastran's own limits; SHMESH-133: each triangle half a past quad (a past quad is cut into two
    downstream), so a face made triangles wins only against folds, not against a few past quads. SHMESH-183: a face
    with elements many times its size counts as an empty one."""
    empty = (sum(1 for t in faces if not res["count"].get(t)) + len(_lost_curves(gmsh, res, faces))
             + len(_long_faces(res, faces, face_size)))
    m = _in_model_measure(gmsh, res, [t for t in faces if res["count"].get(t)], set())
    folded = sum(int(v[0]) for v in m["folded"].values())
    past = sum(k for k, _n in _past_by_face(res, faces).values())
    return 1_000_000 * empty + 1000 * folded + past + int(m["trias"]) // 2


#: SHMESH-141: A BEND OR LIP STRIP IS MESHED AS ROWS. A four-sided face with two long sides running side by side and
#: narrow between them (a bend, a fillet, a lip or flange strip) is kept out of the quad mesher and meshed after it as
#: a structured grid: across it the rows its first mesh had (the curvature's count), along it the size asked - not the
#: across size again. Along a side that itself turns (the fillet round a dish) the rows turn no faster than they do
#: across (each element turns the same angle both ways), and no element is longer than IN_MODEL_STRIP_ASPECT x its
#: width across. Strips sharing a long side agree on one count. Why: the quad mesher makes near-square quads, so a
#: bend's curvature size set the size along it too - on a customer part 38 faces (bends, fillets, the lip) held a third
#: of the edges at a median 0.3-0.6x the size asked, the part's median 0.70x
IN_MODEL_STRIPS = True
#: SHMESH-143 (see whole_model): the element count aimed at from the size asked, not the first mesh's - off:
#: on a customer part the quad mesher could not come down to it (6788 elements for 4251 aimed) and its quads
#: fell from 93% to 90%, irregular nodes 16% -> 22%; on a bracket the median came to 0.94x but 8% of its
#: nodes irregular
IN_MODEL_COUNT_FROM_SIZE = False
#: (narrow: twice its area over its boundary's length, and each short side, at most this x its element size)
IN_MODEL_STRIP_WIDE = 2.0
#: (long: each long side at least this x its element size)
IN_MODEL_STRIP_LONG = 2.0
#: (side by side: the two long sides' lengths within this ratio)
IN_MODEL_STRIP_EVEN = 1.5
IN_MODEL_STRIP_ASPECT = 4.0
#: (along a side that turns, no coarser than its rows across turn, nor finer than this many elements a full turn)
IN_MODEL_STRIP_PER_TURN = 16
#: (a corner: where the boundary turns by more than this many degrees; a face of more curves than
#: IN_MODEL_STRIP_CURVES is not read for a strip)
IN_MODEL_STRIP_CORNER = 35.0
IN_MODEL_STRIP_CURVES = 24
#: (how many strips the record lists)
STRIP_DETAIL = 12
#: (a strip grid that would fold is smoothed up to this many times, five passes each, before it is given up)
STRIP_SMOOTH_ROUNDS = 6
#: (a strip whose long sides came out at different counts - the quad mesher may lay a held curve at another count -
#: is laid row by row, a triangle where one row has a node more; off: it goes to the faces meshed after)
STRIP_UNEVEN_ROWS = True
#: SHMESH-175: a flat strip's grid lines across run straight between its long sides; a bent end (a fanned ligament's
#: arc) bends only the rows within this many strip widths of it (a plain blend carried it, fading, all down the strip:
#: every line across a chevron). Curved strips (fillets) keep the plain blend
STRIP_END_FADE = True
STRIP_END_FADE_W = 1.5


def _end_tangent(gmsh, seg: tuple, at_end: bool) -> np.ndarray:
    """The unit tangent of an oriented boundary piece (curve, from, to, forward) at its end (at_end) or its start, in
    the direction it is walked."""
    c, _a, _b, fwd = seg
    lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
    u = (hi[0] if at_end else lo[0]) if fwd else (lo[0] if at_end else hi[0])
    d = np.asarray(gmsh.model.getDerivative(1, int(c), [u]), dtype=float)[:3]
    d = d if fwd else -d
    return d / max(float(np.linalg.norm(d)), 1e-300)


def _strip_sides(gmsh, t: int):
    """A face's boundary as four sides, or None: one loop, its curves grouped into four runs at its four corners -
    where the boundary turns by more than IN_MODEL_STRIP_CORNER degrees; a smooth join (a side cut by short CAD
    curves) stays inside a side. Returns (sides: four lists of (curve, from point, to point) in loop order, the four
    corner points)."""
    bnd = gmsh.model.getBoundary([(2, int(t))], combined=False, oriented=True, recursive=False)
    cs = [int(c) for d, c in bnd if d == 1]
    if len(cs) < 4 or len({abs(c) for c in cs}) != len(cs) or len(cs) > IN_MODEL_STRIP_CURVES:
        return None
    seg = []
    for c in cs:
        pts = [int(p) for d, p in gmsh.model.getBoundary([(1, abs(c))], combined=False, oriented=True) if d == 0]
        if len(pts) != 2 or pts[0] == pts[1]:
            return None
        a, b = (pts[0], pts[1]) if c > 0 else (pts[1], pts[0])
        seg.append((abs(c), a, b, c > 0))
    n = len(seg)
    for i in range(n):
        if seg[i][2] != seg[(i + 1) % n][1]:
            return None             # (not one loop in order)
    if n == 4:
        starts = [0, 1, 2, 3]
    else:
        turn = []
        for i in range(n):
            tin, tout = _end_tangent(gmsh, seg[i - 1], True), _end_tangent(gmsh, seg[i], False)
            turn.append(math.degrees(math.acos(max(-1.0, min(1.0, float(tin @ tout))))))
        order = sorted(range(n), key=lambda i: -turn[i])
        if turn[order[3]] < IN_MODEL_STRIP_CORNER or turn[order[4]] > 0.5 * turn[order[3]]:
            return None             # (not four clear corners)
        starts = sorted(order[:4])
    sides = []
    for j in range(4):
        i, run = starts[j], []
        while True:
            run.append(seg[i][:3])
            i = (i + 1) % n
            if i == starts[(j + 1) % 4]:
                break
        sides.append(run)
    return sides, [seg[s][1] for s in starts]


def _side_len(gmsh, side: list) -> float:
    return float(sum(float(gmsh.model.occ.getMass(1, int(c))) for c, _a, _b in side))


def _split(gmsh, side: list, total: int, even: bool = True) -> dict[int, int]:
    """A side's count shared among its curves by length: each at least 2 (1 when not `even`), even when `even`,
    summing to `total` (raised to the least that allows)."""
    step = 2 if even else 1
    cs = [int(c) for c, _a, _b in side]
    if len(cs) == 1:
        return {cs[0]: max(int(total), step)}
    L = np.array([float(gmsh.model.occ.getMass(1, c)) for c in cs])
    total = max(int(total), step * len(cs))
    k = np.maximum(step, step * np.round(total * L / max(float(L.sum()), 1e-300) / step)).astype(int)
    order = list(np.argsort(-L))
    i = 0
    while int(k.sum()) != total and i < 4 * total:
        j = order[i % len(order)]
        if k.sum() < total:
            k[j] += step
        elif k[j] > step:
            k[j] -= step
        i += 1
    return {c: int(x) for c, x in zip(cs, k, strict=True)}


def _turn(gmsh, dim: int, tag: int) -> float:
    """The median curvature (1/length) of a curve (dim 1) or the larger principal one of a face (dim 2)."""
    try:
        lo, hi = gmsh.model.getParametrizationBounds(dim, int(tag))
        if dim == 1:
            ps = [lo[0] + (hi[0] - lo[0]) * f for f in (0.2, 0.35, 0.5, 0.65, 0.8)]
            return float(np.median(np.abs(gmsh.model.getCurvature(1, int(tag), ps))))
        ks = []
        for fu in (0.25, 0.5, 0.75):
            for fv in (0.25, 0.5, 0.75):
                uv = [lo[0] + (hi[0] - lo[0]) * fu, lo[1] + (hi[1] - lo[1]) * fv]
                cmax, cmin, _a, _b = gmsh.model.getPrincipalCurvatures(int(tag), uv)
                ks.append(max(abs(float(cmax[0])), abs(float(cmin[0]))))
        return float(np.median(ks))
    except Exception:  # noqa: BLE001 - no curvature read: taken as straight
        return 0.0


#: SHMESH-155: A SLIVER OF A SMOOTH WALL IS NO BEND. A strip candidate (SHMESH-141) that turns less than
#: IN_MODEL_SLIVER_TURN degrees across its width, joined smoothly (normals within IN_MODEL_SLIVER_TANGENT degrees) on
#: both long sides to faces that are no strips themselves, is a thin piece of a larger smooth wall - a split line, a
#: 2 degree sliver, a 1 mm band - not a bend: it is left to the quad mesher, whose rows then run straight on across it.
#: Kept out as a strip, its fixed rows met the quad mesher's along a seam of triangles and turned nodes: a half
#: cylinder of 15 tangent faces with a 2 degree sliver and a 1 mm band came out 8.8 irregular nodes per 100 elements and
#: 60 triangles; left in, 1.7 and 12. Fillets and bends turn across (a 90 degree fillet), narrow walls between bends
#: join strips: both stay strips
IN_MODEL_SLIVERS_FREE = True
IN_MODEL_SLIVER_TURN = 10.0
IN_MODEL_SLIVER_TANGENT = 5.0


def _normal_at(gmsh, t: int, p) -> np.ndarray | None:
    try:
        uv = gmsh.model.getParametrization(2, int(t), list(map(float, p)))
        n = np.asarray(gmsh.model.getNormal(int(t), uv), dtype=float)[:3]
    except Exception:  # noqa: BLE001 - no normal read
        return None
    k = float(np.linalg.norm(n))
    return n / k if k > 0 else None


def _smooth_sliver(gmsh, t: int, long_pair, strips: set[int]) -> bool:
    """SHMESH-155: is the strip candidate `t` (its long sides `long_pair`) a sliver of a smooth wall - turning under
    IN_MODEL_SLIVER_TURN across, each long side joined smoothly to faces that are not strip candidates (`strips`)."""
    normals = []
    for side in long_pair:
        cs = [int(c) for c, _a, _b in side]
        if not cs:
            return False
        c = max(cs, key=lambda x: float(gmsh.model.occ.getMass(1, x)))
        lo, hi = gmsh.model.getParametrizationBounds(1, c)
        p = gmsh.model.getValue(1, c, [0.5 * (float(lo[0]) + float(hi[0]))])
        n_t = _normal_at(gmsh, t, p)
        if n_t is None:
            return False
        others = [int(u) for u in gmsh.model.getAdjacencies(1, c)[0] if int(u) != int(t)]
        if not others or any(u in strips for u in others):
            return False            # (a free edge - a lip - or beside another strip: a bend's run)
        for u in others:
            n_u = _normal_at(gmsh, u, p)
            if n_u is None or abs(float(n_t @ n_u)) < math.cos(math.radians(IN_MODEL_SLIVER_TANGENT)):
                return False        # (a crease: a real edge, not a smooth seam)
        normals.append(n_t)
    return abs(float(normals[0] @ normals[1])) >= math.cos(math.radians(IN_MODEL_SLIVER_TURN))


def _strips(gmsh, faces: list[int], face_size: dict[int, float], hold: dict[int, int],
            pinned: set[int] | frozenset = frozenset()) -> dict:
    """SHMESH-141: the strips among `faces` ({face: (corners, long pair, short pair)} - each side a list of (curve,
    from, to)) and the counts their curves are held at ({curve: segments}, each even). `pinned` (SHMESH-162): curves
    whose held count stands - a strip's other curves take the difference."""
    found: dict[int, tuple] = {}
    seen: dict[str, int] = {}
    along_h: dict[int, float] = {}

    def nope(w: str) -> None:
        seen[w] = seen.get(w, 0) + 1

    for t in faces:
        h = float(face_size.get(t, 0.0) or 0.0)
        if h <= 0:
            nope("no size")
            continue
        got = _strip_sides(gmsh, t)
        if got is None:
            nope("not four sides")
            continue
        sides, corners = got
        lens = [_side_len(gmsh, s) for s in sides]
        long_, short_ = ((0, 2), (1, 3)) if lens[0] + lens[2] >= lens[1] + lens[3] else ((1, 3), (0, 2))
        l1, l2 = lens[long_[0]], lens[long_[1]]
        s1, s2 = lens[short_[0]], lens[short_[1]]
        area = float(gmsh.model.occ.getMass(2, int(t)))
        width = 2.0 * area / max(sum(lens), 1e-12)
        # (the size of the wider faces it joins along its long sides, when larger: a bend's own size is often its
        # curvature's, and along the bend the size asked for the faces beside it holds)
        for c, _a, _b in sides[long_[0]] + sides[long_[1]]:
            for u in gmsh.model.getAdjacencies(1, int(c))[0]:
                if int(u) != int(t) and float(face_size.get(int(u), 0.0) or 0.0) > h:
                    h = float(face_size[int(u)])
        along_h[int(t)] = h
        if min(l1, l2) < IN_MODEL_STRIP_LONG * h:
            nope("short")
            continue
        if max(s1, s2) > IN_MODEL_STRIP_WIDE * h or width > IN_MODEL_STRIP_WIDE * h:
            nope("wide")
            continue
        if max(l1, l2) > IN_MODEL_STRIP_EVEN * min(l1, l2):
            nope("sides uneven")
            continue
        found[int(t)] = (corners, (sides[long_[0]], sides[long_[1]]), (sides[short_[0]], sides[short_[1]]))
    if IN_MODEL_SLIVERS_FREE:
        # SHMESH-155: a sliver of a smooth wall is no bend - left to the quad mesher, its rows run on across it
        cand = set(found)
        for t in [t for t, (_co, lp, _sp) in found.items() if _smooth_sliver(gmsh, t, lp, cand - {t})]:
            del found[t]
            nope("a sliver of a smooth wall")
    if not found:
        return {"strips": {}, "hold": {}, "seen": seen}

    def segs(c: int) -> int:
        _ty, _et, en = gmsh.model.mesh.getElements(1, int(c))
        return max(int(hold.get(int(c), 0)), int(sum(len(x) for x in en) // 2) if en else 0, 2)

    def curves(pair) -> list[int]:
        return [int(c) for side in pair for c, _a, _b in side]

    # (a curve long in one strip and short in another: the second strip is left to the quad mesher)
    role: dict[int, str] = {}
    for t, (_co, lp, sp) in list(found.items()):
        if any(role.get(c) == "short" for c in curves(lp)) or any(role.get(c) == "long" for c in curves(sp)):
            del found[t]
            nope("a side long and short")
            continue
        role.update(dict.fromkeys(curves(lp), "long"))
        role.update(dict.fromkeys(curves(sp), "short"))
    parent = {t: t for t in found}

    def root(t: int) -> int:
        while parent[t] != t:
            parent[t] = parent[parent[t]]
            t = parent[t]
        return t

    by_curve: dict[int, int] = {}
    for t, (_co, lp, _sp) in found.items():
        for c in curves(lp):
            if c in by_curve:
                parent[root(t)] = root(by_curve[c])
            else:
                by_curve[c] = t
    counts: dict[int, int] = {}
    want: dict[int, int] = {}
    detail: dict[int, list] = {}
    # (strips side by side - a bend, a narrow wall, the next bend - take the size of the widest faces beside any
    # of them along the whole run)
    run_h: dict[int, float] = {}
    for t in found:
        run_h[root(t)] = max(run_h.get(root(t), 0.0), along_h[t])
    for t, (_co, lp, sp) in list(found.items()):
        h = run_h[root(t)]
        rows = max(sum(segs(c) for c, _a, _b in sp[0]), sum(segs(c) for c, _a, _b in sp[1]),
                   2 * len(sp[0]), 2 * len(sp[1]))
        rows += rows % 2
        pin_rows = {sum(int(hold.get(int(c), 0)) for c, _a, _b in side) for side in sp
                    if any(int(c) in pinned for c, _a, _b in side)}
        if pin_rows:
            # (SHMESH-162: a strip ending on a cut ring takes the ring's count across, or is left to the quad mesher)
            if len(pin_rows) > 1 or any(int(c) in pinned and int(c) not in hold for side in sp for c, _a, _b in side):
                nope("a ring's count across")
                del found[t]
                continue
            rows = pin_rows.pop()
        span = 0.5 * (_side_len(gmsh, sp[0]) + _side_len(gmsh, sp[1]))
        length = 0.5 * (_side_len(gmsh, lp[0]) + _side_len(gmsh, lp[1]))
        size = min(h, IN_MODEL_STRIP_ASPECT * span / rows)
        ang = span * _turn(gmsh, 2, t) / rows
        # (how fast the long sides turn: their longer curves - a short CAD curve's own bend does not count)
        main = [c for c, _a, _b in lp[0] + lp[1] if float(gmsh.model.occ.getMass(1, int(c))) >= 0.25 * length]
        k_along = max((_turn(gmsh, 1, c) for c in main), default=0.0)
        if ang > 1e-3 and k_along > 0:
            size = min(size, max(ang, 2.0 * math.pi / IN_MODEL_STRIP_PER_TURN) / k_along)
        n = max(2, int(round(length / max(size, 1e-12))), 2 * len(lp[0]), 2 * len(lp[1]))
        want[t] = n + n % 2
        detail[int(t)] = [round(h, 3), int(rows), round(length, 2), round(size, 3)]
        for side in sp:
            for c, k in _split(gmsh, side, rows).items():
                counts[c] = max(counts.get(c, 0), k)
    top: dict[int, int] = {}
    step: dict[int, float] = {}
    for t in found:
        top[root(t)] = max(top.get(root(t), 0), want[t])
    for t, (_co, lp, _sp) in found.items():
        length = 0.5 * (_side_len(gmsh, lp[0]) + _side_len(gmsh, lp[1]))
        step[root(t)] = min(step.get(root(t), math.inf), length / max(top[root(t)], 1))
    # (each long-side curve its own count at the along size - a side cut by short CAD curves must not take its count
    # off its long curve: a 40 mm curve left two segments made 20 mm elements on it and the faces beside it)
    for t, (_co, lp, _sp) in found.items():
        for c in curves(lp):
            if int(c) in pinned and int(c) in hold:
                counts[c] = int(hold[int(c)])
                continue
            L = float(gmsh.model.occ.getMass(1, int(c)))
            k = max(2, 2 * int(round(L / max(step[root(t)], 1e-12) / 2.0)))
            counts[c] = max(counts.get(c, 0), k)
    # (opposite sides end with one count: the side with fewer gets the difference on its coarsest curve; strips that
    # share curves are settled together; a strip still unpaired is left to the quad mesher)
    clen: dict[int, float] = {}

    def coarsest(side: list) -> int:
        cs = [int(c) for c, _a, _b in side if int(c) not in pinned] or [int(c) for c, _a, _b in side]
        for c in cs:
            clen.setdefault(c, float(gmsh.model.occ.getMass(1, c)))
        return max(cs, key=lambda c: clen[c] / max(counts[c], 1))

    for _round in range(8 * len(found) + 8):
        moved = False
        for _t, (_co, lp, sp) in found.items():
            for a, b in (lp, sp):
                na, nb = sum(counts[int(c)] for c, _a, _b in a), sum(counts[int(c)] for c, _a, _b in b)
                if na != nb:
                    lo_side = a if na < nb else b
                    counts[coarsest(lo_side)] += abs(na - nb)
                    moved = True
        if not moved:
            break
    for t, (_co, lp, sp) in list(found.items()):
        if any(sum(counts[int(c)] for c, _a, _b in a) != sum(counts[int(c)] for c, _a, _b in b) for a, b in (lp, sp)):
            del found[t]
            detail.pop(t, None)
            nope("counts do not pair")
    for t in detail:
        detail[t].append(top[root(t)])
    return {"strips": dict(found), "hold": counts, "seen": seen, "detail": detail}


def _chain_ab(gmsh, c: int, a: int, b: int) -> list[int] | None:
    """The node tags along curve c's mesh from the node at point a to the node at point b, in order (by walking its
    segments - a curve split after meshing does not keep its nodes in order), or None."""
    na = [int(x) for x in gmsh.model.mesh.getNodes(0, int(a))[0]]
    nb = [int(x) for x in gmsh.model.mesh.getNodes(0, int(b))[0]]
    if not na or not nb:
        return None
    nxt: dict[int, list[int]] = {}
    _ty, _et, en = gmsh.model.mesh.getElements(1, int(c))
    for e in (np.asarray(en[0], dtype=np.int64).reshape(-1, 2) if en else ()):
        p, q = int(e[0]), int(e[1])
        nxt.setdefault(p, []).append(q)
        nxt.setdefault(q, []).append(p)
    out, prev = [na[0]], None
    while out[-1] != nb[0]:
        step = [q for q in nxt.get(out[-1], []) if q != prev]
        if len(step) != 1 or len(out) > len(nxt) + 1:
            return None
        prev = out[-1]
        out.append(step[0])
    return out if len(out) >= 2 else None


def _mesh_curve(gmsh, c: int, a: int, b: int, k: int) -> list[int]:
    """Curve c meshed again in k even-length segments from point a to point b (its old mesh dropped); its node chain."""
    gmsh.model.mesh.clear([(1, int(c))])
    lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
    ts = np.linspace(lo[0], hi[0], 257)
    xs = np.asarray(gmsh.model.getValue(1, int(c), list(ts))).reshape(-1, 3)
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(xs, axis=0), axis=1))])
    ti = np.interp(np.linspace(0.0, s[-1], int(k) + 1)[1:-1], s, ts)
    na = int(gmsh.model.mesh.getNodes(0, int(a))[0][0])
    nb = int(gmsh.model.mesh.getNodes(0, int(b))[0][0])
    pa = np.asarray(gmsh.model.getValue(0, int(a), []))
    if np.linalg.norm(xs[0] - pa) > np.linalg.norm(xs[-1] - pa):
        ti = ti[::-1]                                   # (the curve runs from b to a)
    tag0 = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    tags = list(range(tag0, tag0 + len(ti)))
    if tags:
        gmsh.model.mesh.addNodes(1, int(c), tags, list(np.asarray(gmsh.model.getValue(1, int(c), list(ti)))), list(ti))
    chain = [na] + tags + [nb]
    conn = [x for i in range(len(chain) - 1) for x in (chain[i], chain[i + 1])]
    gmsh.model.mesh.addElementsByType(int(c), 1, [], conn)
    return chain


def _uneven_strip(gmsh, t: int, ch: list[list[int]], why: dict) -> bool:
    """SHMESH-141: a strip whose two long sides carry different counts (the quad mesher laid a held curve at another
    count than asked) - its rows across laid between them, each row's count stepping from the bottom's to the top's,
    two rows joined quad by quad where their nodes face each other and by a triangle where one row has a node more.
    `ch`: the four sides' node chains in loop order (sides 1 and 3 of one count). True when it was laid."""
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    at = {int(k_): i for i, k_ in enumerate(tags)}
    x = np.asarray(xyz).reshape(-1, 3)
    bot, rgt, top, lft = ch[0], ch[1], ch[2][::-1], ch[3][::-1]
    m = len(rgt) - 1

    def frac(p_: np.ndarray) -> np.ndarray:
        s_ = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(p_, axis=0), axis=1))])
        return s_ / max(s_[-1], 1e-12)

    PB, PT, PL, PR = (x[[at[q] for q in c_]] for c_ in (bot, top, lft, rgt))
    uB, uT, vL, vR = frac(PB), frac(PT), frac(PL), frac(PR)
    c0, c1, c2, c3 = PB[0], PB[-1], PT[-1], PT[0]

    def along(P: np.ndarray, u_: np.ndarray, at_: np.ndarray) -> np.ndarray:
        return np.stack([np.interp(at_, u_, P[:, d]) for d in range(3)], axis=1)

    rows: list[list[int]] = [list(bot)]
    pos: list[np.ndarray] = []
    slots: list[tuple[int, int]] = []
    for j in range(1, m):
        v = 0.5 * (vL[j] + vR[j])
        nj = max(2, int(round(len(bot) + (len(top) - len(bot)) * v)))
        s = np.linspace(0.0, 1.0, nj)
        u = (1 - v) * np.interp(s, np.linspace(0, 1, len(uB)), uB) + v * np.interp(s, np.linspace(0, 1, len(uT)), uT)
        B, T = along(PB, uB, u), along(PT, uT, u)
        row: list[int] = [lft[j]]
        for k in range(1, nj - 1):
            uk = u[k]
            pos.append((1 - v) * B[k] + v * T[k] + (1 - uk) * PL[j] + uk * PR[j]
                       - ((1 - uk) * (1 - v) * c0 + uk * (1 - v) * c1 + uk * v * c2 + (1 - uk) * v * c3))
            slots.append((j, k))
            row.append(-len(pos))                  # (a new node, numbered below)
        row.append(rgt[j])
        rows.append(row)
    rows.append(list(top))
    new: list[int] = []
    cl = np.zeros((0, 3))
    uv: list = []
    if pos:
        cl_, uv = gmsh.model.getClosestPoint(2, int(t), list(np.asarray(pos).ravel()))
        cl = np.asarray(cl_).reshape(-1, 3)
        tag0 = int(gmsh.model.mesh.getMaxNodeTag()) + 1
        new = list(range(tag0, tag0 + len(pos)))
    P_of = {int(q): x[at[int(q)]] for r in (bot, top, lft, rgt) for q in r}
    for r in rows:
        for k, q in enumerate(r):
            if q < 0:
                r[k] = new[-q - 1]
                P_of[r[k]] = cl[-q - 1]
    els: list[list[int]] = []
    for a, b in zip(rows[:-1], rows[1:], strict=True):
        fa, fb = frac(np.asarray([P_of[q] for q in a])), frac(np.asarray([P_of[q] for q in b]))
        i = k = 0
        while i < len(a) - 1 or k < len(b) - 1:
            if i < len(a) - 1 and k < len(b) - 1:
                da, db = fa[i + 1], fb[k + 1]
                step = min(fa[i + 1] - fa[i], fb[k + 1] - fb[k])
                if abs(da - db) < 0.5 * step or len(a) - i == len(b) - k:
                    els.append([a[i], a[i + 1], b[k + 1], b[k]])
                    i, k = i + 1, k + 1
                    continue
                adv_a = da < db
            else:
                adv_a = i < len(a) - 1
            if adv_a:
                els.append([a[i], a[i + 1], b[k]])
                i += 1
            else:
                els.append([a[i], b[k + 1], b[k]])
                k += 1
    # (each element turned to the face's own side; any whose corners do not all face it: not laid)
    mid = np.asarray([np.mean([P_of[q] for q in e], axis=0) for e in els])
    _c, uvm = gmsh.model.getClosestPoint(2, int(t), list(mid.ravel()))
    nrm = np.asarray(gmsh.model.getNormal(int(t), list(uvm))).reshape(-1, 3)
    sides_ = []
    for e, n_ in zip(els, nrm, strict=True):
        P = np.asarray([P_of[q] for q in e])
        k_ = len(e)
        sides_.append([float(np.cross(P[(c + 1) % k_] - P[c], P[(c - 1) % k_] - P[c]) @ n_) for c in range(k_)])
    flip = np.median([sum(s) for s in sides_]) < 0
    if flip:
        els = [e[::-1] for e in els]
        sides_ = [[-v for v in s[::-1]] for s in sides_]
    bad = sum(1 for s in sides_ if min(s) <= 0)
    if bad:
        why[int(t)] = f"rows would fold ({bad} elements)"
        return False
    if new:
        gmsh.model.mesh.addNodes(2, int(t), new, list(cl.ravel()), list(uv))
    quads = [q for e in els if len(e) == 4 for q in e]
    trias = [q for e in els if len(e) == 3 for q in e]
    if quads:
        gmsh.model.mesh.addElementsByType(int(t), 3, [], quads)
    if trias:
        gmsh.model.mesh.addElementsByType(int(t), 2, [], trias)
    print(f"Info    : SHMESH-141 strip {int(t)}: sides of {len(bot) - 1} and {len(top) - 1}, joined by "
          f"{len(trias) // 3} triangle(s)", flush=True)
    return True


def _grid_strip(gmsh, t: int, hold: dict[int, int], why: dict, n_of, free) -> bool:
    """SHMESH-141: one strip as a structured grid of quads (see _mesh_strips); True when it was laid."""
    got = _strip_sides(gmsh, int(t))
    if got is None:
        why[int(t)] = "sides changed"
        return False
    side, _co = got
    # (opposite sides 0/2 and 1/3 end with one count: a side's free curves - no meshed face beside them - take what
    # the other side has, less its own meshed curves, shared by length; else the counts held for them)
    for i, j in ((0, 2), (1, 3)):
        tot = []
        for s_ in (side[i], side[j]):
            fixed = sum(n_of(c) for c, _a, _b in s_ if not free(c))
            nfree = sum(1 for c, _a, _b in s_ if free(c))
            held = sum(int(hold.get(c, 0) or 0) or n_of(c) for c, _a, _b in s_)
            tot.append((fixed, nfree, held))
        if tot[0][1] == 0 and tot[1][1] == 0:
            # (the quad mesher may lay a held curve at another count than asked: two sides that differ are joined
            # row to row by a few triangles, below)
            continue
        target = (tot[0][0] if tot[0][1] == 0 else tot[1][0] if tot[1][1] == 0
                  else max(tot[0][2], tot[1][2], tot[0][0] + tot[0][1], tot[1][0] + tot[1][1]))
        for s_, (fixed, nfree, _held) in zip((side[i], side[j]), tot, strict=True):
            if not nfree:
                continue
            left = target - fixed
            free_side = [x for x in s_ if free(x[0])]
            if left < len(free_side):
                why[int(t)] = "no count fits its free sides"
                return False
            ks = {int(c): int(hold.get(int(c), 0) or 0) for c, _a, _b in free_side}
            if not all(ks.values()) or sum(ks.values()) != left:
                ks = _split(gmsh, free_side, left, even=False)
            for c, k in ks.items():
                a_, b_ = next((a, b) for cc, a, b in free_side if cc == c)
                if n_of(c) != k or _chain_ab(gmsh, c, a_, b_) is None:
                    _mesh_curve(gmsh, c, a_, b_, k)
    ch = []
    for s_ in side:
        run: list[int] = []
        for c, a_, b_ in s_:
            piece = _chain_ab(gmsh, c, a_, b_)
            if piece is None:
                why[int(t)] = "sides not paired"
                return False
            run += piece if not run else piece[1:]
        ch.append(run)
    if len(ch[0]) != len(ch[2]) and len(ch[1]) != len(ch[3]):
        why[int(t)] = f"sides {len(ch[0]) - 1}/{len(ch[2]) - 1} and {len(ch[1]) - 1}/{len(ch[3]) - 1}"
        return False
    if len(ch[0]) != len(ch[2]) or len(ch[1]) != len(ch[3]):
        if not STRIP_UNEVEN_ROWS:
            why[int(t)] = "sides not paired"
            return False
        # (the pair that differs taken as bottom and top, the rows across between them)
        ch_ = ch if len(ch[1]) == len(ch[3]) else ch[1:] + ch[:1]
        return _uneven_strip(gmsh, int(t), ch_, why)
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    at = {int(k_): i for i, k_ in enumerate(tags)}
    x = np.asarray(xyz).reshape(-1, 3)
    bot = ch[0]                                     # corner 0 -> 1
    rgt = ch[1]                                     # corner 1 -> 2
    top = ch[2][::-1]                               # corner 3 -> 2
    lft = ch[3][::-1]                               # corner 0 -> 3
    n, m = len(bot) - 1, len(rgt) - 1

    def frac(c_: list[int]) -> np.ndarray:
        p_ = x[[at[q] for q in c_]]
        s_ = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(p_, axis=0), axis=1))])
        return s_ / max(s_[-1], 1e-12)

    uB, uT, vL, vR = frac(bot), frac(top), frac(lft), frac(rgt)
    PB, PT, PL, PR = (x[[at[q] for q in c_]] for c_ in (bot, top, lft, rgt))
    c0, c1, c2, c3 = PB[0], PB[-1], PT[-1], PT[0]
    grid = np.zeros((n + 1, m + 1), dtype=np.int64)
    grid[:, 0], grid[:, m], grid[0, :], grid[n, :] = bot, top, lft, rgt

    def _len(P_: np.ndarray) -> float:
        return float(np.linalg.norm(np.diff(P_, axis=0), axis=1).sum())

    Lu, Lv = 0.5 * (_len(PB) + _len(PT)), 0.5 * (_len(PL) + _len(PR))

    def fade(x: float, L_: float, W_: float, on: bool) -> float:
        # (SHMESH-175: the weight an end's bend keeps at x of the length L_ from it; the plain blend's 1 - x when off,
        # or when the strip is no longer than the fade itself)
        if not on or L_ <= STRIP_END_FADE_W * W_:
            return 1.0 - x
        y_ = min(1.0, x / STRIP_END_FADE_W * L_ / max(W_, 1e-300))
        return (1.0 - y_) ** 2

    def blend(on: bool) -> tuple[list, list]:
        inner_, pos_ = [], []
        for i in range(1, n):
            for j in range(1, m):
                v = 0.5 * (vL[j] + vR[j])
                u = (1.0 - v) * uB[i] + v * uT[i]
                v = (1.0 - u) * vL[j] + u * vR[j]
                if Lu >= Lv:
                    # (lines across from the bottom to the top; the ends' bends - left, right - fade along)
                    dL = PL[j] - ((1 - v) * c0 + v * c3)
                    dR = PR[j] - ((1 - v) * c1 + v * c2)
                    p_ = (1 - v) * PB[i] + v * PT[i] + fade(u, Lu, Lv, on) * dL + fade(1 - u, Lu, Lv, on) * dR
                else:
                    dB = PB[i] - ((1 - u) * c0 + u * c1)
                    dT = PT[i] - ((1 - u) * c3 + u * c2)
                    p_ = (1 - u) * PL[j] + u * PR[j] + fade(v, Lv, Lu, on) * dB + fade(1 - v, Lv, Lu, on) * dT
                inner_.append((i, j))
                pos_.append(p_)
        return inner_, pos_

    try:
        flat_ = gmsh.model.getType(2, int(t)) == "Plane"
    except Exception:  # noqa: BLE001
        flat_ = False
    # (SHMESH-175: flat strips only - a ligament's; a fillet's ends meet its corner faces in the plain blend's way, and
    # faded, a tray's fillet strips flipped its guard to a mesh with triangles in a fillet)
    fade_on = STRIP_END_FADE and flat_
    inner, pos = blend(fade_on)
    if pos:
        cl, uv = gmsh.model.getClosestPoint(2, int(t), list(np.asarray(pos).ravel()))
        cl = np.asarray(cl).reshape(-1, 3)
        tag0 = int(gmsh.model.mesh.getMaxNodeTag()) + 1
        new = list(range(tag0, tag0 + len(inner)))
        for (i, j), q in zip(inner, new, strict=True):
            grid[i, j] = q
    else:
        cl, uv, new = np.zeros((0, 3)), [], []
    G = np.zeros((n + 1, m + 1, 3))
    for i in range(n + 1):
        for j in range(m + 1):
            q = int(grid[i, j])
            G[i, j] = x[at[q]] if q in at else 0.0
    for (i, j), p_ in zip(inner, cl, strict=True):
        G[i, j] = p_
    quads = [[grid[i, j], grid[i + 1, j], grid[i + 1, j + 1], grid[i, j + 1]] for i in range(n) for j in range(m)]
    qij = [(i, j) for i in range(n) for j in range(m)]

    def corners_of(G_: np.ndarray) -> np.ndarray:
        return np.asarray([[G_[i, j], G_[i + 1, j], G_[i + 1, j + 1], G_[i, j + 1]] for i, j in qij])

    # (each quad turned to the face's own side; a quad whose corners do not all face that side folds the grid)
    def folds(G_: np.ndarray) -> tuple[np.ndarray, list]:
        P = corners_of(G_)
        _cl2, uvm = gmsh.model.getClosestPoint(2, int(t), list(P.mean(axis=1).ravel()))
        nrm = np.asarray(gmsh.model.getNormal(int(t), list(uvm))).reshape(-1, 3)
        cn = np.stack([np.cross(P[:, (k_ + 1) % 4] - P[:, k_], P[:, (k_ - 1) % 4] - P[:, k_]) for k_ in range(4)], axis=1)
        s_ = np.einsum("qkd,qd->qk", cn, nrm)
        return s_, uvm

    side_, _uvm = folds(G)
    flip = np.median(side_.sum(axis=1)) < 0
    if flip:
        side_ = -side_[:, ::-1]
    if (side_ <= 0).any() and inner and fade_on:
        # (SHMESH-175: a grid the fade folds - a strip whose ends bend hard, round a tray's corner - is blended plain)
        _inner, pos = blend(False)
        cl, uv = gmsh.model.getClosestPoint(2, int(t), list(np.asarray(pos).ravel()))
        cl = np.asarray(cl).reshape(-1, 3)
        for (i, j), p_ in zip(inner, cl, strict=True):
            G[i, j] = p_
        side_, _uvm = folds(G)
        flip = np.median(side_.sum(axis=1)) < 0
        if flip:
            side_ = -side_[:, ::-1]
    # (a grid that would fold is smoothed - each inner node to the mean of its four, put back onto the face - before
    # it is given up: the blend from sides whose nodes are spaced unlike each other can cross one quad)
    tries = 0
    while (side_ <= 0).any() and inner and tries < STRIP_SMOOTH_ROUNDS:
        tries += 1
        for _k in range(5):
            G[1:-1, 1:-1] = 0.25 * (G[:-2, 1:-1] + G[2:, 1:-1] + G[1:-1, :-2] + G[1:-1, 2:])
        cl, uv = gmsh.model.getClosestPoint(2, int(t), list(np.asarray([G[i, j] for i, j in inner]).ravel()))
        cl = np.asarray(cl).reshape(-1, 3)
        for (i, j), p_ in zip(inner, cl, strict=True):
            G[i, j] = p_
        side_, _uvm = folds(G)
        if flip:
            side_ = -side_[:, ::-1]
    if flip:
        quads = [el[::-1] for el in quads]
    if (side_ <= 0).any():
        why[int(t)] = f"grid would fold ({int((side_ <= 0).any(axis=1).sum())} quads)"
        return False
    if new:
        gmsh.model.mesh.addNodes(2, int(t), new, list(cl.ravel()), list(uv))
    gmsh.model.mesh.addElementsByType(int(t), 3, [], [int(q) for el in quads for q in el])
    return True


def _mesh_strips(gmsh, strips: dict, hold: dict[int, int], hidden: set[int], why: dict) -> list[int]:
    """SHMESH-141 in the forked process, after the quad mesher: each strip meshed as a structured grid of quads from
    the nodes on its four sides - a side no meshed face shares is (re)meshed at the count its opposite side carries
    (or the rows held for it); the grid's inner nodes are blended from the four sides and put onto the face; a grid
    that would fold is dropped and the strip left to the faces meshed after (Frontal quads, as before)."""
    done: list[int] = []

    def n_of(c: int) -> int:
        _ty, _et, en = gmsh.model.mesh.getElements(1, int(c))
        return int(sum(len(x) for x in en) // 2) if en else 0

    def free(c: int) -> bool:
        up = [int(x) for x in gmsh.model.getAdjacencies(1, int(c))[0]]
        return all(u in hidden and u not in done for u in up)

    for t in sorted(strips):
        try:
            if _grid_strip(gmsh, int(t), hold, why, n_of, free):
                done.append(int(t))
        except Exception as exc:  # noqa: BLE001 - this strip goes to the faces meshed after, as before
            why[int(t)] = f"grid failed ({type(exc).__name__}: {str(exc)[:60]})"
    if done:
        print(f"Info    : SHMESH-141 {len(done)} strip(s) meshed as rows", flush=True)
    return done
def whole_model(gmsh, faces: list[int], hold: dict[int, int], hide: set[int], *, budget_s: float | None = None,
                first_count: int | None = None, small: set[int] | frozenset = frozenset(),
                soft: set[int] | frozenset = frozenset(), ceiling: float | None = None,
                low: float | None = None, face_size: dict[int, float] | None = None,
                keep: set[int] | frozenset = frozenset(), as_tri: set[int] | frozenset = frozenset(),
                place: set[int] | frozenset = frozenset(), features=None,
                rows_kept: set[int] | frozenset = frozenset(), pinned: set[int] | frozenset = frozenset()) -> dict:
    """SHMESH-120: the whole part meshed again in the model by the quasi-structured quad mesher (module notes): the
    curves in `hold` are given their counts ({curve: segments}, each even), the faces in `hide` (washers' rings) are
    meshed after it from its curves. The element count is aimed at the first mesh's (`first_count`, else the model's
    own now). SHMESH-127: local trouble never costs the whole mesh - a face the quad mesher stops or hangs on is meshed
    after it by Frontal-Delaunay (else the quad mesher is run without its topology optimisation), and the faces it left
    empty, folded or past Nastran's limits are meshed again the same way (IN_MODEL_REPAIR_ROUNDS); the model keeps its
    first mesh only when the quad mesher made nothing at all or a face stays empty. Returns {"tried", "kept" (faces),
    "why", "tries": [[factor, elements, seconds]], "crash_faces", "repaired", "measures": the new mesh's, "first": the
    first mesh's}."""
    out: dict = {"tried": len(faces), "kept": 0, "faces": [], "why": {}, "tries": [], "route": "in-model"}

    def no(why: str) -> None:
        out["why"][why] = out["why"].get(why, 0) + 1

    if not faces:
        return out
    t_end = time.monotonic() + (IN_MODEL_COPY_S * IN_MODEL_TRIES if budget_s is None else float(budget_s))
    try_s = min(IN_MODEL_TRY_S, max(IN_MODEL_TRY_MIN, IN_MODEL_TRY_SHARE * (t_end - time.monotonic())))
    if CPU_CLOCK[0]:
        # (SHMESH-new2: each try its own CPU seconds, the tries their count - nothing here reads the wall clock)
        t_end, try_s = math.inf, float(CPU_TRY_S)
    fset = [int(t) for t in faces]
    if first_count is None:
        first_count = 0
        for t in fset:
            _ty, et, _en = gmsh.model.mesh.getElements(2, t)
            first_count += int(sum(len(x) for x in et))
    hidden = {int(t) for t in hide}
    rings_in = set(hidden)
    f_exact: dict[int, int] = {}
    f_mapped: dict[int, tuple] = {}
    hold_plain = dict(hold)
    if features is not None:
        # SHMESH-149: the feature strips kept out of the quad mesher, their shown curves held, their ends exact
        hidden |= {int(t) for t in features.hide}
        hold = {**dict(hold), **{int(c): int(k) for c, k in features.hold.items()}}
        f_exact = {int(c): int(k) for c, k in features.exact.items()}
        f_mapped = {int(t): v for t, v in features.mapped.items()}
        out["features"] = features.record()
    aside_set: set[int] = set()
    periodic_back: set[int] = set()
    if IN_MODEL_ASIDE and face_size:
        aside = _aside_faces(gmsh, [t for t in fset if t not in hidden], rings_in, face_size)
        aside_set = {int(t) for t in aside}
        # (SHMESH-149: beside the washers' rings only - a narrow face beside a kept-out strip stays in the quad
        # mesher; set aside, a periodic one could not be meshed after it)
        if aside:
            out["aside_faces"] = len(aside)
            hidden |= aside
    crash: list[int] = []
    local: set[int] = {int(t) for t in small}       # (meshed after the quad mesher, by Frontal-Delaunay)
    # SHMESH-139: a face carrying a size the user typed in one place stands aside too, meshed after at its own sizes
    placed: set[int] = {int(t) for t in place} & {int(x) for x in faces}
    if placed:
        local |= placed
        out["place_faces"] = len(placed)
    # SHMESH-136: faces the delivered mesh had past Nastran's limits - meshed after it as all triangles
    forced_tri: set[int] = {int(t) for t in as_tri} & {int(x) for x in faces}
    local |= forced_tri
    # (a narrow ring among them - twice its area over its boundary's length under its size - as one row of quads:
    # its two curves held at one count, the larger of their first mesh's, even)
    forced_rows: set[int] = {t for t in forced_tri if IN_MODEL_ROWS and face_size and _ring_sides(gmsh, t)
                             and _narrow(gmsh, t, float(face_size.get(t, 0.0)))}
    if forced_tri:
        out["as_triangles_faces"] = len(forced_tri - forced_rows)
    hold = dict(hold)
    for t in sorted(forced_rows):
        loops_ = _ring_sides(gmsh, t) or ()
        per: list[dict[int, int]] = []
        for cc in loops_:
            ks: dict[int, int] = {}
            for c in cc:
                _ty, _et, en = gmsh.model.mesh.getElements(1, c)
                k = max(int(hold.get(c, 0)), int(sum(len(x) for x in en) // 2) if en else 0, 2)
                ks[c] = k + k % 2
            per.append(ks)
        top = max([sum(ks.values()) for ks in per] + [4])
        for ks in per:
            # (the loop with fewer takes the difference on its longest curve: both loops end with one count)
            c_long = max(ks, key=lambda c: float(gmsh.model.occ.getMass(1, c)))
            ks[c_long] += top - sum(ks.values())
            hold.update(ks)
    if forced_rows:
        out["as_rows_faces"] = len(forced_rows)
    # (SHMESH-162: the rings cut by an edge are one row of quads always, with the feature steps or without them)
    rows_kept = {int(t) for t in rows_kept} & hidden
    forced_rows = set(forced_rows) | rows_kept
    zip_rows = set(forced_rows)
    if features is not None and getattr(features, "rings", False):
        # SHMESH-149: every washer ring as one row of quads, node to node round its hole
        zip_rows |= {t for t in rings_in if _ring_sides(gmsh, t)}
    if features is not None and getattr(features, "slot_rows", None):
        zip_rows |= {int(t) for t in features.slot_rows}
    _BOX_CORNERS.clear()
    if features is not None and getattr(features, "box_rows", None):
        # (SHMESH-179: read in the forked quad mesher's process, which inherits it)
        _BOX_CORNERS.update({int(t): [int(p_) for p_ in v] for t, v in features.box_rows.items()})
    strip_set: dict = {}
    if IN_MODEL_STRIPS and face_size:
        try:
            # (a face set to go to triangles after the rest is a strip candidate too: rows across a narrow bend beat
            # triangles there; a ring kept as one row stays as it is)
            got_ = _strips(gmsh, [t for t in fset if t not in hidden and t not in (local - forced_tri) and t not in forced_rows],
                           face_size, hold, pinned=pinned)
        except Exception as exc:  # noqa: BLE001 - no strips: every face to the quad mesher as before
            no(f"strips not read ({type(exc).__name__})")
            got_ = {"strips": {}, "hold": {}}
        strip_set = got_["strips"]
        out["strip_seen"] = {**got_.get("seen", {}), "kept out already": sum(1 for t in fset if t in hidden or t in local)}
        if strip_set:
            hold.update(got_["hold"])
            hidden |= set(strip_set)
            out["strip_faces"] = len(strip_set)
            # (each strip: its size, rows across, length, the size along it, and the count along it)
            out["strip_detail"] = [[t, *v] for t, v in sorted(got_.get("detail", {}).items())][:STRIP_DETAIL]
            # (the count is aimed over the other faces: what a strip saves is not spent again on them)
            for t in strip_set:
                _ty, et, _en = gmsh.model.mesh.getElements(2, int(t))
                first_count -= int(sum(len(x) for x in et))
            first_count = max(int(first_count), 1)
            if forced_tri & set(strip_set):
                out["strip_not_triangles"] = len(forced_tri & set(strip_set))
                forced_tri -= set(strip_set)
                local -= set(strip_set) - placed
    if IN_MODEL_COUNT_FROM_SIZE and face_size:
        # SHMESH-143: the count aimed at is the size asked's - each face's area over its size squared (one quad a
        # square of that size), the strips left out - not the first mesh's, whose own
        # small elements (a bend's curvature size along it, a fillet's rows) it repeated
        ideal = 0.0
        for t in fset:
            h_ = float(face_size.get(t, 0.0) or 0.0)
            if t in strip_set or h_ <= 0:
                continue
            ideal += float(gmsh.model.occ.getMass(2, int(t))) / (h_ * h_)
        if ideal > 0:
            out["count_from_size"] = {"first": int(first_count), "aimed": int(round(ideal))}
            first_count = max(int(round(ideal)), 1)
    for t in sorted(forced_tri - forced_rows):
        # (what each face made triangles is: its curves - closed or not - and how narrow against its size)
        cs_ = sorted({abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, int(t))], oriented=False)})
        per_ = sum(float(gmsh.model.occ.getMass(1, c)) for c in cs_)
        out.setdefault("as_triangles_detail", []).append(
            [int(t), gmsh.model.getType(2, int(t)), len(cs_),
             sum(1 for c in cs_ if len({int(x) for x in gmsh.model.getAdjacencies(1, c)[1]}) == 1),
             round(2.0 * float(gmsh.model.occ.getMass(2, int(t))) / per_, 3) if per_ > 0 else None,
             round(float((face_size or {}).get(t, 0.0) or 0.0), 3)])
    big = bool(IN_MODEL_TOPO_BIG and IN_MODEL_TOPO_LIGHT is not None and first_count > IN_MODEL_TOPO_BIG)
    topo: list[int | None] = [IN_MODEL_TOPO_LIGHT if big else IN_MODEL_TOPO]
    if big:
        out["topology_light"] = int(first_count)          # (SHMESH-148: a big part, no cavity remeshing from the start)
    floor = IN_MODEL_FLOOR * float(low) if (IN_MODEL_FLOOR and low) else None
    aim = bool(IN_MODEL_AIM and face_size and all(float(face_size.get(t, 0.0) or 0.0) > 0 for t in fset))
    cap_ = {t: IN_MODEL_AIM_CAP * float(face_size[t]) for t in fset} if (aim and face_size) else None
    tiny_ = None
    if IN_MODEL_TINY_EDGE and low:
        try:
            ends_ = []
            for _d, c in gmsh.model.getEntities(1):
                if float(gmsh.model.occ.getMass(1, int(c))) < IN_MODEL_TINY_EDGE * float(low):
                    for _d0, p_ in gmsh.model.getBoundary([(1, int(c))], oriented=False):
                        ends_.append(gmsh.model.getValue(0, abs(int(p_)), []))
            if ends_:
                tiny_ = (np.asarray(ends_, dtype=float).reshape(-1, 3), float(low),
                         IN_MODEL_TINY_REACH * float(low))
                out["sliver_ends"] = len(ends_)
        except Exception:  # noqa: BLE001 - the first mesh's sizes as they are
            tiny_ = None
    sizes = _first_sizes(gmsh, fset, ceiling, floor, cap_, tiny_) if IN_MODEL_FIRST_SIZES else None
    factor = (IN_MODEL_FIRST_SHRINK if sizes is not None else 1.0) / IN_MODEL_SHRINK
    best: tuple[tuple[bool, float], dict] | None = None
    best_factor = [factor]
    fd, log = tempfile.mkstemp(prefix="shell_qqm_", suffix=".log")
    os.close(fd)

    chains: list = []
    if IN_MODEL_VT and face_size:
        try:
            # (SHMESH-149: a kept-out strip's curves are never chained into a compound - its ends are meshed after
            # at their own counts, its long sides held)
            strip_c = {abs(int(c)) for t in (features.hide if features is not None else ())
                       for _d, c in gmsh.model.getBoundary([(2, int(t))], oriented=False)}
            chains = vt_chains(gmsh, fset, face_size,
                               {int(c) for c in hold if int(c) not in soft} | set(keep) | strip_c)
        except Exception as exc:  # noqa: BLE001 - no chains: the points pin the mesh as before
            no(f"short curves could not be chained ({type(exc).__name__})")
        if chains:
            out["vt_chains"] = len(chains)
            out["vt_curves"] = sum(len(ch) for ch in chains)
    caps: list[float] | None = None
    if chains and IN_MODEL_VT_SLIDE_CAP and face_size:
        caps = []
        for ch in chains:
            up = [int(x) for x in gmsh.model.getAdjacencies(1, int(ch[0][0]))[0]]
            caps.append(IN_MODEL_VT_SLIDE_CAP * min(float(face_size.get(t, 0.0) or 0.0) for t in up) if up else 0.0)

    def run(f_: float, extra: set[int], tri: set[int] | frozenset = frozenset(), long_: bool = False) -> dict:
        lim = try_s
        if long_ and out["tries"]:
            lim = max(try_s, 1.5 * max(float(x[2]) for x in out["tries"]))
        hold_r, ex_r, early_r = hold, f_exact, {}
        if pinned and IN_MODEL_RING_EARLY:
            # (SHMESH-162: a pinned curve no face the quad mesher meshes touches is meshed at its full count right
            # after it - the quad mesher would halve it and never subdivide it back)
            seen_ = set(fset) - set(hidden) - set(local) - set(crash) - set(extra)
            hold_r, ex_r = dict(hold), dict(f_exact)
            for c in sorted(int(x) for x in pinned):
                k_ = hold_r.get(c, ex_r.get(c))
                if k_ is None or any(int(s) in seen_ for s in gmsh.model.getAdjacencies(1, c)[0]):
                    continue
                early_r[c] = int(k_)
                hold_r.pop(c, None)
                ex_r.pop(c, None)
            out["ring_curves_early"] = len(early_r)
        return _forked(lambda: _in_model_child(gmsh, hold_r, hidden, f_, log, local | set(crash) | extra, sizes,
                                               topo[0], chains, set(tri) | forced_tri, caps, zip_rows, placed,
                                               ex_r, f_mapped, strip_set, early_r,
                                               {int(x) for x in pinned}),
                       min(lim, t_end - time.monotonic()))

    try:
        tries, stops = 0, 0
        while tries < IN_MODEL_TRIES and time.monotonic() < t_end:
            t0 = time.monotonic()
            try:
                res = run(factor, set())
            except (_NoAnswer, TimeoutError) as exc:
                # SHMESH-127: the face it stopped or hung on (the last its log names) is meshed after it by
                # Frontal-Delaunay; with none named (a step over the whole part), it runs without its topology
                # optimisation
                stops += 1
                kind = ("stopped" if isinstance(exc, _NoAnswer) else "stuck" if str(exc).startswith("stuck")
                        else "ran out of time")
                f_ = _culprit(log)
                # (what stopped and on which try; its seconds and the mesher's last words apart - they differ run to
                # run, the record's other figures do not)
                out.setdefault("stops", []).append([kind, f_])
                out.setdefault("stops_s", []).append([round(time.monotonic() - t0, 1), _log_tail(log)])
                if IN_MODEL_TOPO_LIGHT is not None and kind != "stopped" and topo[0] != IN_MODEL_TOPO_LIGHT:
                    # SHMESH-148: out of time (or stuck) with the cavity remeshing on - the next try without it,
                    # before any face is given up (each face given up cost a whole try more on a pan: 5 minutes)
                    topo[0] = IN_MODEL_TOPO_LIGHT
                    continue
                if (f_ is not None and f_ in fset and f_ not in crash and f_ not in hidden
                        and len(crash) < IN_MODEL_CRASH_MAX):
                    crash.append(f_)
                    continue
                if topo[0] != _TOPO_OFF and stops <= IN_MODEL_CRASH_MAX + 1:
                    topo[0] = _TOPO_OFF
                    continue
                no(f"the quad mesher {kind} on every try")
                break
            except Exception as exc:  # noqa: BLE001 - the model keeps its first mesh
                # (SHMESH-136: a face gmsh will not mesh as triangles after the rest - "Impossible to mesh periodic
                # surface N" - goes back to the quad mesher, the try made again)
                named = [int(x) for x in re.findall(r"(?:[Ss]urface|Face) (\d+)", str(exc))]
                if named and named[-1] in forced_tri | forced_rows:
                    forced_tri.discard(named[-1])
                    forced_rows.discard(named[-1])
                    local.discard(named[-1])
                    out.setdefault("as_triangles_refused", []).append(named[-1])
                    continue
                back_ok = (named and IN_MODEL_PERIODIC_BACK and named[-1] not in periodic_back
                           and named[-1] not in rings_in and named[-1] not in strip_set
                           and named[-1] not in placed
                           and (named[-1] in local or named[-1] in crash
                                or (named[-1] in hidden and named[-1] in aside_set)))
                if back_ok:
                    # SHMESH-153: a face set to be meshed after the quad mesher that gmsh will not mesh that way ("Impossible
                    # to mesh periodic surface N": a closed face whose seam the quad mesher's curves do not suit) goes
                    # back to the quad mesher, the try made again - one face never costs the part its quad layout
                    periodic_back.add(named[-1])
                    local.discard(named[-1])
                    if named[-1] in crash:
                        crash.remove(named[-1])
                    hidden.discard(named[-1])
                    out.setdefault("periodic_back", []).append(named[-1])
                    continue
                if f_mapped and features is not None and named and (named[-1] not in hidden or named[-1] in f_mapped) and len(out.get("strips_released", [])) < STRIPS_RELEASE_MAX:
                    # SHMESH-149: the quad mesher could not mesh a face beside kept-out strips - those strips (and any
                    # strip sharing an end with them) go back to the quad mesher, the rest stay; the try made again
                    free_ = _strips_near(gmsh, int(named[-1]), f_mapped)
                    grow_ = True
                    while grow_:
                        grow_ = False
                        ends_ = {c for t in free_ for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False)
                                 if abs(int(c)) in f_exact}
                        ends_ = {abs(int(c)) for c in ends_}
                        for t in list(f_mapped):
                            if t not in free_ and ends_ & {abs(int(c)) for _d, c in
                                                           gmsh.model.getBoundary([(2, t)], oriented=False)}:
                                free_.add(t)
                                grow_ = True
                    if free_:
                        for t in free_:
                            for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False):
                                f_exact.pop(abs(int(c)), None)
                            f_mapped.pop(t, None)
                            hidden.discard(t)
                            zip_rows.discard(t)
                        out.setdefault("strips_released", []).append([int(named[-1]), len(free_)])
                        continue
                if named and named[-1] in strip_set:
                    # (SHMESH-141: a strip gmsh will not mesh after the rest when its grid could not be laid - a
                    # periodic face - goes back to the quad mesher, the try made again)
                    strip_set.pop(named[-1], None)
                    hidden.discard(named[-1])
                    out.setdefault("strips_back", []).append(named[-1])
                    continue
                if (f_mapped or f_exact) and features is not None:
                    # SHMESH-149: the try failed with the feature strips kept out - again without them (the washers'
                    # rows stay), and why is told
                    out["features_off"] = f"the quad mesher failed with the feature strips ({str(exc)[:160]})"
                    hidden.difference_update({int(t) for t in features.hide} - rings_in)
                    hold = dict(hold_plain)
                    f_exact.clear()
                    f_mapped.clear()
                    zip_rows.intersection_update(forced_rows)   # (exactly as without SHMESH-149)
                    continue
                no(f"the quad mesher failed ({str(exc)[:300]})")
                break
            tries += 1
            empty_f = [t for t in fset if not res["count"].get(t)] if (f_mapped or f_exact) else []
            if empty_f and features is not None:
                # SHMESH-149: the quad mesher left faces empty with the strips kept out - the route again without
                # them (the washers' rows stay), and why is told; never the part's quad mesh lost for a strip
                out["features_off"] = f"{len(empty_f)} face(s) left empty with the feature strips kept out"
                hidden.difference_update({int(t) for t in features.hide} - rings_in)
                hold = dict(hold_plain)
                f_exact.clear()
                f_mapped.clear()
                zip_rows.intersection_update(forced_rows)
                tries -= 1
                continue
            n_new = sum(int(res["count"].get(t, 0)) for t in fset if t not in strip_set)
            out["tries"].append([round(factor, 4), n_new, round(time.monotonic() - t0, 1)])
            off = abs(math.log(max(n_new, 1) / max(first_count, 1)))
            ratio = _size_ratio(res, [t for t in fset if t not in strip_set], face_size) if (aim and face_size) else 0.0
            if ratio > 0:
                # (SHMESH-139: aimed at the size asked - the median edge over its face's size)
                out["tries"][-1].append(round(ratio, 3))
                off = abs(math.log(ratio))
            # SHMESH-137: a try with too many elements past the user's longest edge loses to any without
            long_ = _long_share(res, fset, float(ceiling)) if (IN_MODEL_LONG_SHARE and ceiling) else 0.0
            over = long_ > IN_MODEL_LONG_SHARE
            if long_:
                out["tries"][-1].append(round(long_, 4))
            if best is None or (over, off) < best[0]:
                best = ((over, off), res)
                best_factor[0] = factor
            if ratio > 0:
                if over or IN_MODEL_AIM_BAND[0] <= ratio <= IN_MODEL_AIM_BAND[1]:
                    break
                factor /= ratio
                continue
            if over or IN_MODEL_BAND[0] * first_count <= n_new <= IN_MODEL_BAND[1] * first_count:
                break
            factor *= math.sqrt(max(n_new, 1) / max(first_count, 1))
        # SHMESH-124/127: the local repair - the faces left empty, folded or past the limits meshed again by
        # Frontal-Delaunay after the quad mesher (the rest as it made them), kept while the trouble falls
        repaired: list[dict] = []
        for _round in range(IN_MODEL_REPAIR_ROUNDS if IN_MODEL_REDO_PAST else 0):
            if best is None or time.monotonic() >= t_end:
                break
            cand = [t for t in fset if t not in hidden and t not in local and t not in crash]
            bad = {t: w for t, w in _offending(gmsh, best[1], cand).items() if not _seamed(gmsh, t)}
            for t in _long_faces(best[1], [t for t in fset if t not in local and t not in crash and t not in bad],
                                 face_size):
                # SHMESH-183: meshed again from its curves by Frontal-Delaunay - a strip loses its rows there
                bad[int(t)] = "long"
                f_mapped.pop(int(t), None)
                zip_rows.discard(int(t))
                out.setdefault("long_faces", []).append(int(t))
            if not bad:
                break
            t0 = time.monotonic()
            before = _trouble(gmsh, best[1], fset, face_size)
            res2 = None
            for _k in range(IN_MODEL_CRASH_MAX):
                try:
                    res2 = run(best_factor[0], set(bad), long_=True)
                    break
                except Exception as exc:  # noqa: BLE001 - the quad mesher's mesh stands
                    # (a face gmsh will not mesh this way - "Impossible to mesh periodic surface 5" - keeps the quad
                    # mesher's mesh; the others are repaired)
                    named = re.findall(r"(?:[Ss]urface|Face) (\d+)", str(exc)) or [_culprit(log)]
                    f_ = int(named[-1]) if named[-1] is not None else None
                    if f_ is None or f_ not in bad or time.monotonic() >= t_end:
                        repaired.append({"faces": len(bad), "why": str(exc)[:200] or type(exc).__name__})
                        break
                    bad.pop(f_)
                    if not bad:
                        repaired.append({"faces": 0, "why": str(exc)[:200] or type(exc).__name__})
                        break
                    if IN_MODEL_REPAIR_REFUSALS is not None and _k + 1 >= IN_MODEL_REPAIR_REFUSALS:
                        # SHMESH-148: each refusal costs a whole quad mesh again (a pan: six, one face each, 36 s, and
                        # no repair made) - after IN_MODEL_REPAIR_REFUSALS the quad mesher's mesh stands
                        repaired.append({"faces": len(bad), "why": f"refused {_k + 1} times: {str(exc)[:160]}"})
                        break
            if res2 is None:
                break
            after = _trouble(gmsh, res2, fset, face_size)
            step = {"faces": len(bad), "kinds": dict(Counter(bad.values())), "trouble_before": before,
                    "trouble_after": after, "seconds": round(time.monotonic() - t0, 1)}
            repaired.append(step)
            fold_m = _in_model_measure(gmsh, best[1], list(bad), set())["folded"] if after >= before else {}
            tri_f = {int(t) for t, (k, n) in fold_m.items() if k >= IN_MODEL_TRI_FOLD_SHARE * max(int(n), 1)}
            if after >= before and IN_MODEL_REPAIR_TRI and tri_f and time.monotonic() < t_end:
                # SHMESH-133: no better as quads - the faces badly folded as triangles, the others as quads
                step["tri_faces"] = len(tri_f)
                try:
                    res3 = run(best_factor[0], set(bad), tri=tri_f, long_=True)
                    after3 = _trouble(gmsh, res3, fset, face_size)
                    step["as_triangles"] = after3
                    if after3 < before:
                        res2, after = res3, after3
                except Exception as exc:  # noqa: BLE001 - the quad mesher's mesh stands
                    step["as_triangles"] = str(exc)[:120] or type(exc).__name__
            if after >= before:
                break
            best = (best[0], res2)
            local |= set(bad)
            step["kept"] = True
        if best is None and not out["why"]:
            no("no time left for the quad mesher")
        if best is not None and best[1].get("strips"):
            out["strips_meshed"] = len(best[1]["strips"])
        if best is not None and best[1].get("strip_why"):
            out["strips_not_meshed"] = {str(k): v for k, v in best[1]["strip_why"].items()}
        if best is not None and best[1].get("zipped"):
            out["rows_zipped"] = len(best[1]["zipped"])
        if best is not None and best[1].get("zip_why"):
            out["rows_not_zipped"] = {str(k): v for k, v in best[1]["zip_why"].items()}
        if repaired:
            out["repaired"] = repaired
            if any(r.get("kept") for r in repaired):
                out["redo_past"] = {"faces": sum(r["faces"] for r in repaired if r.get("kept")), "kept": True}
    finally:
        try:
            os.remove(log)
        except OSError:
            pass
    if crash:
        out["crash_faces"] = len(crash)
    if topo[0] != IN_MODEL_TOPO:
        out["topology_optimisation"] = {IN_MODEL_TOPO_LIGHT: "no cavity remeshing", _TOPO_OFF: "face patterns only"}.get(
            topo[0], "off")
    if local:
        out["small_faces"] = len(local)
    if best is None:
        return out
    res = best[1]
    if IN_MODEL_SETTLE:
        try:
            out["settled"] = _in_model_settle(gmsh, res, [t for t in fset if t not in hidden and t not in local
                                                          and t not in crash],
                                              t_end + JUDGE_GRACE_S)
        except Exception as exc:  # noqa: BLE001 - measures and moves only: the mesher's places stand
            no(f"its nodes could not be settled ({type(exc).__name__})")
    if IN_MODEL_UNTANGLE:
        try:
            # SHMESH-159: folds mended in place, every face (strips and faces closed on themselves too)
            unt = _untangle(gmsh, res, [t for t in fset if res["count"].get(t)], t_end + JUDGE_GRACE_S)
            if unt.get("folded_before"):
                out["untangled"] = unt
        except Exception as exc:  # noqa: BLE001 - moves and swaps only: the mesh as made stands
            out["untangled"] = {"why": f"{type(exc).__name__}: {str(exc)[:80]}"}
    empty = [t for t in fset if not res["count"].get(t)]
    if empty:
        no("a face came out with no elements")
        return out
    off_c = 0
    for c, k in hold.items():
        if int(c) in soft:
            continue        # (SHMESH-125: a rim's count is asked, not held: the quad mesher may change it)
        got = res["ents"].get((1, int(c)))
        n_ = int(sum(len(x) for x in got[4])) if got else 0
        if n_ not in (int(k), int(k) - int(k) % 2, int(k) + int(k) % 2):
            off_c += 1      # (SHMESH-127: told, not refused - a washer whose circle changed keeps gmsh's annulus)
    if off_c:
        out["curves_off"] = off_c
    first_poor, first_folded = 0, 0
    node_tags, coords, _p = gmsh.model.mesh.getNodes()
    X0 = dict(zip(np.asarray(node_tags, dtype=np.int64).tolist(), np.asarray(coords, dtype=float).reshape(-1, 3),
                  strict=True))
    for t in fset:
        types, _et, conns = gmsh.model.mesh.getElements(2, t)
        q0 = [c for ty, cc in zip(types, conns, strict=True) if int(ty) == 3
              for c in np.asarray(cc, dtype=np.int64).reshape(-1, 4).tolist()]
        if q0:
            P = np.asarray([[X0[v] for v in q] for q in q0], dtype=float)
            nt0, _x0, np0 = gmsh.model.mesh.getNodes(2, t)
            uv0 = (dict(zip(np.asarray(nt0, dtype=np.int64).tolist(), np.asarray(np0, dtype=float).reshape(-1, 2).tolist(),
                            strict=True)) if len(np0) == 2 * len(nt0) else {})
            N = _quad_normals(gmsh, t, [tuple(q) for q in q0], X0, uv0)
            own = np.cross(P[:, 2] - P[:, 0], P[:, 3] - P[:, 1])
            side = float(np.sign(np.sum(np.einsum("ij,ij->i", own, N))) or 1.0)
            J0 = _jacs(P, side * N)
            first_poor += int((J0 < POOR_JACOBIAN).sum())
            first_folded += int((J0 < IN_MODEL_MIN_JAC).sum())
    m = _in_model_measure(gmsh, res, fset, set())
    out["measures"] = m
    out["first"] = {"elements": int(first_count), "poor": first_poor, "folded": first_folded}
    m["folded_quads"] = sum(int(v[0]) for v in m["folded"].values())
    # (SHMESH-127: folded and poor quads left are told, not refused: the steps after it mend or split them, and the
    # delivered mesh is checked whole - shell_adapter)
    # in: the model's whole mesh replaced by the forked process's, entity by entity (the same tags)
    _put_ents(gmsh, res["ents"])
    if features is not None:
        out["strips_made"] = len({int(t) for t in res.get("zipped") or []} & set(f_mapped))   # (SHMESH-149)
    out["kept"] = len(fset)
    out["faces"] = list(fset)
    out["biggest_faces"] = sorted(([int(t), int(res["count"].get(t, 0))] for t in fset), key=lambda x: -x[1])[:4]
    return out


__all__ = ["CLEAN_FREE", "IN_MODEL", "REGION", "even_curves", "remesh", "remesh_region", "whole_model"]


def perforated_share(gmsh, faces: list[int], size: dict[int, float]) -> float:
    """SHMESH-135: the share of the faces' area in faces that stand aside for their holes (narrow, many holes)."""
    if not IN_MODEL_ASIDE or not IN_MODEL_ASIDE_LOOPS:
        return 0.0
    total = sum(float(gmsh.model.occ.getMass(2, int(t))) for t in faces)
    if total <= 0:
        return 0.0
    perf = _aside_faces(gmsh, list(faces), set(), size)
    return sum(float(gmsh.model.occ.getMass(2, int(t))) for t in perf) / total
