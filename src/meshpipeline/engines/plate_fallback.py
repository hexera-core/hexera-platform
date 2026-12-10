# Responsibility: The SOLID MESH OF A BODY THE SWEEP CANNOT TAKE WHOLE: swept bricks wherever a piece of it is a
# prism, and tetrahedra only in the pieces that are not, joined to the bricks through pyramids on their shared quad
# faces (gmsh builds the pyramids itself where a tetrahedral volume meets quadrangles) - and the plain tetrahedral
# mesh of a body (the `solid` treatment, and the last way on).
# Boundaries: runs gmsh in this process (one body); writes the body's B-rep into the work folder it is given.
# Collaborates with: engines/plate_prism.py (the reading: axis, levels), engines/model_build.py (its caller).
"""LOCAL FALLBACK: BRICKS WHERE THEY FIT, TETRAHEDRA WHERE THEY DO NOT.

1. The body is cut (gmsh OCC fragment) by a plane at every level of the prism reading and by CURTAINS: every flat
   face's outline square to the axis, swept along it through the whole body, and a box round every face that is
   neither flat on a level nor runs along the axis (a hole across the plate, a fillet at a floor, a chamfer), one
   element size out. Every piece then lies in one slab over one region.
2. A piece is a PRISM when all its faces are flat on its two levels or run along the axis, with one face below and
   one above of the same area. Its upper face is meshed as a copy of the lowest face of its column (gmsh periodic),
   its vertical edges get one node per layer, its side faces are structured quads - and its bricks are made here,
   layer by layer, from the lower face's quads (a wedge under a triangle).
3. Every other piece is meshed by gmsh with tetrahedra; where it meets a prism's quads gmsh puts a pyramid on each
   quad, so the mesh is conformal (no tie): CTETRA + CPYRAM.
Nodes are merged by position at the end. Checked: every element's volume positive, the mesh's volume against the
CAD's, and the free faces' area against the CAD's surface (a crack between bricks and tetrahedra would show there).
A body this cannot mesh is meshed with tetrahedra whole (mesh_tets), said - never a failed body.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from meshpipeline.engines import plate_prism as pp

#: gmsh element type -> (our kind, node count)
_GMSH = {4: ("CTETRA", 4), 5: ("CHEXA", 8), 6: ("CPENTA", 6), 7: ("CPYRAM", 5)}


@dataclass
class Solid:
    xyz: np.ndarray
    blocks: dict[str, np.ndarray]          # kind -> (e, k) 0-based
    record: dict = field(default_factory=dict)


def _gmsh_start(name: str):
    import gmsh

    if not gmsh.isInitialized():
        gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.NumThreads", 1)
    gmsh.clear()
    gmsh.model.add(name)
    return gmsh


def _import(gmsh, solid, work: Path) -> list[int]:
    from OCP.BRepTools import BRepTools

    work.mkdir(parents=True, exist_ok=True)
    path = work / "body.brep"
    BRepTools.Write_s(solid, str(path))
    got = gmsh.model.occ.importShapes(str(path))
    gmsh.model.occ.synchronize()
    return [t for d, t in got if d == 3]


def _collect(gmsh, vols: list[int] | None = None) -> tuple[np.ndarray, dict[str, np.ndarray], dict[int, int]]:
    tags, coords, _ = gmsh.model.mesh.getNodes()
    index = {int(t): i for i, t in enumerate(tags)}
    xyz = np.asarray(coords, float).reshape(-1, 3)
    blocks: dict[str, list] = {}
    for _d, v in gmsh.model.getEntities(3):
        if vols is not None and v not in vols:
            continue
        types, _etags, enodes = gmsh.model.mesh.getElements(3, v)
        for ty, en in zip(types, enodes, strict=True):
            if int(ty) not in _GMSH:
                continue
            kind, k = _GMSH[int(ty)]
            conn = np.array([index[int(n)] for n in en], int).reshape(-1, k)
            blocks.setdefault(kind, []).append(conn)
    return xyz, {k: np.vstack(v) for k, v in blocks.items()}, index


def _orient(xyz: np.ndarray, blocks: dict[str, np.ndarray]) -> int:
    """Every solid element turned to a positive volume; how many were turned."""
    from meshpipeline.engines.model_deck import solid_volumes

    flip = {"CTETRA": [0, 2, 1, 3], "CPYRAM": [0, 3, 2, 1, 4], "CHEXA": [4, 5, 6, 7, 0, 1, 2, 3],
            "CPENTA": [3, 4, 5, 0, 1, 2]}
    n = 0
    for kind, conn in blocks.items():
        v = solid_volumes(xyz, conn, kind)
        neg = v < 0
        if neg.any():
            conn[neg] = conn[neg][:, flip[kind]]
            n += int(neg.sum())
    return n


def _squeeze(xyz: np.ndarray, blocks: dict[str, np.ndarray]) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    used = np.unique(np.concatenate([c.ravel() for c in blocks.values()])) if blocks else np.zeros(0, int)
    new = -np.ones(len(xyz), int)
    new[used] = np.arange(len(used))
    return xyz[used], {k: new[c] for k, c in blocks.items()}


def mesh_tets(solid, work: Path | str, *, size_mm: float, order: int = 1) -> Solid:
    """The body meshed whole with linear tetrahedra (CTETRA) at `size_mm`."""
    gmsh = _gmsh_start("tets")
    try:
        _import(gmsh, solid, Path(work))
        gmsh.option.setNumber("Mesh.MeshSizeMax", float(size_mm))
        gmsh.option.setNumber("Mesh.MeshSizeMin", float(size_mm) / 10)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 12)
        gmsh.option.setNumber("Mesh.Algorithm3D", 1)
        gmsh.model.mesh.generate(3)
        xyz, blocks, _ = _collect(gmsh)
    finally:
        gmsh.clear()
    xyz, blocks = _squeeze(xyz, blocks)
    turned = _orient(xyz, blocks)
    rec = {"tetra": int(len(blocks.get("CTETRA", ()))), "hex_share": 0.0, "turned": turned}
    if order != 1:
        rec["order_note"] = "second-order tetrahedra are not built by this route: linear CTETRA delivered"
    return Solid(xyz=xyz, blocks=blocks, record=rec)


# -------------------------------------------------------------------------------------------- the local fallback

def _plane_face(gmsh, origin, e1, e2, d, lo_xy, hi_xy, z) -> int:
    occ = gmsh.model.occ
    pts = []
    for a, b in ((lo_xy[0], lo_xy[1]), (hi_xy[0], lo_xy[1]), (hi_xy[0], hi_xy[1]), (lo_xy[0], hi_xy[1])):
        p = origin + e1 * a + e2 * b + d * z
        pts.append(occ.addPoint(*[float(v) for v in p]))
    lines = [occ.addLine(pts[i], pts[(i + 1) % 4]) for i in range(4)]
    return occ.addPlaneSurface([occ.addCurveLoop(lines)])


def _rect_curtain(gmsh, origin, e1, e2, d, lo_xy, hi_xy, z0, h) -> list[tuple[int, int]]:
    occ = gmsh.model.occ
    pts = []
    for a, b in ((lo_xy[0], lo_xy[1]), (hi_xy[0], lo_xy[1]), (hi_xy[0], hi_xy[1]), (lo_xy[0], hi_xy[1])):
        p = origin + e1 * a + e2 * b + d * z0
        pts.append(occ.addPoint(*[float(v) for v in p]))
    lines = [(1, occ.addLine(pts[i], pts[(i + 1) % 4])) for i in range(4)]
    out = occ.extrude(lines, *[float(v) for v in d * h])
    return [x for x in out if x[0] == 2]


def _normals(gmsh, tag: int, n: int = 4) -> np.ndarray:
    lo, hi = gmsh.model.getParametrizationBounds(2, tag)
    uv = []
    for a in np.linspace(0.1, 0.9, n):
        for b in np.linspace(0.1, 0.9, n):
            uv += [lo[0] + a * (hi[0] - lo[0]), lo[1] + b * (hi[1] - lo[1])]
    nn = np.asarray(gmsh.model.getNormal(tag, uv), float).reshape(-1, 3)
    ln = np.linalg.norm(nn, axis=1)
    return nn[ln > 1e-12] / ln[ln > 1e-12, None]


def _face_kind(gmsh, tag: int, d: np.ndarray) -> str:
    """"cap" (flat, square to the axis), "side" (runs along it) or "other"."""
    ns = _normals(gmsh, tag)
    if not len(ns):
        return "other"
    c = np.abs(ns @ d)
    if c.min() > 1 - 1e-6:
        return "cap"
    if c.max() < pp.ALONG_TOL:
        return "side"
    return "other"


def mesh_mixed(solid, prism: pp.Prism | None, work: Path | str, *, size_mm: float) -> Solid:
    """Bricks in the prism pieces, tetrahedra (and pyramids at their quads) in the rest; the whole body in
    tetrahedra when this cannot be done (said in the record)."""
    work = Path(work)
    try:
        return _mesh_mixed(solid, work, size_mm=size_mm)
    except Exception as exc:  # noqa: BLE001 - never a failed body: tetrahedra whole, said
        got = mesh_tets(solid, work, size_mm=size_mm)
        got.record["fallback"] = (f"the bricks-and-tetrahedra mesh could not be made ({type(exc).__name__}: "
                                  f"{str(exc)[:200]}): the body is meshed with tetrahedra whole")
        return got


def _mesh_mixed(solid, work: Path, *, size_mm: float) -> Solid:
    from meshpipeline.engines import plate_sweep as ps

    pr = pp.read(solid, fill_cross_holes=False)
    if len(pr.levels) < 2:
        raise ValueError("no levels to sweep between")
    d, e1, e2, origin = pr.axis, pr.e1, pr.e2, pr.origin
    lo, hi = pp.bbox(solid)
    diag = float(np.linalg.norm(hi - lo))
    tol = 1e-5 * diag + 1e-6          # levels and positions; nodes closer than this are one
    gmsh = _gmsh_start("mixed")
    try:
        vols = _import(gmsh, solid, work)
        if len(vols) != 1:
            raise ValueError(f"{len(vols)} volumes")
        occ = gmsh.model.occ
        corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        uv = np.c_[(corners - origin) @ e1, (corners - origin) @ e2]
        m = 0.1 * diag + 1.0
        lo_xy, hi_xy = uv.min(axis=0) - m, uv.max(axis=0) + m
        z_lo, z_hi = pr.levels[0] - m, pr.levels[-1] + m
        tools: list[tuple[int, int]] = []
        for z in pr.levels[1:-1]:
            tools.append((2, _plane_face(gmsh, origin, e1, e2, d, lo_xy, hi_xy, z)))
        occ.synchronize()
        # curtains: the outline of every cap, and a box round every face that is neither cap nor side
        caps, others, bands = [], [], []
        for _dd, f in gmsh.model.getBoundary([(3, vols[0])], oriented=False):
            k = _face_kind(gmsh, f, d)
            (caps if k == "cap" else others if k == "other" else bands if not _vertical_curves(gmsh, f, d, tol)
             else []).append(f)
        curves = sorted({abs(c) for f in caps for _dd, c in gmsh.model.getBoundary([(2, f)], oriented=False)})
        for c in curves:
            got = occ.copy([(1, c)])
            b = gmsh.model.getBoundingBox(1, c)
            z = float(np.dot(np.array(b[:3]), d))
            occ.translate(got, *[float(v) for v in d * (z_lo - z)])
            tools += [x for x in occ.extrude(got, *[float(v) for v in d * (z_hi - z_lo)]) if x[0] == 2]
        for f in others:
            b = np.array(gmsh.model.getBoundingBox(2, f))
            bc = np.array([[x, y, z] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])])
            fuv = np.c_[(bc - origin) @ e1, (bc - origin) @ e2]
            tools += _rect_curtain(gmsh, origin, e1, e2, d, fuv.min(axis=0) - size_mm, fuv.max(axis=0) + size_mm,
                                   z_lo, z_hi - z_lo)
        for f in bands:
            # a side that closes on itself (a round hole or boss) has no edge along the axis to start its rows
            # from: two walls from its middle cut it in two
            b = np.array(gmsh.model.getBoundingBox(2, f))
            bc = np.array([[x, y, z] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])])
            fuv = np.c_[(bc - origin) @ e1, (bc - origin) @ e2]
            mid = fuv.mean(axis=0)
            tools += _rect_curtain(gmsh, origin, e1, e2, d, mid, fuv.max(axis=0) + size_mm, z_lo, z_hi - z_lo)
        out, _ = occ.fragment([(3, vols[0])], tools)
        occ.synchronize()
        pieces = [t for dd, t in out if dd == 3]
        # leftover tool pieces that bound no volume
        loose = [(2, s) for _dd, s in gmsh.model.getEntities(2) if not gmsh.model.getAdjacencies(2, s)[0].size]
        if loose:
            gmsh.model.removeEntities(loose, recursive=True)
        loose1 = [(1, c) for _dd, c in gmsh.model.getEntities(1) if not gmsh.model.getAdjacencies(1, c)[0].size]
        if loose1:
            gmsh.model.removeEntities(loose1, recursive=True)
        # classify the pieces
        prism_pieces, tet_pieces = {}, []
        layers = {}
        for p in pieces:
            fs = [f for _dd, f in gmsh.model.getBoundary([(3, p)], oriented=False)]
            kinds = {f: _face_kind(gmsh, f, d) for f in fs}
            bb = np.array(gmsh.model.getBoundingBox(3, p))
            bc = np.array([[x, y, z] for x in (bb[0], bb[3]) for y in (bb[1], bb[4]) for z in (bb[2], bb[5])])
            zl, zh = float(((bc - origin) @ d).min()), float(((bc - origin) @ d).max())
            caps_ = [f for f in fs if kinds[f] == "cap"]
            low = [f for f in caps_ if abs(_cap_level(gmsh, f, origin, d) - zl) < tol]
            high = [f for f in caps_ if abs(_cap_level(gmsh, f, origin, d) - zh) < tol]
            ok = (all(kinds[f] in ("cap", "side") for f in fs) and len(low) == 1 and len(high) == 1
                  and all(len(_vertical_curves(gmsh, f, d, tol)) == 2 for f in fs if kinds[f] == "side")
                  and len(caps_) == 2 and abs(occ.getMass(2, low[0]) - occ.getMass(2, high[0]))
                  <= 1e-6 * max(occ.getMass(2, low[0]), 1e-9))
            if ok:
                prism_pieces[p] = (low[0], high[0], zl, zh)
                layers[p] = max(1, int(round((zh - zl) / size_mm)))
            else:
                tet_pieces.append(p)
        if not prism_pieces:
            raise ValueError("no piece of the body is a prism")
        # one layer count per slab (pieces side by side in a slab share side faces)
        slab_n: dict[tuple[float, float], int] = {}
        for p, (_b, _t, zl, zh) in prism_pieces.items():
            key = (round(zl, 6), round(zh, 6))
            slab_n[key] = max(slab_n.get(key, 1), layers[p])
        cols = _columns(gmsh, prism_pieces, origin, d, e1, e2, tol)
        for p in prism_pieces:
            zl, zh = prism_pieces[p][2], prism_pieces[p][3]
            if sum(slab_n[(round(a[2], 6), round(a[3], 6))] for q, a in prism_pieces.items()
                   if cols[q] == cols[p]) < ps.MIN_LAYERS:
                slab_n[(round(zl, 6), round(zh, 6))] = ps.MIN_LAYERS
        gmsh.option.setNumber("Mesh.MeshSizeMax", float(size_mm))
        gmsh.option.setNumber("Mesh.MeshSizeMin", float(size_mm) / 10)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 12)
        gmsh.option.setNumber("Mesh.Algorithm", 8)
        gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 1)
        masters: dict[int, tuple[int, float]] = {}
        for p, (b, t, zl, zh) in prism_pieces.items():
            n = slab_n[(round(zl, 6), round(zh, 6))]
            for f in (b, t):
                gmsh.model.mesh.setRecombine(2, f)
            for _dd, f in gmsh.model.getBoundary([(3, p)], oriented=False):
                if f in (b, t):
                    continue
                vc = _vertical_curves(gmsh, f, d, tol)
                for c in vc:
                    gmsh.model.mesh.setTransfiniteCurve(c, n + 1)
                corners = sorted({abs(v) for c in vc for _d0, v in gmsh.model.getBoundary([(1, c)], oriented=False)})
                gmsh.model.mesh.setTransfiniteSurface(f, cornerTags=corners if len(corners) == 4 else [])
                gmsh.model.mesh.setRecombine(2, f)
        # every cap of a column a copy of its lowest cap
        for col, faces in _column_caps(gmsh, prism_pieces, cols, origin, d).items():
            del col
            faces.sort(key=lambda fz: fz[1])
            f0, z0 = faces[0]
            for f, z in faces[1:]:
                if f == f0:
                    continue
                tr = [1, 0, 0, d[0] * (z - z0), 0, 1, 0, d[1] * (z - z0), 0, 0, 1, d[2] * (z - z0), 0, 0, 0, 1]
                gmsh.model.mesh.setPeriodic(2, [f], [f0], [float(v) for v in tr])
                masters[f] = (f0, z - z0)
        gmsh.model.mesh.generate(2)
        # tetrahedra only in the pieces that are not prisms
        # the prism pieces leave the model (their faces and the faces' meshes stay): gmsh fills only the rest
        gmsh.model.removeEntities([(3, p) for p in prism_pieces], recursive=False)
        if tet_pieces:
            gmsh.model.mesh.generate(3)
        xyz_g, tet_blocks, index = _collect(gmsh, tet_pieces)
        # the bricks, layer by layer from each prism piece's lower face
        hexa, penta = [], []
        extra: list[np.ndarray] = []
        base = len(xyz_g)
        for b, _t, zl, zh in prism_pieces.values():
            n = slab_n[(round(zl, 6), round(zh, 6))]
            types, _et, en = gmsh.model.mesh.getElements(2, b)
            for ty, nodes in zip(types, en, strict=True):
                k = {3: 4, 2: 3}.get(int(ty))
                if k is None:
                    continue
                conn = np.array([index[int(x)] for x in nodes], int).reshape(-1, k)
                for c in conn:
                    pts = xyz_g[c]
                    nrm = (np.cross(pts[2] - pts[0], pts[3] - pts[1]) if k == 4 else
                           np.cross(pts[1] - pts[0], pts[2] - pts[0]))
                    if nrm @ d < 0:
                        c = c[::-1]
                    rows = [list(c)]
                    for layer in range(1, n + 1):
                        row = []
                        for i in c:
                            extra.append(xyz_g[i] + d * (zh - zl) * layer / n)
                            row.append(base + len(extra) - 1)
                        rows.append(row)
                    for layer in range(n):
                        (hexa if k == 4 else penta).append(rows[layer] + rows[layer + 1])
        xyz = np.vstack([xyz_g, np.array(extra).reshape(-1, 3)]) if extra else xyz_g
        blocks = dict(tet_blocks)
        if hexa:
            blocks["CHEXA"] = np.array(hexa, int)
        if penta:
            blocks["CPENTA"] = np.array(penta, int)
    finally:
        gmsh.clear()
    xyz, blocks = _merge(xyz, blocks, tol)
    xyz, blocks = _squeeze(xyz, blocks)
    turned = _orient(xyz, blocks)
    from meshpipeline.engines.model_deck import solid_volumes

    vol = float(sum(solid_volumes(xyz, c, k).sum() for k, c in blocks.items()))
    n_all = sum(len(c) for c in blocks.values())
    rec = {"hexa": int(len(blocks.get("CHEXA", ()))), "penta": int(len(blocks.get("CPENTA", ()))),
           "tetra": int(len(blocks.get("CTETRA", ()))), "pyramids": int(len(blocks.get("CPYRAM", ()))),
           "hex_share": round(len(blocks.get("CHEXA", ())) / n_all, 4) if n_all else 0.0,
           "prism_pieces": len(prism_pieces), "tet_pieces": len(tet_pieces), "turned": turned,
           "mesh_volume_mm3": round(vol, 3), "cad_volume_mm3": round(pr.volume_mm3, 3),
           "free_face_area_mm2": round(free_area(xyz, blocks), 3), "cad_area_mm2": round(pp.area(solid), 3),
           "where_tets": "the pieces that are not prisms (round every face neither flat on a level nor along the "
                         "axis, one element size out), joined to the bricks by pyramids"}
    return Solid(xyz=xyz, blocks=blocks, record=rec)


def _cap_level(gmsh, f: int, origin, d) -> float:
    b = np.array(gmsh.model.getBoundingBox(2, f))
    return float((np.array([(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2]) - origin) @ d)


def _vertical(gmsh, c: int, d: np.ndarray, tol: float) -> bool:
    """A curve running straight along the axis (its two ends apart along it only)."""
    ends = [t for _dd, t in gmsh.model.getBoundary([(1, c)], oriented=False)]
    if len(ends) != 2:
        return False
    p = [np.asarray(gmsh.model.getValue(0, t, []), float) for t in ends]
    v = p[1] - p[0]
    return float(np.linalg.norm(v - (v @ d) * d)) < tol < abs(float(v @ d))


def _vertical_curves(gmsh, f: int, d: np.ndarray, tol: float) -> list[int]:
    """The curves of face f that run along the axis."""
    return sorted({abs(c) for _d1, c in gmsh.model.getBoundary([(2, f)], oriented=False)
                   if _vertical(gmsh, abs(c), d, tol)})


def _columns(gmsh, prism_pieces: dict, origin, d, e1, e2, tol) -> dict[int, int]:
    """Prism pieces over the same region of the plan (their lower faces' centres and areas alike) are one
    column."""
    keys: list[tuple[float, float, float]] = []
    out = {}
    for p, (b, _t, _zl, _zh) in prism_pieces.items():
        c = np.asarray(gmsh.model.occ.getCenterOfMass(2, b), float) - origin
        a = float(gmsh.model.occ.getMass(2, b))
        key = (float(c @ e1), float(c @ e2), a)
        hit = next((i for i, k in enumerate(keys) if abs(k[0] - key[0]) < 10 * tol and abs(k[1] - key[1]) < 10 * tol
                    and abs(k[2] - a) <= 1e-6 * max(a, 1e-12)), None)
        if hit is None:
            keys.append(key)
            hit = len(keys) - 1
        out[p] = hit
    return out


def _column_caps(gmsh, prism_pieces: dict, cols: dict, origin, d) -> dict[int, list[tuple[int, float]]]:
    out: dict[int, list] = {}
    for p, (b, t, zl, zh) in prism_pieces.items():
        lst = out.setdefault(cols[p], [])
        for f, z in ((b, zl), (t, zh)):
            if all(f != g for g, _z in lst):
                lst.append((f, z))
    return out


def _merge(xyz: np.ndarray, blocks: dict[str, np.ndarray], tol: float):
    """Nodes closer than tol are one node."""
    from scipy.spatial import cKDTree

    tree = cKDTree(xyz)
    pairs = tree.query_pairs(tol, output_type="ndarray")
    parent = np.arange(len(xyz))

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a, b in pairs:
        ra, rb = root(int(a)), root(int(b))
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    rep = np.array([root(i) for i in range(len(xyz))])
    return xyz, {k: rep[c] for k, c in blocks.items()}


_FACES = {"CTETRA": ((0, 2, 1), (0, 1, 3), (1, 2, 3), (0, 3, 2)),
          "CPYRAM": ((0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)),
          "CPENTA": ((0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)),
          "CHEXA": ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))}


def free_faces(blocks: dict[str, np.ndarray]) -> list[tuple[int, ...]]:
    """The element faces used by one element only (the mesh's outside, and any crack)."""
    seen: dict[tuple, list] = {}
    for kind, conn in blocks.items():
        for f in _FACES[kind]:
            for c in conn[:, list(f)]:
                seen.setdefault(tuple(sorted(int(x) for x in c)), []).append(tuple(int(x) for x in c))
    return [v[0] for v in seen.values() if len(v) == 1]


def free_area(xyz: np.ndarray, blocks: dict[str, np.ndarray]) -> float:
    a = 0.0
    for f in free_faces(blocks):
        p = xyz[list(f)]
        if len(f) == 3:
            a += 0.5 * float(np.linalg.norm(np.cross(p[1] - p[0], p[2] - p[0])))
        else:
            a += 0.5 * float(np.linalg.norm(np.cross(p[2] - p[0], p[3] - p[1])))
    return a


__all__ = ["Solid", "free_area", "free_faces", "mesh_mixed", "mesh_tets"]
