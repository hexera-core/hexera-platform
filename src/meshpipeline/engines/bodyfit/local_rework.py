# Responsibility: LAD-cfd-tmp96 - redo ONE area of a built CAD-fitted (hex core) mesh and keep every cell outside it
# exactly as it was: the area's cells cut out, the faces round the hole kept on their own points (a square or polygon
# face of an outside cell split into triangles in its own plane), the hole filled again with tetrahedra at the size asked
# (or at the size it had, better shaped), and the new cells stitched to the old ones.
# Owns: which cells make the area (a box, a ball, or the cells near given wall points; a layer cell takes its whole
# column), the cut, the hole's surface, the refill (gmsh, inside the hole only), the stitch, the polyMesh written back,
# and the check that every outside cell is the same cell (its points, volume and centre).
# Also owns the layers redone in an area (`rework_layers`: the stacks there grown again, the columns at the area's edge
# kept point for point and the new stack nested into them) and a build's reworks run in a row (`run_reworks`, called
# by the hex core's runner where OpenFOAM is: each rework checked with checkMesh and undone when the check finds a new
# error, then the mesh's quality record written as a build writes it).
# Boundaries: works on the built polyMesh alone (any layer route, any part); decides nothing about keeping the result
# - the engineer's keep/undo does (engineer/session.py _keep_or_undo). Never raises from `rework`, `rework_layers` or
# `run_reworks`: a rework that cannot finish leaves the mesh exactly as it was and says why; one that would leave the
# area worse than it was and past the limit is not written.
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
5. THE LAYERS (`rework_layers`). The stacks on the area's wall come out with the fill over them. A wall point whose
   stack touches a kept cell keeps its stack point for point; the first row in holds the old levels as the asked
   count turns them (old layers split, or old levels left out), so each cell beside the edge is a whole old prism
   with extra points on one side, never a sliver; inside, the asked stack. The fill over the new layer top is redone.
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
#: the fills tried stop here once the best is under the limit, though short of the area's old worst (the rest cost a
#: whole stitch each - lab wing: six tries took 74 s for 1,222 cells)
ENOUGH_TRIES = 2
#: ... and stop once the last two fills did not beat the best before them by a fifth of a degree (lab: a refused
#: leading-edge area ran all six fills for 199 s, its best the first)
STALE_TRIES, STALE_DEG = 2, 0.2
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
        # the shorter diagonal: two better triangles on a warped square (a prism side bent round the body); never
        # a flat one (a triangle that took a point in the middle of a side: lab Ahmed nose, gmsh stopped on them)
        d02 = np.linalg.norm(pts[v[0]] - pts[v[2]])
        d13 = np.linalg.norm(pts[v[1]] - pts[v[3]])
        a = [v[[0, 1, 2]], v[[0, 2, 3]]]
        b = [v[[0, 1, 3]], v[[1, 2, 3]]]
        first, second = (a, b) if d02 <= d13 else (b, a)
        return second if _flat(first, pts) and not _flat(second, pts) else first
    return split_face(v, pts)


#: a triangle this flat (twice its area over its longest side squared) is a point on a straight side, not a face
FLAT_TRIANGLE = 1e-6


def _flat(tris: list[np.ndarray], pts: np.ndarray) -> bool:
    for t in tris:
        x = pts[t]
        e = max(float(np.dot(x[i] - x[i - 1], x[i] - x[i - 1])) for i in range(3))
        if e <= 0 or float(np.linalg.norm(np.cross(x[1] - x[0], x[2] - x[0]))) < FLAT_TRIANGLE * e:
            return True
    return False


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


def coherent(T: np.ndarray) -> np.ndarray:
    """T with triangles turned so that each closed shell is oriented one way (neighbours cross their shared edge in
    opposite directions)."""
    from collections import deque
    T = np.array(T, np.int64, copy=True)
    by_edge: dict[tuple[int, int], list[int]] = {}
    for i, (a, b, c) in enumerate(T.tolist()):
        for x, y in ((a, b), (b, c), (c, a)):
            by_edge.setdefault((min(x, y), max(x, y)), []).append(i)
    seen = np.zeros(len(T), bool)
    for s in range(len(T)):
        if seen[s]:
            continue
        seen[s] = True
        todo = deque([s])
        while todo:
            i = todo.popleft()
            a, b, c = T[i].tolist()
            for x, y in ((a, b), (b, c), (c, a)):
                for j in by_edge[(min(x, y), max(x, y))]:
                    if j == i or seen[j]:
                        continue
                    u, v, w = T[j].tolist()
                    if (x, y) in ((u, v), (v, w), (w, u)):      # crosses the edge the same way: turned
                        T[j] = T[j][::-1]
                    seen[j] = True
                    todo.append(j)
    return T


def winding(p: np.ndarray, X: np.ndarray, T: np.ndarray) -> float:
    """The winding number of the coherently oriented closed shell T (points X) round p: +-1 inside, 0 outside."""
    a, b, c = X[T[:, 0]] - p, X[T[:, 1]] - p, X[T[:, 2]] - p
    la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
    num = np.einsum("ij,ij->i", a, np.cross(b, c))
    den = la * lb * lc + np.einsum("ij,ij->i", a, b) * lc + np.einsum("ij,ij->i", b, c) * la \
        + np.einsum("ij,ij->i", c, a) * lb
    return float(np.sum(2.0 * np.arctan2(num, den)) / (4.0 * np.pi))


def regions_of(X: np.ndarray, T: np.ndarray) -> list[tuple[np.ndarray, list[np.ndarray]]]:
    """The hole's regions: (outer shell, [shells nested in it]) as rows of T. A shell inside an even number of the
    others bounds a region; one inside an odd number is a cavity of the innermost shell holding it."""
    S = shells(T)
    if len(S) == 1:
        return [(S[0], [])]
    TC = coherent(T)
    inside = [[j for j in range(len(S)) if j != i and abs(winding(X[T[S[i][0], 0]], X, TC[S[j]])) > 0.5]
              for i in range(len(S))]
    depth = [len(v) for v in inside]
    out = {i: [] for i in range(len(S)) if depth[i] % 2 == 0}
    for i in range(len(S)):
        if depth[i] % 2:
            holder = max((j for j in inside[i] if depth[j] == depth[i] - 1), key=lambda j: depth[j], default=None)
            if holder is None or holder not in out:
                raise RuntimeError("the hole's shells nest in a way the fill cannot read")
            out[holder].append(S[i])
    return [(S[i], cav) for i, cav in out.items()]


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
#: a fill's stall guard: gmsh's 3D mesher can loop for good on a hole's surface (r3 missile_obj: one fill of a layer
#: rework ran 2 h 49 min at full CPU and the run never ended). A fill runs in a child process; past this limit (a
#: local fill takes seconds) the child is stopped and the fill fails like any other - the next fill is tried, and a
#: rework none of them fills leaves its area as it was
FILL_LIMIT_S = 300.0
FILL_S_PER_TRIANGLE = 2e-3


def fill(P_m: np.ndarray, T: np.ndarray, size_at, *, optimise: bool = True, threads: int = 1,
         algorithm: int = 1, limit_s: float | None = None) -> dict:
    """_fill_here in a forked child under FILL_LIMIT_S (+ FILL_S_PER_TRIANGLE a triangle of T): its result, or
    RuntimeError with its reason or the stall. In-process where fork is not offered."""
    import multiprocessing as mp
    try:
        ctx = mp.get_context("fork")
    except ValueError:
        return _fill_here(P_m, T, size_at, optimise=optimise, threads=threads, algorithm=algorithm)
    limit = float(limit_s) if limit_s is not None else FILL_LIMIT_S + FILL_S_PER_TRIANGLE * len(T)
    recv, send = ctx.Pipe(duplex=False)

    def child() -> None:
        try:
            send.send(("ok", _fill_here(P_m, T, size_at, optimise=optimise, threads=threads, algorithm=algorithm)))
        except BaseException as exc:  # noqa: BLE001 - every stop goes back to the parent as the fill's reason
            send.send(("error", f"{type(exc).__name__}: {exc}"[:400]))
        finally:
            send.close()

    proc = ctx.Process(target=child, daemon=True)
    proc.start()
    send.close()
    try:
        if not recv.poll(limit):
            raise RuntimeError(f"gmsh did not finish the fill within {limit:.0f} s")
        try:
            kind, got = recv.recv()
        except EOFError:
            raise RuntimeError(f"the fill's process stopped (exit {proc.exitcode})") from None
    finally:
        recv.close()
        if proc.is_alive():
            proc.kill()
        proc.join(10)
        # as the fill in this process always did: gmsh is left finalized here (its model state gone), so the caller's
        # next gmsh step starts from nothing as before
        import gmsh
        if gmsh.isInitialized():
            gmsh.finalize()
    if kind != "ok":
        raise RuntimeError(got)
    return got


