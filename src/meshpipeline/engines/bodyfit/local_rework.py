# Responsibility: LAD-cfd-tmp96 - redo ONE area of a built CAD-fitted (hex core) mesh and keep every cell outside it
# exactly as it was: the area's cells cut out, the faces round the hole kept on their own points (a square or polygon
# face of an outside cell split into triangles in its own plane), the hole filled again with tetrahedra at the size asked
# (or at the size it had, better shaped), and the new cells stitched to the old ones.
# Owns: which cells make the area (a box, a ball, or the cells near given wall points; a layer cell takes its whole
# column), the cut, the hole's surface, the refill (gmsh, inside the hole only), the stitch, the polyMesh written back,
# and the check that every outside cell is the same cell (its points, volume and centre).
# Boundaries: works on the built polyMesh alone (any layer route, any part); runs no OpenFOAM tool and decides nothing
# about keeping the result - the engineer's keep/undo does (engineer/session.py _keep_or_undo). Never raises from
# `rework`: a rework that cannot finish leaves the mesh exactly as it was and says why.
# Collaborates with: engineer/routes/hexcore.py (runs it on a base build's mesh), engines/cfd_cell_measures.py (the
# reader, kinds, volumes), engines/bodyfit/band_mend.py (the point moves of improve_quality), engines/bodyfit/
# hexcore_block.py (face splitting, the boundary file).
"""LAD-cfd-tmp96, ONE AREA OF A BUILT MESH REDONE, EVERYTHING ELSE KEPT.
A user who marks one spot ("too coarse here", "bad cells here") should not get a new mesh everywhere else: the cells
outside the spot are the same cells after the rework - same points, same faces round them, same layers.

1. THE AREA. The cells whose centres lie in a box, in a ball, or within reach of given wall points. A layer cell (a
   prism) is never cut halfway up its stack: when the layers are kept, every layer cell stays and only the fill round
   them is redone; when the layers are redone, a picked layer cell takes its whole column with it.
2. THE CUT. The area's cells go. Every face between the area and the rest stays where it is: its points never move. An
   outside cell's square or polygon face on the hole is split into triangles on its own points (the cell becomes a
   polyhedron with the same points, volume and centre). The area's boundary faces (wall, far field, floor) stay on
   their patches, split the same way.
3. THE REFILL. gmsh fills the hole with tetrahedra from its surface, adding no point on it: at the size asked (graded
   from the cells round the hole to the size inside at GROWTH per cell), or at the size the area had, better shaped
   (Netgen's optimiser). A fill that adds a point on the hole's surface, or leaves a cell turned inside out, is
   refused and the mesh stays as it was.
4. THE STITCH. The kept cells keep their order; the new cells come after them. Internal faces in OpenFOAM's
   upper-triangular order, each face pointing from its owner to its neighbour. The points of kept cells are written
   back to full precision, so they are the same numbers.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE = "LAD-cfd-tmp96"
#: the refill's sizes change by at most this share from one cell to the next (from the hole's edge to the size asked)
GROWTH = 0.25
#: the fills tried, in order (the size's growth per cell from the hole's edge, gmsh's 3D algorithm: Delaunay 1, HXT 10):
#: the first whose area meets the aim (no face past what the area had, or the limit) is kept, else the best. One bad
#: face comes and goes from fill to fill (lab, a wing-body ball: 1 of 6 met 62.2 degrees, the rest left one face at
#: 66), so the search is over the fills, judged on the measured area
FILL_TRIES = ((0.25, 1), (0.25, 10), (0.15, 1), (0.15, 10), (0.1, 1), (0.1, 10))
#: the fill aims at no face past what the area had, but tetrahedra cannot match cubes (0 degrees): the aim is never
#: under what a well-shaped tetrahedral fill reaches at its edge, and never over the limit
TET_FLOOR_DEG = 50.0
#: the point moves are for a few faces past the aim (band_mend's own case: 20-65 faces a mesh); with more they run
#: long for little (a 30 degree aim on a 168-cell fill: 20 s a fill, one point moved), so past this they are skipped
MEND_FACES_MAX = 60
#: kinds (cfd_cell_measures.kind_of_cells): hexahedron, prism, tetrahedron, pyramid, polyhedron
HEX, PRISM, TET, PYR, POLY = 0, 1, 2, 3, 4
#: the files a cut mesh no longer matches (zones and refinement history name old cell and face numbers)
STALE = ("cellZones", "faceZones", "pointZones", "cellLevel", "pointLevel", "level0Edge", "refinementHistory",
         "surfaceIndex", "sets")


# ------------------------------------------------------------------------------------------------- the area
def cell_centres(m: dict) -> np.ndarray:
    from meshpipeline.engines import cfd_cell_measures as CM
    return CM.volumes_and_centres(m)[1]


def area_cells(m: dict, where: dict, *, cc: np.ndarray | None = None, wall_points_mm: np.ndarray | None = None,
               reach_mm: float | None = None) -> np.ndarray:
    """The cells whose centres lie in the area (bool per cell). `where`: {"box": [x0, y0, z0, x1, y1, z1]} or
    {"point": [x, y, z], "radius_mm": r} in mm; faces are handed in as `wall_points_mm` (points spread over those
    faces) with `reach_mm` (how far off the wall the area goes)."""
    cc_mm = (cell_centres(m) if cc is None else cc) * 1000.0
    if where.get("box") is not None:
        b = np.asarray(where["box"], float).reshape(2, 3)
        lo, hi = b.min(axis=0), b.max(axis=0)
        return np.all((cc_mm >= lo) & (cc_mm <= hi), axis=1)
    if where.get("point") is not None:
        r = float(where.get("radius_mm") or 0.0)
        return np.linalg.norm(cc_mm - np.asarray(where["point"], float), axis=1) <= r
    if wall_points_mm is not None and len(wall_points_mm):
        from scipy.spatial import cKDTree
        d, _ = cKDTree(np.asarray(wall_points_mm, float)).query(cc_mm, k=1)
        return d <= float(reach_mm or 0.0)
    return np.zeros(len(cc_mm), bool)


def layer_cells(kind: np.ndarray) -> np.ndarray:
    """The layer cells: no fill makes triangular prisms, only the layer extrusion does (layer_census's own rule)."""
    return kind == PRISM


# ------------------------------------------------------------------------------------------------- small tools
def _face(m: dict, f: int) -> np.ndarray:
    s = int(m["start"][f])
    return np.asarray(m["verts"][s:s + int(m["size"][f])], np.int64)


def split(v: np.ndarray, pts: np.ndarray) -> list[np.ndarray]:
    """A face as triangles on its own points, each facing the way the face did."""
    from meshpipeline.engines.bodyfit.hexcore_block import split_face
    if len(v) == 4:
        # the shorter diagonal: two better triangles on a warped square (a prism side bent round the body)
        d02 = np.linalg.norm(pts[v[0]] - pts[v[2]])
        d13 = np.linalg.norm(pts[v[1]] - pts[v[3]])
        return [v[[0, 1, 2]], v[[0, 2, 3]]] if d02 <= d13 else [v[[0, 1, 3]], v[[1, 2, 3]]]
    return split_face(v, pts)


def _key(tri: np.ndarray) -> tuple[int, int, int]:
    a, b, c = sorted(int(x) for x in tri)
    return a, b, c


def edge_size(m: dict, cells: np.ndarray) -> np.ndarray:
    """Each given cell's mean face-edge length (metres), the size it has."""
    own, nei, size, start, verts, P = m["owner"], m["neighbour"], m["size"], m["start"], m["verts"], m["points"]
    want = np.zeros(m["n_cells"], bool)
    want[cells] = True
    ni = len(nei)
    tot = np.zeros(m["n_cells"])
    cnt = np.zeros(m["n_cells"])
    fs = np.flatnonzero(want[own] | np.r_[want[nei], np.zeros(len(own) - ni, bool)])
    for f in fs.tolist():
        v = verts[start[f]:start[f] + size[f]]
        e = np.linalg.norm(P[np.roll(v, -1)] - P[v], axis=1).mean()
        for c in (own[f], nei[f] if f < ni else -1):
            if c >= 0 and want[c]:
                tot[c] += e
                cnt[c] += 1
    return tot[cells] / np.maximum(cnt[cells], 1)


# ------------------------------------------------------------------------------------------------- the hole
def hole(m: dict, area: np.ndarray, patches: list[dict]) -> dict:
    """The hole the area leaves: its triangles (point numbers of `m`, facing out of the hole... into the kept side),
    and for each triangle where it came from (an interface face with its kept cell, or a boundary face's patch)."""
    own, nei, P = m["owner"], m["neighbour"], m["points"]
    ni = len(nei)
    tris: list[np.ndarray] = []
    src: list[tuple[str, int, int]] = []      # ("in", kept cell, flip) | ("patch", patch index, 0)
    io = area[own[:ni]]
    inn = area[nei]
    for f in np.flatnonzero(io ^ inn).tolist():
        kept_is_owner = not io[f]
        kept = int(own[f]) if kept_is_owner else int(nei[f])
        for t in split(_face(m, f), P):
            # stored facing out of the kept cell: the kept cell owns these faces (its number is lower than any tet's)
            tris.append(t if kept_is_owner else t[::-1])
            src.append(("in", kept, 0))
    for pi, p in enumerate(patches):
        fs = np.arange(p["startFace"], p["startFace"] + p["nFaces"])
        for f in fs[area[own[fs]]].tolist():
            for t in split(_face(m, f), P):
                tris.append(t)                   # out of the domain, as it was
                src.append(("patch", pi, 0))
    T = np.asarray(tris, np.int64).reshape(-1, 3)
    return {"tris": T, "src": src}


def shells(T: np.ndarray) -> list[np.ndarray]:
    """The hole's closed shells (rows of T), the outer one first (the largest box)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    n = len(T)
    if not n:
        return []
    e = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    owner = np.tile(np.arange(n), 3)
    order = np.lexsort((e[:, 1], e[:, 0]))
    e, owner = e[order], owner[order]
    same = np.all(e[1:] == e[:-1], axis=1)
    a, b = owner[:-1][same], owner[1:][same]
    g = coo_matrix((np.ones(len(a)), (a, b)), shape=(n, n))
    k, lab = connected_components(g, directed=False)
    return [np.flatnonzero(lab == i) for i in range(k)]


def pinched_points(T: np.ndarray) -> np.ndarray:
    """The points where the hole's surface touches itself: an edge shared by more than two of its triangles (or by
    one), or a point whose triangles do not make one fan round it. gmsh cannot fill a hole pinched there."""
    if not len(T):
        return np.zeros(0, np.int64)
    e = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    u, c = np.unique(e, axis=0, return_counts=True)
    bad = set(u[c != 2].ravel().tolist())
    # one fan round each point: the opposite edges of its triangles make one closed loop
    from collections import defaultdict
    link: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for a, b, cc in T.tolist():
        link[a].append((b, cc))
        link[b].append((cc, a))
        link[cc].append((a, b))
    for p, edges in link.items():
        if p in bad:
            continue
        nb: dict[int, list[int]] = defaultdict(list)
        for x, y in edges:
            nb[x].append(y)
            nb[y].append(x)
        if any(len(v) != 2 for v in nb.values()):
            bad.add(p)
            continue
        start = edges[0][0]
        seen, prev, cur = {start}, None, start
        while True:
            nxt = nb[cur][0] if nb[cur][0] != prev else nb[cur][1]
            if nxt == start or nxt in seen:
                break
            seen.add(nxt)
            prev, cur = cur, nxt
        if len(seen) != len(nb):
            bad.add(p)
    return np.array(sorted(bad), np.int64)


#: the area is made regular in at most this many rounds
REGULAR_ROUNDS = 12


def regular_area(m: dict, area: np.ndarray, frozen: np.ndarray, patches: list[dict]) -> tuple[np.ndarray, dict]:
    """The area with its pinches taken out: the free cells (not `frozen`, the layers) round a pinched point join it;
    where only frozen cells are there, the area's own cells round it leave it. Returns (area, record)."""
    from meshpipeline.engines.bodyfit.hexcore_block import point_cells
    cells, ptr = point_cells(m)
    area = area.copy()
    added = dropped = 0
    for rnd in range(REGULAR_ROUNDS):
        H = hole(m, area, patches)
        bad = pinched_points(H["tris"])
        if not len(bad):
            return area, {"rounds": rnd, "cells_added": added, "cells_dropped": dropped}
        round_cells = np.unique(np.concatenate([cells[ptr[p]:ptr[p + 1]] for p in bad.tolist()]))
        free = round_cells[~area[round_cells] & ~frozen[round_cells]]
        if len(free):
            area[free] = True
            added += len(free)
        else:
            mine = round_cells[area[round_cells]]
            area[mine] = False
            dropped += len(mine)
    H = hole(m, area, patches)
    return area, {"rounds": REGULAR_ROUNDS, "cells_added": added, "cells_dropped": dropped,
                  "pinched_left": int(len(pinched_points(H["tris"])))}


