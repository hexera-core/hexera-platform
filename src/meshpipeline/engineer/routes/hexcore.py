# Responsibility: The hex core CFD route (engines/bodyfit) for the engineer: the platform's own hex core planner and runner, with the engineer's commands written over the plan's numbers, then the built mesh measured the same way as every other route.
# Owns: the child program (`python -m meshpipeline.engineer.routes.hexcore plan|measure <job.json>`): staging, the command-to-plan mapping, the measures of the delivered OpenFOAM mesh; and the parent's build, which sends each planned case to the mesh machine (contracts/mesh_execution) - CFD meshes where OpenFOAM is, never on the worker.
# Boundaries: the hex core decides nothing new here - its planner fills what the engineer did not command and its runner
#             builds as always. What it has no setting for (a size on one face, an edge) comes back as not done, in
#             plain words, so the engineer can choose another engine or tell the user.
# Collaborates with: engines/bodyfit/driver.plan_case, engines/bodyfit/runner._run_bodyfit_local, engines/bodyfit/plan.write_spec, engineer/routes/gmsh_fea.py (scene facts), engineer/mesh_facts.py.
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from meshpipeline.engineer.routes.base import STALL_S, STALLED, BuildResult, run_child, write_json
from meshpipeline.engineer.routes.gmsh_cfd import GmshCfd

MODULE = "meshpipeline.engineer.routes.hexcore"
#: what the hex core planner reads of the run's state (engines/bodyfit/driver.plan_case, ground_of, may_wrap): the
#: openings and ground the user marked, the up axis, the flow's kind, the fidelity, the user's words
PLAN_STATE = ("intake_patches", "up_axis", "flow_topology", "effective_mesh_fidelity", "request_txt", "user_notes",
              "notes")
#: the run's own outputs in a staged workspace - never copied into a build's case (each build writes its own)
NOT_INPUTS = ("mesh_quality.json", "bodyfit_spec.json", "bodyfit_report.json", "bodyfit_outcome.json",
              ".native_pass", "result.json")
#: a native pass number of the engineer's own, far above the platform driver's (1, 2, ...): each build is its own run
#: on the mesh machine (application/native_submission: the pass joins the run's identity)
PASS_BASE = 1000


def plan_state(state: Any) -> dict[str, Any]:
    """The part of the run's state the hex core plans from, as plain data a child program can read."""
    s = dict(state or {}) if isinstance(state, dict) else {}
    out: dict[str, Any] = {}
    for k in PLAN_STATE:
        v = s.get(k)
        try:
            json.dumps(v)
        except TypeError:
            v = str(v)
        if v not in (None, "", []):
            out[k] = v
    return out


def run_case(ws: Path, *, job_id: str = "", pass_no: int = 1) -> dict[str, Any]:
    """One planned case meshed where the CFD mesher runs: the mesh machine when the run has one (a pass of its own,
    and off its wall to a bigger machine as the platform's driver does), else here (the lab, the tests)."""
    from meshpipeline.contracts.mesh_execution import mesh_executor_bound, note_native_pass
    if not mesh_executor_bound():
        from meshpipeline.engines.bodyfit.runner import _run_bodyfit_local
        return dict(_run_bodyfit_local(ws) or {})
    from meshpipeline.contracts.native_time import run_off_the_wall
    from meshpipeline.engines.runtime import get_engine
    note_native_pass(ws, pass_no)
    engine = get_engine("bodyfit")
    return dict(run_off_the_wall(ws, lambda cap: engine.run_cartesian_mesh(ws, timeout=cap), engine="bodyfit",
                                 job_id=job_id) or {})


class HexCore(GmshCfd):
    """CFD on the hex core: hexahedra in the air, prism layers on the wall, tetrahedra between (an OpenFOAM case).
    `base` is the run's staged workspace (its CAD, its far-field request, the openings, the leak closing): each build
    plans from a copy of it with the run's own state, so the engineer's case is the platform's case plus its commands."""

    name = "bodyfit"
    purpose = "cfd"
    module = MODULE

    def __init__(self, cad_path: str | Path, unit_to_mm: float = 1.0, threads: int = 2, *, base: str | Path = "",
                 state: Any = None, job_id: str = ""):
        super().__init__(cad_path, unit_to_mm, threads)
        self.base = str(base or "")
        self.state = plan_state(state)
        self.job_id = str(job_id or "")

    def _pass(self, run_dir: Path) -> int:
        f = run_dir / "builds" / "native_passes.txt"
        n = int(f.read_text().strip() or 0) + 1 if f.exists() else 1
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(str(n))
        return PASS_BASE + n

    def build(self, run_dir: Path, build_id: str, controls: list[dict[str, Any]], *,
              stall_s: float = STALL_S) -> BuildResult:
        out = run_dir / "builds" / build_id
        job = {"cad": self.cad, "unit_to_mm": self.k, "out": str(out), "controls": controls,
               "scene": str(run_dir / "scene" / "scene.json"), "threads": self.threads, "base": self.base,
               "state": self.state}
        write_json(out / "job.json", job)
        t0 = time.monotonic()

        def failed(why: str) -> BuildResult:
            res = _result(out)
            return BuildResult(build_id=build_id, ok=False, seconds=round(time.monotonic() - t0, 1), engine=self.name,
                               applied=list(res.get("applied") or []), notes=list(res.get("notes") or []), error=why)

        code, _s, tail = run_child(self.module, ["plan", str(out / "job.json")], stall_s=stall_s,
                                   log=out / "plan.log", watch=out)
        res = _result(out)
        if code != 0 or not res.get("planned"):
            return failed(str(res.get("error") or (
                "it made no progress for a long stretch, so it was stopped" if code == STALLED
                else f"the hex core could not plan the case (exit {code}): {tail}")))
        try:
            ran = run_case(out / "case", job_id=self.job_id, pass_no=self._pass(run_dir))
        except Exception as exc:  # noqa: BLE001 - one bad build is reported, never fatal to the run
            return failed(f"the mesh machine did not run the case: {type(exc).__name__}: {exc}")
        write_json(out / "native.json", {k: v for k, v in ran.items() if k in ("rc", "timed_out", "stalled", "log_tail")}
                   | {"bodyfit": {k: v for k, v in (ran.get("bodyfit") or {}).items()
                                  if k in ("route", "pick", "not_closed", "wrap", "spare")}})
        if int(ran.get("rc", 1)) != 0 or not (out / "case" / "mesh_quality.json").exists():
            said = _not_built_words(ran)
            return failed(said)
        code, _s, tail = run_child(self.module, ["measure", str(out / "job.json")], stall_s=stall_s,
                                   log=out / "measure.log", watch=out)
        res = _result(out)
        r = BuildResult.from_dict({**res, "build_id": build_id, "seconds": round(time.monotonic() - t0, 1)})
        if code != 0 and r.ok:
            r.ok, r.error = False, f"the mesh was built but could not be measured (exit {code}): {tail}"
        return r


