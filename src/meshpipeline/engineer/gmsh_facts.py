# Responsibility: The gmsh side of LOOK: load a CAD file the same way every time (so numbered parts, faces and edges keep their numbers), measure each one, tessellate it for pictures, and measure the element sizes of a built mesh.
# Boundaries: runs only inside a gmsh child process (routes/*); facts only - it decides nothing. Lengths are millimetres.
# Collaborates with: engineer/scene.py and engineer/mesh_facts.py (read what this writes), engineer/routes/gmsh_fea.py, engineer/part_input.py (what is loaded).
from __future__ import annotations

import logging
import math
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from meshpipeline.contracts.quality_limits import FEA_SCALED_JACOBIAN_LIMIT

logger = logging.getLogger(__name__)

#: a fixed, deliberately skewed direction for the inside test (a ray along an axis would graze box edges)
_PARITY_DIR = np.array([0.5377, 0.7311, 0.4198]) / np.linalg.norm([0.5377, 0.7311, 0.4198])
#: thickness samples per face, and per part in all (the cost guard on a big assembly)
_SAMPLES_PER_FACE = 6
_SAMPLES_PER_PART = 1500
#: corner-node edges of the linear element shapes, by gmsh element type (corner count decides)
_EDGES = {
    4: [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)],                     # tetrahedron
    8: [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],  # hexahedron
    6: [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],  # prism
    5: [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)],     # pyramid
}


#: what a child imports as triangles (engineer/part_input: a mesh upload's canonical STL, or a CAD part's own surface)
SURFACE_SUFFIXES = (".stl",)
#: OpenCascade's STEP reader takes a target unit; its IGES and BREP readers do not (17 Dec, dev: every IGES chat turn
#: died on "Could not set OpenCASCADE target unit 'MM'" - the unit is defined only once a STEP reader has started)
_TARGET_UNIT_SUFFIXES = (".step", ".stp")


def load(gmsh, cad_path: str, unit_to_mm: float = 1.0) -> dict[str, Any]:
    """Import the part, scale it to millimetres, and make an assembly conformal (bonded parts share their faces), the
    same way in every child, so a number the engineer saw in the scene names the same entity in the build. A CAD file
    comes in as the product reads it (an IGES through cad/iges_read, the reader the staging and the check use); an
    STL (SURFACE_SUFFIXES) as a triangle surface split into faces at its folds (load_surface)."""
    gmsh.model.add("part")
    k = float(unit_to_mm or 1.0)
    if Path(str(cad_path)).suffix.lower() in SURFACE_SUFFIXES:
        return load_surface(gmsh, cad_path, k)
    from meshpipeline.cad.iges_read import gmsh_import_path
    with gmsh_import_path(cad_path) as imported:
        unit = "MM" if Path(imported).suffix.lower() in _TARGET_UNIT_SUFFIXES else ""
        gmsh.option.setString("Geometry.OCCTargetUnit", unit)
        gmsh.model.occ.importShapes(str(imported))
        gmsh.model.occ.synchronize()
        closed = close_faces(gmsh, lambda: gmsh.model.occ.importShapes(str(imported)), Path(imported).name)
    if abs(k - 1.0) > 1e-12:
        gmsh.model.occ.dilate(gmsh.model.getEntities(), 0.0, 0.0, 0.0, k, k, k)
        gmsh.model.occ.synchronize()
    vols = gmsh.model.getEntities(3)
    fused = False
    if len(vols) > 1:
        gmsh.model.occ.fragment(vols[:1], vols[1:])
        gmsh.model.occ.synchronize()
        fused = True
    out = {"volumes": len(gmsh.model.getEntities(3)), "bonded": fused, "unit_to_mm": k}
    if closed:
        out["solid_from_faces"] = closed
    return out


def close_faces(gmsh, reimport: Callable[[], None], name: str = "") -> int:
    """A FILE OF FACES THAT CLOSE (MESH-1, as the run's staging reads it: engines/fea_driver.solids_from_shells): a
    STEP or IGES of faces with no solid (most IGES writers write trimmed faces only) is sewn within the clean check's
    own tight tolerance (cad/validity_brep.SEW_TOLERANCE of the part's size) and its closed shells made solids, so
    the engineer's builds and the hex core fill the part the FEA run would fill. A file with solids, or whose faces do
    not close, is read as it is: the model is emptied and `reimport` imports the file again unsewn. Returns how many
    solids it made."""
    if gmsh.model.getEntities(3) or not gmsh.model.getEntities(2):
        return 0
    from meshpipeline.cad.validity_brep import SEW_TOLERANCE

    x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
    diag = float(np.linalg.norm([x1 - x0, y1 - y0, z1 - z0])) or 1.0
    try:
        gmsh.model.occ.healShapes([], float(SEW_TOLERANCE) * diag, False, False, False, True, True)
        gmsh.model.occ.synchronize()
        made = len(gmsh.model.getEntities(3))
    except Exception as exc:  # noqa: BLE001 - the faces as they are
        logger.warning("faces to solid: the faces of %s were not sewn (%s)", name, str(exc)[:200])
        made = 0
    if made:
        logger.info("faces to solid: %s holds faces only; %d solid(s) made from the faces that close", name, made)
        return made
    model = gmsh.model.getCurrent()
    gmsh.model.remove()
    gmsh.model.add(model)
    reimport()
    gmsh.model.occ.synchronize()
    return 0


#: a triangle surface is split into faces where it folds sharper than this (engines/gmsh/surface_volume's angle)
SURFACE_FOLD_DEG = 40.0


def surface_triangles(path: str | Path) -> np.ndarray:
    """An STL's triangles (n, 3, 3), binary or ASCII."""
    from meshpipeline.cad.stl_io import is_ascii_stl, read_binary_corners, read_stl_triangles
    path = Path(path)
    if is_ascii_stl(path):
        return np.asarray(read_stl_triangles(path), dtype=float).reshape(-1, 3, 3)
    return np.asarray(read_binary_corners(path), dtype=float).reshape(-1, 3, 3)


#: gmsh will not load a small binary STL whose 80-byte header is all zeros ("Error loading", a two-triangle sheet):
#: the surface it merges is written with a header that says what it is
_STL_HEADER = b"hexera engineer surface, millimetres"


def _write_stl(path: Path, tris: np.ndarray) -> None:
    rec = np.zeros(len(tris), dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    rec["v"] = tris
    with open(path, "wb") as fh:
        fh.write(_STL_HEADER.ljust(80, b" "))
        fh.write(np.uint32(len(tris)).tobytes())
        fh.write(rec.tobytes())


def closed_surface(tris: np.ndarray) -> bool:
    """Whether a triangle surface closes on itself: every edge, its corners welded, is shared by exactly two
    triangles."""
    if not len(tris):
        return False
    pts = tris.reshape(-1, 3)
    span = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) or 1.0
    _u, inverse = np.unique(np.round(pts / (1e-7 * span)).astype(np.int64), axis=0, return_inverse=True)
    f = inverse.reshape(-1, 3)
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])]
    e = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    _e, counts = np.unique(e, axis=0, return_counts=True)
    return bool(len(counts)) and bool(np.all(counts == 2))


#: how long gmsh may take to split a triangle surface into faces, at the least and per triangle, before the part is
#: read as one face of its triangles instead (19 Dec, lab: a missile STL sent gmsh's face split into an endless loop and
#: the talk waited on it for good)
SPLIT_LIMIT_S = 120.0
SPLIT_S_PER_TRIANGLE = 5e-4