def closed(T: np.ndarray) -> bool:
    """Every edge of the hole's surface shared by exactly two of its triangles."""
    e = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    _, c = np.unique(e, axis=0, return_counts=True)
    return bool(len(c)) and bool(np.all(c == 2))


# ------------------------------------------------------------------------------------------------- the refill
def fill(P_m: np.ndarray, T: np.ndarray, size_at, *, optimise: bool = True, threads: int = 1,
         algorithm: int = 1) -> dict:
    """Tetrahedra filling the closed surface T (point numbers into P_m, metres), adding no point on it. size_at(xyz
    in mm, (n, 3)) -> size in mm. Returns {"points_mm": new inner points, "tets": (k, 4) with numbers < len(P_m) for
    surface points and len(P_m) + i for the i-th new point} or raises with the reason."""
    import gmsh
    used = np.unique(T)
    X = P_m[used] * 1000.0
    groups = shells(T)
    groups.sort(key=lambda g: -float(np.ptp(X[np.searchsorted(used, np.unique(T[g]))], axis=0).prod()))
    started = not gmsh.isInitialized()
    if not started:
        gmsh.finalize()
    gmsh.initialize(["-noenv"], interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", max(1, int(threads)))
        gmsh.model.add("local_rework")
        tags = used + 1
        loops = []
        for i, g in enumerate(groups):
            s = gmsh.model.addDiscreteEntity(2)
            if i == 0:
                gmsh.model.mesh.addNodes(2, s, tags.tolist(), X.ravel().tolist())
            gmsh.model.mesh.addElementsByType(s, 2, [], (T[g] + 1).ravel().tolist())
            loops.append(gmsh.model.geo.addSurfaceLoop([s]))
        gmsh.model.geo.addVolume(loops)
        gmsh.model.geo.synchronize()
        gmsh.option.setNumber("Mesh.Algorithm3D", int(algorithm))
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)

        def cb(dim, tag, x, y, z, lc):
            return float(size_at(np.array([[x, y, z]]))[0])

        gmsh.model.mesh.setSizeCallback(cb)
        gmsh.model.mesh.generate(3)
        if optimise:
            gmsh.model.mesh.optimize("")
            gmsh.model.mesh.optimize("Netgen")
        ntag, xyz, _ = gmsh.model.mesh.getNodes()
        ntag = np.asarray(ntag, np.int64)
        xyz = np.asarray(xyz, float).reshape(-1, 3)
        _, etag, enodes = gmsh.model.mesh.getElements(3)
        tets_t = np.concatenate([np.asarray(n, np.int64) for n in enodes]) if len(enodes) else np.zeros(0, np.int64)
        types = gmsh.model.mesh.getElementTypes(3)
        if any(int(t) != 4 for t in types):
            raise RuntimeError("the fill made cells other than tetrahedra")
        tets_t = tets_t.reshape(-1, 4)
        # the hole's points found again by where they are (the optimiser may renumber nodes): each must be exactly
        # where it was; every other node is a new inner point, and none may lie on the hole's surface
        from scipy.spatial import cKDTree
        tol = 1e-9 * max(1.0, float(np.abs(X).max()))
        d, j = cKDTree(xyz).query(X, k=1)
        if np.any(d > tol):
            raise RuntimeError(f"the fill moved {int((d > tol).sum())} point(s) of the hole's surface, up to "
                               f"{float(d.max()):.3g} mm")
        if len(np.unique(j)) != len(j):
            raise RuntimeError("two of the hole's points fell on one node of the fill")
        on_surf = set()
        for _dim, stag in gmsh.model.getEntities(2):
            on_surf.update(np.asarray(gmsh.model.mesh.getNodes(2, stag, includeBoundary=True)[0], np.int64).tolist())
        surf_tags = set(ntag[j].tolist())
        if on_surf - surf_tags:
            raise RuntimeError(f"the fill added {len(on_surf - surf_tags)} point(s) on the hole's surface")
        new = np.ones(len(ntag), bool)
        new[j] = False
        num = {int(ntag[k]): int(u) for k, u in zip(j.tolist(), used.tolist(), strict=False)}
        num.update({int(t): len(P_m) + i for i, t in enumerate(ntag[new].tolist())})
        tets = np.vectorize(num.__getitem__)(tets_t) if len(tets_t) else np.zeros((0, 4), np.int64)
        return {"points_mm": xyz[new], "tets": np.asarray(tets, np.int64).reshape(-1, 4)}
    finally:
        gmsh.finalize()


