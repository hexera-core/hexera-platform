# Responsibility: The hex core CFD route (engines/bodyfit) for the engineer: the platform's own hex core planner and runner, with the engineer's commands written over the plan's numbers, then the built mesh measured the same way as every other route.
# Owns: the child program (`python -m meshpipeline.engineer.routes.hexcore plan|measure <job.json>`): staging, the command-to-plan mapping, the measures of the delivered OpenFOAM mesh; and the parent's build, which sends each planned case to the mesh machine (contracts/mesh_execution) - CFD meshes where OpenFOAM is, never on the worker.
# Boundaries: the hex core decides nothing new here - its planner fills what the engineer did not command and its runner
#             builds as always. What it has no setting for (a size on one face, an edge) comes back as not done, in
#             plain words, so the engineer can choose another engine or tell the user.
# Collaborates with: engines/bodyfit/driver.plan_case, engines/bodyfit/runner._run_bodyfit_local, engines/bodyfit/plan.write_spec, engineer/routes/gmsh_fea.py (scene facts), engineer/mesh_facts.py.
from __future__ import annotations

import json
import math
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from meshpipeline.engineer.routes.base import STALL_S, STALLED, BuildResult, run_child, write_json
from meshpipeline.engineer.routes.gmsh_cfd import GmshCfd

MODULE = "meshpipeline.engineer.routes.hexcore"
#: what the hex core planner reads of the run's state (engines/bodyfit/driver.plan_case, ground_of, may_wrap): the
#: openings and ground the user marked, the up axis, the flow's kind - never the user's words or a fidelity pick read
#: from them (the audit, 16 Dec: those are the engineer's to read, and reach a build only as its commands)
PLAN_STATE = ("intake_patches", "up_axis", "flow_topology")
#: the run's own outputs in a staged workspace - never copied into a build's case (each build writes its own)
NOT_INPUTS = ("mesh_quality.json", "bodyfit_spec.json", "bodyfit_report.json", "bodyfit_outcome.json",
              ".native_pass", "result.json")
#: THE ENGINEER'S COMMANDS ONLY (the audit, 16 Dec; Areen: Opus governs, nothing hard-coded): a build's case carries no
#: reading of the user's words - not their text (the hex core's driver read the box margins, the wait words and the
#: layer count from it), not the old reader's requirements (wall size, growth, layers, count aim, a "wake" size) - and
#: its run state none of the words or the fidelity pick. What the engineer did not set is the mesher's own default,
#: told to the engineer before it decides (mesher_defaults, look_engines)
#: the hex core's layer builders the engineer may start with (set_layers builder): gmsh's layers grown on the whole
#: wall (route A), or our own prisms built cell by cell, stepped where there is no room (route P). "auto" (or none):
#: the mesher's own order. Whichever starts, the rest of the ladder follows when it gives no clean mesh
LAYER_BUILDERS = {"grown_on_wall": "A", "cell_by_cell": "P"}
WORDS_FILES = ("request.txt", "mesh_requirements.json", "cfd_requirements_plan.json")
WORDS_STATE = ("request_txt", "user_notes", "notes", "effective_mesh_fidelity")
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

    def defaults(self, scene) -> dict[str, Any]:
        """What this mesher does with anything left unset (mesher_defaults)."""
        return mesher_defaults(list(getattr(scene, "box", None) or []))

    def named(self) -> list[dict[str, Any]]:
        """THE RUN'S NAMES, AS FACTS: the walls and openings the user approved at intake (their own names, as the
        delivered case's patches will carry them), each with what it is in the hex core's case."""
        from meshpipeline.engines.bodyfit.driver import _names
        from meshpipeline.engines.ground_plane import is_ground
        patches = [p for p in self.state.get("intake_patches") or [] if isinstance(p, dict) and p.get("name")]
        n = _names(patches)
        out = [{"name": n["wall_name"], "is": "the body's wall: every face of the part"},
               {"name": n["far_name"], "is": "the far field: the box's faces round the body"}]
        if n.get("inlet_name"):
            out += [{"name": n["inlet_name"], "is": "the box face the flow enters by"},
                    {"name": n["outlet_name"], "is": "the box face the flow leaves by"}]
        for p in patches:
            name, kind = str(p["name"]), str(p.get("type") or "")
            if is_ground(name, kind):
                out.append({"name": name, "is": f"the ground under the body (up is {self.state.get('up_axis') or '+z'})"})
            elif name not in {r["name"] for r in out}:
                extra = {k: v for k, v in p.items() if k not in ("name", "type") and v not in (None, "", [])}
                out.append({"name": name, "is": kind or "a named patch", **extra})
        return out

    #: what the mesh machine's report keeps beside the build (native.json): the route it took and why
    native_keys: tuple[str, ...] = ("route", "pick", "not_closed", "wrap", "spare")

    def job_extra(self) -> dict[str, Any]:
        """What a route built on this one adds to a build's job (hexcore_internal: the inside wrap's one try)."""
        return {}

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
               "state": self.state, **self.job_extra()}
        t0 = time.monotonic()

        def failed(why: str) -> BuildResult:
            res = _result(out)
            return BuildResult(build_id=build_id, ok=False, seconds=round(time.monotonic() - t0, 1), engine=self.name,
                               applied=list(res.get("applied") or []), notes=list(res.get("notes") or []), error=why)

        # LAD-cfd-tmp96: reworks run on their base build's mesh, every cell outside their areas kept. A base that
        # cannot be reworked stops this build with the reason and the ways on (NODE-2): a rework Opus asked for never
        # turns quietly into a whole remesh from the CAD
        refused = rework_case(run_dir, out, controls) if any(c.get("op") == "rework" for c in controls) else None
        if refused:
            return BuildResult(build_id=build_id, ok=False, seconds=round(time.monotonic() - t0, 1), engine=self.name,
                               applied=[{"id": c.get("id"), "op": "rework", "done": False, "note": refused}
                                        for c in controls if c.get("op") == "rework"], notes=[], error=refused)
        write_json(out / "job.json", job)
        if refused is None:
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
                   | {"bodyfit": {k: v for k, v in (ran.get("bodyfit") or {}).items() if k in self.native_keys}})
        if int(ran.get("rc", 1)) != 0 or not (out / "case" / "mesh_quality.json").exists():
            said = _not_built_words(ran)
            return failed(said)
        if refused == "":
            rework_rows(out)
        code, _s, tail = run_child(self.module, ["measure", str(out / "job.json")], stall_s=stall_s,
                                   log=out / "measure.log", watch=out)
        res = _result(out)
        r = BuildResult.from_dict({**res, "build_id": build_id, "seconds": round(time.monotonic() - t0, 1)})
        if code != 0 and r.ok:
            r.ok, r.error = False, f"the mesh was built but could not be measured (exit {code}): {tail}"
        return r