def _fill_here(P_m: np.ndarray, T: np.ndarray, size_at, *, optimise: bool = True, threads: int = 1,
               algorithm: int = 1) -> dict:
    """Tetrahedra filling the closed surface T (point numbers into P_m, metres), adding no point on it. size_at(xyz
    in mm, (n, 3)) -> size in mm. Returns {"points_mm": new inner points, "tets": (k, 4) with numbers < len(P_m) for
    surface points and len(P_m) + i for the i-th new point} or raises with the reason."""
    import gmsh
    used = np.unique(T)
    X = P_m[used] * 1000.0
    vols = regions_of(P_m * 1000.0, T)
    started = not gmsh.isInitialized()
    if not started:
        gmsh.finalize()
    gmsh.initialize(["-noenv"], interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", max(1, int(threads)))
        gmsh.model.add("local_rework")
        tags = used + 1
        first = True
        for outer, cavities in vols:
            # one volume per region of the hole: its outer shell and the shells nested in it as cavities (a ball
            # reaching both sides of a thin wing leaves two regions; one round a whole small body leaves a cavity)
            loops = []
            for g in (outer, *cavities):
                s = gmsh.model.addDiscreteEntity(2)
                if first:
                    gmsh.model.mesh.addNodes(2, s, tags.tolist(), X.ravel().tolist())
                    first = False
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
        if not len(tets_t):
            raise RuntimeError("the fill made no cells")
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
def cell_signatures(m: dict, cells: np.ndarray | None = None, vol: np.ndarray | None = None,
                    points: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Each cell's sorted point coordinates hashed (one number per cell) and its volume: two cells with the same
    signature and volume are the same cell. `points` (bool per point): only those points counted (a cell that took
    a point in the middle of a side still has the same signature over the points it had)."""
    from meshpipeline.engines import cfd_cell_measures as CM
    own, nei, size, verts, P = m["owner"], m["neighbour"], m["size"].astype(np.int64), m["verts"], m["points"]
    ni = len(nei)
    fcell = np.repeat(own, size)
    ncell = np.repeat(nei, size[:ni])
    pts = verts.astype(np.int64)
    c = np.concatenate([fcell, ncell])
    p = np.concatenate([pts, pts[:int(size[:ni].sum())]])
    npts = np.int64(len(P))
    key = np.unique(c.astype(np.int64) * npts + p)    # each (cell, point) once
    cp0, cp1 = key // npts, key % npts
    if points is not None:
        cp0, cp1 = cp0[points[cp1]], cp1[points[cp1]]
    # a hash of each cell's point coordinates, independent of point numbering and order
    xyz = P[cp1]
    h = (np.sin(xyz[:, 0] * 12.9898e3) * 43758.5453 + np.sin(xyz[:, 1] * 78.233e3) * 24634.6345
         + np.sin(xyz[:, 2] * 37.719e3) * 12345.6789)
    sig = np.bincount(cp0, weights=h, minlength=m["n_cells"])
    npt = np.bincount(cp0, minlength=m["n_cells"])
    if vol is None:
        vol, _ = CM.volumes_and_centres(m)
    sig = sig + 1e3 * npt
    return (sig, vol) if cells is None else (sig[cells], vol[cells])


def _worse(rec: dict, limit_deg: float) -> bool:
    """True (and the record says why) when the area would come out worse than it was and past the limit: such a
    rework is not written, so the mesh stays as it was."""
    a, b = float(rec["after"]["area_worst_non_ortho"]), float(rec["before"]["area_worst_non_ortho"])
    if a > max(b, float(limit_deg)) + 1e-9:
        rec["why"] = (f"the area would come out worse: worst non-orthogonality {a:.1f} degrees against {b:.1f} "
                      f"before (limit {float(limit_deg):.0f}): not written")
        return True
    return False


def outside_same(before: dict, area: np.ndarray, after: dict, vol_before: np.ndarray | None = None) -> dict:
    """Every kept cell is the same cell: same point coordinates (signature), same volume, in the same order. The
    new mesh is measured whole here (the proof); the base's volumes may be passed in."""
    kept = np.flatnonzero(~area)
    s0, v0 = cell_signatures(before, kept, vol_before)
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
                X, r = BM.mend_points(m, float(limit_deg), kind=k2, faces=only, local=True)
            else:
                X, r = m["points"], {"changed": False, "points_moved": 0,
                                     "why": f"more than {MEND_FACES_MAX} faces past the limit: the area is filled again"}
            rec["moves"] = {k: r.get(k) for k in ("faces_over_before", "faces_over_after", "max_before", "max_after",
                                                  "points_moved", "why") if r.get(k) is not None}
            rec["moves"]["seconds"] = round(time.monotonic() - t1, 2)
            no1 = no0
            if r.get("changed"):
                m = {**m, "points": X}
                ct = BM._cells_touching(m, np.flatnonzero(np.any(X != points0, axis=1)))
                v_t, c_t = BM.measure_cells(m, X, ct)
                vol, cc = vol.copy(), cc.copy()
                vol[ct], cc[ct] = v_t[ct], c_t[ct]
                ft = BM._faces_of_cells_global(m, ct)
                ft = ft[ft < len(m["neighbour"])]
                no1 = no0.copy()
                no1[ft] = BM.non_ortho_faces(m, X, cc, ft)
            if float(no1[touch].max()) <= float(limit_deg):
                if r.get("changed"):
                    BM.write_points(pm, X, np.any(X != points0, axis=1))
                else:
                    # nothing past the limit among the faces this tool may touch: why, in words
                    pw = float(no0[_faces_of(m, picked)].max())
                    rec["why"] = (f"its worst face ({pw:.1f} degrees) is inside the wall layers, which this tool keeps "
                                  "as they are; the layers tool redoes them" if pw > float(limit_deg) else
                                  f"its worst face is {float(no0[touch].max()):.1f} degrees, already under the "
                                  f"{float(limit_deg):g} degree limit")
                rec.update(ok=True, changed=bool(r.get("changed")), how="points moved")
                rec["after"] = {"cells": int(m["n_cells"]), "area_worst_non_ortho": round(float(no1[touch].max()), 3),
                                "worst_non_ortho": round(float(no1.max()), 3)}
                rec["outside"] = {"cells_changed_outside": 0, "kept_points_identical": True,
                                  "kept_cells_before": int((~area).sum()), "kept_cells_after": int((~area).sum())}
                rec["views"] = area_views(m, area, no1, cc)
                rec["_made"] = (None, area.copy())          # which cells it changed (no cell renumbered)
                return rec
            # part 6: the fill redoes the cells that are not cubes (the band, the join) and any cube on a face past
            # the limit; the cubes it does not need stay as they are
            area = _shape_area(m, area, layers, no0, limit_deg, patches, rec)
            if not area.any():
                return rec
            target = None
        elif tool == "remesh_size":
            have = float(np.median(edge_size(m, np.flatnonzero(area)))) * 1000.0
            scale = None
            if args.get("size_mm"):
                target = float(args["size_mm"])
            elif args.get("factor"):
                # each spot `factor` x the size it had, so the area keeps its grading (one size for the whole area
                # made a blob: lab missile nose, 9,326 cells -> 294,000 at half the median, 6 mm cells at 1.2 mm)
                scale = float(args["factor"])
                target = None
                rec["factor"] = scale
                rec["median_mm"] = {"had": round(have, 4), "asked": round(have * scale, 4)}
            else:
                rec["why"] = "remesh_size needs size_mm or factor"
                return rec
            if target is not None:
                rec["target_mm"] = round(target, 4)
            if (scale is not None and scale < 1.0) or (target is not None and target < have):
                # LAD-cfd-tmp96 part 6: finer is the hex core made finer there, not a blob of tetrahedra
                return _refine(m, patches, pm, picked, area, layers, vol, cc, no0, rec, scale, target, limit_deg,
                               threads)
        else:
            rec["why"] = f"{tool!r} is not a hex core rework tool here (remesh_size, improve_quality)"
            return rec
        inner = cc[area] * 1000.0
        inner_size = edge_size(m, np.flatnonzero(area)) * 1000.0
        if tool == "remesh_size" and target is None:
            inner_size = inner_size * float(rec["factor"])
        aim = min(float(limit_deg), max(float(rec["before"]["area_worst_non_ortho"]), TET_FLOOR_DEG))
        rec["aim_non_ortho"] = round(aim, 3)
        best = _fill_area(m, patches, area, target, inner, inner_size, aim, limit_deg, threads, vol, cc, rec)
        if best is None:
            return rec
        _w, M, mm, vol1, cc1, ring = best
        if np.any(vol1[ring] <= 0):
            rec["why"] = "the stitched mesh has a cell turned inside out"
            return rec
        new_cells = np.zeros(mm["n_cells"], bool)
        new_cells[M["kept_cells"]:] = True
        touch1 = _faces_of(mm, new_cells)
        no1 = np.zeros(len(mm["neighbour"]))
        no1[touch1] = BM.non_ortho_faces(mm, mm["points"], cc1, touch1)
        rec["after"] = {"cells": int(mm["n_cells"]), "area_cells": int(new_cells.sum()),
                        "area_worst_non_ortho": round(float(no1[touch1].max()), 3),
                        "worst_non_ortho": round(max(float(no1[touch1].max()), _worst_kept(m, area, no0)), 3),
                        "area_size_mm": round(float(np.median(edge_size(mm, np.flatnonzero(new_cells)))) * 1000.0, 4)}
        rec["outside"] = outside_same(m, area, {**mm, "point_of_old": M["point_of_old"]}, vol)
        if rec["outside"]["cells_changed_outside"] or not rec["outside"]["kept_points_identical"]:
            rec["why"] = "a cell outside the area changed: not written"
            return rec
        if _worse(rec, limit_deg):
            return rec
        rec["views"] = area_views(mm, new_cells, no1, cc1)
        write(pm, M)
        rec["_made"] = (area, new_cells)                   # old cells taken out, new cells (kept ones come first)
        rec.update(ok=True, changed=True, how="area cut and filled again")
        return rec
    except Exception as exc:  # noqa: BLE001 - local fix, never fatal: the mesh stays exactly as it was
        logger.warning("local rework: not applied", exc_info=True)
        rec.update(ok=False, changed=False, why=f"{type(exc).__name__}: {str(exc)[:300]}")
        return rec
    finally:
        rec["seconds"] = round(time.monotonic() - t0, 2)


def _fill_area(m: dict, patches: list[dict], area: np.ndarray, target, inner: np.ndarray | None,
               inner_size: np.ndarray | None, aim: float, limit_deg: float, threads: int, vol: np.ndarray,
               cc: np.ndarray, rec: dict, H: dict | None = None, tries: int | None = None):
    """The area's hole filled again with tetrahedra, the fills of FILL_TRIES tried in turn (judged on the measured
    area); returns (worst, stitched mesh, its read form, volumes, centres, the cells measured) of the best, or None
    with rec["why"] saying why. `vol`, `cc`: m's own. `H`: a hole made beforehand (band_hole; `area` then holds no
    cell). `tries`: at most this many of FILL_TRIES."""
    from meshpipeline.engines.bodyfit import band_mend as BM
    if H is None:
        H = hole(m, area, patches)
    if not closed(H["tris"]):
        rec["why"] = "the hole's surface is not closed (the area cuts a cell the reader could not place)"
        return None
    T, P = H["tris"], m["points"]
    lng = np.max([np.einsum("ij,ij->i", P[T[:, i]] - P[T[:, i - 1]], P[T[:, i]] - P[T[:, i - 1]]) for i in range(3)],
                 axis=0)
    twice = np.linalg.norm(np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]]), axis=1)
    if np.any(twice < FLAT_TRIANGLE * lng):
        # gmsh stops the whole process on a flat triangle: never handed one
        rec["why"] = f"the hole's surface has {int((twice < FLAT_TRIANGLE * lng).sum())} flat triangles"
        return None
    best = None
    for growth, algo in FILL_TRIES[:tries]:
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
        fnew = _faces_of(mm, new_cells)
        only3 = np.zeros(len(mm["neighbour"]), bool)
        only3[fnew] = True
        v3, c3, ring = _after(vol, cc, int(M["kept_cells"]), np.flatnonzero(~area), mm, new_cells)
        over = int((BM.non_ortho_faces(mm, mm["points"], c3, fnew) > aim).sum())
        X3, r3 = (BM.mend_points(mm, aim, kind=k3, faces=only3, local=True) if 0 < over <= MEND_FACES_MAX
                  else (mm["points"], {"changed": False, "points_moved": 0}))
        if r3.get("changed"):
            M["points"] = mm["points"] = X3
            v3, c3, ring = _after(vol, cc, int(M["kept_cells"]), np.flatnonzero(~area), mm, new_cells)
        w = float(BM.non_ortho_faces(mm, mm["points"], c3, fnew).max())
        rec.setdefault("fills", []).append({"growth": growth, "algorithm": algo, "area_worst_non_ortho": round(w, 3),
                                            "points_moved": r3.get("points_moved", 0),
                                            "seconds": round(time.monotonic() - t1, 2)})
        if best is None or w < best[0]:
            best = (w, M, mm, v3, c3, ring)
        ws = [f["area_worst_non_ortho"] for f in rec["fills"] if "area_worst_non_ortho" in f]
        if w <= aim or (len(rec["fills"]) >= ENOUGH_TRIES and best[0] <= float(limit_deg)) or _stale(ws):
            break
    if best is None:
        rec["why"] = "no fill could fill the hole: " + "; ".join(f["why"] for f in rec.get("fills") or [])
    return best


# ------------------------------------------------------------------------------------------------- part 6
#: LAD-cfd-tmp96 part 6 (Areen's look bar, 17 Dec): a finer area of a hex core is its cubes cut into eight
#: (engines/bodyfit/cube_split.py), graded in from the area's edge at most 2:1 a step, and the band round the wall (its
#: tetrahedra and the join's cubes) filled again to meet them; at most this many octree steps a rework
CUBE_STEPS_MAX = 3
#: the cells measured round an area's edge for the cells past the limit there (rings by shared points, both sides)
EDGE_RINGS = 2
#: where the band's fill leaves a face past the aim (a spot its own surface pins: lab missile nose tip, 0.1 mm
#: tetrahedra where the layers stop, 87.7 degrees in every fill), the band's old cells round it are kept and the rest
#: filled again, at most this many rounds; KEEP_RINGS rings of old cells round each such spot
BAND_ROUNDS = 3
KEEP_RINGS = 2


def _cell_worst(m: dict, no: np.ndarray) -> np.ndarray:
    """Each cell's worst face non-orthogonality (internal faces)."""
    ni = len(m["neighbour"])
    w = np.zeros(int(m["n_cells"]))
    np.maximum.at(w, m["owner"][:ni], no[:ni])
    np.maximum.at(w, m["neighbour"], no[:ni])
    return w


def edge_measures(m: dict, inside: np.ndarray, size_m: np.ndarray, no: np.ndarray, limit_deg: float) -> dict:
    """Round the edge of `inside` (bool per cell): the largest size ratio of two cells across it (cube-equivalent
    sizes) and the cells past `limit_deg` within EDGE_RINGS rings of it."""
    from meshpipeline.engines.bodyfit import band_mend as BM
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    e = np.flatnonzero(inside[own[:ni]] ^ inside[nei])
    if not len(e):
        return {}
    r = np.maximum(size_m[own[e]] / size_m[nei[e]], size_m[nei[e]] / size_m[own[e]])
    zone = BM.grow_cells(m, np.unique(np.r_[own[e], nei[e]]), EDGE_RINGS - 1)
    w = _cell_worst(m, no)[zone]
    return {"size_ratio_max": round(float(r.max()), 2), "cells_near": int(len(zone)),
            "past_limit": int((w > float(limit_deg)).sum()), "worst": round(float(w.max()), 2)}


def _shape_area(m: dict, area: np.ndarray, layers: np.ndarray, no0: np.ndarray, limit_deg: float,
                patches: list[dict], rec: dict) -> np.ndarray:
    """improve_quality's fill area (part 6): the area's cells that are not cubes, and the cubes on a face past the
    limit; the cubes it does not need are kept."""
    from meshpipeline.engines.bodyfit import cube_split as CS
    loose = CS.triangle_cells(m)
    cand = np.flatnonzero(area & ~loose)
    B = CS.boxes(m, cand)
    cube = np.zeros(int(m["n_cells"]), bool)
    cube[cand[B["ok"]]] = True
    ni = len(m["neighbour"])
    hot = np.zeros(int(m["n_cells"]), bool)
    f = np.flatnonzero(no0[:ni] > float(limit_deg))
    hot[m["owner"][f]] = True
    hot[m["neighbour"][f]] = True
    out = area & (~cube | hot)
    rec["area"]["cubes_kept"] = int((area & ~out).sum())
    if out.any():
        out, reg = regular_area(m, out, layers | ~area, patches)
        rec["area"]["regular_fill"] = reg
    if not out.any():
        rec["why"] = "every cell past the limit there is a cube the fill keeps"
    rec["area"]["cells_redone"] = int(out.sum())
    return out


def open_band(m: dict, patches: list[dict], band: np.ndarray) -> dict:
    """m without the band's cells (bool per cell): every face between a kept cell and a band cell becomes a face of
    one last patch, the band's hole, facing out of the kept cell; the band's own boundary faces (wall, far field) are
    handed back apart, as (patch index, points), to close the hole. Returns the mesh as cube_split.as_read reads it,
    with "patches" (the hole last), "closing" and "old_to_new" (-1 for a band cell)."""
    own, nei, start, size, verts = m["owner"], m["neighbour"], m["start"], m["size"], np.asarray(m["verts"], np.int64)
    ni = len(nei)
    keep = ~band
    nid = np.cumsum(keep) - 1
    nid[band] = -1
    out_v: list[np.ndarray] = []
    out_o: list[int] = []
    kk = np.flatnonzero(keep[own[:ni]] & keep[nei])
    for f in kk.tolist():
        out_v.append(verts[start[f]:start[f] + size[f]])
        out_o.append(int(nid[own[f]]))
    out_n = nid[nei[kk]]
    new_patches = []
    closing: list[tuple[int, np.ndarray]] = []
    for pi, pt in enumerate(patches):
        s0 = len(out_v)
        for f in range(pt["startFace"], pt["startFace"] + pt["nFaces"]):
            loop = verts[start[f]:start[f] + size[f]]
            if keep[own[f]]:
                out_v.append(loop)
                out_o.append(int(nid[own[f]]))
            else:
                closing.append((pi, loop))
        new_patches.append({**pt, "startFace": s0, "nFaces": len(out_v) - s0})
    s0 = len(out_v)
    for f in np.flatnonzero(keep[own[:ni]] ^ keep[nei]).tolist():
        loop = verts[start[f]:start[f] + size[f]]
        if keep[own[f]]:
            out_v.append(loop)
            out_o.append(int(nid[own[f]]))
        else:
            out_v.append(loop[::-1])
            out_o.append(int(nid[nei[f]]))
    new_patches.append({"name": "_band_hole", "type": "patch", "startFace": s0, "nFaces": len(out_v) - s0,
                        "body": "type patch;"})
    return _faces_out(m["points"], out_v, out_o, out_n, int(keep.sum()), new_patches,
                      closing=closing, old_to_new=nid)


