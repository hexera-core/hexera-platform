# Responsibility: Grow the prism layer stack on a closed wall triangulation ourselves (route P): a direction per wall node visible from every face around it, a height per node from the collision and gap rules, a real stair-step where a node has no such direction or no room, every prism checked as it is built; and hand the tet filler the closed triangle surface it must start from.
# Owns: the layer columns, the prisms, the layered/bare split of the wall, the filler surface (layer top + step sides as triangle pairs + bare wall), and the stitching of prisms and filler cells into one polyMesh.
# Boundaries: pure numpy (vtk only for the gap rays); no mesher runs here. Millimetres in, as the mesh script works; the polyMesh is written in metres.
# Collaborates with: engines/bodyfit/bodyfit_mesh.py (route P: build, fill with gmsh, stitch), the hex-core band (which starts from the same filler surface: `LayerStack.filler_surface`).
"""ROUTE P: OUR OWN PRISM LAYERS (LAD-cfd-19).

1. DIRECTION. Each wall node grows its stack along the area-weighted normal turned until it points out of every
   face around it by at least VISIBLE_COS (the visibility cone). A node with no such direction (a knife edge
   sharper than the cone allows) gets no layers. Away from sharp edges the direction is smoothed over a few rings.
2. HEIGHT. One stack (first height, growth, count) scaled per node: cut where two nodes' directions converge (a
   concave corner, at CONVERGE_SHARE of where the tops would meet), where a ray along the direction meets the wall
   again (a gap, a fin root: GAP_SHARE of the gap), and where a layer-top triangle would fold; then no node more
   than NEIGHBOUR_RATIO times its layered neighbour's height. A node under MIN_SCALE gets no layers.
3. STAIR-STEP. A wall triangle is layered when all three of its nodes are; the others are bare wall. Each prism is
   checked as it is built (positive volume on all six corner tetrahedra, its top facing as its base, its top's area
   in a sane band); a triangle with a failing prism becomes bare and the check runs again.
4. THE FILLER SURFACE (`LayerStack.filler_surface`): the layer top over the layered triangles, the step's side quads
   each split into two triangles on the same diagonal the prism uses, and the bare wall - one closed triangle
   surface, facing into the fluid, for a triangle-only filler (gmsh HXT) or the hex-core band.
5. STITCH (`write_polymesh`): prisms (a stepped prism's side is its two triangles: a polyhedron to OpenFOAM) and the
   filler's cells matched face by face into one polyMesh.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

RULE = "LAD-cfd-19"
VISIBLE_COS = 0.17          # about 80 degrees off a face's normal at most
SMOOTH_COS = 0.94           # a node whose faces are all within about 20 degrees of each other is smoothed
SMOOTH_PASSES = 3
CONVERGE_SHARE = 0.4
GAP_SHARE = 0.45
NEIGHBOUR_RATIO = 1.5
MIN_SCALE = 0.05
TOP_AREA_BAND = (0.2, 5.0)
TOP_FACING_COS = 0.3
MAX_REPAIRS = 12
UNTANGLE_PASSES = 12
UNTANGLE_CUT = 0.6


@dataclass
class LayerStack:
    """The built stack on one closed wall (millimetres)."""
    V: np.ndarray                 # (nv, 3) wall nodes
    T: np.ndarray                 # (nt, 3) wall triangles, facing into the fluid
    D: np.ndarray                 # (nv, 3) unit growth direction per node
    s: np.ndarray                 # (nv,) height scale per node, 0 = no layers
    H: np.ndarray                 # (n + 1,) the stack's level heights, H[0] = 0
    layered: np.ndarray           # (nt,) bool: the triangle carries prisms
    record: dict = field(default_factory=dict)

    @property
    def n(self) -> int:
        return len(self.H) - 1

    def column_ids(self) -> np.ndarray:
        """(nv, n + 1) point id of each node's level; level 0 is the wall node itself, -1 where a node has no
        column."""
        nv, n = len(self.V), self.n
        ids = np.full((nv, n + 1), -1, dtype=np.int64)
        ids[:, 0] = np.arange(nv)
        nodes = np.unique(self.T[self.layered].ravel())
        k = nv
        for lev in range(1, n + 1):
            ids[nodes, lev] = np.arange(k, k + len(nodes))
            k += len(nodes)
        return ids

    def points(self) -> np.ndarray:
        """Every point of the stack: the wall nodes, then each layered node's levels 1..n."""
        ids = self.column_ids()
        P = np.zeros((int(ids.max()) + 1, 3))
        P[: len(self.V)] = self.V
        nodes = np.where(ids[:, 1] >= 0)[0] if self.n else np.zeros(0, dtype=np.int64)
        for lev in range(1, self.n + 1):
            P[ids[nodes, lev]] = self.V[nodes] + self.D[nodes] * (self.s[nodes] * self.H[lev])[:, None]
        return P

    def border_edges(self) -> np.ndarray:
        """(m, 2) directed edges (a, b) of layered triangles, in their winding, whose other triangle is bare."""
        E = np.vstack([self.T[:, [0, 1]], self.T[:, [1, 2]], self.T[:, [2, 0]]])
        tri = np.tile(np.arange(len(self.T)), 3)
        key = np.sort(E, axis=1)
        order = np.lexsort((key[:, 1], key[:, 0]))
        ks, ts, es = key[order], tri[order], E[order]
        same = np.all(ks[1:] == ks[:-1], axis=1)
        out = []
        for i in np.where(same)[0]:
            t1, t2 = ts[i], ts[i + 1]
            if self.layered[t1] and not self.layered[t2]:
                out.append(es[i])
            elif self.layered[t2] and not self.layered[t1]:
                out.append(es[i + 1])
        return np.array(out, dtype=np.int64).reshape(-1, 2)

    def filler_surface(self) -> tuple[np.ndarray, np.ndarray]:
        """THE SEAM: (points, triangles) of the closed surface the volume filler starts from, facing into the fluid -
        the layer top over the layered triangles, each step side quad as two triangles on the prism's own diagonal,
        and the bare wall. Points are the stack's own (`points()`), so a filler that keeps them stitches exactly."""
        ids = self.column_ids()
        P = self.points()
        n = self.n
        tops = ids[self.T[self.layered]][:, :, n] if n else self.T[self.layered]
        bare = self.T[~self.layered]
        sides = []
        for a, b in self.border_edges():
            for k in range(n):
                a0, b0, a1, b1 = ids[a, k], ids[b, k], ids[a, k + 1], ids[b, k + 1]
                sides.append((a0, b0, b1))
                sides.append((a0, b1, a1))
        tri = np.vstack([tops, np.array(sides, dtype=np.int64).reshape(-1, 3), bare])
        return P, tri

    def split_sides(self) -> np.ndarray:
        """(m, 3) bool per prism of `prisms()`: its side on edge (a,b), (b,c), (c,a) faces a bare triangle - a step
        side, written as two triangles on the diagonal the filler surface uses."""
        border = {(int(a), int(b)) for a, b in self.border_edges()}
        t = self.T[self.layered]
        per = np.array([[(int(x), int(y)) in border for x, y in ((r[0], r[1]), (r[1], r[2]), (r[2], r[0]))]
                        for r in t], dtype=bool).reshape(-1, 3)
        return np.tile(per, (self.n, 1))

    def prisms(self) -> np.ndarray:
        """(m, 6) prisms (a, b, c bottom; a', b', c' top) of every layered triangle and level."""
        ids = self.column_ids()
        out = []
        for k in range(self.n):
            t = self.T[self.layered]
            out.append(np.hstack([ids[t, k], ids[t, k + 1]]))
        return np.vstack(out) if out else np.zeros((0, 6), dtype=np.int64)


