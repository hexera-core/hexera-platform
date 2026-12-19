# Responsibility: The hex core inside a part (internal CFD) for the engineer: the fluid region the run found once (engines/bodyfit/internal.stage_fluid), planned for each build by the hex core's internal planner with the engineer's commands as its inputs, built where OpenFOAM is, and measured the same way as the hex core round a body.
# Owns: the child program (`python -m meshpipeline.engineer.routes.hexcore_internal plan|measure <job.json>`): the command-to-plan mapping inside a part (sizes on the wall, on faces and edges, in regions of the fluid; the layer stack; the count; the growth), the openings as the run's names, and the one inside-wrap try of a build whose CAD fluid faces could not be meshed.
# Boundaries: the hex core decides nothing new here - its planner fills what the engineer did not command and its runner builds as always. What it has no setting for inside a part (a far-field box, a ground, layers on chosen faces) comes back as not done, in plain words, so the engineer tells the user and does the closest.
# Collaborates with: engineer/routes/hexcore.py (the build, the reworks, the measures), engines/bodyfit/internal.py (stage_fluid, plan_case, rewrap_wall), engines/cfd_engineer.InternalCfdJob.
from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from meshpipeline.engineer.routes.base import write_json
from meshpipeline.engineer.routes.hexcore import NOT_INPUTS, HexCore, _faces_of, _result, _wall_place, commands_only

MODULE = "meshpipeline.engineer.routes.hexcore_internal"
#: where a route with no staged run (a study worker's, a lab's) finds the fluid itself, under its run folder
STAGED_HERE = "staged_fluid"
#: a region's sample points are at most this many along its longest side (the size file's points; each is held across
#: its own spacing, so the region's cells are the size asked right through it)
REGION_SAMPLES = 40
#: what a hexahedra command does inside a part (INT-tmp22 + 23, engines/bodyfit/hexcore.choose_inside)
CUBES_WORDS = ("cubes fill each passage wide enough to hold them (the layers and the band of tetrahedra on both walls "
               "and at least 4 cubes across); tetrahedra fill the narrower ones. When the cubes cannot be built the "
               "fluid is tetrahedra and the build says why")
#: the words of a command that needs a box round the body
NO_BOX = ("inside a part there is no far-field box: the fluid is the part's inside between its openings, so this has "
          "nothing to set")