def drop_back_to_back(tris: np.ndarray) -> tuple[np.ndarray, int]:
    """Triangles over the same three corners facing opposite ways enclose nothing, so they cancel in pairs (19 Dec: a
    pair left on its own is a closed sliver of no volume that gmsh's face split never finishes on); copies facing the
    same way are one triangle. Returns the triangles kept and how many were dropped."""
    if len(tris) < 2:
        return tris, 0
    pts = tris.reshape(-1, 3)
    span = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) or 1.0
    _u, inverse = np.unique(np.round(pts / (1e-7 * span)).astype(np.int64), axis=0, return_inverse=True)
    f = inverse.reshape(-1, 3)
    _k, group, counts = np.unique(np.sort(f, axis=1), axis=0, return_inverse=True, return_counts=True)
    if counts.max() < 2:
        return tris, 0
    group = group.reshape(-1)
    o = np.argsort(f, axis=1)
    # which way a triangle faces, against its corners in sorted order: the parity of the sorting permutation
    sign = np.where(((o[:, 0] > o[:, 1]).astype(int) + (o[:, 0] > o[:, 2]) + (o[:, 1] > o[:, 2])) % 2 == 0, 1, -1)
    keep = np.ones(len(tris), bool)
    for g in np.flatnonzero(counts > 1):
        rows = np.flatnonzero(group == g)
        net = int(sign[rows].sum())
        keep[rows] = False
        if net:
            keep[rows[sign[rows] == np.sign(net)][0]] = True
    return tris[keep], int((~keep).sum())


def splits_in_time(stl: Path, limit_s: float) -> bool:
    """Whether gmsh splits this triangle surface into faces within the limit: tried in a child process of its own, which
    is stopped at the limit (a C loop inside gmsh cannot be stopped from here)."""
    import subprocess
    import sys
    try:
        rc = subprocess.run([sys.executable, "-m", "meshpipeline.engineer.gmsh_facts", "split", str(stl)],
                            capture_output=True, timeout=limit_s, check=False)
    except subprocess.TimeoutExpired:
        logger.warning("gmsh did not split %s into faces within %.0f s", stl, limit_s)
        return False
    return rc.returncode == 0


def _split_only(stl: str) -> None:
    import gmsh
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.merge(stl)
        gmsh.model.mesh.removeDuplicateNodes()
        gmsh.model.mesh.classifySurfaces(math.radians(SURFACE_FOLD_DEG), True, True, math.pi)
        gmsh.model.mesh.createGeometry()
    finally:
        gmsh.finalize()


def load_surface(gmsh, path: str | Path, unit_to_mm: float = 1.0) -> dict[str, Any]:
    """A triangle surface (STL) in millimetres: merged, split into faces where it folds sharper than SURFACE_FOLD_DEG
    and given geometry to mesh on - gmsh's own recipe for an STL (engines/gmsh/surface_volume) - and, when it closes,
    the volume inside it. A surface gmsh cannot give geometry to stays one face of its own triangles; an open one has
    no volume. Faces come from the triangles, so they carry no exact radius."""
    path = Path(str(path))
    k = float(unit_to_mm or 1.0)
    tris = surface_triangles(path)
    if not len(tris):
        raise RuntimeError(f"the surface {path.name} holds no triangles")
    tris, dropped = drop_back_to_back(tris * k)
    closed = closed_surface(tris)
    out: dict[str, Any] = {"surface": True, "closed": closed, "triangles": int(len(tris)), "unit_to_mm": k,
                           "bonded": False}
    if dropped:
        out["doubled_triangles_dropped"] = dropped
    limit = max(SPLIT_LIMIT_S, SPLIT_S_PER_TRIANGLE * len(tris))
    with tempfile.TemporaryDirectory(prefix="engineer_surface_") as tmp:
        mm = Path(tmp) / "surface_mm.stl"
        _write_stl(mm, tris)
        splits = splits_in_time(mm, limit)
        gmsh.merge(str(mm))
    gmsh.model.mesh.removeDuplicateNodes()
    if not splits:
        # LOCAL FIX, NEVER FATAL: the part is read as one face of its triangles rather than waited on
        out["faces_from"] = "the triangle surface as one face (it could not be split into faces)"
        out["geometry_note"] = f"gmsh did not split the surface into faces within {limit:.0f} s"
        out["volumes"] = len(gmsh.model.getEntities(3))
        return out
    try:
        gmsh.model.mesh.classifySurfaces(math.radians(SURFACE_FOLD_DEG), True, True, math.pi)
        gmsh.model.mesh.createGeometry()
        gmsh.model.geo.synchronize()
        out["faces_from"] = f"the triangle surface, split where it folds sharper than {SURFACE_FOLD_DEG:g} degrees"
    except Exception as exc:      # noqa: BLE001 - LOCAL FIX, NEVER FATAL: one face of the triangles as they are
        out["faces_from"] = "the triangle surface as one face (it could not be split into faces)"
        out["geometry_note"] = f"{type(exc).__name__}: {exc}"[:200]
    if closed:
        try:
            bodies, cavities = surface_volumes(gmsh, tris)
            if bodies > 1 or cavities:
                out["bodies"], out["sealed_cavities"] = bodies, cavities
        except Exception as exc:      # noqa: BLE001 - faces only, said
            out["volume_note"] = f"{type(exc).__name__}: {exc}"[:200]
    else:
        out["volume_note"] = "the surface does not close, so there is no volume inside it to fill"
    out["volumes"] = len(gmsh.model.getEntities(3))
    return out


def surface_volumes(gmsh, tris: np.ndarray) -> tuple[int, int]:
    """The volumes a closed triangle surface's faces bound, one per BODY (18 Dec: every face went into one volume, so a
    file of two bodies, or one with a sealed cavity, was one volume bounded by all of them): the faces joined across
    their shared curves are one closed piece; a piece nested inside another (cad/triangle_solid.pieces, read on the
    triangles) is a sealed cavity of the smallest piece round it, a hole in that volume. Returns (bodies, cavities)."""
    from scipy.spatial import cKDTree

    from meshpipeline.cad import triangle_solid as TS

    surfs = [t for _d, t in gmsh.model.getEntities(2)]
    parent = {s: s for s in surfs}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_curve: dict[int, list[int]] = {}
    for s in surfs:
        for _d, c in gmsh.model.getBoundary([(2, s)], oriented=False):
            by_curve.setdefault(abs(int(c)), []).append(s)
    for group in by_curve.values():
        for s in group[1:]:
            parent[find(s)] = find(group[0])
    shells: dict[int, list[int]] = {}
    for s in surfs:
        shells.setdefault(find(s), []).append(s)
    groups = list(shells.values())
    if len(groups) == 1:
        gmsh.model.geo.addVolume([gmsh.model.geo.addSurfaceLoop(groups[0])])
        gmsh.model.geo.synchronize()
        return 1, 0
    # how deep each piece sits, read on the triangles; each shell is the piece its faces' nodes lie on
    xyz, f = TS.weld(tris)
    comp, _vol, depth = TS.pieces(xyz, f)
    vert_piece = np.zeros(len(xyz), dtype=np.int64)
    vert_piece[f.reshape(-1)] = np.repeat(comp, 3)
    tree = cKDTree(xyz)
    info = []
    for g in groups:
        pts = np.concatenate([np.asarray(gmsh.model.mesh.getNodes(2, s, includeBoundary=True)[1]).reshape(-1, 3)
                              for s in g])
        piece = int(np.bincount(vert_piece[tree.query(pts)[1]]).argmax())
        box = np.concatenate([pts.min(axis=0), pts.max(axis=0)])
        info.append({"surfs": g, "depth": int(depth[piece]), "box": box})
    outer = [i for i, d in enumerate(info) if d["depth"] % 2 == 0]
    holes: dict[int, list[int]] = {i: [] for i in outer}
    for j, d in enumerate(info):
        if d["depth"] % 2 == 0:
            continue
        holds = [i for i in outer if info[i]["depth"] == d["depth"] - 1
                 and np.all(info[i]["box"][:3] <= d["box"][:3]) and np.all(info[i]["box"][3:] >= d["box"][3:])]
        if holds:
            holes[min(holds, key=lambda i: float(np.prod(info[i]["box"][3:] - info[i]["box"][:3])))].append(j)
    for i in outer:
        loops = [gmsh.model.geo.addSurfaceLoop(info[i]["surfs"])]
        loops += [gmsh.model.geo.addSurfaceLoop(info[j]["surfs"]) for j in holes[i]]
        gmsh.model.geo.addVolume(loops)
    gmsh.model.geo.synchronize()
    return len(outer), sum(len(v) for v in holes.values())


