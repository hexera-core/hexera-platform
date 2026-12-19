# Responsibility: Build the hex core of a CAD-fitted mesh where the mesh is built (the mesh image): the octree of cubes in the plan's box (blockMesh + snappyHexMesh castellation only), the cut short of the body with its pinch repair, the join's squares split in their plane, the join surface for the band; then, per layer route, stitch the band of tetrahedra to the cubes - and fall back to plain tetrahedra by LAD-cfd-24.
# Owns: the core case (<case>/_hexcore), its record, the join on both sides, the per-route filler choice.
# Boundaries: the rules and words are engines/bodyfit/hexcore.py's; the band is gmsh's (engines/bodyfit/hexcore_band.py inside the bodyfit_mesh.py stage); the layer routes, the checks and the pick stay engines/bodyfit/runner.py's. OpenFOAM commands run through the runner's own guarded call, handed in.
# Collaborates with: engines/bodyfit/runner.py (prepare before route A, join_core inside each route, filled around each route), engines/bodyfit/bad_cells.py (where a mesh is flagged), engines/cfd_cell_measures.py (the polyMesh reader).
from __future__ import annotations

import logging
import math
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from meshpipeline.engines.bodyfit import hexcore as HX

logger = logging.getLogger(__name__)

MM = 1000.0
_HDR = "FoamFile\n{{\n    version 2.0; format ascii; class {cls}; {extra}object {obj};\n}}\n"
#: the core's points (and, once it is chosen, the case's) are written to this many digits, so the two sides of the
#: join are the same points when they are stitched
WRITE_PRECISION = 12
#: snappy's own refinement files, which no later tool reads and subsetMesh would carry stale
_SNAPPY_EXTRA = ("cellLevel", "pointLevel", "level0Edge", "surfaceIndex", "refinementHistory")
_ZONES = ("faceZones", "pointZones", "cellZones")

Foam = Callable[..., int]


# ----------------------------------------------------------------------------------------------- pure geometry
def read_binary_stl(path: Path) -> np.ndarray:
    """(n, 3, 3) triangles of a binary STL (gmsh writes the wall surface binary)."""
    raw = Path(path).read_bytes()
    n = int(np.frombuffer(raw[80:84], dtype="<u4")[0])
    dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    return np.frombuffer(raw[84:84 + 50 * n], dtype=dt)["v"].astype(float)


def _closest_on_triangles(p, a, b, c):
    """The closest point of each triangle (a, b, c) to each point p (rows paired)."""
    ab, ac, ap = b - a, c - a, p - a

    def dot(x, y):
        return np.einsum("ij,ij->i", x, y)
    d1, d2 = dot(ab, ap), dot(ac, ap)
    res = np.empty_like(p)
    done = (d1 <= 0) & (d2 <= 0)
    res[done] = a[done]
    bp = p - b
    d3, d4 = dot(ab, bp), dot(ac, bp)
    m = ~done & (d3 >= 0) & (d4 <= d3)
    res[m] = b[m]
    done |= m
    vc = d1 * d4 - d3 * d2
    with np.errstate(divide="ignore", invalid="ignore"):
        m = ~done & (vc <= 0) & (d1 >= 0) & (d3 <= 0)
        v = d1 / (d1 - d3)
        res[m] = a[m] + v[m, None] * ab[m]
        done |= m
        cp = p - c
        d5, d6 = dot(ab, cp), dot(ac, cp)
        m = ~done & (d6 >= 0) & (d5 <= d6)
        res[m] = c[m]
        done |= m
        vb = d5 * d2 - d1 * d6
        m = ~done & (vb <= 0) & (d2 >= 0) & (d6 <= 0)
        w = d2 / (d2 - d6)
        res[m] = a[m] + w[m, None] * ac[m]
        done |= m
        va = d3 * d6 - d5 * d4
        m = ~done & (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0)
        w = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        res[m] = b[m] + w[m, None] * (c[m] - b[m])
        done |= m
        m = ~done
        den = 1.0 / (va + vb + vc)
        res[m] = a[m] + ab[m] * (vb * den)[m, None] + ac[m] * (vc * den)[m, None]
    bad = ~np.isfinite(res).all(axis=1)
    if bad.any():
        cand = np.stack([a[bad], b[bad], c[bad]], axis=1)
        k = np.argmin(np.linalg.norm(cand - p[bad][:, None], axis=2), axis=1)
        res[bad] = cand[np.arange(len(k)), k]
    return res


class WallDistance:
    """Distance from points to a triangle surface: the nearest triangle centres and the triangles round the
    nearest vertex as candidates, the exact point-triangle distance over them."""

    def __init__(self, tris: np.ndarray, k: int = 16):
        from scipy.spatial import cKDTree
        t = np.asarray(tris, float).reshape(-1, 3, 3)
        X, inv = np.unique(t.reshape(-1, 3), axis=0, return_inverse=True)
        self.X, self.T = X, inv.reshape(-1, 3).astype(np.int64)
        self.tc = cKDTree(self.X[self.T].mean(axis=1))
        self.tv = cKDTree(self.X)
        self.k = int(min(k, len(self.T)))
        order = np.argsort(self.T.ravel(), kind="stable")
        vt, vs = order // 3, self.T.ravel()[order]
        start = np.searchsorted(vs, np.arange(len(self.X) + 1))
        deg = int(max(1, np.diff(start).max()))
        inc = np.full((len(self.X), min(deg, 16)), -1, np.int64)
        for j in range(inc.shape[1]):
            has = start[:-1] + j < start[1:]
            inc[has, j] = vt[start[:-1][has] + j]
        self.inc = inc

    def __call__(self, P, chunk: int = 100_000) -> np.ndarray:
        P = np.asarray(P, float).reshape(-1, 3)
        D = np.empty(len(P))
        for s in range(0, len(P), chunk):
            p = P[s:s + chunk]
            _, ct = self.tc.query(p, k=self.k)
            ct = np.asarray(ct).reshape(len(p), -1)
            _, nv = self.tv.query(p, k=1)
            cand = np.hstack([ct, self.inc[nv]])
            n = cand.shape[1]
            pp = np.repeat(p, n, axis=0)
            cc = cand.ravel()
            valid = cc >= 0
            t = self.T[np.where(valid, cc, 0)]
            q = _closest_on_triangles(pp, self.X[t[:, 0]], self.X[t[:, 1]], self.X[t[:, 2]])
            d = np.linalg.norm(q - pp, axis=1)
            d[~valid] = np.inf
            D[s:s + chunk] = d.reshape(len(p), n).min(axis=1)
        return D


