# Responsibility: Turn the staged internal flow (its measured passage field, its openings, its volume) into the CAD-fitted plan: the cell size at every wall point, the layer stack on the wall, the cell estimate.
# Owns: the internal sizing rule (CFDREQ-61), the internal layer plan's ruler (CFDREQ-60) and the internal plan's words.
# Boundaries: pure and deterministic - numbers in, numbers out; no mesh, no file but the size file it is handed. The field is engines/passage.py's (the one the resolution gate reads), the stack rules engines/bodyfit/plan.py's.
# Collaborates with: engines/bodyfit/internal.py (measures and calls make_plan), engines/bodyfit/internal_mesh.py (gives each CAD face its size from the size file).
"""THE CAD-FITTED PLAN FOR INTERNAL FLOW, in rules.

CFDREQ-61  CELLS ACROSS THE LOCAL PASSAGE, PER CAD FACE. At every wall point of the staged fluid boundary the
           cell size is 2 r / CELLS_ACROSS (13, the product's own density), r the local passage radius the product measures there
           (engines/passage.staged_passage_field, held to each declared opening's half-width near it - the
           reading the resolution gate judges the mesh by, floor 12 across). No cell is larger than the widest
           opening over CEILING_DIVISIONS, none smaller than the narrowest opening over FLOOR_DIVISIONS (a
           crevice finer than that is not chased: the gate sets the side passages the flow can go round aside).
           Each CAD face of the fluid solid takes one size: FACE_PERCENTILE of the sizes nearest it by area, never
           under FACE_MEDIAN_SHARE of their median (one crevice must not size a whole face: 11.8 M cells in the
           lab). Over SOFT_BUDGET the cells across are lowered toward CELLS_ACROSS_MIN; only past the cell limit
           is everything coarsened below it, and said. The user's sizes win: a wall or mesh size typed is every
           face's size, a smallest and a largest cell clamp the sizes.
CFDREQ-60  THE LAYERS ON AN INTERNAL WALL. The stack is the CAD-fitted route's (CFDREQ-50, plan.layer_plan) on the
           area-median wall size, its ruler the inlet's hydraulic diameter (the flow's own length in a passage,
           as cfd_requirements reads it). The layers grow on the wall only - the caps at the openings are rebuilt
           on the layer top's rim - and a sealed hole is wall and carries them.
"""
from __future__ import annotations

import math

import numpy as np

RULE_SIZE = "CFDREQ-61"
RULE_LAYERS = "CFDREQ-60"
SIZE_FILE = "bodyfit_size.txt"
#: CFDREQ-61: the product's own density (engines/passage.PASSAGE_CELLS_ACROSS, what gmsh and VMTK size to) - 16 overshot
#: it; and the floor the budget hold keeps, just over the resolution gate's 12 (PASSAGE_FLOOR_CELLS)
CELLS_ACROSS = 13.0
CELLS_ACROSS_MIN = 12.5
CEILING_DIVISIONS = 8.0
FLOOR_DIVISIONS = 40.0
FACE_PERCENTILE = 10.0
FACE_MEDIAN_SHARE = 0.35
SOFT_BUDGET = 4_000_000
#: the budget hold: the smallest share of the wall (%) whose cells are made coarser first, and the most every size
#: is made coarser after the cells across reach their floor (the external plan's MAX_COARSEN)
SMALL_SHARE = 10.0
MAX_COARSEN = 4.0
#: CFDREQ-18 on this route: the thickest wall-function first layer as a share of the wall triangle - the first
#: tetrahedron over a layer is about 0.44 of the triangle high (the CFD board's last-layer-to-core reading on the lab's
#: bend and tee: a 1.48 mm layer under 2.56 mm triangles read 1.31, past the 1.2 band)
TET_FIRST_CAP_REL = 0.45
#: the size file holds at most this many wall points
SIZE_POINTS_MAX = 40_000
#: the cell estimate (engines/bodyfit/plan's calibration): a gmsh tetrahedral fill makes about TETS_PER_H3 cells per
#: h^3 of volume, a wall triangle covers TRI_AREA_PER_H2 h^2 and carries one prism per layer
TETS_PER_H3 = 0.4 / 0.118
TRI_AREA_PER_H2 = 0.433


def area_percentile(values, weights, q: float) -> float:
    v, w = np.asarray(values, float), np.asarray(weights, float)
    if not len(v):
        return 0.0
    o = np.argsort(v)
    c = np.cumsum(w[o])
    if c[-1] <= 0:
        return float(np.percentile(v, q))
    return float(v[o][min(len(o) - 1, int(np.searchsorted(c, q / 100.0 * c[-1])))])


