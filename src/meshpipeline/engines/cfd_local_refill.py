# Rule ids: AIVOL-7.
# Owns: refill_box - a local re-mesh of the tetrahedral part of a finished flow mesh inside a box: cut the box's
# tetrahedra out, keep every face of the hole exactly as it is, fill the hole again with finer tetrahedra (gmsh), put
# them back. The cells outside the hole are not touched at all - not even their faces.
"""Local re-fill of a tetrahedral region (the tet fallback of refine_box).

Why: splitting tetrahedra 1:8 in place makes their children ~15-20 degrees less orthogonal than the parents
(measured 2026-12-10 on two tetrahedral cores), so the split fails the keep rule there. A fresh fill of the hole has
the mesher's own quality, at the smaller size.

Same contract as cfd_local_refine.refine: `refill(case, region, out_case, run)` -> LocalResult; never raises.
What it does, in plain words:
- the cells cut out are the region's tetrahedra that are not wall-layer cells, tidied so the hole's skin is one
  closed sheet (a cell hanging on by an edge is left in place, a dent is filled);
- the hole's skin (shared faces with the cells round it, and wall faces inside the box) keeps its triangles, so the
  wall faces inside the box keep their size - the finer cells start one cell off the wall;
- the new cells are the asked size (`factor` x the cells' size there, default 0.5) right up to the kept skin.
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from meshpipeline.engines import cfd_local_refine as LR
from meshpipeline.engines.volume_ai_mesh import VolumeMesh, from_polymesh

logger = logging.getLogger(__name__)

RULE = "AIVOL-7"
#: gmsh's 3D algorithm: 10 = HXT (keeps to the size field inside a fixed skin; 1 = Delaunay left it coarse)
ALGORITHM_3D = 10
#: rounds of tidying the cut-out set until its skin is one closed manifold sheet
TIDY_ROUNDS = 6


def _tets(v: VolumeMesh, cells: np.ndarray) -> np.ndarray:
    """The 4 corner point ids of each given tetrahedron."""
    own, nei = v.m["owner"], v.m["neighbour"]
    V, st = v.m["verts"], v.m["start"]
    ptr, cf = LR._cell_faces(own, nei, v.n_cells)
    out = np.empty((len(cells), 4), np.int64)
    for k, c in enumerate(cells):
        pts = {x for f in cf[ptr[c]: ptr[c + 1]] for x in V[st[f]: st[f] + 3].tolist()}
        out[k] = sorted(pts)
    return out


def _skin(v: VolumeMesh, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The faces with exactly one side in `mask` (a boundary face counts when its cell is in), and for each whether
    the inside cell is the owner."""
    own, nei = v.m["owner"], v.m["neighbour"]
    nI = len(nei)
    o_in = mask[own]
    n_in = np.zeros(len(own), bool)
    n_in[:nI] = mask[nei]
    one = o_in ^ n_in
    return np.flatnonzero(one), o_in[one]


def _bad_points(v: VolumeMesh, faces: np.ndarray) -> np.ndarray:
    """The skin's points where it is not one closed manifold sheet: on an edge not used by exactly two of its
    triangles, or where a point's triangles fall into more than one fan."""
    V, st = v.m["verts"], v.m["start"]
    T = np.stack([V[st[faces] + k] for k in range(3)], axis=1)
    E = np.sort(np.r_[T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]], axis=1)
    u, inv, cnt = np.unique(E, axis=0, return_inverse=True, return_counts=True)
    bad = set(u[cnt != 2].ravel().tolist())
    # fans: per point, the triangles round it linked through the skin edges that hold the point
    n = len(T)
    tri_of_edge = np.tile(np.arange(n), 3)
    order = np.argsort(inv, kind="stable")
    inv_s, tri_s = inv.ravel()[order], tri_of_edge[order]
    first = np.r_[True, inv_s[1:] != inv_s[:-1]]
    starts = np.flatnonzero(first)
    pair = {}
    for k, s0 in enumerate(starts):
        s1 = starts[k + 1] if k + 1 < len(starts) else len(inv_s)
        if s1 - s0 == 2:
            pair[int(inv_s[s0])] = (int(tri_s[s0]), int(tri_s[s0 + 1]))
    parent: dict = {}

    def find(x):
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x
    for e, (t0, t1) in pair.items():
        for p in u[e]:
            ra, rb = find((int(p), t0)), find((int(p), t1))
            if ra != rb:
                parent[ra] = rb
    groups: dict = {}
    for t in range(n):
        for p in T[t]:
            groups.setdefault(int(p), set()).add(find((int(p), t)))
    bad |= {p for p, g in groups.items() if len(g) > 1}
    return np.array(sorted(bad), np.int64)