def _result(out: Path) -> dict[str, Any]:
    try:
        return json.loads((out / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _not_built_words(ran: dict[str, Any]) -> str:
    """Why the hex core made no mesh of this case, in the platform's own words where it gave them."""
    rec = ran.get("bodyfit") or {}
    if isinstance(rec.get("not_closed"), dict):
        nc = rec["not_closed"]
        return (f"the wall is not closed ({int(nc.get('open_edges') or 0)} open edges, "
                f"{int(nc.get('loose_faces') or 0)} loose faces), so the hex core cannot tell the air from the body")
    if isinstance(rec.get("wrap"), dict) and rec["wrap"].get("refused"):
        return f"the wrap of the file was refused: {rec['wrap']['refused']}"
    if isinstance(rec.get("spare"), dict) and rec["spare"].get("spare"):
        return f"it built only a mesh with no wall layers: {rec['spare'].get('words') or ''}".strip()
    if ran.get("stalled"):
        return "the mesher stopped making progress, so it was stopped"
    return f"the hex core did not finish: {str(ran.get('log_tail') or '')[-400:]}"


# ---------------------------------------------------------------------------------------------------- child side
def _wall_place(where: list[Any], scene: dict[str, Any]) -> str:
    """'wall' when the places are the whole body (all, or every part), 'faces' when they are single faces or edges,
    'region' when they are a box or sphere in space."""
    parts = {p["id"] for p in scene["parts"]}
    named = set()
    for r in where or []:
        if isinstance(r, dict):
            return "region"
        named.add(str(r))
    if "all" in named or (named and named >= parts):
        return "wall"
    return "faces"


def plan_overrides(plan: dict[str, Any], controls: list[dict[str, Any]], scene: dict[str, Any],
                   applied: list[dict[str, Any]]) -> dict[str, Any]:
    """The engineer's commands written over the hex core plan (sizes in metres there). Pure: no files."""
    plan = dict(plan)
    m = 1e-3
    groups: list[dict[str, Any]] = []
    whole: dict[str, Any] | None = None
    for c in controls:
        op, cid = c.get("op"), c.get("id")

        def done(note: str, ok: bool = True, cid: Any = cid, op: Any = op) -> None:
            applied.append({"id": cid, "op": op, "done": ok, "note": note})

        if op == "size":
            place = _wall_place(c.get("where") or [], scene)
            size = float(c["size_mm"])
            if place == "wall":
                plan["wall_m"] = size * m
                plan["wall_why"] = "the engineer's size on the wall"
                plan["min_m"] = min(float(plan.get("min_m") or size * m), size * m)
                done(f"wall cells {size:g} mm on the whole body")
            elif place == "region":
                # REFINEMENT REGIONS: each box, sphere, cylinder or point-with-radius its own region (cubes at the
                # level that fits the size, the tetrahedra round them held to it); the planner's wake box stays
                said = []
                for r in (x for x in c["where"] if isinstance(x, dict)):
                    reg = _region_m(r)
                    if reg is None:
                        continue
                    plan.setdefault("regions", []).append({**reg, "m": size * m, "id": cid})
                    said.append(_region_words(r))
                if said:
                    done(f"cells of {size:g} mm in " + "; ".join(said) + " (the cubes there at the level that fits, "
                         "the tetrahedra round them held to it)")
                else:
                    done("no region the hex core can refine was given (a box, sphere, cylinder or point with a "
                         "radius)", ok=False)
            else:
                # VER-mark7's face sizing (bodyfit/mark_sizing): the faces get the size, growing back to the wall's
                # cells at the wall stage's own rate; the cubes follow the finer wall (hexcore_block.fine_classes).
                # An edge gets a band along it: marked on the faces either side, held along the edge's own points
                where = c.get("where") or []
                edges = [str(r) for r in where if str(r).startswith("E") and str(r) in _edge_ids(scene)]
                faces = _faces_of([r for r in where if str(r) not in edges], scene)
                said = []
                if faces:
                    plan.setdefault("_face_sizes", []).append({"id": cid, "faces": faces, "mm": size})
                    said.append(f"cells of {size:g} mm on {', '.join(faces)}, growing back to the wall's own cells "
                                "around them")
                if edges:
                    plan.setdefault("_edge_sizes", []).append({"id": cid, "edges": edges, "mm": size})
                    said.append(f"a band of {size:g} mm cells along {', '.join(edges)}, growing back to the cells of "
                                "the faces either side at the wall's own rate")
                if not said:
                    done("no face or edge of the part was named", ok=False)
                    continue
                done("; ".join(said))
        elif op == "layers":
            place = _wall_place(c.get("where") or [], scene)
            if place == "region":
                done("layers grow on faces: pick the wall faces (a box or a sphere is not a wall)", ok=False)
                continue
            n, g, first = _stack(c, plan)
            if place == "faces":
                faces = _faces_of(c.get("where") or [], scene)
                if not faces:
                    done("layers grow on faces: no face of the part was named (an edge is not a wall)", ok=False)
                    continue
                for grp in groups:      # a later command on a face replaces an earlier one there
                    grp["faces"] = [f for f in grp["faces"] if f not in faces]
                groups.append({"id": cid, "faces": faces, "count": n, "first_m": first, "growth": g})
                done(f"{n} layers on {', '.join(faces)}" + (f", first layer {first / m:.3g} mm" if n else ""))
                continue
            whole = {"count": n, "first_m": first, "growth": g}
            plan["layers"], plan["layer_growth"], plan["layers_typed"] = n, g, True
            plan["first_m"] = first
            plan["layer_words"] = (f"{n} layers growing {g:g}, the first {first / m:.3g} mm high (the engineer's "
                                   "layers)")
            done(f"{n} layers on the whole wall, growing {g:g}x, first layer {first / m:.3g} mm")
        elif op == "flow":
            done(f"the flow runs along {c.get('direction')} (the far-field box is laid along it)")
        elif op == "growth":
            rate = float(c["rate"])
            plan["growth_rate"] = max(rate - 1.0, 0.01)
            done(f"cells grow {rate:g}x from one to the next, from the wall out")
        elif op == "count_target":
            target = float(c["elements"])
            est = float(plan.get("estimated_cells") or 0.0)
            if est > 0 and float(plan.get("wall_m") or 0) > 0:
                # a hex core mesh's cells sit mostly on and near the wall: about wall cell size to the power -2
                plan["wall_m"] = float(plan["wall_m"]) * (est / target) ** 0.5
                plan["wall_why"] = f"sized for about {int(target):,} cells"
                done(f"wall cells {float(plan['wall_m']) / m:.3g} mm, aimed at about {int(target):,} cells "
                     "(the count is approximate)")
            else:
                done("the plan has no cell estimate to aim from", ok=False)
        elif op == "elements":
            done("the hex core always makes hexahedra in the air, prisms on the wall and tetrahedra between; the "
                 "kind is not a setting", ok=str(c.get("kind") or "") in ("hexahedra", "hex_core", "hexahedra_core"))
        elif op == "graded_size":
            near, far, over = float(c["near_mm"]), float(c["far_mm"]), float(c["over_mm"])
            place = _wall_place(c.get("from") or [], scene)
            if place == "wall" and over > 0 and far >= near:
                # the hex core's fill already grows as min(far, wall + rate x distance) from the wall
                plan["wall_m"], plan["far_m"] = near * m, far * m
                plan["growth_rate"] = max((far - near) / over, 0.01)
                plan["min_m"] = min(float(plan.get("min_m") or near * m), near * m)
                plan["wall_why"] = "the engineer's graded size"
                done(f"{near:g} mm at the wall, growing to {far:g} mm {over:g} mm out")
            elif place == "faces" and _faces_of(c.get("from") or [], scene):
                faces = _faces_of(c.get("from") or [], scene)
                plan.setdefault("_face_sizes", []).append({"id": cid, "faces": faces, "mm": near})
                done(f"{near:g} mm on {', '.join(faces)}, growing back to the wall's cells at the wall stage's own "
                     f"rate (0.3 mm per mm), not to {far:g} mm over {over:g} mm: the hex core grades from faces at "
                     "one rate")
            else:
                done("the hex core grades from the wall or from faces: a region, an edge alone or a size that "
                     "shrinks outward is not graded here", ok=False)
        elif op == "expression_size":
            done("the hex core takes no formula size: give it as a size on faces or a graded size from the wall",
                 ok=False)
        elif op == "domain":
            far = c.get("far_cell_mm")
            if far:
                plan["far_m"] = max(float(far) * m, float(plan.get("wall_m") or 0.0))
            done(_domain_words(plan, c), ok=not (c.get("bottom") and c.get("top") is not None
                                                  and abs(float(c["bottom"]) - float(c["top"])) > 1e-9
                                                  and not plan.get("ground")))
        elif op == "ground":
            if not c.get("on", True):
                done("no ground: the body is in free air" if not plan.get("ground") else
                     "the run's own ground stays: it was declared with the job", ok=not plan.get("ground"))
            elif plan.get("ground"):
                g = plan["ground"]
                done(f"the body stands on the ground: the box's floor across {'xyz'[int(g['axis'])]} under it, at "
                     f"{float(g['at_m']) * 1e3:.4g} mm (where the body meets it: {g.get('contact')})"
                     + ("; the box has its own inlet, outlet, sides and top" if plan.get("box_patches") else ""))
            else:
                done("no ground was laid: " + str(plan.get("_ground_note") or "the hex core could not lay it"),
                     ok=False)
        elif op == "optimise":
            method = str(c.get("method") or "")
            if method == "straight_midsides":
                done("the hex core's cells are linear (no midside nodes), so they are straight already")
            else:
                done(f"the hex core has no {method} pass; its own shape mend runs on every build instead (checkMesh's "
                     "skewed faces mended where they are by moving the inner points round them, the wall never "
                     "moved, and cells past the limits rebuilt locally), so this asks nothing more of it", ok=False)
        elif op == "mesh_faces_as_one":
            faces = [str(f) for f in c.get("faces") or [] if str(f) in {x["id"] for x in scene["faces"]}]
            plan.setdefault("_as_one", []).append({"id": cid, "faces": faces})
            done(f"{', '.join(faces)} meshed as one surface on the wall (gmsh compound): no cells forced along the "
                 "curves between them; the built wall says whether gmsh took it")
        elif op == "auto_refinement":
            if not c.get("on", True):
                what = {str(k) for k in c.get("what") or ("curvature", "sharp_edges", "thin")}
                off = []
                if "curvature" in what:
                    plan["curvature_points"] = 0
                    off.append("curved faces")
                if "sharp_edges" in what:
                    plan["sharp_edges"] = False
                    off.append("sharp edges")
                if "thin" in what:
                    plan["thin_edges"] = False
                    off.append("thin edges (half their thickness)")
                part = [r for r in c.get("where") or ["all"] if str(r) != "all"]
                warn = ""
                if "thin" in what or "sharp_edges" in what:
                    # the user's choice wins; the cost is said before the build (a 0.6 mm trailing edge under 5 mm
                    # cells: checkMesh's non-orthogonality 67 -> 81 degrees on the lab wing)
                    warn = ("; expect worse cell shapes at thin and sharp edges (cells several times their "
                            "thickness there)")
                done(f"the refinement on {', '.join(off)} is off on the whole wall" + warn
                     + (f" (the hex core switches it for the whole wall, not only {', '.join(map(str, part))}: to "
                        "keep it elsewhere, size those places instead)" if part else ""), ok=not part)
            else:
                ppc = c.get("points_per_circle")
                if ppc:
                    plan["curvature_points"] = int(ppc)
                note = (f"curved faces get {int(ppc)} cells round a full circle" if ppc else
                        "the hex core refines curved and thin places on its own")
                if c.get("elements_through_thickness"):
                    note += ("; the cells through a thin wall are the hex core's own (half the local thickness), "
                             "not a setting")
                done(note)
    groups = [g for g in groups if g["faces"]]
    if groups:
        _layer_groups(plan, groups, whole, applied)
    # EVERY COMMAND GETS A ROW: one the hex core has no setting for is said, never dropped
    rowed = {r.get("id") for r in applied}
    for c in controls:
        if c.get("id") not in rowed and c.get("op") != "engine":
            applied.append({"id": c.get("id"), "op": c.get("op"), "done": False,
                            "note": f"the hex core has no setting for {str(c.get('op')).replace('_', ' ')}; nothing "
                                    "changed for it"})
    return plan


def _domain_words(plan: dict[str, Any], c: dict[str, Any]) -> str:
    """The box the hex core planned, side by side with what the command asked (mm)."""
    ax, sign = int(plan.get("flow_axis") or 0), int(plan.get("flow_sign") or 1)
    bmin, bmax = plan.get("body_min") or [0, 0, 0], plan.get("body_max") or [0, 0, 0]
    dmin, dmax = plan.get("domain_min") or [0, 0, 0], plan.get("domain_max") or [0, 0, 0]
    up = (float(bmin[ax]) - float(dmin[ax])) if sign > 0 else (float(dmax[ax]) - float(bmax[ax]))
    down = (float(dmax[ax]) - float(bmax[ax])) if sign > 0 else (float(bmin[ax]) - float(dmin[ax]))
    g = plan.get("ground") or {}
    vert = int(g["axis"]) if g else 2 if ax != 2 else 1
    side = next(i for i in range(3) if i not in (ax, vert))
    sides = min(float(bmin[side]) - float(dmin[side]), float(dmax[side]) - float(bmax[side]))
    top, bottom = float(dmax[vert]) - float(bmax[vert]), float(bmin[vert]) - float(dmin[vert])
    ruler = float(plan.get("ruler_m") or 0) * 1e3
    words = (f"the box reaches {up * 1e3:.4g} mm upstream, {down * 1e3:.4g} mm downstream, {sides * 1e3:.4g} mm to "
             f"the sides, {top * 1e3:.4g} mm above" + ("" if g else f" and {bottom * 1e3:.4g} mm below")
             + f" the body (its length along the flow, {ruler:.4g} mm, is the unit the margins are kept in)")
    if plan.get("blockage"):
        words += "; it was widened where the body would block too much of the flow"
    if c.get("far_cell_mm"):
        words += f"; far cells {float(plan['far_m']) * 1e3:.4g} mm"
    if c.get("bottom") and not g and c.get("top") is not None and abs(float(c["bottom"]) - float(c["top"])) > 1e-9:
        words += ("; the hex core keeps the box the same distance above and below a body in free air, so "
                  f"{float(c['top']):g} is used for both (a ground would lay the floor where the body meets it)")
    return words


def _with_ground(state: dict[str, Any], c: dict[str, Any] | None, dom: dict[str, Any] | None) -> dict[str, Any]:
    """The run's state with the engineer's ground (named 'ground', under the up axis it gave) and the box split it
    asked: the intake's own records, so the hex core lays them as it lays a declared ground (driver.ground_of)."""
    from meshpipeline.engines.ground_plane import is_ground
    s = dict(state)
    rows = [dict(p) for p in s.get("intake_patches") or [] if isinstance(p, dict)]
    if c is not None:
        rows = [p for p in rows if not is_ground(str(p.get("name") or ""), str(p.get("type") or ""))]
        if c.get("on", True):
            rows.append({"name": "ground", "type": "wall"})
            s["up_axis"] = str(c.get("up") or s.get("up_axis") or "+z")
    if dom is not None and dom.get("split_box"):
        names = {str(p.get("type") or "") for p in rows}
        rows += [p for p in ({"name": "inlet", "type": "inlet"}, {"name": "outlet", "type": "outlet"},
                             {"name": "sides", "type": "patch"}, {"name": "top", "type": "patch"})
                 if p["type"] not in names or p["name"] in ("sides", "top")]
    s["intake_patches"] = rows
    return s


def _region_m(r: dict[str, Any]) -> dict[str, Any] | None:
    """A region in metres, as the hex core's regions take it: box, sphere (a point with a radius is a sphere), or
    cylinder."""
    m = 1e-3
    try:
        if r.get("box"):
            return {"box": [float(v) * m for v in r["box"]]}
        if r.get("sphere"):
            return {"sphere": [float(v) * m for v in r["sphere"]]}
        if r.get("point") and r.get("radius_mm"):
            return {"sphere": [float(v) * m for v in r["point"]] + [float(r["radius_mm"]) * m]}
        if r.get("cylinder"):
            return {"cylinder": [float(v) * m for v in r["cylinder"]]}
    except (TypeError, ValueError):
        return None
    return None


def _region_words(r: dict[str, Any]) -> str:
    if r.get("box"):
        return "the box " + ", ".join(f"{float(v):g}" for v in r["box"]) + " mm"
    if r.get("sphere"):
        return f"the sphere of {float(r['sphere'][3]):g} mm round ({', '.join(f'{float(v):g}' for v in r['sphere'][:3])})"
    if r.get("point"):
        return f"{float(r['radius_mm']):g} mm round ({', '.join(f'{float(v):g}' for v in r['point'])})"
    return f"the cylinder of {float(r['cylinder'][6]):g} mm radius"


def _edge_ids(scene: dict[str, Any]) -> set[str]:
    return {e["id"] for e in scene.get("edges") or []}


def _stack(c: dict[str, Any], plan: dict[str, Any]) -> tuple[int, float, float]:
    """(count, growth, first layer in metres) of one layers command, the plan's own where it leaves one out."""
    n = int(c["count"]) if c.get("count") is not None else int(plan.get("layers") or 0)
    g = float(c.get("growth") or plan.get("layer_growth") or 1.2)
    if c.get("first_mm"):
        first = float(c["first_mm"]) * 1e-3
    elif c.get("total_mm") and n > 0:
        total = float(c["total_mm"]) * 1e-3
        first = total * (g - 1.0) / (g ** n - 1.0) if abs(g - 1.0) > 1e-9 else total / n
    else:
        first = float(plan.get("first_m") or 0.0)
    return n, g, first


def _faces_of(where: list[Any], scene: dict[str, Any]) -> list[str]:
    """The scene's face ids a place list names: faces as named, a part as all of its faces (edges name no wall)."""
    ids = {f["id"] for f in scene["faces"]}
    out: list[str] = []
    for r in where:
        r = str(r)
        got = [r] if r in ids else [f["id"] for f in scene["faces"] if r in (f.get("parts") or [])]
        out += [f for f in got if f not in out]
    return out


def _layer_groups(plan: dict[str, Any], groups: list[dict[str, Any]], whole: dict[str, Any] | None,
                  applied: list[dict[str, Any]]) -> None:
    """LAYERS ON CHOSEN FACES (CFDREQ-64 on the hex core): each group's own count and first layer on its faces, the
    rest of the wall the whole-wall layers when a command set them, else none. The stack the mesher grows is the
    tallest asked; each wall spot holds its own group's count (bodyfit_mesh.group_layers). The hex core grows one rate
    on the whole wall: a group asking another is told so."""
    m = 1e-3
    rest = whole or {"count": 0, "first_m": float(plan.get("first_m") or 0.0),
                     "growth": float(plan.get("layer_growth") or 1.2)}
    layered = [g for g in groups if g["count"] > 0] + ([rest] if rest["count"] > 0 else [])
    n = max((g["count"] for g in layered), default=0)
    # EACH GROUP ITS OWN GROWTH: the stack is planned from the thickest first layer at the fastest growth asked, so
    # every group's own column (its count, first layer and growth) fits under it and is re-spaced down to its own top
    growth = max((float(g["growth"]) for g in layered), default=float(rest["growth"]))
    first = max((g["first_m"] for g in layered), default=float(plan.get("first_m") or 0.0))
    plan.update(layers=n, layer_growth=growth, first_m=first, layers_typed=True,
                layer_groups=[{"id": g["id"], "faces": g["faces"], "count": g["count"], "first_m": g["first_m"],
                               "growth": float(g["growth"])} for g in groups],
                layers_rest=int(rest["count"]), layers_rest_first_m=float(rest["first_m"]),
                layers_rest_growth=float(rest["growth"]))
    said = [f"{g['count']} on {', '.join(g['faces'])}" + (f" (first {g['first_m'] / m:.3g} mm, growing "
                                                          f"{float(g['growth']):g})" if g["count"] else "")
            for g in groups]
    said.append(f"{rest['count']} on the rest of the wall (growing {float(rest['growth']):g})" if rest["count"]
                else "none on the rest of the wall")
    plan["layer_words"] = f"layers {'; '.join(said)} (the engineer's layers)"



def _stage(job: dict[str, Any], ws: Path, scene_npz: Path) -> None:
    import numpy as np

    from meshpipeline.cad.stl_io import write_stl_binary
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD, CAD_STEM

    cad = Path(job["cad"])
    dst = ws / f"{CAD_STEM}{cad.suffix.lower()}"
    shutil.copy2(cad, dst)
    (ws / CAD_RECORD).write_text(json.dumps({"file": dst.name, "to_metres": float(job.get("unit_to_mm") or 1.0) * 1e-3}))
    a = np.load(scene_npz)
    tris = a["X"][a["T"]] * 1e-3
    write_stl_binary(ws / "input.stl", tris)


def _wall_facts(ws: Path, scene: dict[str, Any], scene_npz: Path, wall: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Sizes on the wall as built (each wall face's mean edge length, mm), given to the CAD face it lies on."""
    import numpy as np

    from meshpipeline.engines.bodyfit.polymesh_surface import read_boundary_faces, read_boundary_patches, read_points

    pm = ws / "constant" / "polyMesh"
    patch = next(p for p in read_boundary_patches(pm) if p["name"] == wall)
    P = np.asarray(read_points(pm), dtype=float) * 1e3
    faces = read_boundary_faces(pm, patch["start_face"], patch["n_faces"])
    C = np.zeros((len(faces), 3))
    H = np.zeros(len(faces))
    tri_rows: list[list[int]] = []
    tri_owner: list[int] = []
    for i, f in enumerate(faces):
        v = P[f]
        C[i] = v.mean(axis=0)
        H[i] = float(np.linalg.norm(np.roll(v, -1, axis=0) - v, axis=1).mean())
        for j in range(1, len(f) - 1):
            tri_rows.append([f[0], f[j], f[j + 1]])
            tri_owner.append(i)
    a = np.load(scene_npz)
    SX, ST, SF = a["X"], a["T"], a["F"]
    cent = SX[ST].mean(axis=1)
    try:
        from scipy.spatial import cKDTree
        owner_face = SF[cKDTree(cent).query(C)[1]]
    except ImportError:
        owner_face = np.empty(len(C), dtype=np.int64)
        for s in range(0, len(C), 2000):
            d = np.linalg.norm(C[s:s + 2000, None, :] - cent[None, :, :], axis=2)
            owner_face[s:s + 2000] = SF[d.argmin(axis=1)]
    from meshpipeline.engineer.gmsh_facts import _stats

    out: dict[str, Any] = {"parts": {}, "faces": {}, "edges": {}}
    for f in scene["faces"]:
        tag = int(str(f["id"])[1:])
        out["faces"][f["id"]] = _stats(H[owner_face == tag])
    for p in scene["parts"]:
        tags = [int(str(f["id"])[1:]) for f in scene["faces"] if p["id"] in (f.get("parts") or [])]
        out["parts"][p["id"]] = _stats(H[np.isin(owner_face, tags)])
    # SIZES ALONG EDGES: the wall faces whose centre lies within their own size of an edge's points, given to the edge
    L, Lc = (a["L"], a["Lc"]) if "L" in a.files else (np.zeros((0, 3)), np.zeros(0, dtype=np.int64))
    if len(L):
        try:
            from scipy.spatial import cKDTree
            d, j = cKDTree(L).query(C)
            on = d <= H
            for e in scene.get("edges") or []:
                sel = on & (Lc[j] == int(str(e["id"])[1:]))
                if sel.any():
                    out["edges"][e["id"]] = _stats(H[sel])
        except ImportError:
            pass
    used = np.unique(np.asarray(tri_rows, dtype=np.int64)) if tri_rows else np.zeros(0, dtype=np.int64)
    remap = np.full(len(P), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    arrays = {"C": C, "H": H, "O": owner_face.astype(np.int64), "MX": P[used],
              "MT": remap[np.asarray(tri_rows, dtype=np.int64)] if tri_rows else np.zeros((0, 3), dtype=np.int64),
              "MF": owner_face[np.asarray(tri_owner, dtype=np.int64)] if tri_owner else np.zeros(0, dtype=np.int64)}
    return out, arrays


def _from_base(base: Path, ws: Path) -> bool:
    """The run's staged inputs copied into this build's case (files only; the run's own outputs left behind)."""
    if not base.is_dir():
        return False
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    copied = 0
    for f in base.iterdir():
        if f.is_file() and f.name not in NOT_INPUTS and not f.name.endswith(".log"):
            shutil.copy2(f, ws / f.name)
            copied += 1
    return copied > 0 and ((ws / CAD_RECORD).exists() or (ws / "input.stl").exists())


def _plan(job: dict[str, Any]) -> None:
    out = Path(job["out"])
    ws = out / "case"
    shutil.rmtree(ws, ignore_errors=True)
    ws.mkdir(parents=True, exist_ok=True)
    controls = list(job.get("controls") or [])
    scene_path = Path(job["scene"])
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    result: dict[str, Any] = {"ok": False, "planned": False, "engine": "bodyfit", "applied": [], "notes": [],
                              "error": ""}
    try:
        from meshpipeline.engines.bodyfit import plan as P
        from meshpipeline.engines.bodyfit.driver import GroundUnusable, plan_case
        from meshpipeline.engines.bodyfit.staging import CAD_RECORD

        base = str(job.get("base") or "")
        if not (base and _from_base(Path(base), ws)):
            _stage(job, ws, scene_path.with_suffix(".npz"))
        state = dict(job.get("state") or {})
        flow = next((str(c["direction"]) for c in reversed(controls) if c.get("op") == "flow"), "")
        if flow:      # the hex core reads a declared flow axis from the far-field request, beside what the run set
            ffp = ws / "far_field_request.json"
            try:
                ff = json.loads(ffp.read_text()) if ffp.exists() else {}
            except ValueError:
                ff = {}
            ffp.write_text(json.dumps({**(ff if isinstance(ff, dict) else {}), "flow_axis": flow}))
        wrap = ""
        if not (ws / CAD_RECORD).exists():
            from meshpipeline.engines.bodyfit.wrapped_run import REASON_STL
            wrap = REASON_STL
        gnd = next((c for c in reversed(controls) if c.get("op") == "ground"), None)
        dom = next((c for c in reversed(controls) if c.get("op") == "domain"), None)
        if gnd is not None or (dom is not None and dom.get("split_box")):
            state = _with_ground(state, gnd, dom)
        ground_note = ""
        try:
            plan = plan_case(ws, state, wrap_reason=wrap)
        except GroundUnusable as exc:
            if gnd is None:
                result["error"] = str(exc)
                return
            # LOCAL FIX, NEVER FATAL: the engineer's ground cannot lie under this flow - planned in free air, said
            ground_note = str(exc)
            state = _with_ground(state, {"on": False}, dom)
            plan = plan_case(ws, state, wrap_reason=wrap)
        if plan is None:
            result["error"] = "the hex core found no closed wall to plan on"
            return
        sides = {k: v for k, v in (dom or {}).items() if k in ("upstream", "downstream", "sides", "top", "bottom")
                 and v}
        if sides:
            # THE ENGINEER'S BOX: its margins in the planner's unit (the body's length along the flow), then planned
            # again so the box, the wake and the estimate all follow
            ruler = float(plan.get("ruler_m") or 0.0)
            lengths = str(dom.get("unit") or "mm") == "lengths"
            ext = {key: (float(sides[k]) if lengths else float(sides[k]) * 1e-3 / max(ruler, 1e-12))
                   for k, key in (("upstream", "upstream"), ("downstream", "downstream"), ("sides", "lateral"),
                                  ("top", "vertical")) if k in sides}
            if "bottom" in sides and "vertical" not in ext:
                ext["vertical"] = float(sides["bottom"]) if lengths else float(sides["bottom"]) * 1e-3 / max(ruler, 1e-12)
            ffp = ws / "far_field_request.json"
            try:
                ff = json.loads(ffp.read_text()) if ffp.exists() else {}
            except ValueError:
                ff = {}
            ff = ff if isinstance(ff, dict) else {}
            ff["requested_extents"] = {**(ff.get("requested_extents") or {}), **ext}
            ffp.write_text(json.dumps(ff))
            plan = plan_case(ws, state, wrap_reason=wrap) or plan
        if ground_note:
            plan["_ground_note"] = ground_note
        plan = plan_overrides(plan, controls, scene, result["applied"])
        if plan.get("layer_groups"):
            _write_groups(ws, plan, scene, scene_path.with_suffix(".npz"))
        if plan.get("_face_sizes") or plan.get("_edge_sizes") or plan.get("_as_one"):
            _write_marks(plan, scene_path.with_suffix(".npz"), scene)
        P.write_spec(ws, plan)
        write_json(out / "plan.json", plan)
        result["notes"].append(P.plan_words(plan))
        result["planned"] = True
    except Exception as exc:      # noqa: BLE001 - one bad build is reported, never fatal to the run
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        write_json(out / "result.json", result)


#: each layer group's faces as triangles (metres), beside the case's inputs (bodyfit_mesh.group_layers reads them)
GROUP_STL = "layer_group_{}.stl"


def _ascii_stl(path: Path, tris) -> None:
    rows = ["solid g"]
    for t in tris:
        rows.append("facet normal 0 0 0\nouter loop\n" + "\n".join(f"vertex {x:.9g} {y:.9g} {z:.9g}" for x, y, z in t)
                    + "\nendloop\nendfacet")
    rows.append("endsolid g")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(rows) + "\n")


def _write_marks(plan: dict[str, Any], scene_npz: Path, scene: dict[str, Any] | None = None) -> None:
    """Sizes on faces, bands along edges and faces meshed as one, as the hex core's face marks (bodyfit/mark_sizing,
    VER-mark7): points over each face's triangles in metres, in the wall's frame (an edge's marks: the faces either
    side, and the edge's own points it is held along); a later size on a face replaces an earlier one there."""
    import math

    import numpy as np

    from meshpipeline.engines import cfd_picked as CP
    from meshpipeline.engines.bodyfit import mark_sizing as MKS
    asks = plan.pop("_face_sizes", [])
    a = np.load(scene_npz)
    X, T, F = a["X"] * 1e-3, a["T"], a["F"]
    L = a["L"] * 1e-3 if "L" in a.files else np.zeros((0, 3))
    Lc = a["Lc"] if "Lc" in a.files else np.zeros(0, dtype=np.int64)

    def points(faces: list[str]) -> list | None:
        t = X[T[np.isin(F, [int(str(f)[1:]) for f in faces])]]
        if not len(t):
            return None
        area = float(0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum())
        h = max(math.sqrt(max(area, 1e-30) / MKS.MAX_POINTS) * 1.5, float(plan.get("wall_m") or 0.0) / 8.0, 1e-6)
        pts = CP._samples(t, h)
        while len(pts) > MKS.MAX_POINTS:
            h *= 1.5
            pts = CP._samples(t, h)
        return np.round(pts, 9).tolist()
    taken: set[str] = set()
    marks = []
    for s in reversed(asks):
        faces = [f for f in s["faces"] if f not in taken]
        taken.update(faces)
        if not faces:
            continue
        pts = points(faces)
        if pts is None:
            continue
        marks.append({"id": str(s["id"]), "what": "size", "mm": float(s["mm"]), "factor": None, "faces": faces,
                      "pts_m": pts})
    marks.reverse()
    beside = {e["id"]: list(e.get("faces") or []) for e in (scene or {}).get("edges") or []}
    for s in plan.pop("_edge_sizes", []):
        for e in s["edges"]:
            line = L[Lc == int(str(e)[1:])]
            faces = beside.get(e) or []
            pts = points(faces) if faces else None
            if not len(line) or pts is None:
                continue
            # the edge's points about a fifth of the size apart, so the band follows the whole edge
            seg = np.linalg.norm(np.diff(line, axis=0), axis=1)
            if len(seg) and float(seg.max()) > float(s["mm"]) * 1e-3 / 5:
                fine = [line[0]]
                for p, q in zip(line[:-1], line[1:], strict=True):
                    n = max(int(math.ceil(float(np.linalg.norm(q - p)) / (float(s["mm"]) * 1e-3 / 5))), 1)
                    fine += [p + (q - p) * (k / n) for k in range(1, n + 1)]
                line = np.asarray(fine)
            marks.append({"id": str(s["id"]), "what": "size", "mm": float(s["mm"]), "factor": None, "faces": faces,
                          "edge": e, "pts_m": pts, "line_m": np.round(line, 9).tolist()})
    for s in plan.pop("_as_one", []):
        pts = points(s["faces"]) if len(s["faces"]) >= 2 else None
        if pts is not None:
            marks.append({"id": str(s["id"]), "what": MKS.AS_ONE, "mm": None, "factor": None, "faces": s["faces"],
                          "pts_m": pts})
    if marks:
        plan[MKS.PLAN_KEY] = marks
        plan["min_m"] = min([float(plan.get("min_m") or 1e9)] + [float(mk["mm"]) * 1e-3 for mk in marks
                                                                 if mk.get("mm")])


def _write_groups(ws: Path, plan: dict[str, Any], scene: dict[str, Any], scene_npz: Path) -> None:
    """Each layer group's faces (and the rest of the wall, `rest`) written as triangles in metres in the case; the
    group's record names its file."""
    import numpy as np

    a = np.load(scene_npz)
    X, T, F = a["X"] * 1e-3, a["T"], a["F"]
    taken: set[str] = set()
    for k, g in enumerate(plan["layer_groups"], start=1):
        tags = [int(str(f)[1:]) for f in g["faces"]]
        g["file"] = GROUP_STL.format(k)
        _ascii_stl(ws / g["file"], X[T[np.isin(F, tags)]])
        taken.update(g["faces"])
    rest = [int(str(f["id"])[1:]) for f in scene["faces"] if f["id"] not in taken]
    plan["layers_rest_faces"] = [f"F{t}" for t in rest]
    if rest:
        plan["layers_rest_file"] = GROUP_STL.format("rest")
        _ascii_stl(ws / plan["layers_rest_file"], X[T[np.isin(F, rest)]])


def _group_layers(ws: Path, plan: dict[str, Any]) -> list[dict[str, Any]]:
    """THE LAYERS EACH GROUP GOT, measured on the built case (engines/cfd_layers_here.measure): on its faces, the
    median count, the share of their area with every asked layer and with any layer. The rest of the wall the same."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import group_cover
    return list(group_cover(ws, plan).get("layer_group_cover") or [])


#: the share of the box's span, measured from the body's box, past which a cell counts as far out
FAR_SHARE = 0.5


#: a region holds its size when at most this share of its cells is coarser than asked (cells straddling its edge)
REGION_OVER_PCT = 1.0


def _air_cells(ws: Path, plan: dict[str, Any]):
    """THE CELLS IN THE AIR as built: every cell's centre and its cube-equivalent size (the edge of a cube of its
    volume, mm), and the sizes by where they are - near the body (within two wall cells of its box), in the planner's
    wake box, far out, and in each refinement region. None when the mesh cannot be read."""
    import numpy as np

    try:
        from meshpipeline.engines import cfd_cell_measures as CM
        mesh = CM.read(ws)
        if mesh is None:
            return None
        V, C = CM.volumes_and_centres(mesh)
    except Exception:  # noqa: BLE001 - the air's sizes are a measure less; the build stands
        return None
    C = np.asarray(C, float) * 1e3
    Hc = np.cbrt(np.clip(np.asarray(V, float), 0.0, None)) * 1e3
    from meshpipeline.engineer.gmsh_facts import _stats
    from meshpipeline.engineer.mesh_facts import MeshFacts
    m = 1e3
    bmin, bmax = np.asarray(plan.get("body_min") or [0, 0, 0]) * m, np.asarray(plan.get("body_max") or [0, 0, 0]) * m
    dmin, dmax = np.asarray(plan.get("domain_min") or bmin / m) * m, np.asarray(plan.get("domain_max") or bmax / m) * m
    gap = np.maximum(np.maximum(bmin - C, C - bmax), 0.0).max(axis=1)
    reach = float((np.maximum(bmin - dmin, dmax - bmax)).max())
    out: dict[str, Any] = {"measure": "cube-equivalent size: the edge of a cube of the cell's volume (mm)",
                           "all": _stats(Hc), "near_body": _stats(Hc[gap <= 2.0 * float(plan.get("wall_m") or 0) * m]),
                           "far_out": _stats(Hc[gap >= FAR_SHARE * reach])}
    if plan.get("wake_min") and plan.get("wake_max"):
        lo, hi = np.asarray(plan["wake_min"]) * m, np.asarray(plan["wake_max"]) * m
        out["wake_box"] = _stats(Hc[np.all((C >= lo) & (C <= hi), axis=1)])
    probe = MeshFacts.__new__(MeshFacts)
    rows = []
    for r in plan.get("regions") or []:
        ref = {k: [float(v) * m for v in r[k]] for k in ("box", "sphere", "cylinder") if r.get(k)}
        inside = Hc[probe._inside(ref, C)]
        got = _stats(inside)
        asked = float(r["m"]) * m
        # coarser than asked for certain: a cell whose cube-equivalent size alone is past the ask (a tetrahedron's
        # edge is about twice its cube-equivalent size, so this never calls a cell coarse that is not)
        over = float((inside > asked).mean() * 100.0) if len(inside) else 0.0
        rows.append({"id": r.get("id"), **ref, "asked_mm": round(asked, 5), "built": got,
                     "over_asked_pct": round(over, 2),
                     "held": bool(len(inside)) and over <= REGION_OVER_PCT})
    if rows:
        out["regions"] = rows
    return C.astype(np.float32), Hc.astype(np.float32), out


def _find(rec: Any, key: str) -> Any:
    """The first value under `key` anywhere in a nested report."""
    if isinstance(rec, dict):
        if key in rec:
            return rec[key]
        rec = list(rec.values())
    if isinstance(rec, list):
        for v in rec:
            got = _find(v, key)
            if got is not None:
                return got
    return None


def _built_marks(ws: Path, plan: dict[str, Any], applied: list[dict[str, Any]]) -> None:
    """What the wall stage made of the marks, on each command's row: a size, band or group of faces it did not find
    on the wall is said as not done there (the plan only planned it)."""
    try:
        from meshpipeline.engines.bodyfit.runner import REPORT_FILE
        rep = json.loads((ws / REPORT_FILE).read_text())
    except (OSError, ValueError, ImportError):
        return
    found = {str(m.get("id")): m for m in _find(rep, "marks_found") or []}
    joined = {str(g.get("id")): g for g in _find(rep, "as_one") or []}
    built = {str(m.get("id")): m for m in (rep.get("surface") or {}).get("marks") or [] if isinstance(m, dict)}
    for mk in plan.get("marks") or []:
        mid = str(mk.get("id"))
        row = next((r for r in applied if str(r.get("id")) == mid), None)
        if row is None or not row.get("done"):
            continue
        if mk.get("what") == "as_one":
            g = joined.get(mid)
            if not g or g.get("not_set") or len(g.get("surfaces") or []) < 2:
                row["done"] = False
                row["note"] += " - but the wall stage did not set them as one (gmsh found fewer than two of them " \
                               "on the wall, or refused the group); they were meshed as drawn"
        elif mid in found and not (found[mid].get("surfaces")):
            row["done"] = False
            row["note"] += " - but the wall stage did not find those faces on the wall, so they kept the wall's cells"
        elif mk.get("what") == "size" and mid in built:
            row["note"] += _size_miss(built[mid], plan)


#: a size held within this share of the ask is as asked
SIZE_TOLERANCE = 0.25


def _size_miss(m: dict[str, Any], plan: dict[str, Any]) -> str:
    """What the built wall made of one size (VER-mark7's built_mm against target_mm), said when it missed: finer than
    asked is the curved-face refinement holding the cells to the shape (the engineer can switch it off or lower its
    points per circle); coarser is said with the number."""
    try:
        got, want = float(m["built_mm"]), float(m["target_mm"])
    except (KeyError, TypeError, ValueError):
        return ""
    if want <= 0 or abs(got - want) <= SIZE_TOLERANCE * want:
        return f" (built {got:.3g} mm)"
    if got < want:
        pts = plan.get("curvature_points")
        return (f" - built {got:.3g} mm there, finer than asked: the refinement on curved faces"
                + (f" ({int(pts)} points per circle)" if pts else "")
                + " keeps cells finer to follow the shape; switching it off (or fewer points per circle) lets "
                  f"{want:g} mm hold")
    return f" - built {got:.3g} mm there, coarser than the {want:g} mm asked"


def _measure(job: dict[str, Any]) -> None:
    import numpy as np

    out = Path(job["out"])
    ws = out / "case"
    scene_path = Path(job["scene"])
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    scene_npz = scene_path.with_suffix(".npz")
    result: dict[str, Any] = {**_result(out), "ok": False, "engine": "bodyfit", "error": ""}
    result.setdefault("applied", [])
    result.setdefault("notes", [])
    try:
        plan = json.loads((out / "plan.json").read_text())
        q = json.loads((ws / "mesh_quality.json").read_text())
        facts, arrays = _wall_facts(ws, scene, scene_npz, str(plan.get("wall_name") or "wall"))
        kinds = {k: int(q[k]) for k in ("hexahedra", "prisms", "pyramids", "tetrahedra", "polyhedra") if q.get(k)}
        facts.update(kinds=kinds, elements=int(q.get("cells") or sum(kinds.values())), nodes=None, order=1,
                     engine="bodyfit")
        facts["quality"] = {"metric": "OpenFOAM checkMesh (wall sizes measured on the wall faces)",
                            "min": None, "inverted": len(q.get("fatal") or []),
                            "max_non_ortho": q.get("max_non_ortho"), "max_skewness": q.get("max_skewness"),
                            "mesh_ok": bool(q.get("mesh_ok"))}
        built = (q.get("layer_built") or {}).get("median_built")
        if built is None:
            built = q.get("layers_mean")
        if built is not None:
            facts["layers"] = {"all": float(built), **{p["id"]: float(built) for p in scene["parts"]},
                               **{f["id"]: float(built) for f in scene["faces"]}}
        if plan.get("layer_groups"):
            # LAYERS ON CHOSEN FACES: each face is given its own group's measured layers, never the wall's mean
            rows = _group_layers(ws, plan)
            facts["layer_groups"] = rows
            facts.setdefault("layers", {})
            facts["layer_cover"] = {}
            for r in rows:
                for f in r["faces"]:
                    if r.get("median") is not None:
                        facts["layers"][f] = float(r["median"])
                    if r.get("any_pct") is not None:
                        facts["layer_cover"][f] = float(r["any_pct"])
        _built_marks(ws, plan, result["applied"])
        facts["cfd"] = {"wall_cell_mm": round(float(plan["wall_m"]) * 1e3, 5),
                        "far_cell_mm": round(float(plan["far_m"]) * 1e3, 4),
                        "layer_coverage_pct": q.get("layer_coverage_pct"), "route": (q.get("bodyfit") or {}).get("route")}
        air = _air_cells(ws, plan)
        if air is not None:
            arrays["VC"], arrays["VH"], facts["air"] = air
            for reg in facts["air"].get("regions") or []:
                # each region's row says what the air there was built at
                row = next((r for r in result["applied"] if str(r.get("id")) == str(reg.get("id"))), None)
                if row is None or not row.get("done") or "built in the air" in str(row.get("note")):
                    continue
                b = reg.get("built") or {}
                row["note"] += (f" - built in the air: {reg['over_asked_pct']:g}% of its "
                                f"{int(b.get('count') or 0):,} cells coarser than asked"
                                + ("" if reg.get("held") else f", the largest {float(b.get('max') or 0):.3g} mm "
                                   "(cube-equivalent); a smaller cell there or a region reaching past it holds more"))
        np.savez_compressed(out / "mesh_facts.npz", **arrays)
        write_json(out / "mesh_facts.json", facts)
        result.update(ok=True, elements=facts["elements"], mesh_path=str(ws / "constant" / "polyMesh"),
                      facts_path=str(out / "mesh_facts.json"), arrays_path=str(out / "mesh_facts.npz"))
    except Exception as exc:      # noqa: BLE001 - one bad build is reported, never fatal to the run
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        write_json(out / "result.json", result)


def main(argv: list[str]) -> int:
    verb, job_path = argv[1], argv[2]
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    Path(job["out"]).mkdir(parents=True, exist_ok=True)
    if verb == "plan":
        _plan(job)
        return 0
    if verb == "measure":
        _measure(job)
        return 0
    if verb == "scene":
        from meshpipeline.engineer.routes.gmsh_fea import _scene
        _scene(job)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