def stack_heights(first: float, growth: float, n: int) -> np.ndarray:
    return np.concatenate([[0.0], np.cumsum(float(first) * float(growth) ** np.arange(int(n)))])


def _face_normals(V, T):
    fn = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    area = 0.5 * np.linalg.norm(fn, axis=1)
    return fn, area


def _edges(T):
    return np.unique(np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1), axis=0)


def directions(V, T, rec: dict) -> tuple[np.ndarray, np.ndarray]:
    """(unit direction per node, visible per node): the area-weighted normal turned into the visibility cone, then
    smoothed over SMOOTH_PASSES rings where the wall is smooth (a smoothing that would leave the cone is undone)."""
    fn, _area = _face_normals(V, T)
    fh = fn / np.maximum(np.linalg.norm(fn, axis=1)[:, None], 1e-300)
    n = np.zeros_like(V)
    for k in range(3):
        np.add.at(n, T[:, k], fn)
    n /= np.maximum(np.linalg.norm(n, axis=1)[:, None], 1e-300)

    def worst(d):
        dots = np.einsum("tkj,tj->tk", d[T], fh)
        w = np.full(len(d), 2.0)
        for k in range(3):
            np.minimum.at(w, T[:, k], dots[:, k])
        return w
    rec["nodes_leaning"] = int((worst(n) < VISIBLE_COS).sum())
    for _ in range(100):
        dots = np.einsum("tkj,tj->tk", n[T], fh)
        bad = dots < VISIBLE_COS
        if not bad.any():
            break
        push = np.zeros_like(n)
        for k in range(3):
            m = bad[:, k]
            np.add.at(push, T[m, k], fh[m] * (VISIBLE_COS - dots[m, k] + 0.02)[:, None])
        n = n + push
        n /= np.maximum(np.linalg.norm(n, axis=1)[:, None], 1e-300)
    # smoothing over a few rings where every face around a node is within SMOOTH_COS of the node's direction
    E = _edges(T)
    smooth = worst(n) >= SMOOTH_COS
    for _ in range(SMOOTH_PASSES):
        acc = np.zeros_like(n)
        np.add.at(acc, E[:, 0], n[E[:, 1]])
        np.add.at(acc, E[:, 1], n[E[:, 0]])
        m = n + 0.5 * acc / np.maximum(np.linalg.norm(acc, axis=1)[:, None], 1e-300)
        m /= np.maximum(np.linalg.norm(m, axis=1)[:, None], 1e-300)
        cand = np.where(smooth[:, None], m, n)
        ok = worst(cand) >= VISIBLE_COS
        n = np.where(ok[:, None], cand, n)
    visible = worst(n) >= VISIBLE_COS
    rec["nodes_without_direction"] = int((~visible).sum())
    return n, visible