def _faces_out(P: np.ndarray, out_v: list, out_o: list, out_n, n_cells: int, patches: list[dict], **extra) -> dict:
    sz = np.array([len(v) for v in out_v], np.int64)
    return {"points": P, "verts": np.concatenate(out_v).astype(np.int64), "start": np.r_[0, np.cumsum(sz)[:-1]],
            "size": sz, "owner": np.asarray(out_o, np.int64), "neighbour": np.asarray(out_n, np.int64),
            "n_cells": int(n_cells), "n_internal": len(out_n), "patches": patches, **extra}


#: a side of a box in order round it, as (u, v) places of its 3 x 3 lattice (u = axis + 1, v = axis + 2)
_RING = ((0, 0), (1, 0), (2, 0), (2, 1), (2, 2), (1, 2), (0, 2), (0, 1))


def square_up(mA: dict) -> int:
    """The join's cubes made whole again on the band's hole (its last patch): where every face on one side of a
    box is a face of the hole, they become one face round that side (its corners and the hanging points on its
    edges), so the cube can be cut. Changes mA in place; returns how many cubes were squared up."""
    from meshpipeline.engines.bodyfit import cube_split as CS
    hp = mA["patches"][-1]
    s0, nh = int(hp["startFace"]), int(hp["nFaces"])
    start, size, verts, own = mA["start"], mA["size"], mA["verts"], mA["owner"]
    hole_f = np.arange(s0, s0 + nh)
    tri = hole_f[size[hole_f] == 3]
    cells = np.unique(own[tri])
    if not len(cells):
        return 0
    B = CS.boxes(CS.as_read(mA), cells, triangles=True)
    cf, cs = CS._cell_faces(CS.as_read(mA))
    is_hole = np.zeros(len(own), bool)
    is_hole[hole_f] = True
    drop = np.zeros(len(own), bool)
    add: list[tuple[int, np.ndarray]] = []
    done = 0
    for i, c in enumerate(cells.tolist()):
        if not B["ok"][i]:
            continue
        L = B["lattice"][i]
        code = {int(L[a, b, d]): (a, b, d) for a, b, d in zip(*np.nonzero(L >= 0), strict=True)}
        fs = cf[cs[c]:cs[c + 1]]
        sides: dict[tuple[int, int], list[int]] = {}
        for f in fs.tolist():
            cl = np.array([code[int(x)] for x in verts[start[f]:start[f] + size[f]].tolist()])
            ax = next(k for k in range(3) if np.all(cl[:, k] == cl[0, k]) and cl[0, k] != 1)
            sides.setdefault((ax, int(cl[0, ax])), []).append(f)
        changed = False
        for (ax, val), group in sides.items():
            if not all(is_hole[f] for f in group) or all(size[f] >= 4 for f in group):
                continue
            u, v = (ax + 1) % 3, (ax + 2) % 3
            ring = []
            for cu, cv in _RING:
                q = [0, 0, 0]
                q[ax], q[u], q[v] = val, cu, cv
                if L[q[0], q[1], q[2]] >= 0:
                    ring.append(int(L[q[0], q[1], q[2]]))
            loop = np.asarray(ring, np.int64)
            drop[group] = True
            add.append((c, loop if val == 2 else loop[::-1]))
            changed = True
        done += int(changed)
    if not add:
        return 0
    keep_f = np.flatnonzero(~drop)
    out_v = [verts[start[f]:start[f] + size[f]] for f in keep_f.tolist()]
    out_o = own[keep_f].tolist()
    for c, loop in add:
        out_v.append(loop)
        out_o.append(c)
    patches = [dict(pt) for pt in mA["patches"]]
    patches[-1]["nFaces"] = int(nh - drop.sum() + len(add))
    M = _faces_out(mA["points"], out_v, out_o, mA["neighbour"], mA["n_cells"], patches)
    for k in ("verts", "start", "size", "owner", "patches"):
        mA[k] = M[k]
    return done


def band_hole(mB: dict) -> dict:
    """The band's hole of a mesh opened by open_band (its last patch, then the closing faces), as hole() gives one:
    its triangles and where each came from."""
    hp = mB["patches"][-1]
    P, start, size, verts, own = mB["points"], mB["start"], mB["size"], mB["verts"], mB["owner"]
    tris: list[np.ndarray] = []
    src: list[tuple[str, int, int]] = []
    for f in range(int(hp["startFace"]), int(hp["startFace"]) + int(hp["nFaces"])):
        for tr in split(np.asarray(verts[start[f]:start[f] + size[f]], np.int64), P):
            tris.append(tr)
            src.append(("in", int(own[f]), 0))
    for pi, loop in mB.get("closing") or []:
        for tr in split(np.asarray(loop, np.int64), P):
            tris.append(tr)
            src.append(("patch", int(pi), 0))
    return {"tris": np.asarray(tris, np.int64).reshape(-1, 3), "src": src}


def _refine(m: dict, patches: list[dict], pm: Path, picked: np.ndarray, area: np.ndarray, layers: np.ndarray,
            vol: np.ndarray, cc: np.ndarray, no0: np.ndarray, rec: dict, scale: float | None, target: float | None,
            limit_deg: float, threads: int, open_it: bool = True, keep: np.ndarray | None = None,
            rounds: int = 0) -> dict:
    """remesh_size finer (part 6). The area's band (its tetrahedra, between the layer top and the cubes) comes out
    first and the join's cubes are made whole again; then every cube in the area is cut into eight as the octree
    would (cube_split: graded in from the area's edge, 2:1); then the band's own space is filled again, its size
    from its edges (the finer cubes, the layer top). The layers and every cell outside the area keep every point.
    When the band cannot be filled, the cubes are cut with the band left in place. Writes the mesh when done."""
    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engines.bodyfit import band_mend as BM
    from meshpipeline.engines.bodyfit import cube_split as CS
    n, nP = int(m["n_cells"]), len(m["points"])
    h0 = np.cbrt(np.abs(vol))
    frozen = ~area | layers
    rest = np.flatnonzero(area & ~layers)
    Bt = CS.boxes(m, rest, triangles=True)
    boxlike = np.zeros(n, bool)
    boxlike[rest[Bt["ok"]]] = True
    band = area & ~layers & ~boxlike if open_it else np.zeros(n, bool)
    if keep is not None:
        band &= ~keep
    if band.any():
        # a band cell on a square (or longer) face of a kept cell stays: that face cut into triangles would change
        # the kept cell's volume where it is bent (a layer cell's side round the body); and the band is made
        # regular (where it touches itself only along an edge or at a point, the cells round there join or leave it)
        ni = len(m["neighbour"])
        o, nb = m["owner"][:ni], m["neighbour"]
        fixed = ~band
        stayed, regb = 0, {"rounds": 0, "cells_added": 0, "cells_dropped": 0}
        for _ in range(3):
            sq = np.flatnonzero((m["size"][:ni] >= 4) & ((band[o] & frozen[nb]) | (frozen[o] & band[nb])))
            stay = np.unique(np.r_[o[sq], nb[sq]])
            stay = stay[band[stay]]
            band[stay] = False
            fixed[stay] = True
            stayed += int(len(stay))
            band, r = regular_area(m, band, fixed, patches)
            for k in regb:
                regb[k] += int(r[k])
            if not len(stay) and not r["cells_added"]:
                break
        rec["band"] = {"cells": int(band.sum()), "stayed_on_square_faces": stayed, "regular": regb,
                       "kept_at_pinned_spots": int(keep.sum()) if keep is not None else 0}
    edge0 = edge_measures(m, area, h0, no0, limit_deg)
    # 1. the band out, the join's cubes whole again
    if band.any():
        A = open_band(m, patches, band)
        rec["band"]["cubes_squared_up"] = square_up(A)
        oA = A["old_to_new"]
    else:
        A = {**m, "patches": patches, "n_internal": len(m["neighbour"])}
        oA = np.arange(n)
    mA, pA = CS.as_read(A), A["patches"]
    nA = int(mA["n_cells"])
    areaA, frozenA, hA = np.zeros(nA, bool), np.zeros(nA, bool), np.zeros(nA)
    kA = oA >= 0
    areaA[oA[kA]], frozenA[oA[kA]], hA[oA[kA]] = area[kA], frozen[kA], h0[kA]
    # 2. the cubes cut
    loose = CS.triangle_cells(mA)
    cand = np.flatnonzero(areaA & ~loose & ~frozenA)
    B = CS.boxes(mA, cand)
    cube = np.zeros(nA, bool)
    cube[cand[B["ok"]]] = True
    if scale is not None:
        want = np.full(nA, int(round(np.log2(1.0 / float(scale)))), np.int64)
    else:
        want = np.round(np.log2(np.maximum(hA * 1000.0, 1e-12) / float(target))).astype(np.int64)
    want = np.clip(want, 0, CUBE_STEPS_MAX)
    lvl = CS.plan_levels(mA, areaA, frozenA, want, hA, cube, loose, rim=True)
    rec["cubes"] = {"in_area": int(cube.sum()), "cut": int((lvl > 0).sum()),
                    "by_steps": np.bincount(lvl[cube], minlength=CUBE_STEPS_MAX + 1).tolist(),
                    "steps_asked": int(want[cube].max(initial=0))}
    if not (lvl > 0).any() and not band.any():
        rec["why"] = ("no cube there can be made finer without changing a cell outside the area (each step is 2:1 "
                      "from the cells round it)")
        return rec
    oB, made = np.arange(nA), np.zeros(nA, bool)
    cur = A
    if (lvl > 0).any():
        cur = CS.split(mA, pA, lvl, hA)
        oB, made = cur["old_to_new"], cur["new_cells"]
        cur["closing"] = A.get("closing")
    o2n = np.where(kA, oB[np.maximum(oA, 0)], -1)
    pof = np.arange(nP)
    how = ["cubes cut finer"] if (lvl > 0).any() else []
    # 3. the band's space filled again
    if band.any():
        mB = CS.as_read(cur)
        H = band_hole(cur)
        volB, ccB = CM.volumes_and_centres(mB)
        aim = min(float(limit_deg), max(float(rec["before"]["area_worst_non_ortho"]), TET_FLOOR_DEG))
        rec["aim_non_ortho"] = round(aim, 3)
        sub: dict[str, Any] = {}
        # the band's old sizes inside it: graded only from its edges, the fill came out finer than the cubes beside
        # it (lab missile nose: 1.7 mm tetrahedra against 5.9 mm cubes, 3.6x)
        bidx = np.flatnonzero(band)
        sizes = edge_size(m, bidx) * 1000.0
        best = None
        # the first try only while a spot the fill pins can still be kept; every try when none came out at all
        for tries in ((1, None) if rounds < BAND_ROUNDS else (None,)):
            best = _fill_area(mB, cur["patches"][:-1], np.zeros(int(mB["n_cells"]), bool), None, cc[bidx] * 1000.0,
                              sizes, aim, limit_deg, threads, volB, ccB, sub, H=H, tries=tries)
            if best is not None:
                break
        rec["band"]["fills"] = sub.get("fills")
        if best is None:
            # the band left as it was, the cubes beside it cut all the same
            rec["band"]["why"] = sub.get("why")
            rec2 = {k: v for k, v in rec.items() if k not in ("band", "cubes")}
            out = _refine(m, patches, pm, picked, area, layers, vol, cc, no0, rec2, scale, target, limit_deg,
                          threads, open_it=False, rounds=rounds)
            out["band"] = rec["band"]
            rec.clear()
            rec.update(out)
            return rec
        if best[0] > aim and rounds < BAND_ROUNDS:
            # the spots the fill could not get under the aim: the band's old cells round them kept, the rest again
            _w, _M, mmB, _v, cB, _r = best
            newB = np.zeros(int(mmB["n_cells"]), bool)
            newB[int(_M["kept_cells"]):] = True
            fB = _faces_of(mmB, newB)
            badf = fB[BM.non_ortho_faces(mmB, mmB["points"], cB, fB) > aim]
            cells = np.unique(np.r_[mmB["owner"][badf], mmB["neighbour"][badf]])
            cells = cells[newB[cells]]
            from scipy.spatial import cKDTree
            bidx = np.flatnonzero(band)
            _d, j = cKDTree(cc[bidx]).query(cB[cells], k=1)
            grow = BM.grow_cells(m, np.unique(bidx[j]), KEEP_RINGS)
            k2 = np.zeros(n, bool) if keep is None else keep.copy()
            k2[grow[band[grow]]] = True
            rec2 = {k: v for k, v in rec.items() if k not in ("band", "cubes", "aim_non_ortho")}
            out = _refine(m, patches, pm, picked, area, layers, vol, cc, no0, rec2, scale, target, limit_deg,
                          threads, keep=k2, rounds=rounds + 1)
            out.setdefault("band", {})["rounds"] = rounds + 1
            rec.clear()
            rec.update(out)
            return rec
        M2 = best[1]
        made2 = np.ones(int(M2["n_cells"]), bool)
        made2[:int(M2["kept_cells"])] = made
        made = made2
        pof = M2["point_of_old"][:nP]
        cur = M2
        how.append("band filled again")
    mm = CS.as_read(cur)
    # 4. the checks: every kept cell the same cell, every kept point the same number; the area no worse
    kept = np.flatnonzero(frozen)
    vol_f, cc_f = CM.volumes_and_centres(mm)
    okp = pof >= 0
    had = np.zeros(len(mm["points"]), bool)
    had[pof[okp]] = True
    s0, v0 = cell_signatures(m, kept, vol)
    s1, v1 = cell_signatures(mm, o2n[kept], vol_f, points=had)
    same = (np.isclose(s0, s1, rtol=0, atol=1e-9 * np.maximum(1.0, np.abs(s0)))
            & np.isclose(v0, v1, rtol=1e-9, atol=1e-30) & (o2n[kept] >= 0))
    s2, _v = cell_signatures(mm, o2n[kept], vol_f)
    rec["outside"] = {"kept_cells_before": int(len(kept)), "kept_cells_after": int(len(kept)),
                      "cells_changed_outside": int((~same).sum()),
                      "kept_points_identical": bool(np.array_equal(m["points"][okp], mm["points"][pof[okp]])),
                      # kept cells beside a cut cube: a point in the middle of a side they share, nothing else
                      "kept_with_a_side_point": int((same & ~np.isclose(s0, s2, rtol=0,
                                                                         atol=1e-9 * np.maximum(1.0, np.abs(s0)))).sum())}
    if rec["outside"]["cells_changed_outside"] or not rec["outside"]["kept_points_identical"]:
        rec["why"] = "a cell outside the area changed: not written"
        return rec
    if np.any(vol_f <= 0):
        rec["why"] = "a cell came out turned inside out: not written"
        return rec
    redone = made.copy()
    redone[o2n[area & (o2n >= 0)]] = True                 # the area's cells kept with new hanging points
    no_f = BM.face_non_ortho(mm, mm["points"], cc_f)
    touch = _faces_of(mm, redone)
    rec["after"] = {"cells": int(mm["n_cells"]), "area_cells": int(made.sum()),
                    "area_worst_non_ortho": round(float(no_f[touch].max()), 3),
                    "worst_non_ortho": round(float(no_f.max()), 3),
                    "area_size_mm": round(float(np.median(np.cbrt(np.abs(vol_f[made])))) * 1000.0, 4)}
    rec["edge"] = {"before": edge0, "after": edge_measures(mm, made, np.cbrt(np.abs(vol_f)), no_f, limit_deg)}
    if _worse(rec, limit_deg):
        return rec
    rec["area"]["cells_redone"] = int((o2n < 0).sum())
    rec["views"] = area_views(mm, made, no_f, cc_f)
    write(pm, cur)
    rec["_made"] = (o2n < 0, made)                         # old cells taken out, new cells (kept ones come first)
    rec.update(ok=True, changed=True, how=", ".join(how))
    return rec