def point_areas(pts, faces) -> np.ndarray:
    pts, faces = np.asarray(pts, float), np.asarray(faces, np.int64)
    a = 0.5 * np.linalg.norm(np.cross(pts[faces[:, 1]] - pts[faces[:, 0]], pts[faces[:, 2]] - pts[faces[:, 0]]), axis=1)
    out = np.zeros(len(pts))
    for k in range(3):
        np.add.at(out, faces[:, k], a / 3.0)
    return out


def estimate_cells(volume_m3: float, wall_area_m2: float, h_typ: float, layers: int) -> int:
    h = max(float(h_typ), 1e-12)
    return int(TETS_PER_H3 * float(volume_m3) / h ** 3 + max(0, int(layers)) * float(wall_area_m2) / (TRI_AREA_PER_H2 * h * h))


def face_size(sizes) -> float:
    """CFDREQ-61: one CAD face's size from the point sizes nearest it."""
    s = np.asarray(sizes, float)
    if not len(s):
        return 0.0
    return float(max(np.percentile(s, FACE_PERCENTILE), FACE_MEDIAN_SHARE * np.median(s)))


def wall_triangles(areas, sizes) -> float:
    """The wall triangles a size per wall point gives: each point's share of the wall over the triangle of its size."""
    h = np.maximum(np.asarray(sizes, float), 1e-12)
    return float(np.sum(np.asarray(areas, float) / (TRI_AREA_PER_H2 * h * h)))


def estimate_sized(volume_m3: float, areas, sizes, layers: int) -> int:
    """CFDREQ-61's estimate on the sizes as planned point by point: the prisms on every wall triangle (a narrow
    passage's small triangles counted as they are, not at the median size: 131564 came out at 6.6 M cells), and the
    tetrahedra of the volume at the area-median size."""
    tris = wall_triangles(areas, sizes)
    h_typ = area_percentile(sizes, areas, 50.0)
    return int(TETS_PER_H3 * float(volume_m3) / max(h_typ, 1e-12) ** 3 + (max(0, int(layers)) + 1) * tris)


