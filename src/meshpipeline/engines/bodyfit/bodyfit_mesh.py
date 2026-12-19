# Responsibility: Mesh a closed CAD body in external flow with gmsh where the mesh is built (the mesh image): the closed-solid test and the wall surface on the CAD's own faces, then route A (gmsh prism layers + tetrahedra) or route B (plain tetrahedra, for snappyHexMesh to add the layers).
# Owns: the gmsh steps of the body-fitted route and their record (bodyfit_<stage>.json).
# Boundaries: one stage per process, so a gmsh crash costs only its stage; it reads the plan (bodyfit_spec.json) and decides nothing the plan did not. Numbers are millimetres inside gmsh (the lab's proven scale) and metres in every file it writes.
# Collaborates with: engines/bodyfit/runner.py (runs it, converts and checks the result), engines/bodyfit/plan.py (the plan it reads).
"""usage: python -m meshpipeline.engines.bodyfit.bodyfit_mesh <workspace> <surface|wrap|A|A2|P|B> [threads]

surface  import the CAD, test that it is closed solids, mesh the wall on its faces (sizes from the plan),
         every face's triangles turned outward -> bodyfit_surface.stl (mm); exit 3 when it is not closed
A        the wall surface + prism layers (gmsh boundary-layer extrusion, its height cut where the layer
         tops would meet) + tetrahedra to the far-field box -> bodyfit_A.msh (metres)
A2       route A with the layers thinned towards nothing near the places listed in bodyfit_collapse.json
         (where the last pass broke), the full stack everywhere else -> bodyfit_A2.msh (metres)
P        our own prism layers (engines/bodyfit/prism_layers: a stair-step where a node has no direction or no room)
         + tetrahedra filled from the stack's closed surface, stitched -> constant/polyMesh (metres)
B        the wall surface + tetrahedra, no layers -> bodyfit_B.msh (metres)
wrap     a file that is not one clean closed solid wrapped into one (cad/alpha_wrap, LAD-cfd-30) -> bodyfit_surface.stl
         (mm); exit 6 when no clean wall can be made
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from pathlib import Path

import numpy as np

from meshpipeline.engines.mesher_stage import note as note_stage

SURFACE_STL = "bodyfit_surface.stl"
NOT_CLOSED = 3
FAILED = 4
MM = 1000.0


#: the wall cannot be a tetrahedral mesh's boundary: an edge where two of its faces lie flat on each other (a zero-angle
#: edge), or an edge shared by more than two of its triangles (pieces of the body touching along a line or a face)
FOLDED = 5
#: LAD-cfd-30: the wrap stage could not make a clean wall of the file (its words in the stage record)
WRAP_REFUSED = 6
#: LAD-cfd-30: the wall points (mm) whose columns get no layers - the spots under the last round's bad cells
BARE_FILE = "bodyfit_bare.npy"
#: the wrap stage's work folder and the record it leaves
WRAP_DIR = "_wrap"
#: a fold: two wall triangles on one edge whose solid angle there is under this (degrees) - the faces lie on each other.
#: The lab's folded rocket (00043928) read 0.000 on all 131 such edges, the sharpest real edge on the board parts (a
#: turbine blade's trailing edge, 00021166) 0.997; HXT refuses only the exact zero ("exactly self-intersecting facets")
FOLD_DEG = 0.01
#: at most this many times the wall is meshed again with its smallest curved details coarser when its triangles make
#: the measured mesh bigger than the plan and its budget allowed (a 9 MB road vehicle, 00097247: 4.06 M wall
#: triangles from a 2.7 M-cell plan - 343 s for the wall alone, and the run's 100 minutes gone in the fill)
WALL_REFITS = 3
#: a refit coarsens from the wall's small edges as meshed (this percentile of its triangles' edge lengths) when they are
#: above the MeshSizeMin asked: the curves' own sizes, not MeshSizeMin, set the smallest triangles then, and raising a
#: MeshSizeMin that does not bind changes nothing (heat sink 00025560: 703,298 wall triangles after the first and the
#: second refit alike, 0.022 -> 0.045 -> 0.090 mm; only the third, to 0.18 mm, cut them, to 559,106)
SMALL_EDGE_PCT = 5.0


def small_edge(X: np.ndarray, T: np.ndarray) -> float:
    """The wall's small edge length: the SMALL_EDGE_PCT percentile of its triangles' edge lengths (model units);
    0.0 for no triangles."""
    if not len(T):
        return 0.0
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    return float(np.percentile(np.linalg.norm(X[E[:, 0]] - X[E[:, 1]], axis=1), SMALL_EDGE_PCT))


def _wall_mesh(gmsh, wall: list[int] | None) -> tuple[np.ndarray, np.ndarray]:
    """(points indexed by node tag, triangles as node tags) of the 2D mesh on `wall` (None = every surface)."""
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    X = np.zeros((int(tags.max()) + 1 if len(tags) else 1, 3))
    X[tags.astype(np.int64)] = xyz.reshape(-1, 3)
    tris = [np.asarray(gmsh.model.mesh.getElementsByType(2, s)[1], dtype=np.int64).reshape(-1, 3)
            for s in ([s for _, s in gmsh.model.getEntities(2)] if wall is None else wall)]
    return X, (np.vstack(tris) if tris else np.zeros((0, 3), np.int64))


#: PLAN-cfd-9 amended: the wall as meshed is refitted once its cells pass the plan's estimate and this many (the
#: old fixed aim) - or the plan's budget when that is smaller (a typed count). The 20 M cell aim sizes the PLAN;
#: a wall that overshoots a small plan is held near it, its sharp-edge bands kept (the refit stops at the finest
#: edge cell)
REFIT_AT = 4_000_000
#: PLAN-cfd-901 (engines/bodyfit/edge_sizing.RULE_SMOOTH): the wall's cells graded from its curves' cells; False = the
#: old wall (each face's cells jump from its curves' sizes to the wall cell)
SMOOTH_WALL = True


def wall_cells(spec: dict, triangles: int) -> int:
    """The plan's cell estimate with the wall as meshed: each wall triangle over the plan's count adds at least its
    prisms and the tetrahedron standing on its top (a lower bound - the finer fill round it is left out)."""
    from meshpipeline.engines.bodyfit import plan as P
    est = int(spec.get("estimated_cells") or 0)
    h, area = float(spec.get("wall_m") or 0.0), float(spec.get("wall_area_m2") or 0.0)
    if h <= 0 or area <= 0:
        return est
    # PLAN-cfd-10 + PLAN-cfd-902: the sharp edges' bands and the curved faces' finer cells are in the plan's count
    # (and its estimate) already; each triangle past them brings its prisms and the fill over it as the plan prices it
    fine = spec.get("fine_triangles")
    planned = area / (P.TRI_AREA_PER_H2 * h * h) + float(fine if fine is not None else spec.get("edge_triangles") or 0.0)
    each = int(spec.get("layers") or 0) + (P.FILL_PER_FINE_TRIANGLE if fine is not None else 1)
    return int(est + max(0.0, triangles - planned) * each)


#: WALL-tmp28: gmsh's verbosity while it meshes the wall: its information lines, one per curve and face meshed, are the
#: stage's progress ticks
SURFACE_VERBOSITY = 4


def _mesh_wall(gmsh, spec: dict, rec: dict, wall: list[int] | None) -> None:
    """The 2D mesh, fitted to the plan: when the wall's triangles (on `wall`, None = every surface) make the
    measured mesh (wall_cells) bigger than both the plan's estimate and its budget, the smallest size the curves may
    ask (MeshSizeMin) is made coarser - from that ask or the wall's small edges as meshed (small_edge), whichever is
    larger, by the overshoot's square root, between 2 and plan.MAX_COARSEN times, never past the wall cell - and the
    wall meshed again, at most WALL_REFITS times. The record says so."""
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    from meshpipeline.engines.bodyfit import plan as P
    h = float(spec["wall_m"]) * MM
    # PLAN-cfd-10: a refit coarsens the small curved details no further than the finest edge cell (never the edges)
    edge = ES.finest_edge(rec.get("edges"))
    top = min(h, edge) if edge else h
    hmin = float(gmsh.option.getNumber("Mesh.MeshSizeMin"))
    # PLAN-cfd-9 amended: held to the plan - its estimate, or REFIT_AT when the plan is smaller - never to the 20 M
    # aim itself (a marine propeller planned at 0.68 M cells meshed a wall of 0.2 mm curvature cells unrefitted
    # and came out at 54 M)
    allowed = max(int(spec.get("estimated_cells") or 0), min(int(spec.get("budget") or P.cell_aim()), REFIT_AT))
    crossed: int | None = None
    prev = hmin

    from meshpipeline.engines import determinism as det

    def generate() -> None:
        # every pass from the same seed (repeatable: engines/determinism.py), the first wall and each re-mesh alike
        gmsh.option.setNumber("Mesh.RandomSeed", int(det.GMSH_RANDOM_SEED))
        # WALL-tmp28: each curve and face gmsh meshes is a line on the stage's output ("[ 40%] Meshing surface 12 ...",
        # N of M as a share) - the stage's watcher reads them as progress; output only, the mesh is the same
        said = gmsh.option.getNumber("General.Verbosity")
        gmsh.option.setNumber("General.Verbosity", max(said, SURFACE_VERBOSITY))
        print(f"[surface] wall mesh pass {len(rec.get('wall_min_steps_mm') or []) + 1}", flush=True)
        try:
            gmsh.model.mesh.generate(2)
        finally:
            gmsh.option.setNumber("General.Verbosity", said)

    def count() -> int:
        if wall is None:
            return len(gmsh.model.mesh.getElementsByType(2)[0])
        return sum(len(gmsh.model.mesh.getElementsByType(2, s)[0]) for s in wall)

    for k in range(WALL_REFITS + 1):
        generate()
        n = count()
        if k and crossed is not None:
            c = len(wall_crossings(*_wall_mesh(gmsh, wall)))
            if c > crossed:
                # a re-mesh never hands on a wall worse than the one it replaced: back to the last size floor
                rec["wall_refit_undone"] = {"crossing_triangles": c, "before": crossed, "min_mm": round(hmin, 6)}
                hmin = prev
                gmsh.option.setNumber("Mesh.MeshSizeMin", hmin)
                gmsh.model.mesh.clear()
                generate()
                n = count()
                rec.update(wall_estimated_cells=wall_cells(spec, n), wall_refits=k - 1)
                break
        est = wall_cells(spec, n)
        rec.update(wall_estimated_cells=est, wall_refits=k)
        if est <= allowed or k == WALL_REFITS or hmin >= top * 0.999:
            break
        Xw, Tw = _wall_mesh(gmsh, wall)
        if crossed is None:
            crossed = len(wall_crossings(Xw, Tw))
        q = small_edge(Xw, Tw)
        rec.setdefault("wall_small_edges_mm", []).append(round(q, 6))
        new = min(top, max(hmin, q) * min(float(P.MAX_COARSEN), max(2.0, (est / allowed) ** 0.5)))
        rec.setdefault("wall_min_steps_mm", []).append([round(hmin, 6), round(new, 6), int(n)])
        prev, hmin = hmin, new
        gmsh.option.setNumber("Mesh.MeshSizeMin", hmin)
        gmsh.model.mesh.clear()
    if rec.get("wall_refits"):
        rec["wall_refit_words"] = (
            f"the small curved details of your part were meshed coarser (no wall cell under {hmin / MM * 1000:.3g} mm) "
            f"to keep the mesh near {P._cells(allowed)} cells")


#: candidate pairs past this: the search gives up (the wall is not judged; the record says so)
CROSS_PAIRS_MAX = 40_000_000
#: LAD-cfd-tmp8: wall_crossings also judges two triangles that share one corner (the far edge of either through the
#: other's inside) - the test the layer stack's filler surface already had (prism_layers.SHARED_CORNER_CROSSING) and
#: gmsh's fill applies. Without it a fold of three triangles round one corner passed the wrap's every check, and the
#: wrapped wall stopped the fill ("PLC Error: Two facets intersect") on every route and round with nothing the layers
#: could change (lab 4 Dec: a 17-piece vehicle, 3 triangles of 752,898, at most 1 mm across)
WALL_SHARED_CORNER = True
RULE_WALL_CROSS = "LAD-cfd-tmp8"


def _near_pairs(X: np.ndarray, T: np.ndarray, rec: dict | None = None) -> tuple[np.ndarray, np.ndarray] | None:
    """The wall triangles' candidate pairs (a, b) for a crossing: bounding spheres and boxes that meet, at most one
    corner shared (WALL_SHARED_CORNER); None when there are more than CROSS_PAIRS_MAX (said in rec)."""
    from scipy.spatial import cKDTree

    P3 = X[T]
    lo, hi = P3.min(axis=1), P3.max(axis=1)
    c = P3.mean(axis=1)
    r = np.linalg.norm(P3 - c[:, None, :], axis=2).max(axis=1)
    r0 = max(float(r[r > 0].min()) if (r > 0).any() else 1.0, 1e-300)
    level = np.floor(np.log2(np.maximum(r, r0) / r0)).astype(np.int64)
    classes = [np.where(level == v)[0] for v in np.unique(level)]
    trees = [cKDTree(c[i]) for i in classes]
    pa, pb, total = [], [], 0
    for x, (ia, ta) in enumerate(zip(classes, trees, strict=True)):
        ra = float(r[ia].max())
        for ib, tb in zip(classes[x:], trees[x:], strict=True):
            d = ra + float(r[ib].max())
            if ib is ia:
                q = ta.query_pairs(d, output_type="ndarray")
                a_, b_ = ia[q[:, 0]], ia[q[:, 1]]
            else:
                m = ta.sparse_distance_matrix(tb, d, output_type="ndarray")
                a_, b_ = ia[m["i"]], ib[m["j"]]
            total += len(a_)
            if total > CROSS_PAIRS_MAX:
                if rec is not None:
                    rec["crossing_check"] = f"skipped: over {CROSS_PAIRS_MAX} candidate pairs"
                return None
            # bounding spheres that meet, boxes that meet, at most one corner shared
            k = np.einsum("ij,ij->i", c[a_] - c[b_], c[a_] - c[b_]) <= (r[a_] + r[b_]) ** 2
            a_, b_ = a_[k], b_[k]
            k = np.all((lo[a_] <= hi[b_]) & (lo[b_] <= hi[a_]), axis=1)
            a_, b_ = a_[k], b_[k]
            Ta, Tb = T[a_], T[b_]
            k = (Ta[:, :, None] == Tb[:, None, :]).sum(axis=(1, 2)) <= (1 if WALL_SHARED_CORNER else 0)
            pa.append(a_[k])
            pb.append(b_[k])
    return np.concatenate(pa), np.concatenate(pb)


def wall_crossings(X: np.ndarray, T: np.ndarray, rec: dict | None = None) -> np.ndarray:
    """Indices of the wall triangles (points X, triangles T) that cross another triangle they share no corner with, or
    one they share a single corner with whose far edge goes through the other (WALL_SHARED_CORNER) - the wall crosses
    itself there and no tetrahedral fill can have it as its boundary (gmsh's HXT: "PLC Error: A
    segment and a facet intersect"). prism_layers.crossing_triangles' test; the candidate pairs (bounding spheres that
    meet) from k-d trees over size classes (radii within a factor 2) instead of one locator query per triangle
    (lab, turbine blade 00021166: 147,676 triangles, 180 crossing; the query loop took 40 s)."""
    from meshpipeline.engines.bodyfit.prism_layers import _seg_hits_tri

    none = np.zeros(0, dtype=np.int64)
    T = np.asarray(T, dtype=np.int64)
    if len(T) < 2:
        return none
    got = _near_pairs(X, T, rec)
    if got is None:
        return none
    a, b = got
    eq = T[a][:, :, None] == T[b][:, None, :]
    nshare = eq.sum(axis=(1, 2))
    out = []
    one = np.flatnonzero(nshare == 1)
    for s in range(0, len(one), 2_000_000):
        # LAD-cfd-tmp8: two triangles round one corner cross when the far edge of either goes through the other
        o = one[s:s + 2_000_000]
        a1, b1 = a[o], b[o]
        ka = eq[o].any(axis=2).argmax(axis=1)
        kb = eq[o].any(axis=1).argmax(axis=1)
        r_ = np.arange(len(o))
        h = np.zeros(len(o), bool)
        for x, kx, y in ((a1, ka, b1), (b1, kb, a1)):
            T0 = X[T[y]]
            h |= _seg_hits_tri(X[T[x][r_, (kx + 1) % 3]], X[T[x][r_, (kx + 2) % 3]], T0[:, 0], T0[:, 1], T0[:, 2])
        out += [a1[h], b1[h]]
    del eq
    a, b = a[nshare == 0], b[nshare == 0]
    hit = np.zeros(len(a), bool)
    for s in range(0, len(a), 2_000_000):
        x_, y_ = a[s:s + 2_000_000], b[s:s + 2_000_000]
        h = np.zeros(len(x_), bool)
        for x, y in ((x_, y_), (y_, x_)):
            T0 = X[T[y]]
            for e0, e1 in ((0, 1), (1, 2), (2, 0)):
                h |= _seg_hits_tri(X[T[x][:, e0]], X[T[x][:, e1]], T0[:, 0], T0[:, 1], T0[:, 2])
        hit[s:s + 2_000_000] = h
    return np.unique(np.concatenate([a[hit], b[hit], *out])).astype(np.int64)


#: LAD-cfd-tmp79: two wall triangles lying in one plane (normals within FOLD_DEG of each other or of opposite, each one's
#: corners within FLAT_TOL_SHARE x the median edge of the other's plane) that overlap there - an edge of one across an
#: edge of the other, or a corner of one inside the other - cross each other with no segment through a facet: gmsh's
#: "Two segments intersect at point" (b001_070 on its ground plane, at z = 0, in every route, the bare wall's too)
RULE_FLAT_OVERLAP = "LAD-cfd-tmp79"
FLAT_TOL_SHARE = 1e-3


def flat_overlaps(X: np.ndarray, T: np.ndarray, rec: dict | None = None) -> np.ndarray:
    """LAD-cfd-tmp79: indices of the triangles that overlap another triangle lying in the same plane (see
    RULE_FLAT_OVERLAP); pairs sharing an edge are the fold finder's (wall_spot_mend), not counted here."""
    from meshpipeline.engines.bodyfit import wall_spot_mend as WM

    none = np.zeros(0, dtype=np.int64)
    T = np.asarray(T, dtype=np.int64)
    if len(T) < 2:
        return none
    got = _near_pairs(X, T, rec)
    if got is None:
        return none
    a, b = got
    if not len(a):
        return none
    P = X[T]
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    ln = np.linalg.norm(n, axis=1)
    n = n / np.where(ln > 0, ln, 1.0)[:, None]
    cos = np.abs(np.einsum("ij,ij->i", n[a], n[b]))
    tol = FLAT_TOL_SHARE * WM.median_edge(X, T)
    d = np.abs(np.einsum("ijk,ik->ij", P[b] - P[a][:, :1, :], n[a])).max(axis=1)
    k = (cos >= np.cos(np.radians(WM.FOLD_DEG))) & (d <= tol) & (ln[a] > 0) & (ln[b] > 0)
    a, b = a[k], b[k]
    if not len(a):
        return none
    # both into a's plane: 2-D coordinates on two axes of it
    u = P[a][:, 1] - P[a][:, 0]
    u = u / np.linalg.norm(u, axis=1)[:, None]
    v = np.cross(n[a], u)
    o = P[a][:, 0]

    def flat(Q):
        return np.stack(
            [np.einsum("ijk,ik->ij", Q - o[:, None, :], u), np.einsum("ijk,ik->ij", Q - o[:, None, :], v)], axis=2
        )

    A2, B2 = flat(P[a]), flat(P[b])
    shared = T[a][:, :, None] == T[b][:, None, :]
    eps = 1e-9 * np.maximum(np.abs(A2).max(axis=(1, 2)), 1.0) ** 2

    def orient(p, q, r):
        return (q[:, 0] - p[:, 0]) * (r[:, 1] - p[:, 1]) - (q[:, 1] - p[:, 1]) * (r[:, 0] - p[:, 0])

    hit = np.zeros(len(a), bool)
    for i in range(3):
        p1, p2 = A2[:, i], A2[:, (i + 1) % 3]
        for j in range(3):
            q1, q2 = B2[:, j], B2[:, (j + 1) % 3]
            o1, o2 = orient(p1, p2, q1), orient(p1, p2, q2)
            o3, o4 = orient(q1, q2, p1), orient(q1, q2, p2)
            hit |= (o1 * o2 < -eps) & (o3 * o4 < -eps)
    for S, R, own in ((B2, A2, shared.any(axis=1)), (A2, B2, shared.any(axis=2))):
        # a corner of one strictly inside the other (a corner both share is not inside)
        for i in range(3):
            q = S[:, i]
            w = [orient(R[:, j], R[:, (j + 1) % 3], q) for j in range(3)]
            sgn = np.sign(orient(R[:, 0], R[:, 1], R[:, 2]))[:, None]
            inside = (np.stack(w, axis=1) * sgn > eps[:, None]).all(axis=1)
            hit |= inside & ~own[:, i]
    return np.unique(np.concatenate([a[hit], b[hit]])).astype(np.int64)


#: LAD-cfd-tmp79: a fill's stop is always placed - gmsh's words, the nodes it recorded, the surface's flat folds and
#: slivers, its crossings (through a facet, or flat on each other); when none of them finds a spot that is said too
RULE_STOP_PLACE = "LAD-cfd-tmp79"


def crossing_spots(X: np.ndarray, T: np.ndarray, rec: dict, most: int = 64) -> list[list[float]]:
    """LAD-cfd-tmp79: the centres (mm) of the surface's crossing triangles - through a facet (wall_crossings) and flat
    on each other (flat_overlaps) - recorded as how many of each."""
    T = np.asarray(T, np.int64)
    c1 = wall_crossings(X, T, rec)
    c2 = flat_overlaps(X, T, rec)
    rec["stop_crossings"] = {"through": int(len(c1)), "flat_on_each_other": int(len(c2))}
    c = np.unique(np.concatenate([c2, c1]))[:most]
    return X[T[c]].mean(axis=1).tolist() if len(c) else []