def cell_boxes(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """(centre, largest box edge) of every cell of a read polyMesh (cfd_cell_measures.read's dict)."""
    nc, size = int(m["n_cells"]), m["size"]
    fid = np.repeat(np.arange(len(size)), size)
    X = m["points"][m["verts"]]
    lo, hi = np.full((nc, 3), np.inf), np.full((nc, 3), -np.inf)
    own, nei = m["owner"], m["neighbour"]
    np.minimum.at(lo, own[fid], X)
    np.maximum.at(hi, own[fid], X)
    inner = fid < len(nei)
    np.minimum.at(lo, nei[fid[inner]], X[inner])
    np.maximum.at(hi, nei[fid[inner]], X[inner])
    return 0.5 * (lo + hi), (hi - lo).max(axis=1)


def interface(own: np.ndarray, nei: np.ndarray, removed: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(the internal faces between a removed and a kept cell, the kept cell of each)."""
    a, b = removed[own[:len(nei)]], removed[nei]
    f = np.where(a != b)[0]
    return f, np.where(a[f], nei[f], own[f])


def pinched_faces(verts: np.ndarray, start: np.ndarray, size: np.ndarray, faces: np.ndarray,
                  open_ok: np.ndarray | None = None) -> np.ndarray:
    """Which of `faces` leave the surface they make pinched: an edge not shared by exactly two of them, or a corner
    whose faces do not form one sheet through their shared edges (a bow-tie). Boolean, one per face. `open_ok`
    (one per point): points where the surface may end - the floor under a body on the ground, where the band's own
    floor closes it - so an edge with both ends there may belong to one face."""
    faces = np.asarray(faces, np.int64)
    if not len(faces):
        return np.zeros(0, bool)
    sz = size[faces]
    occ_face = np.repeat(np.arange(len(faces)), sz)
    first = np.cumsum(sz) - sz
    local = np.arange(int(sz.sum())) - np.repeat(first, sz)
    # LAD-cfd-914: the point labels as 64-bit before the edge keys (min x big + max) are made - read lean as 32-bit,
    # the keys of a 100 k-point core wrapped, the edge's ends read back from them were other points, and the floor's own
    # edges (one face each, both ends on the floor) were taken for pinches
    occ_vert = np.asarray(verts)[np.repeat(start[faces], sz) + local].astype(np.int64)
    nxt = np.where(local + 1 < np.repeat(sz, sz), np.arange(len(occ_vert)) + 1, np.repeat(first, sz))
    a, b = occ_vert, occ_vert[nxt]
    big = int(max(a.max(), b.max())) + 1
    key = np.minimum(a, b) * big + np.maximum(a, b)
    order = np.argsort(key, kind="stable")
    ks = key[order]
    uniq, idx, cnt = np.unique(ks, return_index=True, return_counts=True)
    bad = np.zeros(len(faces), bool)
    odd = cnt != 2
    if open_ok is not None:
        u_a, u_b = uniq // big, uniq % big
        odd &= ~((cnt == 1) & open_ok[u_a] & open_ok[u_b])
    bad_rows = order[np.repeat(odd, cnt)]
    bad[occ_face[bad_rows]] = True
    # corners: the occurrences of one point joined across each two-face edge; one sheet = one group per point
    two = idx[cnt == 2]
    r1, r2 = order[two], order[two + 1]
    same = a[r1] == a[r2]
    pa = np.concatenate([r1, nxt[r1]])
    pb = np.concatenate([np.where(same, r2, nxt[r2]), np.where(same, nxt[r2], r2)])
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    n = len(occ_vert)
    g = coo_matrix((np.ones(len(pa)), (pa, pb)), shape=(n, n))
    _nc, comp = connected_components(g, directed=False)
    pairs = np.unique(np.stack([occ_vert, comp], axis=1), axis=0)
    pv, groups = np.unique(pairs[:, 0], return_counts=True)
    bow = pv[groups > 1]
    if len(bow):
        bad[np.unique(occ_face[np.isin(occ_vert, bow)])] = True
    return bad


def _components(n: int, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    g = coo_matrix((np.ones(len(a)), (a, b)), shape=(n, n))
    return connected_components(g, directed=False)[1]


def point_cells(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """(cells, start): the cells round each point of a read polyMesh, point p's in cells[start[p]:start[p + 1]]."""
    size, own, nei = m["size"], m["owner"], m["neighbour"]
    fid = np.repeat(np.arange(len(size)), size)
    v = np.asarray(m["verts"], np.int64)
    inner = fid < len(nei)
    pc = np.concatenate([own[fid], nei[fid[inner]]]).astype(np.int64)
    pv = np.concatenate([v, v[inner]])
    big = int(m["n_cells"]) + 1
    key = np.unique(pv * big + pc)
    return key % big, np.searchsorted(key // big, np.arange(len(m["points"]) + 1))


#: the rule pinched_faces' 64-bit edge keys are kept by
PINCH_KEY_RULE = "LAD-cfd-914"
#: LAD-cfd-23's pinch repair: at most this many rounds, and at most this share of the cubes the cut kept may be given up
#: by it - past either, the cut is refused (plain tetrahedra fill the air)
PINCH_ROUNDS = 30
PINCH_GIVE_UP_SHARE = 0.05
#: LAD-cfd-tmp33, THE CUT MENDS ITSELF WHERE IT IS: two of build_core's stops became local mends. A cube left touching
#: the body is cut there (it can only be the band's; before, the whole core was dropped for it), and a cut still pinched
#: after PINCH_ROUNDS goes on giving way round its pinched points for up to PINCH_EXTRA_ROUNDS more, while the cubes it
#: gives up stay under PINCH_GIVE_UP_SHARE of the core - only then is it the stop it was
RULE_LOCAL_CUT = "LAD-cfd-tmp33"
PINCH_EXTRA_ROUNDS = 30


#: LAD-cfd-tmp24: a body in pieces too far apart for one band (a row of domes: 2 bands) is given a band round each
#: group - the one band volume between every shell of the join and the wall - up to this many; past it, or on the ground
#: (the band's floor piece is one loop), the cubes are left out and said. Before, any second band dropped the cube core
#: (the external batch's row of domes: 2.35% cubes delivered, then an all-tetrahedra mesh)
BANDS_MAX = 64
RULE_BANDS_PER_GROUP = "LAD-cfd-tmp24"
#: LAD-cfd-tmp62, PIECES ON THE GROUND GET A BAND EACH TOO: a body in pieces standing on the floor was a stop for the
#: cubes ("N separate bands", the whole run in tetrahedra); the band's floor piece is laid between every join rim and
#: every contact loop by the even-odd rule (hexcore_band.nest_loops), so each piece's band closes on its own floor
FLOOR_BANDS = True
RULE_FLOOR_BANDS = "LAD-cfd-tmp62"


def cut_and_repair(m: dict, removed: np.ndarray, body_cells: np.ndarray, *, rounds: int = PINCH_ROUNDS,
                   open_ok: np.ndarray | None = None, min_island: int | None = None) -> tuple[np.ndarray, dict]:
    """LAD-cfd-23's cut made sound: removed cubes in a group that touches no body face are put back (a hole in the
    air the band could not reach); then, round by round, the cut gives way LOCALLY where its surface is pinched (an
    edge or a corner shared by faces that do not form one sheet): every kept cube touching a point of a pinched face
    is taken out. Taking out only the cube that owns a pinched face moved the pinch one cube along a stepped edge,
    round after round (board prop12: 482 .. 91 pinched faces after 30 rounds, 5,701 cubes eaten before it ended at
    round 81); the whole corner round the pinch goes at once (2 rounds, 715 cubes). Last, kept cubes cut off from the
    main body of cubes go with the band - INT-tmp22, `min_island` given (inside a fluid, one group of cubes per wide
    chamber): every group of at least that many cubes is kept, the smaller go with the band. Returns (removed,
    record: pinch_rounds, pinch_given_up, island_cells, islands_kept, ...)."""
    own, nei, nc = m["owner"], m["neighbour"], int(m["n_cells"])
    removed = removed.copy()
    rec: dict = {"cut_cells": int(removed.sum())}
    # LAD-cfd-tmp33: a cube on the body is the band's, whatever its distance said
    left = np.asarray(body_cells, np.int64)[~removed[body_cells]] if len(body_cells) else np.zeros(0, np.int64)
    if len(left):
        removed[left] = True
        rec["body_cubes_cut"] = int(len(left))
        rec["local_cut_rule"] = RULE_LOCAL_CUT
    both = removed[own[:len(nei)]] & removed[nei]
    lab = _components(nc, own[:len(nei)][both], nei[both])
    touching = np.unique(lab[body_cells[removed[body_cells]]]) if len(body_cells) else np.zeros(0, np.int64)
    stray = removed & ~np.isin(lab, touching)
    removed[stray] = False
    rec["shells"] = int(len(touching))
    rec["restored_cells"] = int(stray.sum())
    kept_by_cut = int((~removed).sum())
    fix = []
    cells_of: tuple[np.ndarray, np.ndarray] | None = None
    for r in range(rounds + PINCH_EXTRA_ROUNDS):
        f, _kept = interface(own, nei, removed)
        bad = pinched_faces(m["verts"], m["start"], m["size"], f, open_ok)
        fix.append(int(bad.sum()))
        if not bad.any():
            break
        if r >= rounds:
            # LAD-cfd-tmp33: past the planned rounds the cut goes on giving way only while it stays local
            if (kept_by_cut - (~removed).sum()) / max(kept_by_cut, 1) > PINCH_GIVE_UP_SHARE:
                break
            rec["pinch_extra_rounds"] = r - rounds + 1
            rec["local_cut_rule"] = RULE_LOCAL_CUT
        if cells_of is None:
            cells_of = point_cells(m)
        fb = f[bad]
        sz = m["size"][fb]
        pts = np.unique(m["verts"][np.repeat(m["start"][fb], sz) + np.arange(int(sz.sum()))
                                   - np.repeat(np.cumsum(sz) - sz, sz)])
        cells, start = cells_of
        n = start[pts + 1] - start[pts]
        around = cells[np.repeat(start[pts], n) + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)]
        removed[around] = True
    if LOCAL_FALLBACK[0] and fix and fix[-1] > 0:
        # LAD-cfd-tmp80: still pinched - the region round each pinch left goes to the band's tetrahedra, the rest of
        # the core kept (before, the whole core was dropped for a few spots)
        removed, fb = fall_back_round_pinches(m, removed, open_ok)
        fix.extend(fb.pop("pinch_rounds"))
        rec["fallback"] = fb
    rec["pinch_rounds"] = fix
    rec["pinch_given_up"] = int(kept_by_cut - (~removed).sum())
    rec["pinch_given_up_share"] = round(rec["pinch_given_up"] / max(kept_by_cut, 1), 5)
    keep = ~removed
    both = keep[own[:len(nei)]] & keep[nei]
    lab = _components(nc, own[:len(nei)][both], nei[both])
    if keep.any():
        counts = np.bincount(lab[keep], minlength=int(lab.max()) + 1)
        if min_island is None:
            big = np.zeros(len(counts), bool)
            big[counts.argmax()] = True
        else:
            big = counts >= int(min_island)
        island = keep & ~big[lab]
        removed[island] = True
        rec["island_cells"] = int(island.sum())
        rec["islands_kept"] = int(big.sum())
    rec["removed_cells"] = int(removed.sum())
    return removed, rec


#: LAD-cfd-tmp80, A CUT STILL PINCHED GIVES WAY LOCALLY, NEVER THE WHOLE CORE: after every round of the pinch repair, the
#: cubes round each pinch still left (within FALLBACK_REACH x the largest cube touching it, box distance from its pinched
#: points, growing step by step) are handed to the band, whose tetrahedra fill there; the repair's rounds then run again
#: round what that leaves. Only a cut still pinched after every step is the stop it was (no valid join can be closed on
#: it). The cubes given up are priced at TETS_PER_CUBE tetrahedra each (a Delaunay fill makes about 6 per point, one
#: point per cube's room) against the cells built without asking (plan.cell_ceiling: the part decides up to it, past it
#: the product asks) - in place of the old PINCH_GIVE_UP_SHARE stop. LOCAL_FALLBACK = [False] restores the old stops.
RULE_LOCAL_FALLBACK = "LAD-cfd-tmp80"
LOCAL_FALLBACK = [True]
FALLBACK_REACH = (1.0, 2.0, 4.0, 8.0)
TETS_PER_CUBE = 6.0
FALLBACK_PLACES = 20


def _face_points(m: dict, faces: np.ndarray) -> np.ndarray:
    sz = m["size"][faces]
    return np.unique(m["verts"][np.repeat(m["start"][faces], sz) + np.arange(int(sz.sum()))
                                - np.repeat(np.cumsum(sz) - sz, sz)])


def _cells_round(cells_of: tuple[np.ndarray, np.ndarray], pts: np.ndarray) -> np.ndarray:
    cells, start = cells_of
    n = start[pts + 1] - start[pts]
    return cells[np.repeat(start[pts], n) + np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)]


def pinch_places(xyz: np.ndarray, h: float, most: int = FALLBACK_PLACES) -> tuple[list[list[float]], int]:
    """The places of a set of pinch points (metres): points within boxes of 4 x `h` are one place; (up to `most` place
    centres in mm, the biggest first, then by position - the same input, the same list; the number of places)."""
    xyz = np.asarray(xyz, float).reshape(-1, 3)
    if not len(xyz):
        return [], 0
    key = np.floor(xyz / max(4.0 * float(h), 1e-12)).astype(np.int64)
    uq, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    inv = np.asarray(inv).ravel()
    cen = np.zeros((len(uq), 3))
    np.add.at(cen, inv, xyz)
    cen /= cnt[:, None]
    order = np.lexsort((cen[:, 2], cen[:, 1], cen[:, 0], -cnt))
    return [[round(float(v) * MM, 3) for v in cen[i]] for i in order[:most]], int(len(uq))


def fall_back_round_pinches(m: dict, removed: np.ndarray, open_ok: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """RULE_LOCAL_FALLBACK on a cut still pinched: (removed, record {rule, places_mm, places, steps, pinch_rounds (the
    last is what is left), cubes_given_up})."""
    from scipy.spatial import cKDTree
    own, nei = m["owner"], m["neighbour"]
    removed = removed.copy()
    centre, edge = cell_boxes(m)
    cells_of = point_cells(m)
    rec: dict = {"rule": RULE_LOCAL_FALLBACK, "steps": [], "pinch_rounds": []}
    kept0 = int((~removed).sum())

    def pinched() -> tuple[np.ndarray, np.ndarray]:
        f, _kept = interface(own, nei, removed)
        return f, pinched_faces(m["verts"], m["start"], m["size"], f, open_ok)
    for reach in FALLBACK_REACH:
        f, bad = pinched()
        if not bad.any():
            break
        pts = _face_points(m, f[bad])
        xyz = m["points"][pts]
        h = float(edge[_cells_round(cells_of, pts)].max())
        if "places_mm" not in rec:
            rec["places_mm"], rec["places"] = pinch_places(xyz, h)
        kept = np.where(~removed)[0]
        d, _i = cKDTree(xyz).query(centre[kept], k=1, p=np.inf, distance_upper_bound=reach * h * (1.0 + 1e-9))
        take = kept[np.isfinite(d)]
        removed[take] = True
        rec["steps"].append({"reach_m": round(reach * h, 9), "cubes": int(len(take))})
        for _r in range(PINCH_ROUNDS):
            f, bad = pinched()
            if not bad.any():
                break
            removed[_cells_round(cells_of, _face_points(m, f[bad]))] = True
    _f, bad = pinched()
    rec["pinch_rounds"].append(int(bad.sum()))
    rec["cubes_given_up"] = kept0 - int((~removed).sum())
    return removed, rec


def price_fallback(cut: dict, spec: dict) -> tuple[dict, str, str]:
    """RULE_LOCAL_FALLBACK's cells: the cubes the repair gave up as tetrahedra (TETS_PER_CUBE each) on top of the
    plan's cells, against plan.cell_ceiling. (record, why, words) - why/words "" when they fit."""
    from meshpipeline.engines.bodyfit import plan as P
    extra = int(TETS_PER_CUBE * int(cut.get("pinch_given_up") or 0))
    planned = int(float(spec.get("estimated_cells") or 0.0))
    ceiling = int(P.cell_ceiling(spec))
    rec = {"rule": RULE_LOCAL_FALLBACK, "extra_tets": extra, "planned": planned, "ceiling": ceiling}
    if planned + extra <= ceiling:
        return rec, "", ""
    return rec, (f"the pinch repair gave up {int(cut.get('pinch_given_up') or 0)} cubes; their tetrahedra would bring "
                 f"the mesh to about {planned + extra:,} cells, past {ceiling:,}"), (
        f"the cube edge round the body could not be made clean without about {planned + extra:,} cells, past the "
        f"{ceiling:,} built without asking, so plain tetrahedra fill the air")


def fallback_words(fb: dict) -> str:
    """The plain sentence for RULE_LOCAL_FALLBACK's places ("" when none)."""
    n = int(fb.get("places") or 0)
    if not n:
        return ""
    at = "; ".join(", ".join(f"{v:g}" for v in p) for p in (fb.get("places_mm") or [])[:3])
    return (f"At {n} spot{'' if n == 1 else 's'} the edge of the cubes round the body would not come out clean, so "
            f"tetrahedra fill the space there instead of cubes (near {at} mm"
            + (f" and {n - 3} more" if n > 3 else "") + "); the rest of the air keeps its cubes.")


#: INT-tmp23: a group of cubes the room rule takes out is named as a passage in the record when it has this many
ROOM_REPORT_MIN = 8


def room_filter(m: dict, centre: np.ndarray, edge: np.ndarray, dist: np.ndarray, removed: np.ndarray,
                stack_m: float, wall_m: float, n: int = HX.ROOM_CUBES) -> tuple[np.ndarray, dict]:
    """INT-tmp23 on the cut core: a kept cube stays only near a cube that stands in a passage with room - one whose
    centre is HX.room_seed_distance from the wall (the middle of a passage at least HX.room_needed wide) - within n/2 of
    its own edges of it, so a passage keeps cubes only where it holds n of them across (the cut alone kept one or two in
    a passage too narrow for them). The cubes taken out are grouped by face (one group per narrower passage) and each
    group's width read: twice its cubes' 90th-percentile distance from the wall, plus one finest cube. Returns
    (removed, record: room_rule, room_need_m, room_seeds, room_dropped_cubes, narrow_passages)."""
    from scipy.spatial import cKDTree
    own, nei, nc = m["owner"], m["neighbour"], int(m["n_cells"])
    removed = removed.copy()
    kept = ~removed
    seed = kept & (np.asarray(dist, float) >= HX.room_seed_distance(stack_m, wall_m, n))
    rec: dict = {"room_rule": HX.RULE_ROOM, "room_need_m": HX.room_needed(stack_m, wall_m, n),
                 "room_seeds": int(seed.sum())}
    stay = np.zeros(nc, bool)
    if seed.any():
        idx = np.where(kept)[0]
        d, _k = cKDTree(centre[seed]).query(centre[idx], k=1)
        stay[idx] = d <= 0.5 * int(n) * np.asarray(edge, float)[idx] * (1.0 + 1e-6)
    drop = kept & ~stay
    removed |= drop
    rec["room_dropped_cubes"] = int(drop.sum())
    narrow = []
    if drop.any():
        both = drop[own[:len(nei)]] & drop[nei]
        lab = _components(nc, own[:len(nei)][both], nei[both])
        for g in np.unique(lab[drop]):
            cells = np.where(drop & (lab == g))[0]
            if len(cells) < ROOM_REPORT_MIN:
                continue
            w = 2.0 * float(np.percentile(dist[cells], 90)) + float(np.min(edge[cells]))
            narrow.append({"width_m": round(w, 9), "cubes": int(len(cells))})
    rec["narrow_passages"] = sorted(narrow, key=lambda r: r["width_m"])
    return removed, rec


def passage_widths(ws: Path, spec: dict) -> np.ndarray | None:
    """INT-tmp23: the passage width (metres) at every wall point of the plan's size file - twice the passage radius it
    holds (internal_plan.write_sizes, the reading the resolution gate judges); None when the file has none."""
    from meshpipeline.engines.bodyfit import internal_plan as IP
    f = ws / str(spec.get("size_file") or IP.SIZE_FILE)
    try:
        r = IP.read_hold(f)
    except (OSError, ValueError, IndexError):
        return None
    r = np.asarray(r, float)
    return 2.0 * r if len(r) and float(r.max()) > 0 else None


def narrow_range(widths: np.ndarray | None, need_m: float) -> list[float]:
    """INT-tmp23: the narrowest (5th percentile) and the widest passage width under `need_m` (mm), [] when none is."""
    if widths is None:
        return []
    w = np.asarray(widths, float)
    w = w[(w > 0) & (w < float(need_m))]
    if not len(w):
        return []
    return [round(float(np.percentile(w, 5)) * MM, 3), round(float(w.max()) * MM, 3)]


def ear_clip(P3: np.ndarray) -> list[tuple[int, int, int]]:
    """A flat polygon (corners in order, some on a straight line) cut into triangles with no new point."""
    idx = list(range(len(P3)))
    n_ = np.zeros(3)
    for j in range(len(P3)):
        c = np.cross(P3[(j + 1) % len(P3)] - P3[j], P3[(j + 2) % len(P3)] - P3[j])
        n_ = n_ + c
    out = []
    while len(idx) > 3:
        best = None
        for j in range(len(idx)):
            a, b, c = idx[j - 1], idx[j], idx[(j + 1) % len(idx)]
            s = float(np.dot(np.cross(P3[b] - P3[a], P3[c] - P3[b]), n_))
            if s > 1e-12 * float(np.dot(n_, n_)) and (best is None or s > best[0]):
                best = (s, j)
        if best is None:
            break
        j = best[1]
        out.append((idx[j - 1], idx[j], idx[(j + 1) % len(idx)]))
        idx.pop(j)
    out.append((idx[0], idx[1], idx[2]))
    return out


def split_face(v: np.ndarray, pts: np.ndarray) -> list[np.ndarray]:
    """One face of the join as triangles in its own plane: a square into two, a longer outline by ear clipping
    (the corners keep their order, so each triangle faces the way the face did)."""
    v = np.asarray(v, np.int64)
    if len(v) == 3:
        return [v]
    if len(v) == 4:
        return [v[[0, 1, 2]], v[[0, 2, 3]]]
    P3 = pts[v]
    k = len(v)
    n_ = sum(np.cross(P3[(j + 1) % k] - P3[j], P3[(j + 2) % k] - P3[j]) for j in range(k))
    turn = [float(np.dot(np.cross(P3[j] - P3[j - 1], P3[(j + 1) % k] - P3[j]), n_)) for j in range(k)]
    tol = 1e-9 * float(np.dot(n_, n_))
    # a fan from a point on a straight run (a hanging point of a finer neighbour) leaves no flat triangle on a
    # convex outline; the corners after them; ear clipping when no fan is sound
    for i in sorted(range(k), key=lambda j: abs(turn[j])):
        fan = [(i, (i + j) % k, (i + j + 1) % k) for j in range(1, k - 1)]
        if all(float(np.dot(np.cross(P3[b] - P3[a], P3[c] - P3[a]), n_)) > tol for a, b, c in fan):
            return [v[list(t)] for t in fan]
    return [v[list(t)] for t in ear_clip(P3)]


# ----------------------------------------------------------------------------------------------- polyMesh files
def read_boundary(pm: Path) -> list[dict]:
    text = (Path(pm) / "boundary").read_text(errors="replace")
    body = text[text.index("}", text.index("FoamFile")) + 1:]
    out = []
    for mt in re.finditer(r"([A-Za-z_][\w\-\.]*)\s*\{([^}]*)\}", body):
        nf, sf = re.search(r"nFaces\s+(\d+)", mt.group(2)), re.search(r"startFace\s+(\d+)", mt.group(2))
        if nf and sf:
            t = re.search(r"\btype\s+(\w+)", mt.group(2))
            out.append({"name": mt.group(1), "type": t.group(1) if t else "patch", "nFaces": int(nf.group(1)),
                        "startFace": int(sf.group(1)), "body": mt.group(2)})
    return out


def write_boundary(pm: Path, patches: list[dict]) -> None:
    rows = [_HDR.format(cls="polyBoundaryMesh", extra='location "constant/polyMesh"; ', obj="boundary"),
            f"{len(patches)}\n("]
    for p in patches:
        body = re.sub(r"nFaces\s+\d+\s*;", f"nFaces {int(p['nFaces'])};", p["body"])
        body = re.sub(r"startFace\s+\d+\s*;", f"startFace {int(p['startFace'])};", body)
        rows.append(f"    {p['name']}\n    {{{body}}}")
    rows.append(")\n")
    (Path(pm) / "boundary").write_text("\n".join(rows))


def merge_coarse(pm: Path, n: int) -> bool:
    """VER-mark17: the faces the coarser marks' surfaces cut (patches COARSE_PREFIX0..n-1) back into the body's patch,
    which every later step reads as the wall - possible only where they follow it in the face list (snappyHexMesh
    adds them in that order). False, and nothing changed, otherwise."""
    if n <= 0:
        return True
    pt = read_boundary(pm)
    names = [p["name"] for p in pt]
    if HX.BODY_PATCH not in names:
        return False
    i = names.index(HX.BODY_PATCH)
    tail = pt[i + 1:i + 1 + n]
    if sorted(p["name"] for p in tail) != sorted(f"{COARSE_PREFIX}{j}" for j in range(n)):
        return False
    end = pt[i]["startFace"] + pt[i]["nFaces"]
    for p in tail:
        if p["startFace"] != end:
            return False
        end += p["nFaces"]
    pt[i]["nFaces"] = end - pt[i]["startFace"]
    write_boundary(pm, pt[:i + 1] + pt[i + 1 + n:])
    return True


def drop_empty(pm: Path, names: tuple[str, ...]) -> list[str]:
    """Remove the named patches that carry no face (the join after stitching, the cubes' unused body patch)."""
    patches = read_boundary(pm)
    gone = [p["name"] for p in patches if p["name"] in names and p["nFaces"] == 0]
    if gone:
        write_boundary(pm, [p for p in patches if p["name"] not in gone])
    return gone


def split_join(pm: Path, patch: str) -> dict:
    """Each face of the join patch cut into triangles in its plane (the cube keeps its shape and becomes a
    seven-face cell); faces, owner and boundary rewritten (ascii). Returns {join_faces, join_triangles}."""
    from meshpipeline.engines import cfd_cell_measures as CM
    m = CM.read(pm.parent.parent)
    if m is None:
        raise ValueError("the cubes could not be read")
    patches = read_boundary(pm)
    jp = next(p for p in patches if p["name"] == patch)
    verts, start, size, own, pts = m["verts"], m["start"], m["size"], m["owner"], m["points"]
    s0, s1 = jp["startFace"], jp["startFace"] + jp["nFaces"]
    faces: list[np.ndarray] = []
    owner: list[int] = []
    for f in range(len(own)):
        v = verts[start[f]:start[f] + size[f]]
        if s0 <= f < s1:
            parts = split_face(v, pts)
            faces += parts
            owner += [int(own[f])] * len(parts)
        else:
            faces.append(v)
            owner.append(int(own[f]))
    added = len(faces) - len(own)
    for p in patches:
        if p["name"] == patch:
            p["nFaces"] += added
        elif p["startFace"] > jp["startFace"]:
            p["startFace"] += added
    for x in ("faces", "owner") + _SNAPPY_EXTRA + _ZONES:
        for ext in ("", ".gz"):
            (pm / f"{x}{ext}").unlink(missing_ok=True)
    with (pm / "faces").open("w") as fh:
        fh.write(_HDR.format(cls="faceList", extra='location "constant/polyMesh"; ', obj="faces"))
        fh.write(f"{len(faces)}\n(\n")
        fh.write("\n".join(f"{len(v)}({' '.join(map(str, v.tolist()))})" for v in faces))
        fh.write("\n)\n")
    with (pm / "owner").open("w") as fh:
        note = f'note "nPoints:{len(pts)} nCells:{int(m["n_cells"])} nFaces:{len(faces)} nInternalFaces:{len(m["neighbour"])}"; '
        fh.write(_HDR.format(cls="labelList", extra=note + 'location "constant/polyMesh"; ', obj="owner"))
        fh.write(f"{len(owner)}\n(\n" + "\n".join(map(str, owner)) + "\n)\n")
    write_boundary(pm, patches)
    # the cubes on the join keep their shape as seven-face (or more) cells, which checkMesh counts as polyhedra
    return {"join_faces": int(s1 - s0), "join_triangles": int(s1 - s0 + added),
            "join_cubes": int(len(np.unique(own[s0:s1])))}


def join_surface(pm: Path, patch: str) -> tuple[np.ndarray, np.ndarray]:
    """(points, triangles over them) of the join patch, as written (metres)."""
    from meshpipeline.engines import cfd_cell_measures as CM
    m = CM.read(pm.parent.parent)
    if m is None:
        raise ValueError("the cubes could not be read")
    jp = next(p for p in read_boundary(pm) if p["name"] == patch)
    fs = np.arange(jp["startFace"], jp["startFace"] + jp["nFaces"])
    if not len(fs) or (m["size"][fs] != 3).any():
        raise ValueError("the join is not all triangles")
    tri = m["verts"][m["start"][fs][:, None] + np.arange(3)[None, :]]
    used, inv = np.unique(tri.ravel(), return_inverse=True)
    return m["points"][used], inv.reshape(-1, 3)


#: LAD-cfd-tmp67, THE CUBES ARE CUT HERE WHEN THE CUTTING TOOL STOPS: a subsetMesh that fails (any exit code, or a crash)
#: is not the end of the cubes - the same cut is written from the mesh already read (subset_cells), the cut faces on
#: the body's patch as subsetMesh puts them; the record says so
RULE_SUBSET = "LAD-cfd-tmp67"


def subset_cells(pm: Path, m: dict, keep: np.ndarray, patch: str, patches: list[dict] | None = None) -> dict:
    """LAD-cfd-tmp67: the mesh in `pm` (read as `m`, cfd_cell_measures.read) cut to the cells where `keep` (bool per
    cell) holds, written ascii: internal faces between kept cells stay (in their order, so upper-triangular order
    holds), a face between a kept and a cut cell goes to `patch` (an existing patch; turned so it points out of the
    kept cell), boundary faces of kept cells stay on their patches; points renumbered to the ones still used; the
    zone and refinement files dropped. `patches`: the boundary as it was when `m` was read (a tool that stopped
    half-way may have rewritten the file). Returns {cells, faces, cut_faces}."""
    keep = np.asarray(keep, bool)
    own, nei, start, size, verts, pts = (m["owner"], m["neighbour"], m["start"], m["size"], m["verts"], m["points"])
    n_int = len(nei)
    new_cell = np.cumsum(keep) - 1
    patches = [dict(p) for p in (patches if patches is not None else read_boundary(pm))]
    if not any(p["name"] == patch for p in patches):
        raise ValueError(f"no patch {patch} to put the cut on")
    ko, kn = keep[own[:n_int]], keep[nei]
    inner = np.where(ko & kn)[0]
    cut_o = np.where(ko & ~kn)[0]          # kept owner: the face already points out of it
    cut_n = np.where(~ko & kn)[0]          # kept neighbour: the face is turned
    order: list[tuple[int, bool]] = [(int(f), False) for f in inner]
    owner = new_cell[own[inner]].tolist()
    neighbour = new_cell[nei[inner]].tolist()
    new_patches = []
    for p in patches:
        s0 = len(order)
        fs = np.arange(p["startFace"], p["startFace"] + p["nFaces"])
        fs = fs[keep[own[fs]]]
        order += [(int(f), False) for f in fs]
        owner += new_cell[own[fs]].tolist()
        if p["name"] == patch:
            # the cut's faces after the patch's own (subsetMesh -patch adds them to it)
            cut = sorted([(int(new_cell[own[f]]), int(f), False) for f in cut_o]
                         + [(int(new_cell[nei[f]]), int(f), True) for f in cut_n])
            order += [(f, turn) for _c, f, turn in cut]
            owner += [c for c, _f, _t in cut]
        new_patches.append({**p, "startFace": s0, "nFaces": len(order) - s0})
    face_v = []
    for f, turn in order:
        v = verts[start[f]:start[f] + size[f]]
        face_v.append(v[::-1] if turn else v)
    used = np.unique(np.concatenate(face_v)) if face_v else np.zeros(0, np.int64)
    new_pt = np.full(len(pts), -1, np.int64)
    new_pt[used] = np.arange(len(used))
    for x in ("points", "faces", "owner", "neighbour") + _SNAPPY_EXTRA + _ZONES:
        for ext in ("", ".gz"):
            (pm / f"{x}{ext}").unlink(missing_ok=True)
    loc = 'location "constant/polyMesh"; '
    with (pm / "points").open("w") as fh:
        fh.write(_HDR.format(cls="vectorField", extra=loc, obj="points"))
        fh.write(f"{len(used)}\n(\n" + "\n".join(
            "(" + " ".join(f"{c:.{WRITE_PRECISION}g}" for c in p) + ")" for p in pts[used].tolist()) + "\n)\n")
    with (pm / "faces").open("w") as fh:
        fh.write(_HDR.format(cls="faceList", extra=loc, obj="faces"))
        fh.write(f"{len(face_v)}\n(\n")
        fh.write("\n".join(f"{len(v)}({' '.join(map(str, new_pt[v].tolist()))})" for v in face_v))
        fh.write("\n)\n")
    n_cells = int(keep.sum())
    note = f'note "nPoints:{len(used)} nCells:{n_cells} nFaces:{len(face_v)} nInternalFaces:{len(inner)}"; '
    for name, vals in (("owner", owner), ("neighbour", neighbour)):
        with (pm / name).open("w") as fh:
            fh.write(_HDR.format(cls="labelList", extra=note + loc, obj=name))
            fh.write(f"{len(vals)}\n(\n" + "\n".join(map(str, vals)) + "\n)\n")
    write_boundary(pm, new_patches)
    return {"cells": n_cells, "faces": len(face_v), "cut_faces": int(len(cut_o) + len(cut_n))}


def write_cell_set(pm: Path, name: str, ids: np.ndarray) -> None:
    (pm / "sets").mkdir(parents=True, exist_ok=True)
    with (pm / "sets" / name).open("w") as fh:
        fh.write(_HDR.format(cls="cellSet", extra='location "constant/polyMesh/sets"; ', obj=name))
        fh.write(f"{len(ids)}\n(\n" + "\n".join(map(str, np.asarray(ids).tolist())) + "\n)\n")


def set_precision(control_dict: Path, digits: int = WRITE_PRECISION) -> None:
    """The case's controlDict writes points to `digits` digits (the two sides of the join must be the same)."""
    text = control_dict.read_text()
    if re.search(r"^\s*writePrecision\s+\d+\s*;", text, re.M):
        text = re.sub(r"^(\s*writePrecision\s+)\d+(\s*;)", rf"\g<1>{digits}\2", text, flags=re.M)
    else:
        text = text.rstrip() + f"\nwritePrecision {digits};\n"
    control_dict.write_text(text)


# ----------------------------------------------------------------------------------------------- the core case
#: the block's six faces by (axis, low/high side), as blockMesh numbers the corners
_FACES = {(0, 0): "(0 4 7 3)", (0, 1): "(1 2 6 5)", (1, 0): "(0 1 5 4)", (1, 1): "(3 7 6 2)",
            (2, 0): "(0 3 2 1)", (2, 1): "(4 5 6 7)"}


def ground_face(spec: dict) -> tuple[int, int] | None:
    """(axis, 0 = min side | 1 = max side) of the box face the body stands on (LAD-cfd-20), or None."""
    g = spec.get("ground") or {}
    if not g:
        return None
    return int(g["axis"]), (0 if g["side"] == "min" else 1)


def block_mesh_dict(spec: dict, core: dict) -> str:
    lo, hi = spec["domain_min"], spec["domain_max"]
    V = [(lo[0], lo[1], lo[2]), (hi[0], lo[1], lo[2]), (hi[0], hi[1], lo[2]), (lo[0], hi[1], lo[2]),
         (lo[0], lo[1], hi[2]), (hi[0], lo[1], hi[2]), (hi[0], hi[1], hi[2]), (lo[0], hi[1], hi[2])]
    F = _FACES
    if core.get("inside"):
        # INT-tmp22: a box round the fluid; every face one patch, which the castellation must leave empty
        bnd = f"{HX.BOX_PATCH} {{ type patch; faces ({' '.join(F[k] for k in sorted(F))}); }}"
    else:
        ax, sign = int(spec["flow_axis"]), int(spec.get("flow_sign") or 1)
        up, down = ((ax, 0), (ax, 1)) if sign > 0 else ((ax, 1), (ax, 0))
        floor = ground_face(spec)
        sides = " ".join(F[(d, s)] for d in range(3) for s in range(2) if d != ax and (d, s) != floor)
        if spec.get("inlet_name") and spec.get("outlet_name"):
            bnd = (f"{spec['inlet_name']} {{ type patch; faces ({F[up]}); }} "
                   f"{spec['outlet_name']} {{ type patch; faces ({F[down]}); }} "
                   f"{spec['far_name']} {{ type patch; faces ({sides}); }}")
        else:
            bnd = f"{spec['far_name']} {{ type patch; faces ({F[up]} {F[down]} {sides}); }}"
        if floor is not None:
            # LAD-cfd-20: the body stands on the box's floor, a wall of its own
            bnd += f" {spec['ground']['name']} {{ type wall; faces ({F[floor]}); }}"

    n = core["block_counts"]
    return (_HDR.format(cls="dictionary", extra="", obj="blockMeshDict") + "scale 1;\nvertices ("
            + " ".join("({:.12g} {:.12g} {:.12g})".format(*v) for v in V) + ");\n"
            + f"blocks ( hex (0 1 2 3 4 5 6 7) ({n[0]} {n[1]} {n[2]}) simpleGrading (1 1 1) );\nedges ();\n"
            + f"boundary ( {bnd} );\n")


#: VER-mark17: each coarser mark's own wall triangles, a surface cut and graded its step lower than the body's
COARSE_PREFIX = "hexcore_coarse_"
RULE_COARSE_CUBES = "VER-mark17"
#: a coarser ask under this factor of the wall cell moves no cube (a cube size is a power of two of it)
COARSE_CUBE_MIN = 1.5


def coarse_marks(spec: dict, tris_m: np.ndarray) -> list[dict]:
    """VER-mark17: the marks of this run asking coarser (or a size over the wall cell) on the wall: per mark {id,
    tri (bool per wall triangle: those in its spot's ball, or on its picked faces), drop (cube levels taken off there:
    round(log2(factor)), at least 1)}. [] with none."""
    from scipy.spatial import cKDTree
    t = np.asarray(tris_m, float).reshape(-1, 3, 3)
    if not len(t):
        return []
    wall = float(spec.get("wall_m") or 0.0)
    cen = t.mean(axis=1)
    out: list[dict] = []
    for m in spec.get("marks") or ():
        what = str(m.get("what") or "")
        f = (float(m.get("factor") or 2.0) if what == "coarser" else
             float(m["mm"]) * 1e-3 / wall if what == "size" and m.get("mm") and wall > 0 else None)
        if f is None or f < COARSE_CUBE_MIN:
            continue
        spot = m.get("spot_m")
        if spot:
            on = np.linalg.norm(cen - np.asarray(spot[:3], float), axis=1) <= float(spot[3])
        else:
            pts = np.asarray(m.get("pts_m") or [], float).reshape(-1, 3)
            if not len(pts):
                continue
            d, _i = cKDTree(pts).query(cen, k=1)
            on = d <= max(0.5 * wall, 1e-9)
        if on.any():
            out.append({"id": str(m.get("id")), "tri": on, "drop": max(1, int(round(math.log2(f))))})
    return out


def region_dict(r: dict) -> str:
    """One refinement region as snappyHexMesh geometry (metres): a box, a sphere, a cylinder or a cone (OpenFOAM's
    searchableCone, solid: no inner radius); '' for anything else."""
    def v(xs) -> str:
        return "(" + " ".join(f"{float(x):.9g}" for x in xs) + ")"
    if r.get("box"):
        b = [float(x) for x in r["box"]]
        return (f"type searchableBox; min {v([min(b[0], b[3]), min(b[1], b[4]), min(b[2], b[5])])}; "
                f"max {v([max(b[0], b[3]), max(b[1], b[4]), max(b[2], b[5])])};")
    if r.get("sphere"):
        s = [float(x) for x in r["sphere"]]
        return f"type searchableSphere; centre {v(s[:3])}; radius {s[3]:.9g};"
    if r.get("cylinder"):
        c = [float(x) for x in r["cylinder"]]
        return f"type searchableCylinder; point1 {v(c[:3])}; point2 {v(c[3:6])}; radius {c[6]:.9g};"
    if r.get("cone"):
        c = [float(x) for x in r["cone"]]
        return (f"type searchableCone; point1 {v(c[:3])}; radius1 {c[6]:.9g}; innerRadius1 0; "
                f"point2 {v(c[3:6])}; radius2 {c[7]:.9g}; innerRadius2 0;")
    return ""


def castellate_dict(spec: dict, core: dict) -> str:
    """snappyHexMesh, castellation only: the body's cells at the finest cube, the cube sizes by distance
    (LAD-cfd-23), the wake box at its level."""
    lo, hi = spec["domain_min"], spec["domain_max"]
    n = core["block_counts"]
    cell = [(float(hi[d]) - float(lo[d])) / n[d] for d in range(3)]
    inside = [float(lo[d]) + f * cell[d] for d, f in zip(range(3), (0.37, 0.41, 0.43), strict=True)]
    if core.get("inside"):
        # INT-tmp22: the cubes are kept inside the fluid - the point the staging found in it, off every cube face
        inside = HX.inside_point(core["point"], lo, float(core["cube_max_m"]) / 2 ** int(core["levels"]))
    k = int(core["levels"])
    dist = " ".join(f"({r:.9g} {lv})" for r, lv in core["distance_levels"])
    geo = f'{HX.BODY_PATCH} {{ type triSurfaceMesh; file "{HX.BODY_PATCH}.stl"; }}'
    regions = f"{HX.BODY_PATCH} {{ mode distance; levels ({dist}); }}"
    surfaces = f"{HX.BODY_PATCH} {{ level ({k} {k}); }}"
    for i, c in enumerate(core.get("coarse_marks") or ()):
        # VER-mark17: the body's surface is the rest of the wall; each coarser mark's own triangles are a surface of
        # their own, cut and graded a step lower - the cubes off the mark as before, those at it coarser (its faces
        # go back to the body's patch after the castellation, merge_coarse)
        name, lo_k = f"{COARSE_PREFIX}{i}", max(k - int(c["drop"]), 0)
        low = " ".join(f"({r:.9g} {max(int(lv) - int(c['drop']), 0)})" for r, lv in core["distance_levels"])
        geo += f' {name} {{ type triSurfaceMesh; file "{name}.stl"; }}'
        regions += f" {name} {{ mode distance; levels ({low}); }}"
        surfaces += f" {name} {{ level ({lo_k} {lo_k}); }}"
    for cls, lv in sorted((core.get("fine_classes") or {}).items()):
        # LAD-cfd-tmp1: the cubes finer than the wall cell round the wall's finer triangles (one surface per size class)
        name = f"{FINE_PREFIX}{int(cls)}"
        geo += f' {name} {{ type triSurfaceMesh; file "{name}.stl"; }}'
        regions += f" {name} {{ mode distance; levels ({' '.join(f'({r:.9g} {v})' for r, v in lv)}); }}"
    if int(core.get("wake_level") or 0) > 0 and spec.get("wake_min") and spec.get("wake_max"):
        wl, wh = spec["wake_min"], spec["wake_max"]
        geo += (" hexcore_wake { type searchableBox; min (" + " ".join(f"{v:.9g}" for v in wl) + "); max ("
                + " ".join(f"{v:.9g}" for v in wh) + "); }")
        regions += f" hexcore_wake {{ mode inside; levels ((1e15 {int(core['wake_level'])})); }}"
    for i, (r, lv) in enumerate(zip(spec.get("regions") or [], core.get("region_levels") or [], strict=False)):
        # the engineer's refinement regions: the cubes inside each at the level whose cube fits its size
        if int(lv) <= 0:
            continue
        name, shape = f"engineer_region_{i}", region_dict(r)
        if shape:
            geo += f" {name} {{ {shape} }}"
            regions += f" {name} {{ mode inside; levels ((1e15 {int(lv)})); }}"
    return _HDR.format(cls="dictionary", extra="", obj="snappyHexMeshDict") + f"""castellatedMesh true; snap false; addLayers false;
geometry {{ {geo} }}
castellatedMeshControls {{ maxLocalCells 200000000; maxGlobalCells 400000000; minRefinementCells 0; maxLoadUnbalance 0.1;
 nCellsBetweenLevels {int(core['between'])}; features (); refinementSurfaces {{ {surfaces} }}
 resolveFeatureAngle 30; refinementRegions {{ {regions} }}
 locationInMesh ({inside[0]:.9g} {inside[1]:.9g} {inside[2]:.9g}); allowFreeStandingZoneFaces true; }}
snapControls {{ nSmoothPatch 3; tolerance 2.0; nSolveIter 30; nRelaxIter 5; }}
addLayersControls {{ relativeSizes true; layers {{}} expansionRatio 1.2; finalLayerThickness 0.3; minThickness 0.1; nGrow 0;
 featureAngle 60; nRelaxIter 3; nSmoothSurfaceNormals 1; nSmoothNormals 3; nSmoothThickness 10; maxFaceThicknessRatio 0.5;
 maxThicknessToMedialRatio 0.3; minMedialAxisAngle 90; nBufferCellsNoExtrude 0; nLayerIter 50; }}
meshQualityControls {{ maxNonOrtho 65; maxBoundarySkewness 20; maxInternalSkewness 4; maxConcave 80; minVol 1e-30;
 minTetQuality 1e-15; minArea -1; minTwist 0.02; minDeterminant 0.001; minFaceWeight 0.05; minVolRatio 0.01;
 minTriangleTwist -1; nSmoothScale 4; errorReduction 0.75; }}
mergeTolerance 1e-6;
"""


def _write_stl(path: Path, tris: np.ndarray, name: str) -> None:
    rows = [f"solid {name}"]
    for a, b, c in tris:
        nrm = np.cross(b - a, c - a)
        ln = float(np.linalg.norm(nrm)) or 1.0
        rows.append(" facet normal {:.6e} {:.6e} {:.6e}\n  outer loop".format(*(nrm / ln)))
        rows += ["   vertex {:.12e} {:.12e} {:.12e}".format(*q) for q in (a, b, c)]
        rows.append("  endloop\n endfacet")
    rows.append(f"endsolid {name}")
    path.write_text("\n".join(rows) + "\n")


#: the surfaces of the wall's finer size classes in the core case (LAD-cfd-tmp1)
FINE_PREFIX = "hexcore_fine_"


def fine_classes(tris_m: np.ndarray, spec: dict, core: dict) -> tuple[np.ndarray, dict[int, list[tuple[float, int]]]]:
    """LAD-cfd-tmp1: (every wall triangle's size class, {class k >= 1: its distance levels}) - the classes of the
    triangles the wall really has, by their mean edge against the wall cell."""
    t = np.asarray(tris_m, float).reshape(-1, 3, 3)
    size = np.linalg.norm(t - np.roll(t, 1, axis=1), axis=2).mean(axis=1) if len(t) else np.zeros(0)
    w = float(core["cube_min_m"])
    # never under the plan's smallest cell, as the wall itself never is
    most = HX.FINER_LEVELS_MAX
    hmin = float(spec.get("min_m") or 0.0)
    while most > 0 and hmin > 0 and w / 2 ** most < hmin * (1 - 1e-9):
        most -= 1
    cls = HX.size_class(size, w, most) if len(size) else np.zeros(0, int)
    from meshpipeline.engines.bodyfit import plan as P
    g = float(spec.get("growth_rate") or P.GROWTH_RATE)
    out = {int(k): HX.class_levels(w, g, int(core["levels"]), int(k), float(core["stack_m"]))
           for k in np.unique(cls) if int(k) >= 1}
    return cls, {k: v for k, v in out.items() if v}


def join_size_field(centre: np.ndarray, tris_m: np.ndarray, cls: np.ndarray, wall_m: float, growth_rate: float,
                    stack_m=0.0) -> np.ndarray:
    """LAD-cfd-tmp1: the band's own cell size at each point - grown from the layer top's own triangles at the plan's
    rate (a class-k triangle's size wall / 2^k plus rate x the height over the stack), the smallest over the classes,
    never over the wall cell. Continuous, so the cut it sets has no cliffs where the wall's sizes change. `stack_m`:
    one height, or one per point (LAD-cfd-tmp37's local stack)."""
    w = float(wall_m)
    s = np.full(len(centre), w)
    t = np.asarray(tris_m, float).reshape(-1, 3, 3)
    st = np.asarray(stack_m, float)
    for k in np.unique(cls):
        if int(k) < 1 or not len(centre):
            continue
        d = WallDistance(t[cls == k])(centre)
        s = np.minimum(s, w / 2 ** int(k) + float(growth_rate) * np.maximum(d - st, 0.0))
    return s


def band_top_size(points_m: np.ndarray, tris_m: np.ndarray, spec: dict) -> np.ndarray:
    """LAD-cfd-tmp44: per point (metres) the size the band's first cells take on the layer top under it - the median
    mean edge of the HX.BAND_TOP_NEAREST wall triangles nearest it (the top's triangles stand on them), never over
    the plan's top size (HX.top_size: finer under a thin planned last layer)."""
    from scipy.spatial import cKDTree
    p = np.asarray(points_m, float).reshape(-1, 3)
    t = np.asarray(tris_m, float).reshape(-1, 3, 3)
    cap = HX.top_size(float(spec["wall_m"]), HX.last_layer(spec))
    if not len(p) or not len(t):
        return np.full(len(p), cap)
    size = np.linalg.norm(t - np.roll(t, 1, axis=1), axis=2).mean(axis=1)
    k = int(max(1, min(HX.BAND_TOP_NEAREST, len(t))))
    _d, idx = cKDTree(t.mean(axis=1)).query(p, k=k)
    idx = np.asarray(idx).reshape(len(p), k)
    return np.minimum(np.median(size[idx], axis=1), cap)


def _planned_tops(wd: WallDistance, spec: dict, rec: dict, ws: Path | None = None) -> np.ndarray | None:
    """LAD-cfd-tmp37: per node of the wall `wd` holds, the tallest column the layer builder can give it (metres), or None
    when the builder has no local cap there (bodyfit_mesh.planned_tops). Never raises: a wall it cannot read keeps the
    planned stack's cut, said in the record."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    try:
        tops = BM.planned_tops(wd.X * MM, wd.T, spec, ws=ws)
    except (ValueError, IndexError, MemoryError) as exc:
        rec["cut_local_skipped"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return None
    return None if tops is None else np.asarray(tops, float) / MM


def _write_case(core_dir: Path, spec: dict, core: dict, tris_m: np.ndarray) -> None:
    (core_dir / "system").mkdir(parents=True, exist_ok=True)
    (core_dir / "constant" / "triSurface").mkdir(parents=True, exist_ok=True)
    (core_dir / "system" / "controlDict").write_text(
        _HDR.format(cls="dictionary", extra="", obj="controlDict")
        + "application snappyHexMesh; startFrom startTime; startTime 0; stopAt endTime; endTime 1; deltaT 1;\n"
          f"writeControl timeStep; writeInterval 1; writeFormat ascii; writePrecision {WRITE_PRECISION};\n"
          "writeCompression off; timeFormat general; timePrecision 6; runTimeModifiable false;\n")
    (core_dir / "system" / "fvSchemes").write_text(
        _HDR.format(cls="dictionary", extra="", obj="fvSchemes")
        + "ddtSchemes { default steadyState; } gradSchemes { default Gauss linear; } divSchemes { default none; }\n"
          "laplacianSchemes { default Gauss linear corrected; } interpolationSchemes { default linear; }\n"
          "snGradSchemes { default corrected; }\n")
    (core_dir / "system" / "fvSolution").write_text(_HDR.format(cls="dictionary", extra="", obj="fvSolution"))
    (core_dir / "system" / "blockMeshDict").write_text(block_mesh_dict(spec, core))
    (core_dir / "system" / "snappyHexMeshDict").write_text(castellate_dict(spec, core))
    cls = core.get("_tri_class")
    marked = np.zeros(len(tris_m), bool)
    for i, c in enumerate(core.get("coarse_marks") or ()):
        # VER-mark17: each coarser mark's triangles a surface of its own; the body's is the rest of the wall
        _write_stl(core_dir / "constant" / "triSurface" / f"{COARSE_PREFIX}{i}.stl", tris_m[c["tri"]],
                   f"{COARSE_PREFIX}{i}")
        marked |= c["tri"]
    _write_stl(core_dir / "constant" / "triSurface" / f"{HX.BODY_PATCH}.stl", tris_m[~marked], HX.BODY_PATCH)
    for k in sorted(core.get("fine_classes") or {}):
        # LAD-cfd-tmp1: each size class's own triangles (none a coarser mark holds)
        _write_stl(core_dir / "constant" / "triSurface" / f"{FINE_PREFIX}{int(k)}.stl",
                   tris_m[(cls == int(k)) & ~marked], f"{FINE_PREFIX}{int(k)}")


#: LAD-cfd-tmp28, THE CUBES ON A FIXED NUMBER OF RANKS: the castellation split over the job's cores gave a cube core that
#: changes with the core count (wrapped blade, the same wall: 499,622 cubes on 4 cores, 499,685 on 8; each count the
#: same run after run). On CASTELLATE_RANKS ranks, whatever the machine (mpirun oversubscribes a smaller job), the cubes
#: are the same everywhere; None: the job's ranks, as from 1 Dec
CASTELLATE_RANKS: int | None = 4
RULE_FIXED_RANKS = "LAD-cfd-tmp28"
#: INT-tmp48: the castellation's snappyHexMesh is no layer growth - no healthy log of it was measured, so it gets the
#: longest measured window (progress_watch "mesher") and its own plain words
CASTELLATE_KIND = ("mesher", "cube fill")


def _castellate(cdir: Path, rec: dict, *, foam: Foam, bashrc: str, ranks: int, deadline: float | None = None) -> str:
    """blockMesh, then snappyHexMesh's castellation on `ranks` MPI ranks (foam_exec.snappy_on_ranks; the founder, 1 Dec:
    use the job's cores). A parallel run that stops is run again serial from a fresh block, and the record says so.
    Returns why it stopped ('' when the cubes are there). INT-tmp48: each tool runs while its log moves."""
    from meshpipeline.engines.bodyfit.foam_exec import snappy_on_ranks
    t = time.monotonic()
    if CASTELLATE_RANKS:
        rec.update(castellate_ranks_job=int(ranks), castellate_ranks_rule=RULE_FIXED_RANKS)
        ranks = int(CASTELLATE_RANKS)
    for attempt in ((int(ranks),) if int(ranks) < 2 else (int(ranks), 1)):
        rc = foam(cdir, "blockMesh", "log.blockMesh", bashrc=bashrc)
        if rc != 0:
            return f"blockMesh rc {rc}"
        rc = snappy_on_ranks(cdir, foam, bashrc=bashrc, ranks=attempt, kind=CASTELLATE_KIND[0],
                             plain=CASTELLATE_KIND[1])
        rec.update(castellate_ranks=attempt, castellate_s=round(time.monotonic() - t, 1))
        if rc == 0:
            return ""
        if attempt > 1:
            rec["castellate_parallel_failed"] = f"snappyHexMesh on {attempt} ranks rc {rc}"
            logger.warning("bodyfit: the cubes' castellation on %d ranks stopped (rc %s); serial", attempt, rc)
    return f"snappyHexMesh rc {rc}"


def inside_spec(spec: dict, tris_m: np.ndarray) -> dict:
    """INT-tmp22: the internal plan as the core reads it - the box round the fluid's closed wall (`tris_m`, wall and caps,
    metres) with one coarsest cube of margin (HX.inside_box; not the external flow axis or far field), the coarsest cube
    the largest power-of-two step of the wall cell under the plan's largest cell, and the plan's growth law's rate."""
    from meshpipeline.engines.bodyfit import internal_plan as IP
    out = dict(spec)
    wall = float(spec["wall_m"])
    far = float(spec.get("max_m") or spec.get("far_m") or wall)
    out["far_m"] = far
    cube_max = wall * 2 ** HX.levels(wall, far)
    t = np.asarray(tris_m, float).reshape(-1, 3)
    out["domain_min"], out["domain_max"], _n = HX.inside_box(t.min(axis=0).tolist(), t.max(axis=0).tolist(), cube_max)
    out["growth_rate"] = max(float(spec.get("size_growth") or IP.SIZE_GROWTH) - 1.0, 0.0)
    for k in ("wake_min", "wake_max", "ground"):
        out.pop(k, None)
    return out


_UNCLEAN = "the cubes' edge round the body could not be made clean here, so plain tetrahedra fill the air"


def cut_core(m: dict, centre: np.ndarray, edge: np.ndarray, dist: np.ndarray, spec: dict, core: dict,
             patches: list[dict], tris_m: np.ndarray, *, internal: bool = False,
             widths: np.ndarray | None = None, wall_x: np.ndarray | None = None,
             tops: np.ndarray | None = None) -> tuple[np.ndarray, dict, str, str]:
    """LAD-cfd-23's cut on the castellated octree (`m`, its cells' centres, edges and wall distances, its patches):
    which cubes go (removed), the record, and why the core is refused ("" when it is not) with its words.
    INT-tmp22 + 23, `internal`: the cut keeps cubes only where the passage has room (room_filter), keeps every group
    of at least HX.MIN_ISLAND_CUBES, and the box's patch must be empty (a face on it: the castellation leaked out of the
    fluid); `widths` (passage_widths) gives the narrower passages' words. LAD-cfd-tmp37, `tops` (per node of the wall
    whose points are `wall_x`, metres; _planned_tops): the cubes near the wall cut on the local stack, not the planned
    one; LAD-cfd-tmp44 (HX.BAND_COUNTED_ON, external flow): the band counted from the layer top."""
    wall = float(spec["wall_m"])
    stack = float(core["stack_m"])
    rec: dict = {}
    removed = HX.cut_cells(dist, edge, stack, wall)
    near = np.where(removed)[0]
    stack_near = np.full(len(near), stack)
    if tops is not None and wall_x is not None and len(near):
        # LAD-cfd-tmp37: each cube the planned stack's cut takes out is cut again on the stack the builder can give the
        # wall nearest it - only cubes the planned cut takes out can come back (the local stack is never over the plan)
        stack_near = np.minimum(HX.local_stack(centre[near], wall_x, tops), stack)
        removed[near] = HX.cut_cells(dist[near], edge[near], stack_near, wall)
        rec["cut_rule"] = HX.RULE_LOCAL_CUT
        rec["cut_stack_near_p50_m"] = float(np.median(stack_near))
        rec["cut_stack_near_max_m"] = float(stack_near.max())
    if core["fine_classes"]:
        # LAD-cfd-tmp1: the cut on the band's own size - only cubes the wall cell's cut takes out can come back (the
        # size is never over the wall cell)
        from meshpipeline.engines.bodyfit import plan as P
        size = join_size_field(centre[near], tris_m, core["_tri_class"], wall,
                               float(spec.get("growth_rate") or P.GROWTH_RATE), stack_near)
        removed[near] = HX.cut_cells(dist[near], edge[near], stack_near, wall, size)
    if HX.BAND_COUNTED_ON and not internal:
        # LAD-cfd-tmp44: the band counted from the layer top - every cube the farthest such cut could reach is weighed
        # on the local stack top, the top's own size and its own edge
        cand = np.where(dist < HX.counted_reach_max(stack, edge))[0]
        top = np.full(len(cand), stack)
        if tops is not None and wall_x is not None and len(cand):
            top = np.minimum(HX.local_stack(centre[cand], wall_x, tops), stack)
        h0 = band_top_size(centre[cand], tris_m, spec)
        removed = np.zeros(len(dist), bool)
        removed[cand] = HX.cut_counted(dist[cand], edge[cand], top, np.minimum(h0, edge[cand]))
        rec["band_rule"] = HX.RULE_BAND_COUNTED
        if len(cand):
            rec["band_top_size_p50_m"] = float(np.median(h0))
            rec["band_cut_top_p50_m"] = float(np.median(top))
    own = m["owner"]

    def owners(names) -> np.ndarray:
        out = [own[p["startFace"]:p["startFace"] + p["nFaces"]] for p in patches if p["name"] in names]
        return np.unique(np.concatenate(out)) if out else np.zeros(0, np.int64)
    body_cells = owners({HX.BODY_PATCH})
    if internal:
        leaked = owners({p["name"] for p in patches if p["name"] != HX.BODY_PATCH and p["nFaces"] > 0})
        if len(leaked):
            # INT-tmp22: the castellation reached the box round the fluid - the closed wall let it out
            return removed, rec, f"the cubes leaked out of the fluid ({len(leaked)} cubes on the box)", (
                "the cube fill could not be kept inside the passages here, so tetrahedra fill them")
        removed, room = room_filter(m, centre, edge, dist, removed, stack, wall)
        rec.update(room)
    floor = ground_face(spec)
    open_ok = None
    if floor is not None:
        # the cut may reach the floor, where the band's own floor closes it
        plane = float((spec["domain_min"], spec["domain_max"])[floor[1]][floor[0]])
        tol = 1e-6 * float(max(b - a for a, b in zip(spec["domain_min"], spec["domain_max"], strict=True)))
        open_ok = np.abs(m["points"][:, floor[0]] - plane) <= tol
    removed, cut = cut_and_repair(m, removed, body_cells, open_ok=open_ok,
                                  min_island=HX.MIN_ISLAND_CUBES if internal else None)
    rec.update(cut)
    if internal:
        need = HX.room_needed(stack, wall)
        rng = narrow_range(widths, need)
        if not rng:
            rng = [round(float(r["width_m"]) * MM, 3) for r in rec.get("narrow_passages") or []]
        if not (~removed).any():
            # INT-tmp23: no passage holds cubes - said with the widest passage
            widest = (float(np.max(widths)) if widths is not None and len(widths)
                      else 2.0 * float(np.max(dist)) + float(np.min(edge)) if len(dist) else 0.0)
            return removed, rec, WHY_NO_ROOM, HX.narrow_words([widest * MM], need * MM, none_wide=True)
        rec["room_words"] = HX.narrow_words(rng, need * MM)
    if cut["pinch_rounds"] and cut["pinch_rounds"][-1] > 0:
        # the repair ran out of rounds with the cut surface still pinched: a band closed on it has faces of the join
        # meeting edge to edge in one cube plane, and gmsh fills them with flat tetrahedra (wrap lab, wall v3_12_c:
        # 30 rounds, 1,000 -> 100 pinched faces, 15 negative-volume and 51 flat tetrahedra on cube planes)
        return removed, rec, (f"the cut stayed pinched after {len(cut['pinch_rounds'])} rounds "
                              f"({cut['pinch_rounds'][-1]} faces)"), _UNCLEAN
    if cut["pinch_given_up_share"] > PINCH_GIVE_UP_SHARE and not LOCAL_FALLBACK[0]:
        # the repair gives way locally; a cut that had to give up more of the core than this is not a local mend
        return removed, rec, (f"the pinch repair gave up {cut['pinch_given_up']} cubes "
                              f"({100 * cut['pinch_given_up_share']:.1f}% of the core, at most "
                              f"{100 * PINCH_GIVE_UP_SHARE:g}%)"), _UNCLEAN
    if LOCAL_FALLBACK[0] and (cut.get("fallback") or cut["pinch_given_up_share"] > PINCH_GIVE_UP_SHARE):
        # LAD-cfd-tmp80: the cubes given up are tetrahedra in the band - held to the cells built without asking
        rec["fallback_cells"], why, words = price_fallback(cut, spec)
        if why:
            return removed, rec, why, words
        if cut.get("fallback"):
            rec["fallback_words"] = fallback_words(cut["fallback"])
    ground_name = str(spec["ground"]["name"]) if floor is not None else ""
    box_cells = owners({p["name"] for p in patches if p["name"] not in (HX.BODY_PATCH, ground_name)})
    if removed[box_cells].any():
        return removed, rec, "the cut reached the box", "the body sits too near the edge of the box for the cube fill"
    rec["bands"] = int(cut["shells"])
    if cut["shells"] != 1:
        rec["bands_rule"] = RULE_BANDS_PER_GROUP
    if cut["shells"] != 1 and ((floor is not None and not FLOOR_BANDS) or cut["shells"] > BANDS_MAX):
        # LAD-cfd-tmp24: pieces of the body too far apart for one band each get their own (the band's volume is the
        # space between all the join's shells and the wall); on the ground the band's floor piece is one loop yet
        return removed, rec, f"{cut['shells']} separate bands", (
            "the part is in pieces too far apart for one band of tetrahedra round them, which the cube fill does not "
            "build yet")
    if not removed[body_cells].all():
        return removed, rec, "cubes left on the body", ""
    return removed, rec, "", ""


def build_core(ws: Path, spec: dict, *, foam: Foam, bashrc: str, ranks: int = 1, internal: bool = False) -> dict:
    """LAD-cfd-23: the cubes in <case>/_hexcore/core with their join split and the join surface beside the case
    (JOIN_FILE). The castellation runs on `ranks` MPI ranks (_castellate). Returns the record: {ok, why, words, levels,
    cubes, seven_face_cubes, seconds, castellate_ranks, castellate_s, ...}. INT-tmp22, `internal`: the cubes inside the
    fluid's closed wall (bodyfit_surface.stl holds the wall and the caps), in the box round it (inside_spec), kept
    from the point inside it, only where the passage has room (room_filter, INT-tmp23), every group of cubes of at
    least HX.MIN_ISLAND_CUBES kept; one cube size at the wall (no finer classes)."""
    t0 = time.monotonic()
    from meshpipeline.engines import cfd_cell_measures as CM
    tris = read_binary_stl(ws / "bodyfit_surface.stl") / MM
    edges = np.linalg.norm(tris - np.roll(tris, 1, axis=1), axis=2).ravel()
    if internal:
        spec = inside_spec(spec, tris)
    core = HX.plan_core(spec)
    if internal:
        core.update(inside=True, point=[float(v) for v in spec["interior_point"]], rule_inside=HX.RULE_INSIDE)
        core["_tri_class"], core["fine_classes"] = np.zeros(len(tris), int), {}
    else:
        # LAD-cfd-tmp1: the cubes follow the wall's own size - finer round its finer triangles
        core["_tri_class"], core["fine_classes"] = fine_classes(tris, spec, core)
    # VER-mark17: the cubes coarser at a mark asking coarser
    core["coarse_marks"] = coarse_marks(spec, tris)
    if core["coarse_marks"]:
        hit = np.any([c["tri"] for c in core["coarse_marks"]], axis=0)
        if hit.all():
            core["coarse_marks"] = []         # the whole wall asked coarser: the plan's own sizes say it (not here)
        else:
            core["fine_classes"] = {k: v for k, v in (core["fine_classes"] or {}).items()
                                    if ((core["_tri_class"] == k) & ~hit).any()}
    rec: dict = {k: v for k, v in core.items()
                 if k not in ("distance_levels", "_tri_class", "fine_classes", "coarse_marks")}
    rec["coarse_marks"] = [{"id": c["id"], "triangles": int(c["tri"].sum()), "drop": int(c["drop"]),
                            "cube_m": float(core["cube_min_m"]) * 2 ** int(c["drop"]), "rule": RULE_COARSE_CUBES}
                           for c in core["coarse_marks"]]
    rec["wall_edge_median_m"] = float(np.median(edges)) if len(edges) else None
    rec["surface_rule"] = HX.RULE_SURFACE
    rec["finer_levels"] = int(max(core["fine_classes"] or {0: None}))
    rec["wall_triangles_by_class"] = {int(k): int(v) for k, v in zip(*np.unique(core["_tri_class"], return_counts=True),
                                                                    strict=True)}
    root = ws / HX.CORE_DIR
    shutil.rmtree(root, ignore_errors=True)
    cdir = root / "core"
    _write_case(cdir, spec, core, tris)

    def stop(why: str, words: str = "") -> dict:
        rec.update(ok=False, why=why, words=words or "the cube fill could not be built for this part",
                   seconds=round(time.monotonic() - t0, 1))
        return rec
    # LAD-cfd-tmp68: the cube cutting planned from counts, recorded (HX.CAST_CAP_ON is off: no time limit ends a step that
    # is still making progress - INT-tmp48: the castellation runs while its log moves, stopped only stalled or crawling)
    tri_area = 0.5 * np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1)
    cls_area = {int(k): float(tri_area[core["_tri_class"] == k].sum()) for k in (core["fine_classes"] or {})}
    plan = HX.castellate_plan(HX.estimate_cubes(spec, core, float(tri_area.sum()), cls_area), len(tris))
    rec["cast_plan"] = plan
    why_cast = _castellate(cdir, rec, foam=foam, bashrc=bashrc, ranks=ranks)
    pm = cdir / "constant" / "polyMesh"
    if core["coarse_marks"] and (why_cast or not merge_coarse(pm, len(core["coarse_marks"]))):
        # VER-mark17: one bad spot never ends the run - the cubes made again with no coarser mark, and said
        print(f"[HEXCORE] the cubes could not be made coarser at the mark ({why_cast or 'its faces apart'}); "
              "made as before there", flush=True)
        rec["coarse_marks_dropped"] = why_cast or "the mark's faces could not join the wall's"
        core["coarse_marks"], rec["coarse_marks"] = [], []
        shutil.rmtree(root, ignore_errors=True)
        _write_case(cdir, spec, core, tris)
        why_cast = _castellate(cdir, rec, foam=foam, bashrc=bashrc, ranks=ranks)
    if why_cast:
        return stop(why_cast)
    for x in _SNAPPY_EXTRA:
        for ext in ("", ".gz"):
            (pm / f"{x}{ext}").unlink(missing_ok=True)
    m = CM.read(cdir)
    if m is None:
        return stop("the cubes could not be read")
    rec["octree_cells"] = int(m["n_cells"])
    centre, edge = cell_boxes(m)
    wd = WallDistance(tris)
    dist = wd(centre)
    # LAD-cfd-tmp37: the tallest column the layer builder can give each wall node (external flow; an internal core
    # keeps the planned stack's cut, as before)
    tops = None if internal else _planned_tops(wd, spec, rec, ws)
    patches = read_boundary(pm)
    removed, cut, why, words = cut_core(m, centre, edge, dist, spec, core, patches, tris, internal=internal,
                                        widths=passage_widths(ws, spec) if internal else None, wall_x=wd.X,
                                        tops=tops)
    rec.update(cut)
    if why:
        return stop(why, words)
    floor = ground_face(spec)
    keep = np.where(~removed)[0]
    if not len(keep):
        # every cube is within the band's reach of the body: there is no core to keep (the body fills the box)
        return stop("no cubes past the cut", "the body leaves no room for cubes past the band round it, so plain "
                                             "tetrahedra fill the air")
    write_cell_set(pm, "hexcore_keep", keep)
    # the cut's faces go to the body's patch (every cube on the body is taken out, so it holds nothing else; OpenFOAM
    # 11's subsetMesh takes only a patch the mesh has), which is then the join
    try:
        rc = foam(cdir, f"subsetMesh hexcore_keep -patch {HX.BODY_PATCH} -overwrite", "log.subsetMesh", bashrc=bashrc)
    except subprocess.TimeoutExpired:
        raise
    except Exception as exc:  # noqa: BLE001 - LAD-cfd-tmp67: a crash of the cutting tool is answered below
        rc, rec["subset_crash"] = -1, type(exc).__name__
    shutil.rmtree(pm / "sets", ignore_errors=True)
    if rc != 0:
        # LAD-cfd-tmp67: the same cut written from the mesh already read - the cubes are kept
        rec.update(subset_tool_rc=rc, subset_rule=RULE_SUBSET)
        logger.warning("bodyfit: the cubes' cutting tool stopped (rc %s); the cut is written here", rc)
        try:
            rec["subset_here"] = subset_cells(pm, m, ~removed, HX.BODY_PATCH, patches)
        except (OSError, ValueError, IndexError) as exc:
            return stop(f"subset: {type(exc).__name__}: {str(exc)[:160]}")
    patches = read_boundary(pm)
    for p in patches:
        if p["name"] == HX.BODY_PATCH:
            p["name"] = HX.JOIN_CORE
            p["body"] = re.sub(r"\btype\s+\w+\s*;", "type patch;", p["body"])
            p["body"] = re.sub(r"\s*inGroups\s+[^;]*;", "", p["body"])
    write_boundary(pm, patches)
    if not {p["name"]: p["nFaces"] for p in patches}.get(HX.JOIN_CORE):
        return stop("no join", "the cubes kept do not meet the band round the body, so plain tetrahedra fill the air")
    try:
        rec.update(split_join(pm, HX.JOIN_CORE))
        pts, tri = join_surface(pm, HX.JOIN_CORE)
    except (OSError, ValueError, StopIteration) as exc:
        return stop(f"join: {exc}")
    extra = {}
    if floor is not None:
        extra = {"floor_axis": floor[0], "floor_mm": float((spec["domain_min"], spec["domain_max"])[floor[1]][floor[0]]) * MM,
                 "floor_up": 1 if floor[1] == 0 else -1}
    # LAD-cfd-tmp1: the finest cube kept (the join's points are at least that far apart: route B's put-back cap) and the
    # band's largest cell, the wall cell (the band's own size field and its floor piece)
    finest = float(edge[keep].min()) if len(keep) else float(core["cube_min_m"])
    rec["cube_min_m"] = finest
    rec["cube_wall_m"] = float(core["cube_min_m"])
    np.savez(ws / HX.JOIN_FILE, points=pts * MM, tris=tri, cube_min_mm=finest * MM,
             band_max_mm=float(core["cube_min_m"]) * MM, **extra)
    rec["cubes"] = int(len(keep))
    rec.update(ok=True, why="", words="", seconds=round(time.monotonic() - t0, 1))
    return rec


