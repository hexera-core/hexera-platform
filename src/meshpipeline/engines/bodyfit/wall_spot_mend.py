# Responsibility: Local mends of the wall surface where a volume fill cannot start (LAD-cfd-tmp61): a body on the ground
# whose wall keeps faces lying in the floor plane (contact the floor already covers, or a fold onto it), mended before
# the layers and the cubes are built and again at the places a last-rung fill names.
# Owns: which wall triangles are taken out at such a spot, the box's floor laid again round the changed contact, and the
# record of what changed (counts, where, how far).
# Also (LAD-cfd-tmp76): a wall triangle with no area, or folded flat onto its neighbour (the pair every volume filler
# stops on), mended where it is - its long edge flipped, or its shortest edge closed.
# Boundaries: the floor mend never moves a wall point and takes out only triangles lying in the floor plane; the floor
# is laid by engines/bodyfit/wrap_floor.box_round_wall. The fold mend moves a point only by closing an edge shorter than
# FOLD_MOVE_MAX_MM, never a point in the floor. Leaves the files as they were when a mend cannot
# finish.
# Collaborates with: engines/bodyfit/runner.py (floor_contact before the core), engines/bodyfit/last_rung.py (mend).
from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np

RULE = "LAD-cfd-tmp61"
#: a point lies in the floor when it is this share of the wall's span from it (the floor code's own tolerance)
FLOOR_TOL = 1e-6


def _floor_rows(V: np.ndarray, T: np.ndarray, spec: dict) -> np.ndarray:
    """The wall triangles (rows of T) with all three corners in the floor plane."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    fl = BM.floor_mm(spec)
    if fl is None or not len(T):
        return np.zeros(0, np.int64)
    ax, at, _up = fl
    span = float(np.ptp(V, axis=0).max()) or 1.0
    on = np.abs(V[:, ax] - float(np.float32(at))) <= FLOOR_TOL * span
    return np.flatnonzero(on[T].all(axis=1))


def floor_contact(ws: Path, spec: dict) -> dict:
    """LAD-cfd-tmp61: a grounded wall's triangles lying in the floor plane are taken out (no fluid lies on either side of
    a wall face in the floor: it is contact, or a fold onto the floor that the floor's own mesh already covers), and the
    box's floor is laid again round the changed contact. Returns the record ({} when nothing lies in the floor)."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    if not spec.get("ground") or spec.get("wrapped") or not (ws / BM.SURFACE_STL).exists():
        # (a wrapped wall's floor contact is the wrap's own floor cut, closed by its caps: never touched here)
        return {}
    V, T = BM._read_wall(ws)
    rows = _floor_rows(V, T, spec)
    if not len(rows):
        return {}
    out: dict = {"rule": RULE, "triangles_taken_out": int(len(rows)),
                 "at_mm": V[T[rows]].mean(axis=1)[:8].round(3).tolist()}
    keep = np.ones(len(T), bool)
    keep[rows] = False
    stash = ws / "_floor_mend"
    shutil.rmtree(stash, ignore_errors=True)
    stash.mkdir()
    had_box = (ws / BM.BOX_FILE).exists()
    for name in (BM.SURFACE_STL, BM.BOX_FILE):
        if (ws / name).exists():
            shutil.copy2(ws / name, stash / name)
    try:
        BM._write_stl(ws / BM.SURFACE_STL, V[T[keep]])
        if had_box:
            from meshpipeline.engines.bodyfit.wrap_floor import box_round_wall
            rec: dict = {}
            rc = box_round_wall(ws, spec, rec)
            if rc:
                raise ValueError(str(rec.get("why") or "the floor could not be laid again"))
        out["changed"] = True
    except Exception as exc:  # noqa: BLE001 - a mend that cannot finish leaves the wall and its box as they were
        for name in (BM.SURFACE_STL, BM.BOX_FILE):
            if (stash / name).exists():
                shutil.copy2(stash / name, ws / name)
        out.update(changed=False, why=str(exc)[:200])
    finally:
        shutil.rmtree(stash, ignore_errors=True)
    return out


