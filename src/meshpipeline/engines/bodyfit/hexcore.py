# Responsibility: Say, by rule, whether the CAD-fitted mesh fills the open air with cubes (the hex core) or with plain tetrahedra, and size the cubes: the finest and coarsest cube, how far out each size reaches, the wake's cubes, where the cubes stop short of the body - and the plain words for each outcome.
# Owns: the hex-core rules (LAD-cfd-21 the build's sizes, LAD-cfd-22 the choice and the fallback), the core plan stored in the spec under SPEC_KEY, the filler's words.
# Boundaries: pure - numbers in, numbers out; it runs no mesher and reads no file. The core is built by engines/bodyfit/hexcore_block.py, the thin band of tetrahedra by engines/bodyfit/hexcore_band.py.
# Collaborates with: engines/bodyfit/runner.py (asks for the choice once a wall surface exists), engines/bodyfit/plan.py (the wall cell, growth, far and wake cells, the layer stack).
"""THE HEX CORE, IN RULES.

LAD-cfd-21  CUBES FILL THE OPEN AIR, A THIN BAND OF TETRAHEDRA JOINS THEM TO THE LAYERS. The wall
            surface and the layer ladder are the CAD-fitted route's own. The air is an octree of cubes
            in the plan's own far-field box: the finest cube is the wall cell (not the wall
            triangles' median edge: where they are much finer than the wall cell that more than
            doubled the cells and the cube-size jumps), the coarsest the largest power-of-two step of it no longer
            than the far cell (a largest cell the user typed holds);
            each cube size reaches out to where the tetrahedral fill's cell (wall cell + growth x
            distance) is twice its edge, so a cube is never coarser than the tetrahedra it replaces;
            at most BETWEEN cubes of one size before the next; the near wake keeps the cubes no larger
            than the plan's wake cell. Every cube within the layer stack plus one wall cell of the body
            is taken out, then every cube that leaves the cut surface pinched (an edge or a corner shared
            by faces that do not form one sheet), and stray islands of cubes. Each square face of the
            stepped join is split into two triangles in its own plane (the cube keeps its shape, as a
            seven-face cell), and gmsh fills the band between the layer top and the join with
            tetrahedra; the band and the cubes are stitched face to face.
LAD-cfd-22  THE CUBES ARE CHOSEN BY RULE AND NEVER MAKE A PART WORSE THAN THE TETRAHEDRA. They are used
            unless the box has a face that is not open far field (a ground, a symmetry plane), or the
            cells barely grow into the air (a far cell under MIN_GROWTH_STEPS wall cells: cubes save
            nothing). Per layer route: a hex-core step that stops gives the same route with plain
            tetrahedra at once. Once the pick is made, a delivered cube mesh that passes every check
            is kept; one that misses a check is weighed once against the same route built with
            tetrahedra, and the tetrahedra win only when they are better by LAD-cfd-17's order AND
            not a near tie (a near tie: no broken cell the tetrahedra avoid, no more missed checks,
            faces past 70 degrees no more than NEAR_SEVERE_ABS or NEAR_SEVERE_REL above theirs, the
            full stack on no less than NEAR_COVER_PCT points under theirs) - a near tie keeps the
            cubes. The core is built once per run and every route fills with it; a core that cannot
            be built gives tetrahedra for the whole run. The record says which filler was delivered
            and why.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

RULE_BUILD = "LAD-cfd-21"
RULE_CHOICE = "LAD-cfd-22"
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

#: LAD-cfd-21
BETWEEN = 3
#: a cube size reaches out to where the tetrahedral fill's cell is REACH_FACTOR times its edge
REACH_FACTOR = 2.0
#: the band between the layer top and the cubes, in wall cells
BAND_WALL_CELLS = 1.0
#: route B: a band join point snappyHexMesh's layer shrink slid is put back on the cubes' own point when it moved
#: less than this share of the finest cube (the join's points are at least that far apart)
PIN_SHARE = 0.25
#: a cube is cut when its centre is nearer the body than the cut distance plus this share of its edge (half
#: its diagonal: the whole cube is then clear of the cut distance)
HALF_DIAGONAL = 0.866
MAX_LEVELS = 10
#: LAD-cfd-22: the far cell must be at least this many wall cells for the cubes to save anything
MIN_GROWTH_STEPS = 4.0
#: LAD-cfd-22's near tie: the cube mesh's faces past 70 degrees may exceed the tetrahedra's by this many, or this
#: share of theirs, and its full-stack cover may be this many points under theirs
NEAR_SEVERE_ABS = 5
NEAR_SEVERE_REL = 0.1
NEAR_COVER_PCT = 1.0
#: LAD-cfd-22: the orthogonal-quality floor (Fluent's: a cell under it is unusable); cubes with cells under it lose
#: to tetrahedra without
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


def distance_levels(wall_m: float, growth_rate: float, n_levels: int) -> list[tuple[float, int]]:
    """(distance from the wall in metres, refinement level) pairs, finest first: level k (cube edge wall x
    2^(n-k)) reaches to where the tetrahedral fill's cell (wall + rate x distance) is REACH_FACTOR times that
    edge."""
    out = []
    w, g = float(wall_m), float(growth_rate)
    for k in range(n_levels, 0, -1):
        edge = w * 2 ** (n_levels - k)
        r = max((REACH_FACTOR * edge - w) / g, 0.0) if g > 0 else 0.0
        out.append((r, k))
    return out


def wake_level(cube_max_m: float, wake_m: float, n_levels: int) -> int:
    """The refinement level whose cube is no larger than the plan's wake cell (0 when the coarsest already is)."""
    if wake_m <= 0 or cube_max_m <= wake_m:
        return 0
    return int(min(n_levels, math.ceil(math.log2(float(cube_max_m) / float(wake_m)) - 1e-9)))