def _gap_limits(V, T, D, reach: float, extra=None) -> np.ndarray:
    """The free distance along each node's direction to the wall (inf when nothing is met within reach)."""
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    Vw, Tw = (V, T) if extra is None else extra
    vp = vtk.vtkPoints()
    vp.SetData(numpy_to_vtk(np.ascontiguousarray(Vw, dtype=float), deep=True))
    ca = vtk.vtkCellArray()
    ca.SetCells(len(Tw), numpy_to_vtkIdTypeArray(np.hstack([np.full((len(Tw), 1), 3), Tw]).ravel().astype(np.int64),
                                                 deep=True))
    pd = vtk.vtkPolyData()
    pd.SetPoints(vp)
    pd.SetPolys(ca)
    loc = vtk.vtkStaticCellLocator()
    loc.SetDataSet(pd)
    loc.BuildLocator()
    tt = vtk.reference(0.0)
    xx = [0.0] * 3
    pc = [0.0] * 3
    sid = vtk.reference(0)
    cid = vtk.reference(0)
    eps = 1e-6 * reach
    out = np.full(len(V), np.inf)
    for i in range(len(V)):
        if loc.IntersectWithLine(V[i] + eps * D[i], V[i] + reach * D[i], 1e-12, tt, xx, pc, sid, cid):
            out[i] = float(np.linalg.norm(np.asarray(xx) - V[i]))
    return out


def _prism_ok(P0, P1) -> np.ndarray:
    """(m,) whether each prism (bottom P0 (m,3,3), top P1) is sound: every corner tetrahedron positive, the top facing
    as the bottom, the top's area within TOP_AREA_BAND of the bottom's."""
    nb = np.cross(P0[:, 1] - P0[:, 0], P0[:, 2] - P0[:, 0])
    nt = np.cross(P1[:, 1] - P1[:, 0], P1[:, 2] - P1[:, 0])
    ab, at = np.linalg.norm(nb, axis=1), np.linalg.norm(nt, axis=1)
    ok = (ab > 0) & (at > 0)
    ok &= np.einsum("ij,ij->i", nb, nt) > TOP_FACING_COS * ab * at
    r = at / np.maximum(ab, 1e-300)
    ok &= (r > TOP_AREA_BAND[0]) & (r < TOP_AREA_BAND[1])
    for j in range(3):
        ok &= np.einsum("ij,ij->i", nb, P1[:, j] - P0[:, 0]) > 0
        ok &= np.einsum("ij,ij->i", nt, P0[:, j] - P1[:, 0]) < 0
    return ok


