# Responsibility: Turn a closed CAD body in external flow into the body-fitted plan: the wall cell size, the growth into the air, the far-field and wake boxes, the prism-layer stack, the cell estimate - and say which route's mesh is delivered.
# Owns: the sizing rule (PLAN-cfd-9), the layer stack on this route (CFDREQ-55), the A-then-B pick (LAD-cfd-17), the plain words, bodyfit_spec.json.
# Boundaries: pure and deterministic - numbers in, numbers out; it reads and writes no mesh. The measuring is engines/bodyfit/staging.py's, the meshing engines/bodyfit/bodyfit_mesh.py's.
# Collaborates with: engines/bodyfit/driver.py (makes the plan), engines/bodyfit/runner.py (picks the route), engines/cfd_requirements.py (the user's asks and the flow conditions).
"""THE BODY-FITTED PLAN, in rules.

PLAN-cfd-9  THE WALL CELL FROM THE BODY, ITS THIN PARTS AND ITS CURVES. The wall triangles are
            D / WALL_DIVISIONS on a body whose largest extent is D (its size, never its length along
            the flow: a rotor is thin along the flow and wide across it, and sizing it on its 19 mm
            length gave 10.5 M cells in the lab), no wider than 1 / WIDTH_CELLS (4) times the body's
            narrowest width (the 5th percentile by area of the solid's thickness or a gap between
            its parts, measured on the staged surface; the thin parts' edges are finer by
            PLAN-cfd-10), and never under D / MIN_WALL_DIVISIONS.
            Curved faces get CURVATURE_POINTS triangles round a full circle; short CAD edges carry
            their own small size inward. Into the air the cells grow by GROWTH_RATE of the distance
            from the wall, to FAR_RULERS of the body's ruler at the far field; the near wake (the
            body's cross-section, WAKE_RULERS long behind it) keeps cells of the ruler over
            WAKE_CELLS_PER_RULER. THE PART DECIDES THE CELLS (founder, 30 Nov; RUN-18): no fixed aim of
            hex core's own - the plan is built to what the part needs up to the cells built without asking
            (settings CELL_BUILD_WITHOUT_ASKING, 20 M, held to the largest machine: cell_aim); a cell count the
            user typed wins. Only past that is the wall cell made coarser until the estimate fits, and the plan
            says so with the number the part needs. A plan over LONG_PLAN_MIN minutes of meshing (plan_minutes)
            says so in plain words before the run.
PLAN-cfd-10 THE WALL IS FINER AT THE BODY'S SHARP EDGES AND TIGHT CURVES (engines/bodyfit/edge_sizing).
            A CAD curve between two wall faces turning by more than 30 degrees gets a quarter of the
            wall cell (half the local thickness when thinner, never under an eighth), growing back at
            GROWTH_RATE and nothing past that reach (no spreading across faces). Curved faces get
            CURVATURE_POINTS (48) per turn. The wall refit never raises the smallest size past the
            finest edge cell. The estimate counts the edge bands (edge_triangles).
CFDREQ-55   THE LAYER STACK IS THE PRODUCT'S. The first layer is the one the user's notes or the flow
            conditions ask for (cfd_requirements.Ask.first_layer on the body's ruler, with the laminar
            and too-thick fallbacks every engine uses); the count and growth are theirs when they
            gave them, else the stack grows until its last layer is about STACK_TOP_REL of the wall
            cell (cfd_requirements.stack_count), or - on a laminar wall - fills its boundary layer
            (cfd_requirements.laminar_stack). With nothing asked: DEFAULT_LAYERS layers growing
            DEFAULT_GROWTH, the last one LAST_LAYER_REL of the wall cell. A stack whose last layer would stop under
            TOP_MIN_REL of the wall cell gets more layers (to MAX_LAYERS), then a faster growth (to MAX_GROWTH),
            never a stack deeper than MAX_STACK_REL wall cells.
LAD-cfd-17  ROUTE A, THEN ROUTE B, IN ONE ATTEMPT. A grows the layers with gmsh's own extrusion
            (fast, the whole wall covered, but nothing stops two layer tops meeting at a fin root or
            a knife edge); B fills the same wall with plain tetrahedra and lets snappyHexMesh add the
            layers, shrinking them where they would collide. A whose mesh passes every check is
            delivered and B is never run (every check passed, no face past 70 degrees of non-orthogonality, the full
            stack on at least half the wall).
            Otherwise B runs, and B passing every check that way is delivered.
            Otherwise the one with no broken cell that kept its full stack on STACK_KEPT_PCT of the wall, then
            the fewest failed checks, the fewest faces past 70 degrees, the more full-stack cover, is delivered with its checks said; neither without broken cells: nothing is
            delivered and the run moves on. THE COVER LEAD: among sound meshes with no missed check, one
            whose full-stack cover is COVER_LEAD_POINTS higher wins over a cleaner one while its faces past
            70 degrees stay at most SEVERE_SHARE_MAX of its faces; a missed check always loses to none.
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path

SPEC_FILE = "bodyfit_spec.json"
RULE_SIZE = "PLAN-cfd-9"
RULE_EDGES = "PLAN-cfd-10"
RULE_LAYERS = "CFDREQ-55"
RULE_ROUTES = "LAD-cfd-17"
RULE_A2 = "LAD-cfd-18"
RULE_GROUND = "LAD-cfd-20"
RULE_CLOCK = "LAD-cfd-21"

#: PLAN-cfd-9
WALL_DIVISIONS = 64.0
MIN_WALL_DIVISIONS = 400.0
#: the wall cell against the body's narrowest width: at most 4 times it (0.25 cells across). The thin parts' own
#: edges are finer still: PLAN-cfd-10's edge cell there is half the local thickness (edge_sizing.edge_size, floored
#: at the wall cell / 8 = width / 2), so the whole wall need not be that fine. At 0.5 (twice the width) a
#: 7-blade propeller's 0.054 mm blade edges made every wall cell 0.108 mm (about 13 M cells), and the edge test's
#: finer bands came on top (the wide test of 2 Dec: external parts x2.5 cells, heat sinks x4, rotors x3.9)
WIDTH_CELLS = 0.25
MIN_SIZE_DIVISIONS = 4000.0
#: PLAN-cfd-10: triangles round a full circle on curved faces (0.13 x the radius where that is under the wall cell:
#: leading edges, fillets). The wall cell caps every triangle, so big panels are untouched. Under the old 4 M aim the
#: lab wing's wall then passed its budget and the refit coarsened every curved detail (leading edge 0.06 -> 0.47 mm);
#: with the aim at what the part needs (cell_aim) and the refit stopped at the finest edge cell, the curves keep it
CURVATURE_POINTS = 48
GROWTH_RATE = 0.15
FAR_RULERS = 0.5
FAR_SPAN_DIVISIONS = 15.0
WAKE_RULERS = 2.0
WAKE_CELLS_PER_RULER = 32.0
#: how much coarser the wall cell may be made to keep the plan to its cells (cell_aim, or the user's count)
MAX_COARSEN = 4.0
#: CFDREQ-55, with nothing asked
DEFAULT_LAYERS = 5
DEFAULT_GROWTH = 1.2
LAST_LAYER_REL = 0.4
MAX_LAYERS = 15
#: the thinnest last layer against the wall triangle (CFDREQ-55): the first tetrahedron over the stack is about half the
#: triangle's size by volume, so 0.15 of the triangle is 0.3 of that cell (the CFD board's last-layer-to-core band
#: starts at 0.3; the lab's rotor and cylinder stacks stopped at 0.16-0.23 of it); and the fastest growth used to get there
TOP_MIN_REL = 0.15
#: ...and the deepest stack that bridge may make, in wall cells (a deeper one folds the tetrahedra on its top)
MAX_STACK_REL = 1.5
#: LAD-cfd-17: the full-stack share of the wall a route's mesh must keep to be weighed first - under half the wall is
#: the layer fault the engine record already counts against a mesher (engines/fitness.FAULT_LAYERS_PCT)
STACK_KEPT_PCT = 50.0
MAX_GROWTH = 1.3
#: CFDREQ-new2: a stack thickness asked is met within this share of it
TOTAL_MET_SHARE = 0.05

#: the cell estimate: a wall triangle of size h covers TRI_AREA_PER_H2 h^2 and carries its prisms; a regular
#: tetrahedron of edge s fills TET_VOLUME_PER_S3 s^3, and gmsh's fill makes about TETS_PER_VOLUME times as many
#: (calibrated on the lab bodies)
TRI_AREA_PER_H2 = 0.433
TET_VOLUME_PER_S3 = 0.118
TETS_PER_VOLUME = 0.4


def wall_size(extent_m: float, width_p5_m: float | None) -> tuple[float, str]:
    """PLAN-cfd-9: (the wall cell in metres, what set it)."""
    d = float(extent_m)
    h = d / WALL_DIVISIONS
    why = f"the body's size ({_mm(d)}) over {WALL_DIVISIONS:g}"
    if width_p5_m and width_p5_m > 0.0 and width_p5_m / WIDTH_CELLS < h:
        h = float(width_p5_m) / WIDTH_CELLS
        why = f"four times the body's narrowest width ({_mm(width_p5_m)}), its thin edges finer"
    floor = d / MIN_WALL_DIVISIONS
    if h < floor:
        h, why = floor, f"the body's size over {MIN_WALL_DIVISIONS:g} (its narrowest width asked for finer)"
    return h, why


def far_size(ruler_m: float, wall_m: float, span_m: float | None = None) -> float:
    """The far cell: FAR_RULERS of the ruler, or the box's largest span over FAR_SPAN_DIVISIONS when that is larger
    (the shared box is 30 rulers long; the cells grow to it from the body, as gmsh's external fill always has)."""
    far = FAR_RULERS * float(ruler_m)
    if span_m:
        far = max(far, float(span_m) / FAR_SPAN_DIVISIONS)
    return max(float(wall_m), far)


def wake_size(ruler_m: float, wall_m: float) -> float:
    return max(2.0 * float(wall_m), float(ruler_m) / WAKE_CELLS_PER_RULER)


def wake_box(body_min, body_max, axis: int, sign: int, ruler_m: float, dmin, dmax) -> tuple[list, list]:
    """The near wake: the body's cross-section grown by a tenth of the ruler, from the body's back to
    WAKE_RULERS rulers behind it, inside the domain."""
    lo = [float(v) for v in body_min]
    hi = [float(v) for v in body_max]
    pad = 0.1 * float(ruler_m)
    for j in range(3):
        if j != axis:
            lo[j] -= pad
            hi[j] += pad
    if sign > 0:
        lo[axis] = float(body_min[axis])
        hi[axis] = float(body_max[axis]) + WAKE_RULERS * float(ruler_m)
    else:
        hi[axis] = float(body_max[axis])
        lo[axis] = float(body_min[axis]) - WAKE_RULERS * float(ruler_m)
    lo = [max(a, float(b)) for a, b in zip(lo, dmin, strict=True)]
    hi = [min(a, float(b)) for a, b in zip(hi, dmax, strict=True)]
    return lo, hi


def estimate_cells(*, wall_area_m2: float, wall_m: float, layers: int, far_m: float, domain_min, domain_max,
                   wake_min, wake_max, wake_m: float, growth_rate: float = GROWTH_RATE, edge_m: float = 0.0,
                   curve_triangles: float = 0.0) -> int:
    """The planned cells: the prisms on the wall triangles; the tetrahedra of the graded fill, counted shell by
    shell round a sphere of the body's wetted area (cell h + rate x distance) out to the far cells, then the rest
    of the box at the far cell; and the near wake's box at its own cell. PLAN-cfd-10: `edge_m` metres of sharp edge
    add their finer bands' triangles (edge_triangles); PLAN-cfd-902: `curve_triangles` the curved faces' finer cells
    (edge_sizing.curve_extra_triangles) - both as the wall meshes them (FINE_WALL_FACTOR), each with its prisms and
    FILL_PER_FINE_TRIANGLE fill cells over it."""
    h, g, far = float(wall_m), float(growth_rate), max(float(far_m), float(wall_m))
    area = float(wall_area_m2)
    tris = area / (TRI_AREA_PER_H2 * h ** 2)
    r = math.sqrt(area / (4.0 * math.pi))
    d_far = (far - h) / g if g > 0 else 0.0
    steps = 400
    dd = d_far / steps if d_far > 0 else 0.0
    near = 0.0
    for k in range(steps):
        d = (k + 0.5) * dd
        near += 4.0 * math.pi * (r + d) ** 2 * dd / (TET_VOLUME_PER_S3 * (h + g * d) ** 3)
    box = 1.0
    for a, b in zip(domain_min, domain_max, strict=True):
        box *= max(0.0, float(b) - float(a))
    inside = 4.0 / 3.0 * math.pi * (r + d_far) ** 3
    rest = max(0.0, box - inside) / (TET_VOLUME_PER_S3 * far ** 3)
    wake_vol = 1.0
    for a, b in zip(wake_min, wake_max, strict=True):
        wake_vol *= max(0.0, float(b) - float(a))
    wake = wake_vol / (TET_VOLUME_PER_S3 * float(wake_m) ** 3)
    edge = fine_triangles(edge_m, h, curve_triangles, g) * (max(0, int(layers)) + FILL_PER_FINE_TRIANGLE)
    return int(tris * max(0, int(layers)) + TETS_PER_VOLUME * (near + rest + wake) + edge)


#: PLAN-cfd-902: the wall as gmsh meshes it against the count read off the staged triangles - the sharp edges' bands
#: and the curved faces' cells together, 1.54 / 1.33 / 1.27 times that count on the Windsor body, the notched body
#: and the car with wheels (lab, 3 Dec: 112,962 / 69,438 / 151,254 wall triangles built; at 1.4 the walls are read
#: at 0.92 / 1.04 / 1.09 of what was built); the plain wall cells read 1.13 times their count and are left as they are
FINE_WALL_FACTOR = 1.4
#: ...and the cells each such finer wall triangle brings besides its prisms: the fill's tetrahedra over it, graded back
#: to the plain wall's (the Windsor body's route P on the old wall: 4.1 tetrahedra per wall triangle past the plan)
FILL_PER_FINE_TRIANGLE = 4.0


def fine_triangles(edge_m: float, wall_m: float, curve_triangles: float = 0.0, growth_rate: float = GROWTH_RATE
                   ) -> float:
    """PLAN-cfd-10 + PLAN-cfd-902: the wall triangles past the plain wall cells - the sharp edges' bands and the curved
    faces' finer cells - as the wall meshes them."""
    return FINE_WALL_FACTOR * (edge_triangles(edge_m, wall_m, growth_rate) + max(0.0, float(curve_triangles)))


def edge_triangles(edge_m: float, wall_m: float, growth_rate: float = GROWTH_RATE) -> float:
    """PLAN-cfd-10: the wall triangles `edge_m` metres of sharp edge add over a wall of `wall_m` (its edge cells a
    quarter of the wall cell, growing back at the plan's rate)."""
    from meshpipeline.engines.bodyfit.edge_sizing import extra_triangles
    return extra_triangles(float(edge_m or 0.0), float(wall_m), float(growth_rate))


def default_stack(wall_m: float) -> tuple[int, float, float]:
    """CFDREQ-55 with nothing asked: (layers, first height, growth)."""
    n, g = DEFAULT_LAYERS, DEFAULT_GROWTH
    return n, LAST_LAYER_REL * float(wall_m) / g ** (n - 1), g


#: LAD-cfd-tmp11: the tallest first layer (a share of the wall cell) the layer builder holds on an even triangle of the
#: wall cell - prism_layers.FLAT_TOP x the triangle's width (the square root of its area, (sqrt(3) / 4) ** 0.5 of its
#: edge). The external plan sized a wall-function layer under cfd_requirements.FIRST_CAP_REL (0.6) of the wall cell; the
#: builder then cut it nearly everywhere (lab, 4 Dec: two vehicles planned one 3.3-3.6 mm layer on 5.5-9.7 mm cells,
#: built at a median 0.24 of it)
BUILDER_FIRST_REL = 0.45 * (3 ** 0.5 / 4) ** 0.5
RULE_HOLD = "LAD-cfd-tmp11"
#: on a wrapped wall the builder plans each column at most LOCAL_PLAN_MARGIN (prism_layers, CFDREQ-56) of its own hold
WRAPPED_HOLD_MARGIN = 0.9


def builder_first_rel(wrapped: bool) -> float:
    """LAD-cfd-tmp11: the tallest wall-function first layer the hex core's layer builder holds, as a share of the
    wall cell (BUILDER_FIRST_REL, x WRAPPED_HOLD_MARGIN on a wrapped wall)."""
    return BUILDER_FIRST_REL * (WRAPPED_HOLD_MARGIN if wrapped else 1.0)


def stack_height(first_m: float, growth: float, n: int) -> float:
    g = float(growth)
    return float(first_m) * n if g <= 1.0001 else float(first_m) * (g ** n - 1.0) / (g - 1.0)


def fit_top(first_m: float, wall_m: float, n: int, growth: float, top_rel: float) -> int:
    """CFDREQ-915: the layers, fewest first taken off the top, so the last layer is at most `top_rel` of the wall cell
    (never under one layer) - a stack the builder would lower whole keeps its first layer instead."""
    n = int(n)
    while n > 1 and float(first_m) * float(growth) ** (n - 1) > float(top_rel) * float(wall_m) * (1 + 1e-9):
        n -= 1
    return n


def jump_words(first_m: float, growth: float, n: int, wall_m: float) -> str:
    """CFDREQ-new12: A STACK ASKED BY ITS COUNT THAT STOPS FAR UNDER THE CELLS ON ITS TOP, SAID WITH THE NUMBERS. The
    count asked is kept (reach_core grows only our own stacks), so a stack whose last layer is under TOP_MIN_REL of
    the wall cell is told: its last layer, the cells next to it, the jump, and the layers that would close it. ""
    when the stack reaches the core."""
    g, n, h = float(growth), max(1, int(n)), float(wall_m)
    last = float(first_m) * g ** (n - 1)
    top = TOP_MIN_REL * h
    if first_m <= 0 or h <= 0 or last >= top:
        return ""
    # LAD-cfd-tmp5: the jump the result measures (layer_census.core_jump: the cell just above the last layer over the
    # last layer's height), foreseen: a cell over a wall triangle of the wall cell stands about FIRST_CELL_PER_SIZE of
    # it tall, whatever fills the air (the triangle's own size sets it, so only the stack can close the jump)
    from meshpipeline.engines.bodyfit.hexcore import FIRST_CELL_PER_SIZE
    over = FIRST_CELL_PER_SIZE * h
    out = (f"the last layer is about {_mm(last)} high and the cells just above it about {_mm(over)}, a jump of "
           f"about {over / last:.0f} times its height")
    k = 1 + math.ceil(math.log(top / float(first_m)) / math.log(g)) if g > 1.0001 else None
    if k is not None and k <= MAX_LAYERS:
        return out + f"; about {k} layers growing {g:.3g} would close it"
    return out + "; more layers, or a faster growth, would close it"


#: CFDREQ-new12: what the plan says of a count asked when the file is wrapped first (LAD-cfd-30)
WRAP_LAYERS_WORDS = ("your file is wrapped into one closed surface first, and where that surface's cells are too small "
                     "fewer layers fit; the result says how many were built")


def hold_first(ask, fit: dict, wall_m: float, hold_rel: float) -> dict:
    """LAD-cfd-tmp11: a wall-function fit whose first layer is taller than the layer builder holds on the wall cell
    (`hold_rel` of it) is planned at that height - still wall functions, its y+ said, and where that y+ falls under the
    wall-function range the advice for an all-y+ wall treatment (never a switch to a resolved wall, never a refusal).
    Any other fit unchanged. Called only when no first layer was typed (a typed one is the user's)."""
    from meshpipeline.engines import cfd_requirements as CR
    from meshpipeline.engines.layer_census import ALL_Y_PLUS_ADVICE, wall_functions_floor
    hold = float(hold_rel) * float(wall_m)
    if str(fit.get("treatment") or "") != "functions" or float(fit["first_m"]) <= hold * (1 + 1e-9):
        return fit
    how = ask.how or {}
    yp = CR.y_plus_of(hold, how, ask.y_plus) if how else float(fit["y_plus"]) * hold / float(fit["first_m"])
    why = f"the {_mm(wall_m)} cells at the wall hold a first layer no thicker than {_mm(hold)}"
    lo = wall_functions_floor()
    if yp < lo:
        why += f"; its first cell sits under the wall-function range (y+ {lo:g} and up): {ALL_Y_PLUS_ADVICE}"
    return {**fit, "first_m": hold, "y_plus": yp, "why": why, "held_by_builder": True, "rule_hold": RULE_HOLD}


def layer_plan(ask, wall_m: float, ruler_m: float, ruler_from: str, *, cap_rel: float | None = None,
               top_rel: float | None = None, wrapped: bool = False, hold_rel: float | None = None) -> dict:
    """CFDREQ-55: {layers, first_m, growth, treatment, words} for this wall cell. `ask` is the
    attempt's cfd_requirements.Ask, or None (nothing asked: the default stack). `top_rel`: the tallest last layer the
    caller's builder keeps, as a share of the wall cell (CFDREQ-915; internal route iP). `wrapped`: the file will be
    wrapped first (LAD-cfd-30) - a count asked is told that the wrap may cut it (CFDREQ-new12). `hold_rel`
    (LAD-cfd-tmp11): the tallest wall-function first layer the caller's builder holds, as a share of the wall cell
    (hold_first)."""
    if ask is None:
        n, first, g = default_stack(wall_m)
        return {"layers": n, "first_m": first, "growth": g, "treatment": "ours",
                "words": f"{n} layers growing {g:.3g}, the first {_mm(first)} high"}
    from meshpipeline.engines import cfd_requirements as CR
    g = float(ask.layer_growth) if ask.layer_growth is not None else DEFAULT_GROWTH
    if ask.layer_growth is not None:
        ask.done("layers:growth", f"each layer {g:g} times the one under it")
    if ask.n_layers is not None and int(ask.n_layers) == 0:
        ask.done("layers:count", "no boundary layers")
        for f in ("layers:first_height", "layers:total_thickness", "layers:growth", "layers:y_plus"):
            if ask.rid(f):
                ask.not_here(f, "no boundary layers are built on this mesh")
        return {"layers": 0, "first_m": 0.0, "growth": g, "treatment": "none", "words": "no boundary layers"}
    ask.length_m, ask.length_from = float(ruler_m), ruler_from
    first = ask.first_layer(length_m=float(ruler_m), length_from=ruler_from)
    n_ask = int(ask.n_layers) if ask.n_layers is not None else None
    treatment = "ours"
    fit = None
    if first is None:
        n, first, g0 = default_stack(wall_m)
        n = n_ask or n
        if ask.layer_growth is None:
            g = g0
        if ask.total_m is not None and float(ask.total_m) > 0:
            # CFDREQ-new2: a stack thickness asked with no first layer: the first layer that gives it, with the count
            # and growth asked (else ours) - it was never planned, always "nearest" at 4-30 times the ask
            first = float(ask.total_m) / stack_height(1.0, g, n)
    elif ask.fallback and ask.fallback.get("bl_delta_m"):
        n, first, _across = CR.laminar_stack(float(ask.fallback["bl_delta_m"]), float(wall_m), g, n_fixed=n_ask)
        treatment = "resolved"
    else:
        # INTERNAL (bodyfit-internal): cap_rel - the thickest first layer as a share of the wall cell, when the caller's
        # cells over the stack are not the wall cell (CFDREQ-60: tetrahedra 0.44 of a triangle high)
        fit = CR.wall_fit(ask, float(first), float(wall_m), **({"cap_rel": float(cap_rel)} if cap_rel else {}))
        if hold_rel and ask.first_m is None:
            fit = hold_first(ask, fit, float(wall_m), float(hold_rel))
        first = float(fit["first_m"])
        treatment = str(fit["treatment"])
        if ask.first_m is not None and ask.y_plus is None and (ask.regime or {}).get("treatment") in (
                "resolved", "functions"):
            # CFDREQ-new13: a typed first layer's wall is the one it makes at the flow's numbers, not the wall-function
            # stack wall_fit reads every first layer as (a 0.05 mm layer at y+ about 2 was planned "functions")
            treatment = str(ask.regime["treatment"])
        n = n_ask or CR.stack_count(first, float(wall_m), g)
    n = max(1, min(MAX_LAYERS, int(n)))
    if treatment != "none" and n_ask is None and ask.total_m is None:
        # (a stack thickness asked holds the stack: never grown on to reach the core)
        n, g = reach_core(float(first), float(wall_m), n, g, growth_fixed=ask.layer_growth is not None)
        if top_rel:
            n = fit_top(float(first), float(wall_m), n, g, float(top_rel))
    rid = ask.rid("layers:y_plus") if fit is not None else None
    if fit is not None and rid:
        # the y+ row says the stack as built: its count and growth after reach_core (said before it, the tee's row read
        # 10 layers growing 1.2 over the 15 growing 1.22 built)
        words = CR.wall_words(ask, fit, n, g)
        moved = CR.wall_moved(ask, fit)
        (ask.nearest if moved and not (fit.get("fallback") and not fit.get("said")) else ask.done)(
            rid, words, first_m=float(f"{first:.4g}"), layers=int(n), treatment=treatment)
    if n_ask is not None:
        said, facts = f"{n} prism layers on the body", {}
        if wrapped:
            said += f"; {WRAP_LAYERS_WORDS}"
        jump = jump_words(float(first), g, n, float(wall_m)) if treatment != "none" else ""
        if jump:
            # CFDREQ-new12: the step from the last layer into the core, said where the count is set and in the result
            said += f"; {jump}"
            facts["jump"] = jump
        ask.done("layers:count", said, **facts)
    if ask.first_m is not None:
        ask.done("layers:first_height", f"a first layer {_mm(first)} high")
    if ask.total_m is not None:
        tot = stack_height(first, g, n)
        (ask.done if abs(tot - float(ask.total_m)) <= TOTAL_MET_SHARE * float(ask.total_m) else ask.nearest)(
            "layers:total_thickness", f"the stack is {_mm(tot)} thick: {n} layers growing {g:.3g}, the first "
                                      f"{_mm(first)} high")
    return {"layers": n, "first_m": float(first), "growth": g, "treatment": treatment,
            "words": f"{n} layers growing {g:.3g}, the first {_mm(first)} high"}


def reach_core(first_m: float, wall_m: float, n: int, growth: float, *, growth_fixed: bool = False) -> tuple[int, float]:
    """CFDREQ-55: (layers, growth) so the last layer is at least TOP_MIN_REL of the wall cell - a stack that stops
    far under the first tetrahedron leaves a jump in cell size the solver feels (the CFD board's last-layer-to-core
    band, 0.3-1.2). More layers first, up to MAX_LAYERS; then a faster growth, up to MAX_GROWTH (never a growth the
    user set)."""
    top = TOP_MIN_REL * float(wall_m)
    most = MAX_STACK_REL * float(wall_m)
    g = float(growth)
    if first_m <= 0 or first_m * g ** (n - 1) >= top:
        return n, g
    while (n < MAX_LAYERS and first_m * g ** (n - 1) < top
           and stack_height(first_m, g, n + 1) <= most):
        n += 1
    if first_m * g ** (n - 1) < top and not growth_fixed and n > 1:
        g2 = min(MAX_GROWTH, (top / first_m) ** (1.0 / (n - 1)))
        while g2 > g and stack_height(first_m, g2, n) > most:
            g2 = max(g, g2 - 0.01)
        g = g2
    return n, g


def cell_aim() -> int:
    """PLAN-cfd-9 + RUN-18: the cells a hex core plan grows to with no question - the cells built without asking
    (settings CELL_BUILD_WITHOUT_ASKING, 20 M), held to what the largest machine carries. Hex core had its own fixed
    aim of 4 M (half the standard machine): on the 6-blade impeller of 1 Dec it made the wall cells 3.1 times
    coarser (1.74 to 5.47 mm) for a plan of 4.5 M."""
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines import cell_need as CN
    return int(min(CN.build_without_asking(), MM.ceiling_cells()))


def fit_budget(*, wall_m: float, budget: int, estimate, typed: bool = False) -> tuple[float, int, str]:
    """PLAN-cfd-9 over the cells: (wall cell, estimate, words) - the wall cell made coarser (at most MAX_COARSEN
    times) until `estimate(wall_m)` fits `budget` (cell_aim, or the user's count when `typed`). The words say what the
    part needs at the wall cell it asked for and what to type to have it."""
    h0 = float(wall_m)
    need = int(estimate(h0))
    h, est = h0, need
    while est > budget and h < MAX_COARSEN * h0:
        h *= 1.1
        est = int(estimate(h))
    words = ""
    if h > h0 * 1.0001:
        if typed:
            words = (f"the wall cells were made {h / h0:.2g} times coarser ({_mm(h0)} to {_mm(h)}) to keep the "
                     f"mesh near the {_cells(budget)} cells you asked for (at {_mm(h0)} it would be about "
                     f"{_cells(need)})")
        else:
            words = (f"the wall cells were made {h / h0:.2g} times coarser ({_mm(h0)} to {_mm(h)}): at {_mm(h0)} "
                     f"this part needs about {_cells(need)} cells, more than the {_cells(budget)} built without "
                     "asking; type a cell count or a wall size to have it finer")
    return h, est, words


#: CFDREQ-new4: the finest a typed count may make the wall cell against the rules' (the plan's other floors hold too)
MAX_REFINE = 20.0


def aim_wall(*, wall_m: float, target: int, estimate, h_min: float = 0.0) -> tuple[float, int, str, str]:
    """CFDREQ-new4: (wall cell, estimate, words, why) - the user's "about N" cells over the plan's: the wall cell (and
    with it the far and wake cells that follow it) made finer, by secant steps on log count against log size, until
    the estimate is N - never under `h_min` nor MAX_REFINE times finer. `why`: the plain reason when it stops short
    ('' when it reaches N). With a plan already at or over N it is returned as it is (fit_budget holds it)."""
    from meshpipeline.engines.bodyfit.internal_plan import aim_finer
    from meshpipeline.engines.mesh_requirements import COUNT_BAND
    h0 = float(wall_m)
    e0 = int(estimate(h0))
    if e0 >= int(target):
        return h0, e0, "", ""
    lo = max(1.0 / MAX_REFINE, float(h_min) / h0 if h_min > 0 else 0.0)
    if lo >= 1.0:
        return h0, e0, "", f"the smallest cell allowed ({_mm(h_min)}) stops the mesh at about {_cells(e0)}"
    s, est = aim_finer(lambda sc: int(estimate(h0 * sc)), int(target), e0, lo=lo)
    h = h0 * s
    words = (f"the wall cells were made {1.0 / s:.2g} times finer ({_mm(h0)} to {_mm(h)}) for the "
             f"{_cells(target)} cells you asked for")
    why = ""
    if est < (1.0 - COUNT_BAND) * int(target):
        why = (f"the smallest cell allowed ({_mm(h_min)}) stops the mesh at about {_cells(est)}" if h_min > 0
               and h <= h_min * 1.0001 else f"the finest wall cells we allow stop the mesh at about {_cells(est)}")
    return h, int(est), words, why


#: the minutes a plan's cells take to mesh on this route, roughly (cells per second end to end, every route and the
#: checks): the lab's 8-core runs of 2 Dec gave 5,600-6,200 (a car, 1.2 M cells in 198 s; a finned rocket, 2.1 M in
#: 381 s) - taken at half that for the standard machine and a big part's slower fill. The plan past which the user is
#: told before the run
PLAN_CELLS_PER_S = 3000.0
LONG_PLAN_MIN = 60.0


def plan_minutes(cells: float) -> float:
    """PLAN-cfd-9: roughly how many minutes meshing `cells` cells takes on this route."""
    return max(0.0, float(cells)) / PLAN_CELLS_PER_S / 60.0


def long_plan_words(cells: float) -> str:
    """The plain line before the run when the plan is over LONG_PLAN_MIN minutes of meshing, else ""."""
    m = plan_minutes(cells)
    if m <= LONG_PLAN_MIN:
        return ""
    from meshpipeline.engines import cell_need as CN
    return (f"This part needs about {_cells(cells)} cells for its size, thin parts and curves; meshing them takes "
            f"{CN.time_words(cells * CN.ROUGH_CELLS_PER_S / PLAN_CELLS_PER_S)}. Type a cell count or a coarser wall "
            "size if that is too long.")


def cell_ceiling(spec: Mapping | None = None) -> int:
    """LAD-cfd-17 amended (RUN-18): the most cells a delivered route's mesh may have - the cells built without asking
    (cell_aim), or the user's own count (the plan's budget) when that is larger."""
    return max(cell_aim(), int((spec or {}).get("budget") or 0))


def over_ceiling(r: Mapping | None) -> bool:
    """Whether a route's mesh came out past cell_ceiling (its record's `over_cell_ceiling`, set where it was checked)."""
    return bool(r and r.get("over_cell_ceiling"))


#: LAD-cfd-17 amended (rulebook 146): checkMesh flags that are no fault of a layered mesh - its layer cells are long by
#: design, and no CFD verdict limit reads aspect ratio (engines/checkmesh_validity). The lab NACA 0020 wing's route P
#: (286 faces past 70, full stack on 98.6% of the wall) missed only this flag and lost to a route with 6,590 faces past 70
NOT_A_MISS = ("aspect ratio",)


def missed_checks(r: Mapping | None) -> int:
    """The checkMesh checks a route's mesh missed, not counting the flags in NOT_A_MISS (by name, when the names are
    known; without names every failed check counts)."""
    n = int((r or {}).get("failed_checks") or 0)
    names = (r or {}).get("failed_check_names") or []
    if not n or not names:
        return n
    return max(0, n - sum(1 for x in names if any(w in str(x).lower() for w in NOT_A_MISS)))


def checks_pass(r: Mapping | None) -> bool:
    """checkMesh passed it, or it missed only flags in NOT_A_MISS."""
    return bool(r and (r.get("mesh_ok") or (int(r.get("failed_checks") or 0) and not missed_checks(r))))


def clean(r: Mapping | None) -> bool:
    """A route's mesh that passes every checkMesh check with no face past 70 degrees of non-orthogonality and kept
    its full layer stack on at least STACK_KEPT_PCT of the wall - and is within the cells built without asking."""
    return bool(r and checks_pass(r) and not r.get("fatal") and not int(r.get("severe_non_ortho_faces") or 0)
                and keeps_stack(r) and not over_ceiling(r))


def keeps_stack(r: Mapping) -> bool:
    """Whether a route's mesh kept the planned stack on the share of the wall the layer row needs (a record with no
    census - no layers planned - keeps it)."""
    full = r.get("layer_area_full_pct")
    return full is None or float(full) >= STACK_KEPT_PCT


#: LAD-cfd-17, the cover lead: among sound meshes with no missed check, one whose full-stack cover is this many points
#: higher wins over a cleaner one, as long as its faces past 70 degrees are at most SEVERE_SHARE_MAX of its faces.
#: From the 123-part run (routes A and B, 30 Nov; the 8 parts where both gave a sound mesh with no missed check):
#: the two differ by 3-9 points when both layers are alike (00033015: 97 vs 95; 00008241: 98 vs 93; 00047627: 93
#: vs 87; 00055908: 84 vs 75) and by 14-28 points when route B lost the stack at the sharp edges (00041362: 96 vs
#: 82; 00048098: 96 vs 74; 00071867: 97 vs 69) - the route P boards showed the same (tail plane 93 vs 66).
COVER_LEAD_POINTS = 10.0
#: ...and those three high-cover meshes had 49, 74 and 43 faces past 70 degrees: 1.9e-5 to 7.4e-5 of their faces
#: (2 faces a cell); meshes whose layers broke had 4.2e-3 (00047627 route A, 30,296 faces) and 4.7e-2 (00055908
#: route A, 65,716), and route B's low-cover meshes 2.3e-4 to 3.4e-4. 1 in 10,000 sits between the two groups.
SEVERE_SHARE_MAX = 1e-4
#: the routes in their order, and the plain name of each in the user's line
ROUTE_ORDER = ("A", "P", "P1", "A2", "B")
ROUTE_WORDS = {"A": "the layers grown on the wall",
               "P": "the layers built cell by cell", "P1": "the layers built cell by cell",
               "A2": "the layers thinned where they broke",
               "B": "the layers added after the fill"}


def severe_share(r: Mapping) -> float | None:
    """The faces past 70 degrees as a share of the mesh's faces (checkMesh's `faces:`); None when the face count is
    not known and some face is past 70."""
    s = int(r.get("severe_non_ortho_faces") or 0)
    if not s:
        return 0.0
    n = int(r.get("faces") or 0)
    return s / n if n > 0 else None


def _leads(r: Mapping) -> bool:
    """A mesh that may win on its layer cover: no missed check and few enough faces past 70 degrees."""
    sh = severe_share(r)
    return (not missed_checks(r) and r.get("layer_area_full_pct") is not None
            and sh is not None and sh <= SEVERE_SHARE_MAX)


def _ordered(cands: list[tuple[str, Mapping]]) -> list[tuple[str, Mapping]]:
    """LAD-cfd-17's order of the sound meshes (no broken cell; broken ones last): the ones that kept the full stack
    on STACK_KEPT_PCT of the wall first, then the fewest missed checks - a missed check always loses to none. Among
    the best of those with no missed check, a mesh whose full-stack cover is COVER_LEAD_POINTS or more under that of
    one with few faces past 70 degrees (_leads) is set behind. Then the clean one (no face past 70) in route order,
    then the fewest faces past 70, the more cover, the earlier route."""
    def pos(k: str) -> int:
        return ROUTE_ORDER.index(k) if k in ROUTE_ORDER else len(ROUTE_ORDER)

    def tier(r: Mapping) -> tuple:
        # a mesh past the cells built without asking ranks after every one within them (never delivered: pick)
        return (bool(r.get("fatal")), over_ceiling(r), not keeps_stack(r), missed_checks(r))

    def tail(kr: tuple[str, Mapping]) -> tuple:
        k, r = kr
        if clean(r):
            return (0, 0, 0.0, pos(k))
        return (1, int(r.get("severe_non_ortho_faces") or 0), -float(r.get("layer_area_full_pct") or 0.0), pos(k))

    out = sorted(cands, key=lambda kr: (tier(kr[1]), tail(kr)))
    if not out:
        return out
    best = [kr for kr in out if tier(kr[1]) == tier(out[0][1])]
    rest = out[len(best):]
    if not tier(best[0][1])[0] and not tier(best[0][1])[3]:
        tops = [float(r["layer_area_full_pct"]) for _, r in best if _leads(r)]
        if tops:
            line = max(tops) - COVER_LEAD_POINTS
            ahead = [kr for kr in best if kr[1].get("layer_area_full_pct") is None
                     or float(kr[1]["layer_area_full_pct"]) > line]
            best = ahead + [kr for kr in best if kr not in ahead]
    return best + rest


def better(r: Mapping, than: Mapping) -> bool:
    """Whether one route's mesh ranks strictly before another by LAD-cfd-17's order (a tie keeps the other)."""
    return _ordered([("1", than), ("0", r)])[0][0] == "0" and _ordered([("0", r), ("1", than)])[0][0] == "0"


def _plain(k: str) -> str:
    return ROUTE_WORDS.get(k, ROUTE_WORDS["P"] if k.startswith("P") else "the layers")


def pick(a: Mapping | None, b: Mapping | None, a2: Mapping | None = None,
         p: Mapping | None = None) -> tuple[str | None, str]:
    """LAD-cfd-17/18/19: which route's mesh is delivered - ("A" | "P" | "P1" | "A2" | "B" | None, why in plain
    words). Each record: {mesh_ok, fatal: [...], failed_checks, severe_non_ortho_faces, faces,
    layer_area_full_pct}; None when it was not run or gave no mesh (route P's record names "P" or "P1"). The first
    clean one in route order (A, P, A2, B) unless a sound one with no missed check kept the full stack on
    COVER_LEAD_POINTS more of the wall with at most SEVERE_SHARE_MAX of its faces past 70 degrees; else the best
    sound one (_ordered)."""
    pk = str((p or {}).get("route") or "P")
    cands = [(k, r) for k, r in (("A", a), (pk, p), ("A2", a2), ("B", b)) if r]
    ranked = _ordered(cands)
    if not ranked or ranked[0][1].get("fatal"):
        return None, "no method gave a mesh without broken cells"
    if over_ceiling(ranked[0][1]):
        # LAD-cfd-17 amended (RUN-18): every sound mesh came out past the cells built without asking - the best of
        # them is named (never a refusal); the runner coarsens the wall and builds again (runner.CEILING_RETRIES)
        k, r = ranked[0]
        return k, (f"{_plain(k)} came out at {_cells(int(r.get('cells') or 0))} cells, more than the cells built "
                   "without asking")
    k, r = ranked[0]
    if clean(r):
        if k == "A":
            return "A", "the layers grown on the wall passed every mesh check"
        if a is None and k in (pk, "B"):
            # route A gave no mesh or was not run (a body on the ground): no "did not pass" to tell
            return k, (("the layers were built cell by cell and stopped in steps where there is no room"
                        if k == pk else "the layers were added after the fill")
                       + "; that mesh passed every check")
        if k == pk:
            return pk, ("the layers grown on the wall did not pass every mesh check, so they were grown again by "
                        "the second method, which builds every layer cell itself and stops the layers in steps "
                        "where there is no room; that mesh passed every check")
        if k == "A2":
            return "A2", ("the layers grown on the wall broke in a few places, so they were made thinner there only "
                          "and kept in full everywhere else; that mesh passed every check")
        return "B", ("the layers grown on the wall did not pass every mesh check, so the layers were added "
                     "by the second method, which passed them all")
    full = float(r.get("layer_area_full_pct") or 0.0)
    s = int(r.get("severe_non_ortho_faces") or 0)
    beaten = [(kk, rr) for kk, rr in ranked[1:] if clean(rr)]
    if beaten and _leads(r):
        kk, rr = beaten[0]
        return k, (f"{_plain(k)} kept the full layer stack on {full:.0f}% of the wall, against "
                   f"{float(rr.get('layer_area_full_pct') or 0.0):.0f}% for {_plain(kk)}, which passed every check; "
                   f"it passed every check too, with {s} face{'s' if s != 1 else ''} past 70 degrees of "
                   "non-orthogonality (fewer than 1 in 10,000), so the mesh with more layers was delivered")
    n = missed_checks(r)
    bits = [f"{n} check{'s' if n != 1 else ''} missed"] if n else []
    if s:
        bits.append(f"{s} face{'s' if s != 1 else ''} past 70 degrees of non-orthogonality")
    if not keeps_stack(r):
        bits.append(f"its full layer stack on {full:.0f}% of the wall")
    return k, ("no method gave a mesh that passed every check; the one delivered has no broken cells"
               + (", " + " and ".join(bits) if bits else ""))


def no_layer_words(any_pct) -> str:
    """The plain line on the wall left without layers (the census's share with at least one layer), or nothing."""
    if any_pct is None:
        return ""
    bare = max(0.0, 100.0 - float(any_pct))
    if bare < 0.1:
        return ""
    said = f"{bare:.1f}" if bare < 10 else f"{bare:.0f}"
    return (f"The layers stop at the sharp edges and tight corners of your part: {said}% of the wall has no "
            "layers there.")


#: LAD-cfd-tmp39, A THIN STACK IS SAID AS A PROBLEM: a delivered mesh with at least half the asked layers on less than
#: THIN_WALL_SHARE of its wall says so in its outcome words as a problem to fix, with the count asked, the median built
#: and that share - not only as figures in the record (joined rerun, 5 Dec: eight external meshes were delivered with a
#: median of 0-4 layers built of 3-14 asked, and nothing in their words said so)
RULE_THIN = "LAD-cfd-tmp39"
THIN_WALL_SHARE = 50.0


def thin_layers_words(built) -> str:
    """LAD-cfd-tmp39: the problem sentence for a stack built thin (layer_census.built_layers' record), or ""."""
    if not isinstance(built, Mapping) or not built.get("asked"):
        return ""
    n = int(built["asked"])
    half = built.get("half_area_pct")
    tall = built.get("stack_half_height_pct")
    few = n >= 1 and half is not None and float(half) < THIN_WALL_SHARE
    # LAD-cfd-tmp40: the count kept on a stack far thinner than planned is a thin stack too
    low = tall is not None and float(tall) < THIN_WALL_SHARE and float(built.get("stack_planned_m") or 0.0) > 0
    if not few and not low:
        return ""
    bits = []
    if few:
        need = int(built.get("half_of_asked") or math.ceil(n / 2))
        med = built.get("median_built")
        bits.append(f"{n} layer{'s were' if n != 1 else ' was'} asked; only {float(half):.0f}% of the wall has at "
                    f"least {need}" + (f", and the middle value built is {int(med)}" if med is not None else ""))
    if low:
        bits.append(f"the layers were planned {_mm(float(built['stack_planned_m']))} deep; only {float(tall):.0f}% of "
                    f"the wall has at least half that, and the middle depth built is "
                    f"{_mm(float(built.get('stack_built_p50_m') or 0.0))}")
    text = "; ".join(bits)
    return ("Problem to fix: the wall layers came out thin on this mesh. " + text[0].upper() + text[1:]
            + ". The flow next to the wall will be less accurate where the layers are missing.")


def not_closed_words(loose_faces: int, open_edges: int, *, user_named: bool) -> str:
    """The plain refusal when the CAD is not one closed solid."""
    bits = []
    if loose_faces:
        bits.append(f"{loose_faces} loose face{'s' if loose_faces != 1 else ''}")
    if open_edges:
        bits.append(f"{open_edges} open edge{'s' if open_edges != 1 else ''}")
    has = f" (it has {' and '.join(bits)})" if bits else ""
    lead = f"Your file is not one closed solid{has}, so hex core cannot wrap it."
    if user_named:
        return lead + " Upload it as a closed solid, or pick another mesher."
    return lead + " The standard mesher builds this mesh instead."


def plan_words(plan: Mapping) -> str:
    # LAD-cfd-tmp3: "Hex core plan" only when the cubes are chosen for this plan (hexcore.choose); else what it builds
    from meshpipeline.engines import cell_census as CC
    from meshpipeline.engines.bodyfit import hexcore as HX
    # SETUP-tmp8: the line that says which way the flow was taken and how to change it, beside the size line
    flow = f". {plan['flow_words']}" if plan.get("flow_words") else ""
    if plan.get("ruler_flat") and plan.get("ruler_words"):
        # PLAN-cfd-new2: a body flat across the flow is measured across it, and the plan says so
        flow += f". The far field is measured in {plan['ruler_words']}"
    return (f"{CC.plan_lead(HX.choose(plan)[0])}: wall cells {_mm(plan['wall_m'])} ({plan.get('wall_why')}), growing into the air "
            f"to {_mm(plan['far_m'])}; {plan.get('layer_words')}; about {_cells(plan['estimated_cells'])} cells{flow}")


def design_facts(plan: Mapping) -> list[tuple[str, str]]:
    """THE DESIGN'S FACTS the run box shows on every route (owner, 6 Dec): the element type and the base size, from the
    plan as it stands - (label, words) rows for contracts/mesh_design. Words only: nothing here changes the mesh."""
    from meshpipeline.contracts.narration import length_words as L
    out: list[tuple[str, str]] = [("Element", "Hexahedral cells: a cube core, with wall layers on every wall.")]
    try:
        far = float(plan.get("far_m") or plan.get("h_max_m") or 0)
        wall = float(plan.get("wall_m") or plan.get("h_narrow_m") or 0)
    except (TypeError, ValueError):
        return out
    where = "at the walls" if plan.get("wall_m") else "in the narrowest passage"
    if far > 0 and 0 < wall < far:
        out.append(("Base size", f"Base cells {L(far)} across, refined down to {L(wall)} {where}."))
    elif far > 0:
        out.append(("Base size", f"Base cells {L(far)} across."))
    return out


def write_spec(ws, plan: Mapping) -> dict:
    p = Path(ws) / SPEC_FILE
    p.write_text(json.dumps(dict(plan), indent=1, sort_keys=True, default=float))
    return dict(plan)


def read_spec(ws) -> dict:
    try:
        d = json.loads((Path(ws) / SPEC_FILE).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _mm(m: float) -> str:
    v = float(m) * 1000.0
    return f"{v:.3g} mm"


def _cells(n: float) -> str:
    n = float(n)
    return f"{n / 1e6:.2g} million" if n >= 1e6 else f"{int(round(n / 1000.0))} thousand"


__all__ = ["NOT_A_MISS", "checks_pass", "missed_checks", "LONG_PLAN_MIN", "RULE_A2", "RULE_CLOCK", "RULE_LAYERS", "RULE_ROUTES", "better", "RULE_SIZE", "SPEC_FILE",
           "cell_aim", "cell_ceiling", "over_ceiling", "estimate_cells", "far_size", "fit_budget", "aim_wall", "long_plan_words", "plan_minutes",
           "layer_plan", "not_closed_words", "pick", "plan_words", "read_spec", "wake_box", "wake_size",
           "wall_size", "write_spec"]
