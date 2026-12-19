# Responsibility: The hex core's planner round a body: measure the staged body and plan it (far field, wall cells, layers, budget) - the defaults the engineer's commands are written over (engineer/routes/hexcore). No run here: every CFD run is the engineer's (engines/cfd_engineer).
# Boundaries: deterministic; the rules are engines/bodyfit/plan.py's, the mesh the runner's. It publishes nothing itself but its plain lines - what the user reads of the mesh comes through finalize and the manifest.
# Collaborates with: engineer/routes/hexcore (plans each build with plan_case), engines/far_field.py (the box every external engine builds), engines/cfd_requirements.py (the user's asks), engines/bodyfit/runner.py.
from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

def _names(patches) -> dict:
    """The patch names the intake approved: the body's wall, the far field, and an inlet and outlet when the
    box is split into them."""
    from meshpipeline.engines.ground_plane import is_ground
    walls = [str(p["name"]) for p in patches or () if isinstance(p, dict) and p.get("name")
             and str(p.get("type") or "") == "wall" and not is_ground(str(p["name"]), "wall")]
    def first(kind: str) -> str:
        return next((str(p["name"]) for p in patches or () if isinstance(p, dict) and p.get("name")
                     and str(p.get("type") or "") == kind), "")
    out = {"wall_name": walls[0] if walls else "body", "far_name": first("farfield") or "farfield"}
    if first("inlet") and first("outlet"):
        out.update(inlet_name=first("inlet"), outlet_name=first("outlet"))
    return out


def _box_fields(patches, ground: dict | None) -> dict:
    """LAD-cfd-912: the plan's box patches ({"box_patches": names, "box_roles": name -> approved type}, when split) and
    the sentence of which box is built and why."""
    from meshpipeline.engines.bodyfit import box_patches as BP
    names, words = BP.box_choice(patches, ground)
    out: dict = {"box_words": words, "rule_box": BP.RULE}
    if names:
        types = {str(p.get("name")): str(p.get("type") or "") for p in patches if isinstance(p, dict)}
        out.update(box_patches=names, box_roles={n: types.get(n, "") for n in names.values()})
    return out


def reference_length_words(ff: dict, bmin, bmax, ax: int) -> str:
    """Whose reference length the far field is measured in: the user's (they typed one, or it is not the body's own
    length along the flow), else the body's length along the flow - our default. A plan that carries
    `reference_length_typed` (or `reference_length_proposed`) is read by that flag; else the length is compared with
    the body's own (within REF_SAME)."""
    ref = ff.get("reference_length_m")
    if not ref:
        return "the body's length along the flow"
    if ff.get("reference_length_typed") is not None:
        typed = bool(ff.get("reference_length_typed"))
    elif ff.get("reference_length_proposed") is not None:
        typed = not bool(ff.get("reference_length_proposed"))
    else:
        own = float(bmax[ax]) - float(bmin[ax])
        typed = own <= 0 or abs(float(ref) - own) > REF_SAME * own
    return "your reference length" if typed else "the body's length along the flow (our default)"


#: a reference length within this share of the body's own length along the flow is that length (our default)
REF_SAME = 0.02

#: SETUP-tmp8 in the run: a job that reaches the plan with no flow axis (no confirmed set-up) took +x, whatever the
#: body's shape - a hull drawn along z was meshed with its flow across it. Now a long or flat body (geometry_fields.
#: long_axis) flows along its length there; any other keeps +x. geometry_fields.LONG_AXIS_ON = [False]: +x as before.
RULE_FLOW_LINE = "SETUP-tmp8"
CHANGE_FLOW_WORDS = ("to change it, set the flow direction on the check card, or write \"flow along\" and an axis "
                     "(for example \"flow along +x\") in your notes")