def _seg_hits_tri(A, B, P0, P1, P2) -> np.ndarray:
    """(k,) whether segment A-B crosses triangle (P0, P1, P2) strictly inside both (Moller-Trumbore, vectorised)."""
    d = B - A
    e1, e2 = P1 - P0, P2 - P0
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(det) > 1e-14
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = A - P0
    u = inv * np.einsum("ij,ij->i", s, h)
    q = np.cross(s, e1)
    v = inv * np.einsum("ij,ij->i", d, q)
    w = inv * np.einsum("ij,ij->i", e2, q)
    eps = 1e-9
    return ok & (u > eps) & (v > eps) & (u + v < 1 - eps) & (w > eps) & (w < 1 - eps)


def crossing_triangles(P, F) -> np.ndarray:
    """Indices of the triangles of surface (P, F) that cross another triangle they share no corner with."""
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    vp = vtk.vtkPoints()
    vp.SetData(numpy_to_vtk(np.ascontiguousarray(P, dtype=float), deep=True))
    ca = vtk.vtkCellArray()
    ca.SetCells(len(F), numpy_to_vtkIdTypeArray(np.hstack([np.full((len(F), 1), 3), F]).ravel().astype(np.int64),
                                                deep=True))
    pd = vtk.vtkPolyData()
    pd.SetPoints(vp)
    pd.SetPolys(ca)
    loc = vtk.vtkStaticCellLocator()
    loc.SetDataSet(pd)
    loc.BuildLocator()
    ids = vtk.vtkIdList()
    lo = P[F].min(axis=1)
    hi = P[F].max(axis=1)
    pa, pb = [], []
    for i in range(len(F)):
        ids.Reset()
        loc.FindCellsWithinBounds([lo[i, 0], hi[i, 0], lo[i, 1], hi[i, 1], lo[i, 2], hi[i, 2]], ids)
        for j in range(ids.GetNumberOfIds()):
            k = ids.GetId(j)
            if k > i:
                pa.append(i)
                pb.append(k)
    if not pa:
        return np.zeros(0, dtype=np.int64)
    a = np.array(pa)
    b = np.array(pb)
    share = (F[a][:, :, None] == F[b][:, None, :]).any(axis=(1, 2))
    a, b = a[~share], b[~share]
    hit = np.zeros(len(a), bool)
    for x, y in ((a, b), (b, a)):
        T0 = P[F[y]]
        for e0, e1 in ((0, 1), (1, 2), (2, 0)):
            hit |= _seg_hits_tri(P[F[x][:, e0]], P[F[x][:, e1]], T0[:, 0], T0[:, 1], T0[:, 2])
    return np.unique(np.concatenate([a[hit], b[hit]]))


def _owners_of_filler(stack: LayerStack) -> np.ndarray:
    """The wall triangle each filler triangle stands on: a top its layered triangle, a step side the layered triangle
    of its border edge, a bare triangle itself."""
    tl = np.where(stack.layered)[0]
    out = [tl]
    if stack.n:
        tri_of_edge = {}
        for t_ in tl:
            r = stack.T[t_]
            for x, y in ((r[0], r[1]), (r[1], r[2]), (r[2], r[0])):
                tri_of_edge[(int(x), int(y))] = t_
        sides = [tri_of_edge[(int(a), int(b))] for a, b in stack.border_edges() for _k in range(2 * stack.n)]
        out.append(np.array(sides, dtype=np.int64))
    out.append(np.where(~stack.layered)[0])
    return np.concatenate(out)