def graded_size(T: np.ndarray, P_m: np.ndarray, target_mm: float | None, inner_mm: np.ndarray | None = None,
                inner_size_mm: np.ndarray | None = None, growth: float = GROWTH):
    """size_at(xyz mm): from the hole's edge (its triangles' own edge lengths) to `target_mm` inside, changing by at
    most GROWTH per cell; with no target, the size the area had (the nearest removed cell's size)."""
    from scipy.spatial import cKDTree
    C = P_m[T].mean(axis=1) * 1000.0
    h = np.linalg.norm(P_m[T] - P_m[np.roll(T, -1, axis=1)], axis=2).mean(axis=1) * 1000.0
    edge = cKDTree(C)
    inner = cKDTree(inner_mm) if inner_mm is not None and len(inner_mm) else None

    def size_at(x: np.ndarray) -> np.ndarray:
        d, i = edge.query(x, k=1)
        hb = h[i]
        if target_mm is None:
            if inner is None:
                return hb
            _, j = inner.query(x, k=1)
            want = inner_size_mm[j]
        else:
            want = np.full(len(x), float(target_mm))
        # a geometric ramp: the size grows (or shrinks) by GROWTH per cell walked from the edge
        reach = np.abs(np.log(np.maximum(want, 1e-12) / np.maximum(hb, 1e-12))) / np.log1p(growth)
        cells_out = d / np.maximum(np.minimum(want, hb), 1e-12)
        t = np.clip(cells_out / np.maximum(reach, 1e-9), 0.0, 1.0)
        return hb * (want / hb) ** t

    return size_at