def place_stop(rec: dict, pts: list, found_by: str, X: np.ndarray | None = None, T: np.ndarray | None = None) -> list:
    """LAD-cfd-tmp79: rec["fill_points_mm"] and rec["fill_place"] for a stopped fill: `pts` when given, else the
    crossings of the surface (X, T) it was given, else 'no spot found' said."""
    if not pts and X is not None and T is not None and len(T):
        try:
            pts, found_by = crossing_spots(X, T, rec), "crossings"
        except Exception as exc:  # noqa: BLE001 - a look that fails names nothing; the stop stands as it was
            rec["stop_crossings_why"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    rec["fill_points_mm"] = [[round(float(x), 6) for x in p] for p in (pts or [])[:64]]
    rec["fill_place"] = (
        {"rule": RULE_STOP_PLACE, "found_by": found_by, "points": len(pts)}
        if pts
        else {
            "rule": RULE_STOP_PLACE,
            "found_by": None,
            "words": "the fill stopped and no fold, sliver or crossing was found on the surface it was given",
        }
    )
    return pts or []


def _crosses(gmsh, rec: dict, wall: list[int] | None) -> bool:
    """Whether the wall (the 2D mesh on `wall`, None = every surface) crosses itself (wall_crossings). Recorded with
    where; the CAD-fitted mesher steps aside (every route's fill stops on such a wall: lab 00021166, A/P/P1/B in
    21 minutes, all "a segment and a facet intersect")."""
    X, T = _wall_mesh(gmsh, wall)
    c = wall_crossings(X, T, rec)
    rec["crossing_triangles"] = int(len(c))
    if not len(c):
        return False
    rec["crossing_at_mm"] = X[T[c[:5]]].mean(axis=1).round(3).tolist()
    rec["why"] = (f"the wall meshed on your part's faces crosses itself at {len(c)} triangles (faces of the part touch "
                  "or pass through each other there); no tetrahedral mesh can have that as its wall, so hex core steps "
                  "aside for this part")
    return True


#: the wall's needles and caps mended before any cell stands on them (engines/bodyfit/wall_clean); False: the wall as
#: gmsh meshed it
WALL_CLEAN = True
#: ...mended again with the nodes where it folded or crossed itself frozen, at most this many times in all
WALL_CLEAN_TRIES = 3


def _clean_wall(X: np.ndarray, T: np.ndarray, spec: dict, rec: dict, fixed: np.ndarray | None = None
                ) -> np.ndarray | None:
    """The wall's triangles with its thin triangles collapsed and its pairs flipped (wall_clean.clean, the wall cell
    from the plan), or None to keep the wall as meshed. A cleanup never hands on a worse wall: where the mended wall
    folds or crosses itself, the nodes there are frozen (no step touches them) and the wall is mended again from the
    meshed one, at most WALL_CLEAN_TRIES times in all; a wall still folding or crossing, or open where the meshed one
    is not, is kept as meshed. The record says what was done (wall_clean)."""
    if not WALL_CLEAN or not len(T):
        return None
    from meshpipeline.engines.bodyfit import wall_clean as WC
    from meshpipeline.engines.bodyfit.hexcore_band import boundary_edges
    t = time.monotonic()
    frozen = np.zeros(len(X), bool)
    used = np.unique(T)
    at = {tuple(p): int(i) for i, p in zip(used.tolist(), X[used].tolist(), strict=True)}
    out: dict = {}
    Tc: np.ndarray | None = None
    h = float(spec["wall_m"]) * MM
    thick = WC.Thickness(X, T, h)
    for k in range(WALL_CLEAN_TRIES):
        out = {"tries": k + 1}
        Tc, _lab = WC.clean(X, T, h, fixed, out, frozen, thick=thick)
        if not out.get("wall_thin_collapsed") and not out.get("wall_edges_flipped"):
            return None
        folds = fold_edges(X, Tc)
        cross = wall_crossings(X, Tc) if not len(folds) else np.zeros(0, np.int64)
        if not len(folds) and not len(cross):
            break
        out["left"] = {"folds": int(len(folds)), "crossing_triangles": int(len(cross))}
        frozen[np.unique(Tc[cross])] = True
        for p in folds.tolist():
            if tuple(p) in at:
                frozen[at[tuple(p)]] = True
        Tc = None
    out["seconds"] = round(time.monotonic() - t, 2)
    out["frozen_nodes"] = int(frozen.sum())
    # the delivered record's line (ENG-14): how much was mended, the largest move of the wall's shape in mm and as a
    # share of the wall cell
    out["wall_cell_mm"] = round(h, 6)
    out["moved_max_mm"] = out.get("wall_clean_off_max", 0.0)
    out["moved_max_share_of_cell"] = round(float(out["moved_max_mm"]) / h, 4) if h > 0 else None
    out["triangles_removed"] = 2 * int(out.get("wall_thin_collapsed", 0))
    out["edges_flipped"] = int(out.get("wall_edges_flipped", 0))
    why = ("folds or crosses itself" if Tc is None else
           "opens" if len(boundary_edges(Tc)) != len(boundary_edges(T)) else "")
    rec["wall_clean"] = out
    if why or Tc is None:
        out["undone"] = f"the mended wall {why}: the wall is kept as meshed"
        return None
    rec["triangles_meshed"] = int(len(T))
    rec["triangles"] = int(len(Tc))
    return Tc


def _shared_edges_words(n: int) -> str:
    """The plain reason for a wall whose edges are shared by more than two of its triangles (parts of the body that
    touch along a line or a face): HXT stops on it ("duplicated facets", lab 00115811: 27 such edges)."""
    return (f"{int(n)} edges of the part are shared by more than two of its faces (pieces of it touch along a line or a "
            "face); no tetrahedral mesh can have that as its wall, so hex core steps aside for this part")


def fold_edges(X: np.ndarray, T: np.ndarray) -> np.ndarray:
    """The first point of every edge where two triangles of T (rows into X) lie on each other: the angle between them
    round the edge (from one's third corner to the other's, seen along the edge) under FOLD_DEG. Read from the corners,
    not the triangles' normals, so it holds whichever way each face was turned: _orient turns every CAD face out of
    the body on its own, and two faces lying flat on each other then face the same way - a normals test read 0 folds
    on the lab's rocket 00043928 (111 such edges) and gmsh's HXT stopped on them ("exactly self-intersecting
    facets", the board: "overlapping facets")."""
    T = np.asarray(T, np.int64)
    if not len(T):
        return np.zeros((0, 3))
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    third = np.concatenate([T[:, 2], T[:, 0], T[:, 1]])
    key = np.sort(E, axis=1)
    o = np.lexsort((key[:, 1], key[:, 0]))
    ks, cs = key[o], third[o]
    i = np.where(np.all(ks[1:] == ks[:-1], axis=1))[0]
    A, B = X[ks[i, 0]], X[ks[i, 1]]
    ax = (B - A) / np.maximum(np.linalg.norm(B - A, axis=1)[:, None], 1e-300)

    def across(c):
        w = X[c] - A
        return w - np.einsum("ij,ij->i", w, ax)[:, None] * ax
    p, q = across(cs[i]), across(cs[i + 1])
    cos = np.einsum("ij,ij->i", p, q) / np.maximum(np.linalg.norm(p, axis=1) * np.linalg.norm(q, axis=1), 1e-300)
    fold = np.degrees(np.arccos(np.clip(cos, -1.0, 1.0))) < FOLD_DEG
    return A[fold]


def _folded(gmsh, rec: dict, wall: list[int] | None) -> bool:
    """Whether the wall (the oriented 2D mesh on `wall`, None = every surface) folds: two triangles on one edge lying
    on each other (FOLD_DEG). Recorded with where; such a wall is no tetrahedral mesh's boundary."""
    tris = []
    for _, s in gmsh.model.getEntities(2):
        if wall is not None and s not in wall:
            continue
        _t, en = gmsh.model.mesh.getElementsByType(2, s)
        tris.append(np.asarray(en, dtype=np.int64).reshape(-1, 3))
    if not tris:
        return False
    T = np.vstack(tris)
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    X = np.zeros((int(tags.max()) + 1, 3))
    X[tags.astype(np.int64)] = xyz.reshape(-1, 3)
    at = fold_edges(X, T)
    rec["folded_edges"] = int(len(at))
    if not len(at):
        return False
    rec["folded_at_mm"] = at[:5].round(3).tolist()
    rec["why"] = (f"two faces of the part lie flat on each other along {len(at)} wall edges (a zero-angle "
                  "edge); no tetrahedron fills that, so hex core steps aside for this part")
    return True


def _record(ws: Path, stage: str, rec: dict) -> None:
    (ws / f"bodyfit_{stage}.json").write_text(json.dumps(rec, indent=1, default=float))


#: the threads gmsh meshes on: the runner passes its cores (the third argument), else this process's own
THREADS = [0]
#: LAD-cfd-23: the volume stages close on the hex core's join (argument "hexcore") instead of the far-field box
HEXCORE = [False]


#: LAD-cfd-tmp28, THE SAME MESH EVERY TIME (the owner, 4 Dec: not negotiable): the volume fill runs on ONE thread -
#: in parallel HXT's fill differs from run to run (rotor 00008237, route P, three runs: 492,484 / 491,897 / 489,982
#: tetrahedra; the owner vehicle 2,426,788 / 2,424,948 / 2,425,493 cells), on one it is the same to the last
#: tetrahedron. Off: every core the job has (determinism.fill_threads), as from 1 Dec
FILL_ONE_THREAD = True
RULE_ONE_THREAD = "LAD-cfd-tmp28"


def _volume_threads(spec: dict | None = None) -> int:
    """The volume stages' gmsh threads (HXT, the band, the optimisers): one (FILL_ONE_THREAD, LAD-cfd-tmp28) unless
    MESH_GMSH_THREADS says otherwise; off, every core the job has (determinism.fill_threads), and one for a mesh planned
    under determinism.SMALL_FILL_CELLS (`spec`'s estimated cells: there the threads cost more)."""
    from meshpipeline.engines import determinism as det
    if FILL_ONE_THREAD and not det._GMSH_THREADS:
        return 1
    planned = int((spec or {}).get("estimated_cells") or 0) or None
    return det.fill_threads(planned)


def _wall_threads() -> int:
    """The wall's stage stays on determinism.GMSH_THREADS (one): with gmsh's loops on every core one part's wall re-mesh
    failed in one run and meshed in the next, the wall before it the same to the node (147264, feat/cfd-bodyfit-internal
    2172179f0), and the wall is a small share of a run's time."""
    from meshpipeline.engines import determinism as det
    return int(det.GMSH_THREADS)


def _start(gmsh, threads: int | None = None) -> None:
    """gmsh started for a stage: on `threads` (None: _volume_threads), its curves and surfaces always on one thread
    (the walls, the box's faces), quiet but for its terminal, from the fixed seed."""
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 1)
    gmsh.option.setNumber("General.Verbosity", 3)
    gmsh.option.setNumber("General.NumThreads", _volume_threads() if threads is None else int(threads))
    gmsh.option.setNumber("Mesh.MaxNumThreads1D", 1)
    gmsh.option.setNumber("Mesh.MaxNumThreads2D", 1)
    from meshpipeline.engines import determinism as det
    gmsh.option.setNumber("Mesh.RandomSeed", int(det.GMSH_RANDOM_SEED))


#: LAD-cfd-tmp6, THE JOIN KEEPS THE PART: the CAD kernel's join of a file's solids into one body is kept only when the
#: body it gives spans the solids' own box (to FUSE_BOX_SHARE of the part's size) and holds at least the largest
#: solid's volume (FUSE_KEEP_SHARE of it). A join that lost the part is made again with the kernel's fuzzy tolerance
#: (FUSE_FUZZ, shares of the part's size), each kept by the same test; with none kept the file is wrapped (the
#: tessellation of every face, LAD-cfd-30), never meshed as what is left. Lab, a 30-solid hull with 368 defective
#: faces: the plain join kept one 6 mm screw head (63 mm3 of the hull's 1.14e6, 18 of its 1,301 faces) and the wall
#: stage stopped on that screw's faces ("the 1D mesh seems not to be forming a closed loop"); with a fuzzy tolerance of
#: about 1e-5 of its size the join kept the hull (one solid, 1,201 faces, 99.98% of the volume); 1e-4 lost it again
RULE_JOIN = "LAD-cfd-tmp6"
FUSE_BOX_SHARE = 1e-3
FUSE_KEEP_SHARE = 0.999
FUSE_FUZZ = (1e-5, 1e-6)
#: the wrap's reasons the surface stage gives (wrapped_run.reason_of; cad/alpha_wrap/words.why_wrapped)
WRAP_JOIN = "join"
WRAP_FACES = "faces"
#: WALL-tmp30: the sentence naming the faces that could not be meshed as drawn, kept for the wrap stage's words
FACES_WHY_FILE = "bodyfit_faces_why.json"


def solids_extent(gmsh, vols: list[int]) -> dict:
    """The solids' box (lo, hi), their largest and summed volumes and their faces (the model synchronized)."""
    occ = gmsh.model.occ
    bbs = np.array([gmsh.model.getBoundingBox(3, int(v)) for v in vols], float).reshape(-1, 6)
    mass = [float(occ.getMass(3, int(v))) for v in vols]
    return {"lo": bbs[:, :3].min(axis=0).tolist() if len(bbs) else [0.0] * 3,
            "hi": bbs[:, 3:].max(axis=0).tolist() if len(bbs) else [0.0] * 3,
            "largest": max(mass) if mass else 0.0, "volume": float(sum(mass)), "solids": len(vols),
            "faces": len(gmsh.model.getEntities(2))}


def join_lost(ref: dict, got: dict) -> str:
    """'' when the joined body `got` keeps the part `ref` (both solids_extent), else what it lost, in plain words."""
    lo, hi = np.asarray(ref["lo"], float), np.asarray(ref["hi"], float)
    span = float((hi - lo).max()) or 1.0
    off = max(float(np.abs(np.asarray(got["lo"], float) - lo).max()),
              float(np.abs(np.asarray(got["hi"], float) - hi).max()))
    if off > FUSE_BOX_SHARE * span:
        return (f"the joined body no longer spans the part (its box is off by {off:.3g} mm on a part "
                f"{span:.4g} mm across)")
    if float(got["volume"]) < FUSE_KEEP_SHARE * float(ref["largest"]):
        return (f"the joined body holds {float(got['volume']):.4g} mm3, less than the part's largest solid alone "
                f"({float(ref['largest']):.4g} mm3)")
    return ""


#: WALL-tmp1, THE WALL STAGE'S SECOND WAY: when the wall stage stopped on the file as drawn (the mesher raised, or the
#: step died), it is run once more ("heal" on its command line) with gmsh's MeshAdapt surface mesher on every face;
#: when that stops too, the file is wrapped (engines/bodyfit/runner._surface_or_heal). The CAD kernel's own shape fixes
#: on import are NOT used: on a plain cylinder-and-sphere they removed the sphere's pole edge and broke a wall that meshes
#: as drawn (lab, 2026-12-04); on the batch-001 file whose import throws they did not help either
RULE_WALL = "WALL-tmp1"
HEAL = [False]
HEAL_OPTIONS: dict[str, int] = {}
HEAL_ALGORITHM = 1


def _import_cad(gmsh, ws: Path, cad: dict) -> None:
    from meshpipeline.cad.iges_read import gmsh_import_path
    for k, v in HEAL_OPTIONS.items():
        # WALL-tmp1: the kernel's shape fixes only on the second way (the first meshes the file exactly as drawn)
        gmsh.option.setNumber(k, v if HEAL[0] else 0)
    from meshpipeline.engineer.gmsh_facts import close_faces

    def once() -> None:
        gmsh.option.setNumber("Geometry.OCCScaling", float(cad["to_metres"]) * MM)
        try:
            with gmsh_import_path(ws / cad["file"]) as imported:
                gmsh.model.occ.importShapes(str(imported))
        finally:
            gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
        gmsh.model.occ.synchronize()
    once()
    # A FILE OF FACES THAT CLOSE (17 Dec, MESH-1 as the FEA run reads it): most IGES writers write trimmed faces with
    # no solid, and the hex core called such a wing "not closed" and went to the wrap; its faces are sewn into the
    # solid they bound first (engineer/gmsh_facts.close_faces); faces that do not close stay as drawn
    made = close_faces(gmsh, once, str(cad.get("file") or ""))
    if made:
        print(f"[surface] the file holds faces only: {made} solid(s) made from the faces that close", flush=True)


#: WALL-tmp25, PIECES A HAIR APART ARE JOINED: solids the join left separate but closer than JOIN_CLOSE_SHARE of the
#: wall cell are joined once more with that closeness as the kernel's tolerance - kept by the same test (join_lost) and
#: said. A gap that thin holds no cell of the mesh, only flat ones (b001_032: two pieces 0.01 mm apart, 1,344 flat
#: faces between them)
RULE_JOIN_CLOSE = "WALL-tmp25"
JOIN_CLOSE_SHARE = 0.05


def join_close_words(rec: dict | None) -> str:
    """WALL-tmp25's sentence ('' when no pieces were joined that way)."""
    jc = (rec or {}).get("joined_close") if isinstance(rec, dict) else None
    if not isinstance(jc, dict) or not jc.get("kept"):
        return ""
    n = int(jc.get("solids_before") or 0) - int(jc.get("solids_after") or 0) + 1
    return (f"{n} pieces of the part less than {float(jc['gap_mm']):.2g} mm apart were joined into one body: a gap that "
            "thin holds no mesh cell.")


def _join_close(gmsh, ws: Path, cad: dict, ref: dict, out: dict, close_mm: float | None, used_mm: float) -> None:
    """WALL-tmp25 after a kept join: the solids still separate joined with `close_mm` as the tolerance, kept only
    when the part is kept and fewer solids are left; else the kept join is made again as it was."""
    occ = gmsh.model.occ
    vols = [v for _, v in gmsh.model.getEntities(3)]
    if len(vols) < 2 or not close_mm or float(close_mm) <= used_mm:
        return
    jc: dict = {"rule": RULE_JOIN_CLOSE, "gap_mm": round(float(close_mm), 6), "solids_before": len(vols)}
    out["joined_close"] = jc
    gmsh.option.setNumber("Geometry.ToleranceBoolean", float(close_mm))
    try:
        occ.fuse([(3, vols[0])], [(3, v) for v in vols[1:]])
        occ.removeAllDuplicates()
        occ.synchronize()
        got = solids_extent(gmsh, [v for _, v in gmsh.model.getEntities(3)])
        lost = join_lost(ref, got) or ("" if got["solids"] < len(vols) else "no pieces were joined")
    except Exception as exc:  # noqa: BLE001 - a join the kernel refuses is a join not kept
        got, lost = {}, f"the join stopped ({str(exc)[:120]})"
    finally:
        gmsh.option.setNumber("Geometry.ToleranceBoolean", 0.0)
    jc.update(solids_after=got.get("solids"), kept=not lost)
    if not lost:
        out["words"] = join_close_words(out)
        return
    jc["why"] = lost
    if cad.get("file") and (ws / str(cad["file"])).exists():
        # the kept join made again as it was (the closer join is left out)
        gmsh.clear()
        gmsh.model.add("surf")
        _import_cad(gmsh, ws, cad)
        vols = [v for _, v in gmsh.model.getEntities(3)]
        gmsh.option.setNumber("Geometry.ToleranceBoolean", used_mm)
        try:
            occ.fuse([(3, vols[0])], [(3, v) for v in vols[1:]])
            occ.removeAllDuplicates()
            occ.synchronize()
        finally:
            gmsh.option.setNumber("Geometry.ToleranceBoolean", 0.0)


def join_solids(gmsh, ws: Path, cad: dict, rec: dict, close_mm: float | None = None) -> bool:
    """LAD-cfd-tmp6: the file's solids joined into one body that keeps the part (join_lost), the plain join first,
    then each fuzzy tolerance of FUSE_FUZZ on the file imported again. False: no join kept the part (the record says
    why; the caller wraps the file). `close_mm` (WALL-tmp25): solids still separate but closer than it are joined."""
    occ = gmsh.model.occ
    vols = [v for _, v in gmsh.model.getEntities(3)]
    ref = solids_extent(gmsh, vols)
    span = float(np.max(np.subtract(ref["hi"], ref["lo"]))) or 1.0
    out: dict = {"rule": RULE_JOIN, "solids": len(vols), "volume_mm3": round(ref["volume"], 6),
                 "largest_mm3": round(ref["largest"], 6), "tries": []}
    rec["join"] = out
    for k, fuzz in enumerate((0.0, *FUSE_FUZZ)):
        print(f"[surface] joining {len(vols)} solids into one body, try {k + 1}", flush=True)
        t = time.monotonic()
        if k:
            gmsh.clear()
            gmsh.model.add("surf")
            _import_cad(gmsh, ws, cad)
            vols = [v for _, v in gmsh.model.getEntities(3)]
        gmsh.option.setNumber("Geometry.ToleranceBoolean", fuzz * span)
        try:
            occ.fuse([(3, vols[0])], [(3, v) for v in vols[1:]])
            occ.removeAllDuplicates()
            occ.synchronize()
            got = solids_extent(gmsh, [v for _, v in gmsh.model.getEntities(3)])
            lost = join_lost(ref, got)
        except Exception as exc:  # noqa: BLE001 - a join the kernel refuses is a join not kept
            got, lost = {}, f"the join stopped ({str(exc)[:120]})"
        finally:
            gmsh.option.setNumber("Geometry.ToleranceBoolean", 0.0)
        out["tries"].append({"fuzz_mm": round(fuzz * span, 9), "solids": got.get("solids"), "faces": got.get("faces"),
                             "volume_mm3": round(float(got.get("volume") or 0.0), 6), "lost": lost,
                             "seconds": round(time.monotonic() - t, 1)})
        if not lost:
            out["kept"] = k
            _join_close(gmsh, ws, cad, ref, out, close_mm, fuzz * span)
            return True
    out["why"] = lost
    return False


def brep_shared_curves(gmsh) -> list[int]:
    """LAD-cfd-tmp6: the CAD curves bordered by more than two faces (pieces of the body touching along a line or a
    face, left as separate solids by the join). Every wall meshed on them has triangle edges shared by more than two
    triangles, so the wall is no tetrahedral mesh's boundary whatever its sizes: the file is wrapped before the wall is
    meshed (a 17-piece vehicle, 301 such triangle edges, meshed three times in 38 minutes first)."""
    out = []
    for _d, c in gmsh.model.getEntities(1):
        up = {abs(int(s)) for s in gmsh.model.getAdjacencies(1, c)[0]}
        if len(up) > 2:
            out.append(int(c))
    return out


def unmeshed_faces(gmsh) -> list[int]:
    """The surfaces of the model with no triangle (a face gmsh's 2D mesh stopped on); a face meshed as one with
    another (a compound) holds none of its own and is not bare."""
    from meshpipeline.engines.bodyfit.mark_sizing import BEFORE, JOINED
    return [int(s) for _, s in gmsh.model.getEntities(2)
            if int(s) not in JOINED and not (JOINED and int(s) not in BEFORE)
            and not len(gmsh.model.mesh.getElementsByType(2, s)[0])]


#: LAD-cfd-tmp6: a face the wall mesh stopped on is meshed again once by gmsh's MeshAdapt (another 2D algorithm, which
#: takes faces the Delaunay one leaves); still bare, the file is wrapped
MEND_FACE_ALGORITHM = 1
#: WALL-tmp27, ONE BAD FACE IS MENDED WHERE IT IS: the wall's 2D mesh goes on past a face it cannot mesh (gmsh's stop on
#: the first such face left every face bare - b001_049: 102 bare faces, of which 10 really failed), so only the faces
#: that failed are meshed again, and bare faces that make up pieces of their own (no curve shared with a meshed face)
#: smaller than SPECK_SHARE of the wall cell across are left out of the wall: specks that hold no cell (049: four
#: pairs of faces 0.01-0.4 mm across, the wall cell 9.2 mm). A bare face joined to the meshed wall still wraps the file
RULE_FACE_MEND = "WALL-tmp27"
SPECK_SHARE = 0.25


def _face_curves(gmsh, s: int) -> set[int]:
    return {abs(int(t)) for _d, t in gmsh.model.getBoundary([(2, s)], combined=False, oriented=False)}


def _face_pieces(gmsh, faces: list[int]) -> list[tuple[list[int], bool]]:
    """The faces grouped into pieces joined by shared curves, each with whether it shares a curve with a face not in
    `faces` (sorted, deterministic)."""
    inside = set(faces)
    seen: set[int] = set()
    out = []
    for s0 in sorted(faces):
        if s0 in seen:
            continue
        piece, stack, touches = [], [s0], False
        seen.add(s0)
        while stack:
            s = stack.pop()
            piece.append(s)
            for c in _face_curves(gmsh, s):
                for f in (abs(int(x)) for x in gmsh.model.getAdjacencies(1, c)[0]):
                    if f not in inside:
                        touches = True
                    elif f not in seen:
                        seen.add(f)
                        stack.append(f)
        out.append((sorted(piece), touches))
    return out


def bare_specks(gmsh, bare: list[int], size_mm: float) -> tuple[list[int], list[int], list[float]]:
    """(faces left out, faces kept bare, each left-out piece's size in mm) of the bare faces `bare`: the pieces made of
    bare faces only (none shares a curve with a meshed face) whose box is under `size_mm` across (WALL-tmp27)."""
    out: list[int] = []
    kept: list[int] = []
    sizes: list[float] = []
    for piece, touches in _face_pieces(gmsh, bare):
        bb = np.array([gmsh.model.getBoundingBox(2, s) for s in piece], float).reshape(-1, 6)
        across = float(np.linalg.norm(bb[:, 3:].max(axis=0) - bb[:, :3].min(axis=0)))
        if not touches and across < size_mm:
            out += piece
            sizes.append(across)
        else:
            kept += piece
    return sorted(out), sorted(kept), sizes


def specks_words(rec: dict | None) -> str:
    """WALL-tmp27's sentence ('' when no speck was left out)."""
    sp = ((rec or {}).get("bare_faces") or {}).get("specks") if isinstance(rec, dict) else None
    if not isinstance(sp, dict) or not sp.get("faces"):
        return ""
    n = int(sp.get("pieces") or 0)
    what = "tiny loose piece" if n == 1 else "tiny loose pieces"
    return (f"{n} {what} of the drawing, at most {float(sp['largest_mm']):.2g} mm across, could not be meshed and "
            "were left out of the wall: each is far smaller than a wall cell.")


#: WALL-tmp30, A BAD FACE ON THE WALL IS FILLED FROM ITS OWN SURFACE: a face still bare after WALL-tmp27 is meshed in
#: its own parameter plane - the nodes of its curves' cells (the very nodes its neighbours' triangles use, so the patch
#: is conforming) placed at their (u, v) on the face, a seam's nodes on both of its sides, a curve shrunk to a point (a
#: pole, a tip) kept as one stretch of the plane all on that point, a curve with no cells that only bare faces border
#: given cells first; the plane triangulated in a model of its own (u and v stretched to the face's own lengths, the
#: cells sized by a map of the face's bend and stretch, growing from the curves' cells) and the new nodes put on the
#: face. Kept only when the patch closes on its curves' cells exactly (every edge on them used once, matched by exactly
#: one neighbour edge; a seam's edges twice; none inside used by another face) and no triangle is flat or turned
#: against the face; its distance from the drawing is measured and said. Else the face stays bare and the file is
#: wrapped as before (a lab part: two 341 mm periodic faces whose drawn edges cover 13 mm of a 251 mm side - no fill
#: of the face as drawn can close there). Before, one such face sent the whole part to the wrap
RULE_FACE_PATCH = "WALL-tmp30"
#: a curve shrunk to a point is told by this many points along it
PATCH_SAMPLES = 9
#: the face's stretch (its length per unit of u and v) and bend - the size map - are read on this many points a side
#: of its plane
PATCH_GRID = 33
#: a junction of two curves in the plane, or a closed loop, may miss by at most this share of the plane's span
PATCH_JOIN_SHARE = 1e-3
#: a curve whose points all lie within this share of the face's size of each other is a point (a pole)
PATCH_POINT_SHARE = 1e-7
#: the 2D mesh of the plane: Frontal-Delaunay, then Delaunay, then MeshAdapt
PATCH_ALGORITHMS = (6, 5, 1)
#: the scratch model's options, put back after each patch
_PATCH_OPTIONS = ("Mesh.Algorithm", "Mesh.MeshSizeMin", "Mesh.MeshSizeMax", "Mesh.MeshSizeFromCurvature",
                  "Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.RecombineAll",
                  "Mesh.RandomSeed")


class _NoPatch(Exception):
    """A face the patch cannot fill as asked (its reason, in plain words for the record)."""


def _face_period(gmsh, s: int, lo, hi, size: float) -> list[float]:
    """The face's period in u and in v (0.0 where it is not periodic): its two sides of the plane meet in space."""
    out = [0.0, 0.0]
    for k in (0, 1):
        o = 1 - k
        a, b = np.zeros((5, 2)), np.zeros((5, 2))
        a[:, o] = b[:, o] = np.linspace(lo[o], hi[o], 5)
        a[:, k], b[:, k] = lo[k], hi[k]
        xa = np.asarray(gmsh.model.getValue(2, s, a.ravel().tolist())).reshape(-1, 3)
        xb = np.asarray(gmsh.model.getValue(2, s, b.ravel().tolist())).reshape(-1, 3)
        if hi[k] > lo[k] and float(np.linalg.norm(xa - xb, axis=1).max()) < 1e-6 * size:
            out[k] = float(hi[k] - lo[k])
    return out


def _unwrap(uv: np.ndarray, per: list[float]) -> np.ndarray:
    """uv along a curve made continuous across the face's periods."""
    uv = uv.copy()
    for k in (0, 1):
        if per[k] > 0 and len(uv) > 1:
            jump = np.round(np.diff(uv[:, k]) / per[k])
            uv[1:, k] -= per[k] * np.cumsum(jump)
    return uv


def _curve_run(gmsh, c: int) -> tuple[list[int], np.ndarray] | None:
    """(node tags from the curve's start to its end, their parameters) of curve c's cells; None when it has none."""
    g = gmsh.model
    _et, en = g.mesh.getElementsByType(1, c)
    E = np.asarray(en, np.int64).reshape(-1, 2)
    if not len(E):
        return None
    tb = np.ravel(g.getParametrizationBounds(1, c))
    tags, _x, par = g.mesh.getNodes(1, c, includeBoundary=False, returnParametricCoord=True)
    inner = {int(t): float(p) for t, p in zip(tags, np.ravel(par), strict=True)}
    ends = sorted({int(n) for n in E.ravel()} - set(inner))
    if not 1 <= len(ends) <= 2:
        raise _NoPatch("a curve's cells do not run from one end to the other")
    xa, xb = (np.asarray(g.getValue(1, c, [float(t)])) for t in tb)
    xe = [np.asarray(g.mesh.getNode(n)[0]) for n in ends]
    first = ends[int(np.argmin([np.linalg.norm(x - xa) for x in xe]))]
    last = ends[int(np.argmin([np.linalg.norm(x - xb) for x in xe]))]
    if len(ends) == 2 and first == last:
        raise _NoPatch("a curve's cells do not run from one end to the other")
    mid = sorted(inner, key=lambda n: (inner[n], n))
    run = [first, *mid, last]
    want = {(min(a, b), max(a, b)) for a, b in E.tolist()}
    got = {(min(a, b), max(a, b)) for a, b in zip(run[:-1], run[1:], strict=True)}
    if want != got or len(run) - 1 != len(E):
        raise _NoPatch("a curve's cells do not run from one end to the other")
    return run, np.array([tb[0], *[inner[n] for n in mid], tb[1]], float)


def _curve_point_node(gmsh, c: int) -> int:
    """The mesh node on curve c's end point(s) (one node: the curve is closed or shrunk to a point)."""
    nodes = set()
    for _d, p in gmsh.model.getBoundary([(1, c)], combined=False, oriented=False):
        n = gmsh.model.mesh.getNodes(0, abs(int(p)))[0]
        nodes |= {int(x) for x in n}
    if len(nodes) != 1:
        raise _NoPatch("a curve shrunk to a point has no single node there")
    return nodes.pop()