def build(V, T, *, first: float, growth: float, n: int, rec: dict | None = None,
          gap_wall=None) -> LayerStack:
    """The stack on a closed wall (V, T facing into the fluid; millimetres). `gap_wall` (V, T): the surface the gap rays
    meet, when it is not the wall itself."""
    rec = {} if rec is None else rec
    V = np.asarray(V, dtype=float)
    T = np.asarray(T, dtype=np.int64)
    H = stack_heights(first, growth, n)
    total = float(H[-1])
    D, visible = directions(V, T, rec)
    E = _edges(T)
    s = np.ones(len(V))
    if total > 0:
        d = V[E[:, 1]] - V[E[:, 0]]
        dn = D[E[:, 1]] - D[E[:, 0]]
        dd = np.einsum("ij,ij->i", d, dn)
        l2 = np.einsum("ij,ij->i", d, d)
        tstar = np.where(dd < 0, -l2 / np.where(dd < 0, dd, -1.0), np.inf)
        lim = np.minimum(1.0, CONVERGE_SHARE * tstar / total)
        np.minimum.at(s, E[:, 0], lim)
        np.minimum.at(s, E[:, 1], lim)
        gap = _gap_limits(V, T, D, 3.0 * total, gap_wall)
        s = np.minimum(s, GAP_SHARE * gap / total)
    s[~visible] = 0.0
    s[s < MIN_SCALE] = 0.0
    # no layered node more than NEIGHBOUR_RATIO times a layered neighbour's height
    for _ in range(200):
        a, b = s[E[:, 0]], s[E[:, 1]]
        both = (a > 0) & (b > 0)
        new = s.copy()
        np.minimum.at(new, E[both, 0], NEIGHBOUR_RATIO * b[both])
        np.minimum.at(new, E[both, 1], NEIGHBOUR_RATIO * a[both])
        if np.allclose(new, s):
            break
        s = new
    s[s < MIN_SCALE] = 0.0
    layered = (s[T] > 0).all(axis=1)
    stack = LayerStack(V=V, T=T, D=D, s=s, H=H, layered=layered, record=rec)
    # every prism checked as it is built; a triangle with a failing prism is bare
    for it in range(MAX_REPAIRS):
        if not stack.layered.any() or n == 0:
            break
        P = stack.points()
        ids = stack.column_ids()
        tl = np.where(stack.layered)[0]
        bad = np.zeros(len(tl), bool)
        for k in range(n):
            P0 = P[ids[T[tl], k]]
            P1 = P[ids[T[tl], k + 1]]
            bad |= ~_prism_ok(P0, P1)
        rec[f"prisms_failed_pass_{it}"] = int(bad.sum())
        if not bad.any():
            break
        stack.layered[tl[bad]] = False
    # the filler surface may not cross itself: where it does (two layer tops meeting across a slot, a top through a
    # step), the stack is cut on the triangles involved, and a node cut under MIN_SCALE has no layers
    for it in range(UNTANGLE_PASSES):
        if not stack.layered.any() or n == 0:
            break
        Pf, F = stack.filler_surface()
        bad = crossing_triangles(Pf, F)
        rec[f"filler_crossings_pass_{it}"] = int(len(bad))
        if not len(bad):
            break
        owners = _owners_of_filler(stack)[bad]
        nodes = np.unique(stack.T[owners].ravel())
        stack.s[nodes] *= UNTANGLE_CUT
        stack.s[stack.s < MIN_SCALE] = 0.0
        stack.layered &= (stack.s[T] > 0).all(axis=1)
        P = stack.points()
        ids = stack.column_ids()
        tl = np.where(stack.layered)[0]
        bad_p = np.zeros(len(tl), bool)
        for k in range(n):
            bad_p |= ~_prism_ok(P[ids[T[tl], k]], P[ids[T[tl], k + 1]])
        stack.layered[tl[bad_p]] = False
    # a node left in no layered triangle has no column
    used = np.zeros(len(V), bool)
    used[T[stack.layered].ravel()] = True
    stack.s = np.where(used, stack.s, 0.0)
    _, area = _face_normals(V, T)
    tot = float(area.sum()) or 1.0
    smin = stack.s[T].min(axis=1)
    rec["wall_bare_share"] = float(area[~stack.layered].sum() / tot)
    rec["wall_full_stack_share"] = float(area[stack.layered & (smin >= 0.999)].sum() / tot)
    rec["wall_reduced_share"] = float(area[stack.layered & (smin < 0.999)].sum() / tot)
    rec["prisms"] = int(stack.layered.sum()) * n
    return stack


# #
# the stitch: prisms + filler cells -> one polyMesh
# #

