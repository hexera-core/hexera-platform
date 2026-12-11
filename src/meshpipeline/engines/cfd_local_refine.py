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
BUFFER_RINGS = 1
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
    green: int = 0
    closure_added: int = 0
    green_fill_error: float = 0.0
    smoothed: int = 0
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
    """The cells whose centre lies in the region (mm): {"box": [[x0,y0,z0],[x1,y1,z1]]}, {"patch": name,
    "distance_mm": d} (cells within d of that patch's faces) or {"edge": pieces (n, 2, 3), "distance_mm": d} (cells
    within d of a run of straight pieces: the band along an edge)."""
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
    if "edge" in region:
        return np.flatnonzero(near_segments(cc, region["edge"], float(region.get("distance_mm", 0.0))))
    return np.zeros(0, np.int64)


#: an edge is read as points this share of the asked distance apart (a cell is then never taken from further than
#: the distance, and missed only in its last 1%), and as at most this many points
EDGE_STEP, EDGE_POINTS = 0.25, 400_000


def near_segments(points: np.ndarray, segments, distance: float) -> np.ndarray:
    """Which points lie within `distance` of a run of straight pieces ((n, 2, 3): each piece's two ends) - the band
    along an edge (AIVOL-10), not a ball round a point."""
    from scipy.spatial import cKDTree
    seg = np.asarray(segments, float).reshape(-1, 2, 3)
    if not len(seg) or distance <= 0.0:
        return np.zeros(len(points), bool)
    L = np.linalg.norm(seg[:, 1] - seg[:, 0], axis=1)
    step = max(EDGE_STEP * distance, float(L.sum()) / EDGE_POINTS, 1e-12)
    n = np.maximum(np.ceil(L / step).astype(np.int64), 1) + 1
    which = np.repeat(np.arange(len(seg)), n)
    t = (np.arange(len(which)) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(n - 1, n)
    S = seg[which, 0] + t[:, None] * (seg[which, 1] - seg[which, 0])
    return np.isfinite(cKDTree(S).query(points, distance_upper_bound=distance)[0])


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
    for key, pat in (("severe_non_ortho_faces", r"severely non-orthogonal \(> 70 degrees\) faces:\s*(\d+)"),
                     ("non_ortho_max", r"Mesh non-orthogonality Max:\s*([-\d.eE+]+)"),
                     ("skewness_max", r"Max skewness =\s*([-\d.eE+]+)"),
                     ("cells", r"cells:\s+(\d+)")):
        mm = re.search(pat, text)
        if mm:
            out[key] = int(mm.group(1)) if key in ("cells", "severe_non_ortho_faces") else float(mm.group(1))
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
    changed (the polyhedral edge ring), the cells split into 8 (`red`: the asked set and the few the closure added)
    and the tetrahedra halved or quartered to match them (`green`: the conforming transition)."""
    points: np.ndarray
    size: np.ndarray
    verts: np.ndarray
    owner: np.ndarray
    neighbour: np.ndarray
    patches: list
    base: np.ndarray
    nchild: np.ndarray
    edge_ring: np.ndarray
    red: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int64))
    green: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int64))
    star: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int64))
    n_cells: int | None = None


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


def _closure(v: VolumeMesh, ref: np.ndarray, tet: np.ndarray, ptr: np.ndarray, cf: np.ndarray
             ) -> tuple[dict, dict, set]:
    """The conforming transition round the split set (red-green): every tetrahedron left whole that has a split edge
    is cut to match - one split edge: halved (green 1:2); the three edges of one face: 4 tets from the apex (green
    1:4); any other pattern: it joins the split set (in place: `ref` grows) and the check repeats. Returns ({tet:
    (a, b) its split edge}, {tet: ((a, b, c) the split face, apex)})."""
    m = v.m
    V, st, sz = m["verts"], m["start"], m["size"]

    def pts_of(c):
        return sorted({x for f in cf[ptr[c]: ptr[c + 1]] for x in V[st[f]: st[f] + sz[f]].tolist()})

    def edges_of(c):
        out = set()
        for f in cf[ptr[c]: ptr[c + 1]]:
            pl = V[st[f]: st[f] + sz[f]].tolist()
            for t in range(len(pl)):
                a1, a2 = pl[t], pl[(t + 1) % len(pl)]
                out.add((a1, a2) if a1 < a2 else (a2, a1))
        return out
    marked: set = set()
    for c in np.flatnonzero(ref):
        marked |= edges_of(c)
    # point -> tetrahedra, for the cells round a marked edge
    tid = np.flatnonzero(tet & ~ref)
    if not len(tid):
        return {}, {}, set()
    fc = np.r_[m["owner"], m["neighbour"]]
    fi = np.r_[np.arange(len(m["owner"])), np.arange(len(m["neighbour"]))]
    keep = tet[fc] & ~ref[fc]
    fc, fi = fc[keep], fi[keep]
    pc = np.repeat(fc, sz[fi])
    pp = V[(np.repeat(st[fi], sz[fi]) + np.arange(int(sz[fi].sum())) - np.repeat(np.cumsum(sz[fi]) - sz[fi],
                                                                                 sz[fi]))]
    pair = np.unique(np.c_[pp, pc], axis=0)
    order = np.argsort(pair[:, 0], kind="stable")
    pair = pair[order]
    pstart = np.searchsorted(pair[:, 0], np.arange(len(m["points"]) + 1))

    def tets_at(p):
        return pair[pstart[p]: pstart[p + 1], 1]
    cand = set()
    for a, b in marked:
        cand.update(set(tets_at(a).tolist()) & set(tets_at(b).tolist()))
    g1: dict = {}
    g3: dict = {}
    star: set = set()
    for c in cand:
        if ref[c]:
            continue
        p4 = pts_of(c)
        E = [(p4[i], p4[j]) for i in range(4) for j in range(i + 1, 4) if (p4[i], p4[j]) in marked]
        if len(E) == 1:
            g1[c] = E[0]
        elif len(E) == 3 and len({x for e in E for x in e}) == 3:
            F = tuple(sorted({x for e in E for x in e}))
            g3[c] = (F, next(x for x in p4 if x not in F))
        else:
            star.add(c)
    return g1, g3, star


#: a conforming (red-green-star) transition round the split set; False leaves the neighbours whole with split faces
#: (polyhedral). Measured 2026-12-10 on two tetrahedral cores (worst non-orthogonality, before -> after): polyhedral
#: 61.9 -> 69.2 and 75.7 -> 78.3; conforming 61.9 -> 73.6 and 75.7 -> 82.8 (the halved / star tets are worse than
#: the hanging faces). Inside the split zone alone the 1:8 split itself takes 42.8 -> 60.1 whatever the diagonal.
#: A snappy hex block split 2x2x2 (polyhedral, the octree's own 2:1 face) goes 0 -> 25.8, as an octree does.
CONFORMING = False


#: how the inner octahedron of a split tetrahedron is cut: "angle" - the diagonal whose 8 children have the smallest
#: worst non-orthogonality between them; "shortest" - the shortest diagonal (the textbook choice)
DIAGONAL = "angle"
_PAIRS = (((0, 1), (2, 3)), ((0, 2), (1, 3)), ((0, 3), (1, 2)))


def _best_diagonal(T: np.ndarray) -> int:
    """Which of the 3 diagonals (index into _PAIRS) to cut a tetrahedron T (4 x 3)'s inner octahedron along."""
    M = {(i, j): 0.5 * (T[i] + T[j]) for i in range(4) for j in range(i + 1, 4)}
    if DIAGONAL == "shortest":
        return min(range(3), key=lambda t: float(np.linalg.norm(M[_PAIRS[t][0]] - M[_PAIRS[t][1]])))

    def mm(i, j):
        return M[(i, j) if i < j else (j, i)]
    best, best_k = None, 0
    for k in range(3):
        Pd, Qd = M[_PAIRS[k][0]], M[_PAIRS[k][1]]
        o1, o2 = (_PAIRS[t] for t in range(3) if t != k)
        cyc = [M[o1[0]], M[o2[0]], M[o1[1]], M[o2[1]]]
        inner = [np.array([Pd, Qd, cyc[i], cyc[(i + 1) % 4]]) for i in range(4)]
        cen = [q.mean(axis=0) for q in inner]
        worst = 0.0
        faces = [((Pd, Qd, cyc[i]), cen[(i - 1) % 4], cen[i]) for i in range(4)]
        for i in range(4):
            tri = [mm(i, j) for j in range(4) if j != i]
            corner = (T[i] + sum(tri)) / 4.0
            far = min(range(4), key=lambda t: float(np.linalg.norm(cen[t] - sum(tri) / 3.0)))
            faces.append((tuple(tri), corner, cen[far]))
        for (a, b, c), ca, cb in faces:
            n = np.cross(b - a, c - a)
            d = cb - ca
            cosv = abs(float(n @ d)) / (float(np.linalg.norm(n) * np.linalg.norm(d)) + 1e-300)
            worst = max(worst, float(np.degrees(np.arccos(min(1.0, cosv)))))
        if best is None or worst < best:
            best, best_k = worst, k
    return best_k


def split_cells(v: VolumeMesh, cells: np.ndarray, *, conforming: bool | None = None) -> Split:
    """Split each cell of `cells` (tetrahedra, prisms, plain hexahedra) into 8; with a conforming transition the
    tetrahedra round them are halved or quartered to match (and a few join the set), every other cell is left
    whole (a neighbour that is not a tetrahedron takes the split pieces of a shared face)."""
    conforming = CONFORMING if conforming is None else conforming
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
    ptr, cf = _cell_faces(own, nei, n)
    g1, g3, star = (_closure(v, ref, tet, ptr, cf) if conforming else ({}, {}, set()))
    marked: set = set()
    for c in np.flatnonzero(ref):
        for f in cf[ptr[c]: ptr[c + 1]]:
            pl = V[st[f]: st[f] + sz[f]].tolist()
            for t in range(len(pl)):
                a1, a2 = pl[t], pl[(t + 1) % len(pl)]
                marked.add((a1, a2) if a1 < a2 else (a2, a1))

    def n_marked(pl):
        k = 0
        for t in range(len(pl)):
            a1, a2 = pl[t], pl[(t + 1) % len(pl)]
            k += ((a1, a2) if a1 < a2 else (a2, a1)) in marked
        return k
    nchild = np.where(ref, 8, 1).astype(np.int64)
    for c in g1:
        nchild[c] = 2
    for c in g3:
        nchild[c] = 4
    for c in star:                                   # one child per piece of its faces (a split triangle: k + 1)
        nchild[c] = sum(n_marked(V[st[f]: st[f] + 3].tolist()) + 1 for f in cf[ptr[c]: ptr[c + 1]])
    green = np.zeros(n, bool)
    green[list(g1) + list(g3) + list(star)] = True
    base = np.r_[0, np.cumsum(nchild)[:-1]].astype(np.int64)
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
    # green cells: a whole face goes to the child holding it ("f", face); a split face's pieces by corner / middle
    for c, (a, b_) in g1.items():
        b = int(base[c])
        mab = mp(a, b_)
        tags = {("v", a): b, ("v", b_): b + 1}
        others = [x for x in sorted({x for f in cf[ptr[c]: ptr[c + 1]] for x in poly(f)}) if x not in (a, b_)]
        for f in cf[ptr[c]: ptr[c + 1]]:
            pl = poly(f)
            if a not in pl:
                tags[("f", int(f))] = b + 1
            elif b_ not in pl:
                tags[("f", int(f))] = b
        inner3.append(([mab, others[0], others[1]], b, b + 1, a, b_))
        cmap[int(c)] = tags
    for c, (F, apex) in g3.items():
        b = int(base[c])
        a, b_, c_ = F
        m0, m1, m2 = mp(a, b_), mp(b_, c_), mp(c_, a)
        tags = {("v", a): b, ("v", b_): b + 1, ("v", c_): b + 2, ("c", frozenset((m0, m1, m2))): b + 3}
        inner3.append(([apex, m0, m2], b, b + 3, a, m1))
        inner3.append(([apex, m1, m0], b + 1, b + 3, b_, m2))
        inner3.append(([apex, m2, m1], b + 2, b + 3, c_, m0))
        cmap[int(c)] = tags
    def tri_pieces(pl):
        """A triangle's pieces by its split edges (the same for both cells on it): 3 -> 4, 1 -> 2, 2 -> a corner
        triangle and the rest cut along its shorter diagonal, 0 -> itself; each (piece, tag), in pl's own order."""
        mk = []
        for t in range(3):
            a1, a2 = pl[t], pl[(t + 1) % 3]
            mk.append(((a1, a2) if a1 < a2 else (a2, a1)) in marked)
        k = sum(mk)
        if k == 3:
            a, b_, c_ = pl
            m0, m1, m2 = mp(a, b_), mp(b_, c_), mp(c_, a)
            return [([a, m0, m2], ("v", a)), ([b_, m1, m0], ("v", b_)), ([c_, m2, m1], ("v", c_)),
                    ([m0, m1, m2], ("c", frozenset((m0, m1, m2))))]
        if k == 1:
            t = mk.index(True)
            x, y, z = pl[t], pl[(t + 1) % 3], pl[(t + 2) % 3]
            mm_ = mp(x, y)
            return [([x, mm_, z], ("v", x)), ([mm_, y, z], ("v", y))]
        if k == 2:
            t = mk.index(False)
            x, y, z = pl[t], pl[(t + 1) % 3], pl[(t + 2) % 3]           # x-y whole, y-z and z-x split
            myz, mzx = mp(y, z), mp(z, x)
            corner = [myz, z, mzx]
            da = float(np.linalg.norm(X(x) - X(myz)))
            db = float(np.linalg.norm(X(y) - X(mzx)))
            if da < db or (da == db and min(x, myz) < min(y, mzx)):
                rest = [[x, y, myz], [x, myz, mzx]]
            else:
                rest = [[x, y, mzx], [y, myz, mzx]]
            return [(corner, ("v", z))] + [(q, ("p", frozenset(q))) for q in rest]
        return [(list(pl), ("p", frozenset(pl)))]

    # star cells: a point at the centre, one tet to each piece of each face
    for c in star:
        b = int(base[c])
        fs = cf[ptr[c]: ptr[c + 1]]
        p4 = sorted({x for f in fs for x in poly(f)})
        cc = np0 + len(newp)
        newp.append(P[p4].mean(axis=0))
        tags = {}
        k = 0
        edge_of: dict = {}
        for f in fs:
            for pc, _tag in tri_pieces(poly(f)):
                ch = b + k
                k += 1
                tags[("p", frozenset(pc))] = ch
                for t in range(3):
                    a1, a2 = pc[t], pc[(t + 1) % 3]
                    third = pc[(t + 2) % 3]
                    edge_of.setdefault((a1, a2) if a1 < a2 else (a2, a1), []).append((ch, third))
        if k != nchild[c]:
            raise ValueError("a star cell's piece count does not match")
        for (a1, a2), lst in edge_of.items():
            if len(lst) != 2:
                raise ValueError("a star cell's face pieces do not close")
            (ca, pa), (cb, pb) = lst
            inner3.append(([cc, a1, a2], ca, cb, pa, pb))
        cmap[int(c)] = tags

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
            k = _best_diagonal(np.array([X(q) for q in pts]))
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
    gface = green[own].copy()
    gface[:nI] |= green[nei]
    for f in np.flatnonzero(gface & ~split):
        if n_marked(poly(f)):
            split[f] = True

    def side(c, tag, f, pc):
        """The child of cell c that holds piece `tag` (points pc) of face f (c itself when it was left whole)."""
        if c in star:
            return cmap[c][("p", frozenset(pc))]
        if ref[c] or green[c]:
            got = cmap[c].get(tag, cmap[c].get(("f", f)))
            if got is None:
                raise ValueError("a split face's piece has no cell")
            return got
        return int(base[c])
    patch_of = np.full(nF, -1, np.int64)
    for k, p in enumerate(v.patches):
        patch_of[p["start"]: p["start"] + p["n"]] = k

    # the split faces: 4 pieces each, in the parent's own vertex order (so the area still points owner -> neighbour)
    sub: list = []             # (poly, owner, neighbour or -1, patch or -1, order key)
    for f in np.flatnonzero(split):
        pl = poly(f)
        if len(pl) == 3:
            pieces = tri_pieces(pl)
        else:
            fc = fp(f)
            ms = [mp(pl[t], pl[(t + 1) % 4]) for t in range(4)]
            pieces = [([pl[t], ms[t], fc, ms[t - 1]], ("v", pl[t])) for t in range(4)]
        o = int(own[f])
        q = int(nei[f]) if f < nI else -1
        for pc, tag in pieces:
            no = side(o, tag, int(f), pc)
            nn = side(q, tag, int(f), pc) if q >= 0 else -1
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
    def whole_child(c, f):
        return cmap[c][("p", frozenset(poly(f)))] if c in star else cmap[c][("f", f)]
    for i in np.flatnonzero(green[own[whole]]):                  # a green cell's whole face: the child holding it
        w_own[i] = whole_child(int(own[whole[i]]), int(whole[i]))
    for i in np.flatnonzero(wi & green[nei[np.minimum(whole, max(nI - 1, 0))]]):
        w_nei[i] = whole_child(int(nei[whole[i]]), int(whole[i]))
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
    ring &= ~ref & ~green
    return Split(points=Xn, size=sz_o, verts=flat, owner=owner[order], neighbour=neighbour[ii], patches=patches,
                 base=base, nchild=nchild, edge_ring=np.flatnonzero(ring), red=np.flatnonzero(ref),
                 green=np.flatnonzero(green), star=np.array(sorted(star), np.int64))


def smooth_split(s: Split, n_old_points: int, *, iters: int = 8, relax: float = 0.5) -> int:
    """Move only the new points that every face round them belongs to split cells (never a wall point, never a point
    of a cell left whole) towards the middle of their neighbours, `iters` rounds. The split zone's outer skin does not
    move, so the zone's volume is kept; a round that turns any cell inside out is undone. Returns the points moved."""
    nf = len(s.size)
    n_int = len(s.neighbour)
    nc = s.n_cells if s.n_cells is not None else (int(s.base[-1] + s.nchild[-1]) if len(s.base) else 0)
    moved = np.zeros(nc, bool)
    for c in np.r_[s.red, s.green].astype(np.int64):
        moved[s.base[c]: s.base[c] + s.nchild[c]] = True
    face_ok = moved[s.owner].copy()
    face_ok[:n_int] &= moved[s.neighbour]
    face_ok[n_int:] = False
    fid = np.repeat(np.arange(nf), s.size)
    pinned = np.zeros(len(s.points), bool)
    pinned[s.verts[~face_ok[fid]]] = True
    free = ~pinned
    free[:n_old_points] = False
    if not free.any():
        return 0
    off = np.r_[0, np.cumsum(s.size)]
    nxt = np.arange(len(s.verts)) + 1
    nxt[off[1:] - 1] = off[:-1]
    a, b = s.verts, s.verts[nxt]
    use = free[a] | free[b]
    a, b = np.r_[a[use], b[use]], np.r_[b[use], a[use]]
    keep = free[a]
    a, b = a[keep], b[keep]
    cells_near = np.unique(np.r_[s.owner[face_ok[: len(s.owner)] & np.isin(np.arange(nf), fid[free[s.verts]])],
                                 s.neighbour[np.isin(np.arange(n_int), fid[free[s.verts]])]])
    X = s.points
    for _ in range(iters):
        acc = np.zeros((len(X), 3))
        cnt = np.zeros(len(X))
        np.add.at(acc, a, X[b])
        np.add.at(cnt, a, 1.0)
        idx = np.flatnonzero(free & (cnt > 0))
        old = X[idx].copy()
        X[idx] = (1.0 - relax) * old + relax * acc[idx] / cnt[idx, None]
        if (_cell_volumes(s, cells_near) <= 0).any():
            X[idx] = old
            break
    return int(free.sum())


def _cell_volumes(s: Split, cells: np.ndarray) -> np.ndarray:
    """Volumes of some cells of a split mesh (divergence theorem over their faces, fan from each face's mean)."""
    nf = len(s.size)
    n_int = len(s.neighbour)
    want = np.zeros(int(s.base[-1] + s.nchild[-1]), bool)
    want[cells] = True
    nb = np.full(nf, -1, np.int64)
    nb[:n_int] = s.neighbour
    sel = np.flatnonzero(want[s.owner] | (nb >= 0) & want[np.maximum(nb, 0)])
    off = np.r_[0, np.cumsum(s.size)]
    vol = np.zeros(len(want))
    for f in sel:
        q = s.points[s.verts[off[f]: off[f + 1]]]
        c = q.mean(axis=0)
        v6 = float(np.einsum("ij,ij->", c[None, :].repeat(len(q), 0), np.cross(q, np.roll(q, -1, axis=0))))
        vol[s.owner[f]] += v6 / 6.0
        if nb[f] >= 0:
            vol[nb[f]] -= v6 / 6.0
    return vol[cells]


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
    nc = s.n_cells if s.n_cells is not None else (int(s.base[-1] + s.nchild[-1]) if len(s.base) else 0)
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
    res.smoothed = smooth_split(s, len(before.points), iters=SMOOTH_ITERS) if SMOOTH_ITERS else 0
    write_split(case, out, s, unit_mm)
    ring, base, nchild, red, green = s.edge_ring, s.base, s.nchild, s.red, s.green
    res.edge_ring = len(ring)
    res.green = len(green)
    res.closure_added = int(len(red) - len(cells))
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
    elsewhere, ring_changed, layers_same, shift = changed_elsewhere(before, after, np.r_[red, green], ring, base,
                                                                    layer)
    res.green_fill_error = zone_fill(before, after, np.r_[red, green], base, nchild)
    res.cells_after = after.n_cells
    inside1 = region_cells(after, region)
    res.inside_after = len(inside1)
    res.outside_after = after.n_cells - len(inside1)
    res.touched = len(cells)
    res.outside_changed = elsewhere
    res.ring_shape_changed = ring_changed
    res.ring_centre_shift = round(shift, 5)
    res.frozen_ok = elsewhere == 0 and ring_changed == 0 and res.green_fill_error < 1e-6
    lay_in = np.zeros(before.n_cells, bool)
    lay_in[inside0] = True
    res.layers_kept = int((lay_in & layer & layers_same).sum())
    kids = (base[red][:, None] + np.arange(8)).ravel()
    gk = np.concatenate([base[g] + np.arange(nchild[g]) for g in green]) if len(green) else np.zeros(0, np.int64)
    res.figures = {"before": cell_figures(before, {"ring": np.r_[ring, green], "split": red}),
                   "after": cell_figures(after, {"ring": np.r_[base[ring], gk], "split": kids})}
    fb, fa = res.checks_before.get("failed"), res.checks_after.get("failed")
    no_verdict = fb is None or fa is None
    count_ok = after.n_cells == int(nchild.sum())
    keep, reasons = keep_verdict(res.checks_before, res.checks_after, changed_beyond=elsewhere)
    res.ok = keep and res.frozen_ok and count_ok
    res.mesh = str(out)
    res.note = (f"{len(red)} cells split into 8 each"
                + (f" ({res.closure_added} of them added to close the transition)" if res.closure_added else "")
                + f", {len(green)} tetrahedra round them halved or quartered to match (the conforming transition)"
                + f" ({before.n_cells} -> {after.n_cells} cells); "
                f"{res.edge_ring} other cells round them kept their shape and took split faces"
                + (f", {ring_changed} of them changed shape" if ring_changed else "")
                + f"; {elsewhere} cells changed beyond the ring"
                + f"; checkMesh failed checks {fb} -> {fa}."
                + ("" if keep else " Not kept: " + "; ".join(reasons) + ".")
                + (" (checkMesh: "
                   + "; ".join(x for x in (res.checks_before.get("error"), res.checks_after.get("error")) if x)[:200]
                   + ")" if no_verdict else "")
                + ("" if res.frozen_ok else " Refused: cells outside the split changed.")
                + ("" if count_ok else f" Refused: the cell count came out {after.n_cells}."))
    if why.get("added_for_2to1") or why.get("dropped_for_2to1"):
        res.note += (f" To keep 2:1 at the edge {why['added_for_2to1']} cells were added and "
                     f"{why['dropped_for_2to1']} dropped.")
    return res


#: the keep rule's limits (2026-12-10, the founder's call): no new failed checkMesh check; faces over 70 degrees
#: non-orthogonality not more; the worst not higher where it was already over 70; skewness under 4; nothing changed
#: beyond the ring; the flagged measure improved
SEVERE_NON_ORTHO = 70.0
MAX_SKEW = 4.0


def keep_verdict(before: dict, after: dict, *, changed_beyond: int, measure_before: float | None = None,
                 measure_after: float | None = None, higher_is_better: bool = True) -> tuple[bool, list[str]]:
    """Keep or undo one local change, from checkMesh's figures (parse_check) before and after. Returns (keep, the
    reasons it fails, in plain words)."""
    why = []
    fb, fa = before.get("failed"), after.get("failed")
    if fb is None or fa is None:
        why.append("checkMesh gave no verdict")
    elif fa > fb:
        why.append(f"checkMesh failed checks {fb} -> {fa}")
    sb, sa = before.get("severe_non_ortho_faces", 0) or 0, after.get("severe_non_ortho_faces", 0) or 0
    if sa > sb:
        why.append(f"faces over {SEVERE_NON_ORTHO:g} degrees {sb} -> {sa}")
    nb, na = before.get("non_ortho_max"), after.get("non_ortho_max")
    if nb is not None and na is not None and nb > SEVERE_NON_ORTHO and na > nb + 1e-6:
        why.append(f"worst non-orthogonality {nb:.1f} -> {na:.1f} degrees")
    if nb is not None and na is not None and nb <= SEVERE_NON_ORTHO < na:
        why.append(f"worst non-orthogonality {nb:.1f} -> {na:.1f} degrees, past {SEVERE_NON_ORTHO:g}")
    ka = after.get("skewness_max")
    if ka is not None and ka >= MAX_SKEW:
        why.append(f"skewness {ka:.2f} (limit {MAX_SKEW:g})")
    if changed_beyond:
        why.append(f"{changed_beyond} cells changed beyond the ring")
    if measure_before is not None and measure_after is not None:
        better = measure_after > measure_before if higher_is_better else measure_after < measure_before
        if not better:
            why.append(f"the flagged measure did not improve ({measure_before:.3g} -> {measure_after:.3g})")
    return not why, why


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


def green_fill(before: VolumeMesh, after: VolumeMesh, green: np.ndarray, base: np.ndarray,
               nchild: np.ndarray) -> float:
    """The worst share by which a halved / quartered tetrahedron's children miss filling it (0: exactly)."""
    if not len(green):
        return 0.0
    vb = before.cell_geometry[0]
    va = after.cell_geometry[0]
    tot = np.array([va[base[g]: base[g] + nchild[g]].sum() for g in green])
    return float(np.max(np.abs(tot - vb[green]) / np.abs(vb[green])))


def zone_fill(before: VolumeMesh, after: VolumeMesh, cells: np.ndarray, base: np.ndarray,
              nchild: np.ndarray) -> float:
    """The share by which the children of all changed cells miss filling them together (0: exactly; smoothing moves
    points inside the zone, never its skin)."""
    if not len(cells):
        return 0.0
    vb = before.cell_geometry[0]
    va = after.cell_geometry[0]
    kids = np.concatenate([np.arange(base[c], base[c] + nchild[c]) for c in cells])
    return float(abs(va[kids].sum() - vb[cells].sum()) / abs(vb[cells].sum()))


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
        if short == "non_ortho":
            out["cells_over_70"] = int((a > 70.0).sum())
        for g, idx in groups.items():
            idx = np.asarray(idx, np.int64)
            if len(idx):
                out[f"{short}_max_{g}"] = round(float(a[idx].max()), 2)
    return out


#: a region whose cells to make smaller are at least this share tetrahedra is re-filled, not split (the 1:8 tet
#: split fails the keep rule: see CONFORMING)
REFILL_TET_SHARE = 0.5


def local_refine(case, region: dict, out_case, run, *, levels: int = 1, unit_mm: float = 1000.0) -> LocalResult:
    """The refine_box / refine_near_patch tool: split hexahedra and prisms off the wall, or re-fill a tetrahedral
    region (cfd_local_refill), `levels` times halving the size. Never raises."""
    try:
        v = from_polymesh(Path(case), unit_mm=unit_mm)
        if v is None:
            return LocalResult(ok=False, note="the mesh could not be read")
        tet = tet_cells(v)
        sel = region_cells(v, region)
        layer = layer_cells(v, None)
        cand = sel[~layer[sel]]
        share = float(tet[cand].mean()) if len(cand) else 0.0
        del v
        if share >= REFILL_TET_SHARE:
            from meshpipeline.engines import cfd_local_refill as RF
            return RF.refill(case, region, out_case, run, unit_mm=unit_mm, factor=0.5 ** max(1, int(levels)))
        res = refine(case, region, out_case, run, unit_mm=unit_mm)
        for _k in range(1, max(1, int(levels))):
            if not res.ok:
                break
            nxt = refine(res.mesh, region, Path(str(out_case) + f"_l{_k + 1}"), run, unit_mm=unit_mm)
            if not nxt.ok:
                break
            res = nxt
        return res
    except Exception as exc:  # noqa: BLE001 - a local tool never ends a run
        logger.warning("local_refine failed", exc_info=True)
        return LocalResult(ok=False, note=f"the local refinement stopped: {exc}")


#: rounds of smoothing of the split zone's new inner points (0: none). Measured 2026-12-10: 8 rounds made the
#: worst angle worse (conforming 73.6 -> 77.3), so it is off
SMOOTH_ITERS = 0

#: the check run before and after (the case's own system/ files; points written into constant/polyMesh)
CHECK = "checkMesh -constant"


__all__ = ["CHECK", "LocalResult", "RULE", "Split", "cell_figures", "cell_shapes", "green_fill", "keep_verdict", "local_refine", "smooth_split", "zone_fill", "changed_elsewhere", "frozen_check", "layer_cells", "parse_check",
           "near_segments", "pick_cells", "refine", "region_cells", "prism_cells", "split_cells", "tet_cells", "write_cell_set", "write_split"]


