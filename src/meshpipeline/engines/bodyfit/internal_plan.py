# Responsibility: Turn the staged internal flow (its measured passage field, its openings, its volume) into the CAD-fitted plan: the cell size at every wall point, the layer stack on the wall, the cell estimate.
# Owns: the internal sizing rule (CFDREQ-61), the internal layer plan's ruler (CFDREQ-60) and the internal plan's words.
# Boundaries: pure and deterministic - numbers in, numbers out; no mesh, no file but the size file it is handed. The field is engines/passage.py's (the one the resolution gate reads), the stack rules engines/bodyfit/plan.py's.
# Collaborates with: engines/bodyfit/internal.py (measures and calls make_plan), engines/bodyfit/internal_mesh.py (gives each CAD face its size from the size file).
"""THE CAD-FITTED PLAN FOR INTERNAL FLOW, in rules.

CFDREQ-61  CELLS ACROSS THE LOCAL PASSAGE, PER CAD FACE. At every wall point of the staged fluid boundary the
           cell size is 2 r / CELLS_ACROSS (13, the product's own density), r the local passage radius the product measures there
           (engines/passage.staged_passage_field, held to each declared opening's half-width near it - the
           reading the resolution gate judges the mesh by, floor 12 across). No cell is larger than the widest
           opening over CEILING_DIVISIONS, none smaller than the narrowest opening over FLOOR_DIVISIONS unless the passage at the wall's
           GATE_PERCENTILE needs it for its cells across (a
           crevice finer than that is not chased: the gate sets the side passages the flow can go round aside).
           The mesher sizes every point by the growth law (SizeLaw): the smallest, over the wall points near it, of
           that point's size grown by (SIZE_GROWTH - 1) of the distance to it, never over the ceiling - the wall
           point by point and the fill the same way, so a narrow passage's fine size reaches only as far as its
           growth carries it (face_size, one size per CAD face, is kept for the record only). Over SOFT_BUDGET the cells across are lowered toward CELLS_ACROSS_MIN; only past the cell limit
           is everything coarsened below it, and said. The user's sizes win: a wall or mesh size typed is every
           face's size, a smallest and a largest cell clamp the sizes.
CFDREQ-60  THE LAYERS ON AN INTERNAL WALL. The stack is the CAD-fitted route's (CFDREQ-55, plan.layer_plan) on the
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
#: CFDREQ-61: the resolution gate's floor (engines/passage.PASSAGE_FLOOR_CELLS, LAD-cfd-3) and THE MARGIN the plan
#: keeps above it. The plan aims FLOOR_CELLS + FLOOR_MARGIN across, and the floor the budget hold keeps (and the wall's
#: gate pass re-meshes under, internal_mesh.GATE_FLOOR) is half a cell under that aim. With a margin of 1 the meshes
#: came out ON the floor: the hard internal board (feat/cfd-all 99aa2a1fa, 41 parts) read 12.4-13.0 across at the 5th
#: percentile on 20 of 32 hex core meshes, and 11 under 12 by the product's own rule.
FLOOR_CELLS = 12.0
FLOOR_MARGIN = 1.0
CELLS_ACROSS = FLOOR_CELLS + FLOOR_MARGIN
CELLS_ACROSS_MIN = CELLS_ACROSS - 0.5
CEILING_DIVISIONS = 8.0
FLOOR_DIVISIONS = 40.0
#: the share of the wall (by area, %) under which the resolution gate does not judge (engines/passage: the 5th
#: percentile of the boundary points)
GATE_PERCENTILE = 5.0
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
#: CFDREQ-61: away from the wall each cell is at most this much bigger than the one before it (the stack's own
#: growth, CFDREQ-55): the fill grows from the wall's size to the region's. Before it the fill took the wall's size
#: everywhere (gmsh extending the boundary's sizes): 123852's 145 mm wide chamber was filled at about 1.8 mm like
#: its 12 mm passages, 4.2-5.0 M cells where today's product makes 67 k.
SIZE_GROWTH = 1.2
#: CFDREQ-61's estimate, measured on the law as meshed (the lab's 123852 and 131564, tree 0681eacdd): gmsh makes about
#: TRI_MADE_PER_LAW wall triangles for each one the law asks at the wall points (385.5 k for 351 k, 302 k for 284 k -
#: its curvature points), and at most the tetrahedra the held columns count (2.21 M for 2.17 M, 1.56 M for 3.23 M):
#: the fill is counted at the larger, as the cell LIMIT is a hard line and nothing between the budget and the limit
#: is made coarser by an estimate that runs over. Before it the fill was counted as growing inside each passage,
#: which the law no longer does: the estimate ran 1.6-3.2 times under the tetrahedra made.
TRI_MADE_PER_LAW = 1.1
FILL_MADE_PER_LAW = 1.0
#: the wall points the law takes its smallest over (SizeLaw's k)
SIZE_NEIGHBOURS = 8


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


def wall_neighbours(points, k: int = SIZE_NEIGHBOURS) -> tuple[np.ndarray, np.ndarray]:
    """Each wall point's nearest wall points (itself first) and their distances - what the law takes its smallest over."""
    from scipy.spatial import cKDTree
    P = np.asarray(points, float)
    k = int(min(k, len(P)))
    d, i = cKDTree(P).query(P, k=k)
    return np.asarray(d, float).reshape(len(P), -1), np.asarray(i, np.int64).reshape(len(P), -1)