def _rows_of(tets, prisms, split: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(faces (F, 4) padded with -1, owning cell (F,)) of every cell: tets first (cells 0..), then prisms. `split`
    (m, 3) bool: the prism's side on edge (a,b), (b,c), (c,a) is two triangles (a0, b0, b1), (a0, b1, a1)."""
    rows, own = [], []
    nt = len(tets)

    def add(r, o):
        r = np.asarray(r, dtype=np.int64)
        if r.shape[1] == 3:
            r = np.hstack([r, np.full((len(r), 1), -1, dtype=np.int64)])
        rows.append(r)
        own.append(np.asarray(o, dtype=np.int64))
    for f in ((0, 2, 1), (0, 1, 3), (1, 2, 3), (0, 3, 2)):
        if nt:
            add(tets[:, f], np.arange(nt))
    if len(prisms):
        pc = nt + np.arange(len(prisms))
        a, b, c, a1, b1, c1 = (prisms[:, j] for j in range(6))
        add(np.stack([a, c, b], 1), pc)
        add(np.stack([a1, b1, c1], 1), pc)
        for j, (x0, y0, y1, x1) in enumerate(((a, b, b1, a1), (b, c, c1, b1), (c, a, a1, c1))):
            sp = split[:, j]
            if sp.any():
                add(np.stack([x0[sp], y0[sp], y1[sp]], 1), pc[sp])
                add(np.stack([x0[sp], y1[sp], x1[sp]], 1), pc[sp])
            q = ~sp
            if q.any():
                add(np.stack([x0[q], y0[q], y1[q], x1[q]], 1), pc[q])
    return np.vstack(rows), np.concatenate(own)


def stitch(P, tets, prisms, split: np.ndarray, patch_of) -> dict:
    """Match every cell face (prisms and the filler's tets over the same points P) into one polyMesh topology:
    {faces (F,4) -1 padded, owner, neighbour (-1 boundary), patch (-1 internal), problems}. `patch_of(rows)` ->
    patch index per boundary face row ((k,4) padded), -1 when a boundary face lies where no patch is."""
    R, O = _rows_of(tets, prisms, split)
    key = np.sort(np.where(R < 0, np.iinfo(np.int64).max, R), axis=1)
    order = np.lexsort(key.T[::-1])
    k = key[order]
    start = np.ones(len(k), bool)
    start[1:] = np.any(k[1:] != k[:-1], axis=1)
    gid = np.cumsum(start) - 1
    size = np.bincount(gid)
    first = order[start]
    gs = size[gid[start]]
    second = np.where(gs >= 2, order[np.minimum(np.where(start)[0] + 1, len(order) - 1)], -1)
    pair = gs == 2
    a, b = first[pair], second[pair]
    oa, ob = O[a], O[b]
    own = np.minimum(oa, ob)
    nei = np.maximum(oa, ob)
    row = np.where((oa <= ob)[:, None], R[a], R[b])
    single = first[gs == 1]
    brow = R[single]
    bown = O[single]
    bpatch = np.asarray(patch_of(brow), dtype=np.int64)
    faces = np.vstack([row, brow])
    owner = np.concatenate([own, bown])
    neighbour = np.concatenate([nei, np.full(len(single), -1)])
    patch = np.concatenate([np.full(len(row), -1), bpatch])
    return {"faces": faces, "owner": owner, "neighbour": neighbour, "patch": patch,
            "problems": {"faces_shared_by_3_or_more": int((gs > 2).sum()),
                         "boundary_faces_off_every_patch": int((bpatch < 0).sum())}}


def _orient(P, faces, owner, cc) -> np.ndarray:
    """faces turned so each normal points out of its owner cell (Newell normal against the owner's centre)."""
    n = np.zeros((len(faces), 3))
    ln = (faces >= 0).sum(axis=1)
    F = np.where(faces < 0, faces[:, :1], faces)
    for k in range(4):
        p = P[F[:, k]]
        q = P[F[:, (k + 1) % 4]]
        use = (k < ln) & True
        nxt = np.where(((k + 1) % 4 < ln)[:, None], q, P[F[:, 0]])
        n += np.where(use[:, None], np.cross(p, nxt), 0.0)
    fc = np.where((faces >= 0)[:, :, None], P[F], 0.0).sum(axis=1) / ln[:, None]
    flip = np.einsum("ij,ij->i", n, fc - cc[owner]) < 0
    out = faces.copy()
    tri = ln == 3
    out[flip & tri, :3] = faces[flip & tri][:, [2, 1, 0]]
    out[flip & ~tri] = faces[flip & ~tri][:, [3, 2, 1, 0]]
    return out


def write_polymesh(out_dir, P, tets, prisms, split: np.ndarray, patch_of, patch_names: list[str],
                   patch_types: list[str], scale: float = 1e-3) -> dict:
    """Stitch tets (k,4) and prisms (m,6) over points P (millimetres) into an ascii OpenFOAM polyMesh in `out_dir`,
    in metres (`scale`). Returns the counts and the stitch's problems."""
    tets = np.asarray(tets, dtype=np.int64).reshape(-1, 4)
    prisms = np.asarray(prisms, dtype=np.int64).reshape(-1, 6)
    S = stitch(P, tets, prisms, np.asarray(split, dtype=bool).reshape(-1, 3), patch_of)
    ncell = len(tets) + len(prisms)
    cc = np.zeros((ncell, 3))
    if len(tets):
        cc[:len(tets)] = P[tets].mean(axis=1)
    if len(prisms):
        cc[len(tets):] = P[prisms].mean(axis=1)
    faces = _orient(P, S["faces"], S["owner"], cc)
    own, nei, patch = S["owner"], S["neighbour"], S["patch"]
    internal = np.where(nei >= 0)[0]
    internal = internal[np.lexsort((nei[internal], own[internal]))]
    bnd = [np.where((nei < 0) & (patch == p))[0] for p in range(len(patch_names))]
    order = np.concatenate([internal, *bnd])
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    note = f"nPoints:{len(P)}  nCells:{ncell}  nFaces:{len(order)}  nInternalFaces:{len(internal)}"

    def hdr(cls, obj, with_note=False):
        extra = f"    note        \"{note}\";\n" if with_note else ""
        return (f"FoamFile\n{{\n    version     2.0;\n    format      ascii;\n    class       {cls};\n"
                f"    location    \"constant/polyMesh\";\n{extra}    object      {obj};\n}}\n\n")
    Pm = P * scale
    with open(out / "points", "w") as fh:
        fh.write(hdr("vectorField", "points") + f"{len(P)}\n(\n")
        fh.write("".join(f"({x:.12g} {y:.12g} {z:.12g})\n" for x, y, z in Pm) + ")\n")
    with open(out / "faces", "w") as fh:
        fh.write(hdr("faceList", "faces") + f"{len(order)}\n(\n")
        fs = faces[order]
        fh.write("".join(f"3({r[0]} {r[1]} {r[2]})\n" if r[3] < 0 else f"4({r[0]} {r[1]} {r[2]} {r[3]})\n"
                         for r in fs.tolist()) + ")\n")
    with open(out / "owner", "w") as fh:
        fh.write(hdr("labelList", "owner", True) + f"{len(order)}\n(\n")
        fh.write("".join(f"{int(x)}\n" for x in own[order]) + ")\n")
    with open(out / "neighbour", "w") as fh:
        fh.write(hdr("labelList", "neighbour", True) + f"{len(internal)}\n(\n")
        fh.write("".join(f"{int(x)}\n" for x in nei[internal]) + ")\n")
    start = len(internal)
    rows = []
    for name, typ, idx in zip(patch_names, patch_types, bnd, strict=True):
        rows.append(f"    {name}\n    {{\n        type            {typ};\n        nFaces          {len(idx)};\n"
                    f"        startFace       {start};\n    }}\n")
        start += len(idx)
    with open(out / "boundary", "w") as fh:
        fh.write(hdr("polyBoundaryMesh", "boundary") + f"{len(rows)}\n(\n" + "".join(rows) + ")\n")
    return {"cells": int(ncell), "tets": int(len(tets)), "prisms": int(len(prisms)), "faces": int(len(order)),
            "internal_faces": int(len(internal)), "points": int(len(P)), **S["problems"]}


__all__ = ["LayerStack", "RULE", "build", "crossing_triangles", "stack_heights", "stitch", "write_polymesh"]
