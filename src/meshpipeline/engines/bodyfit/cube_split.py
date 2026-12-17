# Responsibility: Make the cubes of a built hex core finer where it is asked, as the core itself is made: each cube in
# the area cut into eight cubes (an octree step), one step at a time, never more than one step finer than any cube
# that touches it, and never touching a cell that has to stay as it was.
# Owns: which cells are cubes that can be cut (axis-aligned boxes with eight corners), the level each one is cut to
# (graded inwards from the area's edge), the cut itself (the new corner, edge, face and centre points, the faces of
# the eight cubes, the hanging points the cubes beside them take on their own faces) and the polyMesh it gives.
# Boundaries: pure - a read polyMesh in, a new one out (numpy only); reads and writes no file and judges no result.
# The rework that uses it (the area, the band refilled after it, the checks, the writing) is
# engines/bodyfit/local_rework.py's.
# Collaborates with: engines/bodyfit/local_rework.py (rework: remesh_size finer than the area had),
# engines/bodyfit/hexcore_block.py (point_cells), engines/cfd_cell_measures.py (the reader's mesh dict and kinds).
"""LAD-cfd-tmp96 part 6, FINER CUBES, NOT A BLOB OF TETRAHEDRA (Areen's look bar, 17 Dec: "meshes must look structured",
"refinement: bands, not blobs").

A finer area of a hex core is the core made finer there: each cube is cut into eight, like the octree that made the
core. Nothing else changes shape:

1. ONLY CUBES ARE CUT. An axis-aligned box with eight corners and six square faces. A cube with hanging points of a
   finer neighbour, the cubes of the join (their squares split into triangles), the band's tetrahedra and the layers
   are never cut.
2. GRADED INWARDS, ONE STEP AT A TIME. A cube that shares a point with a cell that must stay as it was (outside the
   area, or a layer) is not cut, so the kept cells keep every point and face. One ring further in, a cube may be cut
   once; two rings in, twice; and so on up to the steps asked. Every cell's size after the cut is at least half the
   largest size of any cell it shares a point with (a 2:1 octree, the core's own rule), so no step is bigger than
   the core's own.
3. THE CUBES BESIDE A CUT CUBE KEEP THEIR SHAPE. A cube that is not cut takes the new points on its own edges and
   faces (hanging points, as the core's own level steps have); it stays the same box.
"""
from __future__ import annotations

import numpy as np

RULE = "LAD-cfd-tmp96"
#: a box's corner is on its bounding box to within this share of its edge
BOX_TOL = 1e-6
#: a cut cube's size may be this much under half its largest neighbour's (rounding only)
RATIO_SLACK = 1e-6

# the eight corners of a box in bit order (x + 2y + 4z): bit 1 = the high side on that axis