class HexCoreInternal(HexCore):
    """Internal CFD on the hex core: prism layers on the part's wetted wall, tetrahedra filling the fluid (cubes in the
    passages with room for them when the engineer sets hexahedra), the openings as named patches - an OpenFOAM case. `base` is the run's staged
    workspace with its fluid found (engines/bodyfit/internal.STAGED_FLUID); a route with no such base finds the fluid
    itself once, under its run folder, from its CAD and the openings in its state."""

    module = MODULE

    def job_words(self) -> str:
        """The header's line for this job: what kind of CFD it is (engineer/session's header)."""
        return ("This is INTERNAL flow: the fluid fills the part's inside and flows between its openings (the named "
                "inlets and outlets below). There is no far-field box, no ground and no flow axis to set. The fill is "
                "prisms on the wall and tetrahedra filling the fluid (a few polyhedra where they join) - NO cube core "
                "unless you set elements kind hexahedra: then " + CUBES_WORDS + ".")

    def defaults(self, scene) -> dict[str, Any]:
        return internal_defaults()

    def named(self) -> list[dict[str, Any]]:
        """THE RUN'S NAMES, AS FACTS: the wetted wall and each opening the user approved (their own names, as the
        delivered case's patches carry them), with what the staging measured of each when the fluid is found."""
        from meshpipeline.engines.bodyfit.internal import staged_facts
        staged = staged_facts(Path(self.base)) if self.base else {}
        sizes = {str(o["name"]): o for o in staged.get("openings") or []}
        patches = [p for p in self.state.get("intake_patches") or [] if isinstance(p, dict) and p.get("name")]
        wall = str(staged.get("wall_name") or next((p["name"] for p in patches if str(p.get("type")) == "wall"),
                                                   "wall"))
        out = [{"name": wall, "is": "the part's wetted wall: every face the fluid touches"}]
        for p in patches:
            name, kind = str(p["name"]), str(p.get("type") or "")
            if name == wall or kind == "wall":
                continue
            is_ = {"inlet": "an inlet: an opening the fluid enters by",
                   "outlet": "an outlet: an opening the fluid leaves by"}.get(kind, kind or "a named opening")
            row = {"name": name, "is": is_}
            # what the staging measured of it; before the run (the talk) what the intake approved: its size and place
            row.update({k: v for k, v in sizes.get(name, {}).items() if k not in ("name", "role")}
                       or {k: p[k] for k in ("diameter_mm", "area_mm2", "near_mm") if p.get(k) is not None})
            out.append(row)
        if not any(str(p.get("type") or "") in ("inlet", "outlet") for p in patches):
            out.append({"name": "(the openings)", "is": "none confirmed yet: the user marks where the flow goes in and "
                                                        "out on the part check, and Proceed waits for that"})
        if not staged:
            out.append({"name": "(the fluid)", "is": "the part's inside between the openings: built and measured when "
                                                    "the run starts, before the first build"})
        else:
            out.append({"name": "(the fluid)", "is": staged.get("fluid_built_as"),
                        **{k: staged[k] for k in ("fluid_volume_cm3", "separate_spaces", "spaces_left_out",
                                                  "region_check", "inside_wrap") if staged.get(k)}})
        return out

    def _staged_base(self, run_dir: Path) -> tuple[str, str]:
        """(the staged workspace each build plans from, "" or the reason no fluid could be found)."""
        from meshpipeline.engines.bodyfit.internal import read_staged, stage_fluid
        if self.base and read_staged(Path(self.base)) is not None:
            return self.base, ""
        here = Path(run_dir) / STAGED_HERE
        if read_staged(here) is not None:
            return str(here), ""
        shutil.rmtree(here, ignore_errors=True)
        here.mkdir(parents=True, exist_ok=True)
        if self.base and Path(self.base).is_dir():
            for f in Path(self.base).iterdir():
                if f.is_file() and f.name not in NOT_INPUTS:
                    shutil.copy2(f, here / f.name)
        if not any(here.iterdir()):
            _stage_cad(Path(self.cad), here, self.k)
        got = asyncio.run(stage_fluid(here, self.state, job_id=self.job_id, publish=None,
                                      source_path=_source(here)))
        return (str(here), "") if got.get("ok") else ("", str(got.get("words") or "no fluid was found to mesh"))

    def build(self, run_dir: Path, build_id: str, controls: list[dict[str, Any]], **kw):
        from meshpipeline.engineer.routes.base import BuildResult
        base, why = self._staged_base(Path(run_dir))
        if not base:
            return BuildResult(build_id=build_id, ok=False, seconds=0.0, engine=self.name, applied=[], notes=[],
                               error=why)
        self.base = base
        got = super().build(run_dir, build_id, controls, **kw)
        if got.ok or not wall_not_meshed(Path(run_dir) / "builds" / build_id):
            return got
        # INS-54, ONE TRY INSIDE THIS BUILD: the fluid's CAD faces could not be meshed - the wall wrapped from the
        # part's inside is built instead, with the same commands, and said on the build
        self._rewrap = True
        try:
            again = super().build(run_dir, build_id, controls, **kw)
        finally:
            self._rewrap = False
        if again.ok:
            again.notes = [*again.notes, "The fluid's own CAD faces could not be meshed, so this build meshed the wall "
                                         "wrapped from the part's inside instead."]
            return again
        return got

    #: the internal mesher's local fixes stay beside the build too (local_fixes reads them)
    native_keys = (*HexCore.native_keys, "surface", "spaces", "spaces_not_meshed", "routes")

    def job_extra(self) -> dict[str, Any]:
        return {"rewrap": True} if getattr(self, "_rewrap", False) else {}


def _source(here: Path) -> str:
    from meshpipeline.engines.bodyfit.staging import read_cad_record
    try:
        return str(here / read_cad_record(here)["file"])
    except Exception:  # noqa: BLE001 - a triangle file: its staged surface
        return str(here / "input.stl")