def rework_case(run_dir: Path, out: Path, controls: list[dict[str, Any]]) -> str:
    """A build that reworks areas of its base build's mesh: the base's case copied into this build with the reworks
    to run (engines/bodyfit/local_rework.REWORK_FILE, faces turned into points spread over them). '' when the case is
    ready (the mesh machine runs the reworks, never a new mesh); else why not and the ways on - nothing is built."""
    import numpy as np

    from meshpipeline.engineer.routes.gmsh_fea import _plain
    from meshpipeline.engines.bodyfit import local_rework as LRW
    reworks = [c for c in controls if c.get("op") == "rework"]
    base = str(reworks[-1].get("base") or "")
    bdir = run_dir / "builds" / base
    try:
        base_job = json.loads((bdir / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return (f"there is no build {base} to rework, so nothing was built. To go on: rework a build that exists, "
                "or rebuild the whole part from the CAD without the rework")
    if _plain(base_job.get("controls") or []) != _plain(controls):
        return (f"the commands changed since {base}, so its mesh no longer matches them and nothing was built. To go "
                f"on: rebuild the whole part with the new commands and rework that mesh, or remove the new commands "
                f"and rework {base}")
    if not (bdir / "case" / "constant" / "polyMesh" / "owner").is_file() or not (bdir / "plan.json").is_file():
        return (f"{base} left no mesh to rework, so nothing was built. To go on: rework a build that has a mesh, "
                "or rebuild the whole part from the CAD")
    ws = out / "case"
    shutil.rmtree(ws, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copytree(bdir / "case", ws, ignore=shutil.ignore_patterns(
        "log.*", "*.log", "_bodyfit_ceiling", "_rework_keep", "_base_check", LRW.REWORK_FILE, LRW.RESULTS_FILE, LRW.MADE_FILE))
    shutil.copy2(bdir / "plan.json", out / "plan.json")
    plan = json.loads((out / "plan.json").read_text())
    wall_mm = float(plan.get("wall_m") or 0.0) * 1e3
    a = np.load(Path(base_job.get("scene") or run_dir / "scene" / "scene.json").with_suffix(".npz"))
    X, T, F = a["X"], a["T"], a["F"]
    rows: list[dict[str, Any]] = []
    todo: list[dict[str, Any]] = []
    for c in reworks:
        if str(c.get("base")) != base:
            rows.append({"id": c.get("id"), "op": "rework", "done": False,
                         "note": f"reworks {c.get('base')}, not {base} (one base per build)"})
            continue
        item = {k: c.get(k) for k in ("id", "tool", "where", "args")}
        faces = list((c.get("where") or {}).get("faces") or [])
        if faces:
            from meshpipeline.engines import cfd_picked as CP
            t = X[T[np.isin(F, [int(str(f)[1:]) for f in faces])]]
            if not len(t):
                rows.append({"id": c.get("id"), "op": "rework", "done": False,
                             "note": f"{', '.join(map(str, faces))}: no such faces on the part; nothing changed"})
                continue
            h = max(wall_mm / 2.0, 1e-3)
            pts = CP._samples(t, h)
            while len(pts) > 20000:
                h *= 1.5
                pts = CP._samples(t, h)
            item["wall_points_mm"] = np.round(pts, 6).tolist()
            item["reach_mm"] = float((c.get("args") or {}).get("reach_mm") or 2.0 * max(wall_mm, 1e-3))
        todo.append(item)
    # the area may come out worse only up to the user's own non-orthogonality limit where they set one, else 65
    # degrees (the rework's own, under checkMesh's 70); never worse than it was past that
    lim = next((float(c["max_non_ortho"]) for c in reversed(controls) if c.get("op") == "quality_limits"
                and c.get("max_non_ortho") is not None), 65.0)
    write_json(ws / LRW.REWORK_FILE, {"base": base, "reworks": todo, "limit_deg": lim})
    write_json(out / "result.json", {"ok": False, "planned": True, "engine": "bodyfit", "applied": rows,
                                     "notes": [f"the reworks run on {base}'s mesh; every cell outside their areas "
                                               "stays as it was"], "error": "", "reworked": base})
    return ""


def rework_rows(out: Path) -> None:
    """Each rework's row from the mesh machine's record, into this build's result (the measure step keeps them)."""
    from meshpipeline.engines.bodyfit import local_rework as LRW
    try:
        got = json.loads((out / "case" / LRW.RESULTS_FILE).read_text())
    except (OSError, ValueError):
        got = {}
    res = _result(out)
    res.setdefault("applied", [])
    rows = got.get("rows") or []
    res["applied"] += [{k: r.get(k) for k in ("id", "op", "done", "note")} for r in rows]
    if not rows:
        res["applied"].append({"id": None, "op": "rework", "done": False,
                               "note": "the mesh machine sent back no record of the reworks; the mesh is the base's"})
    res["rework_views"] = got.get("views") or []
    res["rework_records"] = [r.get("record") for r in rows]
    write_json(out / "result.json", res)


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
                # REFINEMENT REGIONS: each box, sphere, cylinder, cone or point-with-radius its own region (cubes at the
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
                    done("no region the hex core can refine was given (a box, sphere, cylinder, cone or point "
                         "with a radius)", ok=False)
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
            builder = str(c.get("builder") or "")
            if builder in LAYER_BUILDERS:
                plan["layer_route"] = LAYER_BUILDERS[builder]
            plan["layers"], plan["layer_growth"], plan["layers_typed"] = n, g, True
            plan["first_m"] = first
            plan["layer_words"] = (f"{n} layers growing {g:g}, the first {first / m:.3g} mm high (the engineer's "
                                   "layers)")
            done(f"{n} layers on the whole wall, growing {g:g}x, first layer {first / m:.3g} mm"
                 + (f", {builder.replace('_', ' ')} first" if builder in LAYER_BUILDERS else ""))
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
                # the wall cell whose hex core count (hexcore_estimate: prisms, cubes, regions, band) meets the
                # target; the old square rule on the planner's own count where that count cannot be made
                npz = Path(plan["_scene_npz"]) if plan.get("_scene_npz") else None
                plan["wall_m"] = (_wall_for_count(plan, target, npz)
                                  or float(plan["wall_m"]) * (est / target) ** 0.5)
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
        elif op == "quality_limits":
            done(_limits_planned(plan, c), ok=True)
            plan.setdefault("_limits", {}).update({k: float(c[k]) for k in
                                                   ("max_non_ortho", "max_skewness", "max_aspect_ratio",
                                                    "min_quality", "max_growth") if c.get(k) is not None})
            plan["_limits_id"] = cid
        elif op == "expression_size":
            from meshpipeline.engineer.formula import FormulaError, evaluate
            try:
                evaluate(str(c.get("expression") or ""), [[0.0, 0.0, 0.0]])
            except FormulaError as exc:
                done(f"the formula was not used: {exc}", ok=False)
            else:
                plan["_formula"] = {"id": cid, "expression": str(c["expression"]),
                                    "within": list(c.get("within") or [])}
                done("the formula, sampled (the hex core takes no formula itself)")
        elif op == "domain":
            far = c.get("far_cell_mm")
            if far:
                plan["far_m"] = max(float(far) * m, float(plan.get("wall_m") or 0.0))
            words, split_ok = _domain_words(plan, c), True
            if c.get("split_box"):
                split_ok = bool(plan.get("box_patches"))
                words += ("; the box is split: " + ", ".join(sorted((plan.get("box_patches") or {}).values()))
                          if split_ok else "; the box is not split into sides and top: "
                          + str(plan.get("box_words") or "only a body on the ground gets the wind-tunnel box"))
            done(words, ok=split_ok and not (c.get("bottom") and c.get("top") is not None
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
            if len(faces) < 2:
                done("not applied: fewer than two of those faces are on the part "
                     f"({', '.join(faces) or 'none found'}), so there is nothing to mesh as one", ok=False)
            else:
                plan.setdefault("_as_one", []).append({"id": cid, "faces": faces})
                done(f"{', '.join(faces)} asked to mesh as one surface on the wall (gmsh compound): no cells forced "
                     "along the curves between them; the built wall confirms whether gmsh took it")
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
    """A region in metres, as the hex core's regions take it: box, sphere (a point with a radius is a sphere),
    cylinder or cone."""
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
        if r.get("cone"):
            return {"cone": [float(v) * m for v in r["cone"]]}
    except (TypeError, ValueError):
        return None
    return None


#: above this many cells planned the engineer is told before the build (the CFD cell ceiling: 20 M without asking)
CELLS_SAY_ABOVE = 20_000_000


def cone_volume(c) -> float:
    """A cone's (a frustum's) volume from [x1, y1, z1, x2, y2, z2, r1, r2]: pi L (r1^2 + r1 r2 + r2^2) / 3."""
    import math

    c = [float(v) for v in c]
    return math.pi * math.dist(c[:3], c[3:6]) * (c[6] ** 2 + c[6] * c[7] + c[7] ** 2) / 3.0


def region_cells(regions: list[dict[str, Any]]) -> int:
    """About how many cells the refinement regions hold (each region's volume over its cell size cubed; nested ones
    counted in full, so an upper bound)."""
    import math

    n = 0.0
    for r in regions or []:
        h = float(r.get("m") or 0.0)
        if h <= 0:
            continue
        if r.get("box"):
            b = [float(v) for v in r["box"]]
            vol = abs((b[3] - b[0]) * (b[4] - b[1]) * (b[5] - b[2]))
        elif r.get("sphere"):
            vol = 4.0 / 3.0 * math.pi * float(r["sphere"][3]) ** 3
        elif r.get("cylinder"):
            c = [float(v) for v in r["cylinder"]]
            vol = math.pi * c[6] ** 2 * math.dist(c[:3], c[3:6])
        elif r.get("cone"):
            vol = cone_volume(r["cone"])
        else:
            continue
        n += vol / h ** 3
    return int(n)


#: THE HEX CORE'S CELL ESTIMATE (16 Dec): the air's cells besides the cubes - the band's tetrahedra and the polyhedra
#: of the join - per wall triangle (v2412 lab, 10 builds of a wing, a car body, a missile, a block on the ground and the
#: formula wing: 3.1-5.2, median 3.7)
AIR_PER_WALL_TRI = 3.8
#: the plain wall cells as the wall meshes them, against the count of the wall cell alone (bodyfit/plan: 1.13)
PLAIN_WALL_FACTOR = 1.13
#: the finest the wall's bands go: a quarter of the wall cell (bodyfit/edge_sizing), so the wall never holds more
#: triangles than its area at that size
EDGE_CELL_SHARE = 0.25


def _box_overlap(a: list[float], b: list[float]) -> float:
    v = 1.0
    for i in range(3):
        lo = max(min(a[i], a[i + 3]), min(b[i], b[i + 3]))
        hi = min(max(a[i], a[i + 3]), max(b[i], b[i + 3]))
        v *= max(hi - lo, 0.0)
    return v


def region_cubes(plan: dict[str, Any]) -> int:
    """The cubes the refinement regions hold AS BUILT: each at the cube the hex core makes there (the largest halving
    at or under its ask, region_cube_mm - up to half the ask, so up to 8 times the cells of the ask itself), finest
    first, a box's volume already inside a finer box not counted again."""
    import math

    done: list[tuple[list[float], float]] = []
    n = 0.0
    regs = []
    for r in plan.get("regions") or []:
        cube = region_cube_mm(plan, float(r.get("m") or 0.0) * 1e3)
        if cube:
            regs.append((cube * 1e-3, r))
    for h, r in sorted(regs, key=lambda x: x[0]):
        if r.get("box"):
            b = [float(v) for v in r["box"]]
            vol = abs((b[3] - b[0]) * (b[4] - b[1]) * (b[5] - b[2]))
            vol = max(vol - sum(_box_overlap(b, f) for f, _h in done), 0.0)
            done.append((b, h))
        elif r.get("sphere"):
            vol = 4.0 / 3.0 * math.pi * float(r["sphere"][3]) ** 3
        elif r.get("cylinder"):
            c = [float(v) for v in r["cylinder"]]
            vol = math.pi * c[6] ** 2 * math.dist(c[:3], c[3:6])
        elif r.get("cone"):
            vol = cone_volume(r["cone"])
        else:
            continue
        n += vol / h ** 3
    return int(n)


#: a CAD edge between two triangles of one face bending less than this is curvature (sized by the curvature points);
#: more is a sharp edge (the edge bands' count)
CURVE_MAX_DEG = 30.0


def curved_wall_triangles(plan: dict[str, Any], scene_npz: Path | None) -> float | None:
    """The wall's plain and curved cells as gmsh's curvature sizing makes them: on each CAD triangle the size is the
    smaller of the wall cell and a circle's length over the curvature points at the curvature read there (the bend to
    its neighbours over the distance), held at the curved faces' floor (bodyfit/edge_sizing.curve_floor). v2412 lab,
    16 Dec: built / counted 0.70-1.26 on six parts, where the plain count plus the planner's curved cells read
    0.5 of the wing's wall. None when the scene cannot be read."""
    import numpy as np

    from meshpipeline.engines.bodyfit import edge_sizing as ES
    from meshpipeline.engines.bodyfit import plan as P
    if scene_npz is None:
        return None
    try:
        a = np.load(scene_npz)
        X, T, F = a["X"] * 1e-3, a["T"], a["F"]
    except Exception:  # noqa: BLE001 - the planner's curved count stands in
        return None
    if not len(T):
        return None
    h = float(plan["wall_m"])
    hmin = ES.curve_floor(h, float(plan.get("min_m") or h / 16.0), float(plan.get("edge_scale") or 1.0))
    npts = int(plan.get("curvature_points") or 24)
    t = X[T]
    nrm = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    ar = 0.5 * np.linalg.norm(nrm, axis=1)
    nrm = nrm / np.maximum(2.0 * ar, 1e-30)[:, None]
    c = t.mean(axis=1)
    E = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    tid = np.tile(np.arange(len(T)), 3)
    o = np.lexsort((E[:, 1], E[:, 0]))
    E, tid = E[o], tid[o]
    same = np.all(E[1:] == E[:-1], axis=1)
    i, j = tid[:-1][same], tid[1:][same]
    ang = np.arccos(np.clip((nrm[i] * nrm[j]).sum(axis=1), -1.0, 1.0))
    d = np.linalg.norm(c[i] - c[j], axis=1)
    smooth = (ang < np.radians(CURVE_MAX_DEG)) & (F[i] == F[j])
    kap = np.where(smooth, ang / np.maximum(d, 1e-12), 0.0)
    k = np.zeros(len(T))
    np.maximum.at(k, i, kap)
    np.maximum.at(k, j, kap)
    s = np.clip(np.where(k > 0, 2.0 * np.pi / (npts * np.maximum(k, 1e-12)), h), hmin, h)
    for mk in plan.get("marks") or []:
        mm = float(mk.get("mm") or 0.0) * 1e-3
        if str(mk.get("what") or "size") != "size" or mm <= 0:
            continue
        if mk.get("line_m"):
            # a band (along an edge, or the formula's points): its size on its points, growing back at the edge
            # bands' rate (bodyfit/edge_sizing.EDGE_RATE) with the distance from them
            from scipy.spatial import cKDTree
            dist, _ = cKDTree(np.asarray(mk["line_m"], float)).query(c, k=1)
            s = np.minimum(s, np.maximum(mm + float(ES.EDGE_RATE) * dist, hmin))
        elif mk.get("faces"):
            # a face size asked: its faces at that size where the curvature leaves them coarser
            on = np.isin(F, [int(str(f)[1:]) for f in mk["faces"]])
            s[on] = np.minimum(s[on], mm)
    return float((ar / (P.TRI_AREA_PER_H2 * s * s)).sum())


def wall_triangles(plan: dict[str, Any], face_area_m2: dict[str, float] | None = None,
                   curved: float | None = None) -> int:
    """The wall's triangles as the hex core meshes it, at the plan's final wall cell: the plain and curved cells
    (`curved`, curved_wall_triangles; else the plain count plus the planner's curved cells), the sharp edges' bands
    (bodyfit/plan.fine_triangles, recounted at this wall cell), and each face size asked finer than the wall cell over
    its faces' area; never more than the wall's area at its finest band cell."""
    from meshpipeline.engines.bodyfit import plan as P
    h = float(plan["wall_m"])
    area = float(plan.get("wall_area_m2") or 0.0)
    plain = area / (P.TRI_AREA_PER_H2 * h * h)
    rate = float(plan.get("growth_rate") or P.GROWTH_RATE)
    if curved is not None:
        plain_and_curved = PLAIN_WALL_FACTOR * curved
        fine = P.fine_triangles(float(plan.get("edge_m") or 0.0), h, 0.0, rate)
    else:
        plain_and_curved = PLAIN_WALL_FACTOR * plain
        fine = P.fine_triangles(float(plan.get("edge_m") or 0.0), h, float(plan.get("curve_triangles") or 0.0), rate)
    marked = 0.0
    for m in ([] if curved is not None else plan.get("marks") or []):
        if str(m.get("what") or "size") != "size":
            continue
        s = float(m.get("mm") or 0.0) * 1e-3
        a = sum((face_area_m2 or {}).get(str(f), 0.0) for f in m.get("faces") or [])
        if s > 0 and a > 0 and s < h:
            marked += a / (P.TRI_AREA_PER_H2 * s * s) - a / (P.TRI_AREA_PER_H2 * h * h)
    cap = area / (P.TRI_AREA_PER_H2 * (EDGE_CELL_SHARE * h) ** 2)
    return int(min(plain_and_curved + fine + marked, max(cap, plain_and_curved)))


def hexcore_estimate(plan: dict[str, Any], face_area_m2: dict[str, float] | None = None,
                     scene_npz: Path | None = None) -> dict[str, int]:
    """THE CELLS THE HEX CORE WILL BUILD, counted from the plan as it goes to the build (every size, region, formula
    box and layer set): prisms on the wall triangles, the cubes (each refinement shell round the wall, the wake, the
    coarse block - engines/bodyfit/hexcore.estimate_cubes - and the regions at the cube they really get), and the
    band and join cells per wall triangle. v2412 lab, 16 Dec, built / estimated on ten builds: the formula wing 0.99
    (4.81 M built; the old plan said 2.07 M - the bodyfit fill's count with regions at their ask), the car body 1.13,
    the wing with 8 layers 1.07, the plain wing 0.92-1.13, the missile 0.79, a 60 mm block on the ground 0.64 (its
    cubes counted under the floor too)."""
    from meshpipeline.engines.bodyfit import hexcore as HXC
    tris = wall_triangles(plan, face_area_m2, curved_wall_triangles(plan, scene_npz))
    layers = float(max(0, int(plan.get("layers") or 0)))
    if plan.get("layer_groups") and face_area_m2:
        # LAYERS ON CHOSEN FACES: each group's count over its faces' share of the wall, the rest's count elsewhere
        total = sum(face_area_m2.values()) or 1.0
        taken: set[str] = set()
        held = 0.0
        for g in plan["layer_groups"]:
            fs = [str(f) for f in g.get("faces") or [] if str(f) not in taken]
            taken.update(fs)
            held += float(g.get("count") or 0) * sum(face_area_m2.get(f, 0.0) for f in fs)
        rest = total - sum(face_area_m2.get(f, 0.0) for f in taken)
        layers = (held + float(plan.get("layers_rest") or 0) * max(rest, 0.0)) / total
    spec = {**plan, "regions": []}
    cubes = int(HXC.estimate_cubes(spec, HXC.plan_core(spec), float(plan.get("wall_area_m2") or 0.0)))
    reg = region_cubes(plan)
    total = int(tris * (layers + AIR_PER_WALL_TRI) + cubes + reg)
    return {"cells": total, "wall_triangles": tris, "prisms": int(tris * layers), "cubes": cubes, "region_cubes": reg,
            "band": int(tris * AIR_PER_WALL_TRI)}


def _wall_for_count(plan: dict[str, Any], target: float, scene_npz: Path | None = None) -> float | None:
    """The wall cell (m) at which hexcore_estimate meets `target` cells (the count falls as the wall cell grows),
    searched over 1/20 to 20 times the plan's; None when it cannot be counted."""
    import math
    h0 = float(plan["wall_m"])
    far = float(plan.get("far_m") or h0)

    def count(h: float) -> float:
        return float(hexcore_estimate({**plan, "wall_m": h, "far_m": max(far, h)}, scene_npz=scene_npz)["cells"])
    try:
        lo, hi = math.log(h0 / 20.0), math.log(min(h0 * 20.0, far))
        if count(math.exp(lo)) < target:
            return math.exp(lo)
        if count(math.exp(hi)) > target:
            return math.exp(hi)
        for _ in range(40):
            mid = 0.5 * (lo + hi)
            if count(math.exp(mid)) > target:
                lo = mid
            else:
                hi = mid
        return math.exp(0.5 * (lo + hi))
    except Exception:  # noqa: BLE001 - the square rule stands in
        return None


def _face_areas(scene_npz: Path) -> dict[str, float]:
    import numpy as np
    try:
        a = np.load(scene_npz)
        X, T, F = a["X"] * 1e-3, a["T"], a["F"]
        t = X[T]
        ar = 0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
        out: dict[str, float] = {}
        for f, v in zip(F.tolist(), ar.tolist(), strict=False):
            out[f"F{int(f)}"] = out.get(f"F{int(f)}", 0.0) + float(v)
        return out
    except Exception:  # noqa: BLE001 - face sizes uncounted in the estimate, never a plan less
        return {}


def _regions_estimate(plan: dict[str, Any], result: dict[str, Any], scene_npz: Path | None = None) -> None:
    """THE PLAN'S CELL ESTIMATE, recounted for the hex core once every command is in (the planner's own count is the
    tetrahedral fill's, made before the engineer's sizes, regions and formula changed the plan); said when it passes
    the ceiling. A count that cannot be made keeps the planner's."""
    try:
        est_d = hexcore_estimate(plan, _face_areas(scene_npz) if scene_npz is not None else None, scene_npz)
    except Exception:  # noqa: BLE001 - the planner's estimate stands
        return
    plan["planner_estimated_cells"] = plan.get("estimated_cells")
    plan["estimate_parts"] = est_d
    est, extra = est_d["cells"], est_d["region_cubes"]
    plan["estimated_cells"], plan["region_cells"] = est, extra
    if est > CELLS_SAY_ABOVE and not extra:
        result["notes"].append(f"the plan holds about {est:,} cells, above {CELLS_SAY_ABOVE // 1_000_000} M: a coarser "
                               "wall cell or fewer layers keeps it lighter")
    elif est > CELLS_SAY_ABOVE:
        result["notes"].append(f"the refinement regions hold about {extra:,} cells (about {est:,} in all, above "
                               f"{CELLS_SAY_ABOVE // 1_000_000} M): a coarser size in them or a smaller region keeps it "
                               "lighter")


def _region_words(r: dict[str, Any]) -> str:
    if r.get("box"):
        return "the box " + ", ".join(f"{float(v):g}" for v in r["box"]) + " mm"
    if r.get("sphere"):
        return f"the sphere of {float(r['sphere'][3]):g} mm round ({', '.join(f'{float(v):g}' for v in r['sphere'][:3])})"
    if r.get("point"):
        return f"{float(r['radius_mm']):g} mm round ({', '.join(f'{float(v):g}' for v in r['point'])})"
    if r.get("cone"):
        c = [float(v) for v in r["cone"]]
        return (f"the cone from {c[6]:g} mm radius at ({', '.join(f'{v:g}' for v in c[:3])}) to {c[7]:g} mm at "
                f"({', '.join(f'{v:g}' for v in c[3:6])})")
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


def commands_only(ws: Path, state: dict[str, Any] | None) -> dict[str, Any]:
    """A build's case and run state with no reading of the user's words left in them (WORDS_FILES, WORDS_STATE, the
    far-field request's typed extents): the build takes the engineer's commands and the mesher's defaults only."""
    for name in WORDS_FILES:
        (ws / name).unlink(missing_ok=True)
    ffp = ws / "far_field_request.json"
    try:
        ff = json.loads(ffp.read_text()) if ffp.exists() else None
    except ValueError:
        ff = None
    if isinstance(ff, dict) and ff.pop("requested_extents", None) is not None:
        ffp.write_text(json.dumps(ff))
    return {k: v for k, v in dict(state or {}).items() if k not in WORDS_STATE}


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
        state = commands_only(ws, job.get("state"))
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
        plan["_scene_npz"] = str(scene_path.with_suffix(".npz"))
        plan = plan_overrides(plan, controls, scene, result["applied"])
        plan.pop("_scene_npz", None)
        if plan.get("layer_groups"):
            _write_groups(ws, plan, scene, scene_path.with_suffix(".npz"))
        if plan.get("_formula"):
            _formula_sizes(plan, scene_path.with_suffix(".npz"), scene, result["applied"])
        if plan.get("_face_sizes") or plan.get("_edge_sizes") or plan.get("_as_one") or plan.get("_formula_bands"):
            _write_marks(plan, scene_path.with_suffix(".npz"), scene)
        _regions_estimate(plan, result, scene_path.with_suffix(".npz"))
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
    for s in plan.pop("_formula_bands", []):
        # a formula band: its own sampled points hold its size, the faces they lie on carry it (as an edge's band)
        pts = points(s["faces"])
        if pts is not None:
            marks.append({"id": str(s["id"]), "what": "size", "mm": float(s["mm"]), "factor": None,
                          "faces": s["faces"], "pts_m": pts, "line_m": s["line_m"]})
    for s in plan.pop("_as_one", []):
        pts = points(s["faces"]) if len(s["faces"]) >= 2 else None
        if pts is not None:
            marks.append({"id": str(s["id"]), "what": MKS.AS_ONE, "mm": None, "factor": None, "faces": s["faces"],
                          "pts_m": pts})
    if marks:
        plan[MKS.PLAN_KEY] = marks
        plan["min_m"] = min([float(plan.get("min_m") or 1e9)] + [float(mk["mm"]) * 1e-3 for mk in marks
                                                                 if mk.get("mm")])


#: the formula sampled in the air on this many points along each side of the box
FORMULA_GRID = 24
#: points kept per wall band (the band's own size holds round each)
FORMULA_BAND_POINTS = 4000


def _formula_sizes(plan: dict[str, Any], scene_npz: Path, scene: dict[str, Any], applied: list[dict]) -> None:
    """THE FORMULA, SAMPLED - the hex core's honest stand-in for a size formula: on the wall, the formula at each
    triangle's centre gives the wall cell (its coarsest value there) and bands a half, a quarter... of it held round
    their own points (marks); in the air, on a grid over the box, each level finer than the far cells becomes one
    refinement box round the points that ask for it. Between samples the size grades at the hex core's own rate. The
    row says it is a stand-in and what was sampled."""
    import math

    import numpy as np

    from meshpipeline.engineer.formula import FormulaError, evaluate
    f = plan.pop("_formula")
    row = next((r for r in applied if str(r.get("id")) == str(f["id"])), None)
    a = np.load(scene_npz)
    X, T, F = a["X"], a["T"], a["F"]
    keep = np.ones(len(T), bool)
    within = [str(w) for w in f.get("within") or [] if str(w).startswith("F")]
    if within:
        keep = np.isin(F, [int(w[1:]) for w in within])
    C = X[T].mean(axis=1)
    floor = max(float(plan.get("min_m") or 0.0) * 1e3, 1e-3)
    far = float(plan.get("far_m") or 1.0) * 1e3
    try:
        v = np.clip(evaluate(f["expression"], C[keep]), floor, far)
    except FormulaError as exc:
        if row:
            row.update(done=False, note=f"the formula was not used: {exc}")
        return
    v = np.where(np.isfinite(v), v, far)
    words = []
    if len(v):
        wall = float(np.percentile(v, 90))
        if not within:
            plan["wall_m"] = wall * 1e-3
        else:
            wall = float(plan.get("wall_m") or wall * 1e-3) * 1e3
        # the nearest halving of the wall cell (a band one step finer than asked costs up to 8x its cells: the
        # wing's 0.5 mm asked was held at 0.28 and the fill reached 10.7 M cells)
        k = np.round(np.log2(np.maximum(wall / v, 1.0))).astype(int)
        bands = []
        for lv in sorted(set(k.tolist()) - {0}):
            pick = np.flatnonzero(keep)[k == lv]
            if len(pick) > FORMULA_BAND_POINTS:
                pick = pick[np.linspace(0, len(pick) - 1, FORMULA_BAND_POINTS).astype(int)]
            faces = sorted({f"F{int(x)}" for x in F[pick]}, key=lambda s: int(s[1:]))
            size = wall / 2 ** lv
            bands.append({"id": f["id"], "mm": size, "faces": faces, "line_m": np.round(C[pick] * 1e-3, 9).tolist()})
        plan["_formula_bands"] = bands
        words.append(f"on the wall it runs {float(v.min()):.3g}-{float(v.max()):.3g} mm: wall cells "
                     f"{wall:.3g} mm" + (f", with {len(bands)} finer bands down to "
                                          f"{min(b['mm'] for b in bands):.3g} mm held round the points that ask for "
                                          "them" if bands else ""))
    lo, hi = np.array(plan.get("domain_min") or [0, 0, 0]) * 1e3, np.array(plan.get("domain_max") or [0, 0, 0]) * 1e3
    if (hi > lo).all():
        g = [np.linspace(lo[i], hi[i], FORMULA_GRID) for i in range(3)]
        P = np.stack(np.meshgrid(*g, indexing="ij"), axis=-1).reshape(-1, 3)
        try:
            va = np.clip(evaluate(f["expression"], P), floor, far)
        except FormulaError:
            va = np.full(len(P), far)
        step = (hi - lo) / (FORMULA_GRID - 1)
        boxes = []
        for lv in range(1, 12):
            size = far / 2 ** lv
            if size < float(plan.get("wall_m") or 0.0) * 1e3 * 0.99:
                break
            ask = va <= size * math.sqrt(2.0)
            if not ask.any():
                continue
            b0, b1 = P[ask].min(axis=0) - step / 2, P[ask].max(axis=0) + step / 2
            boxes.append({"box": [*(np.maximum(b0, lo) * 1e-3).tolist(), *(np.minimum(b1, hi) * 1e-3).tolist()],
                          "m": size * 1e-3, "id": f["id"]})
        if boxes:
            plan["regions"] = [*(plan.get("regions") or []), *boxes]
            words.append(f"in the air {len(boxes)} refinement boxes, {min(b['m'] for b in boxes) * 1e3:.3g}-"
                         f"{max(b['m'] for b in boxes) * 1e3:.3g} mm, round the places it asks for finer than the "
                         f"far cells ({far:.3g} mm)")
    if row:
        row["note"] = ("the formula, sampled - the hex core takes no formula itself, so this is a stand-in: "
                       + "; ".join(words or ["it asked nothing finer than the cells already planned"])
                       + "; between samples the size grades at the hex core's own rate")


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


#: the hex core's route records, the delivered route first (each carries rec["layer_groups"] when groups were built)
ROUTE_RECORDS = ("bodyfit_P.json", "bodyfit_A2.json", "bodyfit_A.json", "bodyfit_B.json")


def _taper_rec(ws: Path) -> list[dict[str, Any]]:
    """The layer groups' taper facts (engines/bodyfit/bodyfit_mesh.group_taper) from the first route record that has
    them: per group taper_mm, first_min_mm, first_max_mm, border."""
    for name in ROUTE_RECORDS:
        try:
            rec = json.loads((ws / name).read_text())
        except (OSError, ValueError):
            continue
        stack = [rec]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                lg = o.get("layer_groups")
                if isinstance(lg, dict) and any("taper_mm" in g for g in lg.get("groups") or []):
                    return list(lg["groups"])
                stack.extend(v for v in o.values() if isinstance(v, (dict, list)))
            elif isinstance(o, list):
                stack.extend(v for v in o if isinstance(v, (dict, list)))
    return []


def taper_words(g: dict[str, Any], first_mm: float | None) -> str:
    """One group's taper in plain words (the integration session, 16 Dec: "F1: full 0.1 mm stack from 7.5 mm in from
    its border with F4; first layer 0.02-0.1 mm in that band"); "" when it has no band."""
    width = float(g.get("taper_mm") or 0.0)
    if width <= 0.0:
        return ""
    against = sorted({f for b in g.get("border") or [] for f in b.get("faces") or []})
    first = f"{first_mm:.3g} mm " if first_mm else ""
    return (f"{', '.join(g.get('faces') or [])}: full {first}stack from {width:.3g} mm in from its border"
            + (f" with {', '.join(against)}" if against else "")
            + f"; first layer {float(g.get('first_min_mm') or 0):.2g}-{float(g.get('first_max_mm') or 0):.2g} mm in "
            "that band (it tapers down to the bare faces so no cell there is past 70 degrees; y+ is lower there)")


def _taper_rows(ws: Path, plan: dict[str, Any], rows: list[dict[str, Any]], applied: list[dict[str, Any]]) -> None:
    """Each layer group's taper onto its facts row and its command's row."""
    tapers = {str(g.get("id")): g for g in _taper_rec(ws)}
    if not tapers:
        return
    asked = {str(g["id"]): g for g in plan.get("layer_groups") or []}
    for r in rows:
        gid = str(r.get("group") or r.get("id"))       # group_cover's rows name it "group"
        g = tapers.get(gid)
        if g is None:
            continue
        r.update({k: g.get(k) for k in ("taper_mm", "first_min_mm", "first_max_mm", "border")})
        first = asked.get(gid, {}).get("first_m")
        said = taper_words(g, float(first) * 1e3 if first else None)
        row = next((a for a in applied if str(a.get("id")) == gid), None)
        if said and row is not None and said not in str(row.get("note") or ""):
            row["note"] = f"{row.get('note') or ''} - {said}".lstrip(" -")


def _group_layers(ws: Path, plan: dict[str, Any]) -> list[dict[str, Any]]:
    """THE LAYERS EACH GROUP GOT, measured on the built case (engines/cfd_layers_here.measure): on its faces, the
    median count, the share of their area with every asked layer and with any layer. The rest of the wall the same."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import group_cover
    return list(group_cover(ws, plan).get("layer_group_cover") or [])


#: the share of the box's span, measured from the body's box, past which a cell counts as far out
FAR_SHARE = 0.5


#: a region holds its size when at most this share of its cells is coarser than asked (cells straddling its edge)
REGION_OVER_PCT = 1.0
#: A CELL AT THE ASK IS NOT COARSER THAN IT: the cubes are fitted to the domain, so a 4 mm level builds 4.003 mm
#: cubes; past the ask by more than this share is coarser (18 Dec, a 4 mm cone: "38.78% coarser" were all 4.003 mm
#: cubes, the largest cell inside 4.003 mm)
REGION_SIZE_TOL = 0.02


def _depth_inside(ref: dict[str, Any], C) -> Any:
    """How far each point lies inside the region, from its nearest boundary (mm; negative outside)."""
    import numpy as np
    if "box" in ref:
        x0, y0, z0, x1, y1, z1 = (float(v) for v in ref["box"])
        lo = np.array([min(x0, x1), min(y0, y1), min(z0, z1)])
        hi = np.array([max(x0, x1), max(y0, y1), max(z0, z1)])
        return np.minimum(C - lo, hi - C).min(axis=1)
    if "sphere" in ref:
        x, y, z, r = (float(v) for v in ref["sphere"])
        return r - np.linalg.norm(C - np.array([x, y, z]), axis=1)
    if "cone" in ref:
        c = np.asarray([float(v) for v in ref["cone"]])
        a, b, r1, r2 = c[:3], c[3:6], c[6], c[7]
        ax = b - a
        L = float(np.linalg.norm(ax)) or 1e-30
        t = ((C - a) @ ax) / L
        radial = np.linalg.norm(C - a - np.outer(t / L, ax), axis=1)
        r = r1 + (r2 - r1) * np.clip(t / L, 0.0, 1.0)
        # to the slanted side: the radial gap times the cosine of the half angle
        return np.minimum(np.minimum(t, L - t), (r - radial) * L / float(np.hypot(L, r2 - r1)))
    c = np.asarray([float(v) for v in ref["cylinder"]])
    a, b, r = c[:3], c[3:6], c[6]
    ax = b - a
    L = float(np.linalg.norm(ax)) or 1e-30
    t = ((C - a) @ ax) / L
    radial = np.linalg.norm(C - a - np.outer(t / L, ax), axis=1)
    return np.minimum(np.minimum(t, L - t), r - radial)


def region_cube_mm(plan: dict[str, Any], asked_mm: float) -> float | None:
    """The cube the hex core builds in a region asked at `asked_mm`: it steps cube sizes by halves from its coarsest
    cube, and takes the largest step at or under the ask (engines/bodyfit/hexcore.wake_level). None unknown."""
    try:
        from meshpipeline.engines.bodyfit import hexcore as HXC
        wall, far = float(plan["wall_m"]), float(plan["far_m"])
        n = HXC.levels(wall, far)
        cube_max = wall * 2 ** n
        return cube_max / 2 ** HXC.wake_level(cube_max, asked_mm * 1e-3, n) * 1e3
    except (KeyError, TypeError, ValueError, ZeroDivisionError, ImportError):
        return None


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
        ref = {k: [float(v) * m for v in r[k]] for k in ("box", "sphere", "cylinder", "cone") if r.get(k)}
        inside = Hc[probe._inside(ref, C)]
        got = _stats(inside)
        asked = float(r["m"]) * m
        # coarser than asked for certain: a cell whose cube-equivalent size alone is past the ask (a tetrahedron's
        # edge is about twice its cube-equivalent size, so this never calls a cell coarse that is not)
        coarse = inside > asked * (1.0 + REGION_SIZE_TOL)
        over = float(coarse.mean() * 100.0) if len(inside) else 0.0
        row = {"id": r.get("id"), **ref, "asked_mm": round(asked, 5), "built": got,
               "over_asked_pct": round(over, 2), "over_asked_cells": int(coarse.sum()),
               "held": bool(len(inside)) and over <= REGION_OVER_PCT}
        cube = region_cube_mm(plan, asked)
        if cube is not None:
            row["cube_mm"] = round(cube, 5)
        if len(inside) and coarse.any():
            # WHERE THE MISSES SIT (16 Dec): a coarser cell within one asked size of the region's boundary straddles
            # its edge (the cells there are cut from the coarser cubes outside); one deeper in is a real miss
            try:
                sel = probe._inside(ref, C)
                depth = _depth_inside(ref, C[sel])
                row["over_at_edge_pct"] = round(float((depth[coarse] <= asked).mean() * 100.0), 1)
            except Exception:  # noqa: BLE001 - where the misses sit is a figure less, never a build less
                pass
        rows.append(row)
    if rows:
        out["regions"] = rows
    try:
        out["bad_cells"] = _bad_cells(mesh, C, Hc)
    except Exception:  # noqa: BLE001 - the worst cells are a figure less, never a build less
        pass
    return C.astype(np.float32), Hc.astype(np.float32), out


#: the worst cells listed per measure (each with its place, kind and size), worst first
BAD_CELLS = 60
#: checkMesh's own limits: non-orthogonality past 70 degrees and skewness past 4 are flagged
NON_ORTHO_FLAG, SKEW_FLAG = 70.0, 4.0
CELL_KINDS = ("hexahedron (cube)", "prism (layer)", "tetrahedron (band)", "pyramid", "polyhedron (join)")


def _bad_cells(mesh: dict, C, Hc) -> dict[str, Any]:
    """THE WORST CELLS of a hex core mesh, so the engineer can look at them and fix them where they are (Areen, 16 Dec:
    the AI decides what to look at - bad cells, bad areas): the cells with the highest non-orthogonality and skewness
    (checkMesh's measures, engines/cfd_cell_measures), each with its centre (mm), its kind (a cube, a layer prism, a
    band tetrahedron or a join polyhedron) and its cube-equivalent size, and how many pass checkMesh's flags."""
    import numpy as np

    from meshpipeline.engines import cfd_cell_measures as CM
    meas = CM._measure(mesh)
    kind = CM.kind_of_cells(mesh)
    no, sk = np.asarray(meas["non_orthogonality"], float), np.asarray(meas["skewness"], float)

    def rows(vals, other, name, other_name):
        idx = np.argsort(-vals)[:BAD_CELLS]
        return [{"at_mm": [round(float(x), 4) for x in C[i]], name: round(float(vals[i]), 3),
                 other_name: round(float(other[i]), 3), "kind": CELL_KINDS[int(kind[i])],
                 "size_mm": round(float(Hc[i]), 5)} for i in idx]
    worst_no = rows(no, sk, "non_ortho_deg", "skewness")
    by_kind = {CELL_KINDS[k]: round(float(no[kind == k].max()), 2) for k in range(len(CELL_KINDS)) if (kind == k).any()}
    return {"metric": "checkMesh's non-orthogonality (degrees) and skewness, per cell; worst first",
            "max_non_ortho_by_kind": by_kind,
            "over_65_deg": int((no > 65.0).sum()), "over_70_deg": int((no > NON_ORTHO_FLAG).sum()),
            "skew_over_4": int((sk > SKEW_FLAG).sum()),
            "worst_non_ortho": worst_no, "worst_skewness": rows(sk, no, "skewness", "non_ortho_deg")}


#: THE LAYER TOP IS CLOSED BY THE STACK (16 Dec lab; the missile: 5.3x with 5 layers at 1.2, 3.9x with 5 at 1.3 at the
#: same cells, 3.7x with 7 at 1.2 at +8% cells - on v2412 that one put 6 faces past 70 degrees at the nose): the first air cell stands on the layer top's own triangle, so
#: finer air cells over it barely move it (the Ahmed body: 9.0 -> 9.04 mm with the band's cells on the top 2.6 times
#: finer, at more cells) - a last layer nearer that cell does. The stack the record gives aims at our own floor: the
#: last layer at least L3_FLOOR (0.30) of the first air cell, a jump of at most 1 / 0.30 = 3.3x
LAYER_TOP_AIM_JUMP = 1.0 / 0.30


def mesher_defaults(box_mm: list[float] | None) -> dict[str, Any]:
    """What the hex core does with anything the engineer leaves unset (engines/bodyfit/plan, far_field), with the
    numbers for this body where its size gives them - told to the engineer BEFORE it decides (look_engines)."""
    from meshpipeline.engines import far_field as FF
    from meshpipeline.engines.bodyfit import plan as P
    ext = None
    if box_mm and len(box_mm) == 6:
        ext = max(float(box_mm[i + 3]) - float(box_mm[i]) for i in range(3))
    wall = max(ext / P.WALL_DIVISIONS, ext / P.MIN_WALL_DIVISIONS) if ext else None
    n, first, g = P.default_stack(wall * 1e-3) if wall else (P.DEFAULT_LAYERS, None, P.DEFAULT_GROWTH)
    mm = (lambda v: round(float(v), 4)) if ext else (lambda v: None)
    return {
        "wall_cell_mm": {"value": mm(wall) if wall else None, "rule": f"the body's largest extent over "
                         f"{P.WALL_DIVISIONS:g} (finer, to four times its narrowest width, on a thin body; never under "
                         f"its extent over {P.MIN_WALL_DIVISIONS:g})"},
        "growth_into_the_air": {"value": P.GROWTH_RATE, "rule": "cells grow by this share of their distance from the "
                                "wall, to the far cell"},
        "far_cell": {"rule": f"{P.FAR_RULERS:g} of the body's length along the flow (or the box's span over "
                     f"{P.FAR_SPAN_DIVISIONS:g}, when larger)"},
        "box_body_lengths": dict(FF.DEFAULT_MARGINS, words="upstream, downstream, to the sides and up, in body "
                                 "lengths (a body flat across the flow: half these)"),
        "wake": {"rule": f"a box from the body's back to {P.WAKE_RULERS:g} body lengths behind it, cells the larger "
                 f"of twice the wall cell and the body length over {P.WAKE_CELLS_PER_RULER:g}"},
        "layers": {"count": n, "growth": g, "first_mm": mm(first * 1e3) if first else None,
                   "rule": f"{n} layers growing {g:g}, the last {P.LAST_LAYER_REL:g} of the wall cell"},
        "curved_faces": {"points_per_circle": P.CURVATURE_POINTS},
        "cells_without_asking": P.cell_aim(),
        "layer_routes": {"order": list(P.ROUTE_ORDER), "words": dict(P.ROUTE_WORDS),
                         "rule": "the layer builders are tried in this order and the best mesh kept; snappyHexMesh's "
                                 "layers are the last resort. Which one built a mesh is in its record (route)"},
        "shape_mend": "a few badly shaped cells are mended in place after the fill (always on)",
    }


def layer_top_fix(plan: dict[str, Any], median: float, warn: float, *, cells: int | None = None,
                  prisms: int | None = None) -> dict[str, Any]:
    """For a measured layer-top jump over our aim (LAYER_TOP_AIM_JUMP): whether it is past the product's `warn` too,
    and the stacks that would bring it to the aim - the cell over the stack stays, so the last layer must grow by
    median / aim - as the plan's count at a faster growth, or more layers at the plan's growth (with the cells that
    adds, from the prisms per layer). {} when the jump is within the aim or the plan has no stack."""
    n, g, first = int(plan.get("layers") or 0), float(plan.get("layer_growth") or 1.2), float(plan.get("first_m") or 0)
    aim = LAYER_TOP_AIM_JUMP
    if median <= aim or n <= 0 or first <= 0:
        return {}
    last = first * g ** (n - 1)
    need = last * median / aim
    out: dict[str, Any] = {"aim": round(aim, 2), "past_the_warning": median > warn,
                           "last_layer_mm": round(last * 1e3, 4), "last_layer_needed_mm": round(need * 1e3, 4)}
    if g > 1.0001:
        out["layers_needed"] = 1 + math.ceil(math.log(need / first) / math.log(g))
        if cells and prisms:
            out["layers_needed_adds_cells_pct"] = round(100.0 * prisms / n * (out["layers_needed"] - n) / cells, 1)
    if n > 1:
        out["growth_needed"] = round((need / first) ** (1.0 / (n - 1)), 3)
    ways = []
    if "growth_needed" in out:
        ways.append(f"{n} layers growing {out['growth_needed']:g} (no more cells)")
    if "layers_needed" in out:
        cost = (f", about +{out['layers_needed_adds_cells_pct']:g}% cells" if "layers_needed_adds_cells_pct" in out
                else ", more cells")
        ways.append(f"about {out['layers_needed']} layers growing {g:g}{cost} (a taller stack at sharp corners and "
                    "tips)")
    out["closes_it"] = (f"a last layer of about {need * 1e3:.3g} mm (now {last * 1e3:.3g} mm): " + ", or ".join(ways)
                        + " - the air cell over the stack stays as it is")
    return out


def region_built_words(reg: dict[str, Any]) -> str:
    """A region's air as built, in words for the AI and the user: the largest cell inside against the ask, where the
    coarser ones sit, and the cube the hex core could build there when its halving steps miss the ask."""
    b = reg.get("built") or {}
    asked = float(reg.get("asked_mm") or 0.0)
    big = float(b.get("max") or 0.0)
    pct = float(reg.get("over_asked_pct") or 0.0)
    # a few coarser cells read "<0.01%", never "0%" beside a largest cell past the ask (the Ahmed body, 16 Dec: 21.7 mm
    # against 20 mm asked, "0% coarser")
    share = "<0.01" if pct == 0 and (int(reg.get("over_asked_cells") or 0) > 0
                                     or (asked and big > asked * (1.0 + REGION_SIZE_TOL))) \
        else f"{pct:g}"
    words = (f"built in the air: the largest cell inside is {big:.3g} mm against {asked:.3g} mm asked "
             f"(cube-equivalent), {share}% of its {int(b.get('count') or 0):,} cells coarser than asked")
    if reg.get("over_at_edge_pct") is not None and float(reg.get("over_asked_pct") or 0) > 0:
        e = float(reg["over_at_edge_pct"])
        words += (f"; {e:g}% of those sit at its edges (within one asked cell of its boundary, cut from the coarser "
                  "cubes outside)" + ("" if e >= 90 else ", the rest deeper inside"))
    cube = reg.get("cube_mm")
    if cube is not None and asked > 0 and cube > 1.02 * asked:
        words += (f"; the hex core's finest cube is the wall cell, {cube:.3g} mm, so its cubes inside are that size "
                  "(a finer wall cell makes finer cubes possible)")
    elif cube is not None and asked > 0 and abs(cube - asked) > 0.02 * asked:
        words += (f"; the hex core steps cube sizes by halves, so the nearest it builds at or under {asked:.3g} mm is "
                  f"{cube:.3g} mm, used inside")
    if not reg.get("held"):
        words += ("; to hold the ask to its edges, reach the region one cell past the place that needs it, or ask a "
                  "size one halving finer")
    return words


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


def _built_marks(ws: Path, plan: dict[str, Any], applied: list[dict[str, Any]],
                 edges: dict[str, Any] | None = None) -> None:
    """What the wall stage made of the marks, on each command's row: a size, band or group of faces it did not find
    on the wall is said as not done there (the plan only planned it)."""
    try:
        from meshpipeline.engines.bodyfit.runner import REPORT_FILE
        rep = json.loads((ws / REPORT_FILE).read_text())
    except (OSError, ValueError, ImportError):
        # no wall report: a group of faces asked to mesh as one is not known to be one - never said as done
        for mk in plan.get("marks") or []:
            row = next((r for r in applied if str(r.get("id")) == str(mk.get("id"))), None)
            if mk.get("what") == "as_one" and row is not None and row.get("done"):
                row["done"] = False
                row["note"] += (" - but the wall stage left no report, so it is not known that gmsh set them as one; "
                                "take them as meshed as drawn")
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
            on = (edges or {}).get(str(mk.get("edge") or ""))
            on = on.get("median") if isinstance(on, dict) else on     # facts["edges"][E] is that edge's figures
            if isinstance(on, (int, float)) and "coarser than" in row["note"]:
                # the line split as asked, the cells beside it coarser (faces meshed as one: gmsh's compound mesher
                # does not hold the band next to the curve - v2412 lab, 16 Dec)
                row["note"] += (f"; the edge itself is split at {float(on):.3g} mm, the cells beside it on the faces "
                                "are the coarser ones" + (" (those faces are meshed as one: gmsh's compound mesher "
                                                          "follows the band less closely; meshing them as drawn "
                                                          "holds it)" if plan.get("_as_one") else ""))


#: checkMesh's own lines the hex core is held to and mends to (skew_mend.SKEW_LIMIT; non-orthogonality 70)
CHECK_NON_ORTHO, CHECK_SKEW = 70.0, 4.0


def _limits_planned(plan: dict[str, Any], c: dict[str, Any]) -> str:
    """What the hex core does for each quality limit asked: set it, or the nearest real option, in words."""
    words = []
    g = c.get("max_growth")
    if g is not None:
        rate = max(float(g) - 1.0, 0.05)
        if rate < float(plan.get("growth_rate") or 1.0):
            plan["growth_rate"] = rate
            words.append(f"cells grow at most {float(g):g}x from one to the next (the hex core's rate set to "
                         f"{rate:.3g} mm per mm, which also gives more cells)")
        else:
            words.append(f"cells already grow under {float(g):g}x (the hex core's rate {plan.get('growth_rate')})")
    n = c.get("max_non_ortho")
    if n is not None:
        words.append(f"non-orthogonality under {float(n):g} degrees: " + (
            f"the hex core holds every build under checkMesh's {CHECK_NON_ORTHO:g} and mends what is past it"
            if float(n) >= CHECK_NON_ORTHO else
            f"after the build its band mend squares the faces past {float(n):g} by moving band points only (the "
            "layers, cubes and walls stay); faces joining the layer top straight to the cube join can stay past it, "
            "and then the closest it reached is said with why (a gentler growth, set_quality_limits max_growth, and "
            "finer wall cells at those spots are the levers)"))
    s = c.get("max_skewness")
    if s is not None:
        words.append(f"skewness under {float(s):g}: " + (
            f"the hex core's mend squares faces past checkMesh's {CHECK_SKEW:g}" if float(s) >= CHECK_SKEW else
            f"its mend squares faces past {CHECK_SKEW:g} and aims at 3 where it moves points, but has no tighter "
            "setting; measured after the build and said"))
    if c.get("max_aspect_ratio") is not None:
        words.append(f"aspect ratio under {float(c['max_aspect_ratio']):g}: the wall layers are thin by design, so "
                     "the nearest options are fewer or thicker layers (set_layers); measured after the build")
    if c.get("min_quality") is not None:
        words.append(f"tetrahedra shape value over {float(c['min_quality']):g}: the hex core's tetrahedra are "
                     "optimised by gmsh on every build, with no threshold of its own; measured after the build")
    return "; ".join(words)


def _checkmesh_aspect(log: str) -> float | None:
    """The last "Max aspect ratio = N" in checkMesh's own log (the engine's output, not the user's words: plain
    string splitting, no pattern matcher in the engineer)."""
    for line in reversed(log.splitlines()):
        _, sep, rest = line.partition("Max aspect ratio = ")
        if sep:
            try:
                return float(rest.split()[0])
            except (IndexError, ValueError):
                continue
    return None


def _checkmesh_failed(log_path: Path) -> dict[str, Any]:
    """checkMesh's own failed checks (its lines starting "***", as it words them) and its worst aspect ratio, for the
    facts the engineer reads; {} when there is no log."""
    try:
        log = log_path.read_text(errors="replace")
    except OSError:
        return {}
    failed = [ln.strip().lstrip("*").strip() for ln in log.splitlines() if ln.strip().startswith("***")]
    out: dict[str, Any] = {"max_aspect_ratio": _checkmesh_aspect(log)}
    if failed:
        out["checkmesh_failed"] = failed[:8]
    return out


def _limits_built(ws: Path, plan: dict[str, Any], q: dict[str, Any], applied: list[dict[str, Any]]) -> dict:
    """Each limit asked, against the built mesh (checkMesh's numbers; the aspect ratio from its log): met or missed
    with the number, on the command's row (a miss turns the row not done, with the nearest option said there)."""
    lim = plan.get("_limits") or {}
    row = next((r for r in applied if str(r.get("id")) == str(plan.get("_limits_id"))), None)
    got: dict[str, Any] = {"max_non_ortho": q.get("max_non_ortho"), "max_skewness": q.get("max_skewness")}
    try:
        got["max_aspect_ratio"] = _checkmesh_aspect((ws / "log.checkMesh").read_text(errors="replace"))
    except OSError:
        got["max_aspect_ratio"] = None
    out, missed = {}, []
    for k, v in lim.items():
        b = got.get(k)
        if k in ("max_growth", "min_quality") or b is None:
            continue
        ok = float(b) <= float(v)
        out[k] = {"limit": v, "built": b, "met": ok}
        if not ok:
            missed.append(f"{k.replace('max_', 'max ').replace('_', ' ')} {float(b):.4g} (limit {float(v):g})")
    if row is not None and out:
        row["note"] += " - built: " + ", ".join(f"{k.replace('_', ' ')} {float(r['built']):.4g}" for k, r in out.items())
        if missed:
            row["done"] = False
            row["note"] += "; missed: " + ", ".join(missed)
    bm = _band_mend_read(ws)
    if bm is not None and "max_non_ortho" in out:
        out["max_non_ortho"]["mend"] = {k: bm.get(k) for k in ("changed", "faces_over_before", "faces_over_after",
                                                                "max_before", "max_after", "points_moved", "why")}
        if row is not None:
            row["note"] += "; " + _band_mend_note(bm, float(lim["max_non_ortho"]))
    return out


def _band_mend_read(ws: Path) -> dict | None:
    """The hex core's band mend record (engines/bodyfit/runner.BAND_MEND_FILE), None when it did not run."""
    try:
        got = json.loads((ws / "band_mend.json").read_text())
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def _band_mend_note(bm: dict, limit: float) -> str:
    """What the band mend did for the asked non-orthogonality, and why any face stays past it."""
    said = bm.get("words") or ""
    if not bm.get("changed"):
        return f"the band mend could not square the faces past {limit:g} degrees ({bm.get('why') or 'no free point'})"
    left = list(bm.get("left") or [])
    if left:
        whys = sorted({str(x.get("why") or "")[:120] for x in left if x.get("why")})
        said += (f" The closest it reaches is {float(bm.get('max_after') or 0):.1f} degrees: those faces join the "
                 "layer top straight to the cube join, and their far corners are fixed there, so moving band points "
                 "cannot square them; getting under needs the layer top or the join moved (a gentler growth, "
                 "finer wall cells at those spots)" + (f" ({whys[0]})" if whys else "") + ".")
    return said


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


def downloads(ws: Path) -> dict[str, Any]:
    """B11: the flow downloads of this build - what was written and what was left out with why, from the export record
    beside the mesh; with no record yet, the formats the delivery writes (on the mesh machine, after the build)."""
    from meshpipeline.engines import cfd_exports as CX

    label = {f: lab.split(" - ")[0] for _k, f, lab in CX.EXPORT_ARTIFACTS}
    try:
        rec = json.loads((Path(ws) / CX.EXPORTS_FILE).read_text())
    except (OSError, ValueError):
        return {"written_on_delivery": [label[f] for f in CX.FILES]}
    files = rec.get("files") or {}
    return {"written": [label.get(f, f) for f in files],
            "left_out": {label.get(f, f): str(why) for f, why in (rec.get("left_out") or {}).items()}}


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
                            "past_limit_faces": q.get("severe_non_ortho_faces"), "mesh_ok": bool(q.get("mesh_ok")),
                            # 19 Dec, lab: a failed checkMesh told Opus only "fails" - which check, with its number
                            **_checkmesh_failed(ws / "log.checkMesh")}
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
            try:
                _taper_rows(ws, plan, rows, result["applied"])
            except Exception as exc:  # noqa: BLE001 - the taper's words are words; the mesh stands without them
                result.setdefault("notes", []).append(f"the layer taper could not be read back ({exc})"[:300])
        try:
            _built_marks(ws, plan, result["applied"], facts.get("edges") or {})
        except Exception as exc:  # noqa: BLE001 - the rows' built figures are words; the mesh stands without them
            result.setdefault("notes", []).append(f"the built sizes at the marks could not be read back ({exc})"[:300])
        if plan.get("_limits"):
            facts["limits"] = _limits_built(ws, plan, q, result["applied"])
        facts["cfd"] = {"wall_cell_mm": round(float(plan["wall_m"]) * 1e3, 5),
                        "far_cell_mm": round(float(plan["far_m"]) * 1e3, 4),
                        "layer_coverage_pct": q.get("layer_coverage_pct"), "route": (q.get("bodyfit") or {}).get("route")}
        jump = q.get("layer_to_core_jump") or {}
        if jump.get("median") is not None:
            # the step from the last layer to the air over it (layer_census.core_jump: the cell over each whole stack,
            # by height), with the stack that closes it
            facts["cfd"]["layer_top_jump"] = {
                "median": jump.get("median"), "p95": jump.get("p95"), "warn_above": jump.get("warn_above"),
                "measure": "the air cell just over each whole stack, its height over the last layer's (middle value "
                           "over the wall)",
                **layer_top_fix(plan, float(jump["median"]), float(jump.get("warn_above") or 5.0),
                                cells=q.get("cells"), prisms=q.get("prisms"))}
        air = _air_cells(ws, plan)
        if air is not None:
            arrays["VC"], arrays["VH"], facts["air"] = air
            bad = facts["air"].pop("bad_cells", None)
            if bad:
                # the worst cells as the engineer's bad elements (look_bad_elements, the bad spots it may look at)
                facts["bad_elements"] = {"cfd": True, "metric": bad["metric"],
                                         "max_non_ortho_by_kind": bad["max_non_ortho_by_kind"],
                                         "over_65_deg": bad["over_65_deg"], "over_70_deg": bad["over_70_deg"],
                                         "skew_over_4": bad["skew_over_4"], "worst": bad["worst_non_ortho"],
                                         "worst_skewness": bad["worst_skewness"]}
            for reg in facts["air"].get("regions") or []:
                # each region's row says what the air there was built at
                row = next((r for r in result["applied"] if str(r.get("id")) == str(reg.get("id"))), None)
                if row is None or not row.get("done") or "built in the air" in str(row.get("note")):
                    continue
                row["note"] += " - " + region_built_words(reg)
        if result.get("rework_views"):
            # each redone area's views (its whole and its edge), for the look (picture_set.spots lists them first)
            facts["reworked_areas"] = list(result["rework_views"])
            facts["reworked"] = {"base": result.get("reworked"), "records": result.get("rework_records") or []}
        facts["downloads"] = downloads(ws)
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
    if verb == "fine":
        from meshpipeline.engineer.routes.gmsh_fea import _fine
        _fine(job)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