def mend(ws: Path, spec: dict, points_mm: list) -> dict:
    """LAD-cfd-tmp61 at the places a last-rung fill named (`points_mm`): the floor contact mended when the wall has
    faces lying in the floor (then LAD-cfd-tmp76's fold mend). {"changed": bool, "spots": n, "moved_max_mm": ..., ...}:
    "changed" False when there was nothing this mend can change (the same fill is then not run again)."""
    got = floor_contact(ws, spec)
    if got.get("changed"):
        return {**got, "spots": max(1, len(points_mm or [])), "moved_max_mm": 0.0}
    wedge = floor_wedge(ws, spec, points_mm)
    if wedge.get("changed"):
        return {**wedge, "spots": int(wedge.get("spots") or 1), "triangles_taken_out": int(wedge.get("taken_out") or 0)}
    folds = fold_mend(ws, spec)
    if folds.get("changed"):
        return {**folds, "spots": int(folds.get("mended") or 0), "triangles_taken_out": int(folds.get("taken_out") or 0)}
    return {"rule": RULE, "changed": False, "spots": 0, "why": got.get("why") or "nothing at the named places to mend"}


#: FLOOR-1, A WRAPPED WALL THAT MEETS THE FLOOR AT A GRAZING ANGLE IS MENDED THERE: where a wrapped body touches the
#: ground (a wheel, a fin tip) the floor cut leaves the wall leaving the floor at a few degrees - the fill makes cells of
#: no thickness in that wedge (b001_070, a truck: HXT stopped at the contact, Delaunay's tetrahedra there had negative
#: volume; b001_060 the same with points left out). Near the places the fill or checkMesh named, each wall point next to
#: the contact that rises less than tan(FLOOR_WEDGE_DEG) of its edge to it is laid in the floor (the contact patch made
#: that much wider, as a tyre's contact patch is drawn), ring by ring, at most FLOOR_WEDGE_RINGS rings and never more
#: than FLOOR_WEDGE_MAX_MM above the floor; triangles then lying in the floor are contact and taken out; the box's floor
#: is laid again round the new contact. Kept only when every changed triangle keeps its area and its facing and the
#: contact stays simple loops; otherwise the wall is left as it was.
RULE_WEDGE = "FLOOR-1"
FLOOR_WEDGE_DEG = 12.0
FLOOR_WEDGE_RINGS = 4
#: the named places' reach: wall points this many local edges from a named place (and within FLOOR_REACH_MM)
FLOOR_REACH_EDGES = 6.0
#: a named place counts as at the contact when it is within this many local edges of the floor
FLOOR_NEAR_EDGES = 3.0