def _tri_areas(X: np.ndarray, T: np.ndarray) -> np.ndarray:
    if not len(T):
        return np.zeros(0)
    return 0.5 * np.linalg.norm(np.cross(X[T[:, 1]] - X[T[:, 0]], X[T[:, 2]] - X[T[:, 0]]), axis=1)


def _curve_chain(gmsh, c: int, tag_index: dict[int, int], X: np.ndarray) -> np.ndarray:
    """A curve's mesh nodes in order along it (its line elements chained end to end), mm; (0, 3) when it has none."""
    types, _et, nodes = gmsh.model.mesh.getElements(1, c)
    segs = [np.asarray(n, dtype=np.int64).reshape(-1, int(gmsh.model.mesh.getElementProperties(int(t))[3]))[:, :2]
            for t, n in zip(types, nodes, strict=True)]
    segs = [s for s in segs if len(s)]
    if not segs:
        return np.zeros((0, 3))
    S = np.vstack(segs)
    nxt: dict[int, list[int]] = {}
    for a, b in S:
        nxt.setdefault(int(a), []).append(int(b))
        nxt.setdefault(int(b), []).append(int(a))
    start = next((n for n, v in nxt.items() if len(v) == 1), int(S[0, 0]))
    order, seen, cur = [start], {start}, start
    while True:
        step = next((n for n in nxt.get(cur, []) if n not in seen), None)
        if step is None:
            break
        order.append(step)
        seen.add(step)
        cur = step
    rows = [tag_index[n] for n in order if n in tag_index]
    return X[rows] if rows else np.zeros((0, 3))


def _box(gmsh, dim: int, tag: int) -> list[float]:
    return [float(v) for v in gmsh.model.getBoundingBox(dim, tag)]


def _r(v: float, k: int = 4) -> float:
    if v == 0 or not math.isfinite(v):
        return float(v)
    return float(f"{v:.{k}g}")


def tessellate(gmsh, diag: float, *, keep: bool = False) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A light surface tessellation for pictures, thickness rays and pick lookups: nodes (n,3) mm, triangles (m,3),
    the face tag of each triangle. `keep`: a triangle surface keeps its own triangles (they are the part)."""
    if not keep:
        gmsh.option.setNumber("Mesh.MeshSizeMax", diag / 30.0)
        gmsh.option.setNumber("Mesh.MeshSizeMin", diag / 3000.0)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 16)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.model.mesh.generate(2)
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    index = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
    index[tags.astype(np.int64)] = np.arange(len(tags))
    X = xyz.reshape(-1, 3)
    tris, owner = [], []
    for _d, s in gmsh.model.getEntities(2):
        types, _et, nodes = gmsh.model.mesh.getElements(2, s)
        for t, n in zip(types, nodes, strict=True):
            if t != 2:
                continue
            T = index[np.asarray(n, dtype=np.int64).reshape(-1, 3)]
            tris.append(T)
            owner.append(np.full(len(T), s, dtype=np.int64))
    T = np.vstack(tris) if tris else np.zeros((0, 3), dtype=np.int64)
    F = np.concatenate(owner) if owner else np.zeros(0, dtype=np.int64)
    return X, T, F


def ray_hits(origins: np.ndarray, dirs: np.ndarray, A: np.ndarray, B: np.ndarray, C: np.ndarray,
             *, eps: float) -> tuple[np.ndarray, np.ndarray]:
    """Moller-Trumbore, batched: for each ray (unit directions) the nearest hit distance past eps (inf for none) and
    how many triangles it crosses past eps (for the inside test).

    BY BLOCKS OF NEIGHBOURS (18 Dec: 71 of the 99 s a 255-face part's first reading took were these rays, every ray
    tested against every triangle): the triangles go into small blocks of near ones, each with a ball round it, and a
    ray is tested only against the triangles of the blocks whose ball it passes through. The same hits."""
    k = len(origins)
    nearest = np.full(k, np.inf)
    count = np.zeros(k, dtype=np.int64)
    if k == 0 or len(A) == 0:
        return nearest, count
    order, centre, radius = _ray_blocks(A, B, C)
    e1, e2 = B - A, C - A
    for i0 in range(0, k, _RAYS_AT_ONCE):
        to = centre[None, :, :] - origins[i0:i0 + _RAYS_AT_ONCE, None, :]
        along = np.einsum("rbk,rk->rb", to, dirs[i0:i0 + _RAYS_AT_ONCE])
        # (room for rounding: the distance is a difference of squares)
        reach = radius + 1e-6 * (radius.max() + float(np.abs(to).max()))
        rays, blocks = np.nonzero((np.einsum("rbk,rbk->rb", to, to) - along ** 2 <= reach ** 2) & (along >= -reach))
        for j in range(0, len(rays), _PAIRS_AT_ONCE):
            at = blocks[j:j + _PAIRS_AT_ONCE, None] * _BLOCK + np.arange(_BLOCK)
            r, n = np.repeat(rays[j:j + _PAIRS_AT_ONCE], _BLOCK), at.reshape(-1)
            inside = n < len(order)
            r, tri = i0 + r[inside], order[n[inside]]
            d, b, c = dirs[r], e1[tri], e2[tri]
            p = np.cross(d, c)
            det = np.einsum("nk,nk->n", p, b)
            ok = np.abs(det) > 1e-14
            inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
            s = origins[r] - A[tri]
            u = np.einsum("nk,nk->n", s, p) * inv
            q = np.cross(s, b)
            v = np.einsum("nk,nk->n", d, q) * inv
            t = np.einsum("nk,nk->n", c, q) * inv
            hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > eps)
            np.minimum.at(nearest, r[hit], t[hit])
            np.add.at(count, r[hit], 1)
    return nearest, count


#: ray_hits: triangles in a block, rays tested against the blocks at once, (ray, block) pairs looked into at once
_BLOCK, _RAYS_AT_ONCE, _PAIRS_AT_ONCE = 16, 128, 20_000


def _ray_blocks(A: np.ndarray, B: np.ndarray, C: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The triangles in an order that keeps near ones together (their centres along a Z-order curve), and the centre
    and radius of a ball round each block of _BLOCK of them."""
    mid = (A + B + C) / 3.0
    lo = mid.min(axis=0)
    cell = ((mid - lo) / (float((mid - lo).max()) or 1.0) * 1023).astype(np.int64)
    code = np.zeros(len(mid), dtype=np.int64)
    for bit in range(10):
        for axis in range(3):
            code |= ((cell[:, axis] >> bit) & 1) << (3 * bit + axis)
    order = np.argsort(code, kind="stable")
    starts = np.arange(0, len(order), _BLOCK)
    low = np.minimum.reduceat(np.minimum(np.minimum(A, B), C)[order], starts, axis=0)
    high = np.maximum.reduceat(np.maximum(np.maximum(A, B), C)[order], starts, axis=0)
    return order, (low + high) / 2.0, np.linalg.norm(high - low, axis=1) / 2.0