def _seed_curve(gmsh, c: int, size: float) -> None:
    """Cells on a curve that has none (only bare faces border it), about `size` long, from its end points' nodes."""
    g = gmsh.model
    tb = np.ravel(g.getParametrizationBounds(1, c))
    ts = np.linspace(tb[0], tb[1], 64)
    x = np.asarray(g.getValue(1, c, ts.tolist())).reshape(-1, 3)
    length = float(np.linalg.norm(np.diff(x, axis=0), axis=1).sum())
    pts = [abs(int(p)) for _d, p in g.getBoundary([(1, c)], combined=False, oriented=True)]
    if not pts:
        raise _NoPatch("a curve with no cells has no end points")
    nodes = []
    for p in sorted(set(pts)):
        n = g.mesh.getNodes(0, p)[0]
        if not len(n):
            raise _NoPatch("a curve with no cells has an end point with no node")
        nodes.append(int(n[0]))
    # each end of the curve's span takes the end point's node nearest it
    xn = [np.asarray(g.mesh.getNode(n)[0]) for n in nodes]
    ends = [nodes[int(np.argmin([np.linalg.norm(y - x[i]) for y in xn]))] for i in (0, -1)]
    k = max(2 if ends[0] != ends[1] else 3, int(math.ceil(length / max(size, 1e-12))))
    t_in = np.linspace(tb[0], tb[1], k + 1)[1:-1]
    xi = np.asarray(g.getValue(1, c, t_in.tolist())).reshape(-1, 3)
    n0 = int(g.mesh.getMaxNodeTag()) + 1
    tags = list(range(n0, n0 + len(t_in)))
    g.mesh.addNodes(1, c, tags, xi.ravel().tolist(), t_in.tolist())
    run = [ends[0], *tags, ends[1]]
    e0 = int(g.mesh.getMaxElementTag()) + 1
    nodes = [n for a, b in zip(run[:-1], run[1:], strict=True) for n in (a, b)]
    g.mesh.addElementsByType(c, 1, list(range(e0, e0 + len(run) - 1)), nodes)


def _face_loops(gmsh, s: int, size: float, seeded: list[int],
                seed_mm: float) -> tuple[list[list[tuple[int, np.ndarray]]], dict]:
    """The face's boundary in its parameter plane: closed loops of (node tag, (u, v)), with what was learnt on the
    way (periods, seam curves, the curves' cells' edges, the nodes that are poles). A curve with no cells that only
    bare faces border is given cells `seed_mm` long first (its tag added to `seeded`)."""
    g = gmsh.model
    lo, hi = (np.asarray(x, float) for x in g.getParametrizationBounds(2, s))
    per = _face_period(gmsh, s, lo, hi, size)
    entries = [(abs(int(c)), int(c)) for _d, c in g.getBoundary([(2, s)], combined=False, oriented=True)]
    times: dict[int, int] = {}
    for c, _sc in entries:
        times[c] = times.get(c, 0) + 1
    seams = sorted(c for c, n in times.items() if n > 1)
    edges: set[tuple[int, int]] = set()
    seam_edges: set[tuple[int, int]] = set()
    poles: set[int] = set()
    runs: list[tuple[list[int], np.ndarray]] = []
    seen: dict[int, int] = {}
    for c, _sc in entries:
        which = seen.get(c, 0)
        seen[c] = which + 1
        got = _curve_run(gmsh, c)
        if got is None:
            tb = np.ravel(g.getParametrizationBounds(1, c))
            ts = np.linspace(tb[0], tb[1], PATCH_SAMPLES)
            x = np.asarray(g.getValue(1, c, ts.tolist())).reshape(-1, 3)
            if float(np.linalg.norm(x - x[0], axis=1).max()) <= PATCH_POINT_SHARE * size:
                # a curve shrunk to a point: one stretch of the plane, all on that point's node
                n = _curve_point_node(gmsh, c)
                uv = _unwrap(np.asarray(g.reparametrizeOnSurface(1, c, ts.tolist(), s, which)).reshape(-1, 2), per)
                poles.add(n)
                runs.append(([n, n], uv[[0, -1]]))
                continue
            for f in (abs(int(x_)) for x_ in g.getAdjacencies(1, c)[0]):
                if f != s and len(g.mesh.getElementsByType(2, f)[0]):
                    raise _NoPatch("a curve with no cells borders a meshed face")
            _seed_curve(gmsh, c, seed_mm)
            seeded.append(c)
            got = _curve_run(gmsh, c)
            if got is None:
                raise _NoPatch("a curve with no cells could not be given any")
        run, ts = got
        uv = _unwrap(np.asarray(g.reparametrizeOnSurface(1, c, ts.tolist(), s, which)).reshape(-1, 2), per)
        pairs = {(min(a, b), max(a, b)) for a, b in zip(run[:-1], run[1:], strict=True)}
        (seam_edges if c in seams else edges).update(pairs)
        runs.append((run, uv))
    span = float(np.max(hi - lo)) or 1.0
    tol = PATCH_JOIN_SHARE * span
    loops: list[list[tuple[int, np.ndarray]]] = []
    left = list(range(len(runs)))
    while left:
        i = left.pop(0)
        nodes, uv = list(runs[i][0]), runs[i][1].copy()
        while not (nodes[-1] == nodes[0] and len(nodes) > 2 and np.linalg.norm(uv[-1] - uv[0]) <= tol):
            best = None
            for j in left:
                rn, ruv = runs[j]
                for rev in (False, True):
                    jn, juv = (rn[::-1], ruv[::-1]) if rev else (rn, ruv)
                    if jn[0] != nodes[-1]:
                        continue
                    shift = np.zeros(2)
                    for k in (0, 1):
                        if per[k] > 0:
                            shift[k] = per[k] * round(float(uv[-1, k] - juv[0, k]) / per[k])
                    miss = float(np.linalg.norm(juv[0] + shift - uv[-1]))
                    if miss <= tol:
                        key = (round(miss / tol, 3), float(np.abs(shift).sum()), j, rev)
                        if best is None or key < best[0]:
                            best = (key, j, list(jn), juv + shift)
            if best is None:
                raise _NoPatch("its curves' cells do not close a loop on the face")
            _key, j, jn, juv = best
            left.remove(j)
            nodes += jn[1:]
            uv = np.vstack([uv, juv[1:]])
        loops.append(list(zip(nodes[:-1], uv[:-1], strict=True)))
    return loops, {"per": per, "edges": edges, "seam_edges": seam_edges, "poles": poles, "lo": lo, "hi": hi}


def _stretch(gmsh, s: int, uv: np.ndarray) -> tuple[float, float]:
    """The face's most length per unit of u and of v over `uv`: a cell no longer than the cap in the stretched plane
    is no longer than it on the face anywhere."""
    d = np.asarray(gmsh.model.getDerivative(2, s, uv.ravel().tolist())).reshape(-1, 6)
    su, sv = np.linalg.norm(d[:, :3], axis=1), np.linalg.norm(d[:, 3:], axis=1)
    su, sv = su[np.isfinite(su) & (su > 0)], sv[np.isfinite(sv) & (sv > 0)]
    if not len(su) or not len(sv):
        raise _NoPatch("the face has no length along its plane")
    return float(su.max()), float(sv.max())


def _plane_mesh(gmsh, loops_xy: list[np.ndarray], sizes: tuple[np.ndarray, np.ndarray, np.ndarray],
                rate: float) -> tuple[np.ndarray, np.ndarray, list]:
    """The plane inside `loops_xy` (first the outer loop) triangulated in a model of its own, its loops' segments
    kept as they are, its cells as the size map `sizes` asks ((x, y) grid lines and the sizes on the grid, x by y)
    and growing from the loops' own cells at `rate`: (points (n, 2), triangles (m, 3) as indices into them, each loop
    point's index)."""
    g = gmsh.model
    gx, gy, gs = sizes
    cap = float(gs.max())
    here = g.getCurrent()
    said = {k: gmsh.option.getNumber(k) for k in _PATCH_OPTIONS}
    view = None
    g.add("wall_tmp30_patch")
    try:
        geo = g.geo
        pts, lines, loop_tags = [], [], []
        for L in loops_xy:
            seg = np.linalg.norm(np.roll(L, -1, axis=0) - L, axis=1)
            lc = np.minimum(cap, 0.5 * (seg + np.roll(seg, 1)))
            p = [geo.addPoint(float(x), float(y), 0.0, float(max(h_, 1e-12))) for (x, y), h_ in zip(L, lc, strict=True)]
            ln = [geo.addLine(p[i], p[(i + 1) % len(p)]) for i in range(len(p))]
            loop_tags.append(geo.addCurveLoop(ln))
            pts.append(p)
            lines += ln
        geo.addPlaneSurface(loop_tags)
        geo.synchronize()
        for ln in lines:
            g.mesh.setTransfiniteCurve(ln, 2)
        from meshpipeline.engines import determinism as det
        gmsh.option.setNumber("Mesh.RandomSeed", int(det.GMSH_RANDOM_SEED))
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.0)
        gmsh.option.setNumber("Mesh.MeshSizeMax", float(cap))
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.RecombineAll", 0)
        # the cells grow from the loops' own cells at the wall's rate, never past the size map
        f = g.mesh.field.add("Extend")
        g.mesh.field.setNumbers(f, "CurvesList", lines)
        g.mesh.field.setNumber(f, "DistMax", float(cap) / max(rate, 1e-3))
        g.mesh.field.setNumber(f, "SizeMax", float(cap))
        g.mesh.field.setNumber(f, "Power", 1.0)
        view = gmsh.view.add("wall_tmp30_sizes")
        data = []
        for i in range(len(gx) - 1):
            for j in range(len(gy) - 1):
                for (a, b), (c, d), (e, k) in (((i, j), (i + 1, j), (i + 1, j + 1)), ((i, j), (i + 1, j + 1), (i, j + 1))):
                    data += [gx[a], gx[c], gx[e], gy[b], gy[d], gy[k], 0.0, 0.0, 0.0, gs[a, b], gs[c, d], gs[e, k]]
        gmsh.view.addListData(view, "ST", (len(gx) - 1) * (len(gy) - 1) * 2, [float(x) for x in data])
        fv = g.mesh.field.add("PostView")
        g.mesh.field.setNumber(fv, "ViewTag", view)
        fm = g.mesh.field.add("Min")
        g.mesh.field.setNumbers(fm, "FieldsList", [f, fv])
        g.mesh.field.setAsBackgroundMesh(fm)
        stop = ""
        for alg in PATCH_ALGORITHMS:
            gmsh.option.setNumber("Mesh.Algorithm", alg)
            g.mesh.clear([(2, t) for _d, t in g.getEntities(2)])
            try:
                g.mesh.generate(2)
            except Exception as exc:  # noqa: BLE001 - judged by the triangles made
                stop = str(exc)[:120]
            if len(g.mesh.getElementsByType(2)[0]):
                break
        else:
            raise _NoPatch(f"its plane could not be triangulated ({stop or 'no triangles'})")
        tags, xyz, _p = g.mesh.getNodes()
        index = {int(t): i for i, t in enumerate(tags)}
        P = np.asarray(xyz, float).reshape(-1, 3)[:, :2]
        T = np.asarray(g.mesh.getElementsByType(2)[1], np.int64).reshape(-1, 3)
        T = np.vectorize(index.__getitem__, otypes=[np.int64])(T) if len(T) else T
        at = [[index[int(g.mesh.getNodes(0, q)[0][0])] for q in p] for p in pts]
        if any(len(g.mesh.getElementsByType(1, ln)[0]) != 1 for ln in lines):
            raise _NoPatch("its plane's loops were cut")
        return P, T, at
    finally:
        if view is not None:
            gmsh.view.remove(view)
        g.remove()
        g.setCurrent(here)
        for k, v in said.items():
            gmsh.option.setNumber(k, v)


def _edge_keys(T: np.ndarray, base: int) -> np.ndarray:
    E = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    return E[:, 0] * base + E[:, 1]


def patch_face(gmsh, s: int, spec: dict) -> dict:
    """WALL-tmp30: face s (bare) filled from its own surface, its triangles and new nodes added to it; the record of
    the patch (where, how big, its triangles, its distance from the drawing). Raises (_NoPatch with the reason) when
    the patch cannot be made as asked; nothing is left on the face then, nor on the curves it gave cells."""
    seeded: list[int] = []
    try:
        return _patch_face(gmsh, s, spec, seeded)
    except Exception:
        gmsh.model.mesh.clear([(2, s)])
        if seeded:
            gmsh.model.mesh.clear([(1, c) for c in seeded])
        raise


def _patch_face(gmsh, s: int, spec: dict, seeded: list[int]) -> dict:
    g = gmsh.model
    h = float(spec["wall_m"]) * MM
    hmin = float(gmsh.option.getNumber("Mesh.MeshSizeMin")) or 0.0
    bb = np.asarray(g.getBoundingBox(2, s), float)
    size = float(np.linalg.norm(bb[3:] - bb[:3])) or h
    loops, info = _face_loops(gmsh, s, size, seeded, h)
    per = info["per"]
    UV = np.vstack([np.array([q[1] for q in L]) for L in loops])
    lo_uv, hi_uv = UV.min(axis=0), UV.max(axis=0)
    gu = np.linspace(lo_uv[0], hi_uv[0], PATCH_GRID)
    gv = np.linspace(lo_uv[1], hi_uv[1], PATCH_GRID)
    grid = np.array([(u, v) for u in gu for v in gv])
    d = np.asarray(g.getDerivative(2, s, grid.ravel().tolist()), float).reshape(-1, 6)
    nu, nv = np.linalg.norm(d[:, :3], axis=1), np.linalg.norm(d[:, 3:], axis=1)
    su, sv = _stretch(gmsh, s, np.vstack([grid, UV]))
    # the size map: the wall cell, finer where the face bends (as the wall's curvature sizing: N points a circle), in
    # the stretched plane as long as gives that size on the face along its most stretched way there
    bend = np.abs(np.asarray(g.getCurvature(2, s, grid.ravel().tolist()), float))
    n_pts = float(gmsh.option.getNumber("Mesh.MeshSizeFromCurvature"))
    aim = np.full(len(grid), h)
    if n_pts > 0:
        ok = np.isfinite(bend) & (bend > 0)
        aim[ok] = np.minimum(h, 2.0 * math.pi / (bend[ok] * n_pts))
    aim = np.maximum(aim, max(hmin, 1e-9 * size))
    ratio = np.minimum(np.where(nu > 0, su / np.maximum(nu, 1e-300), np.inf),
                       np.where(nv > 0, sv / np.maximum(nv, 1e-300), np.inf))
    ratio = np.where(np.isfinite(ratio), ratio, 1.0)
    gs = (aim * ratio).reshape(len(gu), len(gv))
    cap = float(gs.min())
    from meshpipeline.engines.bodyfit import plan as P
    rate = float(spec.get("growth_rate") or P.GROWTH_RATE)
    # the outer loop first, the holes moved by whole periods into its span
    xy = [np.array([q[1] for q in L]) * (su, sv) for L in loops]
    area = [0.5 * float(np.sum(L[:, 0] * np.roll(L[:, 1], -1) - np.roll(L[:, 0], -1) * L[:, 1])) for L in xy]
    order = sorted(range(len(loops)), key=lambda i: (-abs(area[i]), i))
    loops = [loops[i] for i in order]
    out_uv = np.array([q[1] for q in loops[0]])
    for i in range(1, len(loops)):
        L = np.array([q[1] for q in loops[i]])
        for k in (0, 1):
            if per[k] > 0:
                mid = 0.5 * (out_uv[:, k].min() + out_uv[:, k].max())
                L[:, k] += per[k] * round((mid - L[:, k].mean()) / per[k])
        loops[i] = [(n, uv) for (n, _o), uv in zip(loops[i], L, strict=True)]
    # a pole's stretch of the plane cut into pieces about a cell long (all on its node): the triangles on them fall
    # flat and are left out, the ones beside them fan round the pole
    for i, L in enumerate(loops):
        cut: list[tuple[int, np.ndarray]] = []
        for j, (n, uv) in enumerate(L):
            cut.append((n, uv))
            n2, uv2 = L[(j + 1) % len(L)]
            if n2 == n and n in info["poles"]:
                mid = 0.5 * (uv + uv2)
                here = float(gs[int(np.argmin(np.abs(gu - mid[0]))), int(np.argmin(np.abs(gv - mid[1])))])
                k = int(math.ceil(float(np.linalg.norm((uv2 - uv) * (su, sv))) / max(here, cap)))
                cut += [(n, uv + (uv2 - uv) * (q / k)) for q in range(1, k)]
        loops[i] = cut
    xy = [np.array([q[1] for q in L]) * (su, sv) for L in loops]
    Pxy, T, at = _plane_mesh(gmsh, xy, (gu * su, gv * sv, gs), rate)
    # the plane's triangles counter-clockwise; each plane point's node: a loop point's own, else a new node on the face
    a2 = ((Pxy[T[:, 1]] - Pxy[T[:, 0]])[:, 0] * (Pxy[T[:, 2]] - Pxy[T[:, 0]])[:, 1]
          - (Pxy[T[:, 1]] - Pxy[T[:, 0]])[:, 1] * (Pxy[T[:, 2]] - Pxy[T[:, 0]])[:, 0])
    if (a2 > 0).any() and (a2 < 0).any():
        raise _NoPatch("its plane's triangles are not all turned one way")
    if (a2 < 0).all():
        T = T[:, [0, 2, 1]]
    node = np.full(len(Pxy), -1, np.int64)
    for L, idx in zip(loops, at, strict=True):
        for (n, _uv), i in zip(L, idx, strict=True):
            if node[i] >= 0 and node[i] != n:
                raise _NoPatch("two of its loop points fell on one place of the plane")
            node[i] = n
    new = np.flatnonzero(node < 0)
    uv_new = Pxy[new] / (su, sv)
    x_new = np.asarray(g.getValue(2, s, uv_new.ravel().tolist())).reshape(-1, 3) if len(new) else np.zeros((0, 3))
    n0 = int(g.mesh.getMaxNodeTag()) + 1
    node[new] = np.arange(n0, n0 + len(new))
    TN = node[T]
    same = (TN[:, 0] == TN[:, 1]) | (TN[:, 1] == TN[:, 2]) | (TN[:, 2] == TN[:, 0])
    if same.any():
        # a triangle with two corners on a pole is flat: left out (its two other edges are one edge in space)
        rep = np.where(TN[:, 0] == TN[:, 1], TN[:, 0], np.where(TN[:, 1] == TN[:, 2], TN[:, 1], TN[:, 2]))
        if not {int(n) for n in rep[same]} <= info["poles"]:
            raise _NoPatch("a triangle of the patch fell flat")
        T, TN = T[~same], TN[~same]
    # the triangles in space: none flat, none turned against the face
    tags, xyz, _p = g.mesh.getNodes()
    X = np.zeros((max(int(tags.max()) if len(tags) else 0, n0 + len(new)) + 1, 3))
    X[np.asarray(tags, np.int64)] = np.asarray(xyz).reshape(-1, 3)
    X[node[new]] = x_new
    A, B, C = X[TN[:, 0]], X[TN[:, 1]], X[TN[:, 2]]
    nrm = np.cross(B - A, C - A)
    area3 = 0.5 * np.linalg.norm(nrm, axis=1)
    if (area3 <= 1e-12 * size * size).any():
        raise _NoPatch("a triangle of the patch has no area")
    uvc = (Pxy[T[:, 0]] + Pxy[T[:, 1]] + Pxy[T[:, 2]]) / 3.0 / (su, sv)
    d = np.asarray(g.getDerivative(2, s, uvc.ravel().tolist())).reshape(-1, 6)
    face_n = np.cross(d[:, :3], d[:, 3:])
    if not (np.einsum("ij,ij->i", nrm, face_n) > 0).all():
        raise _NoPatch("a triangle of the patch is turned against the face")
    # it closes on its curves' cells: each of their edges used once, a seam's twice, none more
    base = int(X.shape[0]) + 1
    keys, counts = np.unique(_edge_keys(TN, base), return_counts=True)
    once = {int(k) for k in keys[counts == 1]}
    want = {a * base + b for a, b in info["edges"]}
    seam = {a * base + b for a, b in info["seam_edges"]}
    if (counts > 2).any() or once != want or not seam <= {int(k) for k in keys[counts == 2]}:
        raise _NoPatch("the patch does not close on its curves' cells")
    # added to the face
    if len(new):
        g.mesh.addNodes(2, s, node[new].tolist(), x_new.ravel().tolist(), uv_new.ravel().tolist())
    e0 = int(g.mesh.getMaxElementTag()) + 1
    g.mesh.addElementsByType(s, 2, list(range(e0, e0 + len(TN))), TN.ravel().tolist())
    # its distance from the drawing: triangle middles and edge middles
    mids = np.vstack([(A + B + C) / 3.0, 0.5 * (A + B), 0.5 * (B + C), 0.5 * (C + A)])
    cp = np.asarray(g.getClosestPoint(2, s, mids.ravel().tolist())[0]).reshape(-1, 3)
    gap = np.linalg.norm(cp - mids, axis=1)
    used = X[np.unique(TN)]
    return {"face": int(s), "triangles": int(len(TN)), "new_nodes": int(len(new)), "seeded_curves": seeded,
            "poles": len(info["poles"]), "seam_curves": int(len(info["seam_edges"]) > 0),
            "at_mm": [round(float(x), 3) for x in (*used.min(axis=0), *used.max(axis=0))],
            "across_mm": round(float(np.linalg.norm(used.max(axis=0) - used.min(axis=0))), 3),
            "cell_mm": [round(float(aim.min()), 4), round(float(np.median(aim)), 4)], "gap": gap}


def patch_faces(gmsh, faces: list[int], spec: dict) -> tuple[list[int], dict]:
    """WALL-tmp30 on the bare faces `faces`: (faces patched, the record). A face's patch is kept only when, with the
    others, every edge on its curves is matched by exactly one neighbour edge and no edge inside it by any."""
    g = gmsh.model
    done: dict[int, dict] = {}
    failed: list[dict] = []
    for s in sorted(faces):
        try:
            done[s] = patch_face(gmsh, s, spec)
        except _NoPatch as exc:
            failed.append({"face": int(s), "why": str(exc)})
        except Exception as exc:  # noqa: BLE001 - a patch the kernel refuses is a face left bare
            failed.append({"face": int(s), "why": f"the patch stopped ({str(exc)[:120]})"})
    if done:
        # watertight with its neighbours: each edge of a patch used twice over the whole wall, never more
        per_face, all_t = {}, []
        for _d, f in g.getEntities(2):
            t = np.asarray(g.mesh.getElementsByType(2, f)[1], np.int64).reshape(-1, 3)
            per_face[int(f)] = t
            all_t.append(t)
        T = np.vstack(all_t)
        base = int(T.max()) + 1
        keys, counts = np.unique(_edge_keys(T, base), return_counts=True)
        for s in sorted(done):
            k = np.unique(_edge_keys(per_face[s], base))
            c = counts[np.searchsorted(keys, k)]
            if (c != 2).any():
                failed.append({"face": int(s), "why": f"{int((c != 2).sum())} of its edges are not matched once by "
                                                     "a neighbour"})
                done.pop(s)
                g.mesh.clear([(2, s)])
    gaps = np.concatenate([d["gap"] for d in done.values()]) if done else np.zeros(0)
    rec: dict = {"rule": RULE_FACE_PATCH, "faces": sorted(done)[:20], "count": len(done)}
    if done:
        rec.update(
            at_mm=[done[s]["at_mm"] for s in sorted(done)][:5],
            across_mm=[done[s]["across_mm"] for s in sorted(done)][:20],
            largest_mm=max(done[s]["across_mm"] for s in done),
            triangles=sum(done[s]["triangles"] for s in done),
            triangles_each=[done[s]["triangles"] for s in sorted(done)][:20],
            cell_mm=[done[s]["cell_mm"] for s in sorted(done)][:20],
            seeded_curves=sorted(c for s in done for c in done[s]["seeded_curves"])[:20],
            poles=sum(done[s]["poles"] for s in done),
            cad_gap_mm={"p50": round(float(np.percentile(gaps, 50)), 6),
                        "p99": round(float(np.percentile(gaps, 99)), 6), "max": round(float(gaps.max()), 6)})
    if failed:
        rec["not_patched"] = failed[:20]
    return sorted(done), rec


def patched_words(rec: dict | None) -> str:
    """WALL-tmp30's sentence ('' when no face was filled)."""
    bf = (rec or {}).get("bare_faces") if isinstance(rec, dict) else None
    pa = (bf or {}).get("patched") if isinstance(bf, dict) else None
    if not isinstance(pa, dict) or not pa.get("count"):
        return ""
    n = int(pa["count"])
    gap = max(float((pa.get("cad_gap_mm") or {}).get("max") or 0.0), 0.001)
    big = float(pa.get("largest_mm") or 0.0)
    if n == 1:
        return (f"1 face of the drawing could not be meshed as drawn; it was filled from its own surface "
                f"({big:.3g} mm across, within {gap:.2g} mm of the drawing).")
    return (f"{n} faces of the drawing could not be meshed as drawn; each was filled from its own surface "
            f"(largest {big:.3g} mm across, within {gap:.2g} mm of the drawing).")


def _mesh_wall_or_mend(gmsh, spec: dict, rec: dict) -> bool:
    """The wall's 2D mesh (_mesh_wall), going on past a face gmsh cannot mesh as drawn (its curves' cells do not close
    a loop, a face with no room, a periodic face it cannot open); the faces left bare are meshed again by
    MEND_FACE_ALGORITHM and specks of bare faces left out (WALL-tmp27), the faces still bare filled from their own
    surfaces where the fill closes watertight (WALL-tmp30). True when every face kept has its triangles,
    False with the record saying which faces stayed bare and where (the caller wraps the file). Any other stop is
    raised as before."""
    abort = gmsh.option.getNumber("General.AbortOnError")
    gmsh.option.setNumber("General.AbortOnError", 0)
    try:
        return _mesh_wall_mended(gmsh, spec, rec)
    finally:
        gmsh.option.setNumber("General.AbortOnError", abort)


def _mesh_wall_mended(gmsh, spec: dict, rec: dict) -> bool:
    first = ""
    try:
        _mesh_wall(gmsh, spec, rec, None)
    except Exception as exc:  # noqa: BLE001 - judged by what is left bare
        if not unmeshed_faces(gmsh):
            raise
        first = str(exc)[:160]
    bare = unmeshed_faces(gmsh)
    if not bare:
        return True
    out: dict = {"rule": RULE_JOIN, "mend_rule": RULE_FACE_MEND, "faces": bare[:20], "count": len(bare),
                 "why": first or "the 2D mesh left them bare",
                 "at_mm": [[round(x, 3) for x in gmsh.model.getBoundingBox(2, s)] for s in bare[:5]]}
    rec["bare_faces"] = out
    print(f"[surface] meshing again the {len(bare)} faces left bare", flush=True)
    for s in bare:
        gmsh.model.mesh.setAlgorithm(2, s, MEND_FACE_ALGORITHM)
    gmsh.model.mesh.clear()
    try:
        _mesh_wall(gmsh, spec, rec, None)
    except Exception as exc:  # noqa: BLE001
        out["again"] = str(exc)[:160]
    left = unmeshed_faces(gmsh)
    specks, kept, sizes = bare_specks(gmsh, left, SPECK_SHARE * float(spec["wall_m"]) * MM)
    if specks:
        out["specks"] = {"rule": RULE_FACE_MEND, "faces": specks[:20], "count": len(specks), "pieces": len(sizes),
                         "largest_mm": round(max(sizes), 4)}
        out["words"] = specks_words(rec)
    if kept:
        # WALL-tmp30: each face still bare filled from its own surface, conforming to its neighbours
        print(f"[surface] filling the {len(kept)} faces still bare from their own surfaces", flush=True)
        done, out["patched"] = patch_faces(gmsh, kept, spec)
        kept = [s for s in kept if s not in set(done)]
        if done:
            out["patched"]["words"] = patched_words(rec)
    out["left"] = len(kept)
    if not kept:
        out["mended"] = True
        return True
    out["kept_bare"] = kept[:20]
    rec["why"] = kept_bare_words(gmsh, kept)
    return False