def _after(vol: np.ndarray, cc: np.ndarray, nk: int, kept: np.ndarray, mm: dict,
           new_cells: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Volumes and centres of a stitched mesh without measuring it whole: the kept cells come first, in order, and
    are the same cells (outside_same proves it before anything is written), so theirs are carried over; the new
    cells and the kept cells round them are measured. Returns (volumes, centres, the cells measured)."""
    from meshpipeline.engines.bodyfit import band_mend as BM
    n = int(mm["n_cells"])
    v, c = np.zeros(n), np.zeros((n, 3))
    v[:nk], c[:nk] = vol[kept], cc[kept]
    ring = BM.grow_cells(mm, np.flatnonzero(new_cells), 1)
    vv, cv = BM.measure_cells(mm, mm["points"], ring)
    v[ring], c[ring] = vv[ring], cv[ring]
    return v, c, ring


def _worst_kept(m: dict, area: np.ndarray, no0: np.ndarray) -> float:
    """The worst face between two kept cells (unchanged by a rework of `area`)."""
    ni = len(m["neighbour"])
    keep = ~(area[m["owner"][:ni]] | area[m["neighbour"]])
    return float(no0[keep].max()) if keep.any() else 0.0


def _stale(ws: list[float]) -> bool:
    """The last STALE_TRIES fills did not beat the best before them by STALE_DEG: more tries are not worth it."""
    return len(ws) > STALE_TRIES and min(ws[-STALE_TRIES:]) > min(ws[:-STALE_TRIES]) - STALE_DEG


def _faces_of(m: dict, cells: np.ndarray) -> np.ndarray:
    """The internal faces of the given cells (bool per cell in, face numbers out): the faces non-orthogonality is
    measured on."""
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    return np.flatnonzero(cells[own[:ni]] | cells[nei])


# =================================================================================================================
# THE LAYERS REDONE IN THE AREA (LAD-cfd-tmp96, part 2)
# =================================================================================================================
#: the new stack eases from the border columns (kept point for point) to the asked stack over this many rows of wall
#: nodes, so the layer top has no step at the area's edge
RIM_ROWS = 2
#: a column's new top stays under this share of the room the area gives it (the distance from its wall node to the
#: nearest cell kept above it): the fill needs cells between the layer top and the cells round the hole
ROOM_SHARE = 0.6
#: when the fill cannot close on the new layer top (it crosses itself where the stack is too tall for the room), the
#: stack is lowered by this factor and tried again, at most this many times
LOWER_FACTOR, LOWER_TRIES = 0.7, 3


def level_pattern(O: np.ndarray, n: int) -> dict:
    """How a stack of len(O) - 1 layers (levels O, mm) becomes n layers with every old level kept (more layers: the
    thickest old layers split, again and again) or n + 1 old levels kept (fewer: the thinnest pair of layers merged,
    again and again). Returns the levels each kind of column holds as positions: "old_pos" in an old column and
    "new_pos" in a new one, both one per shared level; "split" the pieces of each old layer (more) or "keep" the old
    levels kept (fewer)."""
    n_old = len(O) - 1
    if n_old <= 0:
        return {"kind": "none", "old_pos": [0], "new_pos": list(range(n + 1))}
    if n >= n_old:
        pieces = [1] * n_old
        th = np.diff(O)
        for _ in range(n - n_old):
            j = int(np.argmax([th[k] / pieces[k] for k in range(n_old)]))
            pieces[j] += 1
        return {"kind": "split", "split": pieces, "old_pos": list(range(n_old + 1)),
                "new_pos": [0, *np.cumsum(pieces).tolist()]}
    keep = list(range(n_old + 1))
    while len(keep) - 1 > n:
        th = [O[keep[k + 1]] - O[keep[k - 1]] for k in range(1, len(keep) - 1)]
        del keep[1 + int(np.argmin(th))]
    return {"kind": "keep", "keep": keep, "old_pos": keep, "new_pos": list(range(n + 1))}


def eased_heights(O: np.ndarray, H: np.ndarray, row: int, pat: dict | None = None) -> np.ndarray:
    """A node's new level heights (mm), `row` wall nodes in from the border (row RIM_ROWS + 1 and more: inside): the
    first row in holds the old levels as the pattern turns them into the asked count (old layers split, or old
    levels left out), so each cell next to the border is a whole old prism with extra points on one side - its
    centre stays over the prism (a layer ending inside a 0.2 mm stack under a 7 mm triangle leaves a sliver: lab, 79
    to 88 degrees); then the levels ease to the asked ladder H over the rows."""
    n = len(H) - 1
    if row > RIM_ROWS:
        return H.astype(float).copy()
    if pat is None or pat["kind"] == "none":           # a column unlike the area's usual stack
        return _eased_free(O, H, row)
    if pat["kind"] == "split":
        R = [O[0]]
        for j, p in enumerate(pat["split"]):
            R += [O[j] + (O[j + 1] - O[j]) * q / p for q in range(1, p + 1)]
        R = np.asarray(R)
    else:
        R = O[pat["keep"]]
    a = (row - 1) / RIM_ROWS
    return (1.0 - a) * R + a * H[:len(R)] if len(R) == n + 1 else _eased_free(O, H, row)


def _eased_free(O: np.ndarray, H: np.ndarray, row: int) -> np.ndarray:
    """The new level heights of a column unlike the area's usual stack (its count differs): the levels both stacks
    have ease from the old heights to the asked ones; extra new levels start thin on top, extra old ones thin out
    and stop inside; where counts differ the stack ends in one wedge cell per wall triangle (column_cells)."""
    n, n_old = len(H) - 1, len(O) - 1
    if row > RIM_ROWS:
        return H.astype(float).copy()
    c = min(n, n_old)
    h = np.zeros(max(n, n_old) + 1)
    if n >= n_old:
        a = (row - 1) / RIM_ROWS
        b = row / (RIM_ROWS + 1.0)
        h[:c + 1] = (1.0 - a) * O[:c + 1] + a * H[:c + 1]
        h[c + 1:] = h[c] + b * (H[c + 1:] - H[c])
        return h
    a = row / RIM_ROWS
    b = row / (RIM_ROWS + 1.0)
    h[:c + 1] = (1.0 - a) * O[:c + 1] + a * H
    h[c + 1:] = h[c] + (1.0 - b) * (O[c + 1:] - O[c])
    return h


def _cell_faces(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """(faces, start): each cell's faces, cell c's in faces[start[c]:start[c + 1]]."""
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    c = np.concatenate([own, nei])
    f = np.concatenate([np.arange(len(own)), np.arange(ni)])
    o = np.argsort(c, kind="stable")
    return f[o], np.searchsorted(c[o], np.arange(m["n_cells"] + 1))


def columns(m: dict, kind: np.ndarray, wall_faces: np.ndarray) -> dict:
    """Each wall face's prism stack walked from the wall: {"cells": {face: [cells bottom up]}, "points": {node: [point
    at level 0, 1, ...]}}. A stack stops at the first cell that is not a prism standing on the triangle below."""
    cf, cs = _cell_faces(m)
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    cells: dict[int, list[int]] = {}
    pts: dict[int, list[int]] = {}
    for f0 in wall_faces.tolist():
        tri = _face(m, f0)
        if len(tri) != 3:
            cells[f0] = []
            continue
        col = {int(v): [int(v)] for v in tri}
        cur, c, stack = tri, int(own[f0]), []
        while kind[c] == PRISM:
            fs = cf[cs[c]:cs[c + 1]]
            tris = [f for f in fs.tolist() if m["size"][f] == 3]
            quads = [f for f in fs.tolist() if m["size"][f] == 4]
            here = {int(x) for x in cur}
            bot = [f for f in tris if set(_face(m, f).tolist()) == here]
            if len(bot) != 1 or len(tris) != 2 or len(quads) != 3:
                break
            top_f = tris[0] if tris[1] == bot[0] else tris[1]
            top = _face(m, top_f)
            up: dict[int, int] = {}
            for q in quads:
                v = _face(m, q).tolist()
                for i in range(4):
                    a, b = v[i], v[(i + 1) % 4]
                    if a in here and b not in here:
                        up[a] = b
                    elif b in here and a not in here:
                        up[b] = a
            if len(up) != 3:
                break
            stack.append(c)
            for v0 in tri.tolist():
                col[int(v0)].append(up[col[int(v0)][-1]])
            cur = top
            if top_f >= ni:
                break
            c = int(nei[top_f]) if int(own[top_f]) == c else int(own[top_f])
        cells[f0] = stack
        for v0, lst in col.items():
            if len(lst) > len(pts.get(v0, [])):
                pts[v0] = lst
    return {"cells": cells, "points": pts}


def ladder(n: int, first_mm: float, growth: float) -> np.ndarray:
    """The asked stack's level heights (mm), level 0 at the wall."""
    g = float(growth)
    k = np.arange(n + 1)
    return float(first_mm) * (k if abs(g - 1.0) < 1e-12 else (g ** k - 1.0) / (g - 1.0))


def _wall_normals(P: np.ndarray, T: np.ndarray, nodes: np.ndarray) -> np.ndarray:
    """Per node the area-weighted normal of its wall triangles, pointing into the fluid (a wall face points out of
    the domain)."""
    n = np.zeros((int(P.shape[0]), 3))
    fn = 0.5 * np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
    for j in range(3):
        np.add.at(n, T[:, j], -fn)
    out = n[nodes]
    return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-30)


def _columns_near(m: dict, kind: np.ndarray, wf: np.ndarray, picked: np.ndarray, cc: np.ndarray,
                  stack_mm: float) -> dict:
    """columns() of the wall faces near the picked cells only (a box round them, padded by its own size, the new
    stack and 10 mm); every wall face when a picked layer cell is in none of those stacks (exact either way)."""
    if not picked.any() or not len(wf):
        return columns(m, kind, wf)
    st, sz = m["start"][wf].astype(np.int64), m["size"][wf].astype(np.int64)
    loc = np.arange(int(sz.sum())) - np.repeat(np.cumsum(sz) - sz, sz)
    pv = m["points"][m["verts"][np.repeat(st, sz) + loc]]
    fc = np.add.reduceat(pv, np.cumsum(sz) - sz, axis=0) / sz[:, None]
    lo, hi = cc[picked].min(axis=0), cc[picked].max(axis=0)
    pad = float((hi - lo).max()) + float(stack_mm) / 1000.0 * 1.5 + 0.01
    near = np.all((fc >= lo - pad) & (fc <= hi + pad), axis=1)
    C = columns(m, kind, wf[near])
    held = {c for cs in C["cells"].values() for c in cs}
    if any(int(c) not in held for c in np.flatnonzero(picked & (kind == PRISM)).tolist()):
        return columns(m, kind, wf)
    return C


#: the room a cube is taken for, in the band's own cells above the new stack's top (the fill's tetrahedra need it)
ROOM_CELLS = 1.0
#: the rooms a layers rework tries, in turn, until the area comes out no worse than it was: the band alone (every
#: cube kept), one ring of cubes more, every cube within the new stack's reach and two cells more (lab wing R2: only
#: the last gave 62.6 degrees where the band alone gave 67.9)
ROOMS = ("band", "ring", "reach")
#: in each room, the times a fill that leaves a face worse than the area's worst before takes the kept cells round that
#: spot into the area and is filled again (lab wing R2: one sliver pair at 67.9 degrees where every other new face was
#: under 61)
SPOT_ROUNDS = 2
#: the cells taken round such a spot: within this many of the new cells' own edges of it
SPOT_REACH = 3.0