# ------------------------------------------------------------------------------------------------- the stitch
def _tet_volume(P: np.ndarray, t: np.ndarray) -> np.ndarray:
    a, b, c, d = (P[t[:, i]] for i in range(4))
    return np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a) / 6.0


def stitch(m: dict, patches: list[dict], area: np.ndarray, H: dict, F: dict) -> dict:
    """The new polyMesh: the kept cells in their order, then the fill's tetrahedra. Returns {points, verts, start,
    size, owner, neighbour, patches, n_cells, kept_cells}."""
    own, nei, start, size, verts = m["owner"], m["neighbour"], m["start"], m["size"], m["verts"]
    ni = len(nei)
    keep = ~area
    new_id = np.cumsum(keep) - 1
    K = int(keep.sum())
    P = np.vstack([m["points"], np.asarray(F["points_mm"], float).reshape(-1, 3) / 1000.0])
    tets = F["tets"]
    vol = _tet_volume(P, tets)
    if np.any(vol <= 0):
        tets = tets.copy()
        flip = vol < 0
        tets[flip] = tets[flip][:, [0, 2, 1, 3]]
        if np.any(np.abs(vol) <= 0):
            raise RuntimeError("the fill left a flat tetrahedron")
    nt = len(tets)
    # the tets' faces: each kept face is (sorted key) -> tet; a face twice is between two tets
    loc = np.array([[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]])          # outward for a positive tet
    tf = tets[:, loc].reshape(-1, 3)
    tcell = np.repeat(np.arange(nt), 4)
    key = np.sort(tf, axis=1)
    order = np.lexsort((key[:, 2], key[:, 1], key[:, 0]))
    ks = key[order]
    dup = np.all(ks[1:] == ks[:-1], axis=1)
    first = np.r_[True, ~dup]
    groups = np.cumsum(first) - 1
    gsize = np.bincount(groups)
    if gsize.max(initial=1) > 2:
        raise RuntimeError("a face of the fill is shared by more than two tetrahedra")
    # the faces on the hole's surface: one tet each, matched to the hole's triangles
    single = np.flatnonzero(gsize[groups] == 1)
    surf_rows = order[single]
    lookup = {(int(a), int(b), int(c)): int(tcell[r]) for r, (a, b, c) in zip(surf_rows, key[surf_rows], strict=False)}
    hole_T = H["tris"]
    if len(lookup) != len(hole_T):
        raise RuntimeError(f"the fill's outer faces ({len(lookup)}) are not the hole's ({len(hole_T)})")
    rows_v: list[np.ndarray] = []
    rows_o: list[int] = []
    rows_n: list[int] = []
    patch_rows: list[list[tuple[int, np.ndarray]]] = [[] for _ in patches]
    for t, (kind, a, _flip) in zip(hole_T, H["src"], strict=False):
        c = lookup.get(_key(t))
        if c is None:
            raise RuntimeError("a triangle of the hole has no tetrahedron on it")
        if kind == "in":
            rows_v.append(t)                       # already facing out of the kept cell
            rows_o.append(int(new_id[a]))
            rows_n.append(K + c)
        else:
            patch_rows[a].append((K + c, t))
    # tet-tet faces
    pair = np.flatnonzero(dup)
    r1, r2 = order[pair], order[pair + 1]
    c1, c2 = tcell[r1], tcell[r2]
    lo = np.minimum(c1, c2)
    hi = np.maximum(c1, c2)
    fv = np.where((c1 == lo)[:, None], tf[r1], tf[r2])  # the lower tet's outward face points to the higher one
    # kept internal faces
    kk = keep[own[:ni]] & keep[nei]
    kept_int = np.flatnonzero(kk)
    # assemble internal faces: kept (as they were), interface, tet-tet
    int_o = np.concatenate([new_id[own[kept_int]], np.asarray(rows_o, np.int64), K + lo])
    int_n = np.concatenate([new_id[nei[kept_int]], np.asarray(rows_n, np.int64), K + hi])
    int_src = ([("old", int(f)) for f in kept_int.tolist()] + [("new", v) for v in rows_v]
               + [("new", v) for v in fv])
    srt = np.lexsort((int_n, int_o))
    out_v: list[np.ndarray] = []
    out_o: list[int] = []
    out_n: list[int] = []
    for i in srt.tolist():
        s = int_src[i]
        out_v.append(verts[start[s[1]]:start[s[1]] + size[s[1]]] if s[0] == "old" else s[1])
        out_o.append(int(int_o[i]))
        out_n.append(int(int_n[i]))
    new_patches = []
    for pi, p in enumerate(patches):
        s0 = len(out_v)
        fs = np.arange(p["startFace"], p["startFace"] + p["nFaces"])
        for f in fs[keep[own[fs]]].tolist():
            out_v.append(verts[start[f]:start[f] + size[f]])
            out_o.append(int(new_id[own[f]]))
        for c, t in patch_rows[pi]:
            out_v.append(t)
            out_o.append(int(c))
        new_patches.append({**p, "startFace": s0, "nFaces": len(out_v) - s0})
    sz = np.array([len(v) for v in out_v], np.int64)
    V = np.concatenate(out_v).astype(np.int64) if out_v else np.zeros(0, np.int64)
    used = np.unique(V)
    remap = np.full(len(P), -1, np.int64)
    remap[used] = np.arange(len(used))
    return {"points": P[used], "verts": remap[V], "start": np.r_[0, np.cumsum(sz)[:-1]], "size": sz,
            "owner": np.asarray(out_o, np.int64), "neighbour": np.asarray(out_n, np.int64), "patches": new_patches,
            "n_cells": K + nt, "kept_cells": K, "n_internal": len(out_n), "point_of_old": remap[:len(m["points"])]}


