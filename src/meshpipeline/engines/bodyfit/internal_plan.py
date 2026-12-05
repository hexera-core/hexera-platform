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
INT-tmp44  A CLEARANCE IS NOT THE PASSAGE. Gaps narrower than a twentieth of the main passage (the passage half the
           fluid lies in) set no floor: refined to CLEARANCE_CELLS across while the plan affords it, else kept at the
           wall cell - or closed over on the inside wrap's wall - and said with their numbers.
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
#: INT-tmp26, THE CELLS AN INTERNAL PLAN IS BUILT TO (the owner, 30 Nov: no fixed 8 M; the part decides, up to 20 M
#: without asking). The internal hex core plan is held to the same aim as the external one (plan.cell_aim: settings
#: CELL_BUILD_WITHOUT_ASKING, held to the largest machine), or the user's count; SOFT_BUDGET no longer squeezes it -
#: the budget and the limit are the same line, so a plan under it keeps the cells across it was asked for. Past it the
#: plan is held and the run says what the part needs and what to type (engines/cell_need, RUN-18).
#: The estimate counted (layers + 1) prisms-and-a-tetrahedron per wall triangle on top of the volume's tetrahedra (the
#: one over the triangle counted twice): on the board it ran 1.25-1.41 x the cells route iP made on the big parts
#: (078 7.42 M planned, 5.71 M made; 066 5.51 / 4.28; 001 7.57 / 6.03; 034 6.80 / 4.82); `layers` per triangle
#: brings those to 1.16-1.32 and the small ones (048, 064, 067, 074) to 0.87-1.09. What is left on the big parts is
#: the wall triangles the law asks (522 k planned, 407 k made on 078), not changed here.
RULE_CEILING = "INT-tmp26"
#: INT-tmp11, THE PLAN FITS THE TIME GIVEN: the cells the first sound mesh (wall, fill probe, layer route) is built at
#: per second, measured at 16 CPUs on the board (078 5.71 M in 949 s, 066 4.28 M in 1,036 s: 4,100-6,000) - the slower
#: one taken. The plan is held to what that rate builds in the routes' first share of the time left (runner.ROUTES_SHARE),
#: coarser and said, so the ladder never starts a plan it cannot finish.
RULE_PLAN_TIME = "INT-tmp11"
FIRST_MESH_CELLS_PER_S = 4000.0
RATE_CPUS = 16


def cells_for_time(seconds_left: float | None, cpus: int | None = None) -> int | None:
    """INT-tmp11: the most cells a plan may have so its first sound mesh is built inside the routes' first share of
    `seconds_left` (None when there is no clock) - INT-tmp43: with FIRST_ROUTE_MARGIN to spare, and `seconds_left` is
    the plan's clock (INT-tmp42, ladder_clock.job_clock_s), not the time left after the staging."""
    if not seconds_left or seconds_left <= 0:
        return None
    from meshpipeline.engines.bodyfit.ladder_clock import FIRST_ROUTE_MARGIN
    from meshpipeline.engines.bodyfit.runner import ROUTES_SHARE
    return int(ROUTES_SHARE * float(seconds_left) * first_mesh_rate(cpus) / FIRST_ROUTE_MARGIN)


def first_mesh_rate(cpus: int | None = None) -> float:
    """INT-tmp11: the cells a second the first sound mesh is built at on `cpus` CPUs - the rate scales with the CPUs as
    the square root (the wall, the layers and the checks are partly one thread)."""
    c = max(1, int(cpus or RATE_CPUS))
    return FIRST_MESH_CELLS_PER_S * math.sqrt(c / float(RATE_CPUS))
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
#: CFDREQ-915 (placeholder id), THE STACK IS PLANNED TO FIT UNDER THE BUILDER'S FLAT-TOP RULE. Route iP lowers every
#: column whose top layer is over FLAT_TOP (0.45) of its wall face's width (the square root of its area: 0.66 of the
#: triangle's edge), so the top layer can be at most about 0.30 of the wall cell; the plan let the first layer be 0.45 of
#: it (TET_FIRST_CAP_REL) and the stack end at 0.4 (CFDREQ-13's STACK_TOP_REL). Every column was lowered and the first
#: cell came out at 0.61-0.71 of the plan on all four wall-function parts of the lab (4 Dec: rect bend, reducer, bend
#: reducer, exhaust; the exhaust's y+ 35 planned was about 23 built, in the buffer layer). The first layer's cap and the
#: stack's top are now this share of the wall cell (with the local plan's 0.9 margin), so the y+ said is the y+ built.
RULE_TOP_FIT = "CFDREQ-915"
TOP_FIT_REL = 0.9 * 0.45 * math.sqrt(TRI_AREA_PER_H2)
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