def flow_axis_said(ff: dict, bmin, bmax, state=None) -> tuple[str, str]:
    """SETUP-tmp8: (the flow axis the plan builds along, the one plain line that says which way and how to change it).
    A declared axis is kept as declared (what the user confirmed or typed always wins); with none, a long or flat body
    flows along its length (a ground declared under that axis keeps +x), anything else along +x."""
    from meshpipeline.contracts import geometry_fields as GF
    from meshpipeline.engines.bodyfit import plan as P
    size = [float(b) - float(a) for a, b in zip(bmin, bmax, strict=True)]
    declared = str(ff.get("flow_axis") or "").strip().lower()
    if declared:
        letter = declared[-1:]
        ext = size["xyz".index(letter)] if letter in "xyz" else 0.0
        return declared, (f"The flow runs along {declared} as set before the run (the body is {P._mm(ext)} along it); "
                          f"{CHANGE_FLOW_WORDS}")
    got = GF.long_axis(size) if GF.LONG_AXIS_ON[0] else None
    if got:
        from meshpipeline.engines.ground_plane import floor_of, ground_patch_name
        if ground_patch_name((state or {}).get("intake_patches") or []):
            floor = floor_of((state or {}).get("up_axis"))
            if "xyz"[int(floor[0])] == got[0]:
                got = None
    if got:
        axis = "+" + got[0]
        kind = "long" if got[1] == "slender" else "flat"
        return axis, (f"The flow was taken along {axis}, the body's {P._mm(size['xyz'.index(got[0])])} length: nothing "
                      f"set a direction, and a {kind} body flows along its length; {CHANGE_FLOW_WORDS}")
    return "+x", f"The flow was taken along +x: nothing set a direction; {CHANGE_FLOW_WORDS}"


def _review_stl(ws: Path, tris, wall: str, far: str, dmin, dmax, ground: dict | None = None) -> None:
    """The reviewer's surface: the body under its wall name and the box under the far field's, its floor under the
    ground's when the body stands on one (metres)."""
    import numpy as np

    from meshpipeline.engines.bodyfit.runner import REVIEW_STL

    def solid(name, T) -> str:
        rows = [f"solid {name}"]
        for a, b, c in T:
            n = np.cross(np.asarray(b) - a, np.asarray(c) - a)
            ln = float(np.linalg.norm(n)) or 1.0
            rows.append(" facet normal {:.6e} {:.6e} {:.6e}\n  outer loop".format(*(n / ln)))
            rows += ["   vertex {:.9e} {:.9e} {:.9e}".format(*v) for v in (a, b, c)]
            rows.append("  endloop\n endfacet")
        rows.append(f"endsolid {name}")
        return "\n".join(rows) + "\n"
    lo, hi = np.asarray(dmin, float), np.asarray(dmax, float)

    def C(i, j, k):
        return np.array([(lo, hi)[i][0], (lo, hi)[j][1], (lo, hi)[k][2]])
    quads = [(C(0, 0, 0), C(0, 0, 1), C(0, 1, 1), C(0, 1, 0)), (C(1, 0, 0), C(1, 1, 0), C(1, 1, 1), C(1, 0, 1)),
             (C(0, 0, 0), C(1, 0, 0), C(1, 0, 1), C(0, 0, 1)), (C(0, 1, 0), C(0, 1, 1), C(1, 1, 1), C(1, 1, 0)),
             (C(0, 0, 0), C(0, 1, 0), C(1, 1, 0), C(1, 0, 0)), (C(0, 0, 1), C(1, 0, 1), C(1, 1, 1), C(0, 1, 1))]
    floor = 2 * int(ground["axis"]) + (0 if ground["side"] == "min" else 1) if ground else -1
    box = [t for i, q in enumerate(quads) if i != floor for t in ((q[0], q[1], q[2]), (q[0], q[2], q[3]))]
    text = solid(wall, tris) + solid(far, box)
    if ground:
        q = quads[floor]
        text += solid(str(ground["name"]), [(q[0], q[1], q[2]), (q[0], q[2], q[3])])
    (ws / REVIEW_STL).write_text(text)


class GroundUnusable(ValueError):
    """The declared ground cannot be laid with the flow as declared (the flow runs into it)."""