def law_at_wall(nbr, sizes, hold, h_max: float, growth: float = SIZE_GROWTH) -> np.ndarray:
    """CFDREQ-61's growth law (SizeLaw) at the wall points themselves: a fine passage's size, held across it, reaches
    the wall points near it too."""
    d, i = nbr
    h, q = np.asarray(sizes, float), np.asarray(hold, float)
    s = max(float(growth) - 1.0, 0.0)
    return np.minimum((h[i] + s * np.maximum(d - q[i], 0.0)).min(axis=1), max(float(h_max), 0.0) or np.inf)


def volume_cells(volume_m3: float, areas, sizes, radius, h_max: float, growth: float = SIZE_GROWTH, nbr=None) -> int:
    """CFDREQ-61's tetrahedra under the growth law: from each wall point a column as deep as its passage's half-width
    at the size the law gives there - held across the passage (the law grows a size only past its own passage); the
    columns scaled to the fluid's volume (they overlap where passages curve) and the count to the tetrahedra gmsh makes
    (FILL_MADE_PER_LAW). `nbr` (wall_neighbours): the law at each wall point, else each point's own size."""
    a = np.asarray(areas, float)
    r = np.maximum(np.asarray(radius, float), 0.0)
    if not len(a) or float(volume_m3) <= 0.0:
        return 0
    h = np.asarray(sizes, float) if nbr is None else law_at_wall(nbr, sizes, r, h_max, growth)
    h = np.maximum(np.minimum(h, max(float(h_max), float(np.max(sizes)))), 1e-12)
    w = a * r
    if float(w.sum()) <= 0.0:
        return int(FILL_MADE_PER_LAW * TETS_PER_H3 * float(volume_m3) / float(area_percentile(h, a, 50.0)) ** 3)
    return int(FILL_MADE_PER_LAW * TETS_PER_H3 * float(volume_m3) * float((w / h ** 3).sum() / w.sum()))


def estimate_sized(volume_m3: float, areas, sizes, layers: int, radius=None, h_max: float | None = None,
                   nbr=None) -> int:
    """CFDREQ-61's estimate on the sizes as planned point by point: the prisms on every wall triangle (a narrow
    passage's small triangles counted as they are, not at the median size: 131564 came out at 6.6 M cells) - the
    triangles the law gives at the wall points (`nbr`) as gmsh makes them (TRI_MADE_PER_LAW) - and the tetrahedra of
    the volume, under the growth law when the passage radius is given (volume_cells), else at the area-median size."""
    hw = sizes
    if nbr is not None and radius is not None and h_max is not None:
        hw = law_at_wall(nbr, sizes, radius, h_max)
    tris = TRI_MADE_PER_LAW * wall_triangles(areas, hw)
    if radius is not None and h_max is not None:
        tets = volume_cells(volume_m3, areas, sizes, radius, h_max, nbr=nbr)
    else:
        tets = int(TETS_PER_H3 * float(volume_m3) / max(area_percentile(sizes, areas, 50.0), 1e-12) ** 3)
    return int(tets + (max(0, int(layers)) + 1) * tris)


