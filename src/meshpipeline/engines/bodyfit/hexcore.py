# Responsibility: Say, by rule, whether the CAD-fitted mesh fills the open air with cubes (the hex core) or with plain tetrahedra, and size the cubes: the finest and coarsest cube, how far out each size reaches, the wake's cubes, where the cubes stop short of the body - and the plain words for each outcome.
# Owns: the hex-core rules (LAD-cfd-23 the build's sizes, LAD-cfd-24 the choice and the fallback), the core plan stored in the spec under SPEC_KEY, the filler's words.
# Boundaries: pure - numbers in, numbers out; it runs no mesher and reads no file. The core is built by engines/bodyfit/hexcore_block.py, the thin band of tetrahedra by engines/bodyfit/hexcore_band.py.
# Collaborates with: engines/bodyfit/runner.py (asks for the choice once a wall surface exists), engines/bodyfit/plan.py (the wall cell, growth, far and wake cells, the layer stack).
"""THE HEX CORE, IN RULES.

LAD-cfd-23  CUBES FILL THE OPEN AIR, A THIN BAND OF TETRAHEDRA JOINS THEM TO THE LAYERS. The wall
            surface and the layer ladder are the CAD-fitted route's own. The air is an octree of cubes
            in the plan's own far-field box: the finest cube is the wall cell (not the wall
            triangles' median edge: where they are much finer than the wall cell that more than
            doubled the cells and the cube-size jumps), the coarsest the largest power-of-two step of it no longer
            than the far cell (a largest cell the user typed holds);
            each cube size reaches out to where the tetrahedral fill's cell (wall cell + growth x
            distance) is twice its edge, so a cube is never coarser than the tetrahedra it replaces;
            at most BETWEEN cubes of one size before the next; the near wake keeps the cubes no larger
            than the plan's wake cell, and the finest cubes reach two of their edges past the cut. The
            cubes stop so the band is BAND_FIRST_CELLS wall cells at its thinnest (thinner, its first
            tetrahedron spans it and stands a third taller than the tetrahedral fill's), and the band's
            cells on the layer top are the wall cell, finer only where the plan's last layer would be
            under L3_FLOOR of a first tetrahedron FIRST_CELL_PER_SIZE of that cell tall (never
            under TOP_MIN_SHARE of the wall cell). Every cube
            within that cut distance is taken out, then every cube that leaves the cut surface pinched (an edge or a corner shared
            by faces that do not form one sheet), and stray islands of cubes. Each square face of the
            stepped join is split into two triangles in its own plane (the cube keeps its shape, as a
            seven-face cell), and gmsh fills the band between the layer top and the join with
            tetrahedra; the band and the cubes are stitched face to face.
LAD-cfd-24  THE CUBES ARE CHOSEN BY RULE AND NEVER MAKE A PART WORSE THAN THE TETRAHEDRA. They are used
            unless the box has a face that is not open far field or the floor (a symmetry plane), or the
            cells barely grow into the air (a far cell under MIN_GROWTH_STEPS wall cells: cubes save
            nothing). Per layer route: a hex-core step that stops gives the same route with plain
            tetrahedra at once. Once the pick is made, a delivered cube mesh that passes every check
            is kept; one that misses a check the band or the cubes could cause (a place checkMesh
            flagged in the fill, not inside the layers; on route B also a stack kept on too little of
            the wall, as its layers grow on the band) is weighed once against the same route built with
            tetrahedra, and the tetrahedra win only when they are better by LAD-cfd-17's order AND
            not a near tie (a near tie: no broken cell the tetrahedra avoid, no more missed checks,
            faces past 70 degrees no more than NEAR_SEVERE_ABS or NEAR_SEVERE_REL above theirs, the
            full stack on no less than NEAR_COVER_PCT points under theirs) - a near tie keeps the
            cubes. The core is built once per run and every route fills with it; a core that cannot
            be built gives tetrahedra for the whole run. The record says which filler was delivered
            and why.
INT-tmp22   (behind INTERNAL_CUBES) THE SAME CUBES INSIDE AN INTERNAL FLOW: in a box round the fluid's
            closed wall (the caps closing the openings), kept from the point inside it, every group of
            MIN_ISLAND_CUBES kept; route iP's band fills between the layer top and the join.
INT-tmp23   ONLY WHERE THE PASSAGE HAS ROOM: the stack and the band on both walls and ROOM_CUBES cubes
            across (room_needed); the narrower passages keep the tetrahedra, and their widths are said.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

RULE_BUILD = "LAD-cfd-23"
RULE_CHOICE = "LAD-cfd-24"
#: the cubes follow the wall's own size and each is cut on its own edge (placeholder id until the rulebook is renumbered)
RULE_SURFACE = "LAD-cfd-tmp1"
#: where the core's plan and record are carried in the run's spec (set by the runner once the core is built)
SPEC_KEY = "hexcore"
#: the folder beside the case the core is built in (removed at the end of the run)
CORE_DIR = "_hexcore"
#: the join's patch on the cubes' side and on the band's side, and the cubes' (unused) body patch
JOIN_CORE = "hexcore_join"
JOIN_BAND = "hexcore_join_band"
BODY_PATCH = "hexcore_body"
#: the join surface handed to gmsh (millimetres, as gmsh meshes)
JOIN_FILE = "hexcore_join.npz"

#: LAD-cfd-23
BETWEEN = 3
#: a cube size reaches out to where the tetrahedral fill's cell is REACH_FACTOR times its edge
REACH_FACTOR = 2.0
#: the band between the layer top and the cubes: at its thinnest (a cube face parallel to the wall) this many
#: first-cell sizes. Board probe, 30 Nov (the CB-L3 rays of car 00033015, 00062718, 00053533): where the band along
#: the ray was 2.0 wall cells or more, its first tetrahedron stood 0.45-0.50 wall cells tall, as the tetrahedral
#: fill's (0.48-0.50; CB-L3 0.32-0.36); under 1.6 wall cells it stood 0.66-0.73 (CB-L3 0.23-0.30).
#: LAD-cfd-tmp4: that tall first tetrahedron was gmsh's interpolation from the cubes' size across a thin band; the band
#: now grows from the layer top's own triangles (BAND_GRADE_CELLS), so its first cell is the top's size whatever the
#: band's height, and 1.5 holds every check the 2.0 band held (lab, 4 Dec, 4 external parts: the same checks missed,
#: faces past 70 degrees 0 / 19 / 0 / 85 against 0 / 19 / 0 / 82); at 1.0 the Windsor body's worst face went past 70
BAND_FIRST_CELLS = 1.5
#: a kept cube's centre is at least the cut distance plus HALF_DIAGONAL of its edge from the body, so its nearest face
#: can be as close as the cut distance plus this share of its edge
FACE_MARGIN = 0.366
#: the first tetrahedron's height over a layer-top triangle, per unit of the fill's cell size there (the same probe:
#: 0.48-0.50 on the tetrahedral fill of 3 parts) - and the board's last-layer-to-first-cell floor it is held to
FIRST_CELL_PER_SIZE = 0.5
L3_FLOOR = 0.30
#: LAD-cfd-23's guard: a band tetrahedron whose height (3 x volume over its largest face) is under this share of the band's
#: cell on the layer top is flat - a broken cell (corners in one plane), never a sliver worth keeping
BAND_HEIGHT_FLOOR = 1e-6
#: route B with the cubes: snappyHexMesh's room rule (maxThicknessToMedialRatio, 0.3 on the tetrahedra) on the band
#: alone. Its far side is the join, which snappy reads as the other side of a gap: at 0.3 the stack came out at half
#: the plan (board part 00039457, cubes delivered: stack 1.02 against the plan's 1.78 mm, CB-L3 0.30; the tetrahedra
#: 0.42). With BAND_SLIP_ANGLE the cube mesh was delivered with the full stack (1.78 mm, CB-L3 0.53)
BAND_MEDIAL_RATIO = 0.6
#: ...and snappy's slipFeatureAngle on the band: its points on a patch with no layers (the join) slide along it when the
#: shrink pushes them at more than this angle (30 on the tetrahedra). At 30 the join slid 0.26-0.52 mm, just past
#: PIN_SHARE of a cube, on 5 of 6 lab runs (3 parts), and the cube mesh fell back to tetrahedra; at 1 it slid 1.18
#: mm; at 179 (held) 780 points slid at most 0.34 mm (cap 0.47) and were put back (00039457)
BAND_SLIP_ANGLE = 179.0
#: route B: a band join point snappyHexMesh's layer shrink slid is put back on the cubes' own point when it moved
#: less than this share of the finest cube (the join's points are at least that far apart)
PIN_SHARE = 0.25
#: a cube is cut when its centre is nearer the body than the cut distance plus this share of its edge (half
#: its diagonal: the whole cube is then clear of the cut distance)
HALF_DIAGONAL = 0.866
MAX_LEVELS = 10
#: LAD-cfd-24: the far cell must be at least this many wall cells for the cubes to save anything
MIN_GROWTH_STEPS = 4.0
#: LAD-cfd-24's near tie: the cube mesh's faces past 70 degrees may exceed the tetrahedra's by this many, or this
#: share of theirs, and its full-stack cover may be this many points under theirs
NEAR_SEVERE_ABS = 5
NEAR_SEVERE_REL = 0.1
NEAR_COVER_PCT = 1.0
#: LAD-cfd-24: the orthogonal-quality floor (Fluent's: a cell under it is unusable); cubes with cells in the fill under
#: it lose to tetrahedra without
OQ_FLOOR = 0.01
#: the box's faces the cubes can carry (the open far field and its inlet and outlet)
OPEN_KINDS = ("farfield", "inlet", "outlet", "patch")

#: the fillers a route is delivered with, and why
CUBES = "cubes"
TETS = "tets"
WHY_CUBES = "cubes"
WHY_RULE = "tets_by_rule"
WHY_STOP = "tets_after_hexcore_stop"
WHY_WORSE = "tets_better_than_cubes"


def levels(wall_m: float, far_m: float) -> int:
    """How many times the coarsest cube is halved to reach the wall cell: the largest n with wall x 2^n no longer
    than the far cell (at most MAX_LEVELS)."""
    w, f = float(wall_m), float(far_m)
    if w <= 0 or f < w:
        return 0
    return int(min(MAX_LEVELS, math.floor(math.log2(f / w) + 1e-9)))


def block_counts(domain_min: Sequence[float], domain_max: Sequence[float], cube_m: float) -> list[int]:
    """The coarse block's cells along each axis: the box's span over the coarsest cube, rounded (the box is the
    plan's own, so a cell is off a cube by at most a few percent)."""
    return [max(1, int(round((float(b) - float(a)) / float(cube_m)))) for a, b in zip(domain_min, domain_max,
                                                                                       strict=True)]


def distance_levels(wall_m: float, growth_rate: float, n_levels: int, cut_m: float = 0.0) -> list[tuple[float, int]]:
    """(distance from the wall in metres, refinement level) pairs, finest first: level k (cube edge wall x
    2^(n-k)) reaches to where the tetrahedral fill's cell (wall + rate x distance) is REACH_FACTOR times that
    edge, and at least JOIN_REACH of its own cubes past the cut (`cut_m`), so the band always meets the finest
    cubes and the octree's own steps grade them out (a deep stack would otherwise put coarser cubes on the join)."""
    out = []
    w, g = float(wall_m), float(growth_rate)
    last = 0.0
    for k in range(n_levels, 0, -1):
        edge = w * 2 ** (n_levels - k)
        r = max((REACH_FACTOR * edge - w) / g, 0.0) if g > 0 else 0.0
        if cut_m > 0:
            r = max(r, float(cut_m) + JOIN_REACH * edge)
        r = max(r, last)
        last = r
        out.append((r, k))
    return out


#: the finest cubes reach at least this many of their edges past the cut (LAD-cfd-23)
JOIN_REACH = 2.0


def last_layer(spec: Mapping) -> float:
    """The plan's last layer height in metres (0 when the plan has no layers)."""
    n, h1 = int(spec.get("layers") or 0), float(spec.get("first_m") or 0.0)
    if n <= 0 or h1 <= 0:
        return 0.0
    return h1 * float(spec.get("layer_growth") or 1.2) ** (n - 1)


def top_size(wall_m: float, last_m: float = 0.0) -> float:
    """LAD-cfd-23: the band's cell size on the layer top - the wall cell, made finer only where the plan's last layer
    is so thin that a first tetrahedron of the wall cell (FIRST_CELL_PER_SIZE of it tall) would put the last layer
    under L3_FLOOR of it."""
    w = float(wall_m)
    if last_m <= 0:
        return w
    return max(TOP_MIN_SHARE * w, min(w, float(last_m) / (L3_FLOOR * FIRST_CELL_PER_SIZE)))


#: ...but never under this share of the wall cell: a stack far thinner than the plan's floor (a user's) misses
#: CB-L3 with the tetrahedra too, and the band's cells would grow as the cube of the shrink (ground lab, 30 Nov: a
#: last layer of 0.04 wall cells took the block from 37 to 120 thousand cells)
TOP_MIN_SHARE = 0.5


def wake_level(cube_max_m: float, wake_m: float, n_levels: int) -> int:
    """The refinement level whose cube is no larger than the plan's wake cell (0 when the coarsest already is)."""
    if wake_m <= 0 or cube_max_m <= wake_m:
        return 0
    return int(min(n_levels, math.ceil(math.log2(float(cube_max_m) / float(wake_m)) - 1e-9)))


def cut_distance(stack_m: float, wall_m: float) -> float:
    """Where cubes of edge `wall_m` stop: the layer stack's height plus the band, so that the band is BAND_FIRST_CELLS
    of their edges at its thinnest (a kept cube's face parallel to the wall sits FACE_MARGIN of its edge past the cut
    distance). LAD-cfd-tmp1: every cube is cut on its OWN edge (cut_cells), so this is the cut of the wall-cell cubes."""
    w = float(wall_m)
    return float(stack_m) + (BAND_FIRST_CELLS - FACE_MARGIN) * w


def cut_cells(dist_m, edge_m, stack_m: float, wall_m: float, size_m=None):
    """The cubes the cut takes out: those whose centre is within the cut distance plus half their diagonal of the
    body (numpy arrays of centre distance and edge, one per cube). LAD-cfd-tmp1: `size_m` (one per cube) is the band's
    own cell size where the cube is (join_size_field: finer over the wall's finer triangles, never over the wall cell),
    so the band is BAND_FIRST_CELLS of ITS cells thick, not of the wall cell's; without it, the wall cell."""
    import numpy as np
    s = float(wall_m) if size_m is None else np.minimum(np.asarray(size_m, float), float(wall_m))
    # LAD-cfd-tmp37: `stack_m` may be one per cube - the stack the builder can give the wall nearest it (local_stack)
    cut = np.asarray(stack_m, float) + (BAND_FIRST_CELLS - FACE_MARGIN) * s
    return np.asarray(dist_m, float) < cut + HALF_DIAGONAL * np.asarray(edge_m, float)


#: LAD-cfd-tmp37, THE CUBES ARE CUT ON THE LOCAL STACK, NOT THE PLANNED ONE: the cut distance stood on the plan's whole
#: stack for the whole wall, built before the stack. On a wrapped wall whose cells are finer than the plan's the builder
#: lowers every column there (to fit the spot), so the band filled the difference: 21-34 mm of tetrahedra between the
#: layer top and the first cube on three wall-function parts and a 153 mm chunk at one corner, against 1 mm where the
#: stack was the plan's (joined rerun, 5 Dec). Each cube near the wall is now cut on the tallest column the builder can
#: give any of the LOCAL_STACK_NODES wall nodes nearest it (bodyfit_mesh.planned_tops: the cap the builder puts on every
#: column before its other rules, which only lower it) - never under the real stack there, so the cut never reaches
#: into the layers; on a wall with no such cap (not wrapped) the plan's stack, as before
RULE_LOCAL_CUT = "LAD-cfd-tmp37"
LOCAL_STACK_NODES = 32


def local_stack(centre_m, wall_nodes_m, tops_m, k: int = LOCAL_STACK_NODES):
    """LAD-cfd-tmp37: per point (metres) the tallest planned column (`tops_m`, one per wall node at `wall_nodes_m`) among
    its k nearest wall nodes - the stack the cut stands on there (numpy array, metres)."""
    import numpy as np
    from scipy.spatial import cKDTree
    c = np.asarray(centre_m, float).reshape(-1, 3)
    tops = np.asarray(tops_m, float).reshape(-1)
    if not len(c) or not len(tops):
        return np.zeros(len(c))
    kk = int(max(1, min(int(k), len(tops))))
    _d, idx = cKDTree(np.asarray(wall_nodes_m, float).reshape(-1, 3)).query(c, k=kk)
    idx = np.asarray(idx).reshape(len(c), kk)
    return tops[idx].max(axis=1)


#: LAD-cfd-tmp44, THE BAND IS COUNTED FROM THE LAYER TOP (a switch, off until the runs decide). The band was 3.5-5
#: cube edges thick: the cubes were cut on the planned stack plus BAND_FIRST_CELLS of the band's cell, while the stack
#: built under them was lower, and its cells were sized by one plan-wide top size. With the switch on, the band's first
#: cells take the layer top's own size (its triangles, never over the plan's top size, top_size) and grow by
#: BAND_RATIO a cell up to the cube's edge (hexcore_band); each cube near the wall is cut at the local stack top (on a
#: wrapped wall the room's stack, prism_layers.room_tops) plus the distance those counted cells take to reach its edge
#: plus BAND_MARGIN_EDGES of its edge at its nearest face - about 2 cube edges where the top is half a cube's size.
#: The pinched-cut repair (LAD-cfd-tmp33) still gives way where it is
RULE_BAND_COUNTED = "LAD-cfd-tmp44"
BAND_COUNTED_ON = False
BAND_RATIO = 1.4
BAND_MARGIN_EDGES = 1.0
#: the layer-top triangles each cube's band starts from: its nearest this many wall triangles (their median size)
BAND_TOP_NEAREST = 8


def band_reach(h0_m, edge_m):
    """LAD-cfd-tmp44: how far over the layer top (metres) the band's cells, starting at h0 and growing by BAND_RATIO a
    cell (size h0 + (BAND_RATIO - 1) x distance), take to reach the cube edge (0 where h0 is already the edge)."""
    import numpy as np
    return np.maximum(np.asarray(edge_m, float) - np.asarray(h0_m, float), 0.0) / (BAND_RATIO - 1.0)


def cut_counted(dist_m, edge_m, top_m, h0_m):
    """LAD-cfd-tmp44: the cubes the cut takes out - a cube whose nearest face would be closer to the body than the
    local stack top plus the counted band (band_reach) plus BAND_MARGIN_EDGES of its edge (numpy arrays, one per
    cube, metres)."""
    import numpy as np
    e = np.asarray(edge_m, float)
    cut = np.asarray(top_m, float) + band_reach(h0_m, e) + (BAND_MARGIN_EDGES - FACE_MARGIN) * e
    return np.asarray(dist_m, float) < cut + HALF_DIAGONAL * e


def counted_reach_max(stack_m: float, edge_m):
    """LAD-cfd-tmp44: the farthest a counted cut can reach for cubes of these edges over a stack no taller than
    `stack_m` (a band starting from nothing): the cubes worth weighing (numpy array, metres)."""
    import numpy as np
    e = np.asarray(edge_m, float)
    return float(stack_m) + (1.0 / (BAND_RATIO - 1.0) + BAND_MARGIN_EDGES - FACE_MARGIN + HALF_DIAGONAL) * e


def join_size(tri_class_m: float, growth_rate: float, wall_m: float) -> float:
    """LAD-cfd-tmp1: the band's cell size where it meets the cubes over wall triangles of size `tri_class_m`: the band
    grown from the layer top's own size (the wall triangle's: the layers are columns over it) at the plan's rate
    (size + rate x height over the layer top), at the cut itself (BAND_FIRST_CELLS - FACE_MARGIN of that size over the
    top), never over the wall cell."""
    g = float(growth_rate)
    den = 1.0 - g * (BAND_FIRST_CELLS - FACE_MARGIN)
    s = float(tri_class_m) / den if den > 0 else float(wall_m)
    return min(float(wall_m), s)


#: LAD-cfd-tmp1: THE CUBES FOLLOW THE WALL'S OWN SIZE. A wall triangle k halvings finer than the wall cell (its size in
#: (wall / 2^(k+1), wall / 2^k]) asks for cubes of wall / 2^k round it - within a factor 2 of the layer top over it -
#: at most FINER_LEVELS_MAX halvings. With one cube size for the whole body (the wall cell) the cubes started 4-5 wall
#: cells out and the band from the layer top's fine triangles to them was 8-11 tetrahedra across (lab, 4 Dec, tree
#: e14637c2f: Windsor 8, notchback 11, wing 11, car with wheels 8; wall triangles 0.1-0.4 of the wall cell at the
#: median), the band 5-8 times the cubes' count. One halving pays: each finer one costs more cells than it saves (the
#: band over finer cubes is thinner but all fine): 1.6-1.8 times the cells at 2 and 2.5-5 times at 3 (same lab)
FINER_LEVELS_MAX = 1


RULE_BAND = "LAD-cfd-tmp4"
#: LAD-cfd-tmp4: THE BAND GROWS FAST. Its cells grow from each boundary's own triangles to the wall cell within this
#: many wall cells (linearly), and are the wall cell past it. gmsh's own sizes interpolated between the layer top's
#: fine triangles and the cubes' join across the whole band (2-3 wall cells), so most of the band stayed near the top's
#: size: 8-11 cells across and 5-8 times the cubes' count (lab, 4 Dec, tree e14637c2f). At 1.0 the Windsor body went
#: from 0 to 15 faces past 70 degrees and, with one cube size, the car with wheels' cube mesh lost to its tetrahedra
#: (100 such faces against 84); 1.5 kept the cubes and the checks on all four external parts. 0 keeps gmsh's
#: interpolation
BAND_GRADE_CELLS = 1.5


def band_grade_mm(wall_cell_mm: float) -> float:
    """LAD-cfd-tmp4: how far (in the band's units) the band's cells take to grow from a boundary's triangles to the
    wall cell `wall_cell_mm`; 0 when the band keeps gmsh's interpolation between its boundaries."""
    return max(0.0, BAND_GRADE_CELLS * float(wall_cell_mm))


def size_class(tri_size_m, wall_m: float, max_finer: int = FINER_LEVELS_MAX):
    """LAD-cfd-tmp1: per wall triangle (its mean edge, metres) the halvings k of the wall cell its cubes take:
    floor(log2(wall / size)), held to 0..max_finer (numpy int array)."""
    import numpy as np
    t = np.maximum(np.asarray(tri_size_m, float), 1e-300)
    k = np.floor(np.log2(float(wall_m) / t) + 1e-9)
    return np.clip(k, 0, int(max_finer)).astype(int)


def join_level(k: int, wall_m: float, growth_rate: float, stack_m: float) -> int:
    """LAD-cfd-tmp1: how many halvings of the wall cell the cubes at the join take over size class k: the power-of-two
    step of the wall cell nearest the band's size at the cut there (join_size), at most k."""
    w = float(wall_m)
    s = join_size(w / 2 ** int(k), growth_rate, w)
    return int(max(0, min(int(k), round(math.log2(w / s)))))


def class_levels(wall_m: float, growth_rate: float, n_levels: int, k: int, stack_m: float) -> list[tuple[float, int]]:
    """LAD-cfd-tmp1: (distance, level) pairs, finest first, of the cubes finer than the wall cell round the wall
    triangles of size class k (their own size e_k = wall / 2^k): from the join's level over them (join_level) to one
    under the wall cell, level n + j (edge wall / 2^j) reaches to where the band grown from e_k at the plan's rate over
    the layer top (e_k + rate x height over the stack) is REACH_FACTOR times its edge, and at least JOIN_REACH of its
    edges past the cut there, so the band meets cubes of its own size. Empty when the join over class k is the wall
    cell (k = 0)."""
    out: list[tuple[float, int]] = []
    w, g, ek = float(wall_m), float(growth_rate), float(wall_m) / 2 ** int(k)
    cut = cut_distance(stack_m, join_size(ek, g, w))
    last = 0.0
    for j in range(join_level(k, w, g, stack_m), 0, -1):
        edge = w / 2 ** j
        r = float(stack_m) + (max((REACH_FACTOR * edge - ek) / g, 0.0) if g > 0 else 0.0)
        r = max(r, cut + JOIN_REACH * edge, last)
        last = r
        out.append((r, int(n_levels) + j))
    return out


def plan_core(spec: Mapping) -> dict:
    """LAD-cfd-23: the core's numbers for this plan (metres); the finest cube is the plan's wall cell."""
    from meshpipeline.engines.bodyfit import plan as P
    wall, far = float(spec["wall_m"]), float(spec["far_m"])
    n = levels(wall, far)
    cube_max = wall * 2 ** n
    dmin, dmax = list(spec["domain_min"]), list(spec["domain_max"])
    counts = block_counts(dmin, dmax, cube_max)
    stack = 0.0
    if int(spec.get("layers") or 0) > 0 and float(spec.get("first_m") or 0) > 0:
        stack = P.stack_height(float(spec["first_m"]), float(spec.get("layer_growth") or 1.2), int(spec["layers"]))
    wake = wake_level(cube_max, float(spec.get("wake_m") or 0.0), n) if spec.get("wake_min") else 0
    # the engineer's refinement regions (boxes, spheres, cylinders), each at the level whose cube fits its size
    region_levels = [wake_level(cube_max, float(r.get("m") or 0.0), n) for r in spec.get("regions") or []]
    cut = cut_distance(stack, wall)
    return {"rule": RULE_BUILD, "levels": n, "cube_min_m": wall, "cube_max_m": cube_max, "block_counts": counts,
            "distance_levels": distance_levels(wall, float(spec.get("growth_rate") or P.GROWTH_RATE), n, cut),
            "wake_level": wake, "region_levels": region_levels, "stack_m": stack, "cut_m": cut, "between": BETWEEN,
            "top_m": top_size(wall, last_layer(spec))}


def choose(spec: Mapping, patch_kinds: Sequence[str] = ()) -> tuple[bool, str]:
    """LAD-cfd-24: (cubes or not, why in plain words when not). `patch_kinds` are the kinds the box's faces carry
    (empty: the CAD-fitted box, which is all open far field)."""
    odd = sorted({str(k) for k in patch_kinds if str(k) not in OPEN_KINDS})
    if odd:
        return False, (f"the box has a {' and a '.join(odd)} face, which the cube fill does not build yet, so plain "
                       "tetrahedra fill the air")
    wall, far = float(spec.get("wall_m") or 0.0), float(spec.get("far_m") or 0.0)
    if wall <= 0 or far < MIN_GROWTH_STEPS * wall:
        return False, ("the cells barely grow away from the body here, so cubes would save nothing and plain "
                       "tetrahedra fill the air")
    return True, ""


#: INT-tmp22 (placeholder id): CUBES INSIDE THE WIDE PASSAGES OF AN INTERNAL FLOW. The internal routes iP / iP1 fill
#: with the same core of cubes as external flow, cut short of the whole closed fluid wall (the wall and every
#: opening's cap, so the castellation cannot leak out of an opening), in a box round the fluid (its bounds + one
#: coarsest cube) from the point inside the fluid; the band of tetrahedra is the volume between the layer top (and the
#: caps) and the cubes' join, the join loops its holes. Behind this switch until the lab has measured it on real parts
#: (the plan's "internal_cubes" turns it on for one run)
RULE_INSIDE = "INT-tmp22"
INTERNAL_CUBES = False
#: the core's own box patch inside (it must end empty: a face left on it means the castellation leaked out)
BOX_PATCH = "hexcore_box"
#: INT-tmp22: kept groups of cubes cut off from each other (one per wide chamber) are all kept when they have at least
#: this many cubes; smaller ones go with the band (external flow keeps only the largest)
MIN_ISLAND_CUBES = 64
#: INT-tmp23 (placeholder id), THE PASSAGE HAS ROOM: cubes stand only where the passage is wide enough for the layer
#: stack on both walls, the band on both (BAND_FIRST_CELLS wall cells) and at least ROOM_CUBES cubes across
RULE_ROOM = "INT-tmp23"
ROOM_CUBES = 4


def internal_cubes_on(spec: Mapping) -> bool:
    """INT-tmp22: whether this internal run builds cubes (the switch, or the plan's own "internal_cubes")."""
    v = spec.get("internal_cubes")
    return bool(INTERNAL_CUBES if v is None else v)


def room_needed(stack_m: float, wall_m: float, n: int = ROOM_CUBES) -> float:
    """INT-tmp23: the narrowest passage (metres) that holds cubes: the stack and the band on both walls and n cubes of
    the wall cell across."""
    w = float(wall_m)
    return 2.0 * (float(stack_m) + BAND_FIRST_CELLS * w) + int(n) * w


def passage_room(width_m: float, stack_m: float, wall_m: float, n: int = ROOM_CUBES) -> bool:
    """INT-tmp23: whether a passage `width_m` across has room for cubes (room_needed)."""
    return float(width_m) >= room_needed(stack_m, wall_m, n) * (1.0 - 1e-9)


def room_seed_distance(stack_m: float, wall_m: float, n: int = ROOM_CUBES) -> float:
    """INT-tmp23: a cube whose centre is at least this far from the wall stands in a passage with room: the middle
    cubes of a passage just room_needed wide sit half a cube off its middle."""
    return 0.5 * room_needed(stack_m, wall_m, n) - 0.5 * float(wall_m)


def narrow_words(widths_mm: Sequence[float], need_mm: float, *, none_wide: bool = False) -> str:
    """INT-tmp23: the plain words for the passages too narrow for cubes, from their widths (mm; the narrowest and the
    widest of them are said) - "" when there are none. `none_wide`: no passage has room (the widest is said)."""
    w = sorted(float(x) for x in widths_mm if x is not None and float(x) > 0)
    need = f"cubes need {need_mm:.3g} mm: the wall layers on both sides and {ROOM_CUBES} cubes across"
    if none_wide:
        widest = f"the widest passage is {w[-1]:.3g} mm" if w else "no passage is wide enough"
        return f"No cubes in this mesh: {widest}, too narrow ({need}); tetrahedra fill it"
    if not w:
        return ""
    if w[-1] <= 1.05 * w[0]:
        return f"No cubes here: passage {w[-1]:.3g} mm is too narrow ({need}); tetrahedra fill it"
    return f"No cubes in the passages {w[0]:.3g}-{w[-1]:.3g} mm across: too narrow ({need}); tetrahedra fill them"


def choose_inside(spec: Mapping, widest_m: float | None) -> tuple[bool, str]:
    """INT-tmp22 + 23: (cubes or not, why in plain words when not) for an internal flow: never with no layer stack
    planned, never when even the widest passage (`widest_m`, the plan's passage reading; None: not read) has no room."""
    from meshpipeline.engines.bodyfit import plan as P
    wall = float(spec.get("wall_m") or 0.0)
    if wall <= 0 or int(spec.get("layers") or 0) <= 0:
        return False, "no wall layers are planned here, so tetrahedra fill the passages"
    if widest_m is not None and float(widest_m) > 0:
        stack = P.stack_height(float(spec["first_m"]), float(spec.get("layer_growth") or 1.2), int(spec["layers"]))
        if not passage_room(float(widest_m), stack, wall):
            return False, narrow_words([float(widest_m) * 1e3], room_needed(stack, wall) * 1e3, none_wide=True)
    return True, ""


def inside_box(lo: Sequence[float], hi: Sequence[float], cube_m: float) -> tuple[list[float], list[float], list[int]]:
    """INT-tmp22: the core's box round the fluid's bounds: one coarsest cube of margin on every side, each side a whole
    number of coarsest cubes (lo, hi, counts)."""
    c = float(cube_m)
    lo2 = [float(a) - c for a in lo]
    n = [max(1, int(math.ceil((float(b) - float(a)) / c + 2.0 - 1e-9))) for a, b in zip(lo, hi, strict=True)]
    return lo2, [a + k * c for a, k in zip(lo2, n, strict=True)], n


def inside_point(p: Sequence[float], lo: Sequence[float], finest_m: float) -> list[float]:
    """INT-tmp22: the point inside the fluid as snappyHexMesh takes it - off every face of the finest cubes (a point on a
    face is refused): an axis within a thousandth of a finest cube of a face plane is moved a hundredth of one."""
    out = []
    f = float(finest_m)
    for a, b in zip(p, lo, strict=True):
        t = (float(a) - float(b)) / f
        out.append(float(a) + (0.01 * f if abs(t - round(t)) < 1e-3 else 0.0))
    return out


def near_tie(cubes: Mapping, tets: Mapping) -> bool:
    """LAD-cfd-24: whether the tetrahedra's mesh is no more than a near tie with the cubes' (the cubes are kept).
    Each record: {fatal, failed_checks, severe_non_ortho_faces, layer_area_full_pct}."""
    if cubes.get("fatal") and not tets.get("fatal"):
        return False
    if int(cubes.get("failed_checks") or 0) > int(tets.get("failed_checks") or 0):
        return False
    sc, st = int(cubes.get("severe_non_ortho_faces") or 0), int(tets.get("severe_non_ortho_faces") or 0)
    if sc > st + max(NEAR_SEVERE_ABS, NEAR_SEVERE_REL * st):
        return False
    fc, ft = cubes.get("layer_area_full_pct"), tets.get("layer_area_full_pct")
    return not (fc is not None and ft is not None and float(fc) < float(ft) - NEAR_COVER_PCT)


def _oq(r: Mapping):
    q = r.get("fill_min_orthogonal_quality")
    return r.get("min_orthogonal_quality") if q is None else q


def under_floor(r: Mapping) -> bool:
    """A mesh record whose smallest orthogonal quality in the fill (the band and the cubes; a sliver inside the layers
    is the same with either filler) was measured and is under the floor."""
    q = _oq(r)
    return q is not None and float(q) < OQ_FLOOR


def slivers_lose(cubes: Mapping, tets: Mapping) -> bool:
    """LAD-cfd-24: the cubes' mesh has cells under the orthogonal-quality floor (slivers where the band meets the
    join) and the tetrahedra's has none, no broken cell and no more missed checks: the tetrahedra replace it."""
    return (under_floor(cubes) and _oq(tets) is not None and not under_floor(tets)
            and not tets.get("fatal") and int(tets.get("failed_checks") or 0) <= int(cubes.get("failed_checks") or 0))


#: LAD-cfd-24: a flagged place is the fill's (the band or the cubes) when it is at least this share of the planned
#: stack from the wall - the layer top's own faces count as the fill's, as the band's tetrahedra stand on them
FILL_FROM_STACK = 0.9


def in_fill(dist_m, stack_m):
    """Which flagged places (their distance from the wall, metres) lie in the fill rather than inside the layers.
    `stack_m`: one height, or one per place (LAD-cfd-tmp37: the local stack under it)."""
    import numpy as np
    return np.asarray(dist_m, float) >= FILL_FROM_STACK * np.asarray(stack_m, float)


def fill_may_cause(entry: Mapping, route: str, fill_places: bool | None) -> bool:
    """LAD-cfd-24: whether the cube mesh's miss is one the band or the cubes could cause, so building the same route
    with tetrahedra could help. `fill_places`: whether checkMesh flagged a place in the fill (None: no place was
    read). Slivers under the orthogonal-quality floor are the band's; a missed check is the fill's unless every
    flagged place is inside the layers; a stack kept on too little of the wall is the fill's only on route B, whose
    layers snappyHexMesh grows on the band (the other routes' layers are the same with either filler)."""
    if under_floor(entry):
        return True
    missed = (not entry.get("mesh_ok") or bool(entry.get("fatal"))
              or int(entry.get("severe_non_ortho_faces") or 0) > 0)
    if missed:
        return fill_places is not False
    return route == "B"


def _hex_share(filler: Mapping) -> float | None:
    """CFDREQ-908: the cubes' share of the delivered cells (%), from the filler record's counts; None when not counted."""
    ct = filler.get("cell_types") if isinstance(filler.get("cell_types"), Mapping) else None
    if not ct:
        return None
    tot = sum(float(v or 0) for v in ct.values())
    return 100.0 * float(ct.get("hexahedra") or 0) / tot if tot > 0 else None


def filler_words(filler: Mapping | None) -> str:
    """The one line the user reads about how the air was filled ("" when nothing was recorded). CFDREQ-908: the cubes
    are named as filling the air only when they are a real share of the cells (cell_census.CUBES_SHARE_MIN)."""
    if not filler:
        return ""
    why = str(filler.get("why") or "")
    if filler.get("inside"):
        return _inside_words(filler, why)
    if why == WHY_CUBES:
        from meshpipeline.engines import cell_census as CC
        share = _hex_share(filler)
        ct = filler.get("cell_types") if isinstance(filler.get("cell_types"), Mapping) else None
        vp = filler.get("volume_pct")
        vh = float(vp.get("hexahedra") or 0.0) if isinstance(vp, Mapping) else 0.0
        if share and vh > 0:
            # LAD-cfd-tmp23: the share of the volume first (by count the band's many small cells hide the core)
            return (f"Cubes fill {vh:.0f}% of the mesh's volume ({share:.0f}% of its cells); the wall's layer prisms "
                    "and a band of tetrahedra round them fill the rest"
                    + (f" ({_cells(filler['cells'])} cells)" if filler.get("cells") else "") + ".")
        # LAD-cfd-tmp3: the cubes are said to fill the air only when they are a cube core (a share of the fill)
        if share is not None and ct and not CC.has_cube_core(CC.census(dict(ct)), vp if isinstance(vp, Mapping) else None):
            return (f"Cubes fill only the air far from the body ({share:.0f}% of the cells); the rest are the wall's "
                    "layer prisms and the tetrahedra round them"
                    + (f" ({_cells(filler['cells'])} cells)" if filler.get("cells") else "") + ".")
        return ("The air away from the body is filled with cubes, with a thin band of tetrahedra over the layers"
                + (f" ({_cells(filler['cells'])} cells)" if filler.get("cells") else "") + ".")
    said = str(filler.get("words") or "").strip()
    if why == WHY_STOP:
        # CFDREQ-908: never silent - the cubes were planned and are not there this time
        said = said.removesuffix(", so plain tetrahedra fill the air").rstrip(".")
        return ("The cube fill could not be built this time (" + (said or "the cube fill could not be built for this part")
                + "), so tetrahedra fill the air: this mesh has no cubes.")
    if why == WHY_WORSE:
        return ("Plain tetrahedra fill the air: the mesh with cubes missed a check, and the same mesh with "
                "tetrahedra came out clearly better.")
    if why == WHY_RULE:
        return "Plain tetrahedra fill the air: " + (said or "the cube fill does not suit this part") + "."
    return ""


def _inside_words(filler: Mapping, why: str) -> str:
    """INT-tmp22 + 23: the fill sentence of an internal flow - the cubes in the wide passages, where the passages were
    too narrow for them (with their widths), or why tetrahedra fill every passage."""
    said = str(filler.get("words") or "").strip().rstrip(".")
    room = str(filler.get("room_words") or "").strip().rstrip(".")
    cells = f" ({_cells(filler['cells'])} cells)" if filler.get("cells") else ""
    if why == WHY_CUBES:
        # the cubes by count (the join's seven-face cubes with them) and by volume, when the run measured them
        share = filler.get("cube_count_pct")
        share = _hex_share(filler) if share is None else float(share)
        vol = filler.get("cube_volume_pct")
        bits = ([f"{share:.0f}% of the cells"] if share is not None else []) + (
            [f"{float(vol):.0f}% of the volume"] if vol is not None else [])
        lead = ("Cubes fill the middle of the wide passages" + (f" ({', '.join(bits)})" if bits else "")
                + ", with a thin band of tetrahedra over the wall layers" + cells + ".")
        return lead + (f" {room}." if room else "")
    if why == WHY_STOP:
        return (f"The cube fill could not be built this time ({said or 'the cube fill could not be built'}), so "
                "tetrahedra fill the passages: this mesh has no cubes.")
    if why == WHY_WORSE:
        return ("Tetrahedra fill the passages: the mesh with cubes missed a check, and the same mesh with tetrahedra "
                "came out clearly better.")
    if why == WHY_RULE:
        return (said[0].upper() + said[1:] + ".") if said else "Tetrahedra fill the passages."
    return ""


#: LAD-cfd-tmp68, THE CUBE CUTTING IS PLANNED FROM COUNTS: its seconds are planned before it starts from the cubes the
#: plan makes (estimate_cubes) and the wall's triangles at fixed rates (fit over 118 castellations of the batch_001
#: sweep on 4-12 ranks: seconds = 1 + 52.5 per million cubes + 54.4 per million wall triangles; measured / planned
#: 0.48-1.38 for 9 in 10, 3.5 at worst). The clock is only a safety stop: past CAST_CAP_FACTOR times the plan (never
#: under CAST_CAP_FLOOR_S) the cube fill takes its next planned step - plain tetrahedra for the air on every route,
#: with the time still left - and says so; it never takes the whole run's time. The cube count is planned low (the
#: same logs, the wall's area taken from its triangle count and median edge: planned / made 0.17-1.29, 0.49 at the
#: median), so the factor is wide; none of the 185 castellations in those logs came near the stop
RULE_CAST_PLAN = "LAD-cfd-tmp68"
CAST_FIXED_S = 1.0
CAST_S_PER_MCUBE = 52.5
CAST_S_PER_MTRI = 54.4
CAST_CAP_FACTOR = 8.0
#: OFF since 5 Dec (the owner: no time limit ends or refuses a step that is still making progress): the plan is kept
#: and recorded as information; the stop returns only as a progress check (stalled or hopelessly crawling)
CAST_CAP_ON = False
CAST_CAP_FLOOR_S = 300.0


def shell_volume(area_m2: float, r_m: float, box_m3: float) -> float:
    """The air within `r_m` of a wall of `area_m2` (its sheet plus the round of a ball at its ends: area x r +
    4/3 pi r^3), never over the box."""
    r = max(0.0, float(r_m))
    return min(float(box_m3), float(area_m2) * r + 4.0 / 3.0 * math.pi * r ** 3)


def estimate_cubes(spec: Mapping, core: Mapping, area_m2: float, class_area_m2: Mapping | None = None) -> int:
    """LAD-cfd-tmp68: the cubes the castellation makes for this plan, counted from its own sizes: each refinement
    level's shell round the wall (distance_levels, finest first) over its cube's volume, the finer cubes round the
    finer triangles (fine_classes, by their own area), the wake box at its level and the coarse block past them."""
    lo, hi = spec["domain_min"], spec["domain_max"]
    box = 1.0
    for a, b in zip(lo, hi, strict=True):
        box *= max(float(b) - float(a), 0.0)
    cmax = float(core["cube_max_m"])
    # each level reaches its distance plus the octree's own buffer of `between` of its cubes past it
    nb = float(BETWEEN if core.get("between") is None else core["between"])
    shells = sorted(((float(r) + nb * cmax / 2 ** int(k), int(k)) for r, k in core.get("distance_levels") or []),
                    key=lambda x: x[0])
    total, inner = 0.0, 0.0
    for r, k in shells:
        v = shell_volume(area_m2, r, box)
        total += max(v - inner, 0.0) / (cmax / 2 ** k) ** 3
        inner = max(inner, v)
    wl = int(core.get("wake_level") or 0)
    wake = 0.0
    if wl > 0 and spec.get("wake_min") and spec.get("wake_max"):
        wake = 1.0
        for a, b in zip(spec["wake_min"], spec["wake_max"], strict=True):
            wake *= max(float(b) - float(a), 0.0)
        wake = max(min(wake, box) - inner, 0.0)
        total += wake / (cmax / 2 ** wl) ** 3
    total += max(box - inner - wake, 0.0) / cmax ** 3
    for cls, lv in (core.get("fine_classes") or {}).items():
        a_k = float((class_area_m2 or {}).get(int(cls), 0.0))
        last = 0.0
        for r, k in sorted(((float(r) + nb * cmax / 2 ** int(k), int(k)) for r, k in lv), key=lambda x: x[0]):
            v = shell_volume(a_k, r, box)
            total += max(v - last, 0.0) / (cmax / 2 ** k) ** 3 * (1.0 - 0.125)    # the coarser cubes they replace
            last = max(last, v)
    return int(round(total))


def castellate_plan(cubes: int, wall_triangles: int) -> dict:
    """LAD-cfd-tmp68: the cube cutting's planned seconds and its safety stop, from counts at fixed rates only."""
    s = CAST_FIXED_S + CAST_S_PER_MCUBE * float(cubes) / 1e6 + CAST_S_PER_MTRI * float(wall_triangles) / 1e6
    return {"rule": RULE_CAST_PLAN, "cubes_planned": int(cubes), "wall_triangles": int(wall_triangles),
            "planned_s": round(s, 1), "cap_s": round(max(CAST_CAP_FLOOR_S, CAST_CAP_FACTOR * s), 1)}


def _cells(n) -> str:
    n = float(n)
    return f"{n / 1e6:.2g} million" if n >= 1e6 else f"{int(round(n / 1000.0))} thousand"


__all__ = ["BOX_PATCH", "INTERNAL_CUBES", "MIN_ISLAND_CUBES", "ROOM_CUBES", "RULE_INSIDE", "RULE_ROOM",
           "choose_inside", "inside_box", "inside_point", "internal_cubes_on", "narrow_words", "passage_room",
           "room_needed", "room_seed_distance",
           "BAND_FIRST_CELLS", "BAND_HEIGHT_FLOOR", "BAND_MEDIAL_RATIO", "BAND_SLIP_ANGLE", "FILL_FROM_STACK", "FINER_LEVELS_MAX", "FIRST_CELL_PER_SIZE", "JOIN_REACH", "L3_FLOOR", "CORE_DIR", "CUBES", "JOIN_BAND", "JOIN_CORE", "JOIN_FILE", "OQ_FLOOR", "PIN_SHARE",
           "RULE_BAND", "RULE_BUILD", "RULE_CHOICE", "RULE_LOCAL_CUT", "RULE_SURFACE", "SPEC_KEY", "TETS",
           "TOP_MIN_SHARE", "BAND_GRADE_CELLS", "LOCAL_STACK_NODES", "local_stack",
           "band_grade_mm", "block_counts", "choose", "class_levels", "cut_cells", "cut_distance", "distance_levels",
           "join_level", "join_size", "size_class", "RULE_CAST_PLAN", "castellate_plan", "estimate_cubes",
           "shell_volume",
           "fill_may_cause", "filler_words", "in_fill", "last_layer", "levels", "near_tie", "plan_core", "slivers_lose", "top_size", "under_floor",
           "wake_level"]