def stop_reason(exc: BaseException) -> str:
    """A stopped core's reason with no command text in it (a TimeoutExpired's message is the whole shell line: b001_002
    showed "Command ['bash', '-lc', 'source ... mpirun ...']" in its reason): what stopped and, for a timeout, after how
    long."""
    import subprocess
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"a cube step ran out of the time left ({float(exc.timeout or 0):.0f} s)"
    text = str(exc).splitlines()[0] if str(exc) else ""
    if "Command '[" in text or 'Command "[' in text:
        text = "a cube step failed"
    return f"{type(exc).__name__}: {text[:200]}"


#: INT-tmp23: build_core's reason when no passage of an internal flow has room for cubes (a rule, not a stop)
WHY_NO_ROOM = "no passage has room for cubes"


def prepare(ws: Path, spec: dict, record: dict, *, foam: Foam, bashrc: str, ranks: int = 1,
            internal: bool = False) -> None:
    """LAD-cfd-24 once per run: the choice, and the core when the cubes are chosen. Sets spec[SPEC_KEY] (the core's
    record) only when the core is built; record["hexcore"] says what happened either way. INT-tmp22, `internal`: the
    choice is HX.choose_inside on the plan's widest passage (passage_widths) and the core is built inside the fluid;
    the record carries "inside" so the words speak of passages."""
    if internal:
        widths = passage_widths(ws, spec)
        use, words = HX.choose_inside(spec, float(np.max(widths)) if widths is not None else None)
    else:
        use, words = HX.choose(spec)
    if not use:
        record["hexcore"] = {"ok": False, "why": HX.WHY_RULE, "words": words,
                             **({"inside": True, "rule_inside": HX.RULE_INSIDE} if internal else {})}
        return
    try:
        rec = build_core(ws, spec, foam=foam, bashrc=bashrc, ranks=ranks, internal=internal)
    except subprocess.TimeoutExpired as exc:
        # LAD-cfd-tmp72: a memory stop with a bigger machine left ends the run (the same plan one machine up)
        raise_if_out_of_memory(ws, exc, "the cube core")
        logger.warning("bodyfit: hex core stopped", exc_info=True)
        rec = {"ok": False, "why": f"stopped: {stop_reason(exc)}",
               "words": "the cube fill could not be built for this part"}
    except Exception as exc:  # noqa: BLE001 - a core that cannot be built gives the tetrahedra, never a lost run
        logger.warning("bodyfit: hex core stopped", exc_info=True)
        rec = {"ok": False, "why": f"stopped: {stop_reason(exc)}",
               "words": "the cube fill could not be built for this part"}
        facts = getattr(getattr(exc, "record", None), "facts", lambda **_k: None)(
            then="so the mesh was filled with tetrahedra")
        if facts:
            # INT-tmp48: the cube build stalled - that step alone failed, the tetrahedra fill instead, said plainly
            rec.update(watch=facts, words=facts["words"])
    if internal:
        rec["inside"] = True
        if rec.get("why") == WHY_NO_ROOM:
            # INT-tmp23: no passage holds cubes - the rule's outcome, said with the widest passage
            rec.update(why=HX.WHY_RULE, why_detail=WHY_NO_ROOM)
    record["hexcore"] = rec
    if rec.get("ok"):
        set_precision(ws / "system" / "controlDict")
        spec[HX.SPEC_KEY] = rec


