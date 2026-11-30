# Responsibility: Turn a closed CAD body in external flow into the body-fitted plan: the wall cell size, the growth into the air, the far-field and wake boxes, the prism-layer stack, the cell estimate - and say which route's mesh is delivered.
# Owns: the sizing rule (PLAN-cfd-9), the layer stack on this route (CFDREQ-50), the A-then-B pick (LAD-cfd-17), the plain words, bodyfit_spec.json.
# Boundaries: pure and deterministic - numbers in, numbers out; it reads and writes no mesh. The measuring is engines/bodyfit/staging.py's, the meshing engines/bodyfit/bodyfit_mesh.py's.
# Collaborates with: engines/bodyfit/driver.py (makes the plan), engines/bodyfit/runner.py (picks the route), engines/cfd_requirements.py (the user's asks and the flow conditions).
"""THE BODY-FITTED PLAN, in rules.

PLAN-cfd-9  THE WALL CELL FROM THE BODY, ITS THIN PARTS AND ITS CURVES. The wall triangles are
            D / WALL_DIVISIONS on a body whose largest extent is D (its size, never its length along
            the flow: a rotor is thin along the flow and wide across it, and sizing it on its 19 mm
            length gave 10.5 M cells in the lab), no wider than WIDTH_CELLS across the body's
            narrowest width (the 5th percentile by area of the solid's thickness or a gap between
            its parts, measured on the staged surface), and never under D / MIN_WALL_DIVISIONS.
            Curved faces get CURVATURE_POINTS triangles round a full circle; short CAD edges carry
            their own small size inward. Into the air the cells grow by GROWTH_RATE of the distance
            from the wall, to FAR_RULERS of the body's ruler at the far field; the near wake (the
            body's cross-section, WAKE_RULERS long behind it) keeps cells of the ruler over
            WAKE_CELLS_PER_RULER. Over the cell budget the wall cell is made coarser until the
            estimate fits, and the plan says so.
CFDREQ-50   THE LAYER STACK IS THE PRODUCT'S. The first layer is the one the user's notes or the flow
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
            delivered and the run moves on.
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path

SPEC_FILE = "bodyfit_spec.json"
RULE_SIZE = "PLAN-cfd-9"
RULE_LAYERS = "CFDREQ-50"
RULE_ROUTES = "LAD-cfd-17"
RULE_A2 = "LAD-cfd-18"

#: PLAN-cfd-9
WALL_DIVISIONS = 64.0
MIN_WALL_DIVISIONS = 400.0
WIDTH_CELLS = 0.5
MIN_SIZE_DIVISIONS = 4000.0
CURVATURE_POINTS = 24
GROWTH_RATE = 0.15
FAR_RULERS = 0.5
FAR_SPAN_DIVISIONS = 15.0
WAKE_RULERS = 2.0
WAKE_CELLS_PER_RULER = 32.0
#: the most the plan aims at (half the standard machine: a tetrahedral fill's memory grows with its
#: cells), and how much coarser the wall cell may be made for it
SOFT_BUDGET = 4_000_000
MAX_COARSEN = 4.0
#: CFDREQ-50, with nothing asked
DEFAULT_LAYERS = 5
DEFAULT_GROWTH = 1.2
LAST_LAYER_REL = 0.4
MAX_LAYERS = 15
#: the thinnest last layer against the wall triangle (CFDREQ-50): the first tetrahedron over the stack is about half the
#: triangle's size by volume, so 0.15 of the triangle is 0.3 of that cell (the CFD board's last-layer-to-core band
#: starts at 0.3; the lab's rotor and cylinder stacks stopped at 0.16-0.23 of it); and the fastest growth used to get there
TOP_MIN_REL = 0.15
#: ...and the deepest stack that bridge may make, in wall cells (a deeper one folds the tetrahedra on its top)
MAX_STACK_REL = 1.5
#: LAD-cfd-17: the full-stack share of the wall a route's mesh must keep to be weighed first - under half the wall is
#: the layer fault the engine record already counts against a mesher (engines/fitness.FAULT_LAYERS_PCT)
STACK_KEPT_PCT = 50.0
MAX_GROWTH = 1.3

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
        why = f"twice the body's narrowest width ({_mm(width_p5_m)})"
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
                   wake_min, wake_max, wake_m: float, growth_rate: float = GROWTH_RATE) -> int:
    """The planned cells: the prisms on the wall triangles; the tetrahedra of the graded fill, counted shell by
    shell round a sphere of the body's wetted area (cell h + rate x distance) out to the far cells, then the rest
    of the box at the far cell; and the near wake's box at its own cell."""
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
    return int(tris * max(0, int(layers)) + TETS_PER_VOLUME * (near + rest + wake))