def write(pm: Path, M: dict) -> None:
    """The stitched mesh into pm as ascii, the points to full precision (the kept points are the same numbers)."""
    from meshpipeline.engines.bodyfit.hexcore_block import _HDR, write_boundary
    pm = Path(pm)
    for x in ("points", "faces", "owner", "neighbour", *STALE):
        for ext in ("", ".gz"):
            p = pm / f"{x}{ext}"
            if p.is_dir():
                import shutil
                shutil.rmtree(p)
            else:
                p.unlink(missing_ok=True)
    loc = 'location "constant/polyMesh"; '
    with (pm / "points").open("w") as fh:
        fh.write(_HDR.format(cls="vectorField", extra=loc, obj="points"))
        fh.write(f"{len(M['points'])}\n(\n")
        fh.write("\n".join(f"({x!r} {y!r} {z!r})" for x, y, z in M["points"].tolist()))
        fh.write("\n)\n")
    with (pm / "faces").open("w") as fh:
        fh.write(_HDR.format(cls="faceList", extra=loc, obj="faces"))
        fh.write(f"{len(M['size'])}\n(\n")
        V, S, Z = M["verts"], M["start"], M["size"]
        fh.write("\n".join(f"{z}({' '.join(map(str, V[s:s + z].tolist()))})" for s, z in zip(S.tolist(), Z.tolist(),
                                                                                             strict=False)))
        fh.write("\n)\n")
    note = (f'note "nPoints:{len(M["points"])} nCells:{M["n_cells"]} nFaces:{len(M["size"])} '
            f'nInternalFaces:{M["n_internal"]}"; ')
    for name, vals in (("owner", M["owner"]), ("neighbour", M["neighbour"])):
        with (pm / name).open("w") as fh:
            fh.write(_HDR.format(cls="labelList", extra=note + loc, obj=name))
            fh.write(f"{len(vals)}\n(\n" + "\n".join(map(str, vals.tolist())) + "\n)\n")
    write_boundary(pm, M["patches"])