def cut_distance(stack_m: float, wall_m: float) -> float:
    """Where the cubes stop: the layer stack's height plus the band (BAND_WALL_CELLS wall cells)."""
    return float(stack_m) + BAND_WALL_CELLS * float(wall_m)


def cut_cells(dist_m, edge_m, stack_m: float, wall_m: float):
    """The cubes the cut takes out: those whose centre is within the cut distance plus half their diagonal of the
    body (numpy arrays of centre distance and edge, one per cube)."""
    import numpy as np
    return np.asarray(dist_m, float) < cut_distance(stack_m, wall_m) + HALF_DIAGONAL * np.asarray(edge_m, float)


def plan_core(spec: Mapping) -> dict:
    """LAD-cfd-21: the core's numbers for this plan (metres); the finest cube is the plan's wall cell."""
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
    plan_wall = float(spec["wall_m"])
    return {"rule": RULE_BUILD, "levels": n, "cube_min_m": wall, "cube_max_m": cube_max, "block_counts": counts,
            "distance_levels": distance_levels(wall, float(spec.get("growth_rate") or P.GROWTH_RATE), n),
            "wake_level": wake, "stack_m": stack, "cut_m": cut_distance(stack, plan_wall), "between": BETWEEN}


def choose(spec: Mapping, patch_kinds: Sequence[str] = ()) -> tuple[bool, str]:
    """LAD-cfd-22: (cubes or not, why in plain words when not). `patch_kinds` are the kinds the box's faces carry
    (empty: the CAD-fitted box, which is all open far field)."""
    if spec.get("ground"):
        # the cubes' box and join are built for a body in open air; a body on the ground (LAD-cfd-20) keeps its tetrahedra
        return False, "the body stands on the ground, which the cube fill does not build yet, so plain tetrahedra fill the air"
    odd = sorted({str(k) for k in patch_kinds if str(k) not in OPEN_KINDS})
    if odd:
        return False, (f"the box has a {' and a '.join(odd)} face, which the cube fill does not build yet, so plain "
                       "tetrahedra fill the air")
    wall, far = float(spec.get("wall_m") or 0.0), float(spec.get("far_m") or 0.0)
    if wall <= 0 or far < MIN_GROWTH_STEPS * wall:
        return False, ("the cells barely grow away from the body here, so cubes would save nothing and plain "
                       "tetrahedra fill the air")
    return True, ""


def near_tie(cubes: Mapping, tets: Mapping) -> bool:
    """LAD-cfd-22: whether the tetrahedra's mesh is no more than a near tie with the cubes' (the cubes are kept).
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


def under_floor(r: Mapping) -> bool:
    """A mesh record whose smallest orthogonal quality was measured and is under the floor."""
    q = r.get("min_orthogonal_quality")
    return q is not None and float(q) < OQ_FLOOR


def slivers_lose(cubes: Mapping, tets: Mapping) -> bool:
    """LAD-cfd-22: the cubes' mesh has cells under the orthogonal-quality floor (slivers where the band meets the
    join) and the tetrahedra's has none, no broken cell and no more missed checks: the tetrahedra replace it."""
    return (under_floor(cubes) and tets.get("min_orthogonal_quality") is not None and not under_floor(tets)
            and not tets.get("fatal") and int(tets.get("failed_checks") or 0) <= int(cubes.get("failed_checks") or 0))


def filler_words(filler: Mapping | None) -> str:
    """The one line the user reads about how the air was filled ("" when nothing was recorded)."""
    if not filler:
        return ""
    why = str(filler.get("why") or "")
    if why == WHY_CUBES:
        return ("The air away from the body is filled with cubes, with a thin band of tetrahedra over the layers"
                + (f" ({_cells(filler['cells'])} cells)" if filler.get("cells") else "") + ".")
    said = str(filler.get("words") or "").strip()
    if why == WHY_STOP:
        return "Plain tetrahedra fill the air: " + (said or "the cube fill could not be built for this part") + "."
    if why == WHY_WORSE:
        return ("Plain tetrahedra fill the air: the mesh with cubes missed a check, and the same mesh with "
                "tetrahedra came out clearly better.")
    if why == WHY_RULE:
        return "Plain tetrahedra fill the air: " + (said or "the cube fill does not suit this part") + "."
    return ""


def _cells(n) -> str:
    n = float(n)
    return f"{n / 1e6:.2g} million" if n >= 1e6 else f"{int(round(n / 1000.0))} thousand"


__all__ = ["BAND_WALL_CELLS", "CORE_DIR", "CUBES", "JOIN_BAND", "JOIN_CORE", "JOIN_FILE", "OQ_FLOOR", "PIN_SHARE",
           "RULE_BUILD", "RULE_CHOICE", "SPEC_KEY", "TETS", "block_counts", "choose", "cut_cells", "cut_distance", "distance_levels",
           "filler_words", "levels", "near_tie", "plan_core", "slivers_lose", "under_floor",
           "wake_level"]