def ground_of(tris, state, flow_ax: int) -> dict | None:
    """LAD-cfd-20: THE GROUND THE INTAKE DECLARED, laid as the product lays it (engines/ground_plane, engines/ground_contact): the
    wall named ground (its name as the user wrote it), the box face under the up axis the user confirmed (INS-9), at
    the height the contact measure gives in that up frame - the lowest point of a body whose sides rise steeply from
    the floor, a little into one that curls down onto it (MIN_/MAX_PENETRATION_SHARE of its height, to
    MIN_CONTACT_ANGLE_DEG). None when no ground was declared."""
    from meshpipeline.engines.ground_contact import measure_contact
    from meshpipeline.engines.ground_plane import floor_of, ground_patch_name, to_up_frame, up_word
    name = ground_patch_name((state or {}).get("intake_patches") or [])
    if not name:
        return None
    floor = floor_of((state or {}).get("up_axis"))
    axis, side = int(floor[0]), str(floor[1])
    if int(flow_ax) == axis:
        letter = "xyz"[axis]
        raise GroundUnusable(
            f"The ground '{name}' lies under the body, across {letter} (up is {up_word(floor)}), but the flow was "
            f"declared along {letter} - into the ground. Say which way along the ground the flow travels, or say "
            f"which way is up in the file, or drop '{name}' if the body is free in the flow.")
    c = measure_contact(to_up_frame(tris, floor))
    return {"name": name, "axis": axis, "side": side,
            "at_m": float(c.floor_z) if side == "min" else -float(c.floor_z),
            "contact": c.kind, "penetration_m": float(c.penetration_m),
            "contact_angle_deg": float(c.contact_angle_deg), "capped": bool(c.capped)}


def may_wrap(state) -> bool:
    """LAD-cfd-30: the run allows the wrapped path - external flow, the CFD wrap switched on (the switch the wrap rung
    reads, pipeline/cfd_wrap). Whether the file needs it is measured where the mesh is built (engines/bodyfit/runner)."""
    import meshpipeline.settings.policy as polcfg
    flow = str((state or {}).get("flow_topology") or "")
    return bool(polcfg.CFD_WRAP_ENABLED) and flow in ("", "external")


def count_short(ask, est: int, wall_m: float, why_finer: str = "") -> str:
    """CFDREQ-new4: why the hex core's plan stops short of the user's "about N" cells, in plain words ('' when its
    estimate is inside the count band): their own wall size, the finest or coarsest wall cell this route allows."""
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines.bodyfit import plan as P
    aim = ask.count_aim()
    if not aim or MR.count_met(est, aim):
        return ""
    if ask.wall_m is not None or ask.global_m is not None:
        return f"your cell size ({P._mm(wall_m)}) makes about {P._cells(est)} cells, so it was kept"
    if est < aim:
        return why_finer or f"the finest wall cells we allow stop the mesh at about {P._cells(est)}"
    return (f"even with the wall cells {P.MAX_COARSEN:g} times coarser than this part's shape asks for, it needs "
            f"about {P._cells(est)}")