class SizeLaw:
    """CFDREQ-61 in the mesher: the cell size at any point is the smallest, over the wall points near it, of that
    point's planned size, HELD across its own passage (to the passage's half-width: the size spans the passage, 131564's
    5 mm passages came out 0.37 mm at the wall and 0.9 mm at their middle, 6 across) and grown beyond it at
    SIZE_GROWTH per cell (a size h grows by (growth - 1) x the distance past the hold), never over h_max. On the wall
    it is the wall's own size; across a wide region it grows to the wide region's size; a narrow passage's fine size
    reaches only as far as its growth carries it past the passage."""

    def __init__(self, points, sizes, h_max: float, growth: float = SIZE_GROWTH, k: int = 8, hold=None):
        from scipy.spatial import cKDTree
        self.P = np.asarray(points, float)
        self.h = np.asarray(sizes, float)
        self.hold = np.zeros(len(self.P)) if hold is None else np.asarray(hold, float)
        self.h_max = float(h_max)
        self.s = max(float(growth) - 1.0, 0.0)
        self.k = int(min(k, len(self.P)))
        self.tree = cKDTree(self.P)

    def many(self, X) -> np.ndarray:
        X = np.asarray(X, float).reshape(-1, 3)
        d, i = self.tree.query(X, k=self.k)
        d, i = d.reshape(len(X), -1), i.reshape(len(X), -1)
        return np.minimum((self.h[i] + self.s * np.maximum(d - self.hold[i], 0.0)).min(axis=1), self.h_max)

    def __call__(self, x: float, y: float, z: float) -> float:
        d, i = self.tree.query((x, y, z), k=self.k)
        i, d = np.atleast_1d(i), np.atleast_1d(d)
        return float(min(float(np.min(self.h[i] + self.s * np.maximum(d - self.hold[i], 0.0))), self.h_max))


#: CFDREQ-new4: the finest a typed count may make every size (a count read a thousand times too big must not ask for
#: a billion cells: the cell limit holds the count before it gets here), and the aim's steps
MIN_SCALE = 0.05
AIM_STEPS = 12


def _band() -> float:
    from meshpipeline.engines.mesh_requirements import COUNT_BAND
    return float(COUNT_BAND)


def aim_finer(est_at, target: int, est1: int, *, lo: float = MIN_SCALE) -> tuple[float, int]:
    """CFDREQ-new4: (scale, estimate) - the one factor on every size (at most 1, at least `lo`) whose estimate
    `est_at(scale)` is the `target`, `est1` the estimate at 1: secant steps on log count against log scale, kept
    inside the bracket, until within a fortieth of the band of it. Never coarser than 1."""
    if est1 >= target:
        return 1.0, int(est1)
    a, ea = 1.0, float(max(est1, 1))
    b = max(float(lo), min(1.0, (ea / float(target)) ** (1.0 / 3.0)))
    eb = float(est_at(b))
    while eb < target:
        # the first step was short: further, until the estimate passes the target - or the finest allowed is short
        if b <= float(lo) * (1.0 + 1e-9):
            return b, int(eb)
        a, ea = b, eb
        b = max(float(lo), b * (eb / float(target)) ** (1.0 / 2.0))
        eb = float(est_at(b))
    best = (b, eb)
    for _ in range(AIM_STEPS):
        if abs(best[1] / target - 1.0) <= _band() / 4.0:
            break
        la, lb = math.log(a), math.log(b)
        slope = (math.log(eb) - math.log(ea)) / (lb - la) if lb != la else -3.0
        x = math.exp(la + (math.log(target) - math.log(ea)) / slope) if slope < -1e-6 else math.sqrt(a * b)
        if not (min(a, b) < x < max(a, b)):
            x = math.sqrt(a * b)
        ex = float(est_at(x))
        if ex < target:
            a, ea = x, ex
        else:
            b, eb = x, ex
        if abs(ex / target - 1.0) < abs(best[1] / target - 1.0):
            best = (x, ex)
    return float(best[0]), int(best[1])


