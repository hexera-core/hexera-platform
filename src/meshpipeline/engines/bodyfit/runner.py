# Responsibility: Run a body-fitted plan where the mesh is built (the mesh image): the closed-solid test and wall surface, route A, route B when A misses a check, the pick, and an OpenFOAM case measured the way every polyMesh engine is measured; and give the pipeline the engine's runtime names.
# Owns: the native run (bodyfit_mesh.py stages, gmshToFoam, the wall retype, snappyHexMesh layers-only for route B, checkMesh, the layer census, the volume export), its time and its record.
# Boundaries: no plan is chosen here (engines/bodyfit/plan.py); the OpenFOAM-family finalize, quality reading and solvability are this bundle's engine-local copies of cfMesh's.
# Collaborates with: engines/dispatch.py (_run_bodyfit_local), engines/bodyfit/adapter.py (forwards here), engines/bodyfit/finalize.py (calls back by name: check_mesh, write_manifest, read_stl_solids, inspect_stl, export_volume_vtk, build_review_msh, review_geometry_stls).
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from meshpipeline.cad.cad_tessellate import tessellate_to_stl as _cad_tessellate_to_stl

# THE ENGINE'S DECLARED NAMESPACE (as in engines/cfmesh/cfmesh_runner.py): the finalize resolves these by name
# off the engine it is handed, so each import below is used at run time.
from meshpipeline.cad.stl_io import inspect_stl, read_stl_solids  # noqa: F401
from meshpipeline.engines.bodyfit import hexcore as HX
from meshpipeline.engines.bodyfit import hexcore_block as HB
from meshpipeline.engines.bodyfit import last_rung as LR
from meshpipeline.engines.bodyfit import plan as P
from meshpipeline.engines.bodyfit.finalize import finalize  # noqa: F401  (engine-adapter seam)
from meshpipeline.engines.bodyfit.foam_exec import (  # noqa: F401
    _DEFAULT_BASHRC,
    _foam_env,
    check_mesh,
    export_volume_vtk,
)
from meshpipeline.engines.bodyfit.solvability import check_solvability  # noqa: F401  (engine-adapter seam)
from meshpipeline.engines.bodyfit.staging import stage_cad
from meshpipeline.engines.domain_extent_gate import (  # noqa: F401  (engine-adapter seam)
    extent_gate_for_request as check_domain_extents,
)
from meshpipeline.engines.manifest import write_manifest  # noqa: F401
from meshpipeline.engines.mesher_stage import note as note_stage
from meshpipeline.render.review_artifacts import build_review_msh  # noqa: F401
from meshpipeline.sandbox.safe_exec import run_guarded, scrubbed_subprocess_env

logger = logging.getLogger(__name__)

name = "bodyfit"

REVIEW_STL = "bodyfit_review.stl"
REPORT_FILE = "bodyfit_report.json"
QUALITY_FILE = "mesh_quality.json"
TIMING_FILE = "mesh_timing.json"
LOG_FILE = "log.bodyfit"
MODULE = "meshpipeline.engines.bodyfit.bodyfit_mesh"
NOT_CLOSED_RC = 3
#: the surface stage's exit when the wall folds or crosses itself (bodyfit_mesh.FOLDED)
FOLDED_RC = 5
#: what route B (and a fewer-layers retry, route P's and A2's rounds, the cubes' tetrahedra twin) needs left of the
#: run's time to be started. LAD-cfd-tmp69: 0 since 5 Dec - no route is skipped for time; only the job's own end stops
#: one from starting (was 120 s)
B_MIN_SECONDS = 0
#: LAD-cfd-tmp10: route B (tetrahedra from the wall's own triangles, then snappyHexMesh's layers) is not started when a
#: sound mesh is already built and B's tetrahedra are priced (wrapped_run.TETS_CELLS_PER_WALL_TRIANGLE) past B_OVER_SOUND
#: times its cells (lab, 4 Dec: a 970,762-triangle hull, its cube mesh sound at 2.68 M cells in 22 minutes; route B
#: then built 14.5 M tetrahedra in 31 minutes, with broken cells, and lost the pick)
B_OVER_SOUND = 2.0
RULE_B_SIZE = "LAD-cfd-tmp10"


def b_oversized(built, wall_triangles: int) -> str:
    """LAD-cfd-tmp10: why route B is not started (the first sound route of `built` and B's priced cells), "" when it
    may be."""
    from meshpipeline.engines.bodyfit.wrapped_run import TETS_CELLS_PER_WALL_TRIANGLE
    sound = next((r for r in built if r and "mesh_ok" in r and not r.get("fatal") and int(r.get("cells") or 0) > 0),
                 None)
    if sound is None or wall_triangles <= 0:
        return ""
    have = int(sound["cells"])
    est = int(TETS_CELLS_PER_WALL_TRIANGLE * wall_triangles)
    if est <= B_OVER_SOUND * have:
        return ""
    return (f"not started: a sound mesh of {have:,} cells is built, and tetrahedra from the wall's {wall_triangles:,} "
            f"triangles would make about {est:,} cells")
#: the cell kinds checkMesh counts, carried on every route's record (LAD-cfd-24's rows)
CELL_TYPES = ("hexahedra", "prisms", "pyramids", "tetrahedra", "polyhedra")
#: LAD-cfd-21: the fill probe's time (route B's plain fill took 9-15 s on the 300k-560k triangle board walls)
PROBE_SECONDS = 300
#: LAD-cfd-21, THE ROUTES' SHARE OF THE JOB'S TIME: with no sound mesh built, no route runs past this share of the
#: job's time budget (the plan's time_budget_s, else this run's cap), so the fallback ladder keeps the rest. From
#: the 123-part board (100-minute job): the ladder needed 41-53 minutes to deliver by cfMesh (00009520, 00015480,
#: old run) and up to 99 by snappy; this mesher delivered in 1-20 minutes on 95% of its parts and in 45 on the
#: heat sink (00025560, about 30 with the fill probe). 0.35 is 35 of the 100 minutes: the heat sink still fits,
#: and 65 are left for the ladder (00015480 lost its cfMesh mesh when this mesher took 17 and the wrap 58).
ROUTES_SHARE = 0.35
#: WALL-tmp1, THE WALL STAGE ON THE CAD KEEPS TO ITS SHARE AND NEVER ENDS THE RUN: it runs at most WALL_SHARE of the run's
#: time (run_budget); stopped there (or by the memory or stall guard), or stopped on the file as drawn (the kernel or the
#: mesher raised, the step died on a signal), it is run once more the second way (bodyfit_mesh.HEAL: the kernel's shape
#: fixes, MeshAdapt on every face) within what is left of the share, and when that does not give a wall the file is
#: wrapped (LAD-cfd-30) - said, never a step-aside and never a crash. Lab sweep, batch 001: the wall stage died on a
#: signal (one part), ran 11 of the 45 minutes in the kernel's join (one), and on the owner's vehicle ran past the limit
WALL_SHARE = 0.25
RULE_WALL = "WALL-tmp1"
#: the surface stage's exit when the runner stopped it at its share (or a guard did): no such exit comes from the stage
WALL_STOPPED_RC = 124
#: the second way is not started with less than this left of the wall's share
HEAL_MIN_SECONDS = 30.0
_POLYMESH = ("points", "faces", "owner", "neighbour", "boundary")


def run_budget(spec: dict, timeout: float) -> float:
    """WALL-tmp1: the seconds this run plans by - the plan's job budget (time_budget_s), never past the run's own cap
    (`timeout`): a share of a 6-hour job let the wrapped attempt plan 60 minutes inside a 45-minute run (lab sweep)."""
    cap = float(timeout)
    job = float(spec.get("time_budget_s") or 0.0)
    return min(job, cap) if job > 0 else cap


def _surface_or_heal(ws: Path, *, wall_by: float, threads: int) -> tuple[int, dict]:
    """WALL-tmp1: the CAD wall stage, kept to `wall_by`; stopped on the file as drawn, once more the second way. Returns
    (exit, record) - WALL_STOPPED_RC with record["stopped"] when the share ran out - never raises on a stop."""
    def once(extra: tuple[str, ...]) -> tuple[int, dict]:
        t = time.monotonic()
        # a way that dies writes no record: the one before it is never read as its own
        (Path(ws) / "bodyfit_surface.json").unlink(missing_ok=True)
        try:
            return _stage(ws, "surface", timeout=wall_by - time.monotonic(), threads=threads, extra=extra)
        except subprocess.TimeoutExpired as exc:
            return WALL_STOPPED_RC, {"stage": "surface", "ok": False, "why": _stopped_words(exc),
                                     "stopped": "memory" if getattr(exc, "out_of_memory", False) else
                                     "stall" if getattr(exc, "stalled", False) else "time",
                                     "seconds": round(time.monotonic() - t, 1)}
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    rc, rec = once(())
    if rc < 0:
        rec = {**rec, "why": f"the wall step stopped on the file as drawn (signal {-rc})", "signal": -rc}
    first = {k: rec.get(k) for k in ("why", "seconds", "stopped", "signal", "wrap_reason") if rec.get(k) is not None}
    # a join the kernel lost is not changed by the second way (it meshes faces): wrapped straight away
    as_drawn = rc == BM.FAILED or rc < 0 or (rc == BM.NOT_CLOSED and rec.get("wrap_reason") == BM.WRAP_FACES)
    if not as_drawn or wall_by - time.monotonic() < HEAL_MIN_SECONDS:
        return rc, rec
    rc2, rec2 = once(("heal",))
    if rc2 < 0:
        rec2 = {**rec2, "why": f"the wall step stopped on the file as drawn (signal {-rc2})", "signal": -rc2}
    rec2["first_way"] = {"rule": RULE_WALL, "exit": rc, **first}
    return rc2, rec2