def layer_area(m: dict, kind: np.ndarray, patches: list[dict], picked: np.ndarray, stack_mm: float,
               cc: np.ndarray | None = None, C: dict | None = None, room: str = "band") -> dict:
    """The wall faces whose stacks the area holds, their columns, and the cells the rework redoes: the stacks, the
    band above them (the cells that are neither layer nor cube: the join's tetrahedra and polyhedra) as far as the
    new stack reaches and two band cells more, and a cube only where the new stack's top comes within one band cell
    of it. Every other cube stays as the base build has it: the octree's cubes are what a hex core is, and the fill
    takes the band's space only (lab missile rw_4: taking every cube in reach left a wide blob of tetrahedra).
    `room` (ROOMS): "band" as above; "ring": the cubes that touch that area join it too; "reach": every cube within
    the new stack's reach and two of the picked cells more joins it, and every picked cube.
    `cc`: the cell centres when known; `C`: the columns an earlier call walked (they do not depend on stack_mm)."""
    walls = [p for p in patches if p["type"] == "wall"]
    wf = np.concatenate([np.arange(p["startFace"], p["startFace"] + p["nFaces"]) for p in walls]) if walls \
        else np.zeros(0, np.int64)
    if cc is None:
        _v, cc = CM_volumes(m)
    if C is None:
        C = _columns_near(m, kind, wf, picked, cc, stack_mm)
    wf = np.array(sorted(C["cells"]), np.int64)
    in_area = np.array([any(picked[c] for c in C["cells"][f]) or picked[m["owner"][f]] for f in wf.tolist()], bool)
    WA = wf[in_area] if len(wf) else wf
    col_cells = np.array(sorted({c for f in WA.tolist() for c in C["cells"][f]}), np.int64)
    area = np.zeros(m["n_cells"], bool)
    area[col_cells] = True
    rec = {"band_cells": 0, "cubes_taken": 0, "cubes_kept": 0}
    if len(WA):
        from scipy.spatial import cKDTree

        from meshpipeline.engines.bodyfit import cube_split as CS
        P = m["points"]
        fc = np.array([P[_face(m, f)].mean(axis=0) for f in WA.tolist()])
        tree = cKDTree(fc)
        stack = stack_mm / 1000.0 * 1.2
        span = float(np.median(edge_size(m, col_cells))) * 3 + stack
        lo, hi = fc.min(axis=0) - span * 4, fc.max(axis=0) + span * 4
        near = np.flatnonzero(np.all((cc >= lo) & (cc <= hi), axis=1) & (kind != PRISM))
        cube_ok = CS.boxes(m, near, triangles=True)
        is_cube = cube_ok["ok"]
        cubes, band = near[is_cube], near[~is_cube]
        d_band = tree.query(cc[band], k=1)[0] if len(band) else np.zeros(0)
        # the band's own size, from its cells nearest the stacks (the join's tetrahedra at the layer top)
        h_band = float(np.median(edge_size(m, band[d_band <= span]))) if (d_band <= span).any() \
            else float(np.median(edge_size(m, col_cells))) * 3
        reach = stack + 2.0 * h_band
        area[band[d_band <= reach]] = True
        rec["band_cells"] = int((d_band <= reach).sum())
        if len(cubes):
            # a cube's nearest point to the wall faces nearest its centre (its box, not its centre: a big cube
            # beside the stack is near however far its middle is)
            k = min(8, len(fc))
            j = np.asarray(tree.query(cc[cubes], k=k)[1]).reshape(len(cubes), k)
            blo, bhi = cube_ok["lo"][is_cube], cube_ok["hi"][is_cube]
            gap = np.maximum(np.maximum(blo[:, None, :] - fc[j], fc[j] - bhi[:, None, :]), 0.0)
            d_cube = np.linalg.norm(gap, axis=2).min(axis=1)
            take = d_cube < stack_mm / 1000.0 + ROOM_CELLS * h_band       # the new top, not its slack
            area[cubes[take]] = True
            rec["cubes_taken"] = int(take.sum())
        is_c = np.zeros(m["n_cells"], bool)
        is_c[cubes] = True
        area |= picked & (kind != PRISM) & ~is_c
        # a band cell on a square face of a cell that stays (the pyramids under the cubes) stays too: the fill would
        # cut that face into triangles, and the cube beside it would no longer be a cube
        is_col = np.zeros(m["n_cells"], bool)
        is_col[col_cells] = True
        ni = len(m["neighbour"])
        o, nb = m["owner"][:ni], m["neighbour"]
        rec["band_kept_on_cubes"] = 0
        for _ in range(3):
            sq = np.flatnonzero((m["size"][:ni] >= 4) & (area[o] != area[nb]))
            stay = np.unique(np.r_[o[sq], nb[sq]])
            stay = stay[area[stay] & ~is_c[stay] & ~is_col[stay]]
            if not len(stay):
                break
            area[stay] = False
            rec["band_kept_on_cubes"] += int(len(stay))
        if room == "reach":
            h_cell = np.median(edge_size(m, np.flatnonzero(picked & (kind != PRISM)))) \
                if (picked & (kind != PRISM)).any() else float(np.median(edge_size(m, col_cells))) * 3
            area[band[d_band <= stack + 2.0 * h_cell]] = True
            if len(cubes):
                far = tree.query(cc[cubes], k=1)[0] <= stack + 2.0 * h_cell
                more = cubes[(far | picked[cubes]) & ~area[cubes]]
                rec["cubes_taken"] += int(len(more))
                area[more] = True
        if room in ("ring", "reach") and len(cubes):
            from meshpipeline.engines.bodyfit.hexcore_block import point_cells
            pcs, ptr = point_cells(m)
            pts = np.unique(np.concatenate([_face(m, f) for f in _faces_of(m, area).tolist()]))
            touch = np.unique(np.concatenate([pcs[ptr[p]:ptr[p + 1]] for p in pts.tolist()]))
            ring = touch[is_c[touch] & ~area[touch]]
            rec["cubes_taken"] += int(len(ring))
            area[ring] = True
        rec["cubes_kept"] = int(len(cubes) - area[cubes].sum())
        # what a later round may never take: the cubes that stay and the band cells on their square faces
        never = is_c & ~area
        ni = len(m["neighbour"])
        o, nb = m["owner"][:ni], m["neighbour"]
        sq = np.flatnonzero((m["size"][:ni] >= 4) & (never[o] ^ never[nb]))
        on = np.unique(np.r_[o[sq], nb[sq]])
        never[on[~is_c[on] & ~is_col[on]]] = True
    else:
        never = np.zeros(m["n_cells"], bool)
        area |= picked & (kind != PRISM)
    return {"wall_faces": WA, "columns": C, "area": area, "col_cells": col_cells, "kept": rec, "never": never}


def CM_volumes(m: dict):
    from meshpipeline.engines import cfd_cell_measures as CM
    return CM.volumes_and_centres(m)


def new_columns(m: dict, la: dict, area: np.ndarray, n: int, first_mm: float, growth: float,
                scale: float = 1.0) -> dict:
    """The new column points. A wall node whose column touches a kept cell or a boundary face other than the wall
    keeps its column point for point (the border); every other node gets the asked stack along its column's
    direction, eased from the border over RIM_ROWS rows, and capped by the room the area gives it."""
    P = m["points"]
    WA = la["wall_faces"]
    cols = la["columns"]["points"]
    T = np.array([_face(m, f) for f in WA.tolist()], np.int64).reshape(-1, 3)
    nodes = np.unique(T)
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    # the points on a kept cell's face or on a boundary face that is not one of the area's wall faces: a node with any
    # of them is pinned (its column stays point for point)
    keep_face = np.r_[~area[own[:ni]] | ~area[nei], ~area[own[ni:]]]
    wall_bf = np.zeros(len(own), bool)
    for f in WA.tolist():
        wall_bf[f] = True
    bnd_other = np.r_[np.zeros(ni, bool), np.ones(len(own) - ni, bool)] & ~wall_bf
    fixed = np.zeros(len(P), bool)
    fid = np.repeat(np.arange(len(own)), m["size"])
    fixed[m["verts"][(keep_face | bnd_other)[fid]]] = True
    pinned = np.array([any(fixed[p] for p in cols.get(int(v), [int(v)])) for v in nodes.tolist()], bool)
    # rows from the border over the wall triangles' edges
    row = np.full(len(nodes), 10 ** 6)
    pos = {int(v): i for i, v in enumerate(nodes.tolist())}
    nb: dict[int, set[int]] = {i: set() for i in range(len(nodes))}
    for a, b, c in T.tolist():
        for x, y in ((a, b), (b, c), (c, a)):
            nb[pos[x]].add(pos[y])
            nb[pos[y]].add(pos[x])
    frontier = list(np.flatnonzero(pinned))
    row[frontier] = 0
    r = 0
    while frontier:
        r += 1
        nxt = []
        for i in frontier:
            for j in nb[i]:
                if row[j] > r:
                    row[j] = r
                    nxt.append(j)
        frontier = nxt
    H = ladder(n, first_mm, growth) * float(scale)
    nrm = _wall_normals(P * 1000.0, T, nodes)
    from scipy.spatial import cKDTree
    _v, cc = CM_volumes(m)
    kept_c = cc[~area] * 1000.0
    room_tree = cKDTree(kept_c) if len(kept_c) else None
    new_pts: list[np.ndarray] = []
    ids: dict[int, list[int]] = {}
    cpos: dict[int, list[int] | None] = {}
    old_tot = {}
    # the level pattern every column shares, from the area's usual stack: which old layers split (more layers) or
    # which old levels stay (fewer), so two columns side by side always nest
    cnt_old = np.array([len(cols.get(int(v), [v])) - 1 for v in nodes.tolist()])
    n_ref = int(np.median(cnt_old)) if len(cnt_old) else 0
    O_ref = np.median(np.array([[np.linalg.norm(P[p] - P[int(v)]) * 1000.0 for p in cols[int(v)]]
                                for v in nodes.tolist() if len(cols.get(int(v), [v])) - 1 == n_ref]), axis=0) \
        if n_ref else np.zeros(1)
    pat = level_pattern(O_ref, n)
    for i, v in enumerate(nodes.tolist()):
        col = cols.get(v, [v])
        if pinned[i]:
            ids[v] = list(col)
            cpos[v] = pat["old_pos"] if len(col) - 1 == n_ref else None
            continue
        cpos[v] = pat["new_pos"]
        base = P[v] * 1000.0
        if len(col) > 1:
            d = P[col[-1]] * 1000.0 - base
            old_tot[v] = float(np.linalg.norm(d))
            d = d / max(old_tot[v], 1e-30)
        else:
            d = nrm[i]
            old_tot[v] = 0.0
        O = np.array([np.linalg.norm(P[p] - P[v]) * 1000.0 for p in col])          # the old levels, mm
        hv = eased_heights(O, H, int(row[i]), pat if len(col) - 1 == n_ref else None)
        if room_tree is not None:
            room, _ = room_tree.query(base, k=1)
            cap = ROOM_SHARE * float(room)
            if hv[-1] > cap:
                hv = hv * (cap / hv[-1])
        lst = [v]
        for k in range(1, len(hv)):
            new_pts.append(base + d * hv[k])
            lst.append(-len(new_pts))           # a new point: numbered once every point is known
        ids[v] = lst
    base_n = len(P)
    for v, lst in ids.items():
        ids[v] = [x if x >= 0 else base_n + (-x - 1) for x in lst]
    return {"T": T, "nodes": nodes, "pinned": pinned, "ids": ids, "cpos": cpos,
            "points_mm": np.asarray(new_pts).reshape(-1, 3), "n": n, "pattern": pat}


def column_cells(NC: dict) -> tuple[list[list[np.ndarray]], np.ndarray]:
    """The new layer cells: prisms, level by level on each wall triangle, up to the lowest count of its corners; where
    the counts differ, one wedge cell above them up to every corner's top (a polyhedron: its side on an edge is the
    quads both columns have, then one face from the shorter column's top up the taller one). A wedge never splits
    into slivers (collapsed prisms in a half-millimetre stack under a 10 mm triangle: 80 degrees in the lab; a
    stair-step under the fill: 88). Two triangles build the same faces on the edge they share. Returns (cells as
    lists of faces, each triangle's top)."""
    out: list[list[np.ndarray]] = []
    tops = []
    for t in NC["T"].tolist():
        cols = [NC["ids"][v] for v in t]
        cps = [NC.get("cpos", {}).get(v) for v in t]
        if all(c is not None for c in cps) and len({len(c) for c in cps}) == 1 and \
                all(cps[i][-1] == len(cols[i]) - 1 for i in range(3)):
            out += _nested_cells(cols, cps)
            tops.append([c[-1] for c in cols])
            continue
        cnt = [len(c) - 1 for c in cols]
        L = min(cnt)
        for k in range(L):
            b = [c[k] for c in cols]
            u = [c[k + 1] for c in cols]
            faces = [np.array(b, np.int64), np.array(u, np.int64)]
            for i in range(3):
                j = (i + 1) % 3
                faces.append(np.array([b[i], b[j], u[j], u[i]], np.int64))
            out.append(faces)
        if max(cnt) > L:
            faces = [np.array([c[L] for c in cols], np.int64), np.array([c[-1] for c in cols], np.int64)]
            for i in range(3):
                j = (i + 1) % 3
                faces += _edge_faces(cols[i], cols[j], L)
            out.append(faces)
        tops.append([c[-1] for c in cols])
    return out, np.array(tops, np.int64).reshape(-1, 3)


