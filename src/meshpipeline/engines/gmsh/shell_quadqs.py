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

import math
import os
import pickle
import select
import signal
import tempfile
import time
from collections import defaultdict

import numpy as np

#: SHMESH-110: free faces meshed again as quasi-structured quads. OFF until it is a net gain: on six public sheet
#: parts (2 Dec) it took the irregular inside nodes 20.9 -> 18.9% on a flanged pan, 21.6 -> 21.2% on a hat rail,
#: 19.3 -> 20.0% on a beaded panel and left three others as they were, for 5% to 60% more seconds; with gmsh's
#: cavity remeshing (QQS_TOPO None, not the same mesh every time) a slotted bracket went 10.6 -> 2.2%
CLEAN_FREE = False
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


def _smooth(gmsh, t: int, X: np.ndarray, lq: list, nb_: int, rounds: int, hold: set | None = None) -> None:
    """The inside nodes (X[nb_:]) evened in place: each moved to the middle of the nodes it shares an edge with, back
    onto the face, only where the worst of its quads is no worse after (a plain average folds quads in a concave
    corner)."""
    Q = np.asarray(lq, dtype=np.int64)
    N = _normals(gmsh, t, X[Q].mean(axis=1))
    nbr: dict[int, set[int]] = defaultdict(set)
    quads_of: dict[int, list[int]] = defaultdict(list)
    for k, q in enumerate(lq):
        for i in range(4):
            nbr[q[i]].update((q[(i + 1) % 4], q[(i - 1) % 4]))
            quads_of[q[i]].append(k)
    ins = np.asarray([i for i in range(nb_, len(X)) if i not in (hold or set())], dtype=np.int64)
    if not len(ins):
        return
    lists = [np.asarray(sorted(nbr[i]), dtype=np.int64) for i in ins]
    ks = [np.asarray(quads_of[i], dtype=np.int64) for i in ins]
    for _r in range(rounds):
        Y = np.array([X[ls].mean(axis=0) for ls in lists])
        on, _uv = gmsh.model.getClosestPoint(2, t, Y.ravel().tolist())
        Y = np.asarray(on, dtype=float).reshape(-1, 3)
        moved = 0
        for j, i in enumerate(ins):
            kk = ks[j]
            before = float(_jacs(X[Q[kk]], N[kk]).min())
            old = X[i].copy()
            X[i] = Y[j]
            if float(_jacs(X[Q[kk]], N[kk]).min()) < before:
                X[i] = old
            else:
                moved += 1
        if not moved:
            break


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
        chunks = []
        stop = time.monotonic() + left
        try:
            while True:
                wait = stop - time.monotonic()
                if wait <= 0:
                    raise TimeoutError
                ready, _w, _x = select.select([r_fd], [], [], wait)
                if not ready:
                    continue
                b = os.read(r_fd, 1 << 20)
                if not b:
                    break
                chunks.append(b)
        except TimeoutError:
            os.kill(pid, signal.SIGKILL)
            raise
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


__all__ = ["CLEAN_FREE", "even_curves", "remesh"]