def kept_bare_words(gmsh, kept: list[int]) -> str:
    """The faces that sent the part to the wrap, said with their count, size and where (WALL-tmp30): the user can
    find them in the drawing."""
    boxes = [gmsh.model.getBoundingBox(2, s) for s in kept]
    spans = [float(np.linalg.norm(np.subtract(b[3:], b[:3]))) for b in boxes]
    where = []
    for b in boxes[:3]:
        c = [0.5 * (b[i] + b[i + 3]) for i in range(3)]
        where.append(f"({c[0]:.0f}, {c[1]:.0f}, {c[2]:.0f}) mm")
    n = len(kept)
    size = f"{spans[0]:.3g} mm across" if n == 1 else f"{min(spans):.3g} to {max(spans):.3g} mm across"
    at = " and ".join(where) + (f" and {n - 3} more" if n > 3 else "")
    return (f"{n} {'face' if n == 1 else 'faces'} of the drawing ({size}, centred at {at}) could not be meshed as "
            f"drawn: {'its' if n == 1 else 'their'} edges do not close a loop around {'it' if n == 1 else 'them'}, "
            "so the part's surface is wrapped instead")


def _mark_sizes(gmsh, spec: dict, per: dict, h: float, rec: dict) -> list[dict]:
    from meshpipeline.engines.bodyfit import mark_sizing as MKS
    return MKS.apply(gmsh, spec, per, h, rec)


def surface(ws: Path, spec: dict, cad: dict, rec: dict) -> int:
    import gmsh

    (ws / FACES_WHY_FILE).unlink(missing_ok=True)       # only this run's faces are ever named
    # the wall's stage on one thread (_wall_threads)
    _start(gmsh, _wall_threads())
    try:
        gmsh.model.add("surf")
        _import_cad(gmsh, ws, cad)
        vols = gmsh.model.getEntities(3)
        loose = [s for _, s in gmsh.model.getEntities(2) if not len(gmsh.model.getAdjacencies(2, s)[0])]
        rec.update(volumes=len(vols), loose_faces=len(loose))
        if not vols or loose:
            rec.update(closed=False, open_edges=0, why="no closed solid" if not vols else "loose faces")
            return NOT_CLOSED
        if len(vols) > 1 and not join_solids(gmsh, ws, cad, rec,
                                             close_mm=JOIN_CLOSE_SHARE * float(spec.get("wall_m") or 0.0) * MM):
            # LAD-cfd-tmp6: no join kept the part - it is wrapped from the tessellation of all its faces
            rec.update(closed=False, open_edges=0, wrap_reason=WRAP_JOIN,
                       why=f"the part's {len(vols)} solids could not be joined into one body as drawn "
                           f"({rec['join'].get('why')})")
            return NOT_CLOSED
        shared = brep_shared_curves(gmsh)
        if shared and not spec.get("ground"):
            # LAD-cfd-tmp6: pieces touching along a line - no wall on them can be filled; wrapped before any meshing
            rec.update(closed=True, open_edges=0, brep_shared_curves=len(shared), non_manifold_edges=len(shared),
                       why=_shared_edges_words(len(shared)))
            return FOLDED
        if spec.get("ground"):
            return _surface_grounded(gmsh, ws, spec, rec)
        h, hmin = spec["wall_m"] * MM, spec["min_m"] * MM
        # PLAN-cfd-901: the curved faces' cells stop at a sixteenth of the wall cell, as the sharp edges' do
        from meshpipeline.engines.bodyfit import edge_sizing as ES
        hmin = ES.curve_floor(h, hmin, float(spec.get("edge_scale") or 1.0))   # ENG-tmp2: an edge ask lowers it
        rec["curve_floor_mm"] = round(hmin, 6)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", int(spec.get("curvature_points", 24)))
        gmsh.option.setNumber("Mesh.MeshSizeMax", h)
        gmsh.option.setNumber("Mesh.MeshSizeMin", hmin)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
        # WALL-tmp1: the second way meshes every face with MeshAdapt (it takes faces the Delaunay mesher stops on)
        gmsh.option.setNumber("Mesh.Algorithm", HEAL_ALGORITHM if HEAL[0] else 6)
        if HEAL[0]:
            rec["healed"] = {"rule": RULE_WALL, "options": dict(HEAL_OPTIONS), "algorithm": HEAL_ALGORITHM}
        # repeatable: the curves meshed on one thread. In parallel the same part gave a different wall from run to
        # run (rotor 00008237: 46,988 / 46,982 / 46,988 triangles, three different files); with the curves on one
        # thread three runs gave the same file, the surfaces still meshed in parallel (lab, 30 Nov)
        gmsh.option.setNumber("Mesh.MaxNumThreads1D", 1)
        # ...and the surfaces too: meshed twice in one process on 2 threads, the same plate gave 580,932 and 580,928
        # triangles (the wall refit's undo test, 30 Nov) - a wall re-mesh must give the same wall for the same input
        gmsh.option.setNumber("Mesh.MaxNumThreads2D", 1)
        gmsh.option.setNumber("Mesh.MinimumCirclePoints", 12)
        gmsh.option.setNumber("Mesh.MinimumCurvePoints", 3)
        # PLAN-cfd-10: finer at the body's sharp edges (trailing edges, tips, corners), growing back to the wall cell
        from meshpipeline.engines.bodyfit import edge_sizing as ES
        edge_rows = ES.switched(ES.sharp_curves(gmsh, None), spec)
        from meshpipeline.engines.bodyfit import plan as P
        rate = float(spec.get("growth_rate") or P.GROWTH_RATE)
        rows, tries, shared_log = edge_rows, 0, []
        from meshpipeline.engines.bodyfit import mark_sizing as MKS
        marked = None
        joined = None
        size_min = MKS.finest_mm(spec, hmin)
        while True:
            e_ids, rec["edges"] = ES.edge_fields(gmsh, rows, h=h, floor=hmin, rate=rate,
                                                 scale=float(spec.get("edge_scale") or 1.0))
            gmsh.option.setNumber("Mesh.MeshSizeMin", size_min)
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
            if e_ids or SMOOTH_WALL:
                # PLAN-cfd-10: the edge cells stay at the edges - gmsh's spreading of curve sizes across each face is
                # off (a car panel bordered by sharp edges took the edge cell all over it: 0.96 -> 0.26 mm, 4x the
                # cells), and the short curves keep the size that spreading gave them by fields of their own
                s_ids, s_rec = ES.short_fields(gmsh, ES.short_curve_rows(gmsh, h=h, floor=hmin), h=h, rate=rate)
                rec["edges"].update(s_rec)
                e_ids += s_ids
                gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
                if SMOOTH_WALL:
                    # PLAN-cfd-901: every face's cells grow from its curves' cells at the edge rate, never a jump
                    e_ids.append(ES.grade_field(gmsh, h=h, floor=hmin))
            ES.set_background(gmsh, e_ids)
            if not _mesh_wall_or_mend(gmsh, spec, rec):
                # LAD-cfd-tmp6: faces the wall mesh cannot cover as drawn - the file is wrapped, the record says which
                rec.update(closed=False, open_edges=0, wrap_reason=WRAP_FACES)
                try:
                    # WALL-tmp30: the wrap's sentence names those faces (count, size, where)
                    (ws / FACES_WHY_FILE).write_text(json.dumps({"words": str(rec.get("why") or "")}))
                except OSError:
                    pass
                return NOT_CLOSED
            rec["edges"].update(ES.edge_cells_on(gmsh, rows))
            per = {}
            for _, s in gmsh.model.getEntities(2):
                et, _t, en = gmsh.model.mesh.getElements(2, s)
                tt = [en[i].reshape(-1, 3) for i, t in enumerate(et) if t == 2]
                per[s] = np.vstack(tt).astype(np.int64) if tt else np.zeros((0, 3), np.int64)
            T = np.vstack(list(per.values()))
            n_shared, curves = ES.shared_edge_curves(gmsh, T)
            nxt = ES.retry_rows(rows, curves, tries) if n_shared else None
            if nxt is None:
                if spec.get(MKS.PLAN_KEY) and joined is None:
                    # the engineer's faces meshed as one: set as gmsh compounds on this wall, and the wall again
                    joined = MKS.compound(gmsh, spec, per, h, rec)
                    if joined:
                        print("[surface] faces set to mesh as one: meshing the wall again", flush=True)
                        ES.clear_fields(gmsh)
                        continue
                if spec.get(MKS.PLAN_KEY) and marked is None:
                    # VER-mark7: the picked faces found on this wall, and the wall meshed again with their sizes
                    marked = _mark_sizes(gmsh, spec, per, h, rec)
                    if marked:
                        # an edge asked coarser than its own cells: the engine's sharp-edge size there stands down
                        drop = MKS.curves_on_lines(gmsh, marked)
                        if drop:
                            rows = [r for r in rows if int(r.get("curve", -1)) not in drop]
                            rec["edges_handed_to_marks"] = sorted(drop)
                        print("[surface] the marked faces sized as asked: meshing the wall again", flush=True)
                        ES.clear_fields(gmsh)
                        continue
                break
            # rulebook 146: the edge cells never cost a wall (edge_sizing.SHARED_RETRIES)
            shared_log.append({"shared_edges": n_shared, "curves": sorted(curves), "sized_curves_next": len(nxt)})
            tries += 1
            print(f"[surface] edge cells sized again, try {tries}", flush=True)
            rows = nxt
            ES.clear_fields(gmsh)
        if shared_log:
            rec["edges"]["shared_edge_retries"] = shared_log
        ntag, ncoord, _ = gmsh.model.mesh.getNodes()
        X = np.zeros((int(ntag.max()) + 1, 3))
        X[ntag] = ncoord.reshape(-1, 3)
        if marked:
            rec["marks"] = MKS.built(marked, per, X)
        e = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
        _u, counts = np.unique(e, axis=0, return_counts=True)
        rec.update(triangles=int(len(T)), open_edges=int((counts == 1).sum()),
                   non_manifold_edges=int((counts > 2).sum()))
        if rec["open_edges"]:
            rec.update(closed=False, why="open edges")
            return NOT_CLOSED
        rec["closed"] = True
        if rec["non_manifold_edges"]:
            rec["why"] = _shared_edges_words(rec["non_manifold_edges"])
            return FOLDED
        rec["faces_flipped"] = _orient(gmsh, X, T, per)
        print("[surface] checking the wall for folds and crossings", flush=True)
        if _folded(gmsh, rec, None) or _crosses(gmsh, rec, None):
            return FOLDED
        _closed_cavities_left_out(gmsh, X, rec)
        Xw, Tw = _wall_mesh(gmsh, None)
        note_stage(ws, "wall_mend", "mending the wall")
        print("[surface] mending the wall", flush=True)
        Tc = _clean_wall(Xw, Tw, spec, rec)
        if Tc is not None:
            # the wall with its needles and caps mended (engines/bodyfit/wall_clean), single precision as gmsh writes
            _write_stl(ws / SURFACE_STL, Xw[Tc])
            return 0
        gmsh.option.setNumber("Mesh.StlOneSolidPerSurface", 0)
        gmsh.option.setNumber("Mesh.Binary", 1)
        for v in gmsh.model.getEntities(3):
            gmsh.model.removeEntities([v])
        gmsh.write(str(ws / SURFACE_STL))
        return 0
    finally:
        gmsh.finalize()


#: a body on the ground: the box's triangles (ground with the contact cut out of it, far field, inlet, outlet), written
#: by the surface stage beside the wall surface - millimetres, the points rounded as the wall's STL rounds them
BOX_FILE = "bodyfit_box.npz"
BOX_PATCHES = ("ground", "far", "inlet", "outlet")


def _box_face(bb_lo, bb_hi, lo, hi, tol) -> tuple[int, int] | None:
    """(axis, 0 = min side | 1 = max side) of the box plane a face lies in, or None (a face of the body)."""
    for d in range(3):
        for side, plane in ((0, lo[d]), (1, hi[d])):
            if abs(bb_lo[d] - plane) < tol and abs(bb_hi[d] - plane) < tol:
                return d, side
    return None


def box_patch(spec: dict, d: int, side: int) -> str:
    """The patch a box face is (one of BOX_PATCHES): the floor under a body on the ground, the faces the flow enters
    and leaves by when the intake split the far field into an inlet and an outlet, else the far field."""
    g = spec.get("ground") or {}
    if g and d == int(g["axis"]) and side == (0 if g["side"] == "min" else 1):
        return "ground"
    ax, sign = int(spec["flow_axis"]), int(spec.get("flow_sign") or 1)
    if spec.get("inlet_name") and spec.get("outlet_name") and d == ax:
        return "inlet" if side == (0 if sign > 0 else 1) else "outlet"
    return "far"


def _surface_grounded(gmsh, ws: Path, spec: dict, rec: dict) -> int:
    """LAD-cfd-20, THE BODY ON THE GROUND (the floor where the plan put it, engines/ground_contact's height): the fluid is the
    far-field box less the body, cut in the CAD kernel - what lies under the floor goes, and where the body meets the
    floor the floor has the contact cut out of it, its edge the wall's own. The wall, the floor and the box's other
    faces are meshed in one model, so the floor's nodes along the contact are the wall's. The wall (open along the
    contact) -> SURFACE_STL; the box -> BOX_FILE."""
    occ = gmsh.model.occ
    vols = [t for _, t in gmsh.model.getEntities(3)]
    lo = [v * MM for v in spec["domain_min"]]
    hi = [v * MM for v in spec["domain_max"]]
    span = max(h_ - l_ for l_, h_ in zip(lo, hi, strict=True))
    tol = 1e-6 * span
    # LAD-cfd-27: a copy of the body for a second cut, should the first keep the body's own face on the floor
    spare = occ.copy([(3, v) for v in vols])

    def cut() -> tuple[list[int], dict[int, tuple[int, int] | None]]:
        box = occ.addBox(lo[0], lo[1], lo[2], hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])
        out, _m = occ.cut([(3, box)], [(3, v) for v in vols])
        occ.synchronize()
        fl = [t for d, t in out if d == 3]
        fc: dict[int, tuple[int, int] | None] = {}
        for _, s in gmsh.model.getBoundary([(3, t) for t in fl], oriented=False):
            bb = gmsh.model.getBoundingBox(2, abs(s))
            fc[abs(s)] = _box_face(bb[:3], bb[3:], lo, hi, tol)
        return fl, fc
    fluid, faces = cut()
    fluid, faces = _closed_pockets_left_out(gmsh, spec, rec, fluid, faces)
    over = _floor_overlap(gmsh, faces, spec, lo, hi)
    if over > 0 and len(fluid) == 1:
        # the cut kept the body's face lying in the floor as well as the whole floor under it (00061861, 00062024: a
        # seated body whose part under the floor meets the rest in that plane): the floor covers the contact twice and
        # the filler fills between the two sheets with flat cells. The same cut with a fuzzy tolerance a hundred
        # millionth of the box imprints the contact on the floor
        rec["contact_recut"] = {"floor_overlap_mm2": round(over, 6)}
        occ.remove([(3, t) for t in fluid], recursive=True)
        vols = [t for _, t in spare]
        spare = []
        gmsh.option.setNumber("Geometry.ToleranceBoolean", CONTACT_FUZZ * span)
        try:
            fluid, faces = cut()
            fluid, faces = _closed_pockets_left_out(gmsh, spec, rec, fluid, faces)
        finally:
            gmsh.option.setNumber("Geometry.ToleranceBoolean", 0.0)
        over = _floor_overlap(gmsh, faces, spec, lo, hi)
        rec["contact_recut"]["floor_overlap_after_mm2"] = round(over, 6)
    if spare:
        occ.remove(spare, recursive=True)
        occ.synchronize()
    rec["fluid_volumes"] = len(fluid)
    if len(fluid) != 1:
        rec["why"] = f"the box less the body gave {len(fluid)} fluid volumes"
        return FAILED
    if over > 0:
        rec["why"] = CONTACT_WORDS
        return FAILED
    wall = [s for s, f in faces.items() if f is None]
    rec["wall_faces"] = len(wall)
    if not wall:
        rec["why"] = "the body lies wholly under the floor"
        return FAILED
    h, hmin, hfar = spec["wall_m"] * MM, spec["min_m"] * MM, spec["far_m"] * MM
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    hmin = ES.curve_floor(h, hmin, float(spec.get("edge_scale") or 1.0))    # PLAN-cfd-901, ENG-tmp2
    rec["curve_floor_mm"] = round(hmin, 6)
    field = gmsh.model.mesh.field

    def fields_for(rows: list[dict]) -> None:
        f1 = field.add("Distance")
        field.setNumbers(f1, "SurfacesList", wall)
        field.setNumber(f1, "Sampling", 40)
        f2 = field.add("MathEval")
        field.setString(f2, "F", f"min({hfar:.9g}, {h:.9g} + {float(spec['growth_rate']):.9g}*F{f1})")
        fields = [f2]
        # PLAN-cfd-10: finer at the body's sharp edges (wall-to-wall curves only: not the contact with the floor)
        e_ids, rec["edges"] = ES.edge_fields(gmsh, rows, h=h, floor=hmin, rate=float(spec["growth_rate"]),
                                             scale=float(spec.get("edge_scale") or 1.0))
        fields += e_ids
        if SMOOTH_WALL:
            # PLAN-cfd-901: the wall faces' cells grow from their curves' cells (the box's faces keep their own sizes)
            fields.append(ES.grade_field(gmsh, h=h, floor=hmin, surfaces=wall))
        if spec.get("wake_min") and spec.get("wake_max"):
            wl = [v * MM for v in spec["wake_min"]]
            wh = [v * MM for v in spec["wake_max"]]
            fb = field.add("Box")
            field.setNumber(fb, "VIn", float(spec["wake_m"]) * MM)
            field.setNumber(fb, "VOut", hfar)
            for key, v in zip(("XMin", "YMin", "ZMin", "XMax", "YMax", "ZMax"), [*wl, *wh], strict=True):
                field.setNumber(fb, key, v)
            field.setNumber(fb, "Thickness", 0.5 * (wh[spec["flow_axis"]] - wl[spec["flow_axis"]]))
            fields.append(fb)
        fields += region_fields(field, spec, hfar)
        fm = field.add("Min")
        field.setNumbers(fm, "FieldsList", fields)
        field.setAsBackgroundMesh(fm)
        gmsh.option.setNumber("Mesh.MeshSizeMin", size_min)

    from meshpipeline.engines.bodyfit.mark_sizing import finest_mm
    size_min = finest_mm(spec, hmin)
    edge_rows = ES.switched(ES.sharp_curves(gmsh, set(wall)), spec)
    fields_for(edge_rows)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", int(spec.get("curvature_points", 24)))
    gmsh.option.setNumber("Mesh.MeshSizeMax", hfar)
    gmsh.option.setNumber("Mesh.MeshSizeMin", size_min)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    gmsh.option.setNumber("Mesh.Algorithm", 6)
    # repeatable: curves AND surfaces on one thread here - with the distance field the surfaces meshed in parallel
    # gave a different wall run to run (the lab's car on the ground: three runs, three walls; on one thread, one)
    gmsh.option.setNumber("Mesh.MaxNumThreads1D", 1)
    gmsh.option.setNumber("Mesh.MaxNumThreads2D", 1)
    gmsh.option.setNumber("Mesh.MinimumCirclePoints", 12)
    gmsh.option.setNumber("Mesh.MinimumCurvePoints", 3)

    def triangles() -> dict:
        per_ = {}
        for s in faces:
            et, _t, en = gmsh.model.mesh.getElements(2, s)
            tt = [en[i].reshape(-1, 3) for i, t in enumerate(et) if t == 2]
            per_[s] = np.vstack(tt).astype(np.int64) if tt else np.zeros((0, 3), np.int64)
        return per_
    rows, tries, shared_log = edge_rows, 0, []
    from meshpipeline.engines.bodyfit import mark_sizing as MKS
    marked = joined = None
    while True:
        _mesh_wall(gmsh, spec, rec, wall)
        rec["edges"].update(ES.edge_cells_on(gmsh, rows))
        per = triangles()
        n_shared, curves = ES.shared_edge_curves(gmsh, np.vstack(list(per.values())))
        nxt = ES.retry_rows(rows, curves, tries) if n_shared else None
        if nxt is None:
            on_wall = {s: per[s] for s in wall}
            if spec.get(MKS.PLAN_KEY) and joined is None:
                # the engineer's faces meshed as one, on the grounded wall as in free air
                joined = MKS.compound(gmsh, spec, on_wall, h, rec)
                if joined:
                    print("[surface] faces set to mesh as one: meshing the wall again", flush=True)
                    ES.clear_fields(gmsh)
                    fields_for(rows)
                    continue
            if spec.get(MKS.PLAN_KEY) and marked is None:
                # VER-mark7 on the grounded wall: the engineer's sizes on faces, edges and spots
                marked = _mark_sizes(gmsh, spec, on_wall, h, rec)
                if marked:
                    drop = MKS.curves_on_lines(gmsh, marked)
                    if drop:
                        rows = [r for r in rows if int(r.get("curve", -1)) not in drop]
                        rec["edges_handed_to_marks"] = sorted(drop)
                    print("[surface] the marked faces sized as asked: meshing the wall again", flush=True)
                    ES.clear_fields(gmsh)
                    fields_for(rows)
                    continue
            break
        # rulebook 146: the edge cells never cost a wall (edge_sizing.SHARED_RETRIES)
        shared_log.append({"shared_edges": n_shared, "curves": sorted(curves), "sized_curves_next": len(nxt)})
        tries += 1
        rows = nxt
        ES.clear_fields(gmsh)
        fields_for(rows)
    if shared_log:
        rec["edges"]["shared_edge_retries"] = shared_log
    ntag, ncoord, _ = gmsh.model.mesh.getNodes()
    X = np.zeros((int(ntag.max()) + 1, 3))
    X[ntag] = ncoord.reshape(-1, 3)
    if marked:
        rec["marks"] = MKS.built(marked, {s: per[s] for s in wall}, X)
    T = np.vstack(list(per.values()))
    e = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    _u, counts = np.unique(e, axis=0, return_counts=True)
    rec.update(triangles=int(sum(len(per[s]) for s in wall)), box_triangles=int(len(T) - sum(len(per[s]) for s in wall)),
               open_edges=int((counts == 1).sum()), non_manifold_edges=int((counts > 2).sum()))
    if rec["non_manifold_edges"]:
        rec["why"] = _shared_edges_words(rec["non_manifold_edges"])
        return FOLDED
    if rec["open_edges"]:
        rec["why"] = "the wall and the floor did not close on each other"
        return FAILED
    rec["closed"] = True
    rec["faces_flipped"] = _orient(gmsh, X, T, per, fluid=True)
    if _folded(gmsh, rec, wall) or _crosses(gmsh, rec, wall):
        return FOLDED
    per = triangles()
    # the points as the wall's STL keeps them (single precision), so the box's contact nodes are the wall's exactly
    X32 = X.astype(np.float32).astype(float)
    Tw = np.vstack([per[s] for s in wall])
    # the wall's needles and caps mended (engines/bodyfit/wall_clean); the box's nodes - the contact among them - stay
    box_nodes = np.zeros(len(X), bool)
    for s, f in faces.items():
        if f is not None and len(per[s]):
            box_nodes[per[s].ravel()] = True
    Tc = _clean_wall(X32, Tw, spec, rec, fixed=box_nodes)
    if Tc is not None:
        Tw = Tc
    _write_stl(ws / SURFACE_STL, X32[Tw])
    patch_tris: dict[str, list[np.ndarray]] = {p: [] for p in BOX_PATCHES}
    for s, f in faces.items():
        if f is not None and len(per[s]):
            patch_tris[box_patch(spec, *f)].append(per[s])
    Tb = np.vstack([np.vstack(v) for v in patch_tris.values() if v])
    code = np.concatenate([np.full(sum(len(x) for x in v), k) for k, v in enumerate(patch_tris.values()) if v])
    used, Tl = np.unique(Tb, return_inverse=True)
    np.savez(ws / BOX_FILE, points=X32[used], tris=Tl.reshape(-1, 3).astype(np.int64), patch=code.astype(np.int64))
    rec["ground_triangles"] = int((code == 0).sum())
    # LAD-cfd-27, the guard: the floor as meshed is the box's floor less the body's footprint, no more (a floor sheet
    # under the body is filled with flat cells) and no less
    ax_ = int(spec["ground"]["axis"])
    oth = [d for d in range(3) if d != ax_]
    rect = (hi[oth[0]] - lo[oth[0]]) * (hi[oth[1]] - lo[oth[1]])
    Xs = X32[Tw]
    nw = 0.5 * np.cross(Xs[:, 1] - Xs[:, 0], Xs[:, 2] - Xs[:, 0])
    # the wall faces out of the body: closed with its footprint (facing down into the floor) its area sums to nothing
    foot = float(nw[:, ax_].sum()) * (1.0 if spec["ground"]["side"] == "min" else -1.0)
    Xg = X32[np.vstack(patch_tris["ground"])] if patch_tris["ground"] else np.zeros((0, 3, 3))
    floor_area = float(0.5 * np.linalg.norm(np.cross(Xg[:, 1] - Xg[:, 0], Xg[:, 2] - Xg[:, 0]), axis=1).sum())
    rec["floor"] = {"area_mm2": round(floor_area, 6), "box_floor_mm2": round(rect, 6), "footprint_mm2": round(foot, 6),
                    "rule": RULE_CONTACT}
    if abs(floor_area + foot - rect) > CONTACT_AREA_TOL * rect:
        rec["why"] = CONTACT_WORDS
        return FAILED
    contact = np.isclose(X32[np.unique(Tw)][:, int(spec["ground"]["axis"])],
                         float(spec["ground"]["at_m"]) * MM, atol=tol, rtol=0.0)
    rec["contact_nodes"] = int(contact.sum())
    return 0


RULE_POCKET = "LAD-cfd-28"


def pocket_words(pockets: list[dict], where: str = "under") -> str:
    """The user's line for the air pockets the body and the floor ("under" the part) or the body alone ("inside" it)
    close off (LAD-cfd-28)."""
    if not pockets:
        return ""
    each = "; ".join(f"{p['volume_mm3']:,.0f} mm3 at ({p['at_mm'][0]:.1f}, {p['at_mm'][1]:.1f}, {p['at_mm'][2]:.1f})"
                     for p in pockets[:3])
    more = f" and {len(pockets) - 3} more" if len(pockets) > 3 else ""
    if len(pockets) == 1:
        return f"a pocket of air {where} the part is closed off from the flow and was left out: {each}"
    return (f"{len(pockets)} pockets of air {where} the part are closed off from the flow and were left out: "
            f"{each}{more}")