def plan_case(ws: Path, state, *, wrap_reason: str = "") -> dict | None:
    """Measure the staged body and write the plan; None when there is no body to plan. `wrap_reason`: the file will be
    wrapped (LAD-cfd-30) - its narrowest width is not measured on the file's own triangles (overlapping shells read
    as widths near zero there), the wrap's size field follows its thin parts instead."""
    import meshpipeline.settings.policy as polcfg
    from meshpipeline.engines import far_field as FF
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines.bodyfit import plan as P
    from meshpipeline.engines.bodyfit import staging as S
    from meshpipeline.engines.workspace_facts import read_far_field_request, read_request_txt
    ws = Path(ws)
    workspace = ws
    tris = S.body_triangles(ws)
    if not len(tris):
        return None
    facts = S.surface_facts(tris)
    bmin, bmax = facts["bbox_min"], facts["bbox_max"]
    ff = read_far_field_request(ws)
    # SETUP-tmp8: the flow axis declared, else the body's length when it has one (said in one line with the size)
    flow_axis, flow_words = flow_axis_said(ff, bmin, bmax, state)
    ax, sign = FF.flow_axis_of(flow_axis)
    # PLAN-cfd-new2: a body flat across the flow (a rotor) is measured in its largest extent across it, said
    ref_m, flat, flat_words = FF.chosen_ruler(bmin, bmax, flow_axis, ff)
    margins = FF.margins_from(None, ff.get("requested_extents"), read_request_txt(ws), flat=flat)
    ruler = FF.ruler_of(bmin, bmax, flow_axis, ref_m)
    ruler_from = flat_words if flat else reference_length_words(ff, bmin, bmax, ax)
    # the layers keep the length their Reynolds number was always read on: a rotor's diameter is no wall length
    ruler_layers = FF.ruler_of(bmin, bmax, flow_axis, ff.get("reference_length_m"))
    layers_from = reference_length_words(ff, bmin, bmax, ax)
    dmin, dmax = FF.far_field_box(bmin, bmax, margins, flow_axis=flow_axis,
                                  reference_length_m=ref_m,
                                  up_axis=ff.get("up_axis") or (state or {}).get("up_axis"))
    dmin, dmax = list(dmin), list(dmax)
    ground = ground_of(tris, state, ax)
    fixed: set = set()
    if ground:
        # INS-9 and the snappy route's floor (snappy_runner._lay_floor): the box's floor under the confirmed up axis,
        # at the height the contact measure gives (a seated body's lowest point, a little into a grazing one); the
        # blockage growth never moves it
        (dmin if ground["side"] == "min" else dmax)[ground["axis"]] = ground["at_m"]
        fixed.add((ground["axis"], ground["side"]))
    blockage = FF.grow_for_blockage(dmin, dmax, ax, FF.projected_areas(tris)[ax], fixed=fixed, ruler_m=ruler)
    width = None if wrap_reason else S.narrowest_width(tris)
    h, why = P.wall_size(facts["extent"], width)
    ask = None
    if (ws / MR.FILE).exists():
        from meshpipeline.engines import cfd_requirements as CR
        ask = CR.Ask.of(workspace, "bodyfit")
    if ask is not None and ask.wall_m is not None:
        h, why = float(ask.wall_m), "your size at the walls"
        ask.done("near_wall", f"wall cells of {P._mm(h)} on the body")
    elif ask is not None and ask.global_m is not None:
        h, why = float(ask.global_m), "your mesh size"
        ask.done("global", f"wall cells of {P._mm(h)} on the body, growing into the air")
    h_min = max(facts["extent"] / P.MIN_SIZE_DIVISIONS, 0.0)
    if ask is not None and ask.min_m is not None:
        h_min = float(ask.min_m)
        ask.done("min_edge", f"no cell edge aimed under {P._mm(h_min)}")
    # PLAN-cfd-9 + RUN-18: the part decides, up to the cells built without asking; a count the user typed wins (held
    # to the largest machine - a plan past the standard machine runs on a bigger one, routed before the run)
    from meshpipeline.contracts import mesh_machine as MM
    budget = P.cell_aim()
    typed = ask is not None and (ask.target is not None or ask.ceiling is not None)
    if ask is not None:
        budget = ask.budget(budget, hard=int(MM.ceiling_cells()))
    n_guess = int(ask.n_layers) if ask is not None and ask.n_layers is not None else 10
    wmin, wmax = P.wake_box(bmin, bmax, ax, sign, ruler, dmin, dmax)

    span = max(float(b) - float(a) for a, b in zip(dmin, dmax, strict=True))
    # PLAN-cfd-10: the body's sharp edges (metres), measured on the staged triangles - their finer bands are priced
    from meshpipeline.engines.bodyfit.edge_sizing import sharp_length
    edge_m = sharp_length(tris)
    # PLAN-cfd-902: the curved faces' finer cells, read on the staged triangles once per wall cell tried
    from meshpipeline.engines.bodyfit.edge_sizing import curve_extra_triangles, curve_sizes
    try:
        c_sizes = curve_sizes(tris, points=P.CURVATURE_POINTS)
    except Exception:  # noqa: BLE001 - a body the read cannot follow is planned as before
        logger.warning("curve sizes not read on the staged body", exc_info=True)
        c_sizes = None
    curve_memo: dict[float, float] = {}

    def curve_tris(hh: float) -> float:
        if c_sizes is None:
            return 0.0
        if hh not in curve_memo:
            curve_memo[hh] = curve_extra_triangles(c_sizes, hh, min(h_min, hh))
        return curve_memo[hh]

    # CFDREQ-new3: a cell growth asked is the fill's growth (cells grow by rate x distance: neighbours g = 1 + rate);
    # a size asked in the wake is the near wake's cell
    rate = P.GROWTH_RATE
    if ask is not None and ask.growth is not None and float(ask.growth) > 1.0:
        rate = float(ask.growth) - 1.0
    wake_ask = next(((e, float(e["mm"]) * 1e-3) for e in (ask.local if ask is not None else [])
                     if "wake" in str(e.get("where") or "").lower() and e.get("mm")), None)

    def wake_of(hh: float) -> float:
        return wake_ask[1] if wake_ask else P.wake_size(ruler, hh)

    def estimate(hh: float, n: int = n_guess) -> int:
        return P.estimate_cells(wall_area_m2=facts["area"], wall_m=hh, layers=n, far_m=P.far_size(ruler, hh, span),
                                domain_min=dmin, domain_max=dmax, wake_min=wmin, wake_max=wmax,
                                wake_m=wake_of(hh), growth_rate=rate, edge_m=edge_m, curve_triangles=curve_tris(hh))
    coarse_words = ""
    # CFDREQ-new4: the user's "about N" cells is aimed at both ways - fit_budget holds a plan over it, aim_wall makes
    # one under it finer - on the estimate with the layers the stack really has
    aim = ask.count_aim() if ask is not None and ask.global_m is None else None
    h_rule, why_short = h, ""
    if ask is None or ask.wall_m is None:
        h, _est, coarse_words = P.fit_budget(wall_m=h, budget=budget, estimate=estimate, typed=typed)
        if aim:
            h, _est, _w, why_short = P.aim_wall(wall_m=h, target=aim, estimate=estimate, h_min=h_min)
    # CFDREQ-new12: a file that will be wrapped first is told, where a layer count is set, that the wrap may cut it
    # LAD-cfd-tmp11: a wall-function first layer is planned no taller than the layer builder holds on the wall cell
    lay = P.layer_plan(ask, h, ruler_layers, layers_from, wrapped=bool(wrap_reason),
                       hold_rel=P.builder_first_rel(bool(wrap_reason)))
    if aim and ask.wall_m is None and int(lay["layers"]) != n_guess:
        def estimate_n(hh: float) -> int:
            return estimate(hh, int(lay["layers"]))
        h, _est, coarse_words = P.fit_budget(wall_m=h_rule, budget=budget, estimate=estimate_n, typed=typed)
        h, _est, _w, why_short = P.aim_wall(wall_m=h, target=aim, estimate=estimate_n, h_min=h_min)
        lay = P.layer_plan(ask, h, ruler_layers, layers_from, wrapped=bool(wrap_reason),
                           hold_rel=P.builder_first_rel(bool(wrap_reason)))
    if aim and ask.wall_m is None and abs(h / h_rule - 1.0) > 1e-4:
        coarse_words = (f"the wall cells were made {max(h, h_rule) / min(h, h_rule):.2g} times "
                        f"{'finer' if h < h_rule else 'coarser'} ({P._mm(h_rule)} to {P._mm(h)}) for the "
                        f"{aim:,} cells you asked for")
    if ask is not None and rate != P.GROWTH_RATE:
        ask.done("growth", f"cells grow by {1.0 + rate:g} from one to the next, from the walls out")
    wake = wake_of(h)
    if wake_ask:
        ask.done(wake_ask[0]["id"], f"cells of {P._mm(wake)} in the wake behind the body")
    far = P.far_size(ruler, h, span)
    if ask is not None and ask.max_m is not None:
        far = max(h, min(far, float(ask.max_m)))
        ask.done("max_edge", f"no cell edge aimed over {P._mm(far)}")
    names = _names(state.get("intake_patches") or [])
    # WRAP-4 + LAD-cfd-30: the user asked for the detail (a typed wall or mesh size, a finer detail preference)
    detail_asked = ((ask is not None and (ask.wall_m is not None or ask.global_m is not None))
                    or str((state or {}).get("effective_mesh_fidelity") or "").lower()
                    not in ("", "standard", "coarse", "draft", "auto"))
    from meshpipeline.engines.bodyfit.wrapped_run import says_to_wait
    waits = says_to_wait(" ".join(str((state or {}).get(k) or "") for k in ("request_txt", "user_notes", "notes")))
    plan = {"rule_size": P.RULE_SIZE, "rule_layers": P.RULE_LAYERS, "rule_routes": P.RULE_ROUTES,
            **names, "flow_axis": ax, "flow_sign": sign, "ruler_m": ruler, "margins": margins,
            "flow_words": flow_words, "flow_declared": bool(ff.get("flow_axis")), "rule_flow_line": RULE_FLOW_LINE,
            # PLAN-cfd-new2: which length the far field is measured in, said when it is a flat body's diameter
            "ruler_words": ruler_from, "ruler_flat": bool(flat),
            "domain_min": list(dmin), "domain_max": list(dmax), "body_min": bmin, "body_max": bmax,
            "extent_m": facts["extent"], "wall_area_m2": facts["area"], "width_p5_m": width,
            "wall_m": h, "wall_why": why, "min_m": min(h_min, h), "far_m": far, "growth_rate": rate,
            "curvature_points": P.CURVATURE_POINTS, "wake_min": wmin, "wake_max": wmax,
            "wake_m": wake, "layers": int(lay["layers"]), "first_m": float(lay["first_m"]),
            "layer_growth": float(lay["growth"]), "layer_treatment": lay["treatment"], "layer_words": lay["words"],
            # LAD-cfd-tmp42: whether the user typed the layer count (kept at every spot) or the plan chose it (free);
            # WALL-tmp35: a typed count also wins over the wrapped run's count lowering (wrapped_run)
            "layers_typed": bool(ask is not None and ask.n_layers is not None),
            # LAD-cfd-tmp11: the flow's viscous length, so the delivered wall's y+ is measured on its area
            "wall_visc_m": float((getattr(ask, "how", None) or {}).get("visc_m") or 0.0),
            "estimated_cells": (est_cells := estimate(h, int(lay["layers"]))),
            # PLAN-cfd-9: roughly how long the plan meshes, and the line said before a long one
            "planned_minutes": round(P.plan_minutes(est_cells), 1), "long_plan_words": P.long_plan_words(est_cells),
            # PLAN-cfd-10: the sharp edges' length and the wall triangles their bands add (in the estimate above)
            "rule_edges": P.RULE_EDGES, "edge_m": edge_m, "edge_triangles": P.edge_triangles(edge_m, h),
            # PLAN-cfd-902: the curved faces' finer wall triangles read on the staged body, and every finer one as meshed
            "curve_triangles": round(curve_tris(h), 1), "fine_triangles": round(P.fine_triangles(edge_m, h, curve_tris(h)), 1),
            "budget": int(budget), "coarsened": coarse_words, "blockage": blockage, "ground": ground,
            # LAD-cfd-912: the box's own inlet, outlet, sides and top under a body on the ground, when approved
            **_box_fields(state.get("intake_patches") or [], ground),
            # LAD-cfd-30: whether the run may wrap the file when it is not one clean closed solid
            "wrap": {"allowed": may_wrap(state), **({"reason": wrap_reason} if wrap_reason else {}),
                     # WRAP-4: the user asked for the detail (a typed wall or mesh size, a finer detail preference):
                     # the wall is not held to the time target
                     "budget_lifted": bool(detail_asked),
                     # LAD-cfd-30: the attempt keeps to the setting's cap (BODYFIT_WRAPPED_ATTEMPT_MAX_S) unless the
                     # user asked for the detail or said to wait - then the share of the job alone holds
                     "attempt_max_s": int(polcfg.BODYFIT_WRAPPED_ATTEMPT_MAX_S),
                     # a bare round past the cells a job builds without asking never replaces a sound round
                     "cell_ceiling": int(polcfg.CELL_BUILD_WITHOUT_ASKING),
                     "attempt_lifted": ("your finer mesh request" if detail_asked else
                                        (f'your words "{waits}"' if waits else ""))}}
    (ws / "geom_box.json").write_text(json.dumps({"domain_min": list(dmin), "domain_max": list(dmax)}))
    _review_stl(ws, tris, names["wall_name"], names["far_name"], dmin, dmax, ground)
    if ask is not None:
        from meshpipeline.engines import cfd_requirements as CR
        ask.count_planned(est_cells, count_short(ask, est_cells, h, why_short))
        for e in ask.local:
            if wake_ask and e["id"] == wake_ask[0]["id"]:
                continue
            if e.get("faces"):
                continue                                   # VER-mark7: on the picked faces (mark_sizing, below)
            # ENG-tmp2: THE EDGES THE USER NAMES are the part's sharp edges and tight curves - finer there when found
            edge = _edge_ask(e, tris, ax, sign, h, plan)
            if edge is not None:
                if edge.get("resolved"):
                    ask.done(e["id"], edge["said"], built_m=edge["edge_m"], edge_ask=True)
                else:
                    ask.not_here(e["id"], edge["said"])
                continue
            ask.not_here(e["id"], "this mesher sizes the whole body from its size and its thin parts; it has no "
                                  "setting for one named place")
        # VER-mark7: finer, coarser or a size on the faces picked on the model - the wall meshed again there
        import numpy as np

        from meshpipeline.engines.bodyfit import mark_sizing as MKS
        try:
            pts = np.asarray(tris, float).reshape(-1, 3)
            marks = MKS.plan_marks(ask, ws, [pts.min(0).tolist(), pts.max(0).tolist()], float(h))
        except Exception:  # noqa: BLE001 - a picked place that cannot be planned is told, never a failed run
            logger.warning("bodyfit: the picked places were not planned", exc_info=True)
            marks = []
        if marks:
            plan[MKS.PLAN_KEY] = marks
        ask.write(ws)
        CR.say_sync(ws, ask.lines())
    # VER-mark10 built: a thinner first layer asked at a mark - the layers rebuilt there (mark_sizing.layer_marks)
    from meshpipeline.engines.bodyfit import mark_sizing as MKS_L
    lay_marks = MKS_L.layer_marks(ws, plan.get("first_m"))
    if lay_marks:
        plan["layer_marks"] = lay_marks
    return P.write_spec(ws, plan)


