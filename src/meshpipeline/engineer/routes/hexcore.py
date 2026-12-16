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
                box = next(r for r in c["where"] if isinstance(r, dict))
                if "box" in box:
                    x0, y0, z0, x1, y1, z1 = (float(v) * m for v in box["box"])
                    plan["wake_min"] = [min(x0, x1), min(y0, y1), min(z0, z1)]
                    plan["wake_max"] = [max(x0, x1), max(y0, y1), max(z0, z1)]
                    plan["wake_m"] = size * m
                    done(f"cells {size:g} mm in the box (the hex core's refinement box)")
                else:
                    done("the hex core refines a box, not a sphere or a point: give the region as a box", ok=False)
            else:
                done("the hex core takes one size for the whole wall; a size on single faces or edges is not a hex "
                     "core setting (the gmsh-only CFD route takes it)", ok=False)
        elif op == "layers":
            if _wall_place(c.get("where") or [], scene) != "wall":
                done("the hex core puts the same layers on the whole wall; layers on single faces are not a hex core "
                     "setting (the gmsh-only CFD route takes them on the whole wall too)", ok=False)
                continue
            n = int(c.get("count") or plan.get("layers") or 0)
            g = float(c.get("growth") or plan.get("layer_growth") or 1.2)
            plan["layers"], plan["layer_growth"], plan["layers_typed"] = n, g, True
            if c.get("first_mm"):
                plan["first_m"] = float(c["first_mm"]) * m
            elif c.get("total_mm") and n > 0:
                total = float(c["total_mm"]) * m
                plan["first_m"] = total * (g - 1.0) / (g ** n - 1.0) if abs(g - 1.0) > 1e-9 else total / n
            plan["layer_words"] = (f"{n} layers growing {g:g}, the first "
                                   f"{float(plan.get('first_m') or 0) / m:.3g} mm high (the engineer's layers)")
            done(f"{n} layers on the whole wall, growing {g:g}x, first layer "
                 f"{float(plan.get('first_m') or 0) / m:.3g} mm")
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
        elif op in ("graded_size", "expression_size"):
            done("the hex core grows its cells from the wall at one rate; a graded or formula size is a gmsh "
                 "setting (the gmsh-only CFD route takes it)", ok=False)
        elif op == "auto_refinement":
            done("the hex core always refines curved and thin places on its own; it cannot be switched here",
                 ok=bool(c.get("on", True)))
    return plan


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
        try:
            plan = plan_case(ws, state, wrap_reason=wrap)
        except GroundUnusable as exc:
            result["error"] = str(exc)
            return
        if plan is None:
            result["error"] = "the hex core found no closed wall to plan on"
            return
        plan = plan_overrides(plan, controls, scene, result["applied"])
        P.write_spec(ws, plan)
        write_json(out / "plan.json", plan)
        result["notes"].append(P.plan_words(plan))
        result["planned"] = True
    except Exception as exc:      # noqa: BLE001 - one bad build is reported, never fatal to the run
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        write_json(out / "result.json", result)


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
        facts["cfd"] = {"wall_cell_mm": round(float(plan["wall_m"]) * 1e3, 5),
                        "far_cell_mm": round(float(plan["far_m"]) * 1e3, 4),
                        "layer_coverage_pct": q.get("layer_coverage_pct"), "route": (q.get("bodyfit") or {}).get("route")}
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