def _closed_cavities_left_out(gmsh, X: np.ndarray, rec: dict) -> None:
    """LAD-cfd-28 in the air: a closed shell of the wall facing inward (a void sealed inside the part - its signed
    volume, with the wall facing the fluid, is negative) bounds air no flow reaches; its faces are taken off the
    wall, with any shell inside it, and the record says how much and where. HXT cannot fill round them either: the
    void and the part are two regions bounded by the one wall (00015480: three voids, 'duplicate volume', no fill)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    ents = [s for _, s in gmsh.model.getEntities(2)]
    per: dict[int, np.ndarray] = {}
    for s in ents:
        et, _t, en = gmsh.model.mesh.getElements(2, s)
        tt = [en[i].reshape(-1, 3) for i, t in enumerate(et) if t == 2]
        per[s] = np.vstack(tt).astype(np.int64) if tt else np.zeros((0, 3), np.int64)
    T = np.vstack(list(per.values()))
    owner = np.concatenate([np.full(len(per[s]), s) for s in ents])
    n = len(X)
    g = coo_matrix((np.ones(2 * len(T)), (np.concatenate([T[:, 0], T[:, 1]]), np.concatenate([T[:, 1], T[:, 2]]))),
                   shape=(n, n))
    k, lab = connected_components(g, directed=False)
    if k < 2:
        return
    tl = lab[T[:, 0]]
    tri = X[T]
    six_v = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2]))
    vol = np.bincount(tl, weights=six_v, minlength=k) / 6.0
    shells = [c for c in range(k) if (tl == c).any()]
    voids = [c for c in shells if vol[c] < 0]
    if not voids:
        return
    drop = set(voids)
    # a shell inside a void (a part within the hollow) is sealed off with it: one of its points inside the void's box
    # and inside the void by a ray's crossings
    for c in shells:
        if c in drop:
            continue
        p = X[T[tl == c][0, 0]]
        for v in voids:
            tv = tri[tl == v]
            lo, hi = tv.reshape(-1, 3).min(axis=0), tv.reshape(-1, 3).max(axis=0)
            if (p > lo).all() and (p < hi).all() and _ray_parity(p, tv):
                drop.add(c)
                break
    pockets = []
    for c in sorted(drop):
        if vol[c] < 0:
            # the void's centroid: the tetrahedra from the origin to each face, weighted by their signed volumes
            w = six_v[tl == c]
            cen = (tri[tl == c].sum(axis=1) / 4.0 * w[:, None]).sum(axis=0) / float(w.sum())
            pockets.append({"volume_mm3": round(float(-vol[c]), 3), "at_mm": [round(float(x), 3) for x in cen]})
    gone = sorted({int(s) for s in owner[np.isin(tl, list(drop))]})
    # gmsh keeps a surface a volume still holds: the volumes go first (the stage writes the surfaces alone anyway)
    for v in gmsh.model.getEntities(3):
        gmsh.model.removeEntities([v])
    gmsh.model.removeEntities([(2, s) for s in gone])
    rec["triangles"] = int((~np.isin(tl, list(drop))).sum())
    rec["closed_pockets"] = {"rule": RULE_POCKET, "pockets": pockets, "faces_left_out": len(gone),
                             "words": pocket_words(pockets, "inside")}


def _ray_parity(p: np.ndarray, tri: np.ndarray) -> bool:
    """Whether point p is inside the closed triangle shell tri (m, 3, 3): odd crossings of a ray from it (a slanted
    direction, off the axes)."""
    d = np.array([0.5773, 0.5774, 0.5775])
    e1, e2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(det) > 1e-300
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = p - tri[:, 0]
    u = inv * np.einsum("ij,ij->i", s, h)
    q = np.cross(s, e1)
    v = inv * (q @ d)
    t = inv * np.einsum("ij,ij->i", e2, q)
    return bool((ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0)).sum() % 2)


def _closed_pockets_left_out(gmsh, spec: dict, rec: dict, fluid: list[int],
                             faces: dict[int, tuple[int, int] | None]) -> tuple[list[int], dict]:
    """LAD-cfd-28, A POCKET THE BODY AND THE FLOOR CLOSE OFF: of the box less the body, the flow is the volume that
    reaches the far field (a face on the inlet, the outlet or the far-field box faces); a volume bounded by the body
    and the floor alone (an upturned cup on the ground) is sealed off from it - no air moves through it - so it is
    left out: its faces go with it (none of them bounds the flow), and the record says how much and where. Two or
    more volumes reaching the far field (the body splits the box) are left as they are: the stage stops on them."""
    if len(fluid) < 2:
        return fluid, faces
    occ = gmsh.model.occ
    reach = []
    for v in fluid:
        bnd = [abs(s) for _, s in gmsh.model.getBoundary([(3, v)], oriented=False)]
        on_box = [f for f in (faces.get(s) for s in bnd) if f is not None]
        reach.append(any(box_patch(spec, *f) != "ground" for f in on_box))
    keep = [v for v, r in zip(fluid, reach, strict=True) if r]
    if len(keep) != 1:
        return fluid, faces
    pockets = []
    for v in fluid:
        if v == keep[0]:
            continue
        pockets.append({"volume_mm3": round(float(occ.getMass(3, v)), 3),
                        "at_mm": [round(float(x), 3) for x in occ.getCenterOfMass(3, v)]})
    occ.remove([(3, v) for v in fluid if v != keep[0]], recursive=True)
    occ.synchronize()
    kept = {abs(s) for _, s in gmsh.model.getBoundary([(3, keep[0])], oriented=False)}
    rec["closed_pockets"] = {"rule": RULE_POCKET, "pockets": pockets, "words": pocket_words(pockets)}
    return keep, {s: f for s, f in faces.items() if s in kept}


RULE_CONTACT = "LAD-cfd-27"
#: LAD-cfd-27: the grounded box cut's second try, a fuzzy tolerance of this share of the box (any nonzero value imprinted
#: the contact on the lab's two bodies: 1e-8 .. 1e-5 alike)
CONTACT_FUZZ = 1e-8
#: the floor as meshed against the box's floor less the footprint, as a share of the box's floor
CONTACT_AREA_TOL = 1e-6
CONTACT_WORDS = ("the floor under the body could not be cut to the body's footprint (the CAD kernel left the floor "
                 "whole under it), so the fill would make flat cells there; hex core steps aside")


def _floor_overlap(gmsh, faces: dict, spec: dict, lo: list, hi: list) -> float:
    """How much more than the box's floor the floor faces of the cut cover (mm2, 0 when they fit): a cut that kept the
    body's own face lying in the floor as well as the whole floor under it covers the contact twice."""
    ax_ = int(spec["ground"]["axis"])
    oth = [d for d in range(3) if d != ax_]
    rect = (hi[oth[0]] - lo[oth[0]]) * (hi[oth[1]] - lo[oth[1]])
    area = sum(gmsh.model.occ.getMass(2, s) for s, f in faces.items()
               if f is not None and box_patch(spec, *f) == "ground")
    return max(0.0, float(area) - rect * (1.0 + CONTACT_AREA_TOL))