def _point_cells(v: VolumeMesh):
    """point -> the cells using it (a lookup function)."""
    own, nei = v.m["owner"], v.m["neighbour"]
    V, st, sz = v.m["verts"], v.m["start"], v.m["size"]
    fc = np.r_[own, nei]
    fi = np.r_[np.arange(len(own)), np.arange(len(nei))]
    k = sz[fi]
    pc = np.repeat(fc, k)
    pp = V[np.repeat(st[fi], k) + np.arange(int(k.sum())) - np.repeat(np.cumsum(k) - k, k)]
    pair = np.unique(np.c_[pp, pc], axis=0)
    ps = np.searchsorted(pair[:, 0], np.arange(len(v.m["points"]) + 1))
    return lambda p: pair[ps[p]: ps[p + 1], 1]


def pick_cut(v: VolumeMesh, region: dict, layer: np.ndarray) -> tuple[np.ndarray, dict]:
    """The tetrahedra to cut out: the region's non-layer tetrahedra, tidied (a cell held by one face or less is let
    go, an outside tetrahedron with 3+ faces on the skin is taken in) until the skin is one closed manifold sheet."""
    tet = LR.tet_cells(v)
    want = np.zeros(v.n_cells, bool)
    want[LR.region_cells(v, region)] = True
    S = want & tet & ~layer
    why = {"in_region": int(want.sum()), "tets": int(S.sum()), "layer_cells": int((want & layer).sum()),
           "other_shapes": int((want & ~tet & ~layer).sum())}
    own, nei = v.m["owner"], v.m["neighbour"]
    nI = len(nei)
    tets_at = None
    for _ in range(TIDY_ROUNDS):
        if not S.any():
            break
        faces, _o = _skin(v, S)
        bad = _bad_points(v, faces)
        if not len(bad):
            why["tidy_ok"] = True
            break
        # a cell with 3+ faces on the skin: a dent (take it in) or a cell hanging on (let it go)
        cnt = np.zeros(v.n_cells, np.int64)
        np.add.at(cnt, own[faces], 1)
        fi = faces[faces < nI]
        np.add.at(cnt, nei[fi], 1)
        take = ~S & tet & ~layer & (cnt >= 3)
        drop = S & (cnt >= 3)
        # round a pinched point or edge: take in every tetrahedron that can be cut there
        if tets_at is None:
            tets_at = _point_cells(v)
        near = np.zeros(v.n_cells, bool)
        near[np.concatenate([tets_at(p) for p in bad])] = True
        take |= near & tet & ~layer & ~S
        S = (S | take) & ~(drop & ~near)
    else:
        why["tidy_ok"] = bool(S.any()) and not len(_bad_points(v, _skin(v, S)[0]))
    why.setdefault("tidy_ok", False)
    why["cut"] = int(S.sum())
    return np.flatnonzero(S), why