def _nested_cells(cols: list[list[int]], cps: list[list[int]]) -> list[list[np.ndarray]]:
    """A wall triangle's stack where its columns share levels (cps: each column's positions of the shared levels):
    between two shared levels, prisms where every corner holds as many levels, else one cell with the extra points
    on its sides (an edge whose two ends hold as many levels keeps its quads, so the triangle beside it matches)."""
    out: list[list[np.ndarray]] = []
    for c in range(len(cps[0]) - 1):
        a = [cp[c] for cp in cps]
        b = [cp[c + 1] for cp in cps]
        k = [b[i] - a[i] for i in range(3)]
        if k[0] == k[1] == k[2]:
            for s in range(k[0]):
                lo = [cols[i][a[i] + s] for i in range(3)]
                hi = [cols[i][a[i] + s + 1] for i in range(3)]
                faces = [np.array(lo, np.int64), np.array(hi, np.int64)]
                for i in range(3):
                    j = (i + 1) % 3
                    faces.append(np.array([lo[i], lo[j], hi[j], hi[i]], np.int64))
                out.append(faces)
            continue
        faces = [np.array([cols[i][a[i]] for i in range(3)], np.int64),
                 np.array([cols[i][b[i]] for i in range(3)], np.int64)]
        for i in range(3):
            j = (i + 1) % 3
            ci, cj = cols[i], cols[j]
            if k[i] == k[j]:
                faces += [np.array([ci[a[i] + s], cj[a[j] + s], cj[a[j] + s + 1], ci[a[i] + s + 1]], np.int64)
                          for s in range(k[i])]
            else:
                faces.append(np.array([ci[a[i]], *cj[a[j]:b[j] + 1], *ci[a[i] + 1:b[i] + 1][::-1]], np.int64))
        out.append(faces)
    return out


def _edge_faces(ci: list[int], cj: list[int], L: int) -> list[np.ndarray]:
    """The faces on the edge between two columns above level L: the quads both have, then (counts differing) one
    face from the shorter column's top up the taller one."""
    ni, nj = len(ci) - 1, len(cj) - 1
    m = min(ni, nj)
    out = [np.array([ci[k], cj[k], cj[k + 1], ci[k + 1]], np.int64) for k in range(L, m)]
    if ni < nj:
        out.append(np.array([ci[ni], *cj[m:]], np.int64))
    elif nj < ni:
        out.append(np.array([ci[m], cj[nj], *ci[m + 1:][::-1]], np.int64))
    return out


def _orient_cells(P: np.ndarray, cells: list[list[np.ndarray]]) -> list[list[np.ndarray]]:
    """Each cell's faces pointing out of it (by its points' mean)."""
    out = []
    for faces in cells:
        c = P[np.unique(np.concatenate(faces))].mean(axis=0)
        fx = []
        for f in faces:
            x = P[f]
            a = 0.5 * np.cross(x - x[0], np.roll(x, -1, axis=0) - x[0]).sum(axis=0)
            fx.append(f if float(np.dot(a, x.mean(axis=0) - c)) >= 0 else f[::-1])
        out.append(fx)
    return out


def stitch_cells(m: dict, patches: list[dict], area: np.ndarray, new_pts_m: np.ndarray,
                 cells: list[list[np.ndarray]]) -> dict:
    """The new polyMesh: kept cells in their order, then `cells` (faces as point numbers into the old points followed
    by new_pts_m, each face pointing out of its cell). Every new face must be another new cell's face, a face (or a
    triangle of a face, split in its plane) of a kept cell round the hole, or a boundary face of the area (or a
    triangle of one); every face round the hole must be covered. Same return as `stitch`."""
    own, nei, start, size, verts = m["owner"], m["neighbour"], m["start"], m["size"], m["verts"]
    ni = len(nei)
    keep = ~area
    new_id = np.cumsum(keep) - 1
    K = int(keep.sum())
    P = np.vstack([m["points"], np.asarray(new_pts_m, float).reshape(-1, 3)])
    # the faces round the hole: whole (key) and split (triangle keys)
    old_whole: dict[tuple, tuple[int, str, int]] = {}      # key -> (face, "in"|"patch", kept cell | patch)
    old_tri: dict[tuple, tuple[int, np.ndarray, str, int]] = {}
    patch_of = np.full(len(own), -1)
    for pi, p in enumerate(patches):
        patch_of[p["startFace"]:p["startFace"] + p["nFaces"]] = pi
    io, inn = area[own[:ni]], area[nei]
    hole_faces = np.r_[np.flatnonzero(io ^ inn), np.flatnonzero(area[own[ni:]]) + ni]
    for f in hole_faces.tolist():
        v = _face(m, f)
        if f < ni:
            kept_is_owner = not area[own[f]]
            src = ("in", int(own[f]) if kept_is_owner else int(nei[f]))
            vv = v if kept_is_owner else v[::-1]
        else:
            src = ("patch", int(patch_of[f]))
            vv = v
        old_whole[_keyv(vv)] = (f, src[0], src[1], vv)
        if len(vv) > 3:
            for t in split(vv, P):
                old_tri[_key(t)] = (f, t, src[0], src[1])
    covered_whole: set[int] = set()
    covered_tri: dict[int, int] = {}
    seen: dict[tuple, tuple[int, np.ndarray]] = {}
    int_rows: list[tuple[int, int, np.ndarray]] = []
    patch_rows: list[list[tuple[int, np.ndarray]]] = [[] for _ in patches]
    for ci, faces in enumerate(cells):
        cid = K + ci
        for f in faces:
            k = _keyv(f)
            if k in seen:
                c0, f0 = seen.pop(k)
                int_rows.append((c0, cid, f0))      # c0 < cid: f0 points out of c0
                continue
            if k in old_whole:
                fo, kind, a, vv = old_whole[k]
                covered_whole.add(fo)
                if kind == "in":
                    int_rows.append((int(new_id[a]), cid, vv))
                else:
                    patch_rows[a].append((cid, vv))
                continue
            if len(f) == 3 and k in old_tri:
                fo, t, kind, a = old_tri[k]
                covered_tri[fo] = covered_tri.get(fo, 0) + 1
                if kind == "in":
                    int_rows.append((int(new_id[a]), cid, t))
                else:
                    patch_rows[a].append((cid, t))
                continue
            seen[k] = (cid, f)
    if seen:
        # a new cell's face that meets nothing whole (a layer cell's top or stair-step side under the fill): split in
        # its plane, as the fill's surface split it, and matched triangle by triangle
        tri_seen: dict[tuple, tuple[int, np.ndarray]] = {}
        for _k, (cid, f) in list(seen.items()):
            parts = split(f, P) if len(f) > 3 else [f]
            for t in parts:
                tk = _key(t)
                if tk in tri_seen:
                    c0, t0 = tri_seen.pop(tk)
                    lo_c, f_lo = (c0, t0) if c0 < cid else (cid, t)
                    int_rows.append((lo_c, max(c0, cid), f_lo))
                elif tk in old_tri:
                    fo, tt, kind, a = old_tri[tk]
                    covered_tri[fo] = covered_tri.get(fo, 0) + 1
                    if kind == "in":
                        int_rows.append((int(new_id[a]), cid, tt))
                    else:
                        patch_rows[a].append((cid, tt))
                else:
                    tri_seen[tk] = (cid, t)
        if tri_seen:
            raise RuntimeError(f"{len(tri_seen)} face(s) of the new cells meet nothing (the new cells do not close on "
                               "the cells round them)")
    for f in hole_faces.tolist():
        sz_f = int(m["size"][f])
        if f not in covered_whole and not (sz_f > 3 and covered_tri.get(f, 0) == sz_f - 2):
            raise RuntimeError("a face round the hole is not covered by the new cells")
    kept_int = np.flatnonzero(keep[own[:ni]] & keep[nei])
    rows = [(int(new_id[own[f]]), int(new_id[nei[f]]), None, int(f)) for f in kept_int.tolist()]
    rows += [(o, n_, v, -1) for o, n_, v in int_rows]
    rows.sort(key=lambda r: (r[0], r[1]))
    out_v: list[np.ndarray] = []
    out_o: list[int] = []
    out_n: list[int] = []
    for o, n_, v, f in rows:
        out_v.append(verts[start[f]:start[f] + size[f]] if f >= 0 else np.asarray(v, np.int64))
        out_o.append(o)
        out_n.append(n_)
    new_patches = []
    for pi, p in enumerate(patches):
        s0 = len(out_v)
        fs = np.arange(p["startFace"], p["startFace"] + p["nFaces"])
        for f in fs[keep[own[fs]]].tolist():
            out_v.append(verts[start[f]:start[f] + size[f]])
            out_o.append(int(new_id[own[f]]))
        for c, t in patch_rows[pi]:
            out_v.append(np.asarray(t, np.int64))
            out_o.append(int(c))
        new_patches.append({**p, "startFace": s0, "nFaces": len(out_v) - s0})
    sz = np.array([len(v) for v in out_v], np.int64)
    V = np.concatenate(out_v).astype(np.int64)
    used = np.unique(V)
    remap = np.full(len(P), -1, np.int64)
    remap[used] = np.arange(len(used))
    return {"points": P[used], "verts": remap[V], "start": np.r_[0, np.cumsum(sz)[:-1]], "size": sz,
            "owner": np.asarray(out_o, np.int64), "neighbour": np.asarray(out_n, np.int64), "patches": new_patches,
            "n_cells": K + len(cells), "kept_cells": K, "n_internal": len(out_n),
            "point_of_old": remap[:len(m["points"])]}


def _keyv(v) -> tuple:
    return tuple(sorted(int(x) for x in v))


def _round_spots(m: dict, kind: np.ndarray, area: np.ndarray, cc: np.ndarray, mm: dict, v1: np.ndarray,
                 faces: np.ndarray) -> np.ndarray:
    """bool per cell of `m`: the kept cells (not layer cells, not in `area`: the caller puts the cubes there too, and
    the cells on their square faces)
    within SPOT_REACH of the new cells' own edge of each face in `faces` (faces of the stitched mesh `mm`, `v1` its
    cell volumes)."""
    out = np.zeros(int(m["n_cells"]), bool)
    if not len(faces):
        return out
    from scipy.spatial import cKDTree
    ni = len(mm["neighbour"])
    free = np.flatnonzero(~area & (kind != PRISM))
    if not len(free):
        return out
    tree = cKDTree(cc[free])
    for f in np.asarray(faces, np.int64).tolist():
        x = mm["points"][_face(mm, f)].mean(axis=0)
        cs = [int(mm["owner"][f])] + ([int(mm["neighbour"][f])] if f < ni else [])
        h = 2.0 * float(np.cbrt(max(abs(float(v1[c])) for c in cs)))       # a tetrahedron's edge from its volume
        out[free[tree.query_ball_point(x, SPOT_REACH * h)]] = True
    return out


