# Rule ids: AIVOL-6.
# Owns: refine_box / refine_near_patch - a true local refinement of a finished OpenFOAM mesh: pick the cells (a box,
# or within a distance of a patch), keep off the layer cells, keep the 2:1 rule at the set's edge, split each picked
# cell into 8 in place (our own splitter, written straight to polyMesh), then prove it: every untouched cell
# identical, checkMesh no worse.
"""Local refinement of a finished flow mesh (the AI loop's first CFD hand).

The contract is the shell region tools': `refine(case, region, out_case, run)` returns a `LocalResult` (ok, mesh,
touched, frozen_ok, checks before / after, a plain note) and never raises. A result with more failed checkMesh
checks than the mesh had, or with an untouched cell changed, is refused (ok False, the mesh left as it was).

What it can and cannot do, in plain words:
- a tetrahedron is split 1:8 (a corner tet at each corner, the middle octahedron cut along its shortest diagonal);
  a plain hexahedron (8 corners, 6 four-sided faces) is split 1:8 (2x2x2);
  a prism that is not a wall-layer cell is split 1:8 (4 triangles across, 2 layers up);
- the wall-layer cells, pyramids and polyhedra (the octree's transition cells too) are never split;
- at the set's edge nothing outside moves: the neighbour keeps its exact shape, only its shared face is cut into the
  same 4 pieces (OpenFOAM takes any polygon faces, so it becomes a polyhedron with more faces - a polyhedral
  transition, no hanging node, no green split of the neighbour), and a cell that only shares an edge gets the edge's
  middle point added to its face;
- at the set's edge it keeps 2:1: a picked cell whose neighbour outside is larger takes that neighbour in (when it
  can be split) or is dropped, so the result never steps more than 2:1;
- new wall points stay on the flat wall faces (no snap back to the CAD); it cannot coarsen.

OpenFOAM's own refineMesh cell cutter was tried first (2026-12-10, 8 regions on 4 meshes): it crashed (floating
point exception) on 6 of the 8 tetrahedral / prism regions and changed cells outside the set on the other 2.
"""
from __future__ import annotations

import logging
import re
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from meshpipeline.engines.volume_ai_mesh import VolumeMesh, from_polymesh

logger = logging.getLogger(__name__)

RULE = "AIVOL-6"
#: a cell this flat (its measured aspect ratio) is a boundary-layer cell: never split, and kept a ring away from
LAYER_ASPECT = 5.0
#: rings of cells kept between the set and any cell that cannot be split (0: the splitter leaves any neighbour
#: whole, so none is needed)
BUFFER_RINGS = 0
#: a neighbour outside the set larger than this many times a set cell would step more than 2:1 after the split
STEP_OVER = 1.5
#: the cell set's name in constant/polyMesh/sets
SET_NAME = "aiRefine"
#: an untouched cell counts as identical when its volume agrees to this share
SAME_TOL = 1e-6
#: ... and its centre to this share of its size: a split edge's middle point added to a warped (non-flat) face of a
#: cell left alone moves the face's own reference point, so OpenFOAM's centre of that same cell moves by up to ~1e-3
#: of its size (measured 2026-12-10: volumes equal to 1e-12, centres within 1e-3) - its corners never move
CENTRE_TOL = 2e-3


@dataclass
class LocalResult:
    ok: bool
    mesh: str = ""
    touched: int = 0
    frozen_ok: bool = False
    checks_before: dict = field(default_factory=dict)
    checks_after: dict = field(default_factory=dict)
    note: str = ""
    picked: int = 0
    cells_before: int = 0
    cells_after: int = 0
    inside_before: int = 0
    inside_after: int = 0
    outside_before: int = 0
    outside_after: int = 0
    outside_changed: int = 0
    layers_in_region: int = 0
    layers_kept: int = 0
    edge_ring: int = 0
    ring_shape_changed: int = 0
    ring_centre_shift: float = 0.0
    figures: dict = field(default_factory=dict)
    dropped: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------------------------- cells
def cell_shapes(v: VolumeMesh) -> tuple[np.ndarray, np.ndarray]:
    """(plain hexahedron per cell: 6 four-sided faces on 8 points; each cell's point count)."""
    own, nei = v.m["owner"], v.m["neighbour"]
    size = v.m["size"]
    nf = np.bincount(own, minlength=v.n_cells) + np.bincount(nei, minlength=v.n_cells)
    quad = (size == 4).astype(np.int64)
    nq = np.bincount(own, weights=quad, minlength=v.n_cells) + np.bincount(nei, weights=quad[: len(nei)],
                                                                          minlength=v.n_cells)
    # points per cell: the distinct vertices of its faces
    st, V = v.m["start"], v.m["verts"]
    fid = np.repeat(np.arange(len(size)), size)
    cell_o = own[fid]
    pairs = [np.c_[cell_o, V]]
    inner = fid < len(nei)
    pairs.append(np.c_[nei[fid[inner]], V[inner]])
    cp = np.unique(np.vstack(pairs), axis=0)
    npts = np.bincount(cp[:, 0], minlength=v.n_cells)
    del st
    return (nf == 6) & (nq == 6) & (npts == 8), npts