def floor_wedge(ws: Path, spec: dict, points_mm) -> dict:
    """FLOOR-1 on a wrapped wall on the ground at the named places (mm). {} when it does not apply."""
    from scipy.spatial import cKDTree

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit.hexcore_band import boundary_edges, chain_loops
    fl = BM.floor_mm(spec)
    pts = np.asarray(points_mm or [], float).reshape(-1, 3)
    if fl is None or not spec.get("wrapped") or not len(pts) or not (ws / BM.SURFACE_STL).exists():
        return {}
    ax, at, up = fl
    V, T = BM._read_wall(ws)
    at32 = float(np.float32(at))
    span = float(np.ptp(V, axis=0).max()) or 1.0
    h = (V[:, ax] - at32) * up
    on = np.abs(h) <= FLOOR_TOL * span
    if not on.any():
        return {}
    E = np.unique(np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1), axis=0)
    elen = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1)
    edge = np.full(len(V), np.inf)
    np.minimum.at(edge, E[:, 0], elen)
    np.minimum.at(edge, E[:, 1], elen)
    edge = np.where(np.isfinite(edge), edge, float(np.median(elen)))
    # the named places at the contact: near the floor, near a floor point
    tree = cKDTree(V)
    d, vi = tree.query(pts)
    near = np.abs((pts[:, ax] - at32) * up) <= FLOOR_NEAR_EDGES * edge[vi]
    if not near.any():
        return {"rule": RULE_WEDGE, "changed": False, "why": "no named place at the floor contact"}
    region = np.zeros(len(V), bool)
    for p, k in zip(pts[near], vi[near]):
        region[tree.query_ball_point(p, FLOOR_REACH_EDGES * float(edge[k]))] = True
    tan = float(np.tan(np.radians(FLOOR_WEDGE_DEG)))
    V2 = V.copy()
    laid = np.zeros(len(V), bool)
    flat = on.copy()
    for _ in range(FLOOR_WEDGE_RINGS):
        a, b = E[:, 0], E[:, 1]
        # an edge from a floor point to a point above it, in the region
        rise = np.zeros(len(V), bool)
        for x, y in ((a, b), (b, a)):
            sel = flat[x] & ~flat[y] & region[y]
            dx = V2[y[sel]] - V2[x[sel]]
            run = np.sqrt(np.maximum((dx ** 2).sum(axis=1) - dx[:, ax] ** 2, 0.0))
            hy = (V2[y[sel], ax] - at32) * up
            low = (hy > 0) & (hy <= tan * run)
            rise[y[sel][low]] = True
        if not rise.any():
            break
        V2[rise, ax] = at32
        laid |= rise
        flat |= rise
    if not laid.any():
        return {"rule": RULE_WEDGE, "changed": False, "why": "the wall leaves the floor steeply at the named places"}
    in_floor = flat[T].all(axis=1)
    keep = ~in_floor
    T2 = T[keep]
    # every kept triangle keeps its area and its facing
    def _n(X, F):
        return np.cross(X[F[:, 1]] - X[F[:, 0]], X[F[:, 2]] - X[F[:, 0]])
    n0, n1 = _n(V, T2), _n(V2, T2)
    a0, a1 = np.linalg.norm(n0, axis=1), np.linalg.norm(n1, axis=1)
    touched = laid[T2].any(axis=1)
    bad = touched & ((a1 <= 1e-6 * np.maximum(a0, 1e-300)) | ((n0 * n1).sum(axis=1) <= 0.0))
    out: dict = {"rule": RULE_WEDGE, "laid": int(laid.sum()), "taken_out": int(in_floor.sum()),
                 "moved_max_mm": round(float(np.abs(V2[laid, ax] - V[laid, ax]).max()), 5),
                 "at_mm": pts[near][:8].round(3).tolist(), "spots": int(near.sum())}
    if bad.any():
        return {**out, "changed": False, "why": f"{int(bad.sum())} wall triangles would fold or lose their area"}
    try:
        chain_loops(boundary_edges(T2))
    except ValueError:
        return {**out, "changed": False, "why": "the widened contact would not be simple loops"}
    stash = ws / "_floor_wedge"
    shutil.rmtree(stash, ignore_errors=True)
    stash.mkdir()
    for name in (BM.SURFACE_STL, BM.BOX_FILE):
        if (ws / name).exists():
            shutil.copy2(ws / name, stash / name)
    try:
        BM._write_stl(ws / BM.SURFACE_STL, V2[T2])
        from meshpipeline.engines.bodyfit.wrap_floor import box_round_wall
        rec: dict = {}
        if box_round_wall(ws, spec, rec):
            raise ValueError(str(rec.get("why") or "the floor could not be laid again"))
        out["changed"] = True
    except Exception as exc:  # noqa: BLE001 - a mend that cannot finish leaves the wall and its box as they were
        for name in (BM.SURFACE_STL, BM.BOX_FILE):
            if (stash / name).exists():
                shutil.copy2(stash / name, ws / name)
        out.update(changed=False, why=str(exc)[:200])
    finally:
        shutil.rmtree(stash, ignore_errors=True)
    return out


#: LAD-cfd-tmp76, A FOLDED OR FLAT WALL TRIANGLE IS MENDED WHERE IT IS: two wall triangles on one edge folded flat onto
#: each other, or a triangle with no area (its corners on one line), stop every volume filler on the whole wall ("two
#: exactly self-intersecting facets", "a segment and a facet intersect") - one such spot cost the vehicle every route,
#: the bare wall's too (5 Dec: 7 spots, 6 on one flat ring face where the wall was stitched). Each is mended where it
#: is, before the layers and the cubes: a flat triangle's long edge flipped (its middle corner then splits the
#: neighbour across it - nothing moves), else its shortest edge closed when that is under FOLD_MOVE_MAX_MM. A change is
#: kept only when the triangles round it come out with area and unfolded; a spot it cannot mend is left and said. The
#: wall stage is the first net (it makes none, WALL-tmp37); this is the second, and never ends a route.
RULE_FOLD = "LAD-cfd-tmp76"
FOLD_MEND = True
#: the definitions the wall stage counts by (WALL-tmp37, cad/alpha_wrap/folds.py - the same numbers, so both nets
#: agree): a FLAT FOLD is an edge whose two triangles' unit normals have n1.n2 <= -cos(FOLD_DEG); a SLIVER (the wall's
#: "needle") has quality 2 r_in / R_circ under SLIVER_QUALITY, or area under SLIVER_AREA_SHARE x the wall's median
#: edge squared
FOLD_DEG = 5.0
FOLD_COS = -float(np.cos(np.radians(FOLD_DEG)))
SLIVER_QUALITY = 1e-3
SLIVER_AREA_SHARE = 1e-6
#: an edge may be closed (one point moved onto the other) only when shorter than this
FOLD_MOVE_MAX_MM = 0.1
FOLD_PASSES = 12