def _edge_ask(e: dict, tris, ax: int, sign: int, h: float, plan: dict) -> dict | None:
    """ENG-tmp2 (engines/edge_words) on one place the notes name: None when its words are not edges; else the place
    resolved on the staged wall - found: the plan's edge and curvature cells made finer (`edge_scale`, the curvature
    points per turn raised by as much) and the line that says so; not found: the line that says not applied, with the
    next best. The engine is never changed for it."""
    from meshpipeline.engines import edge_words as EW
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    from meshpipeline.engines.bodyfit import plan as P
    where = str(e.get("where") or "")
    if not EW.is_edge_place(where):
        return None
    try:
        got = EW.resolve(where, tris, flow_axis=int(ax), flow_sign=int(sign))
    except Exception:  # noqa: BLE001 - a place that cannot be read is not found, and said so
        logger.warning("bodyfit: edge place not read", exc_info=True)
        got = {"resolved": False}
    auto = float(h) / ES.EDGE_DIV
    if not got.get("resolved"):
        return {"resolved": False, "said": f"'{where}' was not found on this part (no sharp edge or tight curve "
                                           "there), so nothing was set there - next best: click that face on the "
                                           "part and type the size with it"}
    typed = float(e["mm"]) * 1e-3 if e.get("what") == "size" and e.get("mm") else None
    k = EW.edge_cell_scale(typed, auto)
    if e.get("what") == "coarser":
        return {"resolved": False, "said": f"'{where}': coarser at the edges is not set on this mesher - it keeps "
                                           "its automatic edge cells there"}
    plan["edge_scale"] = round(min(float(plan.get("edge_scale") or 1.0), k), 6)
    plan["curvature_points"] = round(P.CURVATURE_POINTS / float(plan["edge_scale"]), 3)
    plan["edge_ask"] = {"rule": EW.RULE, "where": where, "scale": plan["edge_scale"], "edge_m": k * auto,
                        "found": got.get("words") or "", "sharp_m": got.get("sharp_m"), "strip_m2": got.get("strip_m2")}
    said = (f"finer cells at {got.get('words') or 'the sharp edges and tight curves'}: edge cells of about "
            f"{P._mm(k * auto)} ({k:g} of the automatic {P._mm(auto)}), tight curves {1 / k:g} times as many "
            "cells a turn")
    return {"resolved": True, "said": said, "edge_m": k * auto}


async def _tell(publish, text: str, op: str) -> None:
    try:
        from meshpipeline.contracts import narration as _N
        await _N.asay(publish, text, op_id=op)
    except Exception:  # noqa: BLE001 - a line said is a courtesy; the outcome stands without it
        logger.debug("bodyfit: line not said", exc_info=True)


__all__ = ["GroundUnusable", "flow_axis_said", "ground_of", "may_wrap", "plan_case",
           "reference_length_words"]