def tet_cells(v: VolumeMesh) -> np.ndarray:
    """A tetrahedron per cell: 4 three-sided faces."""
    own, nei, size = v.m["owner"], v.m["neighbour"], v.m["size"]
    nf = np.bincount(own, minlength=v.n_cells) + np.bincount(nei, minlength=v.n_cells)
    tri = (size == 3).astype(np.int64)
    nt = np.bincount(own, weights=tri, minlength=v.n_cells) + np.bincount(nei, weights=tri[: len(nei)],
                                                                         minlength=v.n_cells)
    return (nf == 4) & (nt == 4)


def prism_cells(v: VolumeMesh) -> np.ndarray:
    """A prism (wedge) per cell: 2 three-sided and 3 four-sided faces on 6 points."""
    own, nei, size = v.m["owner"], v.m["neighbour"], v.m["size"]
    n = v.n_cells
    nf = np.bincount(own, minlength=n) + np.bincount(nei, minlength=n)

    def count(mask):
        w = mask.astype(np.int64)
        return np.bincount(own, weights=w, minlength=n) + np.bincount(nei, weights=w[: len(nei)], minlength=n)
    return (nf == 5) & (count(size == 3) == 2) & (count(size == 4) == 3) & (cell_shapes(v)[1] == 6)


def layer_cells(v: VolumeMesh, aspect: np.ndarray | None) -> np.ndarray:
    """The wall-layer cells: the mesher's own record (constant/polyMesh/layerCells.json: a run of cell ids) when there
    is one, and every cell flatter than LAYER_ASPECT."""
    out = np.zeros(v.n_cells, bool) if aspect is None else np.asarray(aspect) >= LAYER_ASPECT
    try:
        import json
        rec = json.loads((Path(v.source) / "constant" / "polyMesh" / "layerCells.json").read_text())
        a, n = int(rec["first"]), int(rec["count"])
        out[max(a, 0): a + n] = True
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return out


def _neighbours(v: VolumeMesh):
    from scipy.sparse import coo_matrix
    own, nei = v.m["owner"], v.m["neighbour"]
    a = own[: len(nei)]
    n = v.n_cells
    return coo_matrix((np.ones(2 * len(nei)), (np.r_[a, nei], np.r_[nei, a])), shape=(n, n)).tocsr()


def _grow(adj, mask: np.ndarray, rings: int) -> np.ndarray:
    out = mask.copy()
    for _ in range(rings):
        out = out | (adj @ out.astype(float) > 0)
    return out


def region_cells(v: VolumeMesh, region: dict) -> np.ndarray:
    """The cells whose centre lies in the region (mm): {"box": [[x0,y0,z0],[x1,y1,z1]]} or {"patch": name,
    "distance_mm": d} (cells within d of that patch's faces)."""
    _vol, cc = v.cell_geometry
    if "box" in region:
        lo, hi = (np.asarray(x, float) for x in region["box"])
        return np.flatnonzero(np.all((cc >= lo) & (cc <= hi), axis=1))
    if "patch" in region:
        from scipy.spatial import cKDTree
        p = next((p for p in v.patches if p["name"] == region["patch"]), None)
        if p is None:
            return np.zeros(0, np.int64)
        C = v.face_geometry[0][p["start"]: p["start"] + p["n"]]
        d = cKDTree(C).query(cc)[0]
        return np.flatnonzero(d <= float(region.get("distance_mm", 0.0)))
    return np.zeros(0, np.int64)