def _outward_and_thickness(X, T, part_tris: np.ndarray, samples: np.ndarray, eps: float):
    """For sample triangles of one part: their outward normals and the solid's thickness under each (inf where the
    ray found no far side)."""
    A, B, C = X[T[part_tris, 0]], X[T[part_tris, 1]], X[T[part_tris, 2]]
    sA, sB, sC = X[T[samples, 0]], X[T[samples, 1]], X[T[samples, 2]]
    q = (sA + sB + sC) / 3.0
    n = np.cross(sB - sA, sC - sA)
    norm = np.linalg.norm(n, axis=1)
    n = n / np.where(norm > 0, norm, 1.0)[:, None]
    probe = q + eps * n
    _, crossings = ray_hits(probe, np.repeat(_PARITY_DIR[None, :], len(q), axis=0), A, B, C, eps=0.0)
    inside = crossings % 2 == 1
    n = np.where(inside[:, None], -n, n)        # outward
    thick, _ = ray_hits(q, -n, A, B, C, eps=eps * 10)
    return q, n, thick


def scene_facts(gmsh, unit_to_mm: float = 1.0, *, surface: bool = False) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Every part, face and edge with what it is and how big, in mm: the LOOK tools read this. `surface`: the part
    was loaded as a triangle surface (load_surface) - measured on its own triangles, with no exact radii."""
    k = float(unit_to_mm)
    vols = [t for _d, t in gmsh.model.getEntities(3)]
    surfs = [t for _d, t in gmsh.model.getEntities(2)]
    curves = [t for _d, t in gmsh.model.getEntities(1)]
    boxes = [_box(gmsh, d, t) for d, t in gmsh.model.getEntities(3)] or [_box(gmsh, 2, s) for s in surfs]
    lo = np.min([b[:3] for b in boxes], axis=0)
    hi = np.max([b[3:] for b in boxes], axis=0)
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    X, T, F = tessellate(gmsh, diag, keep=surface)
    if not surface and len(X):
        # THE PART'S REAL SIZE (17 Dec): the box of points on its faces, as the geometry check measures it -
        # OpenCascade's default envelope is loose (a B-spline part's by several per cent); kept inside that envelope
        # (gmsh's own tessellation bounds gave a box of nothing like the part on a solid staged in metres)
        lo, hi = np.maximum(X.min(axis=0), lo), np.minimum(X.max(axis=0), hi)
        diag = float(np.linalg.norm(hi - lo)) or diag
    eps = diag * 1e-7
    areas = _tri_areas(X, T)

    def area_of(s: int) -> float:
        if not surface:
            return float(gmsh.model.occ.getMass(2, s))
        return float(areas[F == s].sum())

    def centre_of_face(s: int) -> list[float]:
        if not surface:
            return list(gmsh.model.occ.getCenterOfMass(2, s))
        own = F == s
        a = areas[own]
        if not len(a) or a.sum() <= 0:
            return [float(v) for v in np.add(_box(gmsh, 2, s)[:3], _box(gmsh, 2, s)[3:]) / 2]
        c = X[T[own]].mean(axis=1)
        return [float(v) for v in (c * a[:, None]).sum(axis=0) / a.sum()]

    face_parts: dict[int, list[int]] = {s: [] for s in surfs}
    part_faces: dict[int, list[int]] = {}
    for v in vols:
        _up, down = gmsh.model.getAdjacencies(3, v)
        part_faces[v] = [int(s) for s in down]
        for s in down:
            face_parts.setdefault(int(s), []).append(v)
    face_edges: dict[int, list[int]] = {}
    edge_faces: dict[int, list[int]] = {c: [] for c in curves}
    for s in surfs:
        _up, down = gmsh.model.getAdjacencies(2, s)
        face_edges[s] = [int(c) for c in down]
        for c in down:
            edge_faces.setdefault(int(c), []).append(s)

    # thickness: per part, rays from sample triangles of each face, through that part's own triangles only
    tri_of_face: dict[int, np.ndarray] = {s: np.nonzero(F == s)[0] for s in surfs}
    face_thick: dict[int, list[float]] = {s: [] for s in surfs}
    face_out_normal: dict[int, list[float]] = {}
    edge_samples: dict[int, list[tuple[np.ndarray, float]]] = {c: [] for c in curves}
    edge_nodes: dict[int, set[int]] = {}
    tag_index = {}
    ntags, _x, _p = gmsh.model.mesh.getNodes()
    for i, t in enumerate(ntags):
        tag_index[int(t)] = i
    for c in curves:
        nt, _x, _p = gmsh.model.mesh.getNodes(1, c, includeBoundary=True)
        edge_nodes[c] = {tag_index[int(t)] for t in nt if int(t) in tag_index}
    chains = {c: _curve_chain(gmsh, c, tag_index, X) for c in curves} if surface else {}

    def length_of(c: int) -> float:
        if not surface:
            return float(gmsh.model.occ.getMass(1, c))
        p = chains.get(c)
        return float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum()) if p is not None and len(p) > 1 else 0.0

    def part_mass(v: int, own_faces: list[int]) -> tuple[float, list[float]]:
        if not surface:
            return float(gmsh.model.occ.getMass(3, v)), list(gmsh.model.occ.getCenterOfMass(3, v))
        rows = np.concatenate([np.nonzero(F == s)[0] for s in own_faces] or [np.zeros(0, dtype=np.int64)])
        if not len(rows):
            b = _box(gmsh, 3, v)
            return 0.0, [float(x) for x in np.add(b[:3], b[3:]) / 2]
        a, b, c = X[T[rows, 0]], X[T[rows, 1]], X[T[rows, 2]]
        six = np.einsum("ij,ij->i", a, np.cross(b, c))
        vol = float(six.sum()) / 6.0
        if abs(vol) <= 1e-30:
            return 0.0, [float(x) for x in X[T[rows]].reshape(-1, 3).mean(axis=0)]
        cen = ((a + b + c) * six[:, None]).sum(axis=0) / (4.0 * six.sum())
        return abs(vol), [float(x) for x in cen]
    for v in vols:
        own = np.concatenate([tri_of_face[s] for s in part_faces[v] if len(tri_of_face.get(s, ()))] or
                             [np.zeros(0, dtype=np.int64)])
        if not len(own):
            continue
        per = max(1, min(_SAMPLES_PER_FACE, _SAMPLES_PER_PART // max(len(part_faces[v]), 1)))
        picks, owners, near_edge = [], [], []
        rng = np.random.default_rng(int(v))
        for s in part_faces[v]:
            tri = tri_of_face.get(s, np.zeros(0, dtype=np.int64))
            if not len(tri):
                continue
            chosen = tri if len(tri) <= per else rng.choice(tri, per, replace=False)
            for t in chosen:
                picks.append(int(t))
                owners.append(s)
                near_edge.append(-1)
            # one sample beside each of the face's edges (thickness and outward normal NEXT TO the edge)
            for c in face_edges.get(s, []):
                nodes = edge_nodes.get(c) or set()
                if not nodes:
                    continue
                touching = [int(t) for t in tri if T[t, 0] in nodes or T[t, 1] in nodes or T[t, 2] in nodes]
                if touching:
                    picks.append(touching[len(touching) // 2])
                    owners.append(s)
                    near_edge.append(c)
        if not picks:
            continue
        q, n, thick = _outward_and_thickness(X, T, own, np.asarray(picks), eps)
        for i, s in enumerate(owners):
            if near_edge[i] >= 0:
                edge_samples[near_edge[i]].append((n[i], float(thick[i])))
            else:
                if math.isfinite(thick[i]):
                    face_thick[s].append(float(thick[i]))
                face_out_normal.setdefault(s, [float(x) for x in n[i]])

    parts = []
    for v in vols:
        b = _box(gmsh, 3, v)
        mass, centre = part_mass(v, part_faces[v])
        parts.append({
            "id": f"P{v}", "tag": v, "name": gmsh.model.getEntityName(3, v) or "",
            "box_mm": [_r(x * k) for x in b],
            "centre_mm": [_r(x * k) for x in centre],
            "volume_mm3": _r(mass * k ** 3),
            "faces": [f"F{s}" for s in part_faces[v]],
            "touches": sorted({f"P{o}" for s in part_faces[v] for o in face_parts.get(s, []) if o != v}),
        })
    faces = []
    for s in surfs:
        kind = gmsh.model.getType(2, s)
        radius = None
        if not surface:      # (a face of triangles has no exact radius: none is said)
            try:
                lo_p, hi_p = gmsh.model.getParametrizationBounds(2, s)
                mid = [(a + b) / 2 for a, b in zip(lo_p, hi_p, strict=True)]
                kmax, kmin, _d1, _d2 = gmsh.model.getPrincipalCurvatures(s, mid)
                kk = max(abs(float(kmax[0])), abs(float(kmin[0])))
                if kk > 1e-9 and kind != "Plane":
                    radius = _r(1.0 / kk * k)
            except Exception:      # noqa: BLE001 - a surface type gmsh cannot take curvatures on: no radius
                radius = None
        area = area_of(s)
        perim = sum(length_of(c) for c in face_edges.get(s, []))
        th = sorted(face_thick.get(s) or [])
        nb = sorted({f"F{o}" for c in face_edges.get(s, []) for o in edge_faces.get(c, []) if o != s})
        faces.append({
            "id": f"F{s}", "tag": s, "kind": kind, "area_mm2": _r(area * k * k),
            "box_mm": [_r(x * k) for x in _box(gmsh, 2, s)],
            "centre_mm": [_r(x * k) for x in centre_of_face(s)],
            "radius_mm": radius,
            "outward_normal": [_r(x, 3) for x in face_out_normal[s]] if s in face_out_normal else None,
            "width_mm": _r(2.0 * area / perim * k) if perim > 0 else None,
            "thickness_mm": _r(th[len(th) // 2] * k) if th else None,
            "thinnest_mm": _r(th[0] * k) if th else None,
            "parts": [f"P{v}" for v in face_parts.get(s, [])],
            "edges": [f"E{c}" for c in face_edges.get(s, [])],
            "neighbours": nb,
        })
    edges = []
    for c in curves:
        kind = gmsh.model.getType(1, c)
        radius = None
        if surface:
            p = chains.get(c)
            mid = list(p[len(p) // 2]) if p is not None and len(p) else \
                [float(v) for v in np.add(_box(gmsh, 1, c)[:3], _box(gmsh, 1, c)[3:]) / 2]
        else:
            lo_p, hi_p = gmsh.model.getParametrizationBounds(1, c)
            tm = [(lo_p[0] + hi_p[0]) / 2]
            mid = gmsh.model.getValue(1, c, tm)
        if kind != "Line" and not surface:
            try:
                kk = abs(float(gmsh.model.getCurvature(1, c, tm)[0]))
                radius = _r(1.0 / kk * k) if kk > 1e-9 else None
            except Exception:      # noqa: BLE001
                radius = None
        smp = edge_samples.get(c) or []
        wedge = None
        if len(smp) >= 2:
            n1, n2 = smp[0][0], smp[1][0]
            ang = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(n1, n2))))))
            wedge = _r(180.0 - ang, 3)
        th = sorted(t for _n, t in smp if math.isfinite(t))
        edges.append({
            "id": f"E{c}", "tag": c, "kind": kind, "length_mm": _r(length_of(c) * k),
            "box_mm": [_r(x * k) for x in _box(gmsh, 1, c)],
            "middle_mm": [_r(x * k) for x in mid],
            "radius_mm": radius,
            "wedge_deg": wedge,
            "thickness_beside_mm": _r(th[0] * k) if th else None,
            "faces": [f"F{s}" for s in edge_faces.get(c, [])],
            "parts": sorted({f"P{v}" for s in edge_faces.get(c, []) for v in face_parts.get(s, [])}),
        })
    # the polyline of each edge (pictures draw and label it)
    lines = []
    line_owner = []
    for c in curves:
        if surface:
            pts = chains.get(c)
            if pts is None or len(pts) < 2:
                continue
            pts = pts[np.unique(np.linspace(0, len(pts) - 1, min(len(pts), 48)).round().astype(int))]
        else:
            lo_p, hi_p = gmsh.model.getParametrizationBounds(1, c)
            ts = np.linspace(lo_p[0], hi_p[0], 24)
            pts = np.asarray(gmsh.model.getValue(1, c, list(ts))).reshape(-1, 3)
        lines.append(pts)
        line_owner.append(np.full(len(pts), c, dtype=np.int64))
    facts = {
        "unit_to_mm": k,
        "box_mm": [_r(x * k) for x in [*lo, *hi]],
        "diag_mm": _r(diag * k),
        "parts": parts, "faces": faces, "edges": edges,
    }
    arrays = {
        "X": X * k, "T": T, "F": F,
        "L": np.vstack(lines) * k if lines else np.zeros((0, 3)),
        "Lc": np.concatenate(line_owner) if line_owner else np.zeros(0, dtype=np.int64),
    }
    return facts, arrays


def _edge_lengths(X: np.ndarray, conn: np.ndarray) -> np.ndarray:
    """Mean edge length of each element from its corner nodes (rows of `conn`, corners first)."""
    corners = conn.shape[1]
    pairs = _EDGES.get(corners)
    if pairs is None:            # a triangle (3) or a quad (4 in 2D is handled by the caller)
        pairs = [(i, (i + 1) % corners) for i in range(corners)]
    total = np.zeros(len(conn))
    for a, b in pairs:
        total += np.linalg.norm(X[conn[:, a]] - X[conn[:, b]], axis=1)
    return total / len(pairs)


def _stats(v: np.ndarray) -> dict[str, float | int]:
    if not len(v):
        return {"count": 0}
    return {"count": int(len(v)), "median": _r(float(np.median(v))), "mean": _r(float(v.mean())),
            "min": _r(float(v.min())), "max": _r(float(v.max())),
            "p10": _r(float(np.percentile(v, 10))), "p90": _r(float(np.percentile(v, 90)))}


#: gmsh element types: corners of the linear shape each one starts with
_CORNERS = {1: 2, 8: 2, 2: 3, 9: 3, 3: 4, 10: 4, 16: 4, 4: 4, 11: 4, 5: 8, 12: 8, 17: 8, 6: 6, 13: 6, 18: 6,
            7: 5, 14: 5, 19: 5}
_KIND = {4: "tetrahedra", 11: "tetrahedra", 5: "hexahedra", 12: "hexahedra", 17: "hexahedra", 6: "prisms",
         13: "prisms", 18: "prisms", 7: "pyramids", 14: "pyramids", 19: "pyramids"}
#: the most element centroids kept for "what size is it here?" lookups after the build
SAMPLE_CAP = 300_000


#: THE FEA SHAPE LIMIT (#1130, 16 Dec): the scaled Jacobian of each tetrahedron's corners, the same number for 4- and
#: 10-node tets (contracts/quality_limits.FEA_SCALED_JACOBIAN_LIMIT). An element under it is "past the limit": counted,
#: listed and worked on, never a refusal; only an invalid element fails a mesh. The list names every element under it.
SHAPE_FLOOR = FEA_SCALED_JACOBIAN_LIMIT
#: a flow mesh's list keeps gmsh minSICN under this (the CFD bar itself is engines/gmsh/driver.CFD_SICN_FLOOR)
SICN_LIST_FLOOR = 0.1
#: what the shape figure is, by mesh
SJ_METRIC = ("scaled Jacobian of each tetrahedron's corners (1 is ideal; under 0 is inverted, or a 10-node tet that is "
             "invalid when curved)")
SICN_METRIC = "gmsh minSICN (1 is ideal, under 0 is inverted)"
#: (FEA) hexahedra, prisms and pyramids: Verdict's scaled Jacobian at their corners (engines/solid_shape, the figure
#: the delivered mesh's measure reads for them, engines/fea_quality._measure_mixed); gmsh's corner order is Nastran's
_SOLID_CARD = {"hexahedra": "CHEXA", "prisms": "CPENTA", "pyramids": "CPYRAM"}
#: the worst elements always listed, and the most listed in all
WORST_LISTED = 20
WORST_CAP = 200
#: element faces by corner count (padded to 4 with -1), for neighbours across a shared face
_FACES = {4: [(0, 1, 2, -1), (0, 1, 3, -1), (0, 2, 3, -1), (1, 2, 3, -1)],
          8: [(0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
          6: [(0, 1, 2, -1), (3, 4, 5, -1), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)],
          5: [(0, 1, 2, 3), (0, 1, 4, -1), (1, 2, 4, -1), (2, 3, 4, -1), (3, 0, 4, -1)]}


def _node_places(gmsh, index: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """For every node row: the dimension (0 corner, 1 edge, 2 face, 3 inside) and tag of the CAD entity it lies on."""
    dim = np.full(n, 3, dtype=np.int64)
    tag = np.zeros(n, dtype=np.int64)
    for d in (2, 1, 0):
        for _d, t in gmsh.model.getEntities(d):
            got = gmsh.model.mesh.getNodes(d, t, includeBoundary=False, returnParametricCoord=False)[0]
            if len(got):
                rows = index[np.asarray(got, dtype=np.int64)]
                rows = rows[rows >= 0]
                dim[rows], tag[rows] = d, t
    return dim, tag


def bad_elements(gmsh, index: np.ndarray, X: np.ndarray, blocks: list[dict[str, Any]],
                 floor: float = SHAPE_FLOOR, metric: str = SJ_METRIC) -> dict[str, Any]:
    """The worst elements and every element under the floor (at most WORST_CAP): each one's shape value (`metric`:
    the corner scaled Jacobian on an FEA mesh, the same figure the quality block and the panel read), kind, size
    and shortest edge, where it is (coordinates, part, the CAD faces / edges / corners its nodes lie on, or the
    nearest face when it is inside), and the median size of the elements round it."""
    q = np.concatenate([b["q"] for b in blocks])
    C = np.vstack([b["c"] for b in blocks])
    H = np.concatenate([b["h"] for b in blocks])
    starts = np.cumsum([0] + [len(b["q"]) for b in blocks])
    under = int((q < floor).sum())
    order = np.argsort(q, kind="stable")
    pick = order[:max(WORST_LISTED, min(under, WORST_CAP))]
    ndim, ntag = _node_places(gmsh, index, len(X))
    on_face = np.flatnonzero(ndim == 2)
    prefix = {0: "V", 1: "E", 2: "F"}
    rows = []
    for k, i in enumerate(pick):
        bi = int(np.searchsorted(starts, i, side="right") - 1)
        b = blocks[bi]
        conn = b["conn"][int(i - starts[bi])]
        pts = X[conn]
        edges = [float(np.linalg.norm(pts[a] - pts[c])) for a, c in _EDGES.get(len(conn), [])]
        touches = sorted({f"{prefix[int(ndim[r])]}{int(ntag[r])}" for r in conn if ndim[r] < 3})
        row: dict[str, Any] = {
            "rank": k + 1, "shape": _r(float(q[i]), 4), "kind": b["kind"], "at_mm": [_r(float(x)) for x in C[i]],
            "size_mm": _r(float(H[i])), "shortest_edge_mm": _r(min(edges)) if edges else None,
            "part": f"P{b['v']}", "touches": touches}
        if not touches and len(on_face):
            d = np.linalg.norm(X[on_face] - C[i], axis=1)
            j = int(np.argmin(d))
            row["inside"] = {"nearest_face": f"F{int(ntag[on_face[j]])}", "depth_mm": _r(float(d[j]))}
        if k < 40:
            # its corners, so a picture can outline the element itself
            row["corners_mm"] = [[_r7(x) for x in p] for p in pts]
            near = np.linalg.norm(C - C[i], axis=1) <= 3.0 * max(float(H[i]), 1e-12)
            near[i] = False
            if near.any():
                row["neighbours_size_mm"] = _r(float(np.median(H[near])))
        rows.append(row)
    return {"floor": floor, "under_floor": under, "listed": len(rows), "worst": rows, "metric": metric}


def growth(blocks: list[dict[str, Any]], X: np.ndarray | None = None) -> dict[str, Any] | None:
    """How fast the element size changes between neighbours (elements sharing a face): the largest ratio of the two
    sizes, and the 99th percentile of it."""
    keys, owner = [], []
    H = np.concatenate([b["h"] for b in blocks])
    start = 0
    for b in blocks:
        faces = _FACES.get(b["conn"].shape[1])
        if faces is None:
            start += len(b["h"])
            continue
        conn = b["conn"]
        for f in faces:
            cols = [conn[:, j] if j >= 0 else np.full(len(conn), -1, dtype=np.int64) for j in f]
            keys.append(np.sort(np.stack(cols, axis=1), axis=1))
            owner.append(np.arange(len(conn), dtype=np.int64) + start)
        start += len(b["h"])
    if not keys:
        return None
    K = np.vstack(keys)
    O = np.concatenate(owner)
    order = np.lexsort(K.T[::-1])
    K, O = K[order], O[order]
    same = np.all(K[1:] == K[:-1], axis=1)
    if not same.any():
        return None
    a, b = O[:-1][same], O[1:][same]
    ratio = np.maximum(H[a], H[b]) / np.maximum(np.minimum(H[a], H[b]), 1e-12)
    starts = np.cumsum([0] + [len(blk["h"]) for blk in blocks])

    def corners(i: int) -> list[list[float]] | None:
        bi = int(np.searchsorted(starts, i, side="right") - 1)
        if X is None:
            return None
        return [[_r7(x) for x in p] for p in X[blocks[bi]["conn"][int(i - starts[bi])]]]
    return {"max": _r(float(ratio.max()), 3), "p99": _r(float(np.percentile(ratio, 99)), 3),
            "meaning": "the size ratio of two elements that share a face",
            "worst_at": _jumps(np.vstack([blk["c"] for blk in blocks]), H, a, b, ratio, corners)}


#: WHERE THE GROWTH JUMPS ARE (the picture set's close-ups, Areen 16 Dec): the worst JUMPS_LISTED pairs, each a few of
#: its element sizes from any other listed
JUMPS_LISTED = 8


def _r7(v) -> float:
    """A coordinate kept to 7 figures: a 0.07 mm element 146 mm from the origin needs them (4 figures is 0.1 mm)."""
    return float(f"{float(v):.7g}")


def _jumps(C: np.ndarray, H: np.ndarray, a: np.ndarray, b: np.ndarray, ratio: np.ndarray,
           corners=None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for k in np.argsort(-ratio, kind="stable")[:400]:
        i, j = int(a[k]), int(b[k])
        at = (C[i] + C[j]) / 2
        small = float(min(H[i], H[j]))
        if any(float(np.linalg.norm(at - np.asarray(o["at_mm"]))) <= 6.0 * max(small, o["sizes_mm"][0])
               for o in out):
            continue
        lo_i, hi_i = (i, j) if H[i] <= H[j] else (j, i)
        out.append({"at_mm": [_r(float(x)) for x in at], "ratio": _r(float(ratio[k]), 3),
                    "sizes_mm": [_r(small), _r(float(max(H[i], H[j])))],
                    # the two elements themselves (the smaller first), so a picture can outline them
                    "pair_mm": [[_r7(x) for x in C[lo_i]], [_r7(x) for x in C[hi_i]]]})
        if corners is not None:
            got = [corners(lo_i), corners(hi_i)]
            if all(got):
                out[-1]["pair_corners_mm"] = got
        if len(out) >= JUMPS_LISTED:
            break
    return out


def mesh_volume(X: np.ndarray, blocks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The volume the mesh fills, mm3, from its tetrahedra's corners (a quadratic tet's curved sides are not counted:
    the straight-sided volume is what a coarse mesh of a thin or curved section loses or gains). None when the mesh
    has elements of another kind, whose volume this does not add up."""
    if not blocks or any(b["kind"] != "tetrahedra" for b in blocks):
        return None
    total, by_part = 0.0, {}
    for b in blocks:
        p = X[b["conn"]]
        v = np.abs(np.einsum("ij,ij->i", p[:, 1] - p[:, 0], np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 0]))) / 6.0
        s = float(v.sum())
        total += s
        by_part[f"P{b['v']}"] = by_part.get(f"P{b['v']}", 0.0) + s
    return {"mesh_mm3": _r(total), "by_part_mm3": {k: _r(v) for k, v in by_part.items()}}