def default_stack(wall_m: float) -> tuple[int, float, float]:
    """CFDREQ-50 with nothing asked: (layers, first height, growth)."""
    n, g = DEFAULT_LAYERS, DEFAULT_GROWTH
    return n, LAST_LAYER_REL * float(wall_m) / g ** (n - 1), g


def stack_height(first_m: float, growth: float, n: int) -> float:
    g = float(growth)
    return float(first_m) * n if g <= 1.0001 else float(first_m) * (g ** n - 1.0) / (g - 1.0)


def layer_plan(ask, wall_m: float, ruler_m: float, ruler_from: str, *, cap_rel: float | None = None) -> dict:
    """CFDREQ-50: {layers, first_m, growth, treatment, words} for this wall cell. `ask` is the
    attempt's cfd_requirements.Ask, or None (nothing asked: the default stack)."""
    if ask is None:
        n, first, g = default_stack(wall_m)
        return {"layers": n, "first_m": first, "growth": g, "treatment": "ours",
                "words": f"{n} layers growing {g:g}, the first {_mm(first)} high"}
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
    if first is None:
        n, first, g0 = default_stack(wall_m)
        n = n_ask or n
        if ask.layer_growth is None:
            g = g0
    elif ask.fallback and ask.fallback.get("bl_delta_m"):
        n, first, _across = CR.laminar_stack(float(ask.fallback["bl_delta_m"]), float(wall_m), g, n_fixed=n_ask)
        treatment = "resolved"
    else:
        # INTERNAL (bodyfit-internal): cap_rel - the thickest first layer as a share of the wall cell, when the caller's
        # cells over the stack are not the wall cell (CFDREQ-60: tetrahedra 0.44 of a triangle high)
        fit = CR.wall_fit(ask, float(first), float(wall_m), **({"cap_rel": float(cap_rel)} if cap_rel else {}))
        first = float(fit["first_m"])
        treatment = str(fit["treatment"])
        n = n_ask or CR.stack_count(first, float(wall_m), g)
        rid = ask.rid("layers:y_plus")
        if rid:
            words = CR.wall_words(ask, fit, n, g)
            moved = fit["treatment"] != ask.treatment or bool(fit.get("why"))
            (ask.nearest if moved and not (fit.get("fallback") and not fit.get("said")) else ask.done)(
                rid, words, first_m=float(f"{first:.4g}"), layers=int(n), treatment=treatment)
    n = max(1, min(MAX_LAYERS, int(n)))
    if treatment != "none" and n_ask is None:
        n, g = reach_core(float(first), float(wall_m), n, g, growth_fixed=ask.layer_growth is not None)
    if n_ask is not None:
        ask.done("layers:count", f"{n} prism layers on the body")
    if ask.first_m is not None:
        ask.done("layers:first_height", f"a first layer {_mm(first)} high")
    if ask.total_m is not None:
        ask.nearest("layers:total_thickness", f"the stack is {_mm(stack_height(first, g, n))} thick, from the "
                                              "first layer, count and growth")
    return {"layers": n, "first_m": float(first), "growth": g, "treatment": treatment,
            "words": f"{n} layers growing {g:g}, the first {_mm(first)} high"}