def rework_layers(case_dir, where: dict, args: dict, *, wall_points_mm: np.ndarray | None = None,
                  reach_mm: float | None = None, limit_deg: float = 65.0, threads: int = 1) -> dict:
    """The layers redone in the area: args n (count), first_mm, growth (each defaults to what the area's stacks
    have). Border columns are kept point for point; the new stack eases to them; the fill above is redone. Never
    raises; written only when finished. Same record as `rework`, with "layers" (asked, built: count, first, total)."""
    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engines.bodyfit import band_mend as BM
    from meshpipeline.engines.bodyfit.hexcore_block import read_boundary
    t0 = time.monotonic()
    rec: dict[str, Any] = {"rule": RULE, "tool": "layers", "where": where, "ok": False, "changed": False}
    pm = Path(case_dir) / "constant" / "polyMesh"
    try:
        m = CM.read(case_dir)
        if m is None:
            rec["why"] = "the mesh could not be read"
            return rec
        patches = read_boundary(pm)
        kind = CM.kind_of_cells(m)
        vol, cc = CM.volumes_and_centres(m)
        picked = area_cells(m, where, cc=cc, wall_points_mm=wall_points_mm, reach_mm=reach_mm)
        probe = layer_area(m, kind, patches, picked, 0.0, cc=cc)
        if not len(probe["wall_faces"]):
            rec["why"] = "the area holds no wall to grow layers on"
            return rec
        # what the area's stacks have now
        P = m["points"]
        cols = probe["columns"]["points"]
        nodes = np.unique(np.array([_face(m, f) for f in probe["wall_faces"].tolist()]))
        counts = np.array([len(cols.get(int(v), [v])) - 1 for v in nodes])
        firsts = np.array([np.linalg.norm(P[cols[int(v)][1]] - P[int(v)]) * 1000 for v in nodes
                           if len(cols.get(int(v), [])) > 1])
        totals = np.array([np.linalg.norm(P[cols[int(v)][-1]] - P[int(v)]) * 1000 for v in nodes
                           if len(cols.get(int(v), [])) > 1])
        have = {"count": int(np.median(counts)) if len(counts) else 0,
                "first_mm": round(float(np.median(firsts)), 6) if len(firsts) else None,
                "total_mm": round(float(np.median(totals)), 6) if len(totals) else 0.0}
        n = int(args.get("n") or have["count"] or 0)
        first = float(args.get("first_mm") or have["first_mm"] or 0.0)
        if n <= 0 or first <= 0:
            rec["why"] = "the layers tool needs n and first_mm where the area has no layers to take them from"
            return rec
        growth = float(args.get("growth") or _growth_of(have, n, first))
        H = ladder(n, first, growth)
        rec["layers"] = {"had": have, "asked": {"n": n, "first_mm": first, "growth": round(growth, 4),
                                                "total_mm": round(float(H[-1]), 6)}}
        # the band above the stacks first, every cube kept; more room in turn while the area would come out worse
        best = None
        for room in ROOMS:
            la = layer_area(m, kind, patches, picked, float(H[-1]), cc=cc, C=probe["columns"], room=room)
            grown = np.zeros(m["n_cells"], bool)
            for _spot_round in range(SPOT_ROUNDS + 1):
                area, reg = regular_area(m, la["area"] | grown,
                                         (kind == PRISM) & ~np.isin(np.arange(m["n_cells"]), la["col_cells"]), patches)
                if reg.get("pinched_left"):
                    rec["why"] = "the area touches itself at points no cell round them could take out"
                    break
                if not np.all(area[la["col_cells"]]):
                    rec["why"] = "making the area regular would cut a stack halfway"
                    break
                rec["area"] = {"cells_picked": int(picked.sum()), "wall_faces": int(len(la["wall_faces"])),
                               "layer_cells_redone": int(len(la["col_cells"])), "cells_redone": int(area.sum()),
                               "regular": reg, **la["kept"], "room": room, "spot_cells": int(grown.sum())}
                no0 = BM.face_non_ortho(m, P, cc)
                touch = _faces_of(m, area)
                rec["before"] = {"cells": int(m["n_cells"]), "area_worst_non_ortho": round(float(no0[touch].max()), 3),
                                 "worst_non_ortho": round(float(no0.max()), 3)}
                lo, hi = cc[area].min(axis=0) * 1000.0, cc[area].max(axis=0) * 1000.0
                rec["area"]["box_mm"] = [round(float(x), 3) for x in (*lo, *hi)]
                aim = min(float(limit_deg), max(float(rec["before"]["area_worst_non_ortho"]), TET_FLOOR_DEG))
                rec["aim_non_ortho"] = round(aim, 3)
                inner = cc[area] * 1000.0
                inner_size = edge_size(m, np.flatnonzero(area)) * 1000.0
                scale = 1.0
                got = False
                abest = None
                t_from = len(rec.get("tries", []))
                for _try in range(LOWER_TRIES + 1):
                    NC = new_columns(m, la, area, n, first, growth, scale)
                    Pn = NC["points_mm"] / 1000.0
                    P_ext = np.vstack([P, Pn])
                    lay_cells, tops = column_cells(NC)
                    lay_cells = _orient_cells(P_ext, lay_cells)
                    T_fill = fill_surface(m, area, patches, la, NC, lay_cells, tops, P_ext)
                    for growth_f, algo in FILL_TRIES:
                        t1 = time.monotonic()
                        try:
                            size_at = graded_size(T_fill, P_ext, None, inner, inner_size, growth=growth_f)
                            F = fill(P_ext, T_fill, size_at, optimise=True, threads=threads, algorithm=algo)
                            Pf = np.vstack([Pn, np.asarray(F["points_mm"], float).reshape(-1, 3) / 1000.0])
                            # the fill numbered its new points after P_ext: they follow the new column points
                            tet_cells = _orient_cells(np.vstack([P, Pf]), [[t[[1, 2, 3]], t[[0, 3, 2]], t[[0, 1, 3]],
                                                                            t[[0, 2, 1]]] for t in F["tets"]])
                            M = stitch_cells(m, patches, area, Pf, lay_cells + tet_cells)
                        except Exception as exc:  # noqa: BLE001 - the next fill is tried; a stack too tall is lowered
                            rec.setdefault("tries", []).append({"scale": round(scale, 3), "growth": growth_f,
                                                                "algorithm": algo,
                                                                "why": f"{type(exc).__name__}: {exc}"[:200]})
                            continue
                        mm = {"points": M["points"], "verts": M["verts"], "start": M["start"], "size": M["size"],
                              "owner": M["owner"], "neighbour": M["neighbour"][:M["n_internal"]], "n_cells": M["n_cells"]}
                        new_cells = np.zeros(mm["n_cells"], bool)
                        new_cells[M["kept_cells"]:] = True
                        v1, c1, ring = _after(vol, cc, int(M["kept_cells"]), np.flatnonzero(~area), mm, new_cells)
                        if np.any(v1[ring] <= 0):
                            rec.setdefault("tries", []).append({"scale": round(scale, 3), "growth": growth_f,
                                                                "algorithm": algo, "why": "a new cell turned inside out"})
                            continue
                        # the fill's own inner points moved where a face is past the aim (the kept cells and every new
                        # layer point pinned: the layers are as built)
                        k3 = np.full(mm["n_cells"], HEX, np.int64)
                        k3[M["kept_cells"] + len(lay_cells):] = TET
                        k3[M["kept_cells"]:M["kept_cells"] + len(lay_cells)] = PRISM
                        fnew = _faces_of(mm, new_cells)
                        only3 = np.zeros(len(mm["neighbour"]), bool)
                        only3[fnew] = True
                        over = int((BM.non_ortho_faces(mm, mm["points"], c1, fnew) > aim).sum())
                        if 0 < over <= MEND_FACES_MAX:
                            X3, r3 = BM.mend_points(mm, aim, kind=k3, faces=only3, local=True)
                            if r3.get("changed"):
                                M["points"] = mm["points"] = X3
                                v1, c1, ring = _after(vol, cc, int(M["kept_cells"]), np.flatnonzero(~area), mm, new_cells)
                        w = float(BM.non_ortho_faces(mm, mm["points"], c1, fnew).max())
                        rec.setdefault("tries", []).append({"scale": round(scale, 3), "growth": growth_f, "algorithm": algo,
                                                            "area_worst_non_ortho": round(w, 3),
                                                            "seconds": round(time.monotonic() - t1, 2)})
                        got = True
                        if abest is None or w < abest[0]:
                            abest = (w, mm, v1, fnew, c1)
                        if best is None or w < best[0]:
                            best = (w, M, mm, NC, len(lay_cells), v1, c1, area, dict(rec["area"]), dict(rec["before"]),
                                    aim)
                        mine = rec["tries"][t_from:]
                        ws = [t["area_worst_non_ortho"] for t in mine if "area_worst_non_ortho" in t]
                        if w <= aim or (len(mine) >= ENOUGH_TRIES and min(ws) <= float(limit_deg)) or _stale(ws):
                            break
                    if got:
                        break
                    scale *= LOWER_FACTOR
                # the spots aim at the area's own worst before, not just the limit (lab Ahmed R2: 58.0 -> 62.7 degrees
                # with the band alone, inside the limit, where the old wide area gave 57.3)
                bar = float(rec["before"]["area_worst_non_ortho"])
                if abest is None or abest[0] <= bar + 1e-9:
                    break
                # the faces past the bar: the kept cells round each (not the layers) join the area, filled again
                _w, amm, av1, afnew, ac1 = abest
                bad = afnew[BM.non_ortho_faces(amm, amm["points"], ac1, afnew) > bar]
                more = _round_spots(m, kind, area | grown | la["never"], cc, amm, av1, bad)   # never a cube
                rec.setdefault("spots", []).append({"room": room, "faces": int(len(bad)),
                                                     "cells_taken": int(more.sum())})
                if not more.any():
                    break
                grown |= more
            # the band alone is enough when the area comes out no worse than it was (or within the limit); else more
            # room, and the best of all is kept
            if best is not None and best[0] <= max(float(limit_deg), float(best[9]["area_worst_non_ortho"])) + 1e-9:
                break
        if best is None:
            if rec.get("tries") or not rec.get("why"):
                rec["why"] = "the new layers could not be built in the room the area gives: " + "; ".join(
                    t.get("why", "") for t in rec.get("tries", []))
            return rec
        rec.pop("why", None)
        w, M, mm, NC, n_lay, v1, c1, area, rec["area"], rec["before"], aim = best
        rec["aim_non_ortho"] = round(aim, 3)
        new_cells = np.zeros(mm["n_cells"], bool)
        new_cells[M["kept_cells"]:] = True
        fnew = _faces_of(mm, new_cells)
        no1 = np.zeros(len(mm["neighbour"]))
        no1[fnew] = BM.non_ortho_faces(mm, mm["points"], c1, fnew)
        k1 = CM.kind_of_cells(mm)
        free = ~NC["pinned"]
        built_tot = [float(np.linalg.norm(_new_point(NC, mm, M, NC["ids"][v][-1])
                                          - _new_point(NC, mm, M, NC["ids"][v][0]))) * 1000
                     for v in NC["nodes"][free].tolist()]
        rec["layers"]["built"] = {"cells": int(n_lay), "prisms": int((k1[new_cells] == PRISM).sum()),
                                  "border_nodes_kept": int(NC["pinned"].sum()),
                                  "total_mm_median": round(float(np.median(built_tot)), 6) if built_tot else 0.0,
                                  "lowered_to": round(float(scale), 3)}
        rec["after"] = {"cells": int(mm["n_cells"]), "area_cells": int(new_cells.sum()),
                        "area_worst_non_ortho": round(float(no1[fnew].max()), 3),
                        "worst_non_ortho": round(max(float(no1[fnew].max()), _worst_kept(m, area, no0)), 3)}
        rec["outside"] = outside_same(m, area, {**mm, "point_of_old": M["point_of_old"]}, vol)
        if rec["outside"]["cells_changed_outside"] or not rec["outside"]["kept_points_identical"]:
            rec["why"] = "a cell outside the area changed: not written"
            return rec
        if _worse(rec, limit_deg):
            return rec
        rec["views"] = area_views(mm, new_cells, no1, c1)
        pn = NC["nodes"][NC["pinned"]]
        if len(pn):
            # where the new stack eases into a kept one: the wall point of the edge stack nearest the area's middle,
            # framed by a few stack heights so the layers show
            mid = np.asarray(rec["views"][0]["at_mm"], float)
            at = P[pn] * 1000.0
            i = int(np.argmin(np.linalg.norm(at - mid, axis=1)))
            tot = float(rec["layers"]["built"].get("total_mm_median") or 0.0)
            rec["views"].append({"what": "the layers where the new stack meets the kept ones",
                                 "at_mm": [round(float(x), 3) for x in at[i]],
                                 "radius_mm": round(max(4.0 * tot, 0.2), 3)})
        write(pm, M)
        rec["_made"] = (area, new_cells)
        rec.update(ok=True, changed=True, how="layers grown again in the area, the fill above redone")
        return rec
    except Exception as exc:  # noqa: BLE001 - local fix, never fatal: the mesh stays exactly as it was
        logger.warning("local rework (layers): not applied", exc_info=True)
        rec.update(ok=False, changed=False, why=f"{type(exc).__name__}: {str(exc)[:300]}")
        return rec
    finally:
        rec["seconds"] = round(time.monotonic() - t0, 2)


def _new_point(NC: dict, mm: dict, M: dict, pid: int) -> np.ndarray:
    """A column point (old or new) where it is in the stitched mesh (metres)."""
    n_old = len(M["point_of_old"])
    if pid < n_old:
        return mm["points"][M["point_of_old"][pid]]
    return NC["points_mm"][pid - n_old] / 1000.0


def _growth_of(have: dict, n: int, first: float) -> float:
    """The growth that keeps the stack's total where it is with n layers from `first` (1.2 when there is none)."""
    tot = float(have.get("total_mm") or 0.0)
    if tot <= first * n:
        return 1.2 if not tot else 1.0
    lo, hi = 1.0, 3.0
    for _ in range(60):
        g = 0.5 * (lo + hi)
        if float(ladder(n, first, g)[-1]) < tot:
            lo = g
        else:
            hi = g
    return 0.5 * (lo + hi)


def fill_surface(m: dict, area: np.ndarray, patches: list[dict], la: dict, NC: dict,
                 lay_cells: list[list[np.ndarray]], tops: np.ndarray, P_ext: np.ndarray) -> np.ndarray:
    """The closed surface the tetrahedra fill: the hole's faces (split into triangles) that no new layer cell covers,
    and the new layer top."""
    covered = set()
    for faces in lay_cells:
        for f in faces:
            covered.add(_keyv(f))
    hole_keys = set()
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    io, inn = area[own[:ni]], area[nei]
    rows = []
    for f in np.r_[np.flatnonzero(io ^ inn), np.flatnonzero(area[own[ni:]]) + ni].tolist():
        v = _face(m, f)
        hole_keys.add(_keyv(v))
        if _keyv(v) in covered:
            continue
        if f < ni and area[own[f]]:
            v = v[::-1]
        tris = split(v, P_ext)
        if len(v) > 3 and all(_key(t) in covered for t in tris):
            continue
        rows += [t for t in tris if _key(t) not in covered]
    # the new layer cells' faces that meet no other new layer cell and no face round the hole: their tops and the
    # sides of their stair-steps (a quad split in two, as the stitch splits it)
    cnt: dict[tuple, int] = {}
    first: dict[tuple, np.ndarray] = {}
    for faces in lay_cells:
        for f in faces:
            k = _keyv(f)
            cnt[k] = cnt.get(k, 0) + 1
            first.setdefault(k, f)
    for k, c in cnt.items():
        if c == 1 and k not in hole_keys:
            rows += split(first[k], P_ext)
    # a bare wall node with no layers (count 0) leaves its triangles' tops on the wall: those are the hole's own
    del tops
    return np.asarray(rows, np.int64).reshape(-1, 3)


# =================================================================================================================
# A BUILD'S REWORKS, WHERE THE MESH IS CHECKED (the hex core's runner hands a case holding REWORK_FILE here)
# =================================================================================================================
#: the reworks a build runs on its base build's mesh (written by engineer/routes/hexcore.py beside the copied case)
REWORK_FILE = "rework_spec.json"
#: which rework made each cell of the reworked mesh (0 = the base build), as numpy int16 in the case
MADE_FILE = "rework_cells.npy"
#: each rework's row and the views of each redone area (read back by the route's measure step)
RESULTS_FILE = "rework_results.json"
#: the tools, as the engineer names them
TOOLS = ("remesh_size", "improve_quality", "layers")
#: a close-up of an area's edge is drawn this many of the area's cells wide either side
EDGE_VIEW_CELLS = 8.0


def area_views(mm: dict, new_cells: np.ndarray, no: np.ndarray, cc: np.ndarray) -> list[dict]:
    """The views of a redone area for the checker: the whole area, and close-ups of its edge at the worst face on it
    and at the point of the edge farthest from there (mm)."""
    own, nei = mm["owner"], mm["neighbour"]
    ni = len(nei)
    c_mm = cc[new_cells] * 1000.0
    lo, hi = c_mm.min(axis=0), c_mm.max(axis=0)
    out = [{"what": "the whole redone area", "at_mm": [round(float(x), 3) for x in 0.5 * (lo + hi)],
            "radius_mm": round(float(0.5 * np.linalg.norm(hi - lo)) * 1.1 + 1e-3, 3)}]
    border = np.flatnonzero(new_cells[own[:ni]] ^ new_cells[nei])
    if not len(border):
        return out
    fid = np.repeat(np.arange(len(own)), mm["size"])
    sel = np.isin(fid, border)
    sums = np.zeros((len(own), 3))
    np.add.at(sums, fid[sel], mm["points"][mm["verts"][sel]])
    fc = sums[border] / mm["size"][border][:, None] * 1000.0
    size = float(np.median(edge_size(mm, np.flatnonzero(new_cells)))) * 1000.0
    w = int(np.argmax(no[border]))
    far = int(np.argmax(np.linalg.norm(fc - fc[w], axis=1)))
    for i, what in ((w, f"the area's edge at its worst face ({float(no[border[w]]):.1f} degrees)"),
                    (far, "the area's edge on the far side")):
        out.append({"what": what, "at_mm": [round(float(x), 3) for x in fc[i]],
                    "radius_mm": round(EDGE_VIEW_CELLS * size, 3)})
    return out


