# Responsibility: Local mends of the wall surface where a volume fill cannot start (LAD-cfd-tmp61): a body on the ground
# whose wall keeps faces lying in the floor plane (contact the floor already covers, or a fold onto it), mended before
# the layers and the cubes are built and again at the places a last-rung fill names.
# Owns: which wall triangles are taken out at such a spot, the box's floor laid again round the changed contact, and the
# record of what changed (counts, where, how far).
# Also (LAD-cfd-tmp76): a wall triangle with no area, or folded flat onto its neighbour (the pair every volume filler
# stops on), mended where it is - its long edge flipped, or its shortest edge closed.
# Boundaries: the floor mend never moves a wall point and takes out only triangles lying in the floor plane; the floor
# is laid by engines/bodyfit/wrap_floor.box_round_wall. The fold mend moves a point only by closing an edge shorter than
# FOLD_MOVE_MAX_SHARE of the wall cell, never a point in the floor. Leaves the files as they were when a mend cannot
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
    folds = fold_mend(ws, spec)
    if folds.get("changed"):
        return {**folds, "spots": int(folds.get("mended") or 0), "triangles_taken_out": int(folds.get("taken_out") or 0)}
    return {"rule": RULE, "changed": False, "spots": 0, "why": got.get("why") or "nothing at the named places to mend"}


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
#: the definitions the wall stage counts by (WALL-tmp37): two triangles on one edge are FOLDED FLAT when their normals
#: are within FOLD_DEG of opposite; a triangle is a SLIVER when its quality (4 sqrt 3 x area over the sum of its edges
#: squared: 1 equilateral) is under SLIVER_QUALITY, or its area under SLIVER_AREA_SHARE of the wall cell squared
FOLD_DEG = 1.0
FOLD_COS = float(np.cos(np.radians(180.0 - FOLD_DEG)))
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
    """Per triangle: 4 sqrt 3 x area over the sum of its edges squared (1 equilateral, 0 no area)."""
    _n, A = _normals(V, T)
    L2 = sum(np.einsum("ij,ij->i", d, d) for d in (V[T[:, (k + 1) % 3]] - V[T[:, k]] for k in range(3)))
    return 4.0 * np.sqrt(3.0) * A / np.maximum(L2, 1e-300)


def _flat(V: np.ndarray, T: np.ndarray, cell_mm: float = 0.0) -> np.ndarray:
    """Per triangle: a sliver (WALL-tmp37's definition, SLIVER_QUALITY / SLIVER_AREA_SHARE)."""
    if not len(T):
        return np.zeros(0, bool)
    _n, A = _normals(V, T)
    return (quality(V, T) < SLIVER_QUALITY) | (A < SLIVER_AREA_SHARE * float(cell_mm) ** 2)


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
    fold = np.einsum("ij,ij->i", n[a], n[b]) < FOLD_COS
    return E[fold], a[fold], b[fold]


def bad_triangles(V: np.ndarray, T: np.ndarray, cell_mm: float = 0.0) -> np.ndarray:
    """LAD-cfd-tmp76: the triangles to mend - slivers, and the worse of each pair folded flat onto each other."""
    bad = _flat(V, T, cell_mm)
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
    return int(_flat(V, sub, cell_mm).sum()) + int((np.einsum("ij,ij->i", n[a], n[b]) < FOLD_COS).sum())


def _better(V0, T0, V1, T1, verts, before_n: np.ndarray, cell_mm: float) -> bool:
    """A change round the corners `verts` is kept when the triangles there have fewer slivers and folded pairs than
    before, and every one with area still faces the way the patch faced (`before_n`: no triangle turned over)."""
    r1 = _ring(T1, verts)
    if len(r1):
        sub = T1[r1]
        n, _A = _normals(V1, sub)
        ok = ~_flat(V1, sub, cell_mm)
        if (n[ok] @ before_n <= 0.0).any():
            return False
    return _bad_count(V1, T1, r1, cell_mm) < _bad_count(V0, T0, _ring(T0, verts), cell_mm)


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
    cell = float(spec.get("wall_m") or 0.0) * 1000.0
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
    flips = closes = 0
    moved_max = 0.0
    taken = 0
    for _ in range(FOLD_PASSES):
        bad = bad_triangles(V, T, cell)
        if not len(bad):
            break
        changed = False
        for t in bad:
            # (indices shift when an edge is closed: the pass ends there and the next pass reads the wall again)
            E2 = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
            edges: dict = {}
            for i, (x, y) in enumerate(E2.tolist()):
                edges.setdefault((x, y), []).append(i % len(T))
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
                    T = got[0]
                    flips += 1
                    changed = done = True
                    break
            if done:
                continue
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
    out.update(flipped=flips, closed=closes, taken_out=taken, moved_max_mm=round(moved_max, 4),
               left=int(len(left)), mended=int(flips + closes))
    if left.size:
        out["left_at_mm"] = V[T[left]].mean(axis=1)[:8].round(2).tolist()
    if flips or closes:
        BM._write_stl(ws / BM.SURFACE_STL, V[T])
        out["changed"] = True
    else:
        out["changed"] = False
    return out


__all__ = ["FLOOR_TOL", "FOLD_COS", "FOLD_DEG", "FOLD_MEND", "FOLD_MOVE_MAX_MM", "RULE", "RULE_FOLD", "SLIVER_AREA_SHARE",
           "SLIVER_QUALITY", "bad_triangles", "floor_contact", "fold_mend", "fold_words", "folded_pairs", "mend", "quality"]