def fill(points: np.ndarray, tris: np.ndarray, size: float, *, optimise: bool = True) -> np.ndarray | None:
    """Fill the closed triangle skin (points (n, 3), tris into them) with tetrahedra of about `size`, keeping the
    skin's triangles. Returns (new points (m, 3) appended after the n given, tets (k, 4) into the joined list) as one
    array pair packed in a tuple, or None when gmsh cannot fill it."""
    import gmsh
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", 1)
        gmsh.model.add("refill")
        s = gmsh.model.addDiscreteEntity(2)
        tags = np.arange(1, len(points) + 1)
        gmsh.model.mesh.addNodes(2, s, tags.tolist(), np.asarray(points, float).ravel().tolist())
        gmsh.model.mesh.addElementsByType(s, 2, [], (np.asarray(tris) + 1).ravel().tolist())
        loop = gmsh.model.geo.addSurfaceLoop([s])
        gmsh.model.geo.addVolume([loop])
        gmsh.model.geo.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.MeshSizeMax", float(size))
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.5 * float(size))
        fld = gmsh.model.mesh.field.add("MathEval")
        gmsh.model.mesh.field.setString(fld, "F", repr(float(size)))
        gmsh.model.mesh.field.setAsBackgroundMesh(fld)
        gmsh.option.setNumber("Mesh.Algorithm3D", ALGORITHM_3D)
        gmsh.option.setNumber("Mesh.Optimize", 1 if optimise else 0)
        gmsh.option.setNumber("Mesh.OptimizeNetgen", 1 if optimise else 0)
        gmsh.model.mesh.generate(3)
        ntags, coords, _ = gmsh.model.mesh.getNodes()
        X = np.asarray(coords, float).reshape(-1, 3)
        etypes, _etags, enodes = gmsh.model.mesh.getElements(3)
        if 4 not in list(etypes):
            return None
        T = np.asarray(enodes[list(etypes).index(4)], np.int64).reshape(-1, 4)
        ntags = np.asarray(ntags, np.int64)
        new = ntags > len(points)
        pos = np.empty(int(ntags.max()) + 1, np.int64)
        pos[ntags[~new]] = ntags[~new] - 1
        pos[ntags[new]] = len(points) + np.arange(int(new.sum()))
        return X[new], pos[T]
    except Exception:  # noqa: BLE001 - gmsh's own errors: the caller reports "could not fill"
        logger.warning("refill: gmsh could not fill the hole", exc_info=True)
        return None
    finally:
        gmsh.finalize()