def wall_not_meshed(out: Path) -> bool:
    """Whether a failed build stopped at the wall of a CAD fluid (its faces not meshed, or no filler made a cell of
    them) - the one failure the inside wrap's wall can mend."""
    try:
        nat = json.loads((out / "native.json").read_text())
    except (OSError, ValueError):
        return False
    rec = nat.get("bodyfit") or {}
    surf = rec.get("surface") or {}
    tried = [r for r in rec.get("routes") or [] if isinstance(r, dict)]
    # 19 Dec, lab (Y manifold): the routes tried were not kept beside the build, so "no filler made a cell" was never
    # seen and the wrap never tried - the pick's own "no method gave a mesh" says it too
    picked_none = "pick" in rec and not (rec.get("pick") or {}).get("route")
    unfilled = bool(surf.get("ok")) and ((bool(tried) and not any(int(r.get("cells") or 0) for r in tried))
                                         or picked_none)
    try:
        staged = json.loads((out / "case" / "bodyfit_staging.json").read_text())
    except (OSError, ValueError):
        staged = {}
    return staged.get("source") != "inside_wrap" and bool(surf) and (not surf.get("ok") or unfilled)


def _stage_cad(cad: Path, ws: Path, unit_to_mm: float) -> None:
    """A route with no staged run: its part staged as the hex core reads it (a CAD body and its record, or a triangle
    file's metre surface)."""
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD, CAD_STEM
    if cad.suffix.lower() == ".stl":
        from meshpipeline.cad.stl_io import write_stl_binary
        from meshpipeline.engineer.gmsh_facts import surface_triangles
        write_stl_binary(ws / "input.stl", surface_triangles(cad) * float(unit_to_mm or 1.0) * 1e-3)
        return
    dst = ws / f"{CAD_STEM}{cad.suffix.lower()}"
    shutil.copy2(cad, dst)
    (ws / CAD_RECORD).write_text(json.dumps({"file": dst.name, "to_metres": float(unit_to_mm or 1.0) * 1e-3}))


def internal_defaults() -> dict[str, Any]:
    """What the hex core does inside a part with anything the engineer leaves unset (engines/bodyfit/internal_plan),
    told to the engineer BEFORE it decides (look_engines)."""
    from meshpipeline.engines.bodyfit import internal_plan as IP
    from meshpipeline.engines.bodyfit import plan as P
    return {
        "wall_cells": {"rule": f"from the passages: about {IP.CELLS_ACROSS:g} cells across each passage at the wall, "
                       "finer at sharp edges and narrow places, never under the floor the budget allows"},
        "growth_into_the_fluid": {"value": IP.SIZE_GROWTH, "rule": "each cell at most this times the one before it, "
                                  "from the wall in to the middle of the passages"},
        "layers": {"count": P.DEFAULT_LAYERS, "growth": P.DEFAULT_GROWTH,
                   "rule": f"{P.DEFAULT_LAYERS} layers growing {P.DEFAULT_GROWTH:g}, the last "
                           f"{P.LAST_LAYER_REL:g} of the wall cell, on the whole wetted wall"},
        "openings": "each opening is its own patch, meshed flat across its mouth",
        "cells_without_asking": P.cell_aim(),
        "layer_routes": "the layer builders inside a part run in their own order (cell by cell, then grown on the "
                        "wall); the best mesh is kept",
        "shape_mend": "a few badly shaped cells are mended in place after the fill (always on)",
        "curved_faces": {"cells_a_turn": _curvature_points(),
                         "rule": f"a curved wall gets at least {_curvature_points()} cells round a full turn whatever "
                                 "size is set, so no wall cell there is coarser than the turn's length over that "
                                 "count; auto_refinement off with what curvature makes the set size the wall's, "
                                 "points_per_circle changes the count"},
        "not_inside_a_part": "a far-field box, a ground, a flow axis, layers on chosen faces only (layers grow on the "
                             "whole wetted wall: count 0 for none), formula sizes",
    }


# ------------------------------------------------------------------------------------------------- the commands
def _points_of_faces(faces: list[str], scene_npz: Path):
    import numpy as np
    a = np.load(scene_npz)
    tags = [int(str(f)[1:]) for f in faces]
    sel = np.isin(a["F"], tags)
    return (a["X"][np.unique(a["T"][sel])] * 1e-3) if sel.any() else np.zeros((0, 3))