def make_sizes(*, points, faces, radius, port_diameters: list[float], volume_m3: float, wall_area_m2: float,
               layers: int, cell_limit: int, soft_budget: int | None = None, wall_m: float | None = None,
               min_m: float | None = None, max_m: float | None = None, cells_across: float = CELLS_ACROSS,
               target: int | None = None) -> dict:
    """CFDREQ-61 on the measured field: {sizes (per point), cells_across, ceiling_m, floor_m, h_typ_m, h_narrow_m,
    estimated_cells, notes}. `cells_across`: the plan's aim (CFDREQ-18 may lower it so a wall-function first layer fits
    under the wall cells).

    CFDREQ-new4: `target` - the user's "about N" cells (cfd_requirements.Ask.count_aim) - is aimed at both ways: a plan
    of fewer cells is made finer, every size by one factor, until its estimate is N (aim_finer); one of more is held to
    N by the budget hold below (`soft_budget` is their count). The plan's `count_why` says why it stops short when it
    must (the passages' 12 cells across, a size the user typed).

    THE BUDGET IS HELD (as the external plan holds it): over the budget (`soft_budget`, the product's 4 M or the
    user's count; never past `cell_limit`) the smallest wall cells are made coarser first - the floor raised, at most
    to the size of the smallest SMALL_SHARE of the wall and never past CELLS_ACROSS_MIN across the passage the
    resolution gate judges (only the crevices and side passages it sets aside);
    then the cells across every passage come down toward CELLS_ACROSS_MIN; then every size is made coarser together,
    at most MAX_COARSEN times. Each step that ran is said in plain words."""
    pts = np.asarray(points, float)
    r = np.asarray(radius, float)
    areas = point_areas(pts, faces)
    d_max = max(port_diameters) if port_diameters else 2.0 * float(np.max(r))
    d_min = min(port_diameters) if port_diameters else 2.0 * float(np.min(r))
    ceiling = d_max / CEILING_DIVISIONS
    floor = d_min / FLOOR_DIVISIONS
    # the floor never keeps the passage the resolution gate judges (the 5th percentile of the wall, by area) from its
    # cells across: 123852's 12 mm passages behind 55 mm openings were held to 9 across by the openings' /40 floor
    r_gate = area_percentile(r, areas, GATE_PERCENTILE)
    floor = min(floor, 2.0 * r_gate / float(cells_across))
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

    nbr = wall_neighbours(pts)

    def est_of(hh: np.ndarray, sc: float = 1.0) -> int:
        return estimate_sized(volume_m3, areas, hh, layers, radius=r, h_max=ceiling * sc, nbr=nbr)

    h = sizes(across)
    est = est_of(h)
    soft = min(int(cell_limit), SOFT_BUDGET if soft_budget is None else int(soft_budget))
    if est > soft and wall_m is None:
        # 1. the smallest wall cells coarser (min_m the user typed is theirs: never raised) - the crevices under the
        # passage the resolution gate judges only: that passage keeps CELLS_ACROSS_MIN until the cell LIMIT (raised to
        # the smallest 10% of the wall's size, 123852's plan took its 3.8 mm passages from 13 to 8.5 edges across
        # though it sat under the limit)
        small = min(area_percentile(h, areas, SMALL_SHARE), 2.0 * r_gate / CELLS_ACROSS_MIN)
        while min_m is None and est > soft and floor < small * 0.999:
            floor = min(small, floor * 1.25)
            h = sizes(across, lo=floor)
            est = est_of(h)
        # 2. fewer cells across every passage, toward the floor of the resolution check
        for _ in range(12):
            if est <= soft or across <= CELLS_ACROSS_MIN:
                break
            across = max(CELLS_ACROSS_MIN, across * (est / soft) ** (-1.0 / 3.0) / 1.01)
            h = sizes(across, lo=floor)
            est = est_of(h)
        # 3. past the cell LIMIT only: the narrowest passages give first - the floor back up toward the openings' own
        # (narrowest opening / FLOOR_DIVISIONS), so the wide passages keep their cells across (123852: every cell
        # 1.7 times coarser otherwise)
        hard = int(cell_limit)
        floor_open = min(d_min / FLOOR_DIVISIONS, ceiling)
        while min_m is None and est > hard and floor < floor_open * 0.999:
            floor = min(floor_open, floor * 1.15)
            h = sizes(across, lo=floor)
            est = est_of(h)
        # 4. every size coarser together - under the resolution gate's 12 across, so only past the cell LIMIT: between
        # the budget and the limit the 12 across are kept and the count is said
        for _ in range(16):
            if est <= hard or scale >= MAX_COARSEN:
                break
            scale = min(MAX_COARSEN, scale * max(1.05, (est / hard) ** 0.5))
            h = sizes(across, scale, lo=floor)
            est = est_of(h, scale)
        bits = []
        if floor > floor0 * 1.0001:
            bits.append(f"the smallest wall cells were made coarser ({floor0 * 1e3:.3g} to {floor * 1e3:.3g} mm)")
        if across < aim:
            bits.append(f"about {across:.1f} cells across each passage instead of {aim:g}")
        if scale > 1.0001:
            bits.append(f"every cell {scale:.2g} times coarser, so the narrowest passages have about "
                        f"{across / scale:.1f} cells across, under the 12 we aim for")
        if bits:
            notes.append(f"to keep the mesh near {soft if est <= soft else hard:,} cells, " + "; ".join(bits))
        if soft < est <= hard:
            notes.append(f"it is about {est:,} cells, over the {soft:,} we aim for: fewer would leave under 12 "
                         "cells across the narrowest passages")
        elif est > hard:
            notes.append(f"it is still about {est:,} cells: the passages are too narrow for the budget at any "
                         "coarser size we allow")
    count_why = ""
    if target and wall_m is None and est < int(target) and scale == 1.0:
        # CFDREQ-new4: the user's count over the rules' plan - every size finer by one factor, to their count
        lo_scale = MIN_SCALE if min_m is None else min(1.0, float(min_m) / max(float(np.min(h)), 1e-12))
        scale, est = aim_finer(lambda sc: est_of(sizes(across, sc, lo=floor), sc), int(target), est, lo=lo_scale)
        h = sizes(across, scale, lo=floor)
        if scale < 0.9999:
            notes.append(f"every cell {1.0 / scale:.2g} times finer than our rules, for the {int(target):,} cells you "
                         f"asked for (about {across / scale:.3g} cells across each passage)")
        if est < (1.0 - _band()) * int(target):
            count_why = (f"your smallest cell ({min_m * 1e3:.3g} mm) stops the cells at about {est:,}"
                         if min_m is not None else f"the finest cells we allow stop the mesh at about {est:,}")
    elif target and wall_m is not None and abs(est / max(int(target), 1) - 1.0) > _band():
        count_why = f"your wall cell size ({wall_m * 1e3:.3g} mm) makes about {est:,} cells, so it was kept"
    elif target and est > (1.0 + _band()) * int(target):
        count_why = (f"fewer cells would leave under 12 across the narrowest passages (about {est:,} keep "
                     f"{across / scale:.3g})")
    h_typ = area_percentile(h, areas, 50.0)
    return {"sizes": h, "cells_across": round(across / scale, 2), "ceiling_m": ceiling * scale, "floor_m": floor * scale,
            "h_typ_m": h_typ, "h_narrow_m": area_percentile(h, areas, 5.0), "h_min_m": float(np.min(h)),
            "h_max_m": float(np.max(h)), "estimated_cells": int(est), "budget": int(soft),
            "wall_triangles": int(TRI_MADE_PER_LAW * wall_triangles(areas, law_at_wall(nbr, h, r, ceiling * scale))),
            "notes": notes, "volume_cells": volume_cells(volume_m3, areas, h, r, ceiling * scale, nbr=nbr),
            "size_growth": SIZE_GROWTH, **({"count_why": count_why} if count_why else {})}