# ------------------------------------------------------------------------------------------------- the check
def cell_signatures(m: dict, cells: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Each cell's sorted point coordinates hashed (one number per cell) and its volume: two cells with the same
    signature and volume are the same cell."""
    from meshpipeline.engines import cfd_cell_measures as CM
    own, nei, size, verts, P = m["owner"], m["neighbour"], m["size"].astype(np.int64), m["verts"], m["points"]
    ni = len(nei)
    fcell = np.repeat(own, size)
    ncell = np.repeat(nei, size[:ni])
    pts = verts.astype(np.int64)
    c = np.concatenate([fcell, ncell])
    p = np.concatenate([pts, pts[:int(size[:ni].sum())]])
    cp = np.unique(np.stack([c, p], axis=1), axis=0)
    # a hash of each cell's point coordinates, independent of point numbering and order
    xyz = P[cp[:, 1]]
    h = (np.sin(xyz[:, 0] * 12.9898e3) * 43758.5453 + np.sin(xyz[:, 1] * 78.233e3) * 24634.6345
         + np.sin(xyz[:, 2] * 37.719e3) * 12345.6789)
    sig = np.bincount(cp[:, 0], weights=h, minlength=m["n_cells"])
    npt = np.bincount(cp[:, 0], minlength=m["n_cells"])
    vol, _ = CM.volumes_and_centres(m)
    sig = sig + 1e3 * npt
    return (sig, vol) if cells is None else (sig[cells], vol[cells])


def outside_same(before: dict, area: np.ndarray, after: dict) -> dict:
    """Every kept cell is the same cell: same point coordinates (signature), same volume, in the same order."""
    kept = np.flatnonzero(~area)
    s0, v0 = cell_signatures(before, kept)
    s1, v1 = cell_signatures(after, np.arange(len(kept)))
    same_pts = np.isclose(s0, s1, rtol=0, atol=1e-9 * np.maximum(1.0, np.abs(s0)))
    same_vol = np.isclose(v0, v1, rtol=1e-9, atol=1e-30)
    # the kept points are the same numbers
    pts_same = True
    if "point_of_old" in after:
        po = after["point_of_old"]
        ok = po >= 0
        pts_same = bool(np.array_equal(before["points"][ok], after["points"][po[ok]]))
    return {"kept_cells_before": int(len(kept)), "kept_cells_after": int(len(kept)),
            "cells_changed_outside": int((~(same_pts & same_vol)).sum()), "kept_points_identical": pts_same}


# ------------------------------------------------------------------------------------------------- the rework
def rework(case_dir, where: dict, tool: str, args: dict | None = None, *, wall_points_mm: np.ndarray | None = None,
           reach_mm: float | None = None, limit_deg: float = 65.0, threads: int = 1) -> dict:
    """LAD-cfd-tmp96 on case_dir/constant/polyMesh. tool: "remesh_size" (args size_mm, or factor x the size it has)
    or "improve_quality" (the size it has, better shapes: the area's inner points moved first, then the fill redone
    where faces stay past limit_deg). Never raises; the mesh is written only when the rework finished. Returns the
    record: rule, tool, ok, why, area (cells, layer cells kept, box_mm), before/after (cells, worst non-orthogonality
    in the area and overall), outside (the identity check), seconds."""
    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engines.bodyfit import band_mend as BM
    from meshpipeline.engines.bodyfit.hexcore_block import read_boundary
    t0 = time.monotonic()
    args = dict(args or {})
    rec: dict[str, Any] = {"rule": RULE, "tool": tool, "where": where, "ok": False, "changed": False}
    pm = Path(case_dir) / "constant" / "polyMesh"
    try:
        m = CM.read(case_dir)
        if m is None:
            rec["why"] = "the mesh could not be read"
            return rec
        patches = read_boundary(pm)
        points0 = m["points"].copy()
        kind = CM.kind_of_cells(m)
        vol, cc = CM.volumes_and_centres(m)
        picked = area_cells(m, where, cc=cc, wall_points_mm=wall_points_mm, reach_mm=reach_mm)
        layers = layer_cells(kind)
        area = picked & ~layers
        rec["area"] = {"cells_picked": int(picked.sum()), "layer_cells_kept": int((picked & layers).sum()),
                       "cells_redone": int(area.sum())}
        if not area.any():
            rec["why"] = ("the area holds no cell to redo" if not picked.any()
                          else "the area holds only layer cells (the layers tool redoes those)")
            return rec
        area, reg = regular_area(m, area, layers, patches)
        rec["area"]["regular"] = reg
        rec["area"]["cells_redone"] = int(area.sum())
        if reg.get("pinched_left") or not area.any():
            rec["why"] = "the area touches itself at points no cell round them could take out"
            return rec
        no0 = BM.face_non_ortho(m, m["points"], cc)
        touch = _faces_of(m, area)
        rec["before"] = {"cells": int(m["n_cells"]), "area_worst_non_ortho": round(float(no0[touch].max()), 3),
                         "worst_non_ortho": round(float(no0.max()), 3), "area_size_mm": round(float(
                             np.median(edge_size(m, np.flatnonzero(area)))) * 1000.0, 4)}
        lo = cc[picked].min(axis=0) * 1000.0
        hi = cc[picked].max(axis=0) * 1000.0
        rec["area"]["box_mm"] = [round(float(x), 3) for x in (*lo, *hi)]
        if tool == "improve_quality":
            # 1. the area's inner points moved (every cell outside the area pinned: marked as a cube)
            k2 = kind.copy()
            k2[~area] = HEX
            only = np.zeros(len(m["neighbour"]), bool)
            only[touch] = True
            t1 = time.monotonic()
            if int((no0[touch] > float(limit_deg)).sum()) <= MEND_FACES_MAX:
                X, r = BM.mend_points(m, float(limit_deg), kind=k2, faces=only)
            else:
                X, r = m["points"], {"changed": False, "points_moved": 0,
                                     "why": f"more than {MEND_FACES_MAX} faces past the limit: the area is filled again"}
            rec["moves"] = {k: r.get(k) for k in ("faces_over_before", "faces_over_after", "max_before", "max_after",
                                                  "points_moved", "why") if r.get(k) is not None}
            rec["moves"]["seconds"] = round(time.monotonic() - t1, 2)
            if r.get("changed"):
                m = {**m, "points": X}
                vol, cc = CM.volumes_and_centres(m)
            no1 = BM.face_non_ortho(m, m["points"], cc)
            if float(no1[touch].max()) <= float(limit_deg):
                if r.get("changed"):
                    BM.write_points(pm, X, np.any(X != points0, axis=1))
                rec.update(ok=True, changed=bool(r.get("changed")), how="points moved")
                rec["after"] = {"cells": int(m["n_cells"]), "area_worst_non_ortho": round(float(no1[touch].max()), 3),
                                "worst_non_ortho": round(float(no1.max()), 3)}
                rec["outside"] = {"cells_changed_outside": 0, "kept_points_identical": True,
                                  "kept_cells_before": int((~area).sum()), "kept_cells_after": int((~area).sum())}
                return rec
            target = None
        elif tool == "remesh_size":
            have = float(np.median(edge_size(m, np.flatnonzero(area)))) * 1000.0
            if args.get("size_mm"):
                target = float(args["size_mm"])
            elif args.get("factor"):
                target = have * float(args["factor"])
            else:
                rec["why"] = "remesh_size needs size_mm or factor"
                return rec
            rec["target_mm"] = round(target, 4)
        else:
            rec["why"] = f"{tool!r} is not a hex core rework tool here (remesh_size, improve_quality)"
            return rec
        H = hole(m, area, patches)
        if not closed(H["tris"]):
            rec["why"] = "the hole's surface is not closed (the area cuts a cell the reader could not place)"
            return rec
        inner = cc[area] * 1000.0
        inner_size = edge_size(m, np.flatnonzero(area)) * 1000.0
        aim = min(float(limit_deg), max(float(rec["before"]["area_worst_non_ortho"]), TET_FLOOR_DEG))
        rec["aim_non_ortho"] = round(aim, 3)
        best = None
        for growth, algo in FILL_TRIES:
            t1 = time.monotonic()
            size_at = graded_size(H["tris"], m["points"], target, inner, inner_size, growth=growth)
            try:
                F = fill(m["points"], H["tris"], size_at, optimise=True, threads=threads, algorithm=algo)
                M = stitch(m, patches, area, H, F)
            except Exception as exc:  # noqa: BLE001 - the other fill is tried; both failing is said
                rec.setdefault("fills", []).append({"growth": growth, "algorithm": algo,
                                                    "why": f"{type(exc).__name__}: {exc}"[:200]})
                continue
            mm = {"points": M["points"], "verts": M["verts"], "start": M["start"], "size": M["size"],
                  "owner": M["owner"], "neighbour": M["neighbour"][:M["n_internal"]], "n_cells": M["n_cells"]}
            new_cells = np.zeros(mm["n_cells"], bool)
            new_cells[M["kept_cells"]:] = True
            # the fill's own inner points moved where a face is past the aim (every kept cell pinned)
            k3 = np.full(mm["n_cells"], HEX, np.int64)
            k3[new_cells] = TET
            only3 = np.zeros(len(mm["neighbour"]), bool)
            only3[_faces_of(mm, new_cells)] = True
            _v0, c0 = CM.volumes_and_centres(mm)
            over = int((BM.face_non_ortho(mm, mm["points"], c0)[only3] > aim).sum())
            X3, r3 = (BM.mend_points(mm, aim, kind=k3, faces=only3) if 0 < over <= MEND_FACES_MAX
                      else (mm["points"], {"changed": False, "points_moved": 0}))
            if r3.get("changed"):
                M["points"] = mm["points"] = X3
            _v, c3 = CM.volumes_and_centres(mm)
            w = float(BM.face_non_ortho(mm, mm["points"], c3)[_faces_of(mm, new_cells)].max())
            rec.setdefault("fills", []).append({"growth": growth, "algorithm": algo, "area_worst_non_ortho": round(w, 3),
                                                "points_moved": r3.get("points_moved", 0),
                                                "seconds": round(time.monotonic() - t1, 2)})
            if best is None or w < best[0]:
                best = (w, M, mm)
            if w <= aim:
                break
        if best is None:
            rec["why"] = "no fill could fill the hole: " + "; ".join(f["why"] for f in rec["fills"])
            return rec
        _w, M, mm = best
        vol1, cc1 = CM.volumes_and_centres(mm)
        if np.any(vol1 <= 0):
            rec["why"] = "the stitched mesh has a cell turned inside out"
            return rec
        no1 = BM.face_non_ortho(mm, mm["points"], cc1)
        new_cells = np.zeros(mm["n_cells"], bool)
        new_cells[M["kept_cells"]:] = True
        touch1 = _faces_of(mm, new_cells)
        rec["after"] = {"cells": int(mm["n_cells"]), "area_cells": int(new_cells.sum()),
                        "area_worst_non_ortho": round(float(no1[touch1].max()), 3),
                        "worst_non_ortho": round(float(no1.max()), 3),
                        "area_size_mm": round(float(np.median(edge_size(mm, np.flatnonzero(new_cells)))) * 1000.0, 4)}
        rec["outside"] = outside_same(m, area, {**mm, "point_of_old": M["point_of_old"]})
        if rec["outside"]["cells_changed_outside"] or not rec["outside"]["kept_points_identical"]:
            rec["why"] = "a cell outside the area changed: not written"
            return rec
        write(pm, M)
        rec.update(ok=True, changed=True, how="area cut and filled again")
        return rec
    except Exception as exc:  # noqa: BLE001 - local fix, never fatal: the mesh stays exactly as it was
        logger.warning("local rework: not applied", exc_info=True)
        rec.update(ok=False, changed=False, why=f"{type(exc).__name__}: {str(exc)[:300]}")
        return rec
    finally:
        rec["seconds"] = round(time.monotonic() - t0, 2)


def _faces_of(m: dict, cells: np.ndarray) -> np.ndarray:
    """The internal faces of the given cells (bool per cell in, face numbers out): the faces non-orthogonality is
    measured on."""
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    return np.flatnonzero(cells[own[:ni]] | cells[nei])