# ----------------------------------------------------------------------------------------------- per route
#: LAD-cfd-tmp64, A JOIN POINT SLID PAST THE CAP IS PUT BACK WHERE IT CAN ONLY BE ONE POINT: past `cap` (PIN_SHARE of the
#: finest cube) a slid point is still put back when it is nearer than PIN_FAR_SHARE of `cap`'s cube, its nearest cube
#: point is under half as far as the next nearest (no other point it could be) and no other point claims it - only
#: those points, the rest as before; before, one such point sent the whole route to tetrahedra (lab: 5.9 M cubes and
#: band cells became 14.8 M tetrahedra and 8 more minutes for one point slid 0.047 mm against a 0.038 mm cap)
PIN_FAR_FACTOR = 2.0
RULE_PIN_FAR = "LAD-cfd-tmp64"


#: LAD-cfd-tmp81, A JOIN POINT THE DISTANCE CANNOT PLACE IS PLACED BY ITS NEIGHBOURS: a band join point slid too far
#: (or onto a point another claims) is matched through the join's faces - the cubes' join point that is a neighbour of
#: the images of all its placed neighbours, and the only unclaimed one - round by round until none is left or no
#: round places one more. Only the spot round such a point is touched (its band cells are checked for any turned
#: inside out after the put-back, pin_join); a point no neighbour can place is the stop it was (the route with
#: tetrahedra). PIN_BY_FACES = [False] restores the old stop on the first such point.
PIN_BY_FACES = [True]
RULE_PIN_FACES = "LAD-cfd-tmp81"