def _points_of_edges(edges: list[str], scene_npz: Path):
    import numpy as np
    a = np.load(scene_npz)
    if "L" not in a.files:
        return np.zeros((0, 3))
    tags = [int(str(e)[1:]) for e in edges]
    return a["L"][np.isin(a["Lc"], tags)] * 1e-3


def region_points(r: dict[str, Any], size_m: float):
    """Sample points over a region (its numbers in mm, the points in metres), each held across its own spacing:
    (points, hold in metres), or None for no region."""
    import numpy as np
    if r.get("box"):
        b = np.asarray(r["box"], float) * 1e-3
        lo, hi = b[:3], b[3:]
        ref = {"box": list(map(float, r["box"]))}
    elif r.get("sphere"):
        s = np.asarray(r["sphere"], float) * 1e-3
        lo, hi = s[:3] - s[3], s[:3] + s[3]
        ref = {"sphere": list(map(float, r["sphere"]))}
    elif r.get("point") and r.get("radius_mm"):
        c, rad = np.asarray(r["point"], float) * 1e-3, float(r["radius_mm"]) * 1e-3
        lo, hi = c - rad, c + rad
        ref = {"sphere": [*map(float, r["point"]), float(r["radius_mm"])]}
    elif r.get("cylinder") or r.get("cone"):
        key = "cylinder" if r.get("cylinder") else "cone"
        c = np.asarray(r[key], float)
        ends = c[:6].reshape(2, 3) * 1e-3
        rad = float(max(c[6:])) * 1e-3
        lo, hi = ends.min(axis=0) - rad, ends.max(axis=0) + rad
        ref = {key: list(map(float, r[key]))}
    else:
        return None
    span = float((hi - lo).max())
    step = max(2.0 * size_m, span / REGION_SAMPLES)
    axes = [np.arange(lo[i] + 0.5 * step, hi[i], step) if hi[i] - lo[i] > step else np.array([(lo[i] + hi[i]) / 2])
            for i in range(3)]
    P = np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, 3)
    try:
        from meshpipeline.engineer.mesh_facts import MeshFacts
        probe = MeshFacts.__new__(MeshFacts)
        P = P[probe._inside(ref, P * 1e3)]
    except Exception:  # noqa: BLE001 - the region's box then
        pass
    return P, 0.87 * step


def _curvature_points() -> int:
    """The cells a full turn of a curved wall gets when nothing is set: the internal mesher's own."""
    from meshpipeline.engines.bodyfit.internal_mesh import CURVATURE_POINTS
    return int(CURVATURE_POINTS)