_HDR = "FoamFile\n{{\n    version 2.0; format ascii; class dictionary; object {obj};\n}}\n"


def tessellate_to_stl(geom_path, out_stl, *, context=None, prepared=None,
                      stage_timeout_s: float | None = None):
    """The engine seam's tessellation: the CAD kept beside the case with its metre factor (the mesh script
    meshes the B-rep itself), and the shared OCC tessellation in metres for the plan, the review and the
    CAD-fidelity gate."""
    out_stl = Path(out_stl)
    stage_cad(geom_path, out_stl.parent, prepared)
    return _cad_tessellate_to_stl(Path(geom_path), out_stl, prepared=prepared)


def review_geometry_stls(workspace, internal_flow: bool = False) -> list:
    """The surface the reviewer navigates by: the body under its wall name and the far-field box (written with
    the plan), else the staged surface."""
    ws = Path(workspace)
    if internal_flow and (ws / "fluid_boundary.stl").exists():
        # INTERNAL (bodyfit-internal): the staged fluid boundary, every patch a solid (as Netgen's)
        return [ws / "fluid_boundary.stl"]
    return [ws / REVIEW_STL] if (ws / REVIEW_STL).exists() else [ws / "input.stl"]


def run_cartesian_mesh(workspace, *, timeout: int, context=None) -> dict:
    """The uniform run seam: to the mesh executor (the mesh image runs _run_bodyfit_local)."""
    from meshpipeline.contracts.mesh_execution import run_mesh
    return run_mesh(workspace, engine="bodyfit", timeout=timeout)


def retype_walls(polymesh: Path, walls: list[str]) -> list[str]:
    """gmshToFoam writes every patch as `type patch`; the wall becomes `type wall`."""
    b = polymesh / "boundary"
    text = b.read_text()
    changed: list[str] = []
    for w in walls:
        pat = re.compile(r"(^\s*" + re.escape(w) + r"\s*\n\s*\{[^}]*?)\btype\s+\w+\s*;", re.M)
        new, n = pat.subn(r"\1type            wall;", text)
        if n:
            text, changed = new, [*changed, w]
    text = re.sub(r"^\s*physicalType\s+\w+\s*;\s*\n", "", text, flags=re.M)
    b.write_text(text)
    return changed


def _drop_empty_default(polymesh: Path) -> None:
    b = polymesh / "boundary"
    text = b.read_text()
    m = re.search(r"^\s*defaultFaces\s*\n\s*\{([^}]*)\}\s*\n", text, re.M)
    if not m or not re.search(r"nFaces\s+0\s*;", m.group(1)):
        return
    text = text[:m.start()] + text[m.end():]
    count = re.search(r"^(\d+)\s*\n\(", text, re.M)
    if count:
        text = text[:count.start(1)] + str(int(count.group(1)) - 1) + text[count.end(1):]
    b.write_text(text)


from meshpipeline.engines.bodyfit.deliverable import RULE_NO_MESH_WHY, no_mesh_why  # noqa: E402,F401


def _foam(ws: Path, cmd: str, log: str, *, bashrc: str, timeout: float) -> int:
    """One native fill-side command. LAD-cfd-tmp69: `timeout` is no longer a limit - the command runs under the shared
    progress watch (its log lines and the case's mesh files growing are its progress) and is stopped only when it is
    stalled or crawling (fill_watch.WatchStopped, a TimeoutExpired with stalled=True)."""
    from meshpipeline.engines.bodyfit import fill_watch as FW
    (ws / log).write_text("")
    proc = FW.run(["bash", "-lc", f"source {bashrc} >/dev/null 2>&1 && {cmd}"], FW.kind_of_command(cmd),
                  log=ws / log, outputs=[str(ws / "constant" / "polyMesh" / "*"), str(ws / "processor*" / "*")],
                  cwd=str(ws), env=_foam_env())
    return int(proc.returncode)


#: THE STEP A NATIVE STAGE STARTS WITH, for the run's live line (engines/mesher_stage.note; the user reads the step's
#: words from contracts/narration.STAGES). A fill notes its own steps (bodyfit_mesh.volume: the layers, then the fill)
_STAGE_STEP = {"surface": "wall", "isurface": "wall", "wrap": "wrap"}


def _stage(ws: Path, stage: str, *, timeout: float, threads: int, extra: tuple[str, ...] = ()) -> tuple[int, dict]:
    from meshpipeline.contracts.native_time import STALL_WINDOW_S
    if stage in _STAGE_STEP:
        note_stage(ws, _STAGE_STEP[stage], stage)
    from meshpipeline.engines.bodyfit import fill_watch as FW
    kind = FW.kind_of_stage(stage)
    if kind is not None:
        # LAD-cfd-tmp69: a fill-side stage has no time limit - the shared watch stops it only when it is stuck (its
        # log lines and the files it writes are its progress)
        proc = FW.run([sys.executable, "-u", "-m", MODULE, str(ws), stage, str(int(threads)), *extra], kind,
                      log=ws / LOG_FILE, outputs=[str(ws / "*.msh"), str(ws / "constant" / "polyMesh" / "*"),
                                                  str(ws / "bodyfit_*.json")],
                      cwd=str(ws), env=scrubbed_subprocess_env({"OMP_NUM_THREADS": str(threads)}))
        try:
            return int(proc.returncode), json.loads((ws / f"bodyfit_{stage}.json").read_text())
        except (OSError, ValueError):
            return int(proc.returncode), {"ok": False, "why": f"the {stage} step stopped (exit {proc.returncode})"}
    with (ws / LOG_FILE).open("a") as fh:
        proc = run_guarded([sys.executable, "-u", "-m", MODULE, str(ws), stage, str(int(threads)), *extra],
                           cwd=str(ws),
                           env=scrubbed_subprocess_env({"OMP_NUM_THREADS": str(threads)}),
                           stdout=fh, stderr=subprocess.STDOUT, timeout=max(30, int(timeout)), stall_s=STALL_WINDOW_S)
    try:
        rec = json.loads((ws / f"bodyfit_{stage}.json").read_text())
    except (OSError, ValueError):
        rec = {"ok": False, "why": f"the {stage} step stopped (exit {proc.returncode})"}
    return int(proc.returncode), rec


def _write_system(ws: Path) -> None:
    (ws / "system").mkdir(exist_ok=True)
    if not (ws / "system" / "controlDict").exists():
        from meshpipeline.engines.bodyfit.case_scaffold import write_case_skeleton
        write_case_skeleton(ws)


def snappy_layers_dict(spec: dict, band: bool = False) -> str:
    """Route B: snappyHexMesh in layers-only mode on the tetrahedra (no castellation, no snap) - the lab's
    settings, the plan's stack in metres. `band`: the layers grow on the hex core's band alone (LAD-cfd-23), whose
    far side is the join to the cubes, not a wall - snappy's room rule reads it as the other side of a gap and would
    halve the stack, so the band gets HX.BAND_MEDIAL_RATIO; and the join's points are held where the layers grow
    (HX.BAND_SLIP_ANGLE), so the band still meets the cubes point for point."""
    medial = HX.BAND_MEDIAL_RATIO if band else 0.3
    slip = HX.BAND_SLIP_ANGLE if band else 30
    lo, hi = spec["domain_min"], spec["domain_max"]
    inside = [lo[d] + 0.02 * (hi[d] - lo[d]) for d in range(3)]
    n, g, h1 = int(spec["layers"]), float(spec["layer_growth"]), float(spec["first_m"])
    return _HDR.format(obj="snappyHexMeshDict") + f"""castellatedMesh false; snap false; addLayers true;
geometry {{}}
castellatedMeshControls {{ maxLocalCells 10000000; maxGlobalCells 50000000; minRefinementCells 0; nCellsBetweenLevels 2;
 features (); refinementSurfaces {{}} resolveFeatureAngle 30; refinementRegions {{}}
 locationInMesh ({inside[0]:.9g} {inside[1]:.9g} {inside[2]:.9g}); allowFreeStandingZoneFaces true; }}
snapControls {{ nSmoothPatch 3; tolerance 2.0; nSolveIter 30; nRelaxIter 5; }}
addLayersControls {{ relativeSizes false; layers {{ {spec['wall_name']} {{ nSurfaceLayers {n}; }} }}
 expansionRatio {g:.6g}; firstLayerThickness {h1:.6g}; minThickness {0.1 * h1:.6g}; nGrow 0; featureAngle 130;
 slipFeatureAngle {slip:g}; nRelaxIter 5; nSmoothSurfaceNormals 1; nSmoothNormals 3; nSmoothThickness 10;
 maxFaceThicknessRatio 0.5; maxThicknessToMedialRatio {medial:g}; minMedialAxisAngle 90; nBufferCellsNoExtrude 0;
 nLayerIter 20; nRelaxedIter 10; }}
meshQualityControls {{ maxNonOrtho 65; maxBoundarySkewness 20; maxInternalSkewness 4; maxConcave 80; minVol 1e-30;
 minTetQuality 1e-15; minArea -1; minTwist 0.02; minDeterminant 0.001; minFaceWeight 0.05; minVolRatio 0.01;
 minTriangleTwist -1; nSmoothScale 4; errorReduction 0.75; relaxed {{ maxNonOrtho 75; }} }}
mergeTolerance 1e-6;
"""