def _neighbours(faces: list[np.ndarray] | np.ndarray, n: int) -> list[set[int]]:
    out: list[set[int]] = [set() for _ in range(n)]
    for f in faces:
        f = [int(x) for x in f]
        for a, b in zip(f, f[1:] + f[:1], strict=True):
            out[a].add(b)
            out[b].add(a)
    return out


def _place_by_faces(idx: np.ndarray, ok: np.ndarray, moved_faces, truth_tris, n: int) -> np.ndarray:
    """RULE_PIN_FACES: the points not `ok` placed through the faces round them (idx updated, ok marks the placed)."""
    nb_m = _neighbours(moved_faces, n)
    nb_t = _neighbours(np.asarray(truth_tris, np.int64).reshape(-1, 3), n)
    claimed = {int(idx[i]) for i in np.where(ok)[0]}
    todo = sorted(int(i) for i in np.where(~ok)[0])
    while todo:
        left = []
        for p in todo:
            images = [int(idx[q]) for q in sorted(nb_m[p]) if ok[q]]
            if not images:
                left.append(p)
                continue
            cand = set(nb_t[images[0]])
            for t in images[1:]:
                cand &= nb_t[t]
            cand -= claimed
            if len(cand) == 1:
                idx[p] = cand.pop()
                ok[p] = True
                claimed.add(int(idx[p]))
            else:
                left.append(p)
        if len(left) == len(todo):
            break
        todo = left
    return idx