def refill_mesh(v: VolumeMesh, cut: np.ndarray, factor: float = 0.5) -> tuple[LR.Split, np.ndarray] | None:
    """The mesh with `cut` (tetrahedra, a closed manifold skin) re-filled at `factor` x their size. Returns (the new
    mesh as a Split - `base` maps each old cell to its new id, -1 for the cut ones -, the new cells' ids) or None."""
    m = v.m
    P = np.asarray(m["points"], float)
    V, st, sz = m["verts"], m["start"], m["size"]
    own, nei = m["owner"], m["neighbour"]
    nF, nI, n = len(own), len(nei), v.n_cells
    S = np.zeros(n, bool)
    S[cut] = True
    faces, inside_owner = _skin(v, S)
    if (sz[faces] != 3).any():
        return None
    skin_pts = np.unique(V[np.repeat(st[faces], 3) + np.tile(np.arange(3), len(faces))])
    local = np.full(len(P), -1, np.int64)
    local[skin_pts] = np.arange(len(skin_pts))
    T = np.stack([V[st[faces] + k] for k in range(3)], axis=1)
    h = float(np.median(np.cbrt(np.abs(v.cell_geometry[0][cut])) * 2.04))     # a regular tet's edge from its volume
    got = fill(P[skin_pts], local[T], factor * h)
    if got is None:
        return None
    Xnew, Tl = got
    glob = np.r_[skin_pts, len(P) + np.arange(len(Xnew))]
    Tg = glob[Tl]
    Xall = np.vstack([P, Xnew])
    # orient every new tet positive
    a, b, c, d = (Xall[Tg[:, i]] for i in range(4))
    neg = np.einsum("ij,ij->i", b - a, np.cross(c - a, d - a)) < 0
    Tg[neg, 1], Tg[neg, 2] = Tg[neg, 2], Tg[neg, 1].copy()
    keep = ~S
    new_id = np.full(n, -1, np.int64)
    new_id[keep] = np.arange(int(keep.sum()))
    n_keep = int(keep.sum())
    tet_id = n_keep + np.arange(len(Tg))
    # the new tets' faces: outward (a, c, b), (a, b, d), (a, d, c), (b, c, d) for a positive (a, b, c, d)
    loc = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
    F = Tg[:, loc].reshape(-1, 3)
    Fc = np.repeat(tet_id, 4)
    key = np.sort(F, axis=1)
    order = np.lexsort(key.T[::-1])
    key, F, Fc = key[order], F[order], Fc[order]
    same = np.all(key[1:] == key[:-1], axis=1)
    first = np.r_[same, False]
    second = np.r_[False, same]
    single = ~first & ~second
    # internal new faces: owner = the smaller id, area from owner outward (the first copy is outward of its cell)
    i1 = np.flatnonzero(first)
    ca, cb = Fc[i1], Fc[i1 + 1]
    poly_in = F[i1].copy()
    flip = ca > cb
    poly_in[flip] = poly_in[flip][:, ::-1]
    o_in, n_in = np.minimum(ca, cb), np.maximum(ca, cb)
    # the skin: its faces keep their own vertex order; the inside cell becomes the new tet on that triangle
    sk = {tuple(r): int(c) for r, c in zip(key[single].tolist(), Fc[single].tolist())}
    skin_key = np.sort(T, axis=1)
    try:
        inner_cell = np.array([sk[tuple(r)] for r in skin_key.tolist()], np.int64)
    except KeyError:
        return None
    if len(sk) != len(faces):
        return None
    # assemble: every old face not inside the hole, with new owner / neighbour, then the new inner faces
    S_own = S[own]
    S_nei = np.zeros(nF, bool)
    S_nei[:nI] = S[nei]
    old = np.flatnonzero(~(S_own & S_nei))
    fo = np.where(S_own[old], -1, new_id[own[old]])
    fn = np.full(len(old), -1, np.int64)
    oi = old < nI
    fn[oi] = np.where(S_nei[old[oi]], -1, new_id[nei[old[oi]]])
    # put the skin's inside tet in
    pos = np.searchsorted(old, faces)
    fo[pos[inside_owner]] = inner_cell[inside_owner]
    fn[pos[~inside_owner]] = inner_cell[~inside_owner]
    swap = (fn >= 0) & (fo > fn)
    o_old = np.where(swap, fn, fo)
    n_old = np.where(swap, fo, fn)
    patch_of = np.full(nF, -1, np.int64)
    for k, p in enumerate(v.patches):
        patch_of[p["start"]: p["start"] + p["n"]] = k
    start = np.r_[st[old].astype(np.int64), len(V) + 3 * np.arange(len(poly_in))]
    size = np.r_[sz[old].astype(np.int64), np.full(len(poly_in), 3, np.int64)]
    rev = np.r_[swap, np.zeros(len(poly_in), bool)]
    owner = np.r_[o_old, o_in]
    neighbour = np.r_[n_old, n_in]
    patch = np.r_[np.where(n_old >= 0, -1, patch_of[old]), np.full(len(poly_in), -1, np.int64)]
    keyo = np.r_[old, np.full(len(poly_in), nF, np.int64)]
    ii = np.flatnonzero(neighbour >= 0)
    ii = ii[np.lexsort((neighbour[ii], owner[ii]))]
    bb = np.flatnonzero(neighbour < 0)
    bb = bb[np.lexsort((keyo[bb], patch[bb]))]
    order = np.r_[ii, bb]
    B = np.r_[V.astype(np.int64), poly_in.ravel()]
    st_o, sz_o, rv = start[order], size[order], rev[order]
    off = np.r_[0, np.cumsum(sz_o)]
    loc_i = np.arange(off[-1]) - np.repeat(off[:-1], sz_o)
    loc_i = np.where(np.repeat(rv, sz_o), np.repeat(sz_o, sz_o) - 1 - loc_i, loc_i)     # a swapped face turns over
    flat = B[np.repeat(st_o, sz_o) + loc_i]
    pat_o = patch[bb]
    patches = []
    for k, p in enumerate(v.patches):
        cnt = int((pat_o == k).sum())
        patches.append({"name": p["name"], "start": len(ii) + int((pat_o < k).sum()), "n": cnt})
    if (owner[ii] >= neighbour[ii]).any():
        return None
    nchild = np.ones(n, np.int64)
    s = LR.Split(points=Xall, size=sz_o, verts=flat, owner=owner[order], neighbour=neighbour[ii], patches=patches,
                 base=new_id, nchild=nchild, edge_ring=np.zeros(0, np.int64), n_cells=n_keep + len(Tg))
    return s, tet_id