#: PLAN-cfd-907 (placeholder id), THE INTERNAL ESTIMATE COUNTS THE WALL THE ROUTE MESHES. The plan priced the staged
#: points kept on the fluid solid - 0.38-0.42 of the wetted wall on the lab's tee, reducer and exhaust (4,789 against
#: 11,339 mm2 on the 32 mm tee) - at the law's sizes alone, while the wall is meshed with the sharp edges' finer bands
#: too (PLAN-cfd-10: an edge cell of a quarter of the law's, never under the plan's floor, growing back at the law's
#: rate): the tee planned 84,560 cells and built 261,598 (3.1x), the reducer 82,580 and 154,216 (lab, 3 Dec). Now the
#: wall's area is the fluid solid's (internal.solid_wall_area), and each sharp edge of the staged wall adds its bands'
#: triangles, each with its prisms and FILL_PER_FINE_TRIANGLE tetrahedra over it (the external plan's count).
RULE_ESTIMATE = "PLAN-cfd-907"
FILL_PER_FINE_TRIANGLE = 4.0


def sharp_edges(points, faces) -> tuple[np.ndarray, np.ndarray]:
    """PLAN-cfd-907: the staged wall's sharp edges (its two triangles' normals turned past edge_sizing.SHARP_DEG):
    (midpoints (k, 3), lengths (k,)), in the points' unit."""
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    P, F = np.asarray(points, float), np.asarray(faces, np.int64)
    if not len(F):
        return np.zeros((0, 3)), np.zeros(0)
    E, _pairs, ang = ES._consistent_normals(P, F)
    k = ang > ES.SHARP_DEG
    a, b = P[E[k, 0]], P[E[k, 1]]
    return 0.5 * (a + b), np.linalg.norm(b - a, axis=1)


def edge_band_triangles(sharp, nbr_points, sizes, floor: float, growth: float = SIZE_GROWTH) -> float:
    """PLAN-cfd-907: the wall triangles the sharp edges' bands add over the law's own: per edge, both sides' cells
    graded from the edge cell (edge_sizing.edge_size of the law's size there) back to that size at (growth - 1) per
    unit distance, against the same bands at that size."""
    if sharp is None or not len(sharp[1]):
        return 0.0
    from scipy.spatial import cKDTree

    from meshpipeline.engines.bodyfit import edge_sizing as ES
    mid, length = np.asarray(sharp[0], float), np.asarray(sharp[1], float)
    h = np.asarray(sizes, float)[cKDTree(np.asarray(nbr_points, float)).query(mid)[1]]
    rate = max(float(growth) - 1.0, 0.05)
    he = np.array([ES.edge_size(float(x), None, float(floor)) for x in h])
    live = (he < h) & (length > 0)
    return float((2.0 * length[live] * (h[live] - he[live]) ** 2
                  / (TRI_AREA_PER_H2 * rate * h[live] ** 2 * he[live])).sum())


def estimate_sized(volume_m3: float, areas, sizes, layers: int, radius=None, h_max: float | None = None,
                   nbr=None, edge_tris: float = 0.0) -> int:
    """CFDREQ-61's estimate on the sizes as planned point by point: the prisms on every wall triangle (a narrow
    passage's small triangles counted as they are, not at the median size: 131564 came out at 6.6 M cells) - the
    triangles the law gives at the wall points (`nbr`) as gmsh makes them (TRI_MADE_PER_LAW) - and the tetrahedra of
    the volume, under the growth law when the passage radius is given (volume_cells), else at the area-median size.
    PLAN-cfd-907: `edge_tris` the sharp edges' bands' triangles (edge_band_triangles), each with its prisms and
    FILL_PER_FINE_TRIANGLE tetrahedra."""
    hw = sizes
    if nbr is not None and radius is not None and h_max is not None:
        hw = law_at_wall(nbr, sizes, radius, h_max)
    tris = TRI_MADE_PER_LAW * wall_triangles(areas, hw)
    if radius is not None and h_max is not None:
        tets = volume_cells(volume_m3, areas, sizes, radius, h_max, nbr=nbr)
    else:
        tets = int(TETS_PER_H3 * float(volume_m3) / max(area_percentile(sizes, areas, 50.0), 1e-12) ** 3)
    fine = TRI_MADE_PER_LAW * max(0.0, float(edge_tris))
    # INT-tmp26: `layers` prisms on every wall triangle - the tetrahedron over it is the volume's (counted once)
    return int(tets + max(0, int(layers)) * tris + (max(0, int(layers)) + FILL_PER_FINE_TRIANGLE) * fine)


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