def pin_targets(moved: np.ndarray, truth: np.ndarray, cap: float, far: dict | None = None, *,
                moved_faces=None, truth_tris=None) -> tuple[np.ndarray, np.ndarray]:
    """For each slid join point of the band, the cubes' join point it came from: the nearest, when nearer than
    `cap` (or, LAD-cfd-tmp64, nearer than PIN_FAR_FACTOR x `cap` and unmistakable) and claimed by no other point.
    Returns (index into `truth`, shift); raises ValueError otherwise. `far` gets the count put back past `cap`.
    LAD-cfd-tmp81 (PIN_BY_FACES, `moved_faces` - the band's join faces over `moved`'s rows - and `truth_tris` given):
    a point that is neither is placed by its neighbours; `far` gets them as "by_faces" (their rows)."""
    from scipy.spatial import cKDTree
    moved, truth = np.asarray(moved, float).reshape(-1, 3), np.asarray(truth, float).reshape(-1, 3)
    if len(moved) != len(truth):
        raise ValueError(f"the band's join has {len(moved)} points, the cubes' {len(truth)}")
    k = 2 if len(truth) > 1 else 1
    dd, ii = cKDTree(truth).query(moved, k=k)
    dd, ii = dd.reshape(len(moved), k), ii.reshape(len(moved), k)
    d, idx = dd[:, 0], ii[:, 0]
    past = d >= cap
    by_faces = PIN_BY_FACES[0] and moved_faces is not None and truth_tris is not None
    if by_faces:
        sure = (d < PIN_FAR_FACTOR * cap) & ((dd[:, -1] > 2.0 * d) if k == 2 else True)
        ok = ~past | sure
        # a cube point claimed twice: neither claim stands on distance alone
        u, cnt = np.unique(idx[ok], return_counts=True)
        ok &= ~np.isin(idx, u[cnt > 1])
        if not ok.all():
            idx = idx.copy()
            was = ~ok
            idx = _place_by_faces(idx, ok, moved_faces, truth_tris, len(moved))
            if not ok.all():
                bad = ~ok
                raise ValueError(f"{int(bad.sum())} join point{'' if bad.sum() == 1 else 's'} could be placed neither by "
                                 f"distance (up to {float(d[bad].max()) * MM:.3g} mm slid) nor by the faces round them")
            d = np.linalg.norm(moved - truth[idx], axis=1)
            if far is not None:
                far["by_faces"] = {"rule": RULE_PIN_FACES, "points": int(was.sum()),
                                   "rows": [int(x) for x in np.where(was)[0]],
                                   "shift_max_mm": round(float(d[was].max()) * MM, 4)}
        if past.any() and far is not None:
            far.update(rule=RULE_PIN_FAR, points=int(past.sum()), shift_max_mm=round(float(d.max()) * MM, 4))
        if len(np.unique(idx)) != len(idx):
            raise ValueError("two join points slid onto one point of the cubes")
        return idx, d
    if past.any():
        sure = (d < PIN_FAR_FACTOR * cap) & ((dd[:, -1] > 2.0 * d) if k == 2 else True)
        if not sure[past].all():
            bad = past & ~sure
            raise ValueError(f"a join point slid {float(d[bad].max()) * MM:.3g} mm (at most {cap * MM:.3g} mm is put "
                             f"back, {PIN_FAR_FACTOR * cap * MM:.3g} mm where it can only be one point)")
        if far is not None:
            far.update(rule=RULE_PIN_FAR, points=int(past.sum()), shift_max_mm=round(float(d.max()) * MM, 4))
    if len(np.unique(idx)) != len(idx):
        raise ValueError("two join points slid onto one point of the cubes")
    return idx, d