def _normals(V: np.ndarray, T: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    N = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    A = np.linalg.norm(N, axis=1)
    return N / np.maximum(A, 1e-300)[:, None], A / 2.0


def quality(V: np.ndarray, T: np.ndarray) -> np.ndarray:
    """Per triangle 2 r_in / R_circ (1 equilateral, 0 no area) - the wall stage's measure (alpha_wrap.mesh_ops)."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import quality as q
    return q(np.asarray(V, np.float64), np.asarray(T, np.int64))


def median_edge(V: np.ndarray, T: np.ndarray) -> float:
    """The wall's median edge (mm): the length a sliver's area is measured against."""
    P = np.asarray(V, np.float64)[np.asarray(T, np.int64)]
    return max(float(np.median(np.linalg.norm(P - np.roll(P, 1, axis=1), axis=2))), 1e-300) if len(P) else 0.0


def _flat(V: np.ndarray, T: np.ndarray, h: float = 0.0) -> np.ndarray:
    """Per triangle: a sliver (WALL-tmp37's needle), `h` the wall's median edge."""
    if not len(T):
        return np.zeros(0, bool)
    _n, A = _normals(V, T)
    return (quality(V, T) < SLIVER_QUALITY) | (A < SLIVER_AREA_SHARE * float(h) ** 2)


def _edge_pairs(T: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(edges (m,2) sorted, first triangle, second triangle) of every edge two triangles share."""
    E = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    tid = np.tile(np.arange(len(T)), 3)
    o = np.lexsort((E[:, 1], E[:, 0]))
    E, tid = E[o], tid[o]
    k = np.flatnonzero(np.all(E[1:] == E[:-1], axis=1))
    return E[k], tid[k], tid[k + 1]


def folded_pairs(V: np.ndarray, T: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """LAD-cfd-tmp76: (edges, first triangle, second triangle) of every pair folded flat (WALL-tmp37's definition)."""
    n, _A = _normals(V, T)
    E, a, b = _edge_pairs(T)
    fold = np.einsum("ij,ij->i", n[a], n[b]) <= FOLD_COS
    return E[fold], a[fold], b[fold]


def bad_triangles(V: np.ndarray, T: np.ndarray, h: float | None = None) -> np.ndarray:
    """LAD-cfd-tmp76: the triangles to mend - slivers, and the worse of each pair folded flat onto each other."""
    bad = _flat(V, T, median_edge(V, T) if h is None else h)
    _E, a, b = folded_pairs(V, T)
    q = quality(V, T)
    bad[np.where(q[a] <= q[b], a, b)] = True
    return np.flatnonzero(bad)


def _ring(T: np.ndarray, verts) -> np.ndarray:
    return np.flatnonzero(np.isin(T, np.asarray(list(verts))).any(axis=1))


def _bad_count(V: np.ndarray, T: np.ndarray, rows: np.ndarray, cell_mm: float) -> int:
    """Slivers among `rows`, plus the pairs among them folded flat."""
    if not len(rows):
        return 0
    sub = T[rows]
    n, _A = _normals(V, sub)
    _E, a, b = _edge_pairs(sub)
    return int(_flat(V, sub, cell_mm).sum()) + int((np.einsum("ij,ij->i", n[a], n[b]) <= FOLD_COS).sum())


def _sharpest(V: np.ndarray, T: np.ndarray, rows: np.ndarray, cell_mm: float) -> float:
    """The smallest normals' cosine over the pairs among `rows` that are no fold and have no sliver (1.0: none)."""
    if not len(rows):
        return 1.0
    sub = T[rows]
    n, _A = _normals(V, sub)
    fl = _flat(V, sub, cell_mm)
    _E, a, b = _edge_pairs(sub)
    c = np.einsum("ij,ij->i", n[a], n[b])
    keep = (c > FOLD_COS) & ~fl[a] & ~fl[b]
    return float(c[keep].min()) if keep.any() else 1.0


def _better(V0, T0, V1, T1, verts, before_n: np.ndarray, cell_mm: float) -> bool:
    """A change round the corners `verts` is kept when the triangles there have fewer slivers and folded pairs than
    before, and no crease there comes out sharper than the sharpest one there before or a right angle, whichever is
    sharper (no triangle turned over against its neighbours). `before_n` is not read (kept for the callers)."""
    r0, r1 = _ring(T0, verts), _ring(T1, verts)
    if _bad_count(V1, T1, r1, cell_mm) >= _bad_count(V0, T0, r0, cell_mm):
        return False
    return _sharpest(V1, T1, r1, cell_mm) >= min(_sharpest(V0, T0, r0, cell_mm), 0.0)


def _flip(V: np.ndarray, T: np.ndarray, t: int, k: int, edges: dict) -> tuple[np.ndarray, set] | None:
    """The edge k of triangle t (corners k, k+1) flipped with the triangle across it: (new T, corners round) or None."""
    tri = T[t]
    a, b, c = int(tri[k]), int(tri[(k + 1) % 3]), int(tri[(k + 2) % 3])
    other = [u for u in edges.get((min(a, b), max(a, b)), ()) if u != t]
    if len(other) != 1:
        return None
    u = other[0]
    d = [int(x) for x in T[u] if x not in (a, b)]
    if len(d) != 1 or (min(c, d[0]), max(c, d[0])) in edges:
        return None
    d = d[0]
    T2 = T.copy()
    T2[t] = (a, d, c)        # (a,b,c) and (b,a,d) -> (a,d,c) and (b,c,d): every outer edge keeps its direction
    T2[u] = (b, c, d)
    return T2, {a, b, c, d}


def _close(V: np.ndarray, T: np.ndarray, t: int, edges: dict, longest_move: float,
           fixed: np.ndarray) -> tuple[np.ndarray, np.ndarray, set, float] | None:
    """The triangle t's shortest edge closed (one end moved onto the other; the two triangles on it taken out):
    (V, new T, corners round, moved mm) or None."""
    tri = T[t]
    L = [np.linalg.norm(V[tri[(k + 1) % 3]] - V[tri[k]]) for k in range(3)]
    k = int(np.argmin(L))
    if L[k] > longest_move:
        return None
    p, q = int(tri[k]), int(tri[(k + 1) % 3])
    on = edges.get((min(p, q), max(p, q)), ())
    if len(on) != 2:
        return None
    # the link condition: p and q share exactly the two corners across their edge (else the wall pinches)
    opp = {int(x) for s in on for x in T[s] if x not in (p, q)}
    ring_p = {int(x) for x in T[np.isin(T, [p]).any(axis=1)].ravel()} - {p}
    ring_q = {int(x) for x in T[np.isin(T, [q]).any(axis=1)].ravel()} - {q}
    if (ring_p & ring_q) != opp:
        return None
    for keep, go in ((p, q), (q, p)):
        if fixed[go]:
            continue
        T2 = np.delete(T, list(on), axis=0)
        T2 = np.where(T2 == go, keep, T2)
        return V, T2, ring_p | ring_q | {p, q}, float(np.linalg.norm(V[go] - V[keep]))
    return None


def _point_tri_dist(p: np.ndarray, A: np.ndarray, B: np.ndarray, C: np.ndarray) -> float:
    """The distance (mm) from point p to the nearest of the triangles (A[i], B[i], C[i]), sampled on each triangle's
    plane inside it and on its edges."""
    best = np.inf
    for a, b, c in zip(A, B, C, strict=True):
        n = np.cross(b - a, c - a)
        nn = float(np.dot(n, n))
        if nn > 0:
            q = p - np.dot(p - a, n) / nn * n
            v0, v1, v2 = b - a, c - a, q - a
            d00, d01, d11 = np.dot(v0, v0), np.dot(v0, v1), np.dot(v1, v1)
            d20, d21 = np.dot(v2, v0), np.dot(v2, v1)
            den = d00 * d11 - d01 * d01
            if den > 0:
                w1 = (d11 * d20 - d01 * d21) / den
                w2 = (d00 * d21 - d01 * d20) / den
                if w1 >= 0 and w2 >= 0 and w1 + w2 <= 1:
                    best = min(best, float(np.linalg.norm(p - q)))
                    continue
        for x, y in ((a, b), (b, c), (c, a)):
            e = y - x
            t = float(np.clip(np.dot(p - x, e) / max(float(np.dot(e, e)), 1e-300), 0.0, 1.0))
            best = min(best, float(np.linalg.norm(p - (x + t * e))))
    return best


def _remove(V: np.ndarray, T: np.ndarray, v: int, edges: dict, fixed: np.ndarray, cell_mm: float
            ) -> tuple[np.ndarray, set, float] | None:
    """The point v taken out and its ring laid again by the fan (from one ring corner) whose worst triangle is best:
    (new T, corners round, how far v lies from the new triangles) or None (the ring is not one loop, a fan edge is
    already an edge of the wall, or no fan has every triangle with area)."""
    if fixed[v]:
        return None
    rows = np.flatnonzero((T == v).any(axis=1))
    nxt: dict = {}
    for r in rows:
        t = [int(x) for x in T[r]]
        k = t.index(v)
        x, y = t[(k + 1) % 3], t[(k + 2) % 3]
        if x in nxt:
            return None
        nxt[x] = y
    start = next(iter(nxt))
    loop = [start]
    while len(loop) <= len(nxt):
        y = nxt.get(loop[-1])
        if y is None:
            return None
        if y == start:
            break
        loop.append(y)
    if len(loop) != len(nxt) or len(loop) < 3:
        return None
    k = len(loop)
    best = None
    for i in range(k):
        ring = loop[i:] + loop[:i]
        new = np.array([[ring[0], ring[j], ring[j + 1]] for j in range(1, k - 1)], np.int64)
        if any((min(ring[0], ring[j]), max(ring[0], ring[j])) in edges for j in range(2, k - 1)):
            continue
        if _flat(V, new, cell_mm).any():
            continue
        qmin = float(quality(V, new).min())
        if best is None or qmin > best[0]:
            best = (qmin, new)
    if best is None:
        return None
    new = best[1]
    dev = _point_tri_dist(V[v], V[new[:, 0]], V[new[:, 1]], V[new[:, 2]])
    T2 = np.vstack([np.delete(T, rows, axis=0), new])
    return T2, set(loop), dev


def fold_words(rec: dict) -> str:
    """LAD-cfd-tmp76's sentence: how many wall faces were mended, where (the first), how far anything moved, and what
    was left."""
    n = int(rec.get("mended") or 0)
    at = (rec.get("at_mm") or [[0.0, 0.0, 0.0]])[0]
    where = f"near ({at[0]:.0f}, {at[1]:.0f}, {at[2]:.0f}) mm"
    moved = float(rec.get("moved_max_mm") or 0.0)
    s = (f"{n} tiny wall face{'s' if n != 1 else ''} folded flat or with no area {'were' if n != 1 else 'was'} mended "
         f"where {'they were' if n != 1 else 'it was'} ({where}); "
         + ("no point of the wall moved." if moved <= 0 else f"no point of the wall moved more than {moved:.2f} mm."))
    left = int(rec.get("left") or 0)
    if left:
        la = (rec.get("left_at_mm") or [at])[0]
        s += (f" {left} could not be mended and stay{'s' if left == 1 else ''} as made "
              f"(near ({la[0]:.0f}, {la[1]:.0f}, {la[2]:.0f}) mm).")
    return s


def fold_mend(ws: Path, spec: dict) -> dict:
    """LAD-cfd-tmp76: the wall's flat and folded-flat triangles mended where they are (see RULE_FOLD), the wall file
    written again when anything changed. Returns the record ({} when the wall has none)."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    if not FOLD_MEND or not (ws / BM.SURFACE_STL).exists():
        return {}
    V, T = BM._read_wall(ws)
    cell = median_edge(V, T)                  # (WALL-tmp37: slivers by the median edge, fixed for the mend)
    bad0 = bad_triangles(V, T, cell)
    if not len(bad0):
        return {}
    out: dict = {"rule": RULE_FOLD, "found": int(len(bad0)),
                 "at_mm": V[T[bad0]].mean(axis=1)[:8].round(2).tolist()}
    fixed = np.zeros(len(V), bool)
    fl = BM.floor_mm(spec) if spec.get("ground") else None
    if fl is not None:
        span = float(np.ptp(V, axis=0).max()) or 1.0
        fixed = np.abs(V[:, fl[0]] - float(np.float32(fl[1]))) <= FLOOR_TOL * span
    flips = closes = removed = 0
    moved_max = 0.0
    taken = 0

    def edge_map(T: np.ndarray) -> dict:
        E2 = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
        m: dict = {}
        for i, (x, y) in enumerate(E2.tolist()):
            m.setdefault((x, y), []).append(i % len(T))
        return m

    def key(x: int, y: int) -> tuple[int, int]:
        return (min(x, y), max(x, y))

    for _ in range(FOLD_PASSES):
        bad = bad_triangles(V, T, cell)
        if not len(bad):
            break
        changed = False
        edges = edge_map(T)
        for t in bad:
            ring = _ring(T, T[t])
            nr, ar = _normals(V, T[ring])
            ok = ~_flat(V, T[ring], cell)
            before = (nr[ok] * ar[ok, None]).sum(axis=0) if ok.any() else (nr * ar[:, None]).sum(axis=0)
            before /= max(float(np.linalg.norm(before)), 1e-300)
            # a flip first (nothing moves): the triangle's edges longest first
            Ls = [float(np.linalg.norm(V[T[t][(k + 1) % 3]] - V[T[t][k]])) for k in range(3)]
            done = False
            for k in sorted(range(3), key=lambda j: -Ls[j]):
                got = _flip(V, T, int(t), k, edges)
                if got is not None and _better(V, T, V, got[0], got[1], before, cell):
                    a_, b_, c_ = (int(x) for x in (T[t][k], T[t][(k + 1) % 3], T[t][(k + 2) % 3]))
                    u = next(x for x in edges[key(a_, b_)] if x != t)
                    d_ = next(int(x) for x in T[u] if x not in (a_, b_))
                    T = got[0]
                    # the map follows the flip: ab goes, cd comes; bc moves to u, ad to t
                    del edges[key(a_, b_)]
                    edges[key(c_, d_)] = [int(t), int(u)]
                    edges[key(b_, c_)] = [u if x == t else x for x in edges[key(b_, c_)]]
                    edges[key(a_, d_)] = [t if x == u else x for x in edges[key(a_, d_)]]
                    flips += 1
                    changed = done = True
                    break
            if done:
                continue
            # then a corner taken out and its ring laid again, when it lies within FOLD_MOVE_MAX_MM of the new ring
            for v in sorted((int(x) for x in T[t]), key=lambda x: x):
                got = _remove(V, T, v, edges, fixed, cell)
                if got is not None and got[2] <= FOLD_MOVE_MAX_MM and _better(V, T, V, got[0], got[1], before, cell):
                    T = got[0]
                    removed += 1
                    taken += 2
                    moved_max = max(moved_max, got[2])
                    changed = done = True
                    break
            if done:
                break                                   # (rows moved: the next pass reads the wall again)
            c = _close(V, T, int(t), edges, FOLD_MOVE_MAX_MM, fixed)
            if c is not None and _better(V, T, c[0], c[1], c[2], before, cell):
                V, T = c[0], c[1]
                closes += 1
                taken += 2
                moved_max = max(moved_max, c[3])
                changed = True
                break
        if not changed:
            break
    left = bad_triangles(V, T, cell)
    out.update(flipped=flips, closed=closes, points_taken_out=removed, taken_out=taken,
               moved_max_mm=round(moved_max, 4), left=int(len(left)), mended=int(flips + closes + removed))
    if left.size:
        out["left_at_mm"] = V[T[left]].mean(axis=1)[:8].round(2).tolist()
    if flips or closes or removed:
        BM._write_stl(ws / BM.SURFACE_STL, V[T])
        out["changed"] = True
    else:
        out["changed"] = False
    return out


__all__ = ["FLOOR_TOL", "FOLD_COS", "FOLD_DEG", "FOLD_MEND", "FOLD_MOVE_MAX_MM", "RULE", "RULE_FOLD", "SLIVER_AREA_SHARE",
           "SLIVER_QUALITY", "bad_triangles", "median_edge", "floor_contact", "fold_mend", "fold_words", "folded_pairs", "mend", "quality"]
