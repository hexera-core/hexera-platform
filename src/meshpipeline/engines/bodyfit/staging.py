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
    told apart. None when no chord meets a wall."""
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
    for i in range(k):
        for s in (-1.0, 1.0):
            d = s * n[pick[i]]
            if loc.IntersectWithLine(x[i] + eps * d, x[i] + reach * d, 1e-12, tt, hit, pc, sub, cid):
                w = float(np.dot(np.asarray(hit) - x[i], d))
                if w > 10 * eps:
                    width[i] = min(width[i], w)
    ok = np.isfinite(width)
    if not ok.any():
        return None
    return float(np.percentile(width[ok], WIDTH_PERCENTILE))


__all__ = ["CAD_RECORD", "body_triangles", "narrowest_width", "read_cad_record", "stage_cad", "surface_facts"]