def turned_cells(m: dict, pts: np.ndarray, cells: np.ndarray | None = None) -> np.ndarray:
    """The cells round points `pts` (or the `cells` given) of a read polyMesh with a face pyramid of no volume or
    turned inside out (apex at the cell's mean point; faces point out of their owner) - checkMesh's negative volume."""
    if cells is None:
        cells = np.unique(_cells_round(point_cells(m), np.asarray(pts, np.int64)))
    cells = np.asarray(cells, np.int64)
    if not len(cells):
        return cells
    own, nei, size, start, verts, P = m["owner"], m["neighbour"], m["size"], m["start"], m["verts"], m["points"]
    nf = len(size)
    fid = np.arange(nf)
    on = np.isin(own, cells) | np.isin(np.concatenate([nei, np.full(nf - len(nei), -1)]), cells)
    fs = fid[on]
    sz = size[fs]
    loc = np.arange(int(sz.sum())) - np.repeat(np.cumsum(sz) - sz, sz)
    vv = verts[np.repeat(start[fs], sz) + loc]
    X = P[vv]
    row = np.repeat(np.arange(len(fs)), sz)
    fc = np.zeros((len(fs), 3))
    np.add.at(fc, row, X)
    fc /= sz[:, None]
    nxt = np.where(loc + 1 < np.repeat(sz, sz), np.arange(len(vv)) + 1, np.repeat(np.cumsum(sz) - sz, sz))
    av = np.zeros((len(fs), 3))
    np.add.at(av, row, 0.5 * np.cross(X - fc[row], P[vv[nxt]] - fc[row]))
    # each cell's mean point over its faces' points
    cell_sum = np.zeros((int(m["n_cells"]), 3))
    cell_n = np.zeros(int(m["n_cells"]))
    inner = fs < len(nei)
    np.add.at(cell_sum, own[fs], fc)
    np.add.at(cell_n, own[fs], 1.0)
    np.add.at(cell_sum, nei[fs[inner]], fc[inner])
    np.add.at(cell_n, nei[fs[inner]], 1.0)
    cc = cell_sum / np.maximum(cell_n, 1.0)[:, None]
    bad = np.zeros(int(m["n_cells"]), bool)
    vo = np.einsum("ij,ij->i", av, fc - cc[own[fs]])
    bad[own[fs][vo <= 0]] = True
    vn =np.einsum("ij,ij->i", av[inner], fc[inner] - cc[nei[fs[inner]]])
    bad[nei[fs[inner]][vn >= 0]] = True
    return cells[bad[cells]]


def write_points(pm: Path, pts: np.ndarray) -> None:
    for ext in ("", ".gz"):
        (pm / f"points{ext}").unlink(missing_ok=True)
    with (pm / "points").open("w") as fh:
        fh.write(_HDR.format(cls="vectorField", extra='location "constant/polyMesh"; ', obj="points"))
        fh.write(f"{len(pts)}\n(\n" + "\n".join(f"({x:.{WRITE_PRECISION}g} {y:.{WRITE_PRECISION}g} "
                                               f"{z:.{WRITE_PRECISION}g})" for x, y, z in pts) + "\n)\n")


def join_words(n: int, places_mm: list) -> str:
    """LAD-cfd-tmp81's plain sentence: how many join points were put back by their neighbours, and near where."""
    near = f" (near {', '.join(f'{v:g}' for v in places_mm[0])} mm)" if places_mm else ""
    one = n == 1
    return (f"{n} point{'' if one else 's'} where the band of tetrahedra meets the cubes slid too far in the layer "
            f"step and {'was' if one else 'were'} put back by the points round {'it' if one else 'them'}{near}; "
            "every cell there was checked to be the right way out.")


def pin_join(ws: Path, spec: dict) -> dict:
    """Route B with the cubes (LAD-cfd-23): snappyHexMesh's layer shrink slides the band's join points (the join
    runs along the wall, so they are free to slip); each is put back on the cubes' own point before the stitch.
    Returns {join_points_put_back, join_shift_max_mm}; raises ValueError when they cannot be matched."""
    from meshpipeline.engines import cfd_cell_measures as CM
    m = CM.read(ws)
    if m is None:
        raise ValueError("the band could not be read")
    pm = ws / "constant" / "polyMesh"
    jp = next((p for p in read_boundary(pm) if p["name"] == HX.JOIN_BAND), None)
    if jp is None or not jp["nFaces"]:
        raise ValueError("the band has no join")
    f0, f1 = jp["startFace"], jp["startFace"] + jp["nFaces"] - 1        # a patch's faces are one run
    ids = np.unique(m["verts"][m["start"][f0]:m["start"][f1] + m["size"][f1]])
    truth, truth_tri = join_surface(ws / HX.CORE_DIR / "core" / "constant" / "polyMesh", HX.JOIN_CORE)
    cap = HX.PIN_SHARE * float(spec[HX.SPEC_KEY]["cube_min_m"])
    far: dict = {}
    try:
        idx, d = pin_targets(m["points"][ids], truth, cap, far)
    except ValueError:
        if not PIN_BY_FACES[0]:
            raise
        # LAD-cfd-tmp81: the band's join faces over the rows of `ids`, for the points the distance cannot place
        far = {}
        faces = [np.searchsorted(ids, m["verts"][m["start"][f]:m["start"][f] + m["size"][f]]) for f in range(f0, f1 + 1)]
        idx, d = pin_targets(m["points"][ids], truth, cap, far, moved_faces=faces, truth_tris=truth_tri)
    pts = np.array(m["points"], dtype=float)
    pts[ids] = truth[idx]
    bf = far.get("by_faces") if far else None
    if bf:
        # only the spot round each point placed by its faces is touched: its band cells must stay right side out
        moved_ids = ids[np.asarray(bf["rows"], np.int64)]
        turned = turned_cells({**m, "points": pts}, moved_ids)
        if len(turned):
            raise ValueError(f"{len(turned)} band cell{'' if len(turned) == 1 else 's'} would turn inside out where "
                             "a join point was put back by its neighbours")
        bf["places_mm"] = [[round(float(v) * MM, 3) for v in p] for p in pts[moved_ids][:FALLBACK_PLACES]]
        bf.pop("rows", None)
    write_points(pm, pts)
    out: dict = {"join_points_put_back": int((d > 1e-12).sum()), "join_shift_max_mm": round(float(d.max()) * MM, 4)}
    if far:
        out["join_put_back_far"] = far
    if bf:
        n = int(bf["points"])
        out["join_words"] = join_words(n, bf["places_mm"])
    return out


def join_core(ws: Path, *, foam: Foam, bashrc: str) -> str:
    """The band (in <case>/constant/polyMesh, from gmshToFoam) merged with the cubes and stitched face to face at
    the join; the emptied join patches dropped. Returns "" or why it stopped."""
    pm = ws / "constant" / "polyMesh"
    # stitchMesh writes its mesh-flux field to 0/; the next route's stitch would read it at the old patch sizes
    (ws / "0" / "meshPhi").unlink(missing_ok=True)
    rc = foam(ws, f"mergeMeshes -overwrite . {HX.CORE_DIR}/core", "log.mergeMeshes", bashrc=bashrc)
    if rc != 0:
        return f"mergeMeshes rc {rc}"
    rc = foam(ws, f"stitchMesh -perfect -overwrite {HX.JOIN_CORE} {HX.JOIN_BAND}", "log.stitchMesh", bashrc=bashrc)
    (ws / "0" / "meshPhi").unlink(missing_ok=True)
    if (ws / "0").is_dir() and not any((ws / "0").iterdir()):
        (ws / "0").rmdir()
    if rc != 0:
        return f"stitchMesh rc {rc}"
    for x in _ZONES:
        for ext in ("", ".gz"):
            (pm / f"{x}{ext}").unlink(missing_ok=True)
    shutil.rmtree(pm / "sets", ignore_errors=True)
    left = {p["name"]: p["nFaces"] for p in read_boundary(pm)}
    if left.get(HX.JOIN_CORE) or left.get(HX.JOIN_BAND):
        return f"the join was not stitched ({left.get(HX.JOIN_CORE)} + {left.get(HX.JOIN_BAND)} faces left)"
    drop_empty(pm, (HX.JOIN_CORE, HX.JOIN_BAND, HX.BODY_PATCH, HX.BOX_PATCH))
    return ""


#: LAD-cfd-tmp72, OUT OF MEMORY ENDS THE RUN, THE PLAN KEPT (the owner: the same input gives the same mesh on any
#: machine): every step is planned on the memory of the machine the product gives this plan (bodyfit_mesh.tier_room).
#: A step the memory guard stops therefore ran on a box smaller than its plan's machine - so the run ends there, said as
#: memory, and the product's step up (contracts/native_time RUN-3) runs the SAME plan one machine up. It never falls
#: through to another route, a coarser size or plain tetrahedra (a different mesh on a smaller box). Only where no bigger
#: machine is left does a memory stop end that route alone, as before.
RULE_OOM = "LAD-cfd-tmp72"