def commands(controls: list[dict[str, Any]], scene: dict[str, Any], scene_npz: Path,
             applied: list[dict[str, Any]]) -> dict[str, Any]:
    """The engineer's commands as the internal planner's inputs (engines/bodyfit/internal.plan_case `commands`), with
    a row said for each in `applied` - done, or what is closest and why. Sizes in metres. Keys starting "_" are for
    the measures, not the planner."""
    cmd: dict[str, Any] = {}
    limits: list[dict[str, Any]] = []
    m = 1e-3
    for c in controls:
        op, cid = c.get("op"), c.get("id")

        def done(note: str, ok: bool = True, cid: Any = cid, op: Any = op) -> None:
            applied.append({"id": cid, "op": op, "done": ok, "note": note})

        if op == "size":
            place = _wall_place(c.get("where") or [], scene)
            size = float(c["size_mm"])
            if place == "wall":
                cmd["wall_m"] = size * m
                cmd["min_m"] = min(float(cmd.get("min_m") or size * m), size * m)
                done(f"wall cells {size:g} mm on the whole wetted wall")
            elif place == "region":
                said = []
                for r in (x for x in c["where"] if isinstance(x, dict)):
                    got = region_points(r, size * m)
                    if got is None or not len(got[0]):
                        continue
                    cmd.setdefault("spots", []).append({"points": got[0].tolist(), "m": size * m, "hold_m": got[1],
                                                        "id": cid})
                    # 19 Dec, lab: the plan's floor stayed the wall's 3 mm and gmsh clamped the region's 1.5 mm to it
                    cmd["min_m"] = min(float(cmd.get("min_m") or size * m), size * m)
                    said.append(", ".join(f"{k} {v}" for k, v in r.items()))
                if said:
                    done(f"cells of {size:g} mm in " + "; ".join(said) + ", the wall inside it too (growing back at "
                         "the fill's own rate)")
                else:
                    done("no region inside the fluid was given (a box, sphere, cylinder, cone or point with a radius)",
                         ok=False)
            else:
                where = c.get("where") or []
                edges = [str(r) for r in where if str(r).startswith("E")]
                faces = _faces_of([r for r in where if str(r) not in edges], scene)
                said = []
                if faces:
                    pts = _points_of_faces(faces, scene_npz)
                    if len(pts):
                        cmd.setdefault("spots", []).append({"points": pts.tolist(), "m": size * m, "on_wall": True,
                                                            "id": cid})
                        cmd["min_m"] = min(float(cmd.get("min_m") or size * m), size * m)
                        said.append(f"cells of {size:g} mm on {', '.join(faces)}, growing back to the wall's own "
                                    "cells around them")
                if edges:
                    pts = _points_of_edges(edges, scene_npz)
                    if len(pts):
                        cmd.setdefault("spots", []).append({"points": pts.tolist(), "m": size * m, "on_wall": True,
                                                            "id": cid})
                        cmd["min_m"] = min(float(cmd.get("min_m") or size * m), size * m)
                        said.append(f"a band of {size:g} mm cells along {', '.join(edges)}")
                if not said:
                    done("no face or edge of the part's wetted wall was named", ok=False)
                    continue
                done("; ".join(said))
        elif op == "layers":
            place = _wall_place(c.get("where") or [], scene)
            if place != "wall":
                done("inside a part the layers grow on the whole wetted wall, not on chosen faces only: set them on "
                     "the wall (count 0 for none)", ok=False)
                continue
            stack = {"count": int(c["count"]) if c.get("count") is not None else None,
                     "first_m": float(c["first_mm"]) * m if c.get("first_mm") else None,
                     "total_m": float(c["total_mm"]) * m if c.get("total_mm") else None,
                     "growth": float(c["growth"]) if c.get("growth") else None}
            cmd["layers"] = stack
            if stack["count"] == 0:
                done("no layers on the wall")
            else:
                said = [f"{stack['count']} layers" if stack["count"] else "the default count of layers"]
                if stack["growth"]:
                    said.append(f"growing {stack['growth']:g}x")
                if stack["first_m"]:
                    said.append(f"first layer {stack['first_m'] / m:.3g} mm")
                elif stack["total_m"]:
                    said.append(f"{stack['total_m'] / m:.3g} mm thick in all")
                else:
                    said.append("the first layer from the wall cell (the last layer 0.4 of it)")
                done(" ".join([said[0], "on the whole wetted wall,", ", ".join(said[1:])]))
        elif op == "growth":
            rate = float(c["rate"])
            cmd["size_growth"] = max(rate, 1.01)
            done(f"cells grow {rate:g}x from one to the next, from the wall in")
        elif op == "count_target":
            cmd["target"] = int(float(c["elements"]))
            done(f"sized for about {int(float(c['elements'])):,} cells (the count is approximate)")
        elif op == "graded_size":
            near, far, over = float(c["near_mm"]), float(c["far_mm"]), float(c["over_mm"])
            if _wall_place(c.get("from") or [], scene) == "wall" and over > 0 and far >= near:
                cmd["wall_m"], cmd["max_m"] = near * m, far * m
                cmd["size_growth"] = 1.0 + max((far - near) / over, 0.01)
                done(f"{near:g} mm at the wall, growing to {far:g} mm {over:g} mm in")
            else:
                done("inside a part the size grades from the whole wetted wall only", ok=False)
        elif op == "quality_limits":
            g = c.get("max_growth")
            if g is not None:
                cmd["size_growth"] = min(float(cmd.get("size_growth") or 99.0), max(float(g), 1.01))
            limits.append(c)
            done("measured on the built mesh and said; " + (f"cells grow at most {float(g):g}x" if g is not None
                                                            else "the levers are a gentler growth and finer wall "
                                                                 "cells where it misses"))
        elif op == "auto_refinement":
            if not c.get("on", True):
                what = {str(k) for k in c.get("what") or ("curvature", "sharp_edges")}
                off = []
                if "curvature" in what:
                    cmd["curvature_points"] = 0
                    off.append("curved faces")
                if "sharp_edges" in what:
                    cmd["sharp"] = False
                    off.append("sharp edges")
                if off:
                    done("the finer cells on " + " and ".join(off) + " are off on the whole wall: the wall cells are "
                         "the sizes set (a curved face is then as coarse as they are)")
                else:
                    done("inside a part only the finer cells on curved faces and sharp edges switch off; the cells "
                         "across narrow passages are the plan's own (set a size there instead)", ok=False)
            else:
                ppc = c.get("points_per_circle")
                if ppc:
                    cmd["curvature_points"] = max(int(ppc), 0)
                done(f"curved faces get {int(ppc)} cells round a full circle" if ppc else
                     f"the hex core refines curved faces ({_curvature_points()} cells a turn), sharp edges and narrow "
                     "passages on its own inside a part")
        elif op == "elements":
            kind = str(c.get("kind") or "")
            if kind in ("hexahedra", "hex_core", "hexahedra_core", "hex_dominant"):
                cmd["cubes"] = True
                done(CUBES_WORDS)
            elif kind in ("tetrahedra", ""):
                done("prisms on the wall and tetrahedra filling the fluid")
            else:
                done(f"inside a part the hex core makes prisms on the wall and tetrahedra filling the fluid, or cubes "
                     f"in the wide passages (kind hexahedra), not {kind}", ok=False)
        elif op in ("flow", "domain", "ground"):
            done(NO_BOX, ok=False)
    if limits:
        cmd["_limits"] = {k: float(lc[k]) for lc in limits for k in ("max_non_ortho", "max_skewness",
                                                                     "max_aspect_ratio", "min_quality", "max_growth")
                          if lc.get(k) is not None}
        cmd["_limits_id"] = limits[-1].get("id")
    rowed = {r.get("id") for r in applied}
    for c in controls:
        if c.get("id") not in rowed and c.get("op") not in ("engine", "rework"):
            applied.append({"id": c.get("id"), "op": c.get("op"), "done": False,
                            "note": f"the hex core inside a part has no setting for "
                                    f"{str(c.get('op')).replace('_', ' ')}; nothing changed for it"})
    return cmd