def _where_words(where: dict) -> str:
    if where.get("faces"):
        return ", ".join(map(str, where["faces"]))
    if where.get("box") is not None:
        return "the box " + ", ".join(f"{float(v):g}" for v in where["box"]) + " mm"
    if where.get("point") is not None:
        return (f"{float(where.get('radius_mm') or 0):g} mm round ("
                + ", ".join(f"{float(v):g}" for v in where["point"]) + ")")
    return "the area"


def _tool_words(tool: str, rec: dict, args: dict) -> str:
    if tool == "remesh_size":
        if rec.get("factor") or (args.get("factor") and not args.get("size_mm")):
            f = float(rec.get("factor") or args["factor"])
            md = rec.get("median_mm") or {}
            return (f"cells {f:g}x the size they had" + (f" (middle size {md['had']:g} -> {md['asked']:g} mm)"
                                                          if md else ""))
        t = rec.get("target_mm") or args.get("size_mm")
        return f"cells of {float(t):g} mm" if t else "a new size"
    if tool == "improve_quality":
        return "better cell shapes at the size it had"
    if tool == "layers":
        a = (rec.get("layers") or {}).get("asked") or args
        bits = [f"{int(a['n'])} layers" if a.get("n") else "layers"]
        if a.get("first_mm"):
            bits.append(f"from {float(a['first_mm']):g} mm")
        if a.get("growth"):
            bits.append(f"growing {float(a['growth']):g}x")
        return " ".join(bits)
    return str(tool)


#: what can be tried after a rework that did not go through, per tool (the engineer picks; nothing is run for it)
NEXT_STEPS = {
    "layers": "what could get there instead: the same layers over a larger or smaller area, a different count or "
              "first height, or the whole part built again with this stack (a layers command)",
    "remesh_size": "what could get there instead: a gentler size change, a larger area so the size can grade into "
                   "the cells round it, or the whole part built again with this size there (a size command)",
    "improve_quality": "what could get there instead: a larger area, the cells there made smaller first "
                       "(remesh_size), or the whole part built again",
}


def rework_words(c: dict, rec: dict, base: str) -> str:
    """A rework's row, in plain words with its numbers."""
    tw, ww = _tool_words(str(c.get("tool")), rec, c.get("args") or {}), _where_words(c.get("where") or {})
    if not rec.get("changed"):
        said = f"{tw} in {ww} not done: {rec.get('why') or 'nothing to change'}; that area is as it was in {base}"
        if rec.get("why") and not rec.get("ok"):
            said += "; " + NEXT_STEPS.get(str(c.get("tool")), NEXT_STEPS["remesh_size"])
        return said
    b, a = rec.get("before") or {}, rec.get("after") or {}
    o = rec.get("outside") or {}
    redone = (rec.get("area") or {}).get("cells_redone") or (rec.get("area") or {}).get("cells_picked") or 0
    words = (f"{tw} in {ww}: {int(redone):,} cells of {base} redone; worst non-orthogonality there "
             f"{float(b.get('area_worst_non_ortho') or 0):.1f} -> {float(a.get('area_worst_non_ortho') or 0):.1f} "
             f"degrees; the {int(o.get('kept_cells_after') or 0):,} cells outside are exactly as they were "
             f"({float(rec.get('seconds') or 0):.0f} s)")
    cubes = rec.get("cubes") or {}
    if int(cubes.get("cut") or 0):
        steps = [int(x) for x in cubes.get("by_steps") or []]
        most = max((k for k, n in enumerate(steps) if n), default=1)
        words += (f"; {int(cubes['cut']):,} cubes cut into eight"
                  + (f" (up to {most} times, finest at the middle)" if most > 1 else "")
                  + ", 2:1 to the cubes round them like the base build")
        if (rec.get("band") or {}).get("fills"):
            words += "; the thin band of tetrahedra by the wall filled again to meet them"
        side = int((rec.get("outside") or {}).get("kept_with_a_side_point") or 0)
        if side:
            words += f"; {side:,} cells outside took a point in the middle of a side they share (same shape and volume)"
    lay = (rec.get("layers") or {}).get("built")
    if lay:
        words += (f"; {int(lay.get('border_nodes_kept') or 0)} wall points at the edge keep their old stack, the "
                  "new one eases to it")
        if float(lay.get("lowered_to") or 1.0) < 1.0:
            words += f"; the stack was lowered to {float(lay['lowered_to']):.0%} of the asked height to fit the room"
    return words


def _new_errors(before: dict, after: dict) -> str:
    """What checkMesh finds after a rework that it did not find before (plain words), or ''."""
    said = []
    if before.get("mesh_ok", True) and not after.get("mesh_ok"):
        said.append("the mesh no longer passes: " + ", ".join(after.get("failed_check_names") or ["a check failed"]))
    if len(after.get("fatal") or []) > len(before.get("fatal") or []):
        said.append("new fatal defects: " + "; ".join(map(str, (after.get("fatal") or [])[:3])))
    elif int(after.get("failed_checks") or 0) > int(before.get("failed_checks") or 0) and not said:
        said.append(f"{int(after['failed_checks'])} checks fail against {int(before.get('failed_checks') or 0)} before")
    return "; ".join(said)


NO_CHECK = "checkMesh could not run where the mesh is, so the rework could not be checked"


def _start_check(ws: Path, bashrc: str, check_mesh):
    """checkMesh of the case's mesh as it is now, on a copy, in a thread: returns a call that waits for it."""
    import shutil
    import threading
    bc = ws / "_base_check"
    shutil.rmtree(bc, ignore_errors=True)
    got: dict = {}
    try:
        shutil.copytree(ws / "constant" / "polyMesh", bc / "constant" / "polyMesh")
        shutil.copytree(ws / "system", bc / "system")
    except OSError:
        shutil.rmtree(bc, ignore_errors=True)
        return lambda: check_mesh(ws, bashrc=bashrc)

    def run() -> None:
        try:
            got["q"] = check_mesh(bc, bashrc=bashrc)
        except Exception:  # noqa: BLE001 - an unmeasured base is said by its missing numbers
            logger.warning("rework: base checkMesh failed", exc_info=True)

    th = threading.Thread(target=run, daemon=True)
    th.start()

    def wait() -> dict:
        th.join()
        shutil.rmtree(bc, ignore_errors=True)
        return dict(got.get("q") or {})
    return wait


def run_reworks(workspace, *, bashrc: str) -> dict:
    """The reworks in workspace/REWORK_FILE run on the case's mesh one after another, each checked with checkMesh
    and undone when the check finds an error it did not find before; then the mesh's quality record written as a
    build writes it. A rework that cannot finish never ends the run: its area stays as it was and its row says why."""
    import json
    import shutil

    from meshpipeline.engines import cell_census as CC
    from meshpipeline.engines.bodyfit import plan as PL
    from meshpipeline.engines.bodyfit import runner as R
    from meshpipeline.engines.bodyfit.foam_exec import check_mesh
    from meshpipeline.engines.cfd_cell_measures import kind_volume_shares
    from meshpipeline.sandbox.safe_exec import describe_native_result
    ws = Path(workspace)
    t0 = time.monotonic()
    spec = json.loads((ws / REWORK_FILE).read_text())
    base = str(spec.get("base") or "the base build")
    limit = float(spec.get("limit_deg") or 65.0)
    pm = ws / "constant" / "polyMesh"
    try:
        q0 = json.loads((ws / R.QUALITY_FILE).read_text())
    except (OSError, ValueError):
        q0 = {}
    # the base checked again here, by the same checkMesh that checks each rework (the record that came with the
    # case may be another machine's) - on a copy, while the first rework is worked out
    (ws / R.QUALITY_FILE).unlink(missing_ok=True)
    base_check = _start_check(ws, bashrc, check_mesh)
    now: dict | None = None
    rows: list[dict] = []
    views: list[dict] = []
    keep = ws / "_rework_keep"
    todo = list(spec.get("reworks") or [])
    # which rework made each cell of the mesh (0 = the base build), for the pictures of each area's edge
    (ws / MADE_FILE).unlink(missing_ok=True)
    made: np.ndarray | None = None
    for k, c in enumerate(todo, start=1):
        tool, where, args = str(c.get("tool") or ""), dict(c.get("where") or {}), dict(c.get("args") or {})
        wp = np.asarray(c["wall_points_mm"], float) if c.get("wall_points_mm") else None
        shutil.rmtree(keep, ignore_errors=True)
        shutil.copytree(pm, keep)
        try:
            if tool == "layers":
                rec = rework_layers(ws, where, args, wall_points_mm=wp, reach_mm=c.get("reach_mm"), limit_deg=limit)
            else:
                rec = rework(ws, where, tool, args, wall_points_mm=wp, reach_mm=c.get("reach_mm"), limit_deg=limit)
        except Exception as exc:  # noqa: BLE001 - local fix, never fatal (rework itself never raises; belt and braces)
            rec = {"ok": False, "changed": False, "why": f"{type(exc).__name__}: {str(exc)[:200]}"}
        if now is None:
            now = base_check()
            if not now.get("cells"):
                # no checkMesh here: no rework can be checked, so none stays and the mesh is the base's
                if rec.get("changed"):
                    shutil.rmtree(pm, ignore_errors=True)
                    shutil.copytree(keep, pm)
                for c2 in todo[k - 1:]:
                    rows.append({"id": c2.get("id"), "op": "rework", "done": False,
                                 "note": rework_words(c2, {"why": NO_CHECK, "ok": True}, base)})
                now, made = q0, None
                break
        if rec.get("changed"):
            (ws / R.QUALITY_FILE).unlink(missing_ok=True)
            q1 = check_mesh(ws, bashrc=bashrc)
            new = _new_errors(now, q1)
            if new:
                shutil.rmtree(pm, ignore_errors=True)
                shutil.copytree(keep, pm)
                rec.update(ok=False, changed=False, why=f"checkMesh found what it did not before ({new}), so it was "
                                                       "undone")
            else:
                now = q1
                rec["checkmesh"] = {k: q1.get(k) for k in ("mesh_ok", "max_non_ortho", "max_skewness",
                                                            "failed_checks")}
                views += [{**v, "rework": c.get("id"), "rework_index": k, "tool": tool}
                          for v in rec.get("views") or []]
                old, new = rec.get("_made") or (None, None)
                if new is not None:
                    n0 = len(old) if old is not None else len(new)
                    made = made if made is not None and len(made) == n0 else np.zeros(n0, np.int16)
                    if old is not None:
                        made = np.concatenate([made[~old], np.zeros(len(new) - int((~old).sum()), np.int16)])
                    made[np.asarray(new, bool)] = k
        shutil.rmtree(keep, ignore_errors=True)
        rows.append({"id": c.get("id"), "op": "rework", "done": bool(rec.get("changed")),
                     "note": rework_words(c, rec, base),
                     "record": {k: rec.get(k) for k in ("tool", "area", "before", "after", "outside", "layers",
                                                        "checkmesh", "seconds", "why") if rec.get(k) is not None}})
    # the mesh's record, as a build writes it: the check, the layer census, the kinds
    (ws / R.QUALITY_FILE).unlink(missing_ok=True)
    if now is None:
        now = base_check()
    # `now` is the check of the mesh as it stands (the last rework kept, or the base)
    q = {**q0, **now}
    pspec = PL.read_spec(ws) or {}
    try:
        q.update(R._census(ws, [str(pspec.get("wall_name") or "wall")], int(pspec.get("layers") or 0),
                           pspec.get("first_m")))
    except Exception:  # noqa: BLE001 - the census is figures; the mesh stands without them
        logger.warning("rework: layer census failed", exc_info=True)
    q["cell_census"] = CC.census(q)
    vshare = kind_volume_shares(ws)
    if vshare:
        q["cell_census_volume_pct"] = vshare
    q.setdefault("bodyfit", {})
    q["bodyfit"] = {**(q.get("bodyfit") or {}), "reworked": {"base": base, "rows": [r["note"] for r in rows]}}
    try:
        R.export_volume_vtk(ws, bashrc=bashrc)
    except Exception:  # noqa: BLE001 - an export never loses a mesh
        logger.warning("rework: foamToVTK failed", exc_info=True)
    (ws / R.QUALITY_FILE).write_text(json.dumps(q, default=str))
    (ws / RESULTS_FILE).write_text(json.dumps({"base": base, "rows": rows, "views": views}, default=str))
    if made is not None:
        np.save(ws / MADE_FILE, made)
    try:
        record = json.loads((ws / R.REPORT_FILE).read_text())
    except (OSError, ValueError):
        record = {}
    record["rework"] = {"base": base, "rows": rows, "seconds": round(time.monotonic() - t0, 1)}
    record["built"] = {"route": "rework", "cells": q.get("cells")}
    (ws / R.REPORT_FILE).write_text(json.dumps(record, indent=1, default=str))
    # this build's own clock (the copied case carried the base build's)
    (ws / R.TIMING_FILE).write_text(json.dumps({
        "rework_s": {str(r["id"]): (r.get("record") or {}).get("seconds") for r in rows},
        "total_s": round(time.monotonic() - t0, 2)}))                    # to the rows' own 0.01 s
    out = describe_native_result(returncode=0, args=[R.MODULE], stage="bodyfit",
                                 output="\n".join(r["note"] for r in rows))
    out.update(quality=q, bodyfit=record, timing={"total_s": round(time.monotonic() - t0, 2)})
    return out