def pick_cells(v: VolumeMesh, region: dict, *, aspect: np.ndarray | None = None,
               layer: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """The cells to split: the region's tetrahedra, prisms and plain hexahedra that are not layer cells (with
    BUFFER_RINGS kept round every cell that cannot be split), then the 2:1 rule at the set's edge. Returns (cells,
    why: the counts)."""
    hexa, _np = cell_shapes(v)
    tet = tet_cells(v) | prism_cells(v)
    vol, _cc = v.cell_geometry
    h = np.cbrt(vol)
    if layer is None:
        if aspect is None:
            from meshpipeline.engines.cfd_cell_measures import measure_read
            fig = measure_read(v.m) or {}
            aspect = fig.get("aspect_ratio")
        layer = layer_cells(v, aspect)
    want = np.zeros(v.n_cells, bool)
    want[region_cells(v, region)] = True
    splittable = (hexa | tet) & ~layer
    adj = _neighbours(v)
    blocked = _grow(adj, ~splittable, BUFFER_RINGS)
    why = {"mode": "split8", "in_region": int(want.sum()), "tets_prisms": int((want & tet & ~layer).sum()),
           "hexes": int((want & hexa & ~layer).sum()), "layer_cells": int((want & layer).sum()),
           "other_shapes": int((want & ~layer & ~hexa & ~tet).sum()),
           "buffer_ring": int((want & blocked & splittable).sum())}
    S = want & ~blocked
    own, nei = v.m["owner"], v.m["neighbour"]
    a = own[: len(nei)]
    added = dropped = 0
    for _ in range(50):
        # faces with one side in the set: the outside cell larger than STEP_OVER x the inside one
        edge = S[a] != S[nei]
        ins = np.where(S[a], a, nei)[edge]
        out = np.where(S[a], nei, a)[edge]
        big = h[out] > STEP_OVER * h[ins]
        if not big.any():
            break
        take = np.unique(out[big][~blocked[out[big]]])
        drop = np.unique(ins[big][blocked[out[big]]])
        if len(take):
            S[take] = True
            added += len(take)
        if len(drop):
            S[drop] = False
            dropped += len(drop)
        if not len(take) and not len(drop):
            break
    why.update({"added_for_2to1": added, "dropped_for_2to1": dropped})
    return np.flatnonzero(S), why


def write_cell_set(case: Path, cells: np.ndarray, name: str = SET_NAME) -> Path:
    d = Path(case) / "constant" / "polyMesh" / "sets"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    head = ('FoamFile\n{\n    version 2.0;\n    format ascii;\n    class cellSet;\n    location '
            '"constant/polyMesh/sets";\n    object ' + name + ';\n}\n\n')
    p.write_text(head + f"{len(cells)}\n(\n" + "\n".join(str(int(c)) for c in cells) + "\n)\n")
    return p


# ---------------------------------------------------------------------------------------------- checks
_FAILED = re.compile(r"Failed\s+(\d+)\s+mesh checks")


def parse_check(text: str, code: int = 0) -> dict:
    """checkMesh's verdict and worst figures from its log (OpenFOAM 11 and v2412 word it the same). No verdict
    (failed None) when it stopped with an error; then "error" holds its last lines."""
    text = text or ""
    fatal = "FOAM FATAL" in text or "FOAM aborting" in text
    out: dict = {"failed": 0 if ("Mesh OK" in text and not fatal) else None}
    m = _FAILED.search(text)
    if m and not fatal:
        out["failed"] = int(m.group(1))
    if out["failed"] is None:
        tail = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith(("#", "\\", "/*"))]
        k = next((i for i, ln in enumerate(tail) if "FOAM FATAL" in ln), max(len(tail) - 4, 0))
        out["error"] = (f"exit {code}: " if code else "") + " ".join(tail[k: k + 4])[:300]
    for key, pat in (("non_ortho_max", r"Mesh non-orthogonality Max:\s*([-\d.eE+]+)"),
                     ("skewness_max", r"Max skewness =\s*([-\d.eE+]+)"),
                     ("cells", r"cells:\s+(\d+)")):
        mm = re.search(pat, text)
        if mm:
            out[key] = float(mm.group(1)) if key != "cells" else int(mm.group(1))
    out["lines"] = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("***")][:8]
    return out


def frozen_check(before: VolumeMesh, after: VolumeMesh, touched: np.ndarray, *, with_mask: bool = False):
    """Every cell of `before` not in `touched` must be in `after` unchanged (the same centre and volume; a face of it
    split by its refined neighbour adds points on the face, not a change of shape). Returns (outside cells before,
    their matches after, changed), and with_mask the per-cell match of the cells left alone."""
    from scipy.spatial import cKDTree
    vb, cb = before.cell_geometry
    va, ca = after.cell_geometry
    keep = np.ones(before.n_cells, bool)
    keep[touched] = False
    idx = np.flatnonzero(keep)
    hb = np.cbrt(vb[idx])
    d, j = cKDTree(ca).query(cb[idx])
    same = (d <= CENTRE_TOL * hb + 1e-12) & (np.abs(va[j] - vb[idx]) <= SAME_TOL * vb[idx] + 1e-15)
    if with_mask:
        return len(idx), int(same.sum()), int((~same).sum()), same
    return len(idx), int(same.sum()), int((~same).sum())


# ---------------------------------------------------------------------------------------------- the tool
def refine(case, region: dict, out_case, run, *, unit_mm: float = 1000.0, label: str = "") -> LocalResult:
    """Split the cells of `region` (mm) of the mesh in `case` into a copy at `out_case`. `run(cmd, case) -> (code,
    text)` runs an OpenFOAM command in a case (the caller's OpenFOAM environment). Never raises."""
    try:
        return _refine(Path(case), region, Path(out_case), run, unit_mm=unit_mm, label=label)
    except Exception as exc:  # noqa: BLE001 - a local tool never ends a run
        logger.warning("local refine failed", exc_info=True)
        return LocalResult(ok=False, note=f"the local refinement stopped: {exc}")