class OutOfMemoryStop(Exception):
    """A step stopped by the memory guard on a box smaller than the plan's machine: ends the run (RULE_OOM)."""

    def __init__(self, step: str, used_gib: float = 0.0, limit_gib: float = 0.0) -> None:
        super().__init__(f"{step}: out of memory ({used_gib:.1f} of {limit_gib:.1f} GiB)")
        self.step, self.used_gib, self.limit_gib = str(step), float(used_gib or 0.0), float(limit_gib or 0.0)


def bigger_machine(ws: Path) -> bool:
    """Whether the product has a bigger machine for this workspace's plan (mesh_machine.step_up from the machine it is
    on - the standard machine when none is written)."""
    from meshpipeline.contracts import mesh_machine as MM
    try:
        return MM.step_up(MM.read(ws)) is not None
    except Exception:  # noqa: BLE001 - a decision that cannot be read: the largest is not assumed
        logger.debug("bodyfit: next machine not read", exc_info=True)
        return True


def raise_if_out_of_memory(ws: Path, exc: BaseException, step: str) -> None:
    """RULE_OOM: raise OutOfMemoryStop for a memory-guard stop (`exc`) when a bigger machine is left; else nothing."""
    memory = bool(getattr(exc, "out_of_memory", False)) or getattr(exc, "used_gib", None) is not None
    if memory and bigger_machine(ws):
        raise OutOfMemoryStop(step, float(getattr(exc, "used_gib", 0.0) or 0.0),
                              float(getattr(exc, "limit_gib", 0.0) or 0.0)) from exc


def _guarded(route_fn: Callable[..., dict], ws: Path, route: str, spec: dict, filler: str, **kw) -> dict:
    """One build of a route; a stage stopped by the run's memory guard or its progress watch (a TimeoutExpired:
    MemoryExpired, watched_step.StepStopped - stalled or crawling, INT-tmp48) ends this build only - the route records
    it and the run goes on to its next planned step, never losing the meshes it already has (board part 00050662: the
    tetrahedral rebuild of route P1 ran out of memory and the whole CAD-fitted attempt was lost, with route A2 still to
    come). LAD-cfd-tmp72: a memory stop with a bigger machine left
    ends the run instead (raise_if_out_of_memory)."""
    import subprocess

    from meshpipeline.engines.watched_step import stop_words, stopped_kind
    try:
        return route_fn(ws, route, spec, filler=filler, **kw)
    except subprocess.TimeoutExpired as exc:
        raise_if_out_of_memory(ws, exc, f"route {route}")
        memory = getattr(exc, "used_gib", None) is not None
        logger.warning("bodyfit: route %s with %s stopped (%s)", route, filler, type(exc).__name__)
        out = {"route": route, "why": f"the build with {filler} stopped: " + (
            "out of memory" if memory else stop_words(exc, then="so this build was stopped")),
               "stopped": "memory" if memory else (stopped_kind(exc) or "stall")}
        facts = getattr(getattr(exc, "record", None), "facts", lambda **_k: None)(then="so the next planned step was used")
        if facts:
            out.update(watch=facts, words=facts["words"])
        return out


def filled(route_fn: Callable[..., dict], ws: Path, route: str, spec: dict, **kw) -> dict:
    """LAD-cfd-24 around one layer route: with the cubes; with plain tetrahedra at once when a hex-core step stopped
    - not when the build itself ran out of memory, which the same route with tetrahedra would too (it is known to break
    on this body). INT-tmp48: a cube build that STALLED (or crawled) is that step alone failing - the next planned step,
    the same route with tetrahedra, runs, and the user is told. An A2 pass's thinning (bodyfit_collapse.json) is kept
    beside the core so the delivered pass can be rebuilt."""
    cubes = _guarded(route_fn, ws, route, spec, HX.CUBES, **kw)
    cubes["filler"] = HX.CUBES
    if cubes.get("stopped") == "memory":
        return cubes
    if "mesh_ok" in cubes:
        cubes["filler_why"] = HX.WHY_CUBES
        src = ws / "bodyfit_collapse.json"
        if route == "A2" and src.exists():
            dst = ws / HX.CORE_DIR / f"collapse.{len(list((ws / HX.CORE_DIR).glob('collapse.*.json')))}.json"
            shutil.copy2(src, dst)
            cubes["hexcore_collapse"] = dst.name
        if route == "B" and cubes.get("fatal") and HX.fill_may_cause(cubes, route, fill_flagged(ws, spec)):
            # route B is the last route: its cube mesh with broken cells (the join put back over a squeezed band)
            # is rebuilt with tetrahedra, as no later route would give the part a mesh - unless every broken place
            # is inside snappy's layers, which the tetrahedra would grow the same way
            tets = _guarded(route_fn, ws, route, spec, HX.TETS, **kw)
            tets.update(filler=HX.TETS, filler_why=HX.WHY_WORSE, other_filler=_brief(cubes))
            return tets
        return cubes
    tets = _guarded(route_fn, ws, route, spec, HX.TETS, **kw)
    tets.update(filler=HX.TETS, filler_why=HX.WHY_STOP,
                filler_words=f"the cube fill stopped on this route ({cubes.get('why') or 'no mesh'})",
                other_filler=_brief(cubes))
    return tets


def fill_flagged(ws: Path, spec: dict) -> bool | None:
    """Whether checkMesh flagged a place (its sets beside constant/polyMesh) in the fill - the band or the cubes,
    HX.in_fill of the planned stack from the wall or farther - rather than inside the layers. None when no place
    could be read (no set, no wall surface)."""
    from meshpipeline.engines.bodyfit.bad_cells import bad_places
    try:
        places, _counts = bad_places(ws)
        if not len(places):
            return None
        tris = read_binary_stl(ws / "bodyfit_surface.stl") / MM
    except (OSError, ValueError):
        return None
    stack = _fill_stack(ws, spec, places)
    return bool(HX.in_fill(WallDistance(tris)(places), stack).any())


def _fill_stack(ws: Path, spec: dict, points_m: np.ndarray):
    """LAD-cfd-tmp37: the stack height under each point (metres) for HX.in_fill - the tallest built column of the
    wall nodes nearest it (bodyfit_mesh.STACK_TOPS_FILE, the last layer build's), never over the planned stack; the
    planned stack (one value) when no built tops are beside the wall."""
    planned = float((spec.get(HX.SPEC_KEY) or {}).get("stack_m") or 0.0)
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    p = ws / BM.STACK_TOPS_FILE
    try:
        if not p.is_file() or not len(points_m):
            return planned
        V, _T = BM._read_wall(ws)
        tops = np.asarray(np.load(p), float).reshape(-1)
    except (OSError, ValueError):
        return planned
    if len(tops) != len(V):
        return planned
    local = HX.local_stack(np.asarray(points_m, float).reshape(-1, 3), V / MM, tops / MM)
    return np.minimum(local, planned) if planned > 0 else local


#: cells with an orthogonal quality under this are placed (in the layers or in the fill); the rest are not looked at
OQ_LOOK = 0.1


def fill_orthogonal_quality(ws: Path, spec: dict) -> float | None:
    """The smallest orthogonal quality (Fluent's) of the case's polyMesh in the FILL - the cells HX.in_fill of the
    planned stack from the wall or farther, where the band and the cubes are (a sliver inside the layers is the same
    with either filler). None when it is not measured (unreadable, past the cell measures' size limit)."""
    from meshpipeline.engines import cfd_cell_measures as CM
    try:
        m = CM.read(ws)
        if m is None:
            return None
        fig = CM.measure_read(m)
        if fig is None:
            return None
        oq = np.asarray(fig["orthogonal_quality"], float)
        low = oq < OQ_LOOK
        if not low.any():
            return float(oq.min())
        centre, _edge = cell_boxes(m)
        tris = read_binary_stl(ws / "bodyfit_surface.stl") / MM
        fill = HX.in_fill(WallDistance(tris)(centre[low]), _fill_stack(ws, spec, centre[low]))
    except (OSError, ValueError, KeyError):
        return None
    if fill.any():
        return float(oq[low][fill].min())
    # every cell under OQ_LOOK is inside the layers: the fill's cells are all at least that
    return float(OQ_LOOK)


#: LAD-cfd-tmp26: the tetrahedra re-run's planned time (the mesh's cells at REFILL_CELLS_PER_S, a slow single-thread
#: rate of the whole route P re-run) - recorded as information only since WATCH-1 (no time skips the weighing)
RULE_PLANNED = "LAD-cfd-tmp26"
REFILL_CELLS_PER_S = 2000.0


def refill_seconds(entry: dict) -> float:
    """LAD-cfd-tmp26: the planned seconds of meshing `entry`'s route again with tetrahedra (cells at the fixed rate)."""
    return float(entry.get("cells") or 0) / REFILL_CELLS_PER_S


def settle(route_fn: Callable[..., dict], ws: Path, route: str, entry: dict | None, spec: dict, *, record: dict,
           bashrc: str, threads: int, oq_of: Callable[[Path], float | None] | None = None) -> None:
    """LAD-cfd-24 once the pick is made: a delivered cube mesh (in constant/polyMesh) that missed a check, or has a
    cell under the orthogonal-quality floor, is weighed against the same route with tetrahedra; the tetrahedra
    replace it (the entry is updated in place) when better by LAD-cfd-17's order and not a near tie, or when only
    the cubes have cells under the floor and the tetrahedra are no worse by the checks. INT-tmp48: weighed for that
    counted reason alone - never left out for the time left."""
    from meshpipeline.engines.bodyfit import plan as P
    if not entry or entry.get("filler") != HX.CUBES:
        return
    if oq_of is None:
        def oq_of(w: Path) -> float | None:
            return fill_orthogonal_quality(w, spec)
    entry["fill_min_orthogonal_quality"] = oq_of(ws)
    if P.clean(entry) and not HX.under_floor(entry):
        return
    if not HX.fill_may_cause(entry, route, fill_flagged(ws, spec)):
        entry["filler_compared"] = ("not weighed against tetrahedra: what it missed is inside the layers, which the "
                                    "tetrahedra would build the same way")
        return
    # WATCH-1 (engines/progress_watch): the weighing is never skipped for the job's time, planned or measured - its
    # re-run is stopped only stalled or crawling; the planned seconds stay as information
    entry["refill_planned_s"] = round(refill_seconds(entry))
    collapse = ws / "bodyfit_collapse.json"
    if route == "A2":
        kept = ws / HX.CORE_DIR / str(entry.get("hexcore_collapse") or "")
        if not entry.get("hexcore_collapse") or not kept.exists():
            entry["filler_compared"] = "not weighed against tetrahedra: the thinning of this pass was not kept"
            return
        shutil.copy2(kept, collapse)
    stash = ws / HX.CORE_DIR / "polyMesh.cubes"
    shutil.rmtree(stash, ignore_errors=True)
    shutil.move(str(ws / "constant" / "polyMesh"), str(stash))
    tets = _guarded(route_fn, ws, route, spec, HX.TETS, bashrc=bashrc, threads=threads)
    collapse.unlink(missing_ok=True)
    if "mesh_ok" in tets:
        tets["fill_min_orthogonal_quality"] = oq_of(ws)
    record.setdefault("routes", []).append({k: v for k, v in tets.items() if k != "quality"} | {"filler": HX.TETS,
                                                                                               "weighed": True})
    if "mesh_ok" in tets and ((P.better(tets, entry) and not HX.near_tie(entry, tets))
                              or HX.slivers_lose(entry, tets)):
        shutil.rmtree(stash, ignore_errors=True)
        cubes = _brief(entry)
        entry.clear()
        entry.update(tets, filler=HX.TETS, filler_why=HX.WHY_WORSE, other_filler=cubes)
        return
    shutil.rmtree(ws / "constant" / "polyMesh", ignore_errors=True)
    shutil.move(str(stash), str(ws / "constant" / "polyMesh"))
    entry.update(filler_compared="weighed against tetrahedra: kept", other_filler=_brief(tets))


def _brief(r: dict) -> dict:
    return {k: r.get(k) for k in ("filler", "why", "mesh_ok", "fatal", "failed_checks", "severe_non_ortho_faces",
                                  "min_orthogonal_quality", "fill_min_orthogonal_quality",
                                  "cells", "cell_types", "layer_area_full_pct", "layer_area_any_pct", "seconds")
            if r.get(k) is not None}


def filler_record(record: dict, built: dict | None) -> dict:
    """Which filler delivered the built route (its record, None when nothing was built) and why - the run's row:
    {filler, why, words, cells, cell_types, core, sentence}."""
    core = record.get("hexcore") or {}
    entry = built or {}
    if not core.get("ok"):
        why = HX.WHY_RULE if core.get("why") == HX.WHY_RULE else HX.WHY_STOP
        out = {"filler": HX.TETS, "why": why, "words": core.get("words") or ""}
    else:
        out = {"filler": entry.get("filler") or HX.CUBES, "why": entry.get("filler_why") or HX.WHY_CUBES,
               "words": entry.get("filler_words") or ""}
    out.update(cells=entry.get("cells"), cell_types=entry.get("cell_types"),
               core={k: core.get(k) for k in ("ok", "why", "levels", "cube_min_m", "cube_max_m", "octree_cells",
                                             "cubes", "join_triangles", "join_cubes", "seconds")
                         if core.get(k) is not None})
    if core.get("inside"):
        # INT-tmp22 + 23: inside a fluid the words speak of passages, and say where the passages were too narrow
        out["inside"] = True
        if core.get("ok") and core.get("room_words"):
            out["room_words"] = core["room_words"]
        for k in ("cube_count_pct", "cube_volume_pct"):
            if entry.get(k) is not None:
                out[k] = entry[k]
    out["sentence"] = HX.filler_words(out)
    told = [str(w) for w in (core.get("fallback_words") if core.get("ok") else "",
                             entry.get("join_words") if out["filler"] == HX.CUBES else "") if w]
    if told:
        # LAD-cfd-tmp80 / tmp81: where the cubes gave way locally, said with the fill's sentence
        out["local_words"] = " ".join(told)
        out["sentence"] = " ".join(x for x in (out["sentence"], out["local_words"]) if x)
    return out


__all__ = ["WHY_NO_ROOM", "WallDistance", "build_core", "cut_and_repair", "cut_core", "ear_clip", "fill_flagged",
           "filled", "ground_face", "filler_record", "inside_spec", "join_core", "narrow_range", "passage_widths",
           "pinched_faces", "prepare", "room_filter", "settle", "split_face"]