#: gmsh's 10-node tetrahedron -> the solver's (its last two midside nodes swapped)
GMSH_TET10_TO_SOLVER = (0, 1, 2, 3, 4, 5, 6, 7, 9, 8)


#: the solver measures kept per tetrahedron block (engines/fea_quality.element_measures)
_TET_KEYS = ("scaled_jacobian", "aspect", "jac_ratio", "min_dihedral", "max_dihedral")


def tet_measures(X: np.ndarray) -> dict[str, np.ndarray]:
    """engines/fea_quality.element_measures on one block of tetrahedra (E, 4|10, 3; midside nodes in the solver's
    order), in chunks: the corner scaled Jacobian (#1130: one figure for 4- and 10-node tets, below 0 when invalid,
    curved included), the aspect and Jacobian ratios, the dihedral angles."""
    from meshpipeline.engines.fea_quality import element_measures

    got: dict[str, list[np.ndarray]] = {k: [] for k in _TET_KEYS}
    for at in range(0, len(X), 200_000):
        m = element_measures(X[at:at + 200_000])
        for key in _TET_KEYS:
            got[key].append(np.asarray(m[key], dtype=float))
    return {k: np.concatenate(v) if v else np.zeros(0) for k, v in got.items()}


def shape_measures(blocks: list[np.ndarray], measured: list[dict[str, np.ndarray]] | None = None) -> dict[str, Any]:
    """The tetrahedra's shape as the solvers judge it (engines/fea_quality.element_measures): the worst and the 99th
    percentile of aspect ratio (1 ideal) and Jacobian ratio (1 straight), the smallest and largest dihedral angle.
    `measured`: tet_measures already taken on the same blocks (not measured twice)."""
    parts: dict[str, list[np.ndarray]] = {"aspect": [], "jac_ratio": [], "min_dihedral": [], "max_dihedral": []}
    for k, X in enumerate(blocks):
        m = measured[k] if measured is not None and k < len(measured) and measured[k] is not None \
            else tet_measures(X)
        for key in parts:
            parts[key].append(np.asarray(m[key], dtype=float))
    a, j = np.concatenate(parts["aspect"]), np.concatenate(parts["jac_ratio"])
    lo, hi = np.concatenate(parts["min_dihedral"]), np.concatenate(parts["max_dihedral"])

    def fin(v: np.ndarray) -> np.ndarray:
        return v[np.isfinite(v)]
    out = {"metric": "solver shape measures on the tetrahedra (aspect 1 ideal; Jacobian ratio 1 straight)",
           "max_aspect": _r(float(fin(a).max()), 3) if len(fin(a)) else None,
           "aspect_p99": _r(float(np.percentile(fin(a), 99)), 3) if len(fin(a)) else None,
           "max_jacobian_ratio": _r(float(fin(j).max()), 3) if len(fin(j)) else None,
           "min_dihedral": _r(float(lo.min()), 2), "max_dihedral": _r(float(hi.max()), 2),
           "folded": int((~np.isfinite(a)).sum() + (~np.isfinite(j)).sum())}
    return out