def _copy_case(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    (dst / "constant").mkdir(parents=True)
    shutil.copytree(src / "constant" / "polyMesh", dst / "constant" / "polyMesh")
    sets = dst / "constant" / "polyMesh" / "sets"
    if sets.exists():
        shutil.rmtree(sets)
    for f in ("cellLevel", "pointLevel", "level0Edge", "refinementHistory", "cellZones", "faceZones",
              "pointZones"):
        p = dst / "constant" / "polyMesh" / f
        if p.exists() and f in ("cellLevel", "pointLevel", "level0Edge", "refinementHistory"):
            p.unlink()                       # levels a merged mesh no longer matches: hexRef8 reads all at 0
    # our own plain system/ files, never the case's: a mesher's controlDict can name function objects or include
    # files another OpenFOAM build cannot load (the case may come from OpenFOAM 11, the tool image runs v2412)
    sysd = dst / "system"
    sysd.mkdir(exist_ok=True)
    for name, body in _SYSTEM.items():
        (sysd / name).write_text('FoamFile\n{\n    version 2.0;\n    format ascii;\n    class dictionary;\n'
                                 f'    object {name};\n}}\n' + body)


_SYSTEM = {
    "controlDict": ("application none;\nstartFrom latestTime;\nstartTime 0;\nstopAt endTime;\nendTime 1;\n"
                    "deltaT 1;\nwriteControl timeStep;\nwriteInterval 1;\nwriteFormat binary;\nwritePrecision 12;\n"
                    "runTimeModifiable false;\n"),
    "fvSchemes": ("ddtSchemes { default steadyState; }\ngradSchemes { default Gauss linear; }\n"
                  "divSchemes { default none; }\nlaplacianSchemes { default Gauss linear corrected; }\n"
                  "interpolationSchemes { default linear; }\nsnGradSchemes { default corrected; }\n"),
    "fvSolution": "",
}


# ---------------------------------------------------------------------------------------------- the splitter
@dataclass
class Split:
    """A split mesh: points (mm), faces (sizes + flat vertex ids) in OpenFOAM order, owner / neighbour, the patches'
    (start, n), each old cell's first new id (`base`) and how many children it has, the cells left whole whose faces
    changed (the edge ring)."""
    points: np.ndarray
    size: np.ndarray
    verts: np.ndarray
    owner: np.ndarray
    neighbour: np.ndarray
    patches: list
    base: np.ndarray
    nchild: np.ndarray
    edge_ring: np.ndarray


def _cell_faces(own: np.ndarray, nei: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    cell = np.r_[own, nei]
    face = np.r_[np.arange(len(own)), np.arange(len(nei))]
    order = np.argsort(cell, kind="stable")
    ptr = np.r_[0, np.cumsum(np.bincount(cell, minlength=n))]
    return ptr, face[order]


def _area(X: np.ndarray, F: np.ndarray) -> np.ndarray:
    """Area vectors of same-size polygons (rows of point ids), in their vertex order."""
    if F.shape[1] == 3:
        return 0.5 * np.cross(X[F[:, 1]] - X[F[:, 0]], X[F[:, 2]] - X[F[:, 0]])
    return 0.5 * np.cross(X[F[:, 2]] - X[F[:, 0]], X[F[:, 3]] - X[F[:, 1]])


def split_cells(v: VolumeMesh, cells: np.ndarray) -> Split:
    """Split each cell of `cells` (tetrahedra and plain hexahedra only) into 8, leaving every other cell whole."""
    m = v.m
    P = np.asarray(m["points"], float)
    V, st, sz = m["verts"], m["start"], m["size"]
    own, nei = m["owner"], m["neighbour"]
    n, nF, nI = v.n_cells, len(own), len(nei)
    ref = np.zeros(n, bool)
    ref[np.asarray(cells, np.int64)] = True
    tet = tet_cells(v)
    hexa = cell_shapes(v)[0]
    prism = prism_cells(v)
    if (ref & ~tet & ~hexa & ~prism).any():
        raise ValueError("only tetrahedra, prisms and plain hexahedra can be split")
    nchild = np.where(ref, 8, 1).astype(np.int64)
    base = np.r_[0, np.cumsum(nchild)[:-1]].astype(np.int64)
    ptr, cf = _cell_faces(own, nei, n)
    np0 = len(P)
    newp: list = []
    mid: dict = {}
    fcen: dict = {}

    def X(p):
        return P[p] if p < np0 else newp[p - np0]

    def mp(a, b):
        k = (a, b) if a < b else (b, a)
        p = mid.get(k)
        if p is None:
            p = np0 + len(newp)
            newp.append(0.5 * (P[a] + P[b]))
            mid[k] = p
        return p

    def poly(f):
        return [int(x) for x in V[st[f]: st[f] + sz[f]]]

    def fp(f):
        p = fcen.get(f)
        if p is None:
            p = np0 + len(newp)
            newp.append(P[V[st[f]: st[f] + sz[f]]].mean(axis=0))
            fcen[f] = p
        return p

    cmap: dict = {}
    inner3: list = []          # (tri, child a, child b, point on a's side, point on b's side)
    inner4: list = []
    for c in np.flatnonzero(ref):
        fs = cf[ptr[c]: ptr[c + 1]]
        b = int(base[c])
        tags: dict = {}
        pts = sorted({x for f in fs for x in poly(f)})
        if tet[c]:
            M = {(i, j): mp(pts[i], pts[j]) for i in range(4) for j in range(i + 1, 4)}

            def mm(i, j, M=M):
                return M[(i, j) if i < j else (j, i)]
            for i in range(4):
                tags[("v", pts[i])] = b + i
            pairs = (((0, 1), (2, 3)), ((0, 2), (1, 3)), ((0, 3), (1, 2)))
            k = min(range(3), key=lambda t: float(np.linalg.norm(X(M[pairs[t][0]]) - X(M[pairs[t][1]]))))
            Pd, Qd = M[pairs[k][0]], M[pairs[k][1]]
            o1, o2 = (pairs[t] for t in range(3) if t != k)
            cyc = [M[o1[0]], M[o2[0]], M[o1[1]], M[o2[1]]]
            sets = [{Pd, Qd, cyc[i], cyc[(i + 1) % 4]} for i in range(4)]
            for i in range(4):
                inner3.append(([Pd, Qd, cyc[i]], b + 4 + (i - 1) % 4, b + 4 + i, cyc[(i - 1) % 4],
                               cyc[(i + 1) % 4]))
            for i in range(4):
                tri = [mm(i, j) for j in range(4) if j != i]
                t = next(t for t in range(4) if set(tri) <= sets[t])
                far = next(iter(sets[t] - set(tri)))
                inner3.append((tri, b + i, b + 4 + t, pts[i], far))
            for f in fs:
                pl = poly(f)
                cen = frozenset(mp(pl[t], pl[(t + 1) % 3]) for t in range(3))
                tags[("c", cen)] = b + 4 + next(t for t in range(4) if cen <= sets[t])
        elif prism[c]:
            tris = [poly(f) for f in fs if sz[f] == 3]
            quads = [(f, poly(f)) for f in fs if sz[f] == 4]
            lo_, hi_ = tris
            top = set(hi_)
            up = {}                                   # bottom corner -> the top corner above it
            for _f, q in quads:
                for t in range(4):
                    a1, a2 = q[t], q[(t + 1) % 4]
                    if a1 in top and a2 not in top:
                        up[a2] = a1
                    elif a2 in top and a1 not in top:
                        up[a1] = a2
            a3 = lo_
            d3 = [up[x] for x in a3]
            fq = {}                                   # bottom edge (sorted) -> its side face's centre
            for f, q in quads:
                bot = sorted(x for x in q if x not in top)
                fq[tuple(bot)] = fp(f)

            def fcq(x, y, fq=fq):
                return fq[(x, y) if x < y else (y, x)]
            mb = [mp(a3[i], a3[(i + 1) % 3]) for i in range(3)]      # bottom edge middles (a-b, b-c, c-a)
            mt = [mp(d3[i], d3[(i + 1) % 3]) for i in range(3)]      # top edge middles
            mv = [mp(a3[i], d3[i]) for i in range(3)]                # side edge middles
            fs3 = [fcq(a3[i], a3[(i + 1) % 3]) for i in range(3)]    # side face centres (= mid-level edge middles)
            for i in range(3):
                tags[("v", a3[i])] = b + i
                tags[("v", d3[i])] = b + 4 + i
            tags[("c", frozenset(mb))] = b + 3
            tags[("c", frozenset(mt))] = b + 7
            for i in range(3):
                j = (i - 1) % 3                               # the edge before corner i
                # corner i to the middle prism, lower and upper layer
                inner4.append(([mb[i], mb[j], fs3[j], fs3[i]], b + i, b + 3, a3[i], mb[(i + 1) % 3]))
                inner4.append(([fs3[i], fs3[j], mt[j], mt[i]], b + 4 + i, b + 7, d3[i], mt[(i + 1) % 3]))
                # lower corner i to upper corner i, across the mid level
                inner3.append(([mv[i], fs3[i], fs3[j]], b + i, b + 4 + i, a3[i], d3[i]))
            inner3.append(([fs3[0], fs3[1], fs3[2]], b + 3, b + 7, mb[0], mt[0]))
        else:
            cc = np0 + len(newp)
            newp.append(P[pts].mean(axis=0))
            vid = {p: b + i for i, p in enumerate(pts)}
            for p, ch in vid.items():
                tags[("v", p)] = ch
            edge_faces: dict = {}
            for f in fs:
                pl = poly(f)
                fc = fp(f)
                for t in range(4):
                    a1, a2 = pl[t], pl[(t + 1) % 4]
                    edge_faces.setdefault((a1, a2) if a1 < a2 else (a2, a1), []).append(fc)
            for (a1, a2), fl in edge_faces.items():
                if len(fl) != 2:
                    raise ValueError("a hexahedron's edge is not shared by two of its faces")
                inner4.append(([mp(a1, a2), fl[0], cc, fl[1]], vid[a1], vid[a2], a1, a2))
        cmap[int(c)] = tags

    split = ref[own].copy()
    split[:nI] |= ref[nei]
    patch_of = np.full(nF, -1, np.int64)
    for k, p in enumerate(v.patches):
        patch_of[p["start"]: p["start"] + p["n"]] = k

    # the split faces: 4 pieces each, in the parent's own vertex order (so the area still points owner -> neighbour)
    sub: list = []             # (poly, owner, neighbour or -1, patch or -1, order key)
    for f in np.flatnonzero(split):
        pl = poly(f)
        if len(pl) == 3:
            a, b_, c_ = pl
            m0, m1, m2 = mp(a, b_), mp(b_, c_), mp(c_, a)
            pieces = [([a, m0, m2], ("v", a)), ([b_, m1, m0], ("v", b_)), ([c_, m2, m1], ("v", c_)),
                      ([m0, m1, m2], ("c", frozenset((m0, m1, m2))))]
        else:
            fc = fp(f)
            ms = [mp(pl[t], pl[(t + 1) % 4]) for t in range(4)]
            pieces = [([pl[t], ms[t], fc, ms[t - 1]], ("v", pl[t])) for t in range(4)]
        o = int(own[f])
        q = int(nei[f]) if f < nI else -1
        for pc, tag in pieces:
            no = cmap[o][tag] if ref[o] else int(base[o])
            nn = (cmap[q][tag] if ref[q] else int(base[q])) if q >= 0 else -1
            sub.append((pc, no, nn, int(patch_of[f]), int(f)))

    # faces left whole that run along a split edge: the edge's middle point goes into them
    refpt = np.zeros(np0, bool)
    for a, b_ in mid:
        refpt[a] = refpt[b_] = True
    touch = np.add.reduceat(refpt[V].astype(np.int64), st) if len(st) else np.zeros(0, np.int64)
    changed: dict = {}
    for f in np.flatnonzero((touch >= 2) & ~split):
        pl = poly(f)
        out = []
        for t in range(len(pl)):
            a1, a2 = pl[t], pl[(t + 1) % len(pl)]
            out.append(a1)
            k = mid.get((a1, a2) if a1 < a2 else (a2, a1))
            if k is not None:
                out.append(k)
        if len(out) > len(pl):
            changed[int(f)] = out

    Xn = np.vstack([P, np.asarray(newp, float).reshape(-1, 3)])
    # the new faces between children: orient owner (smaller id) -> neighbour
    def _orient(items, k):
        if not items:
            return [], np.zeros(0, np.int64), np.zeros(0, np.int64)
        F = np.array([it[0] for it in items], np.int64).reshape(-1, k)
        ca = np.array([it[1] for it in items], np.int64)
        cb = np.array([it[2] for it in items], np.int64)
        d = Xn[np.array([it[4] for it in items])] - Xn[np.array([it[3] for it in items])]
        a_to_b = np.einsum("ij,ij->i", _area(Xn, F), d) > 0
        flip = a_to_b != (ca < cb)
        F[flip] = F[flip][:, ::-1]
        return list(F), np.minimum(ca, cb), np.maximum(ca, cb)
    F3, o3, n3 = _orient(inner3, 3)
    F4, o4, n4 = _orient(inner4, 4)

    whole = np.flatnonzero(~split)
    w_new = np.array([f in changed for f in whole.tolist()], bool) if changed else np.zeros(len(whole), bool)
    new_polys = [changed[int(f)] for f in whole[w_new]] + [s[0] for s in sub] + F3 + F4
    n_new = len(new_polys)
    new_size = np.array([len(p) for p in new_polys], np.int64)
    new_flat = np.fromiter((x for p in new_polys for x in p), np.int64, int(new_size.sum()))
    new_start = len(V) + np.r_[0, np.cumsum(new_size)[:-1]] if n_new else np.zeros(0, np.int64)
    # every final face: (start in [V | new], size, owner, neighbour, patch, order key)
    w_start = st[whole].astype(np.int64)
    w_size = sz[whole].astype(np.int64)
    w_start[w_new] = new_start[: int(w_new.sum())]
    w_size[w_new] = new_size[: int(w_new.sum())]
    w_own = base[own[whole]]
    w_nei = np.full(len(whole), -1, np.int64)
    wi = whole < nI
    w_nei[wi] = base[nei[whole[wi]]]
    s0 = int(w_new.sum())
    s_own = np.array([s[1] for s in sub], np.int64)
    s_nei = np.array([s[2] for s in sub], np.int64)
    s_pat = np.array([s[3] for s in sub], np.int64)
    s_key = np.array([s[4] for s in sub], np.int64)
    start = np.r_[w_start, new_start[s0:]]
    size = np.r_[w_size, new_size[s0:]]
    owner = np.r_[w_own, s_own, o3, o4]
    neighbour = np.r_[w_nei, s_nei, n3, n4]
    patch = np.r_[patch_of[whole], s_pat, np.full(len(o3) + len(o4), -1, np.int64)]
    key = np.r_[whole, s_key, np.full(len(o3) + len(o4), nF, np.int64)]
    internal = neighbour >= 0
    ii = np.flatnonzero(internal)
    ii = ii[np.lexsort((neighbour[ii], owner[ii]))]
    bb = np.flatnonzero(~internal)
    bb = bb[np.lexsort((key[bb], patch[bb]))]
    order = np.r_[ii, bb]
    if (owner[ii] >= neighbour[ii]).any():
        raise ValueError("a face's owner is not below its neighbour")
    B = np.r_[V.astype(np.int64), new_flat]
    st_o, sz_o = start[order], size[order]
    off = np.r_[0, np.cumsum(sz_o)]
    flat = B[np.repeat(st_o - off[:-1], sz_o) + np.arange(off[-1])]
    pat_o = patch[bb]
    patches = []
    for k, p in enumerate(v.patches):
        cnt = int((pat_o == k).sum())
        first = len(ii) + int(np.searchsorted(pat_o, k)) if cnt else len(ii) + int((pat_o < k).sum())
        patches.append({"name": p["name"], "start": first, "n": cnt})
    ring = np.zeros(n, bool)
    of = np.flatnonzero(split)
    ring[own[of]] = True
    ring[nei[of[of < nI]]] = True
    if changed:
        cf_ = np.fromiter(changed, np.int64, len(changed))
        ring[own[cf_]] = True
        ring[nei[cf_[cf_ < nI]]] = True
    ring &= ~ref
    return Split(points=Xn, size=sz_o, verts=flat, owner=owner[order], neighbour=neighbour[ii], patches=patches,
                 base=base, nchild=nchild, edge_ring=np.flatnonzero(ring))


# ---------------------------------------------------------------------------------------------- the writer
_ARCH = "LSB;label=32;scalar=64"


def _head(cls: str, obj: str, note: str = "") -> bytes:
    lines = ["FoamFile", "{", "    version     2.0;", "    format      binary;", f'    arch        "{_ARCH}";']
    if note:
        lines.append(f'    note        "{note}";')
    lines += [f"    class       {cls};", '    location    "constant/polyMesh";', f"    object      {obj};", "}", ""]
    return ("\n".join(lines) + "\n").encode()


def _labels(fh, a: np.ndarray) -> None:
    a = np.ascontiguousarray(a, dtype="<i4")
    fh.write(f"\n{len(a)}\n(".encode())
    fh.write(a.tobytes())
    fh.write(b")\n")


def write_split(src_case: Path, out_case: Path, s: Split, unit_mm: float) -> None:
    """Write a split mesh as out_case/constant/polyMesh (binary), the boundary file and the layer record carried
    over from src_case with the new face ranges and cell ids."""
    pm = Path(out_case) / "constant" / "polyMesh"
    pm.mkdir(parents=True, exist_ok=True)
    for f in ("points", "faces", "owner", "neighbour", "cellZones", "faceZones", "pointZones"):
        for q in (pm / f, pm / (f + ".gz")):
            if q.exists():
                q.unlink()
    if (pm / "sets").exists():
        shutil.rmtree(pm / "sets")
    nc = int(s.base[-1] + s.nchild[-1]) if len(s.base) else 0
    note = f"nPoints:{len(s.points)}  nCells:{nc}  nFaces:{len(s.size)}  nInternalFaces:{len(s.neighbour)}"
    with (pm / "points").open("wb") as fh:
        fh.write(_head("vectorField", "points"))
        fh.write(f"\n{len(s.points)}\n(".encode())
        fh.write(np.ascontiguousarray(s.points / float(unit_mm), dtype="<f8").tobytes())
        fh.write(b")\n")
    with (pm / "faces").open("wb") as fh:
        fh.write(_head("faceCompactList", "faces"))
        _labels(fh, np.r_[0, np.cumsum(s.size)])
        _labels(fh, s.verts)
    with (pm / "owner").open("wb") as fh:
        fh.write(_head("labelList", "owner", note))
        _labels(fh, s.owner)
    with (pm / "neighbour").open("wb") as fh:
        fh.write(_head("labelList", "neighbour", note))
        _labels(fh, s.neighbour)
    text = (Path(src_case) / "constant" / "polyMesh" / "boundary").read_text()
    for p in s.patches:
        blk = re.compile(r"(\n\s*" + re.escape(p["name"]) + r"\s*\{[^}]*?)nFaces\s+\d+;([^}]*?)startFace\s+\d+;",
                         re.S)
        text, k = blk.subn(lambda mm, p=p: f"{mm.group(1)}nFaces          {p['n']};{mm.group(2)}"
                          f"startFace       {p['start']};", text, count=1)
        if not k:
            raise ValueError(f"patch {p['name']} not found in the boundary file")
    (pm / "boundary").write_text(text)
    lc = Path(src_case) / "constant" / "polyMesh" / "layerCells.json"
    if lc.exists():
        import json
        try:
            rec = json.loads(lc.read_text())
            a = int(rec["first"])
            rec["first"] = int(s.base[a]) if 0 <= a < len(s.base) else a
            rec["samples"] = {str(int(s.base[int(k)])): val for k, val in rec.get("samples", {}).items()
                              if 0 <= int(k) < len(s.base)}
            (pm / "layerCells.json").write_text(json.dumps(rec))
        except (ValueError, KeyError, TypeError):
            (pm / "layerCells.json").unlink(missing_ok=True)


# ---------------------------------------------------------------------------------------------- the tool
def _refine(case: Path, region: dict, out: Path, run, *, unit_mm: float, label: str) -> LocalResult:
    before = from_polymesh(case, unit_mm=unit_mm)
    if before is None:
        return LocalResult(ok=False, note="the mesh could not be read")
    before.kind = "cfd"
    from meshpipeline.engines.cfd_cell_measures import measure_read
    aspect = (measure_read(before.m) or {}).get("aspect_ratio")
    layer = layer_cells(before, aspect)
    cells, why = pick_cells(before, region, layer=layer)
    inside0 = region_cells(before, region)
    res = LocalResult(ok=False, picked=len(cells), cells_before=before.n_cells, inside_before=len(inside0),
                      outside_before=before.n_cells - len(inside0), dropped=why,
                      layers_in_region=int(layer[inside0].sum()))
    if not len(cells):
        res.note = (f"nothing to split here: of {why['in_region']} cells in the region, {why['layer_cells']} are "
                    f"layer cells and {why['other_shapes']} are pyramids or polyhedra (only tetrahedra, prisms and "
                    "plain hexahedra are split).")
        return res
    _copy_case(case, out)
    code, text = run(CHECK, out)
    res.checks_before = parse_check(text, code)
    s = split_cells(before, cells)
    write_split(case, out, s, unit_mm)
    ring, base = s.edge_ring, s.base
    res.edge_ring = len(ring)
    del s
    code, text = run(CHECK, out)
    res.checks_after = parse_check(text, code)
    if (out / "constant" / "polyMesh" / "sets").exists():
        shutil.rmtree(out / "constant" / "polyMesh" / "sets")      # checkMesh's bad-cell sets: not ours to keep
    after = from_polymesh(out, unit_mm=unit_mm)
    if after is None:
        res.note = "the refined mesh could not be read back"
        return res
    after.kind = "cfd"
    elsewhere, ring_changed, layers_same, shift = changed_elsewhere(before, after, cells, ring, base, layer)
    res.cells_after = after.n_cells
    inside1 = region_cells(after, region)
    res.inside_after = len(inside1)
    res.outside_after = after.n_cells - len(inside1)
    res.touched = len(cells)
    res.outside_changed = elsewhere
    res.ring_shape_changed = ring_changed
    res.ring_centre_shift = round(shift, 5)
    res.frozen_ok = elsewhere == 0 and ring_changed == 0
    lay_in = np.zeros(before.n_cells, bool)
    lay_in[inside0] = True
    res.layers_kept = int((lay_in & layer & layers_same).sum())
    kids = (base[cells][:, None] + np.arange(8)).ravel()
    res.figures = {"before": cell_figures(before, {"ring": ring, "split": cells}),
                   "after": cell_figures(after, {"ring": base[ring], "split": kids})}
    fb, fa = res.checks_before.get("failed"), res.checks_after.get("failed")
    no_verdict = fb is None or fa is None
    worse = not no_verdict and fa > fb
    count_ok = after.n_cells == before.n_cells + 7 * len(cells)
    res.ok = res.frozen_ok and not worse and not no_verdict and count_ok
    res.mesh = str(out)
    res.note = (f"{len(cells)} cells split into 8 each ({before.n_cells} -> {after.n_cells} cells); "
                f"{res.edge_ring} cells round them kept their shape and took split faces (the transition ring)"
                + (f", {ring_changed} of them changed shape" if ring_changed else "")
                + f"; {elsewhere} cells changed beyond the ring"
                + f"; checkMesh failed checks {fb} -> {fa}."
                + (" Refused: more failed checks than before." if worse else "")
                + (" Refused: checkMesh gave no verdict ("
                   + "; ".join(x for x in (res.checks_before.get("error"), res.checks_after.get("error")) if x)[:200]
                   + ")." if no_verdict else "")
                + ("" if res.frozen_ok else " Refused: cells outside the split changed.")
                + ("" if count_ok else f" Refused: the cell count came out {after.n_cells}."))
    if why.get("added_for_2to1") or why.get("dropped_for_2to1"):
        res.note += (f" To keep 2:1 at the edge {why['added_for_2to1']} cells were added and "
                     f"{why['dropped_for_2to1']} dropped.")
    return res


#: a cell beyond the ring counts as changed when its volume or centre moves by more than this share (exact copies
#: differ only by the points file's rounding)
EXACT_TOL = 1e-9


def changed_elsewhere(before: VolumeMesh, after: VolumeMesh, cells: np.ndarray, ring: np.ndarray,
                      base: np.ndarray, layer: np.ndarray) -> tuple[int, int, np.ndarray, float]:
    """Cell by cell (a cell left whole keeps its place: old id c is new id base[c]): (cells beyond the transition
    ring whose volume or centre moved, ring cells whose volume moved, the per-old-cell "unchanged" mask, the ring's largest
    centre shift as a share of cell size). A ring cell's corners never move, but OpenFOAM's centre of it may shift a
    little: a point added on a warped face moves that face's own reference point."""
    vb, cb = before.cell_geometry
    va, ca = after.cell_geometry
    j = base
    h = np.cbrt(np.abs(vb)) + 1e-300
    dv = np.abs(va[j] - vb) / (np.abs(vb) + 1e-300)
    dc = np.linalg.norm(ca[j] - cb, axis=1) / h
    split = np.zeros(before.n_cells, bool)
    split[cells] = True
    in_ring = np.zeros(before.n_cells, bool)
    in_ring[ring] = True
    far = ~split & ~in_ring
    bad_far = far & ((dv > EXACT_TOL) | (dc > EXACT_TOL))
    bad_ring = in_ring & (dv > SAME_TOL)
    same = ~split & ~bad_far & ~bad_ring
    shift = float(dc[in_ring].max()) if in_ring.any() else 0.0
    return int(bad_far.sum()), int(bad_ring.sum()), same, shift


def cell_figures(v: VolumeMesh, groups: dict) -> dict:
    """The worst non-orthogonality (degrees) and skewness over the whole mesh and over each group of cells - our own
    measure, the same formulas as checkMesh."""
    from meshpipeline.engines.cfd_cell_measures import measure_read
    f = measure_read(v.m) or {}
    out: dict = {}
    for k, short in (("non_orthogonality", "non_ortho"), ("skewness", "skew")):
        a = f.get(k)
        if a is None:
            continue
        a = np.asarray(a)
        out[short + "_max"] = round(float(a.max()), 2)
        for g, idx in groups.items():
            idx = np.asarray(idx, np.int64)
            if len(idx):
                out[f"{short}_max_{g}"] = round(float(a[idx].max()), 2)
    return out


#: the check run before and after (the case's own system/ files; points written into constant/polyMesh)
CHECK = "checkMesh -constant"


__all__ = ["CHECK", "LocalResult", "RULE", "Split", "cell_figures", "cell_shapes", "changed_elsewhere", "frozen_check", "layer_cells", "parse_check",
           "pick_cells", "refine", "region_cells", "prism_cells", "split_cells", "tet_cells", "write_cell_set", "write_split"]