def _cell_faces(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """(faces, start): cell c's faces in faces[start[c]:start[c + 1]]."""
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    c = np.concatenate([own, nei]).astype(np.int64)
    f = np.concatenate([np.arange(len(own)), np.arange(ni)]).astype(np.int64)
    o = np.argsort(c, kind="stable")
    return f[o], np.searchsorted(c[o], np.arange(int(m["n_cells"]) + 1))


def boxes(m: dict, cells: np.ndarray, *, triangles: bool = False) -> dict:
    """The given cells that are cubes that can be cut: axis-aligned boxes with no face of three points, every point
    on a corner, an edge's middle, a side's middle (the hanging points of finer neighbours, 2:1) of the cell's
    bounding box, and every face flat on one side (`triangles`: faces of three points allowed too, the join's
    squares split in their plane - such a box is found, not cut). Returns {"ok": bool per given cell, "lattice": (n, 3, 3, 3) point
    numbers at each place of the box's 3 x 3 x 3 lattice (-1 where the cell has no point), "lo", "hi": (n, 3)}."""
    cells = np.asarray(cells, np.int64)
    P, size, start, verts = m["points"], m["size"], m["start"], m["verts"]
    cf, cs = _cell_faces(m)
    n = len(cells)
    ok = np.zeros(n, bool)
    lat = np.full((n, 3, 3, 3), -1, np.int64)
    lo = np.zeros((n, 3))
    hi = np.zeros((n, 3))
    for i, c in enumerate(cells.tolist()):
        fs = cf[cs[c]:cs[c + 1]]
        if len(fs) < 6 or (not triangles and np.any(size[fs] < 4)):
            continue
        loops = [verts[start[f]:start[f] + size[f]] for f in fs.tolist()]
        pts = np.unique(np.concatenate(loops))
        X = P[pts]
        a, b = X.min(axis=0), X.max(axis=0)
        e = b - a
        if np.any(e <= 0):
            continue
        tol = BOX_TOL * float(e.max())
        code = np.full(X.shape, -1, np.int64)
        code[np.abs(X - a) <= tol] = 0
        code[np.abs(X - 0.5 * (a + b)) <= tol] = 1
        code[np.abs(X - b) <= tol] = 2
        if np.any(code < 0) or not np.all(np.any(code != 1, axis=1)):
            continue                                                   # off the lattice, or inside the box
        if int(np.all(code != 1, axis=1).sum()) != 8:
            continue                                                   # the eight corners
        where = dict(zip(pts.tolist(), code.tolist(), strict=True))
        flat = True
        for loop in loops:
            cl = np.array([where[int(p)] for p in loop.tolist()])
            if not any(np.all(cl[:, k] == cl[0, k]) and cl[0, k] != 1 for k in range(3)):
                flat = False
                break
        if not flat:
            continue
        lat[i, code[:, 0], code[:, 1], code[:, 2]] = pts
        lo[i], hi[i] = a, b
        ok[i] = True
    return {"ok": ok, "lattice": lat, "lo": lo, "hi": hi}


def triangle_cells(m: dict) -> np.ndarray:
    """bool per cell: the cell has a face of three points (a tetrahedron, a prism, a pyramid, a cube of the join)."""
    own, nei, size = m["owner"], m["neighbour"], m["size"]
    ni = len(nei)
    t = np.zeros(int(m["n_cells"]), bool)
    tri = size == 3
    t[own[tri]] = True
    t[nei[tri[:ni]]] = True
    return t


def _rings(m: dict, seed: np.ndarray, most: int) -> np.ndarray:
    """Each cell's rings (by shared points) from the seed cells: 0 on them, up to `most` + 1 (farther)."""
    from meshpipeline.engines.bodyfit.hexcore_block import point_cells
    pc, ptr = point_cells(m)
    owner_of = np.repeat(np.arange(len(ptr) - 1), np.diff(ptr))     # the point of each (point, cell) entry
    d = np.full(int(m["n_cells"]), most + 1, np.int64)
    d[seed] = 0
    front = np.asarray(seed, bool).copy()
    for r in range(1, most + 1):
        hot = np.zeros(len(ptr) - 1, bool)
        hot[owner_of[front[pc]]] = True                           # points of the front's cells
        nxt = np.zeros_like(front)
        nxt[pc[hot[owner_of]]] = True
        nxt &= d > r
        d[nxt] = r
        front = nxt
        if not front.any():
            break
    return d


def plan_levels(m: dict, area: np.ndarray, frozen: np.ndarray, want: np.ndarray, size_m: np.ndarray,
                cube: np.ndarray, loose: np.ndarray, rim: bool = False) -> np.ndarray:
    """How many times each cell is cut (0 for all but cubes). `area`: the cells that may change; `frozen`: cells that
    must keep every point (outside the area, the layers); `want`: the steps asked per cell; `size_m`: each cell's
    size; `cube`: the cubes that can be cut; `loose`: cells left out of the size rule (the band, filled again after).
    A cube is cut at most (its rings from a frozen cell - 1) times (`rim`: its rings, so the cubes on the area's
    edge are cut once too and a frozen cell beside them takes a point in the middle of a side it shares - its shape,
    volume and every point it had stay), and to no less than half the size of any cell it shares a point with."""
    from meshpipeline.engines.bodyfit.hexcore_block import point_cells
    top = int(max(int(want.max(initial=0)), 0))
    lvl = np.zeros(int(m["n_cells"]), np.int64)
    can = area & cube & ~frozen
    if top <= 0 or not can.any():
        return lvl
    d = _rings(m, frozen | ~area, top + 1)
    lvl[can] = np.clip(np.minimum(d[can] - (0 if rim else 1), want[can]), 0, top)
    pc, ptr = point_cells(m)
    owner_of = np.repeat(np.arange(len(ptr) - 1), np.diff(ptr))
    rule = ~loose
    for _ in range(4 * top + 8):
        h = size_m / np.exp2(lvl)
        hv = np.where(rule[pc], h[pc], 0.0)
        pmax = np.zeros(len(ptr) - 1)
        np.maximum.at(pmax, owner_of, hv)                          # the largest cell round each point
        cmax = np.zeros(len(lvl))
        np.maximum.at(cmax, pc, pmax[owner_of])                    # ... round each cell's points
        bad = (lvl > 0) & (h < 0.5 * cmax * (1.0 - RATIO_SLACK))
        if not bad.any():
            break
        lvl[bad] -= 1
    return lvl


def split_once(m: dict, patches: list[dict], cells: np.ndarray, B: dict) -> dict:
    """Each given cube cut into eight (B: boxes() of them, all ok). The cells not cut keep their order (first); cube
    i's eight new cells follow at K + 8 i + bits. A side of a cube that is one face becomes four; a side already in
    four faces (a finer neighbour) gives each face to the new cube behind it. Returns the mesh as local_rework.write
    takes it with {"old_to_new" (-1 for a cut cube), "first_child" (K), "cut" (the cut cells, old numbers)}."""
    P, own, nei, start, size, verts = (m["points"], m["owner"], m["neighbour"], m["start"], m["size"],
                                      np.asarray(m["verts"], np.int64))
    ni, nf, nc = len(nei), len(own), int(m["n_cells"])
    cells = np.asarray(cells, np.int64)
    is_cut = np.zeros(nc, bool)
    is_cut[cells] = True
    sidx = np.full(nc, -1, np.int64)
    sidx[cells] = np.arange(len(cells))
    K = nc - len(cells)
    new_id = np.full(nc, -1, np.int64)
    new_id[~is_cut] = np.arange(K)
    nP = len(P)
    newP: list[np.ndarray] = []
    at: dict[tuple[int, ...], int] = {}
    lat = B["lattice"].copy()
    for s in range(len(cells)):
        L0 = B["lattice"][s]
        for a, b, c in zip(*np.nonzero(lat[s] < 0), strict=True):
            # a new point: the mean of the corners round it (an edge's two, a side's four, the cube's eight), keyed by
            # those corners so the cubes either side make the same point
            ones = [k for k, x in enumerate((a, b, c)) if x == 1]
            ends = []
            for pick in np.ndindex(*([2] * len(ones))):
                q = [a, b, c]
                for k, x in zip(ones, pick, strict=True):
                    q[k] = 2 * x
                ends.append(int(L0[q[0], q[1], q[2]]))
            key = tuple(sorted(ends))
            pid = at.get(key) if len(ones) < 3 else None
            if pid is None:
                pid = nP + len(newP)
                newP.append(P[list(key)].mean(axis=0))
                if len(ones) < 3:
                    at[key] = pid
            lat[s, a, b, c] = pid
    # each cut cube's edges with a new middle point: (corner, corner) -> the point, for the faces round them
    edge_mid: dict[tuple[int, int], int] = {}
    for s in range(len(cells)):
        L = lat[s]
        for ax in range(3):
            u, v = (ax + 1) % 3, (ax + 2) % 3
            for cu in (0, 2):
                for cv in (0, 2):
                    q0, q1, qm = [0, 0, 0], [0, 0, 0], [0, 0, 0]
                    q0[u] = q1[u] = qm[u] = cu
                    q0[v] = q1[v] = qm[v] = cv
                    q0[ax], q1[ax], qm[ax] = 0, 2, 1
                    mid = int(L[tuple(qm)])
                    if mid >= nP:
                        a_, b_ = int(L[tuple(q0)]), int(L[tuple(q1)])
                        edge_mid[(a_, b_) if a_ < b_ else (b_, a_)] = mid
    code_of = [dict(zip(lat[s].reshape(-1).tolist(), np.ndindex(3, 3, 3), strict=True)) for s in range(len(cells))]

    def quad(s: int, ax: int, val: int, i: int, j: int) -> np.ndarray:
        """The square of cube s's lattice at `val` on axis `ax`, cell (i, j) on the other two, facing +ax."""
        u, v = (ax + 1) % 3, (ax + 2) % 3
        out = []
        for du, dv in ((0, 0), (1, 0), (1, 1), (0, 1)):
            q = [0, 0, 0]
            q[ax], q[u], q[v] = val, i + du, j + dv
            out.append(lat[s, q[0], q[1], q[2]])
        return np.asarray(out, np.int64)

    def child(s: int, bits) -> int:
        return K + 8 * s + int(bits[0]) + 2 * int(bits[1]) + 4 * int(bits[2])

    def place(s: int, pts: np.ndarray) -> list[int]:
        """The child of cube s behind a square on these points (its lowest lattice place per axis)."""
        abc = np.array([code_of[s][int(p)] for p in pts.tolist()])
        return [int(x >= 1) for x in abc.min(axis=0)]

    int_o: list[int] = []
    int_n: list[int] = []
    int_v: list[np.ndarray] = []
    bnd: list[list[tuple[int, np.ndarray]]] = [[] for _ in patches]
    patch_of = np.full(nf, -1, np.int64)
    for pi, p in enumerate(patches):
        patch_of[p["startFace"]:p["startFace"] + p["nFaces"]] = pi

    def add(a: int, b: int, loop: np.ndarray) -> None:
        """An internal face facing from cell a to cell b, stored owner < neighbour."""
        if a < b:
            int_o.append(a), int_n.append(b), int_v.append(loop)
        else:
            int_o.append(b), int_n.append(a), int_v.append(loop[::-1])

    lat_pt = np.zeros(nP + len(newP), bool)
    lat_pt[lat.reshape(-1)] = True
    for f in range(nf):
        o = int(own[f])
        n = int(nei[f]) if f < ni else -1
        loop = verts[start[f]:start[f] + size[f]]
        if not is_cut[o] and (n < 0 or not is_cut[n]):
            if edge_mid and int(lat_pt[loop].sum()) >= 2:                 # new middle points on its edges
                out = []
                k = len(loop)
                for t in range(k):
                    a, b = int(loop[t]), int(loop[(t + 1) % k])
                    out.append(a)
                    mid = edge_mid.get((a, b) if a < b else (b, a))
                    if mid is not None:
                        out.append(mid)
                loop = np.asarray(out, np.int64)
            if n < 0:
                bnd[patch_of[f]].append((int(new_id[o]), loop))
            else:
                add(int(new_id[o]), int(new_id[n]), loop)
            continue
        c = o if is_cut[o] else n                                          # a cut side
        d = n if c == o else o                                             # the other side (-1: a boundary)
        s = int(sidx[c])
        abc = np.array([code_of[s][int(p)] for p in loop.tolist()])
        ax = next(k for k in range(3) if np.all(abc[:, k] == abc[0, k]) and abc[0, k] != 1)
        val = int(abc[0, ax])
        u, v = (ax + 1) % 3, (ax + 2) % 3
        whole = abc[:, u].min() == 0 and abc[:, u].max() == 2 and abc[:, v].min() == 0 and abc[:, v].max() == 2
        pieces = []
        if whole:
            for i in (0, 1):
                for j in (0, 1):
                    q = quad(s, ax, val, i, j)
                    bits = [0, 0, 0]
                    bits[ax], bits[u], bits[v] = int(val == 2), i, j
                    pieces.append((child(s, bits), q if val == 2 else q[::-1]))
        else:                                                              # a quarter of the side: one child's
            bits = [0, 0, 0]
            bits[ax], bits[u], bits[v] = int(val == 2), int(abc[:, u].min() >= 1), int(abc[:, v].min() >= 1)
            pieces.append((child(s, bits), loop if c == o else loop[::-1]))
        for cc, out_of_c in pieces:
            if d < 0:
                bnd[patch_of[f]].append((cc, out_of_c))
            elif is_cut[d]:
                if not whole:
                    raise RuntimeError("two cubes of different sizes cut in one pass")
                add(cc, child(int(sidx[d]), place(int(sidx[d]), out_of_c)), out_of_c)
            else:
                add(cc, int(new_id[d]), out_of_c)
    for s in range(len(cells)):
        for ax in range(3):
            u, v = (ax + 1) % 3, (ax + 2) % 3
            for i in (0, 1):
                for j in (0, 1):
                    b0 = [0, 0, 0]
                    b0[u], b0[v] = i, j
                    b1 = list(b0)
                    b1[ax] = 1
                    add(child(s, b0), child(s, b1), quad(s, ax, 1, i, j))
    io, inn = np.asarray(int_o, np.int64), np.asarray(int_n, np.int64)
    order = np.lexsort((inn, io))
    out_v = [int_v[i] for i in order.tolist()]
    out_o = io[order].tolist()
    out_n = inn[order].tolist()
    new_patches = []
    for pi, p in enumerate(patches):
        s0 = len(out_v)
        for cell, loop in bnd[pi]:
            out_v.append(loop)
            out_o.append(cell)
        new_patches.append({**p, "startFace": s0, "nFaces": len(out_v) - s0})
    sz = np.array([len(x) for x in out_v], np.int64)
    V = np.concatenate(out_v).astype(np.int64)
    pts = np.vstack([P, np.asarray(newP, float).reshape(-1, 3)])
    return {"points": pts, "verts": V, "start": np.r_[0, np.cumsum(sz)[:-1]], "size": sz,
            "owner": np.asarray(out_o, np.int64), "neighbour": np.asarray(out_n, np.int64),
            "patches": new_patches, "n_cells": K + 8 * len(cells), "n_internal": len(out_n),
            "kept_cells": K, "point_of_old": np.arange(nP), "old_to_new": new_id, "first_child": K, "cut": cells}


def as_read(M: dict) -> dict:
    """A split result as cfd_cell_measures.read gives a mesh (the internal faces' neighbours only)."""
    return {"points": M["points"], "verts": M["verts"], "start": M["start"], "size": M["size"], "owner": M["owner"],
            "neighbour": M["neighbour"][:M["n_internal"]], "n_cells": M["n_cells"]}


def split(m: dict, patches: list[dict], lvl: np.ndarray, size_m: np.ndarray) -> dict:
    """Every cube cut lvl times, one octree step a pass, the largest cubes first (so the two cubes either side of a
    face cut in one pass are the same size). Returns the last pass's mesh with {"old_to_new" (each old cell's new
    number, -1 when it was cut), "new_cells" (bool per new cell: made by a cut), "passes"}."""
    lvl = np.asarray(lvl, np.int64).copy()
    h = np.asarray(size_m, float).copy()
    o2n = np.arange(int(m["n_cells"]))
    made = np.zeros(int(m["n_cells"]), bool)
    M = None
    cur, cur_p = m, patches
    passes = 0
    while lvl.max(initial=0) > 0:
        todo = lvl > 0
        biggest = float(h[todo].max())
        cut = np.flatnonzero(todo & (h > biggest / 1.5))
        B = boxes(cur, cut)
        if not B["ok"].all():
            raise RuntimeError(f"{int((~B['ok']).sum())} cell(s) to cut are not whole cubes")
        M = split_once(cur, cur_p, cut, B)
        nn = M["old_to_new"]
        K = M["first_child"]
        n_new = int(M["n_cells"])
        nl, nh, nmade = np.zeros(n_new, np.int64), np.zeros(n_new), np.zeros(n_new, bool)
        keep = nn >= 0
        nl[nn[keep]], nh[nn[keep]], nmade[nn[keep]] = lvl[keep], h[keep], made[keep]
        nl[K:] = np.repeat(lvl[cut] - 1, 8)
        nh[K:] = np.repeat(h[cut] / 2.0, 8)
        nmade[K:] = True
        o2n = np.where(o2n >= 0, nn[np.maximum(o2n, 0)], -1)
        lvl, h, made = nl, nh, nmade
        cur, cur_p = as_read(M), M["patches"]
        passes += 1
    if M is None:
        return {}
    M["old_to_new"], M["new_cells"], M["passes"] = o2n, made, passes
    return M