#: INT-tmp44 (placeholder id), THE WALL CELL COMES FROM THE MAIN PASSAGE, NEVER FROM A CLEARANCE FAR NARROWER THAN IT
#: (engines/passage.clearance_split: CLEARANCE_SHARE of the fluid-weighted main passage, the narrow points holding at
#: most CLEARANCE_FLUID_MAX of the fluid). A small axial fan's rotor-to-frame gaps (0.03-0.3 mm over half its wall)
#: set its floor and its "need" (1,888 million cells), the budget hold coarsened every wall, and the CAD faces could not
#: be meshed at the sizes left. Now the floor is the main passage's own; a clearance is refined to CLEARANCE_CELLS
#: across only while the whole plan stays inside its cells; else it keeps the main passage's smallest wall cell and is
#: said with its numbers; on a wall the inside wrap built, a clearance narrower than the gap the wrap seals is closed
#: over, and said so.
RULE_CLEARANCE = "INT-tmp44"
CLEARANCE_CELLS = 4.0
#: ...and only while that refinement adds at most this share to the cells the main passage's plan counts (a crevice of
#: a few microns is never chased, however small its share of the wall)
CLEARANCE_ADDED_MAX = 0.5


def _about_cells(n: int) -> str:
    """A cell count as a person says it: "about 94 million", "about 3.2 million", "about 120 thousand"."""
    n = max(int(n), 0)
    if n >= 10_000_000:
        return f"about {n / 1e6:.0f} million"
    if n >= 1_000_000:
        return f"about {n / 1e6:.1f}".rstrip("0").rstrip(".") + " million"
    if n >= 10_000:
        return f"about {n / 1e3:.0f} thousand"
    return f"about {n:,}" if n >= 1000 else str(n)


def _where_on_wall(places: int, share: float) -> str:
    """Where the gaps are, plainly: "at 1 place that makes up 55% of the wall", "at 3 places that together make up
    under 1% of the wall"."""
    pct = 100.0 * max(share, 0.0)
    pct_s = "under 1%" if pct < 1.0 else f"{pct:.0f}%"
    if places == 1:
        return f"at 1 place that makes up {pct_s} of the wall"
    return f"at {places} places that together make up {pct_s} of the wall"