def refill(case, region: dict, out_case, run, *, unit_mm: float = 1000.0, factor: float = 0.5) -> LR.LocalResult:
    """Re-fill the tetrahedra of `region` (mm) of the mesh in `case` at `factor` x their size, into a copy at
    `out_case`. Never raises."""
    try:
        return _refill(Path(case), region, Path(out_case), run, unit_mm=unit_mm, factor=factor)
    except Exception as exc:  # noqa: BLE001 - a local tool never ends a run
        logger.warning("local refill failed", exc_info=True)
        return LR.LocalResult(ok=False, note=f"the local re-fill stopped: {exc}")


def _refill(case: Path, region: dict, out: Path, run, *, unit_mm: float, factor: float) -> LR.LocalResult:
    before = from_polymesh(case, unit_mm=unit_mm)
    if before is None:
        return LR.LocalResult(ok=False, note="the mesh could not be read")
    before.kind = "cfd"
    from meshpipeline.engines.cfd_cell_measures import measure_read
    layer = LR.layer_cells(before, (measure_read(before.m) or {}).get("aspect_ratio"))
    cut, why = pick_cut(before, region, layer)
    inside0 = LR.region_cells(before, region)
    res = LR.LocalResult(ok=False, picked=len(cut), cells_before=before.n_cells, inside_before=len(inside0),
                         outside_before=before.n_cells - len(inside0), dropped=why,
                         layers_in_region=int(layer[inside0].sum()))
    if not len(cut) or not why.get("tidy_ok"):
        res.note = (f"nothing to re-fill here: of {why['in_region']} cells in the region {why['tets']} are "
                    "tetrahedra off the wall layers" + ("" if why.get("tidy_ok") else
                                                        ", and their skin could not be made one closed sheet") + ".")
        return res
    got = refill_mesh(before, cut, factor)
    if got is None:
        res.note = "the hole could not be re-filled (gmsh refused it, or the fill did not meet the hole's skin)"
        return res
    s, new_cells = got
    LR._copy_case(case, out)
    code, text = run(LR.CHECK, out)
    res.checks_before = LR.parse_check(text, code)
    LR.write_split(case, out, s, unit_mm)
    keep_map = s.base
    del s
    code, text = run(LR.CHECK, out)
    res.checks_after = LR.parse_check(text, code)
    after = from_polymesh(out, unit_mm=unit_mm)
    if after is None:
        res.note = "the re-filled mesh could not be read back"
        return res
    after.kind = "cfd"
    vb, cb = before.cell_geometry
    va, ca = after.cell_geometry
    kept = np.flatnonzero(keep_map >= 0)
    j = keep_map[kept]
    dv = np.abs(va[j] - vb[kept]) / (np.abs(vb[kept]) + 1e-300)
    dc = np.linalg.norm(ca[j] - cb[kept], axis=1) / (np.cbrt(np.abs(vb[kept])) + 1e-300)
    res.outside_changed = int(((dv > LR.EXACT_TOL) | (dc > LR.EXACT_TOL)).sum())
    res.frozen_ok = res.outside_changed == 0
    fill_err = abs(va[new_cells].sum() - vb[cut].sum()) / abs(vb[cut].sum())
    res.green_fill_error = float(fill_err)
    res.cells_after = after.n_cells
    inside1 = LR.region_cells(after, region)
    res.inside_after = len(inside1)
    res.outside_after = after.n_cells - len(inside1)
    res.touched = len(cut)
    res.layers_kept = int(layer[inside0].sum())                  # layer cells are never cut
    res.figures = {"before": LR.cell_figures(before, {"split": cut}),
                   "after": LR.cell_figures(after, {"split": new_cells})}
    keep, reasons = LR.keep_verdict(res.checks_before, res.checks_after, changed_beyond=res.outside_changed)
    res.ok = keep and fill_err < 1e-6
    res.mesh = str(out)
    res.note = (f"{len(cut)} tetrahedra cut out and re-filled with {len(new_cells)} ({before.n_cells} -> "
                f"{after.n_cells} cells); the hole's {int(len(_skin(before, np.isin(np.arange(before.n_cells), cut))[0]))}"
                f" skin faces kept as they were; {res.outside_changed} cells outside changed"
                + ("" if not reasons else "; not kept: " + "; ".join(reasons)) + ".")
    return res


__all__ = ["RULE", "fill", "pick_cut", "refill", "refill_mesh"]