def through_wall(scene: dict[str, Any], faces: dict[str, Any]) -> dict[str, float]:
    """Per thin face (one whose thickness the scene measured): its thickness over the median element size built on
    it - about how many elements lie through that wall."""
    out: dict[str, float] = {}
    for f in scene.get("faces") or []:
        t = f.get("thickness_mm")
        h = (faces.get(str(f.get("id"))) or {}).get("median")
        if t and h:
            out[str(f["id"])] = round(float(t) / float(h), 2)
    return out


def mesh_facts(gmsh, unit_to_mm: float = 1.0, *, fea: bool = False) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """The measured element size of the built mesh on every part, face and edge (mean edge length of each element,
    then its spread), the element kinds and counts, and the shape figure; plus element centroids and sizes for
    lookups anywhere. The shape figure: on an FEA mesh (`fea`) the corner scaled Jacobian of every tetrahedron
    (#1130, held to SHAPE_FLOOR; a 10-node tet invalid when curved reads below 0) and Verdict's corner scaled Jacobian
    on its hexahedra, prisms and pyramids (engines/solid_shape); gmsh minSICN for any block that cannot be measured
    so, said in the metric. On a flow mesh gmsh minSICN throughout."""
    k = float(unit_to_mm)
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    index = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
    index[tags.astype(np.int64)] = np.arange(len(tags))
    X = xyz.reshape(-1, 3) * k
    out: dict[str, Any] = {"parts": {}, "faces": {}, "edges": {}, "kinds": {}, "elements": 0, "nodes": int(len(tags))}
    cents, sizes, owner = [], [], []
    worst = []
    by_kind: dict[str, float] = {}
    # every element's shape, place, size and corners, for the worst-element list and the growth rate
    blocks: list[dict[str, Any]] = []
    tet_x: list[np.ndarray] = []
    used: list[np.ndarray] = []     # every node the volume elements hold (their mid-side nodes too)
    tet_m: list[dict[str, np.ndarray] | None] = []
    # (FEA) the kinds read on gmsh minSICN, and why a tetrahedron block's scaled Jacobian could not be measured
    sicn_kinds: set[str] = set()
    sj_missing: list[str] = []
    for _d, v in gmsh.model.getEntities(3):
        types, etags, nodes = gmsh.model.mesh.getElements(3, v)
        per = []
        q_here = None
        for t, et, n in zip(types, etags, nodes, strict=True):
            c = _CORNERS.get(int(t))
            if c is None:
                continue
            nn = gmsh.model.mesh.getElementProperties(int(t))[3]
            used.append(np.unique(np.asarray(n, dtype=np.int64)))
            conn = index[np.asarray(n, dtype=np.int64).reshape(-1, nn)[:, :c]]
            h = _edge_lengths(X, conn)
            per.append(h)
            cents.append(X[conn].mean(axis=1))
            sizes.append(h)
            owner.append(np.full(len(h), v, dtype=np.int64))
            kind = _KIND.get(int(t), str(t))
            out["kinds"][kind] = out["kinds"].get(kind, 0) + int(len(h))
            out["elements"] += int(len(h))
            q = None
            if int(t) in (4, 11):
                # C (16 Dec): the solver's shape measures on the tetrahedra, midside nodes in the solver's order
                full = index[np.asarray(n, dtype=np.int64).reshape(-1, nn)]
                if nn == 10:
                    full = full[:, list(GMSH_TET10_TO_SOLVER)]
                tet_x.append(X[full])
                tet_m.append(None)
                if fea:
                    # THE FEA SHAPE FIGURE (#1130): the corner scaled Jacobian, the one the limit, the list and the
                    # panel read. LOCAL FIX, NEVER FATAL: a block it cannot be measured on reads gmsh minSICN, said
                    try:
                        tet_m[-1] = tet_measures(tet_x[-1])
                        q = tet_m[-1]["scaled_jacobian"]
                    except Exception as exc:      # noqa: BLE001
                        sj_missing.append(f"{kind} in P{v}: {type(exc).__name__}: {exc}"[:200])
            elif fea and kind in _SOLID_CARD:
                try:
                    from meshpipeline.engines import solid_shape

                    q = np.asarray(solid_shape.element_measures(X, conn, _SOLID_CARD[kind])["scaled_jacobian"], float)
                except Exception as exc:      # noqa: BLE001 - LOCAL FIX, NEVER FATAL: minSICN for that block, said
                    sj_missing.append(f"{kind} in P{v}: {type(exc).__name__}: {exc}"[:200])
            if q is None:
                q = np.asarray(gmsh.model.mesh.getElementQualities(list(et), "minSICN"))
                if fea:
                    sicn_kinds.add(kind)
            if len(q):
                worst.append(q)
                by_kind[kind] = min(by_kind.get(kind, 1.0), _r(float(q.min()), 3))
                q_here = _r(float(q.min()), 3) if q_here is None else min(q_here, _r(float(q.min()), 3))
            blocks.append({"q": q if len(q) == len(h) else np.ones(len(h)), "c": cents[-1], "h": h, "v": v,
                           "kind": kind, "conn": conn})
        allh = np.concatenate(per) if per else np.zeros(0)
        out["parts"][f"P{v}"] = _stats(allh)
        if q_here is not None:
            out["parts"][f"P{v}"]["min_quality"] = q_here
    if tet_x:
        try:
            out["shape"] = shape_measures(tet_x, tet_m)
        except Exception as exc:      # noqa: BLE001 - the solver measures are a LOOK; the mesh stands without them
            out["shape"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    # THE NODES OF THE SOLID MESH (16 Dec): the model's node list also holds nodes no volume element uses - the
    # mid-side nodes of a second-order surface on linear tets (the demo shaft: 48,653 listed, 21,383 in its tets) -
    # so the count is of the nodes the volume elements hold, the figure a solver deck carries
    if used:
        out["nodes"] = int(len(np.unique(np.concatenate(used))))
    q_all = np.concatenate(worst) if worst else np.zeros(0)
    metric, limit = SICN_METRIC, SICN_LIST_FLOOR
    if fea:
        metric, limit = SJ_METRIC, SHAPE_FLOOR
        if any(b["kind"] in _SOLID_CARD for b in blocks):
            metric += "; hexahedra, prisms and pyramids: the scaled Jacobian at their corners"
        if sicn_kinds:
            metric += "; read on gmsh minSICN instead: " + ", ".join(sorted(sicn_kinds))
        if sj_missing:
            metric += " (the scaled Jacobian could not be measured on " + "; ".join(sj_missing[:3]) + ")"
    out["quality"] = {"metric": metric, "limit": limit,
                      "under_limit": int((q_all < limit).sum()) if len(q_all) else 0,
                      "min": _r(float(q_all.min()), 3) if len(q_all) else None,
                      "p1": _r(float(np.percentile(q_all, 1)), 3) if len(q_all) else None,
                      "under_0.1": int((q_all < 0.1).sum()) if len(q_all) else 0,
                      "inverted": int((q_all <= 0).sum()) if len(q_all) else 0,
                      "min_by_kind": by_kind}
    vol = mesh_volume(X, blocks)
    if vol is not None:
        out["volume"] = vol
    if blocks:
        try:
            out["bad_elements"] = bad_elements(gmsh, index, X, blocks, floor=limit, metric=metric)
        except Exception as exc:      # noqa: BLE001 - the list is a LOOK; the mesh stands without it
            out["bad_elements"] = {"error": f"{type(exc).__name__}: {exc}"}
        g = growth(blocks, X)
        if g is not None:
            out["growth"] = g
    for _d, s in gmsh.model.getEntities(2):
        types, _et, nodes = gmsh.model.mesh.getElements(2, s)
        per = []
        for t, n in zip(types, nodes, strict=True):
            c = _CORNERS.get(int(t))
            if c is None:
                continue
            nn = gmsh.model.mesh.getElementProperties(int(t))[3]
            conn = index[np.asarray(n, dtype=np.int64).reshape(-1, nn)[:, :c]]
            per.append(_edge_lengths(X, conn))
        out["faces"][f"F{s}"] = _stats(np.concatenate(per) if per else np.zeros(0))
    for _d, c in gmsh.model.getEntities(1):
        types, _et, nodes = gmsh.model.mesh.getElements(1, c)
        per = []
        for t, n in zip(types, nodes, strict=True):
            if _CORNERS.get(int(t)) != 2:
                continue
            nn = gmsh.model.mesh.getElementProperties(int(t))[3]
            conn = index[np.asarray(n, dtype=np.int64).reshape(-1, nn)[:, :2]]
            per.append(np.linalg.norm(X[conn[:, 0]] - X[conn[:, 1]], axis=1))
        out["edges"][f"E{c}"] = _stats(np.concatenate(per) if per else np.zeros(0))
    C = np.vstack(cents) if cents else np.zeros((0, 3))
    H = np.concatenate(sizes) if sizes else np.zeros(0)
    O = np.concatenate(owner) if owner else np.zeros(0, dtype=np.int64)
    if len(H) > SAMPLE_CAP:
        keep = np.random.default_rng(0).choice(len(H), SAMPLE_CAP, replace=False)
        C, H, O = C[keep], H[keep], O[keep]
    # the surface mesh for pictures of the mesh
    tris, towner = [], []
    for _d, s in gmsh.model.getEntities(2):
        types, _et, nodes = gmsh.model.mesh.getElements(2, s)
        for t, n in zip(types, nodes, strict=True):
            c = _CORNERS.get(int(t))
            if c not in (3, 4):
                continue
            nn = gmsh.model.mesh.getElementProperties(int(t))[3]
            conn = index[np.asarray(n, dtype=np.int64).reshape(-1, nn)[:, :c]]
            if c == 4:
                conn = np.vstack([conn[:, [0, 1, 2]], conn[:, [0, 2, 3]]])
            tris.append(conn)
            towner.append(np.full(len(conn), s, dtype=np.int64))
    arrays = {"C": C, "H": H, "O": O, "MX": X,
              "MT": np.vstack(tris) if tris else np.zeros((0, 3), dtype=np.int64),
              "MF": np.concatenate(towner) if towner else np.zeros(0, dtype=np.int64)}
    return out, arrays


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["split"]:
        _split_only(sys.argv[2])
        sys.exit(0)
    sys.exit(2)