def reach_core(first_m: float, wall_m: float, n: int, growth: float, *, growth_fixed: bool = False) -> tuple[int, float]:
    """CFDREQ-50: (layers, growth) so the last layer is at least TOP_MIN_REL of the wall cell - a stack that stops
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


def fit_budget(*, wall_m: float, budget: int, estimate) -> tuple[float, int, str]:
    """PLAN-cfd-9 over the budget: (wall cell, estimate, words) - the wall cell made coarser (at most
    MAX_COARSEN times) until `estimate(wall_m)` fits `budget`."""
    h0 = float(wall_m)
    h, est = h0, int(estimate(h0))
    while est > budget and h < MAX_COARSEN * h0:
        h *= 1.1
        est = int(estimate(h))
    words = ""
    if h > h0 * 1.0001:
        words = (f"the wall cells were made {h / h0:.2g} times coarser ({_mm(h0)} to {_mm(h)}) to keep the "
                 f"mesh near {_cells(budget)} cells")
    return h, est, words


def clean(r: Mapping | None) -> bool:
    """A route's mesh that passes every checkMesh check with no face past 70 degrees of non-orthogonality and kept
    its full layer stack on at least STACK_KEPT_PCT of the wall."""
    return bool(r and r.get("mesh_ok") and not r.get("fatal") and not int(r.get("severe_non_ortho_faces") or 0)
                and keeps_stack(r))


def keeps_stack(r: Mapping) -> bool:
    """Whether a route's mesh kept the planned stack on the share of the wall the layer row needs (a record with no
    census - no layers planned - keeps it)."""
    full = r.get("layer_area_full_pct")
    return full is None or float(full) >= STACK_KEPT_PCT


def _rank(r: Mapping) -> tuple:
    return (not keeps_stack(r), int(r.get("failed_checks") or 0), int(r.get("severe_non_ortho_faces") or 0),
            -float(r.get("layer_area_full_pct") or 0.0))


def better(r: Mapping, than: Mapping) -> bool:
    """Whether one route's mesh ranks before another: no broken cell, then clean, then LAD-cfd-17's order (kept
    stack, fewer missed checks, fewer faces past 70 degrees, more full-stack cover)."""
    if bool(r.get("fatal")) != bool(than.get("fatal")):
        return not r.get("fatal")
    return (not clean(r), *_rank(r)) < (not clean(than), *_rank(than))


def pick(a: Mapping | None, b: Mapping | None, a2: Mapping | None = None,
         p: Mapping | None = None) -> tuple[str | None, str]:
    """LAD-cfd-17/18/19: which route's mesh is delivered - ("A" | "P" | "P1" | "A2" | "B" | None, why in plain
    words). Each record: {mesh_ok, fatal: [...], failed_checks, severe_non_ortho_faces, layer_area_full_pct}; None
    when it was not run or gave no mesh (route P's record names "P" or "P1"). A clean -> A; P clean -> P; A2 clean
    -> A2; B clean -> B; else the best sound one."""
    pk = str((p or {}).get("route") or "P")
    if clean(a):
        return "A", "the layers grown on the wall passed every mesh check"
    if clean(p):
        return pk, ("the layers grown on the wall did not pass every mesh check, so they were grown again by the "
                    "second method, which builds every layer cell itself and stops the layers in steps where "
                    "there is no room; that mesh passed every check")
    if clean(a2):
        return "A2", ("the layers grown on the wall broke in a few places, so they were made thinner there only and "
                      "kept in full everywhere else; that mesh passed every check")
    if clean(b):
        return "B", ("the layers grown on the wall did not pass every mesh check, so the layers were added "
                     "by the second method, which passed them all")
    sound = [(k, r) for k, r in (("A", a), (pk, p), ("A2", a2), ("B", b)) if r and not r.get("fatal")]
    if not sound:
        return None, "no method gave a mesh without broken cells"
    sound.sort(key=lambda kr: _rank(kr[1]))
    k, r = sound[0]
    n = int(r.get("failed_checks") or 0)
    s = int(r.get("severe_non_ortho_faces") or 0)
    bits = [f"{n} check{'s' if n != 1 else ''} missed"] if n else []
    if s:
        bits.append(f"{s} face{'s' if s != 1 else ''} past 70 degrees of non-orthogonality")
    if not keeps_stack(r):
        bits.append(f"its full layer stack on {float(r.get('layer_area_full_pct') or 0.0):.0f}% of the wall")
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


def not_closed_words(loose_faces: int, open_edges: int, *, user_named: bool) -> str:
    """The plain refusal when the CAD is not one closed solid."""
    bits = []
    if loose_faces:
        bits.append(f"{loose_faces} loose face{'s' if loose_faces != 1 else ''}")
    if open_edges:
        bits.append(f"{open_edges} open edge{'s' if open_edges != 1 else ''}")
    has = f" (it has {' and '.join(bits)})" if bits else ""
    lead = f"Your file is not one closed solid{has}, so the CAD-fitted mesher cannot wrap it."
    if user_named:
        return lead + " Upload it as a closed solid, or pick another mesher."
    return lead + " The standard mesher builds this mesh instead."


def plan_words(plan: Mapping) -> str:
    return (f"CAD-fitted plan: wall cells {_mm(plan['wall_m'])} ({plan.get('wall_why')}), growing into the air "
            f"to {_mm(plan['far_m'])}; {plan.get('layer_words')}; about {_cells(plan['estimated_cells'])} cells")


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


__all__ = ["RULE_A2", "RULE_LAYERS", "RULE_ROUTES", "better", "RULE_SIZE", "SPEC_FILE", "estimate_cells", "far_size", "fit_budget",
           "layer_plan", "not_closed_words", "pick", "plan_words", "read_spec", "wake_box", "wake_size",
           "wall_size", "write_spec"]