def write_sizes(path, points, sizes, radius=None, *, cap: bool = True) -> int:
    """The size file: a bounded, evenly thinned sample of the wall points, their sizes and (when given) their local
    passage radius - how far each size holds before it grows (metres)."""
    pts, h = np.asarray(points, float), np.asarray(sizes, float)
    rr = np.zeros(len(pts)) if radius is None else np.asarray(radius, float)
    if cap and len(pts) > SIZE_POINTS_MAX:
        # (the gate pass's own points, cap=False, are written whole: thinned evenly they would be dropped where needed)
        keep = np.linspace(0, len(pts) - 1, SIZE_POINTS_MAX).astype(np.int64)
        pts, h, rr = pts[keep], h[keep], rr[keep]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"{len(pts)}\n")
        for p, s, q in zip(pts, h, rr, strict=True):
            fh.write(f"{p[0]:.10g} {p[1]:.10g} {p[2]:.10g} {s:.10g} {q:.10g}\n")
    return int(len(pts))


def read_sizes(path) -> tuple[np.ndarray, np.ndarray]:
    rows = open(path, encoding="utf-8").read().split("\n")
    n = int(rows[0])
    a = np.array([[float(v) for v in rows[1 + i].split()[:4]] for i in range(n)]) if n else np.zeros((0, 4))
    return a[:, :3], a[:, 3]


def read_hold(path) -> np.ndarray:
    """The size file's passage radius per point - how far each size holds (zeros for a file without it)."""
    rows = open(path, encoding="utf-8").read().split("\n")
    n = int(rows[0])
    return np.array([float(r.split()[4]) if len(r.split()) > 4 else 0.0 for r in rows[1:1 + n]])


def hydraulic_diameter(area_m2: float) -> float:
    return 2.0 * math.sqrt(max(float(area_m2), 0.0) / math.pi)


def plan_words(plan: dict) -> str:
    s = (f"Hex core plan (inside): about {plan['cells_across']:g} cells across every passage, wall cells "
         f"{plan['h_narrow_m'] * 1e3:.3g}-{plan['h_max_m'] * 1e3:.3g} mm; {plan.get('layer_words')}; about "
         f"{int(plan['estimated_cells']):,} cells")
    if plan.get("size_notes"):
        s += "; " + "; ".join(plan["size_notes"])
    return s


__all__ = ["CELLS_ACROSS", "RULE_LAYERS", "RULE_SIZE", "SIZE_FILE", "SIZE_GROWTH", "SizeLaw", "area_percentile",
           "estimate_cells", "law_at_wall", "volume_cells", "wall_neighbours",
           "face_size", "hydraulic_diameter", "make_sizes", "plan_words", "read_hold", "read_sizes", "write_sizes"]