# ---------------------------------------------------------------------------------------------- the child program
def copy_staged(base: Path, ws: Path) -> bool:
    """The run's staged inputs and its found fluid copied into this build's case (files, and the folders the staging
    made)."""
    from meshpipeline.engines.bodyfit.internal import read_staged
    if not base.is_dir():
        return False
    staged = read_staged(base)
    if staged is None:
        return False
    made = set(staged.get("made") or [])
    for f in base.iterdir():
        if f.is_file() and f.name not in NOT_INPUTS and not f.name.endswith(".log"):
            shutil.copy2(f, ws / f.name)
        elif f.is_dir() and f.name in made:
            shutil.copytree(f, ws / f.name, dirs_exist_ok=True)
    return True


def _plan(job: dict[str, Any]) -> None:
    from meshpipeline.engines.bodyfit import internal as I
    from meshpipeline.engines.bodyfit import internal_plan as IP
    from meshpipeline.engines.bodyfit import plan as P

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
        if not copy_staged(Path(str(job.get("base") or "")), ws):
            result["error"] = "the fluid inside the part was not found before this build"
            return
        state = commands_only(ws, job.get("state"))
        staged = I.read_staged(ws) or {}
        rec, fluid = dict(staged["rec"]), dict(staged.get("fluid") or {})
        if job.get("rewrap"):
            got = I.rewrap_wall(ws, state, unfilled=False)
            if got is None:
                result["error"] = "the wall wrapped from the part's inside could not be built either"
                return
            rec, fluid = got
        cmd = commands(controls, scene, scene_path.with_suffix(".npz"), result["applied"])
        plan = I.plan_case(ws, state, rec, fluid, commands={k: v for k, v in cmd.items() if not k.startswith("_")})
        if plan is None:
            result["error"] = "the hex core found no wall inside the part to plan on"
            return
        if cmd.get("_limits"):
            plan["_limits"], plan["_limits_id"] = cmd["_limits"], cmd.get("_limits_id")
        P.write_spec(ws, plan)
        write_json(out / "plan.json", plan)
        result["notes"].append(IP.plan_words(plan))
        result["estimated_cells"] = int(plan.get("estimated_cells") or 0)
        result["planned"] = True
    except Exception as exc:      # noqa: BLE001 - one bad build is reported, never fatal to the run
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        write_json(out / "result.json", result)