def _snappy_layers(ws: Path, *, bashrc: str, timeout: float, ranks: int) -> int:
    """snappyHexMesh layers-only on the tetrahedra: on `ranks` cores (foam_exec.snappy_on_ranks: decomposePar, mpirun,
    reconstructParMesh, as the snappy engine runs it), serial on one. Returns the exit code of the step that stopped, 0
    when all ran."""
    note_stage(ws, "layers", "adding wall layers")
    from meshpipeline.engines.bodyfit.foam_exec import snappy_on_ranks
    return snappy_on_ranks(ws, _foam, bashrc=bashrc, deadline=time.monotonic() + float(timeout), ranks=ranks)


def _check(ws: Path, *, bashrc: str) -> dict:
    note_stage(ws, "checking", "checking the cells")
    (ws / QUALITY_FILE).unlink(missing_ok=True)
    return check_mesh(ws, bashrc=bashrc)


def _census(ws: Path, walls: list[str], layers: int, first_m: float | None) -> dict:
    from meshpipeline.engines.layer_census import census, first_layer_quality
    if layers <= 0:
        return {}
    plan = _spec_of(ws)
    visc = float(plan.get("wall_visc_m") or 0.0)
    per, why = census(ws / "constant" / "polyMesh", layers, walls, planned_first_m=first_m, visc_m=visc or None)
    if not per:
        return {"layers_requested": layers, "layer_coverage_source": "unmeasured", "layer_census_note": why}
    faces = sum(v["faces"] for v in per.values()) or 1
    area = sum(v["area_m2"] for v in per.values()) or 1.0
    # CFDREQ-new11: the first layer as built (median and spread), measured here where the mesh is, for the rows
    out = {**first_layer_quality(per), "layers_requested": layers, "layer_coverage_source": "census",
           "layer_coverage_pct": round(sum(v["coverage_pct"] * v["faces"] for v in per.values()) / faces, 2),
           "layers_mean": round(sum(v["mean_layers"] * v["area_m2"] for v in per.values()) / area, 3),
           "layer_area_full_pct": round(100.0 * sum(v["area_with_full_layers"] * v["area_m2"]
                                                    for v in per.values()) / area, 2),
           "layer_area_any_pct": round(100.0 * sum(v["area_with_any_layer"] * v["area_m2"]
                                                   for v in per.values()) / area, 2)}
    # CFDREQ-905: the two layer figures by wall area (beside the counts above, which the gates read), and the first
    # cell built against the plan's first layer (area-weighted over the walls)
    from meshpipeline.engines.layer_census import core_jump, layer_figures
    figs = layer_figures(per)
    if figs:
        out["layer_figures"] = figs
    # CFDREQ-910: the jump from the last layer to the cell over it, measured, with its warning when large
    jump = core_jump(per)
    if jump:
        out["layer_to_core_jump"] = jump
    vs = [(float(v["first_vs_plan"]), float(v["area_m2"])) for v in per.values() if v.get("first_vs_plan") is not None]
    if vs:
        out["layer_first_vs_plan"] = round(sum(a * b for a, b in vs) / max(sum(b for _a, b in vs), 1e-300), 3)
    # LAD-cfd-tmp11: the first cell's y+ by wall area, and for a wall-function stack the sentence when the band holds
    # too little of the wall
    from meshpipeline.engines.layer_census import y_plus_figures, y_plus_words
    yfig = y_plus_figures(per)
    if yfig:
        out["layer_y_plus"] = yfig
        if str(plan.get("layer_treatment") or "") == "functions":
            words = y_plus_words(yfig)
            if words:
                out["layer_y_plus_words"] = words
    return out


