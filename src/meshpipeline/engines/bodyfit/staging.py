# Responsibility: Stage a CAD body for the body-fitted route and measure what its plan is sized from: the body's box, its wetted area, and its narrowest width.
# Owns: the staged CAD copy and its metre factor (bodyfit_cad.json), and the width measure (PLAN-cfd-9's input).
# Boundaries: no mesher runs here; the closed-solid test is the mesh script's (it needs the B-rep in gmsh). The surface it measures is the shared OCC tessellation (input.stl, metres), the same one the CAD-fidelity gate holds the mesh to.
# Collaborates with: engines/bodyfit/runner.py (the staging seam), engines/bodyfit/driver.py (reads the measure), engines/bodyfit/bodyfit_mesh.py (reads the staged CAD).
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np

#: the staged CAD and its record (the file, the factor that takes the numbers gmsh reads to metres)
CAD_RECORD = "bodyfit_cad.json"
CAD_STEM = "bodyfit_input"
#: the width measure: area-weighted sample points on the surface, a chord each way along the normal
WIDTH_SAMPLES = 6000
WIDTH_PERCENTILE = 5.0


def stage_cad(geom_path, ws, prepared) -> Path | None:
    """Copy the uploaded CAD beside the case and record its metre factor. None when the upload is not a CAD
    file (this route meshes a B-rep) or the units are not known (the size would be a guess)."""
    from meshpipeline.contracts.intake_formats import is_cad
    geom_path, ws = Path(geom_path), Path(ws)
    if not is_cad(geom_path):
        return None
    factor = getattr(prepared, "to_metres", None)
    if factor is None:
        return None
    dst = ws / f"{CAD_STEM}{geom_path.suffix.lower()}"
    if geom_path.resolve() != dst.resolve():
        shutil.copy2(geom_path, dst)
    (ws / CAD_RECORD).write_text(json.dumps({"file": dst.name, "to_metres": float(factor)}))
    return dst