def opening_facts(ws: Path, plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Each opening of the built case: its faces and area (mm2), as the delivered patch is."""
    import numpy as np

    from meshpipeline.engines.bodyfit.polymesh_surface import read_boundary_faces, read_boundary_patches, read_points
    pm = ws / "constant" / "polyMesh"
    P = np.asarray(read_points(pm), dtype=float) * 1e3
    names = {str(p.get("name")): str(p.get("role") or "") for p in plan.get("ports") or []}
    out = []
    for p in read_boundary_patches(pm):
        if p["name"] not in names:
            continue
        area = 0.0
        for f in read_boundary_faces(pm, p["start_face"], p["n_faces"]):
            v = P[f]
            area += 0.5 * float(np.linalg.norm(np.cross(v[1:-1] - v[0], v[2:] - v[0]), axis=1).sum())
        out.append({"name": p["name"], "role": names[p["name"]], "faces": int(p["n_faces"]),
                    "area_mm2": round(area, 3)})
    return out


def local_fixes(out: Path) -> list[str]:
    """INT-tmp17: what the mesher fixed in one place on this build, as its record words it (Opus tells the user) - small closed pieces dropped off
    a triangle wall, a wall meshed as the remesher laid it, separate spaces left without a mesh while the others were
    meshed. The openings of a space left out are recorded as left as wall (the INT-tmp9 way) in the build's case, so
    the gates and the verdict hold the mesh to the spaces meshed."""
    try:
        rep = (json.loads((out / "native.json").read_text()).get("bodyfit") or {})
    except (OSError, ValueError):
        return []
    lines: list[str] = []
    for s in [rep.get("surface") or {}, *[(sp or {}).get("surface") or {} for sp in rep.get("spaces") or []]]:
        for key in ("pieces_dropped", "put_back_skipped"):
            said = str(((s or {}).get(key) or {}).get("words") or "")
            if said:
                lines.append(said)
    told: dict[str, str] = {}
    for sp in rep.get("spaces_not_meshed") or []:
        said = str((sp or {}).get("words") or "")
        if said:
            lines.append(said)
            told.update({str(n): said for n in sp.get("openings") or []})
    if told:
        from meshpipeline.cad.internal_surface import leave_as_wall
        leave_as_wall(out / "case", told)
    return lines


def _measure(job: dict[str, Any]) -> None:
    from meshpipeline.engineer.routes import hexcore as HX
    HX._measure(job)
    out = Path(job["out"])
    res = _result(out)
    if not res.get("ok") or not res.get("facts_path"):
        return
    try:
        facts = json.loads(Path(res["facts_path"]).read_text())
        plan = json.loads((out / "plan.json").read_text())
        facts.setdefault("cfd", {}).pop("far_cell_mm", None)
        facts["cfd"]["flow"] = "internal"
        facts["cfd"]["openings"] = opening_facts(out / "case", plan)
        from meshpipeline.engines.bodyfit.internal import staged_facts
        fixes = local_fixes(out)
        facts["cfd"]["fluid"] = staged_facts(out / "case")
        if fixes:
            facts["cfd"]["fixed_in_one_place"] = fixes
            res.setdefault("notes", []).extend(fixes)
            write_json(out / "result.json", res)
        (facts.get("air") or {}).pop("far_out", None)
        write_json(Path(res["facts_path"]), facts)
    except Exception as exc:  # noqa: BLE001 - the openings' figures are words; the mesh stands without them
        res.setdefault("notes", []).append(f"the openings could not be measured ({exc})"[:300])
        write_json(out / "result.json", res)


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
    from meshpipeline.engineer.routes import hexcore as HX
    return HX.main(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv))


__all__ = ["HexCoreInternal", "MODULE", "commands", "copy_staged", "internal_defaults", "opening_facts",
           "region_points", "wall_not_meshed"]