def make_sizes(*, points, faces, radius, port_diameters: list[float], volume_m3: float, wall_area_m2: float,
               layers: int, cell_limit: int, soft_budget: int | None = None, wall_m: float | None = None,
               min_m: float | None = None, max_m: float | None = None, cells_across: float = CELLS_ACROSS) -> dict:
    """CFDREQ-61 on the measured field: {sizes (per point), cells_across, ceiling_m, floor_m, h_typ_m, h_narrow_m,
    estimated_cells, notes}. `cells_across`: the plan's aim (CFDREQ-18 may lower it so a wall-function first layer fits
    under the wall cells).

    THE BUDGET IS HELD (as the external plan holds it): over the budget (`soft_budget`, the product's 4 M or the
    user's count; never past `cell_limit`) the smallest wall cells are made coarser first - the floor raised, at most
    to the size of the smallest SMALL_SHARE of the wall (crevices and side passages the resolution check sets aside);
    then the cells across every passage come down toward CELLS_ACROSS_MIN; then every size is made coarser together,
    at most MAX_COARSEN times. Each step that ran is said in plain words."""
    pts = np.asarray(points, float)
    r = np.asarray(radius, float)
    areas = point_areas(pts, faces)
    d_max = max(port_diameters) if port_diameters else 2.0 * float(np.max(r))
    d_min = min(port_diameters) if port_diameters else 2.0 * float(np.min(r))
    ceiling = d_max / CEILING_DIVISIONS
    floor = d_min / FLOOR_DIVISIONS
    if max_m is not None:
        ceiling = min(ceiling, float(max_m))
    if min_m is not None:
        floor = float(min_m)
    floor = min(floor, ceiling)
    floor0 = floor
    notes: list[str] = []
    aim = float(cells_across)
    across, scale = aim, 1.0

    def sizes(n_across: float, sc: float = 1.0, lo: float = floor) -> np.ndarray:
        if wall_m is not None:
            return np.full(len(r), float(wall_m))
        return np.clip(2.0 * r / n_across, lo, ceiling) * sc

    h = sizes(across)
    est = estimate_sized(volume_m3, areas, h, layers)
    soft = min(int(cell_limit), SOFT_BUDGET if soft_budget is None else int(soft_budget))
    if est > soft and wall_m is None:
        # 1. the smallest wall cells coarser (min_m the user typed is theirs: never raised)
        small = area_percentile(h, areas, SMALL_SHARE)
        while min_m is None and est > soft and floor < small * 0.999:
            floor = min(small, floor * 1.25)
            h = sizes(across, lo=floor)
            est = estimate_sized(volume_m3, areas, h, layers)
        # 2. fewer cells across every passage, toward the floor of the resolution check
        for _ in range(12):
            if est <= soft or across <= CELLS_ACROSS_MIN:
                break
            across = max(CELLS_ACROSS_MIN, across * (est / soft) ** (-1.0 / 3.0) / 1.01)
            h = sizes(across, lo=floor)
            est = estimate_sized(volume_m3, areas, h, layers)
        # 3. every size coarser together - under the resolution gate's 12 across, so only past the cell LIMIT: between
        # the budget and the limit the 12 across are kept and the count is said
        hard = int(cell_limit)
        for _ in range(16):
            if est <= hard or scale >= MAX_COARSEN:
                break
            scale = min(MAX_COARSEN, scale * max(1.05, (est / soft) ** 0.5))
            h = sizes(across, scale, lo=floor)
            est = estimate_sized(volume_m3, areas, h, layers)
        bits = []
        if floor > floor0 * 1.0001:
            bits.append(f"the smallest wall cells were made coarser ({floor0 * 1e3:.3g} to {floor * 1e3:.3g} mm)")
        if across < aim:
            bits.append(f"about {across:.1f} cells across each passage instead of {aim:g}")
        if scale > 1.0001:
            bits.append(f"every cell {scale:.2g} times coarser, so the narrowest passages have about "
                        f"{across / scale:.1f} cells across, under the 12 we aim for")
        if bits:
            notes.append(f"to keep the mesh near {soft:,} cells, " + "; ".join(bits))
        if soft < est <= hard:
            notes.append(f"it is about {est:,} cells, over the {soft:,} we aim for: fewer would leave under 12 "
                         "cells across the narrowest passages")
        elif est > hard:
            notes.append(f"it is still about {est:,} cells: the passages are too narrow for the budget at any "
                         "coarser size we allow")
    h_typ = area_percentile(h, areas, 50.0)
    return {"sizes": h, "cells_across": round(across / scale, 2), "ceiling_m": ceiling * scale, "floor_m": floor * scale,
            "h_typ_m": h_typ, "h_narrow_m": area_percentile(h, areas, 5.0), "h_min_m": float(np.min(h)),
            "h_max_m": float(np.max(h)), "estimated_cells": int(est), "budget": int(soft),
            "wall_triangles": int(wall_triangles(areas, h)), "notes": notes}


def write_sizes(path, points, sizes) -> int:
    """The size file: a bounded, evenly thinned sample of the wall points and their sizes (metres)."""
    pts, h = np.asarray(points, float), np.asarray(sizes, float)
    if len(pts) > SIZE_POINTS_MAX:
        keep = np.linspace(0, len(pts) - 1, SIZE_POINTS_MAX).astype(np.int64)
        pts, h = pts[keep], h[keep]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"{len(pts)}\n")
        for p, s in zip(pts, h, strict=True):
            fh.write(f"{p[0]:.10g} {p[1]:.10g} {p[2]:.10g} {s:.10g}\n")
    return int(len(pts))


def read_sizes(path) -> tuple[np.ndarray, np.ndarray]:
    rows = open(path, encoding="utf-8").read().split("\n")
    n = int(rows[0])
    a = np.array([[float(v) for v in rows[1 + i].split()] for i in range(n)]) if n else np.zeros((0, 4))
    return a[:, :3], a[:, 3]


def hydraulic_diameter(area_m2: float) -> float:
    return 2.0 * math.sqrt(max(float(area_m2), 0.0) / math.pi)


def plan_words(plan: dict) -> str:
    s = (f"CAD-fitted plan (inside): about {plan['cells_across']:g} cells across every passage, wall cells "
         f"{plan['h_narrow_m'] * 1e3:.3g}-{plan['h_max_m'] * 1e3:.3g} mm; {plan.get('layer_words')}; about "
         f"{int(plan['estimated_cells']):,} cells")
    if plan.get("size_notes"):
        s += "; " + "; ".join(plan["size_notes"])
    return s


__all__ = ["CELLS_ACROSS", "RULE_LAYERS", "RULE_SIZE", "SIZE_FILE", "area_percentile", "estimate_cells",
           "face_size", "hydraulic_diameter", "make_sizes", "plan_words", "read_sizes", "write_sizes"]