def read_cad_record(ws) -> dict:
    try:
        d = json.loads((Path(ws) / CAD_RECORD).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def body_triangles(ws) -> np.ndarray:
    """The staged surface's triangles (metres), (n, 3, 3); empty when there is none."""
    from meshpipeline.cad.stl_io import read_stl_triangles
    p = Path(ws) / "input.stl"
    if not p.exists():
        return np.zeros((0, 3, 3))
    t = np.asarray(read_stl_triangles(p), dtype=float)
    return t.reshape(-1, 3, 3)


def surface_facts(tris: np.ndarray) -> dict:
    """{bbox_min, bbox_max, extent, area} of a triangle set (metres)."""
    p = tris.reshape(-1, 3)
    lo, hi = p.min(axis=0), p.max(axis=0)
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    return {"bbox_min": lo.tolist(), "bbox_max": hi.tolist(), "extent": float((hi - lo).max()),
            "area": float(0.5 * np.linalg.norm(n, axis=1).sum())}


def narrowest_width(tris: np.ndarray, *, samples: int = WIDTH_SAMPLES, seed: int = 7) -> float | None:
    """The body's narrowest width: from area-weighted points on the surface, the shorter chord along the
    normal either way to the next wall (through the solid: its thickness; out of it: a gap to another of its
    parts), the WIDTH_PERCENTILE by area. Either way a narrow width needs small wall cells, so the two are not
    told apart. None when no chord meets a wall.

    PLAN-cfd-9, A FILE OF SEVERAL SOLIDS (solids that touch or pass into each other: a hub and its blades): only the
    wall the fused body keeps is measured (several_solids_chords). A point on one solid that lies inside or on
    another is no wall of the body, and a chord into a solid that meets another solid's face first, or out of it
    that meets another solid face to face, is the overlap or the contact, not a width (the 6-blade impeller of
    1 Dec read 2.7 um, its hub and blade faces in each other, and its wall cell went to the floor)."""
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    t = np.asarray(tris, dtype=float).reshape(-1, 3, 3)
    if not len(t):
        return None
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area = 0.5 * np.linalg.norm(n, axis=1)
    keep = area > 0
    t, n, area = t[keep], n[keep], area[keep]
    if not len(t):
        return None
    n = n / (2.0 * area)[:, None]
    pts = t.reshape(-1, 3)
    vp = vtk.vtkPoints()
    vp.SetData(numpy_to_vtk(pts.copy(), deep=True))
    ids = np.arange(len(pts), dtype=np.int64).reshape(-1, 3)
    ca = vtk.vtkCellArray()
    ca.SetCells(len(ids), numpy_to_vtkIdTypeArray(np.hstack([np.full((len(ids), 1), 3), ids]).ravel(), deep=True))
    pd = vtk.vtkPolyData()
    pd.SetPoints(vp)
    pd.SetPolys(ca)
    loc = vtk.vtkStaticCellLocator()
    loc.SetDataSet(pd)
    loc.BuildLocator()
    rng = np.random.default_rng(seed)
    k = min(int(samples), max(64, len(t)))
    pick = rng.choice(len(t), size=k, replace=True, p=area / area.sum())
    r1, r2 = rng.random(k), rng.random(k)
    flip = r1 + r2 > 1.0
    r1[flip], r2[flip] = 1.0 - r1[flip], 1.0 - r2[flip]
    a, b, c = t[pick, 0], t[pick, 1], t[pick, 2]
    x = a + r1[:, None] * (b - a) + r2[:, None] * (c - a)
    diag = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
    eps, reach = 1e-7 * diag, diag
    tt = vtk.reference(0.0)
    hit = [0.0, 0.0, 0.0]
    pc = [0.0, 0.0, 0.0]
    sub = vtk.reference(0)
    cid = vtk.reference(0)
    width = np.full(k, np.inf)
    comp = solid_of(t)
    several = int(comp.max()) > 0 if len(comp) else False
    if several:
        n = n * outward_signs(t, n, comp)[:, None]
    touch = TOUCH_SHARE * diag
    for i in range(k):
        c = int(comp[pick[i]])
        chords: list[tuple[float, int, float]] = []
        for s in (-1.0, 1.0):
            d = s * n[pick[i]]
            if loc.IntersectWithLine(x[i] + eps * d, x[i] + reach * d, 1e-12, tt, hit, pc, sub, cid):
                w = float(np.dot(np.asarray(hit) - x[i], d))
                j = int(cid.get())
                chords.append((s, j, w))
        if several:
            width[i] = several_solids_chords(c, n[pick[i]], chords, comp, n, 10 * eps, touch)
            continue
        for _s, _j, w in chords:
            if w > 10 * eps:
                width[i] = min(width[i], w)
    ok = np.isfinite(width)
    if not ok.any():
        return None
    return float(np.percentile(width[ok], WIDTH_PERCENTILE))


#: PLAN-cfd-9, several solids: a chord out of one solid that meets another solid's face within this share of the body's
#: diagonal is the two touching (a face drawn on the other's face), not a gap the flow goes through
TOUCH_SHARE = 1e-4


def solid_of(tris: np.ndarray) -> np.ndarray:
    """Which separate solid (closed shell, triangles joined corner to corner) each triangle belongs to: 0, 1, ..."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    t = np.asarray(tris, dtype=float).reshape(-1, 3, 3)
    if not len(t):
        return np.zeros(0, dtype=np.int64)
    P = t.reshape(-1, 3)
    span = float(np.ptp(P, axis=0).max()) or 1.0
    _u, inv = np.unique(np.round(P / (1e-9 * span)), axis=0, return_inverse=True)
    V = inv.reshape(-1, 3)
    m = len(_u)
    rows = np.concatenate([V[:, 0], V[:, 1], V[:, 2]])
    cols = np.concatenate([V[:, 1], V[:, 2], V[:, 0]])
    g = coo_matrix((np.ones(len(rows), dtype=np.int8), (rows, cols)), shape=(m, m))
    _n, lab = connected_components(g, directed=False)
    return np.asarray(lab[V[:, 0]], dtype=np.int64)


def outward_signs(tris: np.ndarray, n: np.ndarray, comp: np.ndarray) -> np.ndarray:
    """Per triangle, +1 or -1 so that its normal points out of its own solid (each solid's enclosed volume, by the
    divergence theorem over its triangles, comes out positive)."""
    t = np.asarray(tris, dtype=float).reshape(-1, 3, 3)
    vol = np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])) / 6.0
    per = np.bincount(comp, weights=vol, minlength=int(comp.max()) + 1 if len(comp) else 0)
    # the triangle's own winding against the normal it was given
    wind = np.sign(np.einsum("ij,ij->i", np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), n))
    return np.where(per[comp] < 0, -1.0, 1.0) * np.where(wind < 0, -1.0, 1.0)


def several_solids_chords(c: int, normal: np.ndarray, chords: list[tuple[float, int, float]], comp: np.ndarray,
                          n: np.ndarray, eps: float, touch: float) -> float:
    """PLAN-cfd-9 on a file of several solids: the width at one surface point of solid `c` (its outward `normal`)
    from its chords (side: -1 into its own solid, +1 out of it; the triangle hit; the length), the normals `n`
    pointing out of each triangle's solid. inf when the point is no wall of the fused body or no chord is a width:
    - into its own solid, the first face met is another solid's: the other passes into it there - the point is
      the overlap's, not the body's wall;
    - out of it, the first face met is another solid's, met from inside that solid: the point lies inside the
      other solid (a blade root sunk into the hub);
    - out of it, another solid's face within `touch`: the two touch there (no gap the flow goes through)."""
    best = np.inf
    for side, j, w in chords:
        other = int(comp[j]) != int(c)
        if side < 0:
            if other:
                return np.inf
            if w > eps:
                best = min(best, w)
            continue
        if other:
            # leaving through the other solid's face (its outward normal along the chord): we started inside it
            if float(np.dot(n[j], side * np.asarray(normal, dtype=float))) > 0.0:
                return np.inf
            if w <= touch:
                continue
        if w > eps:
            best = min(best, w)
    return best


__all__ = ["CAD_RECORD", "TOUCH_SHARE", "body_triangles", "narrowest_width", "outward_signs", "read_cad_record",
           "several_solids_chords", "solid_of", "stage_cad", "surface_facts"]
