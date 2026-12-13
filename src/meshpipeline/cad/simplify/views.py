# Responsibility: Draw the pictures the simplification reviewer is shown - each candidate's faces in orange on the part drawn see-through, from along the feature and from an oblique, tiled into contact sheets.
# Boundaries: pictures only. The tessellation and the off-screen draw happen in cad/repair/bounded_child's fresh interpreter (the investigator's rule: BRepMesh holds the GIL, vtk leaks a GL context, a kernel crash must kill the child, not the worker); it never raises and never runs past its budget - a failure is no pictures.
# Collaborates with: agents/simplify_review/reviewer.py (shows them), cad/repair/localize._bounded and bounded_child.KERNELS (where they are drawn), cad/repair/investigator_tools._render_kernel (the same drawing, one colour).
"""CONTACT SHEETS OF THE CANDIDATES.

Measured on 66 candidates of 9 parts (docs/simplification/RECOGNISER-REVIEW.md): a hole seen from the side of the
part shows nothing of its own faces, so each candidate is drawn twice - along its thinnest extent (into a hole, across
a round) and from an oblique - with the rest of the part see-through so a face behind another still shows. Eight
candidates a sheet, labelled by id, kind and radius: one picture a model can read eight features from.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence

logger = logging.getLogger(__name__)

#: candidates on one sheet, and one tile's size (two views side by side)
PER_SHEET = 8
TILE_W, TILE_H = 640, 230


def _rows(candidates: Sequence[Mapping]) -> list[dict]:
    return [{"id": str(c.get("id")), "kind": str(c.get("kind") or ""), "radius": float(c.get("radius") or 0.0),
             "concave": bool(c.get("concave")), "faces": [int(i) for i in c.get("faces") or []],
             "centroid": [float(v) for v in c.get("centroid") or (0.0, 0.0, 0.0)],
             "bbox": [float(v) for v in c.get("bbox") or (0.0,) * 6]}
            for c in candidates if isinstance(c, Mapping) and c.get("id") and c.get("faces")]


def review_sheets_from_file(path, candidates: Sequence[Mapping], *, budget_s: float) -> list[tuple[list[str], bytes]]:
    """review_sheets of the STEP at `path`, READ IN THE CHILD: the worker never reads the part for its pictures (a
    large assembly is seconds to read). The candidates' faces number the faces as cad/repair/brep._read_shape of that
    same file gives them - as inspection read it."""
    rows = _rows(candidates)
    if not rows:
        return []
    from meshpipeline.cad.repair import localize
    try:
        drawn = localize._bounded(_sheets_from_file_kernel, str(path), rows, budget_s=float(budget_s))
    except Exception as exc:  # noqa: BLE001 - pictures are optional; a failure is none
        logger.info("simplify views: none drawn (%s)", type(exc).__name__)
        return []
    return _sheets_of(drawn)


def _sheets_from_file_kernel(path: str, rows: list[dict]) -> list[list]:
    """_sheets_kernel of the STEP at `path`. RUNS IN THE BOUNDED CHILD ONLY (bounded_child.KERNELS)."""
    from pathlib import Path

    from meshpipeline.cad.repair.brep import _read_shape
    return _sheets_kernel(_read_shape(Path(path)), rows)


def _sheets_of(drawn) -> list[tuple[list[str], bytes]]:
    out: list[tuple[list[str], bytes]] = []
    for item in drawn or []:
        if isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[1], bytes) and item[1]:
            out.append(([str(i) for i in item[0]], item[1]))
    return out


def review_sheets(shape, candidates: Sequence[Mapping], *, budget_s: float) -> list[tuple[list[str], bytes]]:
    """[(the candidate ids on it, PNG bytes)] per sheet, in the candidates' order. [] on any failure or past
    `budget_s` (the drawing is optional evidence: no pictures, no review)."""
    rows = _rows(candidates)
    if not rows:
        return []
    from meshpipeline.cad.repair import localize
    try:
        drawn = localize._bounded(_sheets_kernel, shape, rows, budget_s=float(budget_s))
    except Exception as exc:  # noqa: BLE001 - pictures are optional; a failure is none
        logger.info("simplify views: none drawn (%s)", type(exc).__name__)
        return []
    return _sheets_of(drawn)


def _sheets_kernel(shape, rows: list[dict]) -> list[list]:
    """[[ids, PNG bytes]] per sheet. RUNS IN THE BOUNDED CHILD ONLY (bounded_child.KERNELS)."""
    import io

    import numpy as np
    import pyvista as pv
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from PIL import Image, ImageDraw

    from meshpipeline.cad.occ_box import diagonal, incremental_mesh, loose_box
    from meshpipeline.cad.repair.localize import _indexed

    d = float(diagonal(loose_box(shape)))
    incremental_mesh(shape, max(d * 0.004, 1e-9), 0.3, relative=False, parallel=False)
    found = _indexed(shape, TopAbs_FACE)
    blocks, tris, owner, base = [], [], [], 0
    for i in range(1, found.Extent() + 1):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(TopoDS.Face_s(found.FindKey(i)), loc)
        if tri is None or tri.NbTriangles() == 0:
            continue
        trsf = loc.Transformation()
        nodes = [tri.Node(k).Transformed(trsf) for k in range(1, tri.NbNodes() + 1)]
        blocks.append(np.array([(p.X(), p.Y(), p.Z()) for p in nodes], float))
        t = np.array([tri.Triangle(k).Get() for k in range(1, tri.NbTriangles() + 1)], np.int64) - 1 + base
        tris.append(t)
        owner.extend([i] * len(t))
        base += len(nodes)
    if not tris:
        return []
    xyz, fc, owner_a = np.vstack(blocks), np.vstack(tris), np.array(owner)
    surf = pv.PolyData(xyz, np.hstack([np.full((len(fc), 1), 3, np.int64), fc]).ravel())
    centre = xyz.mean(axis=0)
    iso = np.array([1.0, -1.0, 0.8]) / math.sqrt(2.64)

    def tile(row) -> Image.Image:
        hot = np.isin(owner_a, row["faces"])
        lo, hi = np.asarray(row["bbox"][:3]), np.asarray(row["bbox"][3:])
        extent = max(float(np.linalg.norm(hi - lo)), d * 0.04)
        out_dir = np.asarray(row["centroid"]) - centre
        out_dir = out_dir / (np.linalg.norm(out_dir) or 1.0)
        k = int(np.argmin(hi - lo))
        along = np.eye(3)[k] * (1.0 if out_dir[k] >= 0 else -1.0)
        p = pv.Plotter(off_screen=True, window_size=[TILE_W, TILE_H], shape=(1, 2))
        try:
            p.background_color = "white"  # type: ignore[assignment]
            for j, direction in enumerate((along + 0.15 * iso, out_dir + 0.6 * iso)):
                p.subplot(0, j)
                p.add_mesh(surf.extract_cells(np.where(~hot)[0].tolist()), color="#90a4ae", opacity=0.35)
                if hot.any():
                    p.add_mesh(surf.extract_cells(np.where(hot)[0].tolist()), color="#ff6d00", show_edges=True,
                               edge_color="#bf360c")
                direction = direction / (np.linalg.norm(direction) or 1.0)
                p.camera.position = tuple(np.asarray(row["centroid"]) + direction * extent * 3.0)
                p.camera.focal_point = tuple(row["centroid"])
                p.camera.up = (0, 0, 1) if abs(direction[2]) < 0.9 else (0, 1, 0)
                p.reset_camera_clipping_range()
            shot = Image.fromarray(np.asarray(p.screenshot(None, return_img=True)))
        finally:
            p.close()
        canvas = Image.new("RGB", (TILE_W, TILE_H + 16), "white")
        canvas.paste(shot, (0, 16))
        ImageDraw.Draw(canvas).text(
            (4, 2), f"{row['id']}  {row['kind']}  r={row['radius']:.3g}  {'inside' if row['concave'] else 'outside'}",
            fill="black")
        return canvas

    sheets: list[list] = []
    for start in range(0, len(rows), PER_SHEET):
        batch = rows[start:start + PER_SHEET]
        tiles = [tile(r) for r in batch]
        cols, w, h = 2, TILE_W, TILE_H + 16
        sheet = Image.new("RGB", (w * cols, h * ((len(tiles) + cols - 1) // cols)), "white")
        for n, one in enumerate(tiles):
            sheet.paste(one, ((n % cols) * w, (n // cols) * h))
        buffer = io.BytesIO()
        sheet.save(buffer, format="PNG")
        sheets.append([[r["id"] for r in batch], buffer.getvalue()])
    return sheets