def _spec_of(ws: Path) -> dict:
    """The plan the run was given (bodyfit_spec.json), {} when it cannot be read."""
    try:
        got = json.loads((Path(ws) / "bodyfit_spec.json").read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _stopped_words(exc: subprocess.TimeoutExpired) -> str:
    """Why a route's step was stopped, in plain words (the guard's own reason)."""
    if getattr(exc, "out_of_memory", False):
        return (f"stopped by the memory guard ({float(getattr(exc, 'used_gib', 0.0)):.1f} GB of "
                f"{float(getattr(exc, 'limit_gib', 0.0)):.1f} GB in use)")
    if getattr(exc, "stalled", False):
        return f"stopped: no progress for {float(getattr(exc, 'silence_s', 0.0)):.0f} s"
    return f"stopped at its time limit ({float(exc.timeout or 0):.0f} s)"


def _route(ws: Path, route: str, spec: dict, *, bashrc: str, deadline: float, threads: int,
           filler: str = "") -> dict:
    """One route (`_route_once`); a step of it stopped by the memory guard, a stall or its time ends THAT route only,
    recorded with the reason - the run goes on to the next route and keeps every sound mesh already built (abc
    00047627: route P's volume stage hit the 20 GB guard after 20 minutes and the whole attempt was lost, route A's
    sound mesh with it)."""
    t0 = time.monotonic()
    try:
        entry = _route_once(ws, route, spec, bashrc=bashrc, deadline=deadline, threads=threads, filler=filler)
        if (route in ("P", "P1") and "mesh_ok" not in entry and isinstance(entry.get("p_stitch_cells"), dict)
                and (filler or not spec.get(HX.SPEC_KEY))):
            # WALL-tmp10: the joined mesh would not fit the machine - the stack built again with the layers that fit
            entry = _route_fewer_layers(ws, route, spec, entry, bashrc=bashrc, deadline=deadline, threads=threads,
                                        filler=filler)
        return entry
    except subprocess.TimeoutExpired as exc:
        # LAD-cfd-tmp72: out of memory with a bigger machine left ends the run, the plan kept (never the next route)
        HB.raise_if_out_of_memory(ws, exc, f"route {route}")
        entry = {"route": route, "why": _stopped_words(exc), "seconds": round(time.monotonic() - t0, 1),
                 "stopped": "memory" if getattr(exc, "out_of_memory", False) else
                 "stall" if getattr(exc, "stalled", False) else "time"}
        if getattr(exc, "out_of_memory", False):
            entry["used_gib"] = float(getattr(exc, "used_gib", 0.0))
        logger.warning("bodyfit: route %s %s", route, entry["why"])
        return entry


#: WALL-tmp10: route P's joined mesh (the stitch, its memory peak) past what the machine has to spare - known only once
#: the fill is made - is built once more with the most layers whose stitch fits (STITCH_SAFETY of the room), the fill
#: the same; given up only when not even one layer fits. Said with the mesh (bodyfit_mesh.memory_words).
RULE_STITCH = "WALL-tmp10"
STITCH_SAFETY = 0.9


def stitch_layers(cells: dict) -> int:
    """WALL-tmp10: the most layers whose stitch fits the room recorded by the stage (0: not even one)."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import P_STITCH_FLOOR, P_STITCH_PER_CELL
    room = STITCH_SAFETY * float(cells.get("room_bytes") or 0.0)
    per = float(cells.get("per_layer") or 0)
    if per <= 0:
        return 0
    n = int((room - P_STITCH_FLOOR - P_STITCH_PER_CELL * float(cells.get("tets") or 0)) / (P_STITCH_PER_CELL * per))
    return max(0, min(n, int(cells.get("layers") or 0) - 1))


def _route_fewer_layers(ws: Path, route: str, spec: dict, entry: dict, *, bashrc: str, deadline: float, threads: int,
                        filler: str) -> dict:
    """WALL-tmp10: the route once more with the layers whose stitch fits; the plan's file put back after it."""
    cells = dict(entry["p_stitch_cells"])
    n_new = stitch_layers(cells)
    got = entry.get("memory_fit")
    first: dict = got if isinstance(got, dict) else {}
    asked = int(first.get("layers_asked") or spec.get("layers") or 0)
    if n_new < 1 or deadline - time.monotonic() < B_MIN_SECONDS:
        entry["stitch_fit"] = {"rule": RULE_STITCH, "layers_fit": n_new, "tried": False}
        return entry
    from meshpipeline.engines.bodyfit import plan as P
    on_file = P.read_spec(ws) if (ws / P.SPEC_FILE).exists() else dict(spec)
    P.write_spec(ws, {**on_file, "layers": n_new})
    try:
        again = _route_once(ws, route, spec, bashrc=bashrc, deadline=deadline, threads=threads, filler=filler)
    finally:
        P.write_spec(ws, on_file)
    fit = {"rule": RULE_STITCH, "layers_asked": asked, "layers_used": n_new, "tried": True,
           "need_gb": entry.get("p_stitch_estimate_gb"), "room_gb": entry.get("p_stitch_room_gb"),
           "first_why": entry.get("why")}
    if "mesh_ok" in again:
        again["memory_fit"] = fit
        return again
    entry["stitch_fit"] = {**fit, "why": again.get("why")}
    return entry


def _route_once(ws: Path, route: str, spec: dict, *, bashrc: str, deadline: float, threads: int,
                filler: str = "") -> dict:
    """One route, from the wall surface to a checked polyMesh in constant/polyMesh (kept or not by the caller)."""
    if not filler and spec.get(HX.SPEC_KEY):
        # LAD-cfd-24: the cubes fill the air first, plain tetrahedra when they cannot (engines/bodyfit/hexcore_block)
        return HB.filled(_route, ws, route, spec, bashrc=bashrc, deadline=deadline, threads=threads)
    cubes = filler == HX.CUBES
    t0 = time.monotonic()
    entry: dict = {"route": route}
    rc, rec = _stage(ws, route, timeout=deadline - time.monotonic(), threads=threads,
                     extra=("hexcore",) if cubes else ())
    entry.update({k: rec.get(k) for k in ("ok", "why", "cells", "elements3d", "volume_s", "layer_total_mm",
                                          "bl_scale_share_reduced", "bl_scale_min", "bl_untangle_bad_left",
                                          "wall_full_stack_share", "wall_reduced_share", "wall_collapsed_share",
                                          "a2_nodes_collapsed", "a2_factor", "wall_bare_share",
                                          "nodes_without_direction", "stitch_faces_shared_by_3_or_more",
                                          "stitch_boundary_faces_off_every_patch", "prisms", "step_bands",
                                          "nodes_lowered_flat_top", "nodes_lowered_top_shape", "slot_rule",
                                          "wall_slot_thinned_share", "wall_slot_bare_share", "slot_scale_min",
                                          "slot_first_layer_min_mm", "slot_gap_max_mm", "first_cells",
                                          "nodes_bare_asked", "plan_scale_min", "plan_scale_p50",
                                          "filler_hxt_retries", "filler_crossings_not_the_stack", "memory_fit",
                                          "p_stitch_estimate_gb", "p_stitch_room_gb", "p_stitch_cells",
                                          "fill_points_mm", "band_flat_lowered")
                  if rec.get(k) is not None})
    pm = ws / "constant" / "polyMesh"
    if route in ("P", "P1"):
        # route P writes its polyMesh itself (prisms + tetrahedra stitched, engines/bodyfit/prism_layers)
        missing = [f for f in _POLYMESH if not (pm / f).is_file() or (pm / f).stat().st_size == 0]
        if rc != 0 or missing:
            entry["why"] = entry.get("why") or f"the layer stack or its fill stopped (exit {rc})"
            entry["seconds"] = round(time.monotonic() - t0, 1)
            return entry
    else:
        msh = ws / f"bodyfit_{route}.msh"
        if rc != 0 or not msh.exists():
            entry["why"] = entry.get("why") or f"gmsh stopped (exit {rc})"
            entry["seconds"] = round(time.monotonic() - t0, 1)
            return entry
        shutil.rmtree(pm, ignore_errors=True)
        (ws / "constant").mkdir(exist_ok=True)
        crc = _foam(ws, f"gmshToFoam {msh.name}", f"log.gmshToFoam.{route}", bashrc=bashrc,
                    timeout=deadline - time.monotonic())
        msh.unlink(missing_ok=True)
        missing = [f for f in _POLYMESH if not (pm / f).is_file() or (pm / f).stat().st_size == 0]
        if crc != 0 or missing:
            entry.update(why=f"gmshToFoam rc {crc}, missing {missing}", seconds=round(time.monotonic() - t0, 1))
            return entry
        retype_walls(pm, [spec["wall_name"], *([str(spec["ground"]["name"])] if spec.get("ground") else [])])
        _drop_empty_default(pm)
    layered_b = route == "B" and int(spec.get("layers") or 0) > 0
    if cubes and not layered_b:
        # LAD-cfd-23: the band of tetrahedra stitched to the cubes at the join
        why = HB.join_core(ws, foam=_foam, bashrc=bashrc, deadline=deadline)
        if why:
            entry.update(why=f"hex core: {why}", seconds=round(time.monotonic() - t0, 1))
            return entry
    if layered_b:
        left = deadline - time.monotonic()
        (ws / "system" / "snappyHexMeshDict").write_text(snappy_layers_dict(spec, band=cubes))
        t = time.monotonic()
        try:
            ranks = _snappy_ranks(spec)
            src = _snappy_layers(ws, bashrc=bashrc, timeout=left, ranks=ranks)
        except subprocess.TimeoutExpired as exc:
            HB.raise_if_out_of_memory(ws, exc, f"route {route}")     # LAD-cfd-tmp72
            src = -1
            entry["snappy_timed_out"] = True
        entry["snappy_ranks"] = ranks
        entry["snappy_s"] = round(time.monotonic() - t, 1)
        entry["snappy_rc"] = src
        if src != 0:
            entry.update(why=f"snappyHexMesh (layers) rc {src}", seconds=round(time.monotonic() - t0, 1))
            return entry
        if cubes:
            # LAD-cfd-23: route B's layers are grown on the band alone, so snappyHexMesh never moves a cube; then the
            # band's join points the shrink slid are put back on the cubes' and the band is stitched to the cubes
            try:
                entry.update(HB.pin_join(ws, spec))
                why = HB.join_core(ws, foam=_foam, bashrc=bashrc, deadline=deadline)
            except (ValueError, KeyError, OSError, StopIteration) as exc:
                why = f"the join could not be put back ({exc})"
            if why:
                entry.update(why=f"hex core: {why}", seconds=round(time.monotonic() - t0, 1))
                return entry
    shutil.rmtree(pm / "sets", ignore_errors=True)
    q = _check(ws, bashrc=bashrc)
    entry["mesh_ok"] = bool(q.get("mesh_ok"))
    entry["fatal"] = list(q.get("fatal") or [])
    entry["failed_checks"] = int(q.get("failed_checks") or (0 if q.get("mesh_ok") else 1))
    entry["severe_non_ortho_faces"] = int(q.get("severe_non_ortho_faces") or 0)
    entry["cells"] = q.get("cells") or entry.get("cells")
    # LAD-cfd-17 amended: a mesh past the cells built without asking is never delivered (plan.pick)
    entry["over_cell_ceiling"] = int(entry.get("cells") or 0) > P.cell_ceiling(spec)
    # which of checkMesh's checks it missed, in its own words (LAD-cfd-17 weighs the count)
    if q.get("failed_check_names"):
        entry["failed_check_names"] = list(q["failed_check_names"])
    entry["faces"] = q.get("faces")     # LAD-cfd-17's cover lead weighs the faces past 70 as a share of these
    entry["max_non_ortho"] = q.get("max_non_ortho")
    entry["max_skewness"] = q.get("max_skewness")
    entry["cell_types"] = {k: q[k] for k in CELL_TYPES if q.get(k) is not None}
    entry["quality"] = q
    if not entry["fatal"]:
        # every sound route is weighed by its layer cover too (LAD-cfd-17: a clean route kept its stack)
        entry.update({k: v for k, v in _census(ws, [spec["wall_name"]], int(spec.get("layers") or 0),
                                               spec.get("first_m")).items()
                      if k in ("layer_area_any_pct", "layer_area_full_pct")})
    entry["seconds"] = round(time.monotonic() - t0, 1)
    return entry


def _floor_mend(ws: Path, spec: dict, record: dict) -> None:
    """LAD-cfd-tmp61 before the core and the routes: a grounded wall's faces lying in the floor taken out, said with the
    mesh (record["floor_mend"]); a mend that cannot finish leaves the wall as it was."""
    from meshpipeline.engines.bodyfit import wall_spot_mend as WM
    try:
        got = WM.floor_contact(ws, spec)
    except Exception as exc:  # noqa: BLE001 - a mend never ends the run
        got = {"rule": WM.RULE, "changed": False, "why": f"{type(exc).__name__}: {str(exc)[:160]}"}
    if got:
        if got.get("changed"):
            got["words"] = LR.floor_words(int(got.get("triangles_taken_out") or 0))
        record["floor_mend"] = got
    # LAD-cfd-tmp76: the wall's slivers and pairs folded flat mended where they are (the wall stage's second net)
    try:
        folds = WM.fold_mend(ws, spec)
    except Exception as exc:  # noqa: BLE001 - a mend never ends the run
        folds = {"rule": WM.RULE_FOLD, "changed": False, "why": f"{type(exc).__name__}: {str(exc)[:160]}"}
    if folds:
        if folds.get("changed"):
            folds["words"] = WM.fold_words(folds)
            fm = record.setdefault("floor_mend", {})
            fm["words"] = " ".join(w for w in (fm.get("words"), folds["words"]) if w)
        record["fold_mend"] = folds


def _leave_out_rooms(ws: Path, spec: dict, *, bashrc: str, deadline: float, wrap_rec: dict | None = None) -> dict:
    """LAD-cfd-tmp63 on an external mesh (engines/bodyfit/enclosed_air; on a wrapped wall the openings' width is the
    wrap's sealed width); a step that stops never loses the mesh."""
    from meshpipeline.engines.bodyfit import enclosed_air as EA
    if spec.get("flow") == "internal" or not EA.ENABLED:
        return {}
    try:
        return EA.leave_out(ws, spec, foam=_foam, bashrc=bashrc, deadline=deadline,
                            wrap_rec=wrap_rec if isinstance(wrap_rec, dict) else None)
    except Exception as exc:  # noqa: BLE001 - the rooms stay meshed; the mesh is never lost to this step
        logger.warning("bodyfit: enclosed rooms not read", exc_info=True)
        return {"rule": EA.RULE, "changed": False, "why": f"{type(exc).__name__}: {str(exc)[:160]}"}


def _first_why(record: dict) -> str:
    """LAD-cfd-tmp60: why the layer routes gave no sound mesh, in plain words for the last rung's sentence (no tool
    names, no raw error text)."""
    routes = [r for r in record.get("routes") or [] if r.get("route") not in LR.ROUTES]
    if any(r.get("fatal") for r in routes):
        return "the cells they made near the wall did not all pass the cell check"
    if any(r.get("stopped") == "memory" for r in routes) or any("GB" in str(r.get("why") or "") for r in routes):
        return "they would not fit this machine's memory"
    if any(r.get("stopped") in ("time", "stall") for r in routes):
        return "they did not finish in the run's time"
    if (record.get("wrap") or {}).get("refused"):
        return "the wrapped wall's layers and fill could not be finished"
    return "the fill between the layers and the air stopped where the wall meets itself too closely"


#: where a route's mesh waits while the other is built: outside constant/, which the case-dict guard reads whole
KEEP_DIR = "_bodyfit_keep"


def _keep(ws: Path, route: str) -> None:
    (ws / KEEP_DIR).mkdir(exist_ok=True)
    dst = ws / KEEP_DIR / f"polyMesh.{route}"
    shutil.rmtree(dst, ignore_errors=True)
    if (ws / "constant" / "polyMesh").is_dir():
        shutil.move(str(ws / "constant" / "polyMesh"), str(dst))


def _restore(ws: Path, route: str) -> None:
    src = ws / KEEP_DIR / f"polyMesh.{route}"
    if src.is_dir():
        shutil.rmtree(ws / "constant" / "polyMesh", ignore_errors=True)
        shutil.move(str(src), str(ws / "constant" / "polyMesh"))


def fill_probe(ws: Path, *, deadline: float, threads: int) -> dict:
    """LAD-cfd-21, THE FILL PROBE: whether gmsh's HXT filler fills the bare wall at all - route B's volume step (the
    wall and the far field, plain tetrahedra), at most PROBE_SECONDS. {"ok": True | False | None (not known: it ran
    out of its time), "why", "seconds"}. Routes P and B fill with HXT too, so a wall HXT cannot fill costs them their
    minutes for nothing (abc 00015480: A 34 s, P 574 s, B 9 s, all "HXT 3D mesh failed"); route P1 (gmsh's Delaunay
    filler) does not depend on it (the heat sink 00025560: A, P and B stopped in HXT, P1 delivered)."""
    t0 = time.monotonic()
    try:
        rc, rec = _stage(ws, "B", timeout=min(PROBE_SECONDS, max(30.0, deadline - time.monotonic())), threads=threads)
    except subprocess.TimeoutExpired as exc:
        HB.raise_if_out_of_memory(ws, exc, "the fill test")      # LAD-cfd-tmp72
        return {"ok": None, "why": _stopped_words(exc), "seconds": round(time.monotonic() - t0, 1)}
    msh = ws / "bodyfit_B.msh"
    ok = rc == 0 and msh.exists()
    msh.unlink(missing_ok=True)
    return {"ok": ok, "why": None if ok else (rec.get("why") or f"exit {rc}"), "seconds": round(time.monotonic() - t0, 1)}


def _route_p(ws: Path, spec: dict, *, bashrc: str, deadline: float, threads: int, record: dict,
             log_lines: list, routes: tuple[str, ...] = ("P", "P1")) -> dict | None:
    """Route P (LAD-cfd-19), and P1 (the same stack, gmsh's Delaunay filler) when P gave no mesh - `routes` (P left
    out when the fill probe found HXT cannot fill the wall). The mesh is kept as polyMesh.P / polyMesh.P1; the record
    of the one that gave a mesh (or P's) is returned."""
    if int(spec.get("layers") or 0) <= 0 or deadline - time.monotonic() < B_MIN_SECONDS:
        return None
    out = None
    for route in routes:
        if deadline - time.monotonic() < B_MIN_SECONDS:
            break
        r = _route(ws, route, spec, bashrc=bashrc, deadline=deadline, threads=threads)
        record["routes"].append({k: v for k, v in r.items() if k != "quality"})
        said = "clean" if P.clean(r) else (r.get("why") or r.get("fatal") or "checks missed")
        log_lines.append(f"[bodyfit] route {route}: {said}")
        out = r if out is None or "mesh_ok" in r else out
        if "mesh_ok" in r:
            _keep(ws, route)
            break
    return out


def _snappy_ranks(spec: dict | None = None) -> int:
    """REPEATABLE (engines/determinism.py): route B's snappy ranks. LAD-cfd-tmp73: from the vCPUs of the machine the
    product gives this plan (bodyfit_mesh.tier_cpus) - never the box's CPU quota: a 10-CPU lab slot and the plan's
    32-vCPU machine decomposed differently, and the decomposition is part of the result."""
    from meshpipeline.engines import determinism as det
    from meshpipeline.engines.bodyfit.bodyfit_mesh import tier_cpus
    ranks, basis = det.snappy_ranks(tier_cpus(spec or {}), 0)
    det.note_setting("bodyfit_snappy_ranks", ranks, basis)
    return int(ranks)


#: LAD-cfd-18: at most this many A2 passes, the layers thinned to these factors of the stack near the broken places
A2_FACTORS = (0.3, 0.1, 0.02)
#: LAD-cfd-903: A2 is not run when its broken places, each with the reach it thins (stack + 1.5 wall cells), would
#: cover more than this share of the wall
A2_MAX_REACH = 0.5


def _route_a2(ws: Path, spec: dict, a: dict, *, bashrc: str, deadline: float, threads: int, record: dict,
              log_lines: list) -> dict | None:
    """Route A2 (LAD-cfd-18): from route A's checked mesh (in constant/polyMesh, with checkMesh's sets), the places it
    broke; route A again with the stack thinned over the wall within reach of them (the stack plus 1.5 wall cells),
    the full stack elsewhere; again on each new mesh's places, at most len(A2_FACTORS) passes, each thinner. A's mesh
    is kept as polyMesh.A and the best pass as polyMesh.A2, whose record is returned."""
    import numpy as np

    from meshpipeline.engines.bodyfit.bad_cells import bad_places
    n, g, h1 = int(spec.get("layers") or 0), float(spec.get("layer_growth") or 1.2), float(spec.get("first_m") or 0)
    if n <= 0 or h1 <= 0:
        return None
    radius = P.stack_height(h1, g, n) + 1.5 * float(spec["wall_m"])
    try:
        seen, counts = bad_places(ws)
    except (OSError, ValueError) as exc:
        log_lines.append(f"[bodyfit] route A2 not run: the broken places could not be read ({exc})")
        return None
    # LAD-cfd-903 (placeholder id): A2 mends a few broken places; where they reach over most of the wall the thinned
    # stack is the whole wall's and A2 cannot beat what is on hand (the Windsor body: route A's 3,986 faces past 70
    # gave a pass with 101,000 past 70 and five failed checks, 203 s spent; lab, 3 Dec)
    area = float(spec.get("wall_area_m2") or 0.0)
    reach = float(len(seen)) * np.pi * radius * radius
    if area > 0 and reach > A2_MAX_REACH * area:
        record["a2_skipped"] = {"rule": "LAD-cfd-903", "places": int(len(seen)), "reach_share": round(reach / area, 2)}
        log_lines.append(f"[bodyfit] route A2 not run: {len(seen)} broken places reach over "
                         f"{min(100.0, 100.0 * reach / area):.0f}% of the wall")
        return None
    _keep(ws, "A")
    best = None
    for k, factor in enumerate(A2_FACTORS, start=1):
        if not len(seen) or deadline - time.monotonic() < B_MIN_SECONDS:
            break
        (ws / "bodyfit_collapse.json").write_text(json.dumps(
            {"points_m": seen.tolist(), "radius_m": radius, "factor": factor, "pass": k, "sets": counts}))
        r = _route(ws, "A2", spec, bashrc=bashrc, deadline=deadline, threads=threads)
        r.update(a2_pass=k, a2_places=int(len(seen)))
        record["routes"].append({kk: v for kk, v in r.items() if kk != "quality"})
        said = "clean" if P.clean(r) else (r.get("why") or r.get("fatal") or "checks missed")
        log_lines.append(f"[bodyfit] route A2 pass {k}: {said}")
        if "mesh_ok" not in r:
            break
        try:
            new, counts = bad_places(ws)
        except (OSError, ValueError):
            new = np.zeros((0, 3))
        if best is None or P.better(r, best):
            best = r
            _keep(ws, "A2")
        if P.clean(r):
            break
        if not P.better(r, a if best is r else best):
            # a pass no better than route A (or than the pass before) is the last: thinning further made the wing
            # worse with every pass (lab, 30 Nov: 692, 1,138, 2,390, 3,855 faces past 70 degrees)
            break
        seen = np.vstack([seen, new]) if len(new) else seen
    (ws / "bodyfit_collapse.json").unlink(missing_ok=True)
    return best


#: LAD-cfd-17 amended (RUN-18): when the delivered mesh came out past the cells built without asking (plan.cell_ceiling),
#: the wall cell is made coarser by the overshoot's square root (and CEILING_MARGIN) and the run is built again, at
#: most this many times, while CEILING_MIN_SHARE of the job's time is left; the smaller mesh is delivered, or - never a
#: refusal - the first one when the second gave none
CEILING_RETRIES = 1
CEILING_MARGIN = 1.1
CEILING_MIN_SHARE = 0.4
_CEILING_FILES = (REPORT_FILE, QUALITY_FILE, TIMING_FILE)


def _over_ceiling_cells(ws: Path, out: dict) -> int:
    """The delivered mesh's cells when they are past plan.cell_ceiling on an external CAD run, else 0."""
    spec = P.read_spec(ws)
    if spec.get("flow") == "internal" or (out.get("quality") or {}).get("wrap"):
        return 0
    cells = int((out.get("quality") or {}).get("cells") or 0)
    return cells if out.get("rc") == 0 and cells > P.cell_ceiling(spec) else 0


def _say_ceiling(ws: Path, out: dict, said: dict) -> None:
    """The ceiling retry's record and words onto the delivered mesh's report and quality files (and the result)."""
    c, f, after = _cells(said["cells"]), said["coarser"], said.get("cells_after")
    said["words"] = (f"the first mesh came out at {c} cells, more than the {_cells(said['ceiling'])} built without "
                     f"asking; the wall cell was made {f:.2f} times coarser and the mesh built again"
                     + (f" ({_cells(after)} cells)" if after and not said.get("kept_first") else
                        " - it gave no smaller mesh, so the first is delivered"))
    out.setdefault("bodyfit", {})["ceiling_retry"] = said
    if isinstance(out.get("quality"), dict):
        out["quality"].setdefault("bodyfit", {})["ceiling_retry"] = said
    for name in (REPORT_FILE, QUALITY_FILE):
        try:
            d = json.loads((ws / name).read_text())
            (d.setdefault("bodyfit", {}) if name == QUALITY_FILE else d)["ceiling_retry"] = said
            (ws / name).write_text(json.dumps(d, indent=1 if name == REPORT_FILE else None, default=str))
        except (OSError, ValueError):
            pass


def _cells(n) -> str:
    return P._cells(int(n or 0))


def _run_bodyfit_local(workspace, *, timeout: int = 3600, bashrc: str = _DEFAULT_BASHRC, **_ignored) -> dict:
    """One hex core run (_run_bodyfit_once); past the cell ceiling, built again on a coarser wall (CEILING_RETRIES)."""
    ws = Path(workspace)
    t0 = time.monotonic()
    plan_text = (ws / P.SPEC_FILE).read_text() if (ws / P.SPEC_FILE).exists() else None
    try:
        return _run_bodyfit_retries(ws, t0, timeout=timeout, bashrc=bashrc)
    except HB.OutOfMemoryStop as stop:
        return _out_of_memory(ws, stop, plan_text)


def _out_of_memory(ws: Path, stop: HB.OutOfMemoryStop, plan_text: str | None) -> dict:
    """LAD-cfd-tmp72: the run ended out of memory on a box smaller than its plan's machine - nothing delivered, the plan
    put back as it came (a ceiling retry or a fewer-layers pass never carries over), the reason said as memory, and
    `out_of_memory` set so the product runs the same plan one machine up (contracts/native_time RUN-3)."""
    from meshpipeline.sandbox.safe_exec import describe_native_result
    if plan_text is not None:
        (ws / P.SPEC_FILE).write_text(plan_text)
    for d in (ws / "constant" / "polyMesh", ws / KEEP_DIR, ws / HX.CORE_DIR, ws / "_bodyfit_ceiling"):
        shutil.rmtree(d, ignore_errors=True)
    (ws / HX.JOIN_FILE).unlink(missing_ok=True)
    from meshpipeline.engines.bodyfit.deliverable import plain
    words = (f"This machine ran out of memory while building {plain(stop.step)} ({stop.used_gib:.1f} GB in use), so "
             "nothing was made coarser: the same plan runs again on a bigger machine.")
    try:
        record = json.loads((ws / REPORT_FILE).read_text())
    except (OSError, ValueError):
        record = {}
    record.update(out_of_memory={"rule": HB.RULE_OOM, "step": stop.step, "used_gib": round(stop.used_gib, 2),
                                 "limit_gib": round(stop.limit_gib, 2)}, no_mesh_why=words)
    (ws / REPORT_FILE).write_text(json.dumps(record, indent=1, default=str))
    out = describe_native_result(returncode=1, args=[MODULE], stage="bodyfit", output=f"[BODYFIT_NO_MESH] {words}")
    out.update(out_of_memory=True, used_gib=stop.used_gib, bodyfit=record)
    logger.warning("bodyfit: %s", words)
    return out


def _run_bodyfit_retries(ws: Path, t0: float, *, timeout: int, bashrc: str) -> dict:
    out = _run_bodyfit_once(ws, timeout=timeout, bashrc=bashrc)
    for k in range(CEILING_RETRIES):
        cells = _over_ceiling_cells(ws, out)
        left = float(timeout) - (time.monotonic() - t0)
        if not cells or left < CEILING_MIN_SHARE * float(timeout):
            break
        spec = P.read_spec(ws)
        ceiling = P.cell_ceiling(spec)
        f = min(float(P.MAX_COARSEN), max(1.2, CEILING_MARGIN * (cells / ceiling) ** 0.5))
        h0 = float(spec["wall_m"])
        stash = ws / "_bodyfit_ceiling"
        shutil.rmtree(stash, ignore_errors=True)
        stash.mkdir()
        shutil.move(str(ws / "constant" / "polyMesh"), str(stash / "polyMesh"))
        for name in _CEILING_FILES:
            if (ws / name).exists():
                shutil.copy2(ws / name, stash / name)
        spec.update(wall_m=h0 * f, far_m=max(float(spec.get("far_m") or 0.0), h0 * f),
                    estimated_cells=int(float(spec.get("estimated_cells") or 0) / (f * f)),
                    edge_triangles=P.edge_triangles(float(spec.get("edge_m") or 0.0), h0 * f),
                    ceiling_retry={"round": k + 1, "cells": cells, "ceiling": ceiling, "coarser": round(f, 3),
                                   "wall_m_before": h0, "rule": P.RULE_ROUTES})
        P.write_spec(ws, spec)
        again = _run_bodyfit_once(ws, timeout=int(left), bashrc=bashrc)
        new = int((again.get("quality") or {}).get("cells") or 0)
        if again.get("rc") == 0 and new and new < cells:
            out = again
            shutil.rmtree(stash, ignore_errors=True)
            _say_ceiling(ws, out, spec["ceiling_retry"] | {"cells_after": new})
            continue
        # the second build gave no smaller mesh: the first is put back and delivered, said
        shutil.rmtree(ws / "constant" / "polyMesh", ignore_errors=True)
        shutil.move(str(stash / "polyMesh"), str(ws / "constant" / "polyMesh"))
        for name in _CEILING_FILES:
            if (stash / name).exists():
                shutil.copy2(stash / name, ws / name)
        shutil.rmtree(stash, ignore_errors=True)
        spec.update(wall_m=h0)
        P.write_spec(ws, spec)
        _say_ceiling(ws, out, spec["ceiling_retry"] | {"kept_first": True})
        break
    return out


def _run_bodyfit_once(workspace, *, timeout: int = 3600, bashrc: str = _DEFAULT_BASHRC, **_ignored) -> dict:

    from meshpipeline.sandbox.safe_exec import NativeOutcome, describe_native_result
    ws = Path(workspace)
    t0 = time.monotonic()
    deadline = t0 + float(timeout)
    spec = P.read_spec(ws)
    if spec.get("flow") == "internal":
        # INTERNAL (bodyfit-internal): the fluid solid's own run (engines/bodyfit/internal_run.py, LAD-cfd-25)
        if not (ws / "bodyfit_fluid.brep").exists() and not spec.get("inside_wrap"):
            return {"rc": 1, "timed_out": False,
                    "log_tail": "bodyfit: no fluid solid (bodyfit_fluid.brep) - the mesher was not started"}
        from meshpipeline.engines.bodyfit.internal_run import run as run_internal
        return run_internal(ws, spec, timeout=float(timeout), bashrc=bashrc)
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    # LAD-cfd-30: a triangle file in external flow has no CAD to stage - it is wrapped (the plan says so)
    tri_file = (spec.get("wrap") or {}).get("reason") == WRP.REASON_STL and (ws / "input.stl").exists()
    if not spec or not ((ws / "bodyfit_cad.json").exists() or tri_file):
        return {"rc": 1, "timed_out": False,
                "log_tail": "bodyfit: no plan (bodyfit_spec.json) or no staged CAD - the mesher was not started"}
    # LAD-cfd-tmp73: the threads of the machine the product gives this plan (bodyfit_mesh.tier_cpus), never the box's
    # cores - the same count on every box; the fill itself stays on one thread (LAD-cfd-tmp28)
    from meshpipeline.engines.bodyfit.bodyfit_mesh import tier_cpus
    threads = tier_cpus(spec)
    _write_system(ws)
    record: dict = {"plan": {k: spec.get(k) for k in ("wall_m", "far_m", "layers", "first_m", "layer_growth",
                                                      "estimated_cells")}, "routes": []}
    timing: dict = {}
    log_lines: list[str] = []
    # WALL-tmp1: the run plans by the job's time, never past its own cap
    planned_s = run_budget(spec, timeout)
    if tri_file:
        surf: dict = {"why": "a triangle file", "seconds": 0.0}
        rc_s = NOT_CLOSED_RC
    else:
        # WALL-tmp1: the CAD wall keeps to its share; any stop of it ends in the second way, then the wrap
        rc_s, surf = _surface_or_heal(ws, wall_by=min(deadline, t0 + WALL_SHARE * planned_s), threads=threads)
    record["surface"] = surf
    timing["surface_s"] = surf.get("seconds")
    built: dict | None = None
    a: dict | None = None
    b = a2 = p = None
    timed_out = False
    # LAD-cfd-21: the routes' share of the job's time, binding while no sound mesh is built
    budget = float(spec.get("time_budget_s") or 0.0) or float(timeout)
    share_by = t0 + ROUTES_SHARE * budget
    record["clock"] = {"budget_s": round(budget, 1), "share": ROUTES_SHARE, "rule": P.RULE_CLOCK}
    go_wrap, why_not = WRP.wanted(spec, rc_s)
    wrapped = False
    if rc_s in (NOT_CLOSED_RC, FOLDED_RC) and not go_wrap:
        record["wrap_not_run"] = why_not
    if go_wrap:
        # LAD-cfd-30: the file is wrapped into one clean wall; route P's layers and the cube fill are grown on it
        wrapped = True
        spec["wrap"] = {**dict(spec.get("wrap") or {}), "reason": WRP.reason_of(spec, rc_s, surf)}
        t_w = time.monotonic()
        # LAD-cfd-tmp60: the wrapped attempt's safety stop leaves the last rung its planned reserve (counted on the
        # wrapped wall's planned size, never on a measured second)
        # LAD-cfd-tmp69: the reserve is recorded, never held back - no clock ends a step that is still making progress
        wrap_end = deadline if LR.RESERVE_OFF else max(t_w, deadline - LR.reserve_seconds(LR.WRAP_TRIANGLES_PLAN))
        record["clock"]["wrapped_reserve_s"] = round(deadline - wrap_end, 1)

        def _prepare() -> None:
            _floor_mend(ws, spec, record)
            HB.prepare(ws, spec, record, foam=_foam, bashrc=bashrc, deadline=wrap_end, ranks=_snappy_ranks(spec))
        p = WRP.run(ws, spec, record, stage=_stage, route=_route, keep=_keep, restore=_restore, prepare=_prepare,
                    bashrc=bashrc, deadline=wrap_end, share_by=share_by, threads=threads, log_lines=log_lines,
                    budget_s=planned_s)
        timing["wrapped_s"] = round(time.monotonic() - t_w, 1)
        if p is None and (record.get("wrap") or {}).get("refused") and (
                (record.get("wrap") or {}).get("stage_failed") or not (ws / "bodyfit_surface.stl").exists()):
            # no wrapped wall was made: nothing to fill (with a wall made, the last rung below fills it)
            (ws / REPORT_FILE).write_text(json.dumps(record, indent=1, default=str))
            out = describe_native_result(returncode=1, args=[MODULE], stage="bodyfit",
                                         output=f"[BODYFIT_WRAP_REFUSED] {WRP.refused_output(record)}")
            out["bodyfit"] = record
            return out
        built = {"route": "P", "why": "route P on the wrapped wall"} if p is not None else None
        record["pick"] = {"route": built["route"] if built else None, "why": built["why"] if built else None,
                          "rule": WRP.RULE}
    elif rc_s == NOT_CLOSED_RC:
        record["not_closed"] = {"loose_faces": int(surf.get("loose_faces") or 0),
                                "open_edges": int(surf.get("open_edges") or 0), "why": surf.get("why")}
        (ws / REPORT_FILE).write_text(json.dumps(record, indent=1, default=str))
        words = P.not_closed_words(record["not_closed"]["loose_faces"], record["not_closed"]["open_edges"],
                                   user_named=False)
        out = describe_native_result(returncode=NOT_CLOSED_RC, args=[MODULE], stage="bodyfit",
                                     output=f"[BODYFIT_NOT_CLOSED] {words}")
        out["bodyfit"] = record
        return out

    def sound(*rs) -> bool:
        return any(r and "mesh_ok" in r and not r.get("fatal") for r in rs)

    # LAD-cfd-tmp60: while no sound mesh is built the routes keep back the last rung's planned time (from the wall's
    # triangles, fixed rates) - the run never steps aside at a share of the job's time; the last rung is its next step
    reserve = LR.reserve_seconds(int(surf.get("triangles") or 0))
    record["clock"].update(last_rung_reserve_s=round(reserve, 1), last_rung_rule=LR.RULE)

    def route_deadline() -> float:
        # (LAD-cfd-tmp69: the reserve is off - the routes run on, each stopped only when stuck; the last rung follows)
        return deadline if (LR.RESERVE_OFF or sound(a, p, a2, b)) else max(t0, deadline - reserve)
    if wrapped:
        pass
    elif rc_s == 0:
        # LAD-cfd-24: the hex core is chosen by rule and built once; every route then fills with it
        _floor_mend(ws, spec, record)
        HB.prepare(ws, spec, record, foam=_foam, bashrc=bashrc, deadline=deadline, ranks=_snappy_ranks(spec))
        timing["hexcore_s"] = (record.get("hexcore") or {}).get("seconds")
        if spec.get("ground"):
            # a body on the ground: gmsh's own layers cannot end on the floor, so routes A and A2 are not run
            a = {"route": "A", "why": "not run on a body on the ground (gmsh's layers cannot end on the floor)"}
        else:
            a = _route(ws, "A", spec, bashrc=bashrc, deadline=route_deadline(), threads=threads)
        record["routes"].append({k: v for k, v in a.items() if k != "quality"})
        hxt_fills = True
        if "mesh_ok" not in a and int(spec.get("layers") or 0) > 0:
            # LAD-cfd-21: before a layer route spends minutes, the cheap thing it depends on
            probe = fill_probe(ws, deadline=route_deadline(), threads=threads)
            record["fill_probe"] = probe
            hxt_fills = probe.get("ok") is not False
            log_lines.append(f"[bodyfit] fill probe: {'the bare wall fills' if probe.get('ok') else probe.get('why')}"
                             f" ({probe.get('seconds')} s)")
        log_lines.append(f"[bodyfit] route A: {'mesh OK' if a.get('mesh_ok') else a.get('why') or a.get('fatal') or 'checks missed'}")
        choice, why = P.pick(a if "mesh_ok" in a else None, None)
        a2 = None
        if not P.clean(a):
            # LAD-cfd-19: route P - our own prisms, stepped where there is no room (P1: the same with gmsh's
            # Delaunay filler when HXT gave no mesh)
            a_kept = "mesh_ok" in a
            if a_kept:
                _keep(ws, "A")
            if not hxt_fills:
                skipped = {"route": "P", "why": "skipped: gmsh's HXT filler could not fill the bare wall (fill probe)"}
                record["routes"].append(skipped)
                log_lines.append(f"[bodyfit] route P: {skipped['why']}")
            p = _route_p(ws, spec, bashrc=bashrc, deadline=route_deadline(), threads=threads, record=record,
                         log_lines=log_lines, routes=("P", "P1") if hxt_fills else ("P1",))
            if not P.clean(p) and a_kept:
                # LAD-cfd-18: route A2 - the layers given up only where A's mesh broke, the full stack elsewhere
                _restore(ws, "A")
                a2 = _route_a2(ws, spec, a, bashrc=bashrc, deadline=route_deadline(), threads=threads, record=record,
                               log_lines=log_lines)
        if not P.clean(a) and not P.clean(p) and not P.clean(a2):
            # LAD-cfd-17: route B whenever A's mesh missed a check (or has a face past 70 degrees), not only
            # when A gave none
            if (ws / KEEP_DIR / "polyMesh.A").is_dir() or "mesh_ok" not in a:
                # A is kept already (P or A2 ran), and what is in constant/ is not a mesh the pick needs
                shutil.rmtree(ws / "constant" / "polyMesh", ignore_errors=True)
            else:
                _keep(ws, "A")
            too_big = b_oversized((p, a2, a), int(surf.get("triangles") or 0))
            if not hxt_fills:
                b = {"route": "B", "why": "skipped: gmsh's HXT filler could not fill the bare wall (fill probe)"}
                record["routes"].append(b)
                log_lines.append(f"[bodyfit] route B: {b['why']}")
            elif too_big:
                # LAD-cfd-tmp10: never minutes on a mesh several times the sound one already built
                b = {"route": "B", "why": too_big, "rule": RULE_B_SIZE}
                record["routes"].append(b)
                log_lines.append(f"[bodyfit] route B: {too_big}")
            elif route_deadline() - time.monotonic() >= B_MIN_SECONDS:
                b = _route(ws, "B", spec, bashrc=bashrc, deadline=route_deadline(), threads=threads)
                record["routes"].append({k: v for k, v in b.items() if k != "quality"})
                log_lines.append(f"[bodyfit] route B: {'mesh OK' if b.get('mesh_ok') else b.get('why') or b.get('fatal') or 'checks missed'}")
                timed_out = bool(b.get("snappy_timed_out"))
                if "mesh_ok" in b:
                    _keep(ws, "B")
            else:
                log_lines.append(f"[bodyfit] route B not started: {int(route_deadline() - time.monotonic())} s left")
        if not P.clean(a):
            # LAD-cfd-17: every sound mesh that was built is weighed (a clean one may lose to one with far more layer
            # cover and a few faces past 70 degrees); the chosen one comes back from where it waited
            choice, why = P.pick(a if "mesh_ok" in a else None, b if b and "mesh_ok" in b else None,
                                 a2 if a2 and "mesh_ok" in a2 else None, p if p and "mesh_ok" in p else None)
            if choice:
                _restore(ws, choice)
        built = {"route": choice, "why": why} if choice else None
        record["pick"] = {"route": choice, "why": why, "rule": P.RULE_ROUTES}
    else:
        log_lines.append(f"[bodyfit] wall surface: {surf.get('why') or 'failed'}")
    t_rung: dict | None = None
    wall_made = (rc_s == 0 and not wrapped) or (wrapped and (ws / "bodyfit_surface.stl").exists()
                                                and not (record.get("wrap") or {}).get("stage_failed"))
    if wrapped and p is not None and p.get("fatal"):
        # LAD-cfd-tmp60: a wrapped round with broken cells is never delivered; the last rung is tried instead
        record["wrap_broken_round"] = {"route": p.get("route"), "fatal": p.get("fatal")}
        p, built = None, None
    if built is None and wall_made and (wrapped or rc_s == 0):
        # LAD-cfd-tmp60, THE LAST RUNG: no route gave sound cells - the bare wall filled with plain tetrahedra, mended
        # where the fill stops, delivered and told
        first_why = _first_why(record)
        shutil.rmtree(ws / "constant" / "polyMesh", ignore_errors=True)
        t_rung = LR.run(ws, spec, record, route_fn=_route, bashrc=bashrc, deadline=deadline, threads=threads,
                        log_lines=log_lines, why=first_why)
        if t_rung is not None:
            built = {"route": t_rung["route"], "why": "plain tetrahedra from the wall, with no wall layers"}
            record["pick"] = {"route": built["route"], "why": built["why"], "rule": LR.RULE,
                              "rung_words": LR.words(first_why, (record.get("last_rung") or {}).get("mended"))}
            if wrapped:
                record.setdefault("wrap", {}).pop("refused", None)
    if built is not None and spec.get(HX.SPEC_KEY) and not wrapped and t_rung is None:
        # (not on a wrapped wall, LAD-cfd-30: the same route with plain tetrahedra on a fine wrap wall grew to 63 M cells
        # on the lab rocket and was stopped for memory after 13 minutes; the cube join's own guards already fall back to
        # tetrahedra inside the route, hexcore_block.filled)
        # LAD-cfd-24: a delivered cube mesh that missed a check is weighed once against the same route with tetrahedra
        HB.settle(_route, ws, built["route"], {"A": a, "A2": a2, "B": b, "P": p, "P1": p}.get(built["route"]), spec,
                  record=record,
                  bashrc=bashrc, deadline=deadline, threads=threads, min_left=B_MIN_SECONDS)
    if built is not None and (record.get("floor_mend") or {}).get("words") and isinstance(record.get("pick"), dict):
        record["pick"]["floor_mend_words"] = record["floor_mend"]["words"]
    entries = {"A": a, "A2": a2, "B": b, "P": p, "P1": p, "T": t_rung, "T1": t_rung}
    shutil.rmtree(ws / KEEP_DIR, ignore_errors=True)
    shutil.rmtree(ws / HX.CORE_DIR, ignore_errors=True)
    (ws / HX.JOIN_FILE).unlink(missing_ok=True)
    if record.get("hexcore"):
        # LAD-cfd-24: which filler delivered the mesh and why, with its cells by type (the run's row)
        record["filler"] = HB.filler_record(record, entries.get(built["route"]) if built else None)
        if t_rung is not None and built is not None:
            # LAD-cfd-tmp60: the last rung's own sentence (no layers, plain tetrahedra, where the wall was mended)
            record["filler"]["sentence"] = str(record["pick"].get("rung_words") or built["why"])
    q: dict = {}
    rc = 1
    if built is not None:
        rc = 0
        chosen = entries.get(built["route"])
        quality = (chosen or {}).get("quality")
        q = dict(quality) if isinstance(quality, dict) else {}
        # LAD-cfd-tmp63: rooms inside the body behind openings too narrow for the flow are not meshed - their cells
        # taken out, the cut made wall, the cells checked again, said
        rooms = _leave_out_rooms(ws, spec, bashrc=bashrc, deadline=deadline, wrap_rec=record.get("wrap"))
        if rooms:
            record["enclosed_air"] = rooms
            if rooms.get("changed"):
                q = dict(_check(ws, bashrc=bashrc))
                record["pick"]["rooms_words"] = rooms["words"]
                if isinstance(chosen, dict):
                    entry: dict = chosen
                    entry.update(quality=q, cells=q.get("cells"),
                                 cell_types={k: q[k] for k in CELL_TYPES if q.get(k) is not None})
        if spec.get("box_patches"):
            # LAD-cfd-912: the box's inlet, outlet, sides and top in place of the one far-field patch
            from meshpipeline.engines.bodyfit.box_patches import split_far_patch
            record["box"] = split_far_patch(ws / "constant" / "polyMesh", spec)
        t = time.monotonic()
        # WALL-tmp4: route P built fewer layers for the machine's memory - counted against what was built, and said
        got = chosen.get("memory_fit") if isinstance(chosen, dict) else None
        mfit: dict | None = got if isinstance(got, dict) else None
        n_built = int(mfit["layers_used"]) if mfit is not None else int(spec.get("layers") or 0)
        if mfit is not None:
            from meshpipeline.engines.bodyfit.bodyfit_mesh import memory_words
            record["pick"]["memory_words"] = memory_words(mfit)
        q.update(_census(ws, [spec["wall_name"]], n_built, spec.get("first_m")))
        # CFDREQ-908: what the mesh is made of, by cell kind
        from meshpipeline.engines import cell_census as CC
        q["cell_census"] = CC.census(q)
        # LAD-cfd-tmp11: the kinds by volume too (the band's many small cells make a share by count mislead)
        from meshpipeline.engines.cfd_cell_measures import kind_volume_shares
        vshare = kind_volume_shares(ws)
        if vshare:
            q["cell_census_volume_pct"] = vshare
            if isinstance(record.get("filler"), dict):
                # LAD-cfd-tmp23: the filler's line says the cubes' share of the volume first
                record["filler"]["volume_pct"] = dict(vshare)
                if t_rung is None:
                    record["filler"]["sentence"] = HX.filler_words(record["filler"])
        # its prisms are the wall layers and its cubes the fill: the result's line and engine name say so (CC.line)
        q["cell_census_layered"] = True
        timing["layer_census_s"] = round(time.monotonic() - t, 1)
        bare = P.no_layer_words(q.get("layer_area_any_pct"))
        record["pick"]["no_layer_words"] = bare
        if q.get("layer_y_plus_words"):
            # LAD-cfd-tmp11: told with the result, never a refusal
            record["pick"]["y_plus_words"] = q["layer_y_plus_words"]
        q["bodyfit"] = {"route": built["route"], "why": built["why"], "no_layer_words": bare,
                        "routes": record["routes"], "filler": record.get("filler"),
                        # ENG-14: what the wall stage mended (triangles, the largest move in mm and in wall cells)
                        "wall_mend": (record.get("surface") or {}).get("wall_clean")}
        if wrapped:
            # WRAP-6: a mesh built on a wrapped wall says so, with its own numbers, wherever the mesh's record goes
            q["wrap"] = WRP.delivered(record)
        try:
            t = time.monotonic()
            export_volume_vtk(ws, bashrc=bashrc)
            timing["foamToVTK_s"] = round(time.monotonic() - t, 1)
        except Exception:  # noqa: BLE001 - an export never loses a mesh
            logger.warning("bodyfit: foamToVTK failed", exc_info=True)
        (ws / QUALITY_FILE).write_text(json.dumps(q, default=str))
        record["built"] = {"route": built["route"], "cells": q.get("cells")}
        if t_rung is not None:
            # LAD-cfd-tmp66: a last-rung mesh with no wall layers is a SPARE, never an ok hex core delivery - kept with
            # its own outcome class where the engine ladder can pick it up, the run handed on to the next engine
            record["spare"] = LR.keep_spare(ws, record, layers_asked=int(spec.get("layers") or 0),
                                            layers_built=0, words=str(record["pick"].get("rung_words") or ""))
    timing["total_s"] = round(time.monotonic() - t0, 1)
    record["timing"] = timing
    if built is None:
        # LAD-cfd-tmp70: NO RUN ENDS WITHOUT A REASON - with no mesh written, each route's own why goes first in the
        # builder's output (it read only "constant/polyMesh is incomplete" before: 55 sweep runs left no reason)
        record["no_mesh_why"] = no_mesh_why(record)
        log_lines.insert(0, f"[BODYFIT_NO_MESH] {record['no_mesh_why']}")
    (ws / REPORT_FILE).write_text(json.dumps(record, indent=1, default=str))
    (ws / TIMING_FILE).write_text(json.dumps(timing))
    tail = ""
    if (ws / LOG_FILE).exists():
        tail = "\n".join((ws / LOG_FILE).read_text(errors="replace").splitlines()[-40:])
    out = describe_native_result(returncode=rc, args=[MODULE], stage="bodyfit",
                                 output="\n".join([*log_lines, tail]).strip(),
                                 outcome=NativeOutcome.timed_out if timed_out and rc else None)
    if q:
        out["quality"] = q
    mem = [r for r in record["routes"] if r.get("stopped") == "memory"]
    if built is None and mem:
        # nothing built and a route was stopped for memory: the run says so, so the same case may run one machine up
        # (contracts/native_time RUN-3)
        out["out_of_memory"] = True
        out["used_gib"] = max(float(r.get("used_gib") or 0.0) for r in mem)
    out["timing"] = timing
    if isinstance(record.get("spare"), dict) and record["spare"].get("spare"):
        out["spare"] = record["spare"]
    out["bodyfit"] = record
    return out


__all__ = ["REVIEW_STL", "REPORT_FILE", "retype_walls", "review_geometry_stls", "run_cartesian_mesh",
           "snappy_layers_dict", "tessellate_to_stl"]