def _clearance_words(rec: dict) -> str:
    """INT-tmp44: the plain sentence for a plan's clearances (no tool names): which were closed over, refined or left
    under-resolved, with their sizes and places, and the main passage the rest of the wall is sized from."""
    bits = []
    closed = rec.get("closed") or {}
    if closed.get("places"):
        n = int(closed["places"])
        bits.append(f"gaps under {closed['under_mm']:.2g} mm are closed over: {n} place{'s' if n != 1 else ''}")
    rest = rec.get("open") or {}
    if rest.get("places"):
        where = _where_on_wall(int(rest["places"]), float(rest.get("wall_share") or 0.0))
        if rec.get("refined"):
            bits.append(f"gaps under {rest['under_mm']:.2g} mm, {where}, are meshed with about "
                        f"{CLEARANCE_CELLS:g} cells across")
        else:
            bits.append(f"gaps under {rest['under_mm']:.2g} mm, {where}, are not resolved: {CLEARANCE_CELLS:g} cells "
                        f"across them would take {_about_cells(int(rec['refine_cells']))} cells, so they keep the "
                        f"{rec['floor_mm']:.3g} mm wall cell")
    if not bits:
        return ""
    return "; ".join(bits) + f"; the rest of the wall is sized from the {rec['main_passage_mm']:.3g} mm main passage"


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
               sharp=None, extra=None, target: int | None = None, sealed_m: float | None = None) -> dict:
    """CFDREQ-61 on the measured field: {sizes (per point), cells_across, ceiling_m, floor_m, h_typ_m, h_narrow_m,
    estimated_cells, notes}. `cells_across`: the plan's aim (CFDREQ-18 may lower it so a wall-function first layer fits
    under the wall cells). `extra`: (points, radius) of wall the plan's points do not reach (CFDREQ-911) - sized by the
    same rule at the end ("extra_sizes"), never counted in the estimate (the wall area already is).

    CFDREQ-new4: `target` - the user's "about N" cells (cfd_requirements.Ask.count_aim) - is aimed at both ways: a plan
    of fewer cells is made finer, every size by one factor, until its estimate is N (aim_finer); one of more is held to
    N by the budget hold below (`soft_budget` is their count). The plan's `count_why` says why it stops short when it
    must (the passages' 12 cells across, a size the user typed).

    THE BUDGET IS HELD (as the external plan holds it): over the budget (`soft_budget`, the product's 4 M or the
    user's count; never past `cell_limit`) the smallest wall cells are made coarser first - the floor raised, at most
    to the size of the smallest SMALL_SHARE of the wall and never past CELLS_ACROSS_MIN across the passage the
    resolution gate judges (only the crevices and side passages it sets aside);
    then the cells across every passage come down toward CELLS_ACROSS_MIN; then every size is made coarser together,
    at most MAX_COARSEN times. Each step that ran is said in plain words.

    INT-tmp44: the clearances far narrower than the main passage (engines/passage.clearance_split) set no floor; they
    are refined to CLEARANCE_CELLS across while the whole plan stays inside `soft_budget`, else they keep the floor and
    are said ("clearances"). `sealed_m`: the gap the inside wrap sealed (its wall) - a clearance under it is closed."""
    from meshpipeline.engines import passage as PA
    pts = np.asarray(points, float)
    r = np.asarray(radius, float)
    areas = point_areas(pts, faces)
    # PLAN-cfd-907: the points' share of the wetted wall is the wall's area (they cover only part of it)
    if float(wall_area_m2 or 0.0) > float(areas.sum()) > 0.0:
        areas = areas * (float(wall_area_m2) / float(areas.sum()))
    # INT-tmp44: the clearances are no passage the floor is read from (none: every point is the passage, as before)
    clear = None if wall_m is not None else PA.clearance_split(r, areas)
    main = np.ones(len(r), bool) if clear is None else ~clear["mask"]
    d_max = max(port_diameters) if port_diameters else 2.0 * float(np.max(r))
    d_min = min(port_diameters) if port_diameters else 2.0 * float(np.min(r[main]))
    ceiling = d_max / CEILING_DIVISIONS
    floor = d_min / FLOOR_DIVISIONS
    # the floor never keeps the passage the resolution gate judges (the 5th percentile of the wall, by area) from its
    # cells across: 123852's 12 mm passages behind 55 mm openings were held to 9 across by the openings' /40 floor
    r_gate = area_percentile(r[main], areas[main], GATE_PERCENTILE)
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

    refine: np.ndarray | None = None          # INT-tmp44: the clearance points refined, when the plan affords them

    def fine(rr: np.ndarray, hh: np.ndarray, at: np.ndarray | None) -> np.ndarray:
        """INT-tmp44: a refined clearance's size - CLEARANCE_CELLS across it, never coarser than its size `hh`, never
        under a smallest cell the user typed."""
        if at is None or not at.any():
            return hh
        want = np.maximum(2.0 * rr / CLEARANCE_CELLS, float(min_m) if min_m is not None else 0.0)
        return np.where(at, np.minimum(hh, want), hh)

    def sizes(n_across: float, sc: float = 1.0, lo: float = floor) -> np.ndarray:
        if wall_m is not None:
            return np.full(len(r), float(wall_m))
        return fine(r, np.clip(2.0 * r / n_across, lo, ceiling), refine) * sc

    nbr = wall_neighbours(pts)

    def est_of(hh: np.ndarray, sc: float = 1.0) -> int:
        return estimate_sized(volume_m3, areas, hh, layers, radius=r, h_max=ceiling * sc, nbr=nbr,
                              edge_tris=edge_band_triangles(sharp, pts, hh, floor))

    h = sizes(across)
    est = est_of(h)
    soft = min(int(cell_limit), SOFT_BUDGET if soft_budget is None else int(soft_budget))
    clear_rec: dict | None = None
    if clear is not None:
        # INT-tmp44: a clearance under the gap the inside wrap sealed is closed over; the rest are refined only while the
        # whole plan stays inside the cells it is built to
        cm = np.asarray(clear["mask"], bool)
        closed = cm & (2.0 * r <= float(sealed_m)) if sealed_m else np.zeros(len(r), bool)
        rest = cm & ~closed
        clear_rec = {"rule": RULE_CLEARANCE, "main_passage_mm": round(2e3 * clear["main"], 4),
                     "under_mm": round(2e3 * clear["under"], 4), "narrowest_mm": round(2e3 * clear["narrowest"], 5),
                     "wall_share": round(clear["wall_share"], 4), "fluid_share": round(clear["fluid_share"], 4),
                     "cells_across_cap": CLEARANCE_CELLS, "refined": False}
        if closed.any():
            clear_rec["closed"] = {"under_mm": round(min(2e3 * clear["under"], 1e3 * float(sealed_m or 0.0)), 4),
                                   "places": PA.clearance_places(pts, closed, clear["main"]),
                                   "wall_share": round(float(areas[closed].sum() / areas.sum()), 4)}
        if rest.any():
            clear_rec["open"] = {"under_mm": round(2e3 * clear["under"], 4),
                                 "places": PA.clearance_places(pts, rest, clear["main"]),
                                 "wall_share": round(float(areas[rest].sum() / areas.sum()), 4)}
            refine = rest
            est_fine = est_of(sizes(across))
            clear_rec["refine_cells"] = int(est_fine)
            if est_fine <= soft and est_fine - est <= CLEARANCE_ADDED_MAX * est:
                h, est = sizes(across), est_fine
                clear_rec["refined"] = True
            else:
                refine = None
    need0 = est                       # INT-tmp26: what the part needs at the cells across asked, before any hold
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
    extra_sizes = None
    if extra is not None and len(extra[0]):
        # CFDREQ-911: the wall the plan's points miss, sized by the same rule from its own passage reading
        re_ = np.asarray(extra[1], float)
        at = None
        if refine is not None and clear is not None:
            at = re_ < float(clear["under"])
            if sealed_m:
                at &= 2.0 * re_ > float(sealed_m)
        extra_sizes = (np.full(len(re_), float(wall_m)) if wall_m is not None
                       else fine(re_, np.clip(2.0 * re_ / across, floor, ceiling), at) * scale)
    if clear_rec is not None:
        clear_rec["floor_mm"] = round(floor * scale * 1e3, 4)
        clear_rec["words"] = _clearance_words(clear_rec)
        if clear_rec["words"]:
            notes.append(clear_rec["words"])
    return {"sizes": h, "extra_sizes": extra_sizes, **({"clearances": clear_rec} if clear_rec else {}), "cells_across": round(across / scale, 2), "ceiling_m": ceiling * scale, "floor_m": floor * scale,
            "h_typ_m": h_typ, "h_narrow_m": area_percentile(h, areas, 5.0), "h_min_m": float(np.min(h)),
            "h_max_m": float(np.max(h)), "estimated_cells": int(est), "budget": int(soft), "needed_cells": int(need0),
            "wall_triangles": int(TRI_MADE_PER_LAW * (wall_triangles(areas, law_at_wall(nbr, h, r, ceiling * scale))
                                                      + edge_band_triangles(sharp, pts, h, floor))),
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


#: CFDREQ-911 (placeholder id): a fluid-solid wall point farther than this many times the plan points' own spacing (the
#: median distance to the next one) from every plan point is wall the plan did not sample
UNCOVERED_SPACINGS = 3.0


def uncovered(points, solid_points) -> np.ndarray:
    """CFDREQ-911, THE PLAN SIZES THE WHOLE WALL. The staged wall's points kept on the fluid can miss whole stretches of
    it (lab, 3 Dec: the 1 m straight pipe's plan points stopped 150 mm short of both ends): there the size law grew
    to its ceiling, the resolution gate read 8 cells across and refined patches by its own points - the fine patches
    the user saw on a straight pipe. The indices of the fluid solid's passage-field points (they cover its whole wall,
    the caps left out) the plan's points do not reach (UNCOVERED_SPACINGS)."""
    from scipy.spatial import cKDTree
    P = np.asarray(points, float)
    S = np.asarray(solid_points, float)
    if not len(S):
        return np.zeros(0, dtype=np.int64)
    if len(P) < 2:
        return np.arange(len(S))
    tree = cKDTree(P)
    spacing = float(np.median(tree.query(P, k=2)[0][:, 1]))
    d = tree.query(S)[0]
    return np.flatnonzero(d > UNCOVERED_SPACINGS * max(spacing, 1e-12))


#: CFDREQ-909 (placeholder id): a wall-function wall the passage has no room for is resolved, and said so
RULE_SWITCH = "CFDREQ-909"


def wall_switch_words(ask, lay: dict) -> str:
    """CFDREQ-909, THE SWITCH TO A RESOLVED WALL IS SAID. Wall functions accepted (the proposal, not typed: a typed ask
    keeps its own row), and the plan resolved the wall because a y+ 30 first cell does not fit under the wall cells
    the passage needs (CFDREQ-13 wall_fit; the cells across already came down as far as the bore allows, CFDREQ-18):
    the plain sentence for the plan, the run box and the result - the y+ quoted is the built first layer's (at its
    top), so the treatment, the y+ and the layer agree. "" when there was no such switch (lab, 3 Dec: the 32 mm tee's
    plan said "y+ about 50, wall functions" over a first layer of 0.018 mm)."""
    if ask is None or getattr(ask, "treatment", None) != "functions" or str(lay.get("treatment")) != "resolved":
        return ""
    if getattr(ask, "fallback", None) is not None:
        return ""                        # resolved for the flow's own reason (laminar, CFDREQ-17): said on its row
    from meshpipeline.engines import cfd_requirements as CR
    if CR.wall_functions_typed(ask):
        return ""
    first = float(lay.get("first_m") or 0.0)
    visc = float((getattr(ask, "how", None) or {}).get("visc_m") or 0.0)
    top = first / visc if visc > 0 and first > 0 else 0.0
    yp = f", y+ about {round(top):g}" if top >= 0.75 else (f", y+ about {top:.1f}" if top > 0 else "")
    return ("The passage is too narrow for wall-function cells; the wall is resolved instead (first layer "
            f"{first * 1e3:.3g} mm high{yp}): use a low-Re wall treatment in your solver.")


def thin_first_words(ask, lay: dict, wall_m: float) -> str:
    """CFDREQ-915's one exception, SAID: accepted wall functions whose first layer the builder's flat-top rule will
    lower (the plan keeps them rather than resolve the wall, which cost the exhaust 2.8 times the cells and worse cells):
    the first cell it builds and its y+ (at the cell's centre, as the plan quotes it). "" when nothing is lowered."""
    if ask is None or str(lay.get("treatment")) != "functions":
        return ""
    first, n, g = float(lay.get("first_m") or 0.0), int(lay.get("layers") or 1), float(lay.get("growth") or 1.2)
    top = first * g ** (n - 1)
    bound = TOP_FIT_REL / 0.9 * float(wall_m)                # the builder's own bound, without the plan's margin
    if first <= 0 or top <= bound:
        return ""
    built = first * bound / top
    visc = float((getattr(ask, "how", None) or {}).get("visc_m") or 0.0)
    y = built / (2.0 * visc) if visc > 0 else 0.0
    under = " - under 30, where wall functions do not model the wall" if 0 < y < 30 else ""
    yp = f" (y+ about {round(y):g}{under})" if y > 0 else ""
    return (f"the {wall_m * 1e3:.3g} mm wall cells hold a first layer of only about {built * 1e3:.3g} mm, so that is "
            f"the first cell built{yp}; {THIN_FIRST_WAY_OUT}")


#: CFDREQ-915: the way out the plan's words end with - and all the result's y+ row adds to its measured first layer
#: (the plan's own estimate of the first cell is not said again beside the one measured)
THIN_FIRST_WAY_OUT = "say 'resolved wall' to have y+ about 1 instead"


def plan_words(plan: dict) -> str:
    # LAD-cfd-tmp3: an internal plan promises no cube core, so it is not called one (INT-tmp22, switched on, adds cubes
    # only where the passages have room - INT-tmp23 - and the delivered mesh is named by its own census)
    from meshpipeline.engines import cell_census as CC
    s = (f"{CC.plan_lead(False, inside=True)}: about {plan['cells_across']:g} cells across every passage, wall cells "
         f"{plan['h_narrow_m'] * 1e3:.3g}-{plan['h_max_m'] * 1e3:.3g} mm; {plan.get('layer_words')}; about "
         f"{int(plan['estimated_cells']):,} cells")
    if plan.get("size_notes"):
        s += "; " + "; ".join(plan["size_notes"])
    if plan.get("wall_switch_words"):
        s += ". " + str(plan["wall_switch_words"])
    if plan.get("thin_first_words"):
        s += "; " + str(plan["thin_first_words"])
    return s


__all__ = ["CELLS_ACROSS", "CLEARANCE_CELLS", "RULE_CLEARANCE", "RULE_LAYERS", "RULE_SIZE", "SIZE_FILE", "SIZE_GROWTH", "SizeLaw", "area_percentile",
           "estimate_cells", "law_at_wall", "volume_cells", "wall_neighbours",
           "face_size", "hydraulic_diameter", "make_sizes", "plan_words", "read_hold", "read_sizes", "write_sizes"]