def _write_stl(path: Path, tri: np.ndarray) -> None:
    """A binary STL of triangles (n, 3, 3), as gmsh writes one (single precision)."""
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1)[:, None], 1e-300)
    rows = np.zeros(len(tri), dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    rows["n"], rows["v"] = n, tri
    path.write_bytes(b"bodyfit".ljust(80, b" ") + np.uint32(len(tri)).tobytes() + rows.tobytes())


def read_box(ws: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(points mm, triangles, patch index into BOX_PATCHES) of a grounded body's box (BOX_FILE)."""
    z = np.load(ws / BOX_FILE)
    return z["points"].astype(float), z["tris"].astype(np.int64), z["patch"].astype(np.int64)


def _orient(gmsh, X, T, per, fluid: bool = False) -> int:
    """Every CAD face's triangles out of the body: a few points just off each face's largest triangles, tested
    inside or outside the closed shell (the lab's test); a face whose points fall inside is turned. `fluid`: the
    shell is the fluid's (box less body), and a face whose points fall OUTSIDE it is turned - every face then faces
    into the fluid."""
    import pyvista as pv
    shell = pv.PolyData(X, np.hstack([np.full((len(T), 1), 3), T]).ravel())
    diag = float(np.linalg.norm(X[T.ravel()].max(axis=0) - X[T.ravel()].min(axis=0)))
    tests, owners = [], []
    for s, t in per.items():
        if not len(t):
            continue
        a, b, c = X[t[:, 0]], X[t[:, 1]], X[t[:, 2]]
        n = np.cross(b - a, c - a)
        area = 0.5 * np.linalg.norm(n, axis=1)
        k = np.argsort(-area)[:5]
        nn = n[k] / np.maximum(np.linalg.norm(n[k], axis=1)[:, None], 1e-30)
        eps = np.minimum(1e-3 * diag, 0.05 * np.sqrt(area[k]))[:, None]
        tests.append((a[k] + b[k] + c[k]) / 3 + eps * nn)
        owners += [s] * len(k)
    sel = pv.PolyData(np.vstack(tests)).select_enclosed_points(shell, tolerance=1e-9, check_surface=False)
    inside = np.asarray(sel["SelectedPoints"]).astype(bool)
    if fluid:
        inside = ~inside
    owners_a = np.asarray(owners)
    flip = [s for s in per if (owners_a == s).any() and inside[owners_a == s].mean() > 0.5]
    if flip:
        gmsh.model.mesh.reverse([(2, s) for s in flip])
    return len(flip)


#: route A2 (LAD-cfd-18): the places the layers are given up at, written by the runner (metres)
COLLAPSE_FILE = "bodyfit_collapse.json"
#: the smallest layer height scale: a stack thinner than this is collapsed, not removed (gmsh grows the same count of
#: layers over the whole wall; a node's stack can only be made thinner)
MIN_SCALE = 0.02
#: route P: the optimisers run on the tetrahedra after the fill (inside nodes only)
P_ROUTES = ("P", "P1")
#: ROUTE P'S MEMORY, measured (testlab-7, 30 Nov, after the memory work; seven parts, 0.4 to 21.6 M cells): the
#: stage's peak is about 0.4 GB + 0.33 KB per cell of the mesh it writes (the stitch of every cell's faces is the
#: peak). Before the stage only the wall (triangles x layers: the prisms) and the plan's own cell count are known,
#: and the plan can be far off (00116175: 15 M tetrahedra against 1.1 M planned; 7.4 GB peak against 7.6 M cells
#: estimated, 0.97 KB each), so the first check takes 1.2 KB per estimated cell; once the fill is made the cells are
#: known and the stitch's own share is checked again (P_STITCH_PER_CELL, measured 0.23-0.30 KB a cell).
P_MEM_FLOOR = 0.6e9
P_MEM_PER_CELL = 1200.0
P_STITCH_FLOOR = 0.3e9
P_STITCH_PER_CELL = 400.0


def p_memory_estimate(wall_triangles: int, layers: float, plan_cells: float) -> tuple[float, float]:
    """(bytes, cells) route P is expected to need at most on a wall of `wall_triangles` with `layers` layers (a mean
    over the wall where it is counted per spot)."""
    cells = float(wall_triangles) * max(float(layers), 0.0) + max(float(plan_cells), 0.0)
    return P_MEM_FLOOR + P_MEM_PER_CELL * cells, cells


def _wall_triangles(ws: Path) -> int:
    """The wall's triangle count, read from the binary STL's header."""
    with open(ws / SURFACE_STL, "rb") as fh:
        head = fh.read(84)
    return int(np.frombuffer(head[80:84], dtype="<u4")[0]) if len(head) == 84 else 0


def _memory_room() -> float | None:
    """Bytes this machine has to spare: the memory guard's share of its limit, less what is in use (None: unknown).
    LAD-cfd-tmp71: route P's plan no longer reads it (tier_room does); left for the wall's own aim (WALL-tmp2)."""
    from meshpipeline.sandbox.liveness import MEMORY_GUARD_SHARE, memory_in_use
    got = memory_in_use()
    if got is None or got[1] <= 0:
        return None
    return MEMORY_GUARD_SHARE * got[1] - got[0]


#: WALL-tmp21: the wall's aim is planned from a memory that is a number of the PLAN, never of the box it runs on, less
#: this allowance for the stage itself.
PLAN_SELF_BYTES = 1024.0 ** 3
#: WALL-tmp33: that memory is what the product gives a job of the plan's cells (contracts/mesh_machine: the machine
#: route_cells sends `estimated_cells` to - the standard machine, the speed machine or the ladder's - at its usable
#: share). Before, the slot's own limit was read: the same file gave a different wall on a 14 GB lab slot than on the
#: product's 128 GB machine. A box with less than that is not planned for: its step runs out of memory and says so.
RULE_MEM_PLAN = "WALL-tmp33"


def _memory_plan_room(spec: dict | None = None) -> float | None:
    """WALL-tmp33: the bytes the wall's aim plans by - the usable memory of the machine the product gives a plan of
    spec["estimated_cells"] cells, less PLAN_SELF_BYTES. The same plan gives the same number on any box."""
    from meshpipeline.contracts import mesh_machine as MM
    n = max(float((spec or {}).get("estimated_cells") or 0.0), 0.0)
    if n <= MM.normal_cells() and n < MM.SPEED_CELLS:
        machine = None                                  # the standard machine (route_cells moves nothing)
    else:
        d = MM.for_time(MM.for_cells(n), planned_s=None, wall_s=0.0, cells=n)
        machine = MM._by_name(d.get("machine")) if d.get("where") == "gce" else None
    return MM.usable_gib(machine) * 1024.0 ** 3 - PLAN_SELF_BYTES


#: LAD-cfd-tmp71, THE PLAN'S MACHINE, NEVER THE BOX (the owner: the same input gives the same mesh on any machine):
#: route P plans its layers and its stitch against the memory the PRODUCT gives a job of this planned size
#: (contracts/mesh_machine: the standard machine, or the VM that RUN-9 / RUN-13 send a plan of these cells to) - a
#: number from the plan, never the live memory of the box the job happens to run on. Before, the room was read live
#: (memory_in_use): a 14 GB lab slot and a 40 GB one could plan different layer counts for the same part, and the same
#: box planned differently under load. When the real box has less than its tier, the step is stopped by the memory
#: guard and said as memory, so the product's own step up (RUN-3) runs the SAME plan on the next machine - nothing
#: coarsened; in the lab the run ends "slot too small" instead of giving a different mesh.
RULE_TIER = "LAD-cfd-tmp71"
#: what route P's stage holds besides the stitch once the fill is made, per cell (the stage's measured peak is about
#: 0.4 GB + 0.33 KB a cell, the stitch's own share 0.23-0.30 KB a cell): held = P_MEM_FLOOR + this x cells
P_HELD_PER_CELL = 100.0


def tier_cells(spec: dict) -> int:
    """The planned cells the product routes this job's machine by (bodyfit/driver._route_machine: the plan's estimated
    cells)."""
    try:
        return max(0, int(float(spec.get("estimated_cells") or 0)))
    except (TypeError, ValueError):
        return 0


def tier_decision(spec: dict) -> dict:
    """The machine decision the product makes for a plan of tier_cells (as mesh_machine.route_cells, before the run)."""
    from meshpipeline.contracts import mesh_machine as MM
    cells = tier_cells(spec)
    return MM.for_time(MM.for_cells(cells, why="the planned cells"), planned_s=None, wall_s=0.0, cells=cells)


def tier_cpus(spec: dict) -> int:
    """LAD-cfd-tmp73: the threads a stage of this plan runs on - the vCPUs of the plan's machine (tier_decision), never
    the cores of the box the job happens to be on (the fill itself stays on one thread, LAD-cfd-tmp28)."""
    from meshpipeline.contracts import mesh_machine as MM
    return max(1, int(MM.cpus_of(tier_decision(spec))))


#: LAD-cfd-tmp77, A PLAN TOO BIG FOR ITS MACHINE GOES UP A MACHINE, NEVER DOWN A SIZE: when route P's planned memory
#: is more than the plan's own machine holds, the plan is kept and priced on the product's next machines in order
#: (mesh_machine.step_up, as the product moves a run that ran out of memory) - the run on the smaller machine ends out of
#: memory and the product runs the same plan one machine up. Only when the LARGEST machine cannot hold it are fewer
#: layers built (by count, told with the numbers). Before, the plan's machine was the last word, and route P was cut
#: or skipped there (then the wrap went a size coarser).
RULE_TIER_UP = "LAD-cfd-tmp77"


def _room_of(d: dict) -> tuple[float, float]:
    """(bytes a stage may use, the job's files GiB held in the same memory) on the machine of decision d."""
    from meshpipeline.contracts import mesh_machine as MM
    gib = MM.USABLE_SHARE * float(d.get("memory_gib") or MM.CLOUD_RUN_GIB)
    files = float(d.get("workspace_gib") or 0.0) if d.get("where") != "gce" else 0.0
    return max(gib - files, 0.0) * 2**30, files


def tier_room(spec: dict, need: float | None = None) -> tuple[float, dict]:
    """LAD-cfd-tmp71: (bytes, record) a stage of this plan may use: the usable memory of the machine the product gives a
    plan of tier_cells (mesh_machine.for_cells, then for_time's RUN-13 rule, as route_cells routes it before the run),
    less, on the standard machine, whose memory also holds the job's files, the files a plan of that size writes.
    LAD-cfd-tmp77: with `need` (bytes) more than that, the product's next machines in order (step_up) until one holds
    it - the largest when none does (record "largest": True, "holds": False). Numbers of the plan only: the same on
    every box."""
    from meshpipeline.contracts import mesh_machine as MM
    cells = tier_cells(spec)
    d = tier_decision(spec)
    planned = d.get("machine") or "standard"
    room, files = _room_of(d)
    steps = 0
    while need is not None and room < need:
        up = MM.step_up(d)
        if up is None:
            break
        d, steps = up, steps + 1
        room, files = _room_of(d)
    rec = {"rule": RULE_TIER, "planned_cells": cells, "machine": d.get("machine") or "standard",
           "memory_gib": float(d.get("memory_gib") or 0.0), "files_gib": round(files, 2), "room_gb": round(room / 1e9, 2)}
    if need is not None:
        rec.update(need_gb=round(need / 1e9, 2), holds=bool(room >= need))
        if steps:
            rec.update(up_rule=RULE_TIER_UP, planned_machine=planned, machines_up=steps)
        if room < need:
            rec["largest"] = MM.step_up(d) is None
    return room, rec


#: WALL-tmp4, ROUTE P FITS THE MACHINE BY THE FILL IT MAKES, THEN BY FEWER LAYERS: with the cube fill route P writes
#: the layers and the band of tetrahedra round them (the cubes are joined after it), and the band measured 1.9-2.5
#: cells per wall triangle on five wrapped walls (lab sweep, 4 Dec: 0.52-0.98 M triangles, 1.15-2.49 M band cells) -
#: while the plan counts a fill of tetrahedra everywhere (4.1-10.1 M planned against 1.5-3.5 M built). So the fill is
#: taken as the smaller of the plan and P_BAND_PER_TRIANGLE x the wall; and when even that does not fit, the stack is
#: built with fewer layers - the most that fit - and said, never the whole route given up while one layer fits
#: (lab sweep: three parts refused at 20.8-29.1 GB on an 18.4 GB slot, a 1.0 M-triangle wall)
RULE_MEM = "WALL-tmp4"
P_BAND_PER_TRIANGLE = 3.0


def p_fill_cells(spec: dict, tris: int) -> float:
    """WALL-tmp4: the cells route P's fill is expected to write besides the layers: the plan's, or with the cube fill
    the band round the layers (P_BAND_PER_TRIANGLE a wall triangle) when that is fewer."""
    plan = max(float(spec.get("estimated_cells") or 0.0), 0.0)
    if spec.get("wrapped") and plan > 0:
        # LAD-cfd-tmp65: on a wrapped wall the tetrahedra are graded from the wall's own cells - priced at the wrapped
        # run's own count a wall triangle, never the plan's whole-domain count (a 0.24 M-triangle wrapped wall was
        # priced on 18.6 M planned cells, 24.8 GB, and route P skipped, when its fill makes about 3.6 M)
        from meshpipeline.engines.bodyfit.wrapped_run import TETS_CELLS_PER_WALL_TRIANGLE
        plan = min(plan, TETS_CELLS_PER_WALL_TRIANGLE * float(tris))
    if HEXCORE[0]:
        band = P_BAND_PER_TRIANGLE * float(tris)
        return min(plan, band) if plan > 0 else band
    return plan


def memory_words(fit: dict) -> str:
    """WALL-tmp4: the layers built for the machine's memory, in plain words."""
    if not isinstance(fit, dict) or not fit.get("layers_used"):
        return ""
    return (f"{int(fit['layers_asked'])} wall layers were planned; they need about {float(fit.get('need_gb') or 0):.0f} GB "
            f"on this wall and the largest machine has {float(fit.get('room_gb') or 0):.0f} GB, so "
            f"{int(fit['layers_used'])} were built.")


def _p_fits(ws: Path, spec: dict, rec: dict) -> bool:
    """Whether route P's memory (p_memory_estimate on p_fill_cells) fits the memory of the machine this plan runs on
    (tier_room, LAD-cfd-tmp71: a number from the plan, never the box); when it does not, the most layers that fit
    (WALL-tmp4: spec["layers"] lowered for this route, recorded as rec["memory_fit"] and said with the delivered mesh).
    False - the reason in plain words - only when not even one layer fits."""
    try:
        tris = _wall_triangles(ws)
    except OSError:
        return True
    layers = int(spec.get("layers") or 0)
    fill = p_fill_cells(spec, tris)
    # LAD-cfd-tmp25: a wall counted per spot is priced on the layers each spot holds (as many as the asked count)
    try:
        kt = wrapped_layer_counts(*_read_wall(ws), spec)
    except (OSError, ValueError):
        kt = None

    def eff(n_: int) -> float:
        return float(n_) if kt is None else float(np.minimum(kt, n_).mean())
    need, cells = p_memory_estimate(tris, eff(layers), fill)
    rec["p_memory_estimate_gb"] = round(need / 1e9, 2)
    rec["p_fill_cells_estimate"] = int(fill)
    room, tier = tier_room(spec, need)
    rec["p_memory_tier"] = tier
    rec["p_memory_room_gb"] = round(room / 1e9, 2)
    if need <= room:
        # (LAD-cfd-tmp77: on a machine above the plan's own, when it takes that: the plan is kept)
        return True
    for n in range(layers - 1, 0, -1):
        need_n, _cells_n = p_memory_estimate(tris, eff(n), fill)
        if need_n <= room:
            fit = {"rule": RULE_MEM, "layers_asked": layers, "layers_used": n, "need_gb": round(need / 1e9, 2),
                   "need_gb_used": round(need_n / 1e9, 2), "room_gb": round(room / 1e9, 2), "wall_triangles": tris,
                   "machine": tier.get("machine"), "largest": bool(tier.get("largest"))}
            spec["layers"] = n
            rec["memory_fit"] = fit
            return True
    rec["why"] = (f"our own prism layers (route P) would need about {need / 1e9:.1f} GB on this wall ({tris:,} wall "
                  f"triangles, {layers} layers, about {cells / 1e6:.1f} million cells) and the largest machine has "
                  f"{max(room, 0.0) / 1e9:.1f} GB to spare, so route P is skipped here")
    return False


def _stitch_fits(cells: int, rec: dict, *, tets: int | None = None, layer_cells: int | None = None,
                 layers: int | None = None, spec: dict | None = None) -> bool:
    """Whether the stitch of `cells` cells (P_STITCH_*) fits the plan's machine (tier_room, LAD-cfd-tmp71) once the
    fill is made, less what the stage holds by then (P_MEM_FLOOR + P_HELD_PER_CELL a cell: counts, never the box's
    live memory). Where it does not, the route stops here with the reason in plain words (before the machine runs
    out), and the fill's and the layers' cells are recorded (WALL-tmp10: the caller builds the stack again with the
    layers that fit, runner.stitch_layers)."""
    need = P_STITCH_FLOOR + P_STITCH_PER_CELL * float(cells)
    rec["p_stitch_estimate_gb"] = round(need / 1e9, 2)
    held = P_MEM_FLOOR + P_HELD_PER_CELL * float(cells)
    tier, _t = tier_room(spec or {}, need + held)            # (LAD-cfd-tmp77: up a machine before fewer layers)
    room = tier - held
    if need <= room:
        return True
    rec["p_stitch_room_gb"] = round(room / 1e9, 2)
    if tets is not None and layer_cells is not None and layers is not None:
        rec["p_stitch_cells"] = {"tets": int(tets), "per_layer": int(layer_cells), "layers": int(layers),
                                 "room_bytes": float(room)}
    rec["why"] = (f"our own prism layers (route P) made {cells / 1e6:.1f} million cells, more than the plan expected; "
                  f"joining them into one mesh would need about {need / 1e9:.1f} GB and the largest machine has "
                  f"{max(room, 0.0) / 1e9:.1f} GB to spare, so route P stops here")
    return False


def _collapse(ws: Path, Xn: np.ndarray, sc: np.ndarray, rec: dict) -> np.ndarray:
    """A2: the stack thinned to the pass's factor over the wall nodes near where the last mesh broke (within the
    runner's radius), before the smoothing tapers it into the full stack around."""
    try:
        c = json.loads((ws / COLLAPSE_FILE).read_text())
    except (OSError, ValueError):
        return sc
    pts = np.asarray(c.get("points_m") or [], dtype=float).reshape(-1, 3) * MM
    if not len(pts):
        return sc
    from scipy.spatial import cKDTree
    d, _ = cKDTree(pts).query(Xn, k=1)
    near = d < float(c.get("radius_m") or 0.0) * MM
    sc = sc.copy()
    sc[near] = np.minimum(sc[near], float(c.get("factor") or MIN_SCALE))
    rec["a2_nodes_collapsed"] = int(near.sum())
    rec["a2_factor"] = float(c.get("factor") or MIN_SCALE)
    return sc


def _layer_scale(gmsh, surf_tag: int, total: float, rec: dict, ws: Path | None = None) -> int:
    """The layer height scale per wall node (0-1): cut where neighbouring normals converge (two layer tops would
    meet in a concave corner), where a ray along the normal meets the body again within reach (a gap), and where
    a layer-top triangle would fold - smoothed to its neighbours and handed to gmsh as a view. Returns the view
    index."""
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    tags, xyz, _ = gmsh.model.mesh.getNodes(2, surf_tag, includeBoundary=True)
    idx = {int(t): i for i, t in enumerate(tags)}
    Xn = xyz.reshape(-1, 3)
    _et, _t, en = gmsh.model.mesh.getElements(2, surf_tag)
    Tt = np.vectorize(idx.get)(en[0].reshape(-1, 3))
    a_, b_, c_ = Xn[Tt[:, 0]], Xn[Tt[:, 1]], Xn[Tt[:, 2]]
    fn = np.cross(b_ - a_, c_ - a_)
    Nn = np.zeros_like(Xn)
    for k in range(3):
        np.add.at(Nn, Tt[:, k], fn)
    Nn /= np.maximum(np.linalg.norm(Nn, axis=1)[:, None], 1e-300)
    E_ = np.unique(np.sort(np.vstack([Tt[:, [0, 1]], Tt[:, [1, 2]], Tt[:, [2, 0]]]), axis=1), axis=0)
    d = Xn[E_[:, 1]] - Xn[E_[:, 0]]
    dn = Nn[E_[:, 1]] - Nn[E_[:, 0]]
    dd = np.einsum("ij,ij->i", d, dn)
    l2 = np.einsum("ij,ij->i", d, d)
    tstar = np.where(dd < 0, -l2 / np.where(dd < 0, dd, -1), np.inf)
    sc = np.ones(len(Xn))
    lim = np.minimum(1.0, 0.4 * tstar / total)
    np.minimum.at(sc, E_[:, 0], lim)
    np.minimum.at(sc, E_[:, 1], lim)
    rec["bl_share_corner_limited"] = float(np.mean(sc < 0.999))
    vp = vtk.vtkPoints()
    vp.SetData(numpy_to_vtk(Xn.copy(), deep=True))
    ca = vtk.vtkCellArray()
    ca.SetCells(len(Tt), numpy_to_vtkIdTypeArray(
        np.hstack([np.full((len(Tt), 1), 3), Tt]).ravel().astype(np.int64), deep=True))
    pd_ = vtk.vtkPolyData()
    pd_.SetPoints(vp)
    pd_.SetPolys(ca)
    loc = vtk.vtkStaticCellLocator()
    loc.SetDataSet(pd_)
    loc.BuildLocator()
    tt = vtk.reference(0.0)
    xx = [0.0] * 3
    pc = [0.0] * 3
    sid = vtk.reference(0)
    cid = vtk.reference(0)
    reach, eps = 3.0 * total, 1e-4 * total
    ng = 0
    for i in range(len(Xn)):
        if loc.IntersectWithLine(Xn[i] + eps * Nn[i], Xn[i] + reach * Nn[i], 1e-12, tt, xx, pc, sid, cid):
            sc[i] = min(sc[i], 0.45 * float(np.linalg.norm(np.array(xx) - Xn[i])) / total)
            ng += 1
    rec["bl_gap_limited_nodes"] = ng
    if ws is not None:
        sc = _collapse(ws, Xn, sc, rec)
    for _ in range(5):
        nb = np.ones(len(Xn)) * 2
        np.minimum.at(nb, E_[:, 0], sc[E_[:, 1]])
        np.minimum.at(nb, E_[:, 1], sc[E_[:, 0]])
        sc = np.minimum(sc, 0.5 * (sc + nb))
    sc = np.maximum(sc, MIN_SCALE)
    fnu = fn / np.maximum(np.linalg.norm(fn, axis=1)[:, None], 1e-300)
    A0 = 0.5 * np.linalg.norm(fn, axis=1)
    bad = np.zeros(len(Tt), bool)
    for _ in range(40):
        Y = Xn + (total * sc)[:, None] * Nn
        ft = np.cross(Y[Tt[:, 1]] - Y[Tt[:, 0]], Y[Tt[:, 2]] - Y[Tt[:, 0]])
        At = 0.5 * np.linalg.norm(ft, axis=1)
        cosang = np.einsum("ij,ij->i", ft, fnu) / np.maximum(2 * At, 1e-300)
        bad = (cosang < 0.5) | (At < 0.2 * A0)
        if not bad.any():
            break
        sc[np.unique(Tt[bad].ravel())] *= 0.7
    rec["bl_untangle_bad_left"] = int(bad.sum())
    rec["bl_scale_share_reduced"] = float(np.mean(sc < 0.999))
    rec["bl_scale_min"] = float(sc.min())
    # the wall by area: the full stack, a thinner one, and a stack collapsed to (nearly) nothing
    area = 0.5 * np.linalg.norm(fn, axis=1)
    s_face = sc[Tt].min(axis=1)
    tot = float(area.sum()) or 1.0
    rec["wall_full_stack_share"] = float(area[s_face >= 0.999].sum() / tot)
    rec["wall_collapsed_share"] = float(area[s_face <= 2.5 * MIN_SCALE].sum() / tot)
    rec["wall_reduced_share"] = max(0.0, 1.0 - rec["wall_full_stack_share"] - rec["wall_collapsed_share"])
    vt = gmsh.view.add("blscale")
    gmsh.view.addModelData(vt, 0, "vol", "NodeData", tags.tolist(), [[float(s)] for s in sc])
    return gmsh.view.getIndex(vt)


def _read_wall(ws: Path) -> tuple[np.ndarray, np.ndarray]:
    """(nodes, triangles) of the wall surface the surface stage wrote (millimetres, welded, facing into the fluid)."""
    raw = (ws / SURFACE_STL).read_bytes()
    n = int(np.frombuffer(raw[80:84], dtype="<u4")[0])
    rec = np.frombuffer(raw[84:84 + 50 * n], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    tri = rec["v"].astype(float)
    V, inv = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
    return V, inv.reshape(-1, 3)


#: LAD-cfd-tmp25: a wrapped wall's stack is counted per spot (prism_layers.RULE_STEPPED); off: one count for the wall
STEPPED_ON = True
#: LAD-cfd-tmp36: a wrapped wall keeps the asked count at every spot, its heights scaled to fit there
#: (prism_layers.RULE_KEEP_COUNT) - before STEPPED_ON's whole layers at the asked heights; off: tmp25 as it was
KEEP_COUNT_ON = True
#: LAD-cfd-tmp40: ...and the stack's height set by the flow and held by the ROOM round it (the gap to a facing wall, an
#: inside corner, the neighbours' heights), not by the width of the wall cell it stands on (prism_layers.RULE_ROOM_CAP);
#: the width rule stays only where a built face breaks the limit. Off: tmp36's width cap everywhere
ROOM_CAP_ON = True
#: LAD-cfd-30 + tmp41: each column's built top (mm, one per wall node of _read_wall), beside the wall, for the bare
#: rounds to tell a bad place in the layers from one in the band above them
STACK_TOPS_FILE = "bodyfit_stack_tops.npy"
#: LAD-cfd-tmp42: a lowered column re-spaced - first height kept, its last layer near TOP_REL of its face's width, the
#: typed count kept or the plan's count free (prism_layers.RULE_TOP_PROFILE). Off until the runs decide
TOP_PROFILE_ON = False
#: LAD-cfd-tmp43: the gap rays of a wall, kept beside it so the cubes' cut and the layer build cast them once
GAP_CACHE_FILE = "bodyfit_gap_rays.npz"


def top_profile_of(spec: dict) -> dict | None:
    """LAD-cfd-tmp42: build()'s `top_profile` for this spec's wall - {"typed": the user typed the layer count (the
    plan's record, layers_typed)} when TOP_PROFILE_ON and the wall is not counted per spot by whole asked layers
    (tmp25's stepped stack); None otherwise."""
    if not TOP_PROFILE_ON or int(spec.get("layers") or 0) < 2 or layer_mode(spec)[0]:
        return None
    return {"typed": bool(spec.get("layers_typed"))}


def layer_mode(spec: dict) -> tuple[bool, bool]:
    """(stepped, keep_count) for this spec's wall: LAD-cfd-tmp36 on a wrapped wall when KEEP_COUNT_ON, else tmp25's
    stepped stack when STEPPED_ON; neither on a wall that was not wrapped (its stack is scaled whole, as always)."""
    wrapped = bool(spec.get("wrapped"))
    keep = wrapped and KEEP_COUNT_ON
    return (wrapped and STEPPED_ON and not keep), keep


def room_capped(spec: dict) -> bool:
    """LAD-cfd-tmp40: whether this spec's wall stack is held by its room alone (a count-kept wrapped wall, ROOM_CAP_ON)."""
    return bool(layer_mode(spec)[1] and ROOM_CAP_ON)


def planned_tops(V: np.ndarray, T: np.ndarray, spec: dict, ws: Path | None = None) -> np.ndarray | None:
    """LAD-cfd-tmp37: per wall node (V in mm) the tallest column the layer builder can give it - the asked stack under
    the wall's own room (local_plan_scale, the cap the builder puts on every node before its other rules, which only
    lower it), in mm. None where the builder has no such cap (a wall that was not wrapped: the planned stack holds).
    LAD-cfd-tmp43 (hexcore.BAND_COUNTED_ON): held also by the builder's room rules (prism_layers.room_tops), the gap
    rays kept beside the wall in `ws` for the layer build to read again."""
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import prism_layers as PL
    n = int(spec.get("layers") or 0)
    first = float(spec.get("first_m") or 0.0) * MM
    if not spec.get("wrapped") or n <= 0 or first <= 0 or not len(T):
        return None
    stepped, keep = layer_mode(spec)
    g = float(spec.get("layer_growth") or 1.2)
    stepped = stepped and n >= 2
    if stepped:
        g, _fit = PL.fit_growth(V, T, first=first, growth=g, n=n)
    H = PL.stack_heights(first, g, n)
    if room_capped(spec):
        # LAD-cfd-tmp40: no cap on a column before the builder's own room rules - the planned stack is the tallest
        tops = np.full(len(V), float(H[-1]))
    else:
        sp = PL.local_plan_scale(V, T, first=first, growth=g, n=n, stepped=stepped, mean_width=keep)
        tops = PL.stepped_heights(H, sp)[:, -1] if stepped else np.clip(sp, 0.0, 1.0) * float(H[-1])
    if HX.BAND_COUNTED_ON:
        # LAD-cfd-tmp43: on the wall the layer build reads (the same nodes bit for bit, so its gap rays are read back)
        Vr, Tr = V, T
        if ws is not None and (Path(ws) / SURFACE_STL).is_file():
            Vw, Tw = _read_wall(Path(ws))
            span = float(np.ptp(V, axis=0).max()) if len(V) else 1.0
            if Vw.shape == V.shape and np.array_equal(Tw, T) and np.allclose(Vw, V, rtol=0.0, atol=1e-6 * span):
                Vr, Tr = Vw, Tw
        cache = Path(ws) / GAP_CACHE_FILE if ws is not None else None
        room = PL.room_tops(Vr, Tr, first=first, growth=g, n=n, floor=floor_mm(spec), gap_cache=cache)
        tops = np.minimum(tops, room)
    return tops


def wrapped_layer_counts(V: np.ndarray, T: np.ndarray, spec: dict) -> np.ndarray | None:
    """LAD-cfd-tmp25: per wall triangle, the most layers its corners' planned columns hold (local_plan_scale,
    stepped) - what route P's memory is priced on; None when the wall is not counted per spot (LAD-cfd-tmp36: every
    spot holds the asked count)."""
    from meshpipeline.engines.bodyfit import prism_layers as PL
    n = int(spec.get("layers") or 0)
    if not layer_mode(spec)[0] or n < 2 or not len(T):
        return None
    first = float(spec.get("first_m") or 0.0) * MM
    g, _fit = PL.fit_growth(V, T, first=first, growth=float(spec.get("layer_growth") or 1.2), n=n)
    H = PL.stack_heights(first, g, n)
    sp = PL.local_plan_scale(V, T, first=float(H[1]), growth=g, n=n, stepped=True)
    return PL.stepped_count(H, sp)[np.asarray(T, np.int64)].max(axis=1)


#: VER-mark10 built: the wall stage's record of the marks' first layers (engines/mark_rework reads it)
LAYER_MARKS_FILE = "bodyfit_layer_marks.json"
#: ...graded back to the plan's first layer over this many of the mark's radius beyond it
LAYER_MARK_BAND = 1.0


def layer_marks_at(spec: dict, V: np.ndarray) -> np.ndarray | None:
    """VER-mark10 built: per wall node (mm) the share of its first layer asked at the marks (spec["layer_marks"]:
    {centre_m, radius_m, factor}) - the smallest where marks overlap, graded back to 1 round each; None with none."""
    from meshpipeline.engines.bodyfit import prism_layers as PL
    out = None
    for m in spec.get("layer_marks") or ():
        f = float(m.get("factor") or 1.0)
        r = float(m.get("radius_m") or 0.0) * MM
        if not (0.0 < f < 1.0) or r <= 0:
            continue
        a = PL.first_scale_at(V, np.asarray(m["centre_m"], float) * MM, r, f, LAYER_MARK_BAND * r)
        out = a if out is None else np.minimum(out, a)
    return out


def record_layer_marks(ws: Path, spec: dict, stack) -> None:
    """Each layer mark's first layer as planned and as built on its wall nodes (median, mm) - never raises."""
    try:
        rows = []
        for m in spec.get("layer_marks") or ():
            c = np.asarray(m["centre_m"], float) * MM
            r = float(m.get("radius_m") or 0.0) * MM
            nodes = np.flatnonzero((np.linalg.norm(stack.V - c, axis=1) <= r) & (stack.s > 0))
            row = {"id": m.get("id"), "ordinal": m.get("ordinal"), "factor": m.get("factor"), "nodes": int(len(nodes))}
            if len(nodes):
                built = stack.heights(nodes)[:, 1]
                keep, stack.first_at = stack.first_at, None
                try:
                    plan = stack.heights(nodes)[:, 1]
                finally:
                    stack.first_at = keep
                row.update(plan_first_mm=float(np.median(plan)), built_first_mm=float(np.median(built)))
            rows.append(row)
        (ws / LAYER_MARKS_FILE).write_text(json.dumps(rows, indent=1, default=float))
    except Exception as exc:  # noqa: BLE001 - the record only; the stack is as built
        print(f"[layers] the marks' first layers were not recorded ({type(exc).__name__})", flush=True)


def layered_wall(ws: Path, spec: dict, rec: dict):
    """ROUTE P'S SEAM: the prism layer stack grown on the wall surface by our own rules (engines/bodyfit/prism_layers,
    LAD-cfd-19). `.filler_surface()` is the closed triangle surface (layer top + step sides + bare wall, facing into
    the fluid) the volume filler - the tetrahedra here, or a hex-core band - starts from; `.prisms()` and
    `.split_sides()` are what prism_layers.write_polymesh stitches with the filler's cells."""
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import prism_layers as PL
    V, T = _read_wall(ws)
    n = int(spec.get("layers") or 0)
    first = float(spec.get("first_m") or 0.0) * MM
    growth = float(spec.get("layer_growth") or 1.2)
    # the gap rays on the stage's cores (each ray's answer is its own: the same on any count)
    PL.GAP_WORKERS = max(1, int(THREADS[0] or 1))
    bare = bare_mask(ws, V)
    # CFDREQ-56: on a wrapped wall the plan follows the local wall size
    # LAD-cfd-tmp25: ...each spot with the whole asked layers its cells hold, at their asked heights
    # LAD-cfd-tmp36: ...or (on) each spot with every asked layer, its heights scaled to fit there
    stepped, keep_count = layer_mode(spec)
    if stepped and n >= 2:
        # LAD-cfd-tmp35: the growth lowered (first height kept) where that holds more of the asked layers
        growth, fit = PL.fit_growth(V, T, first=first, growth=growth, n=n)
        if fit:
            rec["growth_fit"] = fit
    # LAD-cfd-tmp40: a room-capped wall has no width plan - the builder's room rules alone hold its columns
    room = room_capped(spec)
    plan = (PL.local_plan_scale(V, T, first=first, growth=growth, n=n, stepped=stepped, mean_width=keep_count)
            if spec.get("wrapped") and not room else None)
    # CFDREQ-904 amended: a wall-function stack keeps its first layer down to the y+ band's floor; a resolved one scales
    keep = PL.first_floor_of(spec)
    # LAY-tmp1: the count asked before any fit lowered this route's count (a memory fit, a wrapped wall's count)
    fit_rec = rec.get("memory_fit") if isinstance(rec.get("memory_fit"), dict) else {}
    asked = int(fit_rec.get("layers_asked") or spec.get("layers_asked") or n)
    before = set(rec)
    gap_cache = (ws / GAP_CACHE_FILE) if HX.BAND_COUNTED_ON else None
    first_at = layer_marks_at(spec, V)
    grouped = group_layers(ws, spec, V, T, first=first, growth=growth, n=n, rec=rec)
    if grouped is not None:
        # LAYERS ON CHOSEN FACES: each spot its own group's count (a stepped column) and first layer, bare where 0
        # (each column its group's own stack cut at its count, prism_layers.own_heights; a mark's thinner first layer
        # re-spaces it there as anywhere)
        g_scale, g_own, g_bare, g_tri = grouped
        # CFDREQ-64 amended (16 Dec): counted per spot only where the groups ask different counts (a column steps
        # down from one group's count to the other's); groups of one count are scaled whole, so the stack tapers to a
        # bare face by its height over a few wall cells (_ratio_limit) instead of a stair of single-layer steps whose
        # flat cells reached 78.6 degrees on a gentle group (wing, 0.1 mm at 1.1 beside bare faces)
        stepped = stepped or len(group_counts(spec, n)) > 1
        plan = g_scale if plan is None else np.minimum(plan, g_scale)
        bare = g_bare if bare is None else (bare | g_bare)
    stack = PL.build(V, T, first=first, growth=growth, n=n, rec=rec, floor=floor_mm(spec), bare_nodes=bare,
                     plan_scale=plan, keep_first=keep is not None and grouped is None,
                     first_floor=keep if keep is not None else 1.0, stepped=stepped, keep_count=keep_count,
                     room_cap=room, top_profile=top_profile_of(spec) if grouped is None else None,
                     gap_cache=gap_cache, asked=asked, first_at=first_at,
                     own=g_own if grouped is not None else None,
                     taper_to=g_bare if grouped is not None else None)
    if grouped is not None:
        group_taper(spec, stack, g_bare, g_tri, rec)
    got_said = rec.get("layers_said")
    said: dict = got_said if isinstance(got_said, dict) else {}
    if (FEWER_LAYERS_ON[0] and not stepped and grouped is None and n >= 2
            and float(said.get("covered_share", 1.0)) < FEWER_TRY_BELOW):
        # LAY-tmp3: the stack missed much of the wall whole (every asked layer or none at a spot): the same wall built
        # again with each spot holding the asked layers it can (fewer, at their asked heights); kept when it covers more
        rec2: dict = {}
        g2, gfit = PL.fit_growth(V, T, first=first, growth=growth, n=n)
        plan2 = (PL.local_plan_scale(V, T, first=first, growth=g2, n=n, stepped=True)
                 if spec.get("wrapped") and not room else None)
        stack2 = PL.build(V, T, first=first, growth=g2, n=n, rec=rec2, floor=floor_mm(spec), bare_nodes=bare,
                          plan_scale=plan2, stepped=True, gap_cache=gap_cache, asked=asked,
                          first_at=layer_marks_at(spec, V))
        take = prefer_fewer(said, rec2.get("layers_said") or {})
        note = fewer_note(said, rec2.get("layers_said") or {}, take)
        if take:
            for k in set(rec) - before - set(rec2):
                rec.pop(k, None)
            rec.update(rec2)
            if gfit:
                rec["growth_fit"] = gfit
            stack = stack2
        rec["fewer_layers"] = note
    if stack.first_at is not None:
        record_layer_marks(ws, spec, stack)
    if spec.get("wrapped") and n > 0:
        rec["first_cells"] = PL.first_cells(stack, first)
        try:
            # LAD-cfd-tmp41: the columns' tops as built, for the bare rounds (wrapped_run.bare_points)
            np.save(ws / STACK_TOPS_FILE, stack.heights(np.arange(len(V)))[:, -1] * (stack.s > 0))
        except OSError:
            pass
    return stack


#: LAY-tmp3, FEWER LAYERS AT A SPOT, NEVER NONE ON THE WALL: a stack that keeps every asked layer or none at each spot
#: (scaled heights) and so leaves more than 1 - FEWER_TRY_BELOW of the wall bare is built again counted per spot - each
#: spot the asked layers it holds at their asked heights (prism_layers.build(stepped=True)) - and that build is kept when
#: it covers at least FEWER_GAIN more of the wall with layers; both are recorded (rec["fewer_layers"]) and the kept one
#: is said by count against the asked (prism_layers.layers_said). FEWER_LAYERS_ON = [False]: one build, as before.
RULE_FEWER = "LAY-tmp3"
FEWER_LAYERS_ON = [True]
FEWER_TRY_BELOW = 0.9
FEWER_GAIN = 0.05


def prefer_fewer(first: dict, second: dict) -> bool:
    """LAY-tmp3: whether the per-spot build (`second`, its layers_said) is kept over the first: it covers at least
    FEWER_GAIN more of the wall with layers, and keeps at least as much of the wall at half the asked count or more."""
    a, b = first or {}, second or {}
    ca, cb = float(a.get("covered_share") or 0.0), float(b.get("covered_share") or 0.0)
    ha, hb = float(a.get("half_share") or 0.0), float(b.get("half_share") or 0.0)
    return cb >= ca + FEWER_GAIN and hb >= ha - 1e-9


def fewer_note(first: dict, second: dict, took: bool) -> dict:
    """LAY-tmp3: what the per-spot build was against the first, and the plain words when it was kept."""
    keep = second if took else first
    out = {"rule": RULE_FEWER, "tried": True, "kept": "per_spot" if took else "first",
           "first_covered_share": float((first or {}).get("covered_share") or 0.0),
           "per_spot_covered_share": float((second or {}).get("covered_share") or 0.0)}
    if took:
        out["words"] = ("where the full stack did not fit, fewer layers were kept at their planned heights instead of "
                        f"none: {keep.get('words')}")
    return out


#: CFDREQ-64 on the hex core: layers on the faces the engineer chose (engineer/routes/hexcore._layer_groups)
RULE_GROUPS = "CFDREQ-64"


def _ascii_triangles(path: Path) -> np.ndarray | None:
    try:
        v = [list(map(float, ln.split()[1:4])) for ln in path.read_text().splitlines()
             if ln.strip().startswith("vertex")]
    except OSError:
        return None
    return np.asarray(v, dtype=float).reshape(-1, 3, 3) if v and len(v) % 3 == 0 else None


def group_counts(spec: dict, n: int) -> set[int]:
    """CFDREQ-64: the layer counts the groups (and the rest of the wall) ask, over 0 and at most `n`."""
    got = {min(int(g.get("count") or 0), n) for g in spec.get("layer_groups") or [] if g.get("file")}
    got.add(min(int(spec.get("layers_rest") or 0), n))
    got.discard(0)
    return got


def group_layers(ws: Path, spec: dict, V: np.ndarray, T: np.ndarray, *, first: float, growth: float, n: int,
                 rec: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """CFDREQ-64, LAYERS ON CHOSEN FACES (spec["layer_groups"]: {faces, count, first_m, growth, file};
    spec["layers_rest"] on the rest of the wall): per wall node (V in mm) (the stepped column's scale that holds its
    count, (nv, 2) its group's own first layer in mm and growth, bare), and per wall triangle its group (the index in
    spec["layer_groups"], -1 for the rest of the wall). A wall triangle takes the group whose faces it
    lies on (cfd_layers_here.on_picked); a node the largest count of its triangles and that triangle's first layer and
    growth, so a chosen face is covered to its edges and the stack steps down on the face beside it. The stack is
    planned from the thickest first layer at the fastest growth asked (`first`, `growth`): each column holds its own
    group's stack cut at its count (prism_layers.own_heights), so every group's count, first layer and growth are the
    ones asked, and a column a step lower keeps its full neighbour's levels. None with no groups."""
    from meshpipeline.engines import cfd_layers_here as LH
    from meshpipeline.engines.bodyfit import prism_layers as PL
    groups = [g for g in spec.get("layer_groups") or [] if g.get("file")]
    if not groups or n <= 0 or not len(T) or first <= 0:
        return None
    T = np.asarray(T, dtype=np.int64)
    tri = np.asarray(V, dtype=float)[T] * 1e-3
    diag = float(np.ptp(tri.reshape(-1, 3), axis=0).max())
    rest_first = float(spec.get("layers_rest_first_m") or 0.0) * MM or first
    cnt = np.full(len(T), int(spec.get("layers_rest") or 0), dtype=np.int64)
    fst = np.full(len(T), rest_first)
    # each group's own growth (the engineer's layers per face group); the wall's where a group gives none
    grw = np.full(len(T), float(spec.get("layers_rest_growth") or growth))
    rows = []
    tri_group = np.full(len(T), -1, dtype=np.int64)
    for gi, g in enumerate(groups):
        P = _ascii_triangles(Path(ws) / str(g["file"]))
        on = LH.on_picked(tri, P, diag=diag) if P is not None else np.zeros(len(T), dtype=bool)
        tri_group[on] = gi
        cnt[on] = int(g.get("count") or 0)
        fst[on] = float(g.get("first_m") or 0.0) * MM or first
        grw[on] = float(g.get("growth") or growth)
        rows.append({"id": g.get("id"), "faces": g.get("faces"), "count": int(g.get("count") or 0),
                     "wall_triangles": int(on.sum())})
    cnt = np.clip(cnt, 0, n)
    node = np.zeros(len(V), dtype=np.int64)
    for k in range(3):
        np.maximum.at(node, T[:, k], cnt)
    # a node's first layer is that of its largest-count triangle (sorted by node, then count: the last of each node)
    node_first = np.full(len(V), first)
    node_growth = np.full(len(V), growth)
    nodes, c3, f3, g3 = T.ravel(), np.repeat(cnt, 3), np.repeat(fst, 3), np.repeat(grw, 3)
    o = np.lexsort((c3, nodes))
    last = np.r_[nodes[o][1:] != nodes[o][:-1], True]
    node_first[nodes[o][last]] = f3[o][last]
    node_growth[nodes[o][last]] = g3[o][last]
    H = PL.stack_heights(first, growth, n)
    scale = np.where(node > 0, H[node] / float(H[-1]), 0.0)
    own = np.column_stack([np.where(node > 0, node_first, 0.0), node_growth])
    rec["layer_groups"] = {"rule": RULE_GROUPS, "groups": rows, "rest": int(spec.get("layers_rest") or 0),
                           "bare_nodes": int((node == 0).sum()), "nodes": int(len(V)), "own_stack_rule": PL.RULE_OWN_STACK}
    return scale, own, node == 0, tri_group


def group_taper(spec: dict, stack, bare: np.ndarray, tri_group: np.ndarray, rec: dict) -> None:
    """CFDREQ-64 amended, THE TAPER'S FACTS per group (rec["layer_groups"]["groups"] rows, the route reads them):
    taper_mm - the band's width along the wall from the border (its columns beside the bare faces) to where the
    group's full stack stands behind it (the farthest such point); first_min_mm / first_max_mm - the thinnest and thickest
    first layer in that band (the asked first layer when there is no band); border - the groups whose faces it comes
    down to ({"group", "faces", "count"}). Never raises: the stack is as built."""
    from meshpipeline.engines.bodyfit import prism_layers as PL
    try:
        lg = rec.get("layer_groups")
        rows = lg.get("groups") if isinstance(lg, dict) else None
        groups = [g for g in spec.get("layer_groups") or [] if g.get("file")]
        if not rows or len(rows) != len(groups):
            return
        V, T = stack.V, np.asarray(stack.T, dtype=np.int64)
        tri_group = np.asarray(tri_group, dtype=np.int64)
        bare = np.asarray(bare, dtype=bool)
        E = PL._edges(T)
        d = PL.wall_distance(V, E, bare)
        live = stack.s > 0
        line = np.zeros(len(V), bool)
        line[E[bare[E[:, 0]] & live[E[:, 1]], 1]] = True
        line[E[bare[E[:, 1]] & live[E[:, 0]], 0]] = True
        d_line = PL.wall_distance(V, E, line)
        hz = stack.heights(np.arange(len(V)))
        counts = [min(int(g.get("count") or 0), stack.n) for g in groups]
        rest = {"group": "rest", "faces": list(spec.get("layers_rest_faces") or []),
                "count": int(spec.get("layers_rest") or 0)}
        # each column's full stack: its group's own (first layer, growth) at its group's count (the largest of its
        # triangles'), whatever lowered it
        tri_cnt = np.where(tri_group >= 0, np.asarray(counts, dtype=np.int64)[np.maximum(tri_group, 0)],
                           min(rest["count"], stack.n))
        node_cnt = np.zeros(len(V), dtype=np.int64)
        for k in range(3):
            np.maximum.at(node_cnt, T[:, k], tri_cnt)
        full = np.zeros(len(V))
        own = np.asarray(stack.own, dtype=float) if stack.own is not None else np.zeros((len(V), 2))
        tops: dict[tuple[float, float, int], float] = {}
        for i in np.flatnonzero((own[:, 0] > 0) & (node_cnt > 0)):
            key = (float(own[i, 0]), max(float(own[i, 1]), 1.0), int(node_cnt[i]))
            if key not in tops:
                tops[key] = float(PL.stack_heights(*key)[-1])
            full[i] = tops[key]
        low = (stack.s > 0) & (hz[:, -1] < full * (1.0 - 1e-3))
        reach = float(stack.record.get("taper_rise") or PL.TAPER_RISE)
        for gi, (g, row) in enumerate(zip(groups, rows, strict=True)):
            mine = np.zeros(len(V), bool)
            mine[T[tri_group == gi].ravel()] = True
            # the bare faces this group meets: its nodes' other triangles, of a group (or the rest) with fewer layers
            near = np.zeros(len(T), bool)
            near[np.flatnonzero((mine[T]).any(axis=1))] = True
            others = sorted({int(x) for x in tri_group[near] if int(x) != gi})
            border = []
            for o in others:
                c = rest["count"] if o < 0 else counts[o]
                if c < counts[gi]:
                    border.append(rest if o < 0 else {"group": groups[o].get("id"), "faces": groups[o].get("faces"),
                                                      "count": c})
            # the band: its columns the taper holds under their full stack (closer to the border than (1 - foot) x
            # full height / rise, prism_layers.taper_caps) - not the columns other rules lowered elsewhere
            band = mine & low & np.isfinite(d) & (PL.STEP_FOOT * full + reach * d_line < full * (1.0 - 1e-3))
            first = float(g.get("first_m") or 0.0) * MM
            if band.any():
                f = hz[band, 1]
                # where the full stack begins behind the band: its full columns next to it, the farthest from the
                # border (the band's own farthest column when none stands full next to it)
                nb = np.zeros(len(V), bool)
                nb[E[band[E[:, 0]], 1]] = True
                nb[E[band[E[:, 1]], 0]] = True
                nb &= mine & live & ~low & ~band & np.isfinite(d_line)
                width = float(d_line[nb].max()) if nb.any() else float(d_line[band].max())
                row.update(taper_mm=round(width, 3), first_min_mm=round(float(f.min()), 4),
                           first_max_mm=round(float(f.max()), 4), taper_nodes=int(band.sum()))
            else:
                row.update(taper_mm=0.0, first_min_mm=round(first, 4), first_max_mm=round(first, 4), taper_nodes=0)
            row["border"] = border
        lg["taper_rule"] = PL.RULE_TAPER
        lg["taper_rise"] = reach
        lg["taper_slope_deg"] = round(float(np.degrees(np.arctan(reach))), 2)
    except Exception as exc:  # noqa: BLE001 - the record only; the stack is as built
        print(f"[layers] the groups' taper was not recorded ({type(exc).__name__}: {exc})", flush=True)


def group_cover(ws: Path, spec: dict) -> dict:
    """CFDREQ-64, THE COVER OF LAYERS ON CHOSEN FACES, measured on the built mesh (cfd_layers_here.measure): per group
    {group, faces, asked, wall_faces, median, full_pct, any_pct}, the rest of the wall the same, and the stack kept
    where it was asked - layer_area_full_pct / layer_area_any_pct over the groups' own faces, each against its own
    count (a wall asked for none is never counted short of a stack). {} with no groups."""
    import shutil

    from meshpipeline.engines import cfd_layers_here as LH
    groups = [g for g in spec.get("layer_groups") or [] if g.get("file")]
    if not groups:
        return {}
    ws = Path(ws)
    tri = ws / "constant" / "triSurface"
    asks = [(g.get("id"), g.get("faces") or [], int(g.get("count") or 0), g["file"]) for g in groups]
    if spec.get("layers_rest_file"):
        asks.append(("rest", spec.get("layers_rest_faces") or [], int(spec.get("layers_rest") or 0),
                     spec["layers_rest_file"]))
    rows: list[dict] = []
    full = anyl = area = 0.0
    for gid, faces, count, name in asks:
        src = ws / str(name)
        if not src.is_file() or not faces:
            continue
        stem = Path(str(name)).stem
        tri.mkdir(parents=True, exist_ok=True)
        if src.resolve() != (tri / f"{stem}.stl").resolve():
            shutil.copy2(src, tri / f"{stem}.stl")
        got = LH.measure(ws, stem, max(count, 1)) or {}
        row = {"group": gid, "faces": list(faces), "asked": count, "wall_faces": got.get("faces")}
        if "median" in got:
            row.update(median=int(got["median"]),
                       full_pct=round(100.0 * float(got["full_share"]), 1) if count else None,
                       any_pct=round(100.0 * float(got["any_share"]), 1))
            if count and got.get("growth") is not None:
                row.update(first_mm=round(float(got.get("first_m") or 0.0) * 1e3, 4),
                           growth=round(float(got["growth"]), 3),
                           stack_mm=round(float(got.get("stack_m") or 0.0) * 1e3, 4))
            if count > 0:
                a = float(got.get("area_m2") or 0.0)
                full += a * float(got["full_share"])
                anyl += a * float(got["any_share"])
                area += a
        rows.append(row)
    out: dict = {"layer_group_cover": rows, "layer_cover_basis": "the chosen faces, each against its own count"}
    if area > 0:
        out.update(layer_area_full_pct=round(100.0 * full / area, 2), layer_area_any_pct=round(100.0 * anyl / area, 2))
    return out


def group_thin_words(ws: Path, spec: dict) -> tuple[str, list[dict]]:
    """LAD-cfd-tmp39 on layers on chosen faces: each group's stack judged on its own faces against its own count and
    planned depth (the whole wall against the tallest stack read a 5-on-the-top, 3-on-the-bottom plan as thin):
    (the problem sentence naming the faces, or "", the per-group built records)."""
    from meshpipeline.engines import cfd_layers_here as LH
    from meshpipeline.engines.bodyfit import plan as P
    from meshpipeline.engines.layer_census import built_layers, census
    words: list[str] = []
    rows: list[dict] = []
    growth = float(spec.get("layer_growth") or 1.2)
    for g in spec.get("layer_groups") or []:
        n, first = int(g.get("count") or 0), float(g.get("first_m") or 0.0)
        if n <= 0 or not g.get("file") or first <= 0:
            continue
        stem = Path(str(g["file"])).stem
        got = LH.faces_on(ws, stem)
        if got is None or not len(got[0]):
            continue
        per, _why = census(Path(ws) / "constant" / "polyMesh", n, {"on": got[0]}, planned_first_m=first)
        # (the planned depth at the group own growth, not at the stack fastest)
        bl = built_layers(per, n, planned_stack_m=P.stack_height(first, float(g.get("growth") or growth), n))
        if not bl:
            continue
        faces = ", ".join(str(f) for f in g.get("faces") or [])
        rows.append({"group": g.get("id"), "faces": g.get("faces"), **bl})
        w = P.thin_layers_words(bl)
        if w:
            words.append(w.replace("on this mesh", f"on {faces}").replace("of the wall", f"of {faces}"))
    return " ".join(words), rows


def bare_mask(ws: Path, V: np.ndarray) -> np.ndarray | None:
    """LAD-cfd-30: the wall nodes at the points listed in BARE_FILE (mm, the runner's bare-column rounds), or None when
    there is no such file. A point matches the node it lies on (within a millionth of the wall's size)."""
    p = ws / BARE_FILE
    if not p.is_file():
        return None
    from scipy.spatial import cKDTree
    pts = np.asarray(np.load(p), dtype=float).reshape(-1, 3)
    if not len(pts):
        return None
    d, _i = cKDTree(pts).query(V)
    return d <= 1e-6 * float(np.ptp(V, axis=0).max())


def wrap(ws: Path, spec: dict, rec: dict) -> int:
    """LAD-cfd-30, THE WRAP STAGE: the staged file's triangles (input.stl, metres) wrapped into one clean closed wall
    (cad/alpha_wrap, WRAP-1..6), written as the wall surface every route reads (SURFACE_STL, mm). WRAP_REFUSED with the
    words in the record when no clean wall can be made."""
    import shutil

    from meshpipeline.cad.alpha_wrap.stage import WALL_FILE, run_wrap_wall
    from meshpipeline.cad.alpha_wrap.wrap import WrapRefused
    info: dict = spec["wrap"] if isinstance(spec.get("wrap"), dict) else {}
    try:
        out = run_wrap_wall(ws / "input.stl", ws / WRAP_DIR, hmax_mm=float(spec["wall_m"]) * MM,
                            hmin_mm=float(spec["min_m"]) * MM, timeout_s=float(info.get("seconds") or 2400.0),
                            reason=str(info.get("reason") or ""),
                            # WRAP-4: the wall target is lifted when the user asked for the detail (a typed size, a finer
                            # detail preference)
                            lift_target=bool(info.get("budget_lifted")),
                            # LAD-cfd-30: after mmgs's first pass, a wall the attempt cannot finish steps aside there
                            # (WALL-tmp34: only with the old time fit switched on)
                            early=_early_check(info),
                            # WALL-tmp2: ...and the wall is aimed no larger than the attempt can layer and fill
                            fit=_fit_triangles(info, spec) if TIME_FIT[0] else None,
                            # WALL-tmp34: ...else the wall gets what its size field asks; only counts cap it
                            cap=None if TIME_FIT[0] else wall_count_cap(spec),
                            # LAD-cfd-tmp14: a body on the ground - the wall cut at the floor, open along the contact
                            floor=floor_mm(spec),
                            # LAD-cfd-tmp15: a triangle file that is one clean closed surface is re-meshed, not wrapped
                            direct=str(info.get("reason") or "") == "stl",
                            # WALL-tmp9: the retry one wrap size coarser after a wall that could not be meshed
                            alpha_min_mm=float(info.get("alpha_min_mm") or 0.0) or None,
                            # WALL-tmp21: what this run really has - the safety stop only (`timeout_s` is the plan's)
                            stop_s=float(info.get("stop_seconds") or 0.0) or None,
                            log=lambda line: print(line, flush=True),
                            # ENG-tmp2: the user's "finer at the edges" on the wrapped wall too
                            edge_scale=float(spec.get("edge_scale") or 1.0))
    except WrapRefused as exc:
        rec.update(wrap=exc.record, why=exc.words)
        return WRAP_REFUSED
    shutil.copyfile(ws / WRAP_DIR / WALL_FILE, ws / SURFACE_STL)
    if str(info.get("reason") or "") == WRAP_FACES and (ws / FACES_WHY_FILE).exists():
        try:
            # WALL-tmp30: the faces that sent the part here, said with the delivered wall
            out["reason_words"] = str(json.loads((ws / FACES_WHY_FILE).read_text()).get("words") or "") or None
        except (OSError, ValueError):
            pass
    rec.update(wrap=out, triangles=int(out.get("wall_triangles") or 0), closed=True)
    if spec.get("ground"):
        # ...and the box round it (the floor less the footprint), as the grounded CAD stage writes it
        from meshpipeline.engines.bodyfit.wrap_floor import box_round_wall
        rc = box_round_wall(ws, spec, rec)
        if rc:
            from meshpipeline.cad.alpha_wrap.words import refused_words
            why = str(rec.get("why") or "the floor round the wrapped body could not be laid")
            out.update(refused=why, words=refused_words(why))
            rec["wrap"] = out
            return WRAP_REFUSED
    return 0


def _early_check(info: dict):
    from meshpipeline.engines.bodyfit.wrapped_run import early_check
    # WALL-tmp34: the step-aside after the first pass is a time rule - off with the time fit (only counts cap the wall)
    return early_check(info) if TIME_FIT[0] and info.get("attempt_min") else None


#: WALL-tmp2: a memory bound under this many wall triangles is not applied (the plan's own cells already pass the
#: machine; a coarser wall cannot help route P, which says so itself)
MEM_FIT_MIN_TRIANGLES = 100_000


def _fit_triangles(info: dict, spec: dict | None = None, room: float | None = None) -> int | None:
    """WALL-tmp2: the largest wrapped wall the attempt's minutes can layer and fill, and whose layers route P can hold
    in this machine's memory (p_memory_estimate against `room`, _memory_room() when None). None: no bound (the attempt
    has no minutes set and the memory is unknown, or the user lifted the cap - the wall is then not held to them).
    Lab sweep batch 001: two wrapped walls of 956,000 triangles made in time were refused by route P's memory check
    (about 21 GB on a 20 GB slot)."""
    from meshpipeline.engines.bodyfit.wrapped_run import fit_triangles
    if info.get("budget_lifted"):
        return None
    fits: list[int] = []
    if TIME_FIT[0] and info.get("attempt_min"):
        # WALL-tmp34: the old time fit, only with its switch on
        fits.append(fit_triangles(float(info["attempt_min"])))
    n = _memory_fit(spec, room)
    if n is not None:
        fits.append(n)
    return min(fits) if fits else None


def _memory_fit(spec: dict | None, room: float | None = None) -> int | None:
    """WALL-tmp2 + WALL-tmp33: the most wall triangles whose layers route P holds in the plan machine's memory
    (`room`, _memory_plan_room(spec) when None); None when there are no layers or the bound is under
    MEM_FIT_MIN_TRIANGLES (the plan alone fills the machine; route P says so itself)."""
    layers = int((spec or {}).get("layers") or 0)
    if spec is None or layers <= 0:
        return None
    room = _memory_plan_room(spec) if room is None else room
    if room is None:
        return None
    plan = max(float(spec.get("estimated_cells") or 0.0), 0.0)
    if spec.get("hexcore"):
        # WALL-tmp4: with the cube fill route P writes the band round the layers, P_BAND_PER_TRIANGLE a wall
        # triangle - the plan's tetrahedra-everywhere count (larger as the cell ceiling rises) does not bind
        n = int((float(room) - P_MEM_FLOOR) / (P_MEM_PER_CELL * (layers + P_BAND_PER_TRIANGLE)))
    else:
        n = int((float(room) - P_MEM_FLOOR - P_MEM_PER_CELL * plan) / (P_MEM_PER_CELL * layers))
    return n if n >= MEM_FIT_MIN_TRIANGLES else None


#: WALL-tmp34 (cad/alpha_wrap/remesh.RULE_COUNT): THE OLD TIME FIT'S SWITCH, default OFF. Off: the wall gets the
#: triangles its size field asks for, held only by counts (wall_count_cap); no time fit, no wall target, no step-aside
#: after the first pass. On: exactly the WALL-tmp2/tmp7 time fit as before.
TIME_FIT = [False]
RULE_COUNT = "WALL-tmp34"
#: the cubes' share of the ceiling taken before the wall exists: 0. The hex core's octree is built after the wall and
#: its count is not known here (the plan's estimated_cells is tetrahedra everywhere and does not stand for it), so the
#: whole ceiling goes to the layers and the band; the delivered mesh is still checked against the ceiling after it.
CUBES_BEFORE_WALL = 0.0


def wall_ceiling(spec: dict | None) -> int:
    """WALL-tmp34: the cells the whole mesh may have - the plan's budget (the cells built without asking, or the count
    or ceiling the user typed, which wins either way: engines/bodyfit/driver), else plan.cell_ceiling."""
    from meshpipeline.engines.bodyfit import plan as P
    n = int((spec or {}).get("budget") or 0)
    return n if n > 0 else int(P.cell_ceiling(spec))


def wall_count_cap(spec: dict | None, room: float | None = None) -> dict:
    """WALL-tmp34, THE COUNT RULE: the most wall triangles the plan's counts allow - (a) the whole mesh's planned cells
    within the ceiling: (ceiling - cubes) / (layers + P_BAND_PER_TRIANGLE), the layer prisms and the band of
    tetrahedra round them measured per wall triangle; (b) route P's memory on the plan's machine (_memory_fit, never
    the box). Numbers of the plan only: the same spec gives the same cap on any box, at any load."""
    spec = spec or {}
    layers = max(int(spec.get("layers") or 0), 0)
    per = float(layers) + P_BAND_PER_TRIANGLE
    ceiling = wall_ceiling(spec)
    cubes = CUBES_BEFORE_WALL
    by_cells = max(1, int((float(ceiling) - cubes) / per))
    mem = _memory_fit(spec, room)
    allowed, by = (mem, "memory") if mem is not None and mem < by_cells else (by_cells, "cells")
    return {"rule": RULE_COUNT, "allowed": int(allowed), "by": by, "ceiling": int(ceiling), "cubes": cubes,
            "layers": layers, "cells_per_triangle": per, "by_cells": by_cells, "memory": mem}


def floor_mm(spec: dict) -> tuple[int, float, int] | None:
    """A body on the ground: (axis, the floor's place in millimetres, +1 when the fluid is on the floor's + side)."""
    g = spec.get("ground") or {}
    if not g:
        return None
    return int(g["axis"]), float(g["at_m"]) * MM, (1 if g["side"] == "min" else -1)


def _give_back_memory() -> None:
    """Freed memory handed back to the machine (glibc keeps a freed heap for itself otherwise: gmsh's mesh, cleared,
    still counted against the stage through the stitch). Nothing where there is no glibc."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


def fill_from_gmsh(gmsh, P: np.ndarray) -> tuple[np.ndarray, np.ndarray, int]:
    """(points: the stack's P then gmsh's own nodes, gmsh's tetrahedra into them, how many gmsh nodes are the stack's).
    gmsh may renumber nodes as it meshes: its nodes are matched to the stack's points by position (the surface nodes
    are ours, to the last digit), and the rest are the filler's own."""
    from scipy.spatial import cKDTree
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    xyz = xyz.reshape(-1, 3)
    tags = tags.astype(np.int64)
    span = float(np.ptp(P, axis=0).max()) or 1.0
    # only a match within the tolerance matters: the search stops there (the far field's nodes, nowhere near the
    # wall, took 33 s to place against the stack's points on 00047627; the same matches either way)
    dist, near = cKDTree(P).query(xyz, k=1, distance_upper_bound=2e-9 * span)
    extra = dist > 1e-9 * span
    gidx = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
    gidx[tags[~extra]] = near[~extra]
    gidx[tags[extra]] = len(P) + np.arange(int(extra.sum()))
    Pall = np.vstack([P, xyz[extra]])
    et, _e, en = gmsh.model.mesh.getElements(3)
    tets = np.zeros((0, 4), dtype=np.int64)
    for k, conn in zip(et, en, strict=True):
        if int(k) == 4:
            tets = gidx[conn.astype(np.int64).reshape(-1, 4)]
    return Pall, tets, int((~extra).sum())


#: LAD-cfd-19's quality pass on route P's tetrahedra (the plain fill and the hex core's band): gmsh's optimisers run in
#: turn after the fill, the layer top and every other surface held; each result is kept only when it is worse in
#: nothing and better in something - tetrahedra with no height, faces past 85 degrees, faces past 70, the worst face
#: (prism_layers.fill_angles: the fill's own faces and those it stands on the layer top with). Netgen alone, unjudged,
#: made the rocket's fill worse (4,291 faces past 70 against 2,382); on 00042245 it halved the faces past 85 (49 -> 24)
#: but nearly tripled those past 70 (196 -> 556), which is no gain: a trade is not taken.
FILL_OPTIMISERS: tuple[str, ...] = ("", "Netgen")
#: ...on a fill of at most this many tetrahedra (each judge holds the fill's faces, about 0.4 KB a tetrahedron; a
#: bigger fill keeps the stage's memory for the stitch, 00116175: 15 M tetrahedra)
FILL_PASS_MAX_TETS = 4_000_000
#: ...and Netgen's step only on a fill of at most this many tetrahedra, and only while a face past 70 is left after
#: gmsh's own step. Measured on the 123-part run's 78 route-P fills (testlab-5, 1 Dec): Netgen took 8 s on average
#: under 100 k tetrahedra, 22 s at 100-300 k, 53 s (up to 104) at 300-600 k and 113-281 s above; over all 78 it
#: took no face past 85 away and 188 past 70 (gmsh's own step, 1-30 s: 14 and 228), and 17 of the 33 times it was
#: kept the fill had no face past 70 left to take. Decided by size, not by clock (the same part, the same fill).
NETGEN_MAX_TETS = 300_000


#: LAD-cfd-19 amended (2 Dec): the worst face of a kept fill may rise while it stays under this (degrees) - the faces
#: past it are counted on their own. A step with fewer faces past 70 was thrown away when its worst face rose at all:
#: kp505 (lab, 2 Dec) came out with 68 faces past 70 instead of 89 once that rise was allowed, none past 85 either way
FILL_WORST_OK = 85.0


def fill_better(cand: tuple, score: tuple) -> bool:
    """LAD-cfd-19's judge of one optimiser's fill against the best so far, each scored (flat tetrahedra, faces past
    85, faces past 70, the worst face): kept when no count is worse and the fill is better in something - a count, or
    the worst face. The worst face may rise as long as it stays under FILL_WORST_OK."""
    counts, best = tuple(cand[:3]), tuple(score[:3])
    if any(a > b for a, b in zip(counts, best, strict=True)):
        return False
    worst, was = float(cand[3]), float(score[3])
    if worst > was and worst >= FILL_WORST_OK:
        return False
    return counts != best or worst < was


def kept_fill(gmsh, stack, rec: dict, size: float) -> tuple[np.ndarray, np.ndarray, int]:
    """fill_from_gmsh after FILL_OPTIMISERS, each kept only when better (the judge above) and only when the fill's
    boundary is the same surface as before; `size` the fill's cell on the layer top (a tetrahedron under
    BAND_HEIGHT_FLOOR of it has no height). The record says what each did (fill_quality_pass)."""
    from meshpipeline.engines.bodyfit import prism_layers as PL
    from meshpipeline.engines.bodyfit.hexcore_band import boundary_faces_count, flat_tets
    P = stack.points()
    best = fill_from_gmsh(gmsh, P)

    def judge(f):
        a = PL.fill_angles(f[0], f[1], stack)
        return (flat_tets(f[0], f[1], size), int((a > 85).sum()), int((a > 70).sum()),
                round(float(a.max()) if len(a) else 0.0, 3))
    if len(best[1]) > FILL_PASS_MAX_TETS:
        rec["fill_quality_pass"] = [{"skipped": f"{len(best[1])} tetrahedra, over {FILL_PASS_MAX_TETS}"}]
        return best
    score = judge(best)
    bnd = boundary_faces_count(best[1])
    out: list = [{"made": list(score)}]
    for method in FILL_OPTIMISERS:
        if method == "Netgen" and (len(best[1]) > NETGEN_MAX_TETS or score[2] == 0):
            out.append({"method": method, "skipped": (f"{len(best[1])} tetrahedra, over {NETGEN_MAX_TETS}"
                                                      if len(best[1]) > NETGEN_MAX_TETS else "no face past 70 left")})
            continue
        t = time.monotonic()
        try:
            gmsh.model.mesh.optimize(method)
        except Exception as exc:  # noqa: BLE001 - an optimiser that stops leaves the fill as it was
            out.append({"method": method or "gmsh", "stopped": str(exc)[:80]})
            continue
        cand = fill_from_gmsh(gmsh, P)
        # the fill's boundary must be the same surface, every surface node the stack's own as before
        same = cand[2] == best[2] and boundary_faces_count(cand[1]) == bnd
        sc = judge(cand) if same else None
        keep = sc is not None and fill_better(sc, score)
        out.append({"method": method or "gmsh", "score": list(sc) if sc else "boundary moved", "kept": keep,
                    "s": round(time.monotonic() - t, 1)})
        if keep:
            best, score = cand, sc
    rec["fill_quality_pass"] = out
    return best


def _fill_and_write(gmsh, ws: Path, spec: dict, stack, inner_tag: int, rec: dict) -> bool:
    """Route P after the tetrahedra: prisms + tetrahedra stitched into constant/polyMesh (metres), after the judged
    quality pass (kept_fill). False: the stitch would not fit the machine (_stitch_fits; the reason is in the
    record)."""
    from meshpipeline.engines.bodyfit import prism_layers as PL
    Pall, tets, matched = kept_fill(gmsh, stack, rec, float(spec["wall_m"]) * MM)
    rec["filler_nodes_matched"] = matched
    # gmsh's own copy of the mesh is not needed again: it goes before the stitch (on the heat sink 00025560 gmsh
    # held 1.7 GB through the stitch, the stage's peak)
    gmsh.clear()
    _give_back_memory()
    if not _stitch_fits(len(tets) + int(stack.prism_live().sum()), rec, tets=len(tets),
                        layer_cells=int(stack.layered.sum()), layers=int(stack.n), spec=spec):
        return False
    nv = len(stack.V)
    lo = np.asarray(spec["domain_min"], float) * MM
    hi = np.asarray(spec["domain_max"], float) * MM
    tol = 1e-6 * float((hi - lo).max())
    ax, sign = int(spec["flow_axis"]), int(spec.get("flow_sign") or 1)
    split_io = bool(spec.get("inlet_name") and spec.get("outlet_name"))
    names = [spec["wall_name"], *( [spec["inlet_name"], spec["outlet_name"]] if split_io else []), spec["far_name"]]
    types = ["wall"] + ["patch"] * (len(names) - 1)
    far_idx = len(names) - 1
    floor = floor_mm(spec)
    if floor is not None:
        names.append(str(spec["ground"]["name"]))
        types.append("wall")

    def patch_of(rows):
        rows = np.asarray(rows)
        wall = np.where(rows < 0, 0, rows) < nv
        on_wall = (wall | (rows < 0)).all(axis=1)
        F = np.where(rows < 0, rows[:, :1], rows)
        c = Pall[F].mean(axis=1)
        out = np.full(len(rows), far_idx)
        if split_io:
            upf = np.abs(c[:, ax] - (lo[ax] if sign > 0 else hi[ax])) < tol
            dnf = np.abs(c[:, ax] - (hi[ax] if sign > 0 else lo[ax])) < tol
            out[upf] = 1
            out[dnf] = 2
        onbox = (np.abs(c - lo) < tol).any(axis=1) | (np.abs(c - hi) < tol).any(axis=1)
        out[~onbox] = -1
        out[on_wall] = 0
        if floor is not None:
            # every corner on the floor: the ground (a wall face never lies in it - the body was cut there - and a
            # floor triangle whose corners are all on the contact would otherwise read as wall)
            out[(np.abs(Pall[F][:, :, floor[0]] - floor[1]) < tol).all(axis=1)] = len(names) - 1
        return out
    pm = ws / "constant" / "polyMesh"
    import shutil
    shutil.rmtree(pm, ignore_errors=True)
    res = PL.write_polymesh(pm, Pall, tets, stack.prisms(), stack.split_sides(), patch_of, names, types,
                            cells=stack.step_cells())
    rec.update({f"stitch_{k}": v for k, v in res.items()})
    rec["cells"] = res["cells"]
    rec["elements3d"] = {"Tetrahedron 4": res["tets"], "Prism 6": res["prisms"],
                         "layer cells (step bands merged)": res["layer_cells"]}
    return True


def _box_entities(gmsh, ws: Path, pts: np.ndarray, used: np.ndarray) -> dict[str, int]:
    """A grounded body's box (BOX_FILE) as discrete surfaces, one per patch: its nodes on the contact are the wall
    surface's own (`pts[used]`, gmsh tags used + 1, matched by position), the rest numbered after them."""
    from scipy.spatial import cKDTree
    Xb, Tb, code = read_box(ws)
    span = float(np.ptp(Xb, axis=0).max()) or 1.0
    dist, near = cKDTree(pts[used]).query(Xb, k=1)
    hit = dist <= 1e-9 * span
    tag_of = np.empty(len(Xb), dtype=np.int64)
    tag_of[hit] = used[near[hit]] + 1
    first = int(len(pts)) + 1
    tag_of[~hit] = first + np.arange(int((~hit).sum()))
    out: dict[str, int] = {}
    for k, name in enumerate(BOX_PATCHES):
        m = code == k
        if not m.any():
            continue
        tag = gmsh.model.addDiscreteEntity(2)
        if not out:
            gmsh.model.mesh.addNodes(2, tag, tag_of[~hit].tolist(), Xb[~hit].ravel().tolist())
        gmsh.model.mesh.addElementsByType(tag, 2, [], tag_of[Tb[m]].ravel().tolist())
        out[name] = tag
    return out


#: PLAN-cfd-9's growth into the air on route P's plain fill (LAD-cfd-19): from the layer top's OWN size - the size of
#: its nearest triangle - growing by the plan's growth rate per unit of distance, to the far-field size; never coarser
#: than the plan's wall cell grown the same way. gmsh's own extension from the boundary (MeshSizeExtendFromBoundary)
#: interpolates the boundary's sizes across the coarse first tetrahedra of the empty mesh, so on a wrapped wall (its
#: triangles far under the wall cell: board prop12 0.49 mm median against 1.25 mm) the wall's size reached metres into
#: the air: 20.1 M tetrahedra where the plan expected 0.54 M cells, the glider 46.3 M against the cube fill's 3.0 M
FILL_GRADED = True


#: a cone region as this many gmsh Cylinder fields along its axis (gmsh has no cone field)
CONE_SLICES = 8


def region_fields(field, spec: dict, hfar: float) -> list[int]:
    """The engineer's refinement regions as gmsh fields (mm): a Box, a Ball or a Cylinder holding its size inside and
    the far size outside, so the tetrahedra between the layers and the cubes keep it too. A cone is CONE_SLICES
    Cylinders along its axis, each as wide as its slice's wider end (it covers the cone, a little more at its side)."""
    out = []
    for r in spec.get("regions") or []:
        size = float(r.get("m") or 0.0) * MM
        if size <= 0:
            continue
        try:
            if r.get("box"):
                b = [float(x) * MM for x in r["box"]]
                f = field.add("Box")
                for key, val in zip(("XMin", "YMin", "ZMin", "XMax", "YMax", "ZMax"),
                                    [min(b[0], b[3]), min(b[1], b[4]), min(b[2], b[5]),
                                     max(b[0], b[3]), max(b[1], b[4]), max(b[2], b[5])], strict=True):
                    field.setNumber(f, key, val)
            elif r.get("sphere"):
                s = [float(x) * MM for x in r["sphere"]]
                f = field.add("Ball")
                for key, val in zip(("XCenter", "YCenter", "ZCenter", "Radius"), s, strict=True):
                    field.setNumber(f, key, val)
            elif r.get("cylinder"):
                c = [float(x) * MM for x in r["cylinder"]]
                f = field.add("Cylinder")
                mid = [(c[i] + c[i + 3]) / 2 for i in range(3)]
                half = [(c[i + 3] - c[i]) / 2 for i in range(3)]
                for key, val in zip(("XCenter", "YCenter", "ZCenter", "XAxis", "YAxis", "ZAxis", "Radius"),
                                    [*mid, *half, c[6]], strict=True):
                    field.setNumber(f, key, val)
            elif r.get("cone"):
                c = [float(x) * MM for x in r["cone"]]
                for k in range(CONE_SLICES):
                    s0, s1 = k / CONE_SLICES, (k + 1) / CONE_SLICES
                    p0 = [c[i] + (c[i + 3] - c[i]) * s0 for i in range(3)]
                    p1 = [c[i] + (c[i + 3] - c[i]) * s1 for i in range(3)]
                    rad = max(c[6] + (c[7] - c[6]) * s0, c[6] + (c[7] - c[6]) * s1)
                    f = field.add("Cylinder")
                    for key, val in zip(("XCenter", "YCenter", "ZCenter", "XAxis", "YAxis", "ZAxis", "Radius"),
                                        [*((p0[i] + p1[i]) / 2 for i in range(3)),
                                         *((p1[i] - p0[i]) / 2 for i in range(3)), rad], strict=True):
                        field.setNumber(f, key, val)
                    field.setNumber(f, "VIn", size)
                    field.setNumber(f, "VOut", hfar)
                    out.append(f)
                continue
            else:
                continue
            field.setNumber(f, "VIn", size)
            field.setNumber(f, "VOut", hfar)
            out.append(f)
        except Exception:  # noqa: BLE001 - a region gmsh refuses leaves the fill as planned
            print(f"[fill] a refinement region gmsh would not take was left out: {r}", flush=True)
    return out


def fill_sizes(gmsh, spec: dict, inner: list[int], rec: dict, *, graded: bool) -> None:
    """The plain fill's sizes (PLAN-cfd-9): the plan's wall cell growing by its growth rate with the distance from
    `inner`, to the far-field size, finer in the near wake; with `graded` (route P, FILL_GRADED) also from the inner
    surface's own triangles (_graded_from_wall) and nothing else - gmsh's extension from the boundary is off, as it
    would carry the boundary's sizes unchanged across its first, coarse tetrahedra."""
    h0, hmin, hfar = float(spec["wall_m"]) * MM, float(spec["min_m"]) * MM, float(spec["far_m"]) * MM
    f1 = gmsh.model.mesh.field.add("Distance")
    gmsh.model.mesh.field.setNumbers(f1, "SurfacesList", inner)
    f2 = gmsh.model.mesh.field.add("MathEval")
    gmsh.model.mesh.field.setString(f2, "F", f"min({hfar:.9g}, {h0:.9g} + {float(spec['growth_rate']):.9g}*F{f1})")
    fields = [f2]
    if graded:
        fields.append(_graded_from_wall(gmsh, spec, inner, rec))
    if spec.get("wake_min") and spec.get("wake_max"):
        wl = [v * MM for v in spec["wake_min"]]
        wh = [v * MM for v in spec["wake_max"]]
        fb = gmsh.model.mesh.field.add("Box")
        gmsh.model.mesh.field.setNumber(fb, "VIn", float(spec["wake_m"]) * MM)
        gmsh.model.mesh.field.setNumber(fb, "VOut", hfar)
        for key, v in zip(("XMin", "YMin", "ZMin", "XMax", "YMax", "ZMax"), [*wl, *wh], strict=True):
            gmsh.model.mesh.field.setNumber(fb, key, v)
        gmsh.model.mesh.field.setNumber(fb, "Thickness", 0.5 * (wh[spec["flow_axis"]] - wl[spec["flow_axis"]]))
        fields.append(fb)
    fields += region_fields(gmsh.model.mesh.field, spec, hfar)
    fm = gmsh.model.mesh.field.add("Min")
    gmsh.model.mesh.field.setNumbers(fm, "FieldsList", fields)
    gmsh.model.mesh.field.setAsBackgroundMesh(fm)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
    gmsh.option.setNumber("Mesh.MeshSizeMax", hfar)
    gmsh.option.setNumber("Mesh.MeshSizeMin", hmin)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0 if graded else 1)


def _graded_from_wall(gmsh, spec: dict, inner: list[int], rec: dict) -> int:
    """The graded field (FILL_GRADED): gmsh's Extend field over `inner` - the nearest boundary triangle's size hb, then
    hb + (far - hb) x distance / reach, reach = (far - wall cell) / growth rate: from the wall cell the plan's own
    grading, from a finer triangle the same growth to within (far - hb) / (far - wall cell). Returns its tag."""
    g = float(spec["growth_rate"])
    h0, hfar = float(spec["wall_m"]) * MM, float(spec["far_m"]) * MM
    reach = max(hfar - h0, 0.0) / g if g > 0 else 0.0
    fe = gmsh.model.mesh.field.add("Extend")
    gmsh.model.mesh.field.setNumbers(fe, "SurfacesList", inner)
    gmsh.model.mesh.field.setNumber(fe, "DistMax", max(reach, h0))
    gmsh.model.mesh.field.setNumber(fe, "SizeMax", hfar)
    gmsh.model.mesh.field.setNumber(fe, "Power", 1.0)
    rec["fill_grading"] = {"rule": "PLAN-cfd-9", "growth": g, "reach_mm": round(reach, 4), "far_mm": round(hfar, 4),
                           "from": "the layer top's own triangles"}
    return fe


#: route P/P1: when gmsh stops on the filler surface at a point it names (a crossing the builder's check did not see),
#: the columns there are lowered (prism_layers.lower_at) and the fill is tried again, at most this many times
HXT_RETRIES = 3


class _FillAgain(Exception):
    """volume(): the filler's columns were lowered where gmsh stopped; fill again."""


_PLC_POINT =re.compile(r"intersect at point \(\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)")


def _plc_points(text: str) -> list[list[float]]:
    """The points gmsh's boundary check names in its output ("A segment and a facet intersect at point (x,y,z)",
    "Two facets intersect at point (x,y,z)"), each once."""
    out: list[list[float]] = []
    for m in _PLC_POINT.finditer(text):
        p = [float(m.group(i)) for i in (1, 2, 3)]
        if p not in out:
            out.append(p)
    return out


#: LAD-cfd-tmp22: the stop's place read from the nodes gmsh recorded with it, when its words name no point
RULE_ERROR_NODES = "LAD-cfd-tmp22"


def _error_nodes(gmsh, most: int = 64) -> list[list[float]]:
    """LAD-cfd-tmp22: where gmsh's last stop was, from the nodes it recorded with it (getLastNodeError: "Invalid
    boundary mesh (overlapping facets)" names no point in its words), each once, at most `most`."""
    try:
        tags = list(gmsh.model.mesh.getLastNodeError())[:most]
    except Exception:  # noqa: BLE001 - an older gmsh, or nothing recorded
        return []
    out: list[list[float]] = []
    for t in tags:
        try:
            xyz = gmsh.model.mesh.getNode(int(t))[0]
        except Exception:  # noqa: BLE001 - a node gmsh dropped since; the others still say where
            xyz = []
        p = [float(x) for x in xyz[:3]]
        if len(p) == 3 and p not in out:
            out.append(p)
    return out


#: LAD-cfd-tmp60, THE LAST RUNG: the bare wall filled with plain tetrahedra and no layers - T by HXT, T1 by gmsh's
#: Delaunay filler (engines/bodyfit/last_rung)
LAST_RUNG_ROUTES = ("T", "T1")
#: the routes whose plain fill is gmsh's Delaunay filler (the rest: HXT)
DELAUNAY_FILL_ROUTES = ("P1", "T1")


#: LAD-cfd-tmp76: a fill that stops naming no point ("two exactly self-intersecting facets") is placed by the surface it
#: was given - its pairs folded flat and its slivers (wall_spot_mend's definitions, the wall stage's WALL-tmp37) - so the
#: stop names the spot: route P lowers the columns there, the last rung mends the wall there
RULE_FLAT_SPOTS = "LAD-cfd-tmp76"


def flat_spots(X: np.ndarray, T: np.ndarray, h: float | None = None, most: int = 64) -> list[list[float]]:
    """LAD-cfd-tmp76: the centres (mm) of the surface's slivers and of the worse triangle of each pair folded flat."""
    from meshpipeline.engines.bodyfit import wall_spot_mend as WM
    T = np.asarray(T, np.int64)
    if not len(T):
        return []
    bad = WM.bad_triangles(np.asarray(X, float), T, h)
    return np.asarray(X, float)[T[bad[:most]]].mean(axis=1).tolist()


def _flat_spots_filler(stack, rec: dict) -> list[list[float]]:
    try:
        P, F = stack.filler_surface()
        pts = flat_spots(P, F)
    except Exception as exc:  # noqa: BLE001 - a look that fails names nothing; the stop stands as it was
        rec["flat_spots_why"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return []
    rec["flat_spots_filler"] = int(len(pts))
    return pts


def _flat_spots_gmsh(gmsh, rec: dict) -> list[list[float]]:
    try:
        X, T = _wall_mesh(gmsh, None)
        used = np.unique(T)
        pts = flat_spots(X, T) if len(used) else []
    except Exception as exc:  # noqa: BLE001 - as above
        rec["flat_spots_why"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return []
    rec["flat_spots_surface"] = int(len(pts))
    return pts


def _generate_named(gmsh, rec: dict) -> None:
    """LAD-cfd-tmp60: gmsh's 3-D mesh; when it stops, the points it named (its words, else the nodes it recorded) go to
    rec["fill_points_mm"] before the stop is raised as before. gmsh's own words still reach the log."""
    import tempfile
    sys.stdout.flush()
    sys.stderr.flush()
    saved = os.dup(1), os.dup(2)
    with tempfile.TemporaryFile() as cap:
        os.dup2(cap.fileno(), 1)
        os.dup2(cap.fileno(), 2)
        try:
            gmsh.model.mesh.generate(3)
        except Exception:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            cap.seek(0)
            said = _plc_points(cap.read().decode(errors="replace"))
            nodes = [] if said else _error_nodes(gmsh)
            flat = [] if said or nodes else _flat_spots_gmsh(gmsh, rec)
            pts = said or nodes or flat
            X = T = None
            if not pts:
                try:
                    X, T = _wall_mesh(gmsh, None)
                except Exception:  # noqa: BLE001 - nothing to look at; said as not found
                    pass
            place_stop(rec, pts, "gmsh's words" if said else RULE_ERROR_NODES if nodes else RULE_FLAT_SPOTS, X, T)
            raise
        finally:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            os.close(saved[0])
            os.close(saved[1])
            cap.seek(0)
            text = cap.read()
            if text:
                os.write(1, text)


def _generate_or_lower(gmsh, stack, rec: dict, tries: int) -> bool:
    """gmsh's 3-D mesh of route P's filler. True: made. False: gmsh stopped on a crossing of the filler surface at
    points it named and the columns there were lowered (the caller fills again). gmsh's own words still reach the
    log; any other stop is raised as before."""
    import tempfile

    from meshpipeline.engines.bodyfit import prism_layers as PL
    sys.stdout.flush()
    sys.stderr.flush()
    saved = os.dup(1), os.dup(2)
    with tempfile.TemporaryFile() as cap:
        os.dup2(cap.fileno(), 1)
        os.dup2(cap.fileno(), 2)
        try:
            gmsh.model.mesh.generate(3)
            return True
        except Exception as exc:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            cap.seek(0)
            said = _plc_points(cap.read().decode(errors="replace"))
            nodes = [] if said else _error_nodes(gmsh)
            pts = said or nodes or _flat_spots_filler(stack, rec)
            by = "gmsh's words" if said else RULE_ERROR_NODES if nodes else RULE_FLAT_SPOTS
            if not pts:
                # (LAD-cfd-tmp76: nothing named and nothing flat on the filler: the stop is still placed when it can be;
                # LAD-cfd-tmp79: the filler's own crossings, through a facet or flat on each other, last)
                flat = _flat_spots_gmsh(gmsh, rec)
                X = T = None
                if not flat:
                    try:
                        X, T = stack.filler_surface()
                    except Exception:  # noqa: BLE001 - nothing to look at; said as not found
                        pass
                place_stop(rec, flat, RULE_FLAT_SPOTS, X, T)
                raise
            if tries >= HXT_RETRIES:
                place_stop(rec, pts, by)
                raise
            n = PL.lower_at(stack, pts, rec)
            rec.setdefault("filler_hxt_retries", []).append(
                {"points_mm": [[round(x, 4) for x in p] for p in pts[:4]], "columns_lowered": n, "why": str(exc)[:120],
                 "found_by": by})
            if not n:
                place_stop(rec, pts, by)
                raise
            return False
        finally:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            os.close(saved[0])
            os.close(saved[1])
            cap.seek(0)
            text = cap.read()
            if text:
                os.write(1, text)


def volume(ws: Path, spec: dict, route: str, rec: dict, stack=None, tries: int = 0) -> int:
    import gmsh
    grounded = bool(spec.get("ground"))
    if grounded and route in ("A", "A2"):
        rec["why"] = ("gmsh's own layers cannot end on the ground (their side would cut the floor's mesh); route A is "
                      "not run on a body on the ground")
        return FAILED
    if stack is None:
        if route in P_ROUTES and not _p_fits(ws, spec, rec):
            return FAILED
        if route in P_ROUTES:
            note_stage(ws, "layers", "adding wall layers")
        stack = layered_wall(ws, spec, rec) if route in P_ROUTES else None
    # THE FILL, for the live line (engines/mesher_stage): by cubes when the hex core fills it; a fill again when the
    # layers were lowered where gmsh stopped
    note_stage(ws, "fill_again" if tries else ("cubes" if HEXCORE[0] else "cells"), route)
    _give_back_memory()
    rec["fill_threads"] = _volume_threads(spec)
    if FILL_ONE_THREAD:
        rec["fill_threads_rule"] = RULE_ONE_THREAD
    _start(gmsh, rec["fill_threads"])
    try:
        gmsh.model.add("vol")
        geo = gmsh.model.geo
        box_tags: dict[str, int] = {}
        if stack is not None:
            # route P: the filler starts from the stack's closed surface, its nodes numbered as the stack's points
            Pp, F = stack.filler_surface()
            used = np.unique(F)
            tag = gmsh.model.addDiscreteEntity(2)
            gmsh.model.mesh.addNodes(2, tag, (used + 1).tolist(), Pp[used].ravel().tolist())
            gmsh.model.mesh.addElementsByType(tag, 2, [], (F + 1).ravel().tolist())
            base = [(2, tag)]
            if grounded and not HEXCORE[0]:
                box_tags = _box_entities(gmsh, ws, Pp, used)
        elif grounded:
            # the wall as the surface stage left it (open along the contact), and the box meshed with it
            Vw, Tw = _read_wall(ws)
            tag = gmsh.model.addDiscreteEntity(2)
            gmsh.model.mesh.addNodes(2, tag, (np.arange(len(Vw)) + 1).tolist(), Vw.ravel().tolist())
            gmsh.model.mesh.addElementsByType(tag, 2, [], (Tw + 1).ravel().tolist())
            base = [(2, tag)]
            if not HEXCORE[0]:
                # (the hex core's band closes on its own piece of floor: engines/bodyfit/hexcore_band)
                box_tags = _box_entities(gmsh, ws, Vw, np.arange(len(Vw)))
        else:
            gmsh.merge(str(ws / SURFACE_STL))
            base = list(gmsh.model.getEntities(2))
        hfar = spec["far_m"] * MM
        lo = [v * MM for v in spec["domain_min"]]
        hi = [v * MM for v in spec["domain_max"]]
        layer_vols: list[int] = []
        inner = [s[1] for s in base]
        if route in ("A", "A2") and int(spec.get("layers") or 0) > 0:
            n, g, h1 = int(spec["layers"]), float(spec["layer_growth"]), float(spec["first_m"]) * MM
            hs = np.cumsum(h1 * g ** np.arange(n))
            rec["layer_total_mm"] = float(hs[-1])
            gmsh.option.setNumber("Geometry.ExtrudeReturnLateralEntities", 0)
            vidx = _layer_scale(gmsh, base[0][1], float(hs[-1]), rec, ws if route == "A2" else None)
            e = geo.extrudeBoundaryLayer(base, [1] * n, hs.tolist(), True, False, vidx)
            inner = [x[1] for x in e if x[0] == 2]
            layer_vols = [x[1] for x in e if x[0] == 3]
        if HEXCORE[0]:
            # LAD-cfd-23: the air past a thin band is the hex core's cubes - the band closes on their join, not the box
            # (on a body on the ground, and on its own piece of the floor where the cut reached it)
            from meshpipeline.engines.bodyfit.hexcore_band import FILL_AGAIN, close_on_join
            # route P: the band's fill stops at a point gmsh names like the plain fill does, and is refilled the same
            # way (LAD-cfd-19: the columns there lowered, at most HXT_RETRIES times)
            fill = None if stack is None else (lambda: _generate_or_lower(gmsh, stack, rec, tries))

            def lower(pts) -> bool:
                # LAD-cfd-tmp75: a flat band cell the optimisers left lowers the columns under it (the same budget of
                # fills as a crossing gmsh names); False when no fill is left or nothing is layered there
                from meshpipeline.engines.bodyfit import prism_layers as PL
                return stack is not None and tries < HXT_RETRIES and PL.lower_at(stack, pts, rec) > 0
            rc = close_on_join(gmsh, ws, spec, route, rec, base=base, inner=inner, layer_vols=layer_vols,
                               stack=stack, generate=fill, lower=lower)
            if rc == FILL_AGAIN:
                raise _FillAgain
            return rc
        fc: dict = {}
        if grounded:
            # the wall and the box are one closed boundary (the body stands on the floor)
            vfl = geo.addVolume([geo.addSurfaceLoop([*inner, *box_tags.values()])])
            geo.synchronize()
        else:
            p = {}
            for i in range(2):
                for j in range(2):
                    for k in range(2):
                        p[i, j, k] = geo.addPoint([lo, hi][i][0], [lo, hi][j][1], [lo, hi][k][2], hfar)

            def face(corners):
                ls = [geo.addLine(p[a], p[b]) for a, b in zip(corners, corners[1:] + corners[:1], strict=True)]
                return geo.addPlaneSurface([geo.addCurveLoop(ls)])
            fc = {(0, 0): face([(0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)]),
                  (0, 1): face([(1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0)]),
                  (1, 0): face([(0, 0, 0), (0, 0, 1), (1, 0, 1), (1, 0, 0)]),
                  (1, 1): face([(0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)]),
                  (2, 0): face([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]),
                  (2, 1): face([(0, 0, 1), (0, 1, 1), (1, 1, 1), (1, 0, 1)])}
            geo.removeAllDuplicates()
            geo.synchronize()
            vfl = geo.addVolume([geo.addSurfaceLoop(list(fc.values())), geo.addSurfaceLoop(inner)])
            geo.synchronize()
        fill_sizes(gmsh, spec, inner, rec, graded=stack is not None and FILL_GRADED)
        # HXT, except route P1: route P again with gmsh's Delaunay filler, for a fill HXT stopped on (the rotor,
        # lab 30 Nov: a memory fault inside HXT on the layer top)
        gmsh.option.setNumber("Mesh.Algorithm3D", 1 if route in DELAUNAY_FILL_ROUTES else 10)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        ax, sign = int(spec["flow_axis"]), int(spec.get("flow_sign") or 1)
        up, down = (ax, 0) if sign > 0 else (ax, 1), (ax, 1) if sign > 0 else (ax, 0)
        gmsh.model.addPhysicalGroup(2, [s[1] for s in base], name=spec["wall_name"])
        if grounded:
            names = {"ground": spec["ground"]["name"], "far": spec["far_name"],
                     "inlet": spec.get("inlet_name"), "outlet": spec.get("outlet_name")}
            for key, tag_ in box_tags.items():
                gmsh.model.addPhysicalGroup(2, [tag_], name=str(names[key]))
        elif spec.get("inlet_name") and spec.get("outlet_name"):
            sides = [fc[(d, s)] for d in range(3) for s in range(2) if d != ax]
            gmsh.model.addPhysicalGroup(2, [fc[up]], name=spec["inlet_name"])
            gmsh.model.addPhysicalGroup(2, [fc[down]], name=spec["outlet_name"])
            gmsh.model.addPhysicalGroup(2, sides, name=spec["far_name"])
        else:
            sides = [fc[(d, s)] for d in range(3) for s in range(2) if d != ax]
            gmsh.model.addPhysicalGroup(2, [fc[up], fc[down], *sides], name=spec["far_name"])
        gmsh.model.addPhysicalGroup(3, [vfl, *layer_vols], name="fluid")
        t = time.monotonic()
        if stack is None and route in LAST_RUNG_ROUTES:
            # LAD-cfd-tmp60: the last rung's fill records where gmsh stopped, so the wall can be mended there
            _generate_named(gmsh, rec)
        elif stack is None:
            gmsh.model.mesh.generate(3)
        elif not _generate_or_lower(gmsh, stack, rec, tries):
            raise _FillAgain
        rec["volume_s"] = round(time.monotonic() - t, 1)
        types = {}
        for et, etags in zip(*gmsh.model.mesh.getElements(3)[:2], strict=True):
            types[gmsh.model.mesh.getElementProperties(int(et))[0]] = int(len(etags))
        rec["elements3d"] = types
        rec["cells"] = int(sum(types.values()))
        if stack is not None:
            # the tetrahedra on the layer top: the judged quality pass (kept_fill) runs inside the write
            t = time.monotonic()
            ok = _fill_and_write(gmsh, ws, spec, stack, base[0][1], rec)
            rec["optimise_and_write_s"] = round(time.monotonic() - t, 1)
            return 0 if ok else FAILED
        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        gmsh.option.setNumber("Mesh.Binary", 0)
        gmsh.option.setNumber("Mesh.SaveAll", 0)
        gmsh.option.setNumber("Mesh.ScalingFactor", 1.0 / MM)
        gmsh.write(str(ws / f"bodyfit_{route}.msh"))
        return 0
    except _FillAgain:
        pass
    finally:
        gmsh.finalize()
    # the columns where gmsh stopped were lowered: the same stack filled again (a fresh gmsh model)
    return volume(ws, spec, route, rec, stack=stack, tries=tries + 1)


def main(argv: list[str]) -> int:
    ws, stage = Path(argv[0]), argv[1]
    if len(argv) > 2 and argv[2].isdigit():
        THREADS[0] = int(argv[2])
    HEXCORE[0] = "hexcore" in argv[3:]
    HEAL[0] = "heal" in argv[3:]
    spec = json.loads((ws / "bodyfit_spec.json").read_text())
    rec: dict = {"stage": stage}
    t0 = time.monotonic()
    rc = FAILED
    try:
        if stage == "surface":
            cad = json.loads((ws / "bodyfit_cad.json").read_text())
            rc = surface(ws, spec, cad, rec)
        elif stage == "wrap":
            rc = wrap(ws, spec, rec)
        else:
            rc = volume(ws, spec, stage, rec)
    except Exception as exc:  # noqa: BLE001 - the stage's failure is its record; the runner decides
        rec["why"] = f"gmsh stopped: {type(exc).__name__}: {str(exc)[:300]}"
        # WALL-tmp1: where it stopped (the last calls), so a failure is classed by its place, not only its words
        import traceback
        rec["where"] = [f"{f.name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)[-3:]]
        rc = FAILED
    rec["ok"] = rc == 0
    rec["seconds"] = round(time.monotonic() - t0, 1)
    _record(ws, stage, rec)
    print("BODYFIT", json.dumps(rec, default=float), flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
