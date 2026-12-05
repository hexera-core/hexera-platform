# Responsibility: Run the CAD-fitted plan for an INTERNAL flow where the mesh is built (the mesh image): the surface on the fluid solid's faces, route iA, route iB when iA is not clean, the pick, and an OpenFOAM case measured as every internal polyMesh engine's is (checkMesh, the passage measure, the layer census).
# Owns: the internal native run (LAD-cfd-25's route order), its record and time.
# Boundaries: no plan is chosen here (engines/bodyfit/internal.py, internal_plan.py); the pick is plan.pick's (LAD-cfd-17's order); gmsh runs in engines/bodyfit/internal_mesh.py, one stage per process.
# Collaborates with: engines/bodyfit/runner.py (hands an internal spec here; its OpenFOAM helpers are reused), engines/passage.passage_of_polymesh (the resolution gate's measure), engines/layer_census.
"""LAD-cfd-25  THE INTERNAL ROUTES, IN ONE ATTEMPT. Route iA grows the planned stack on the wall with gmsh's own
            extrusion (heights cut where two layer tops would meet or a facing wall is near), rebuilds each opening's
            cap on the layer top's rim and fills the core with tetrahedra; route iB fills the whole surface with
            tetrahedra and snappyHexMesh adds the layers on the wall in layers-only mode. Each tries HXT, then gmsh's
            Delaunay, then the frontal method. iA clean (plan.clean) is delivered and iB never runs; otherwise
            plan.pick's order delivers the better sound one, or none. With no layers planned, iB alone runs, no
            snappyHexMesh.
LAD-cfd-21  ON THE INTERNAL ROUTES TOO (as runner._run_bodyfit_local): a step stopped by the memory guard, a stall or
            its time ends THAT route only, recorded with the reason, and every sound mesh already built is kept; before
            the layer routes the bare wall is filled once the way iP fills it (route iB's gmsh step, at most
            PROBE_SECONDS) - when HXT cannot fill it iP is skipped and iP1 (gmsh's Delaunay filler) runs; and while no
            sound mesh is built no route runs past ROUTES_SHARE of the job's time (the plan's time_budget_s, else the
            run's cap) - past it the mesher steps aside in plain words; once a sound mesh is built, a later route
            runs only while that mesh is not clean and never past ROUTES_SHARE_ALL of the job's time. 123852 on the 8 M plan: iP, iA and iB ran one
            after another for 100 minutes and the lab's 90-minute cap left no mesh."""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)

RULE_ROUTES = "LAD-cfd-25"
MODULE = "meshpipeline.engines.bodyfit.internal_mesh"
#: route P on an internal wall: HXT, then the same stack with gmsh's Delaunay filler when HXT gave no mesh
P_ROUTES = ("iP", "iP1")
#: the passage measure's budget (a tetrahedral wall carries many faces: Netgen's)
PASSAGE_BUDGET_S = 600.0
#: gmsh's HXT 3D algorithm number (Mesh.Algorithm3D)
HXT_ALGO = 10
#: LAD-cfd-21 on the internal ladder, THE SECOND SHARE: once a sound mesh is built, a later route runs only while that
#: mesh is not clean (plan.clean: a missed check, a face past 70 degrees or the stack short of its cover - what a later
#: route can improve; a clean mesh ends the ladder at once) and never past this share of the job's time, so the rest
#: is left for the finish (the measures, the census, the export). From the lab: one route on the biggest internal
#: plans took 15-25 minutes (123852 iP 17 min at 4 M cells; 131564 iA about 8), all three one after another 87-100
#: minutes - past the 90-minute cap. 0.6 of a 100-minute job lets the first share (35) and one more route finish.
ROUTES_SHARE_ALL = 0.6
#: INT-tmp11, THE LADDER AFTER A SOUND MESH. Route iB runs after the layer route (its fill is the fill probe's, kept by
#: INT-tmp10, so only its layers and checks are left: on 078 they took about the probe's own time, 382 s for iB with
#: a 204 s fill); route iA runs only when the layer route gave no sound mesh and iB no clean one - on the 9 board runs
#: where a sound iP was followed by iA and iB (rr_cubes / ri / rr_int2) iA was picked on none, gave no mesh on two and
#: fatal cells on one, and cost 300-550 s each time. Once a sound mesh is built a later route starts only when LADDER_MARGIN times its expected time fits before
#: the routes' deadline: iB's is B_AFTER_PROBE x the probe's seconds, iA's A_OF_P x iP's (iA took 0.45-0.55 of iP's
#: time on 078, 066 and 001).
RULE_LADDER = "INT-tmp11"
#: INT-tmp30, THE LADDER FITS ITS TIME, NEVER SKIPS ON A FIXED FLOOR. With no sound mesh built, a route whose time this
#: run has measured starts once LADDER_MARGIN times it is left, even under the fixed B_MIN_SECONDS (027 skipped iB at
#: 13 s left with 4 s expected); and route iB whose fill is already built
#: (the probe's, kept: INT-tmp10) may run to the second share while no sound mesh is built (001: iP ran to the first
#: share and iB, 61 s expected, was skipped at -6 s; 034: the wall and the probe took the first share, iB 120 s
#: expected was skipped at 93 s, with 0.6 of the job's time still 480 s away).
RULE_LADDER_FIT = "INT-tmp30"
B_AFTER_PROBE = 1.0
A_OF_P = 0.6
LADDER_MARGIN = 1.2


def later_route_seconds(route: str, *, probe_s: float | None, p_s: float | None) -> float:
    """INT-tmp11: the seconds a later route is expected to take, from the times measured in this run (0 when there is
    nothing to go by: the route then starts as before, on B_MIN_SECONDS)."""
    if route == "iB" and probe_s:
        return B_AFTER_PROBE * float(probe_s)
    if route == "iA" and p_s:
        return A_OF_P * float(p_s)
    return 0.0


#: INT-tmp35: A SHORT CLOCK STILL MESHES. In the lab, the staging took 25 of the job's 27 minutes; the routes' share
#: left 13 s after the wall and the fill probe (which filled the part in 4 s), under B_MIN_SECONDS, so no route
#: started and the run ended with no mesh although route iB - the probe's own fill plus its layers - was expected to
#: take 4 s. With no sound mesh, a route whose expected time this run measured starts when LADDER_MARGIN of it fits
#: (B_MIN_SECONDS stays the floor of a route with nothing to go by); and when no next mesher runs on its own (the user
#: named the hex core: spec "routes_alone") the first share is ROUTES_SHARE_ALL, not the share kept for that mesher.
RULE_SHORT_TIME = "INT-tmp35"


def route_starts(left: float, need: float, have_sound: bool) -> bool:
    """INT-tmp11 / INT-tmp35: whether a route starts with `left` seconds before the routes' deadline. With a sound mesh
    built, only when LADDER_MARGIN x its expected time `need` fits (and B_MIN_SECONDS) - it can only improve the mesh;
    with none, while B_MIN_SECONDS are left, or when its measured expected time (LADDER_MARGIN over it) fits."""
    from meshpipeline.engines.bodyfit import runner as R
    if have_sound:
        return left >= max(R.B_MIN_SECONDS, LADDER_MARGIN * need)
    return left >= R.B_MIN_SECONDS or (need > 0 and left >= LADDER_MARGIN * need)


def _stage(ws: Path, stage: str, *, timeout: float, threads: int, extra: tuple[str, ...] = ()) -> tuple[int, dict]:
    from meshpipeline.contracts.native_time import STALL_WINDOW_S
    from meshpipeline.engines.bodyfit.runner import LOG_FILE
    from meshpipeline.engines.mesher_stage import note as note_stage
    from meshpipeline.sandbox.safe_exec import run_guarded, scrubbed_subprocess_env
    # THE STEP IT STARTS WITH, for the run's live line: the wall, the layers (route iP fills after them), else the fill
    note_stage(ws, "wall" if stage == "isurface" else "layers" if stage in ("iP", "iP1") else "cells", stage)
    with (ws / LOG_FILE).open("a") as fh:
        proc = run_guarded([sys.executable, "-u", "-m", MODULE, str(ws), stage, str(int(threads)), *extra], cwd=str(ws),
                           env=scrubbed_subprocess_env({"OMP_NUM_THREADS": str(threads)}),
                           stdout=fh, stderr=subprocess.STDOUT, timeout=max(30, int(timeout)), stall_s=STALL_WINDOW_S)
    try:
        rec = json.loads((ws / f"bodyfit_{stage}.json").read_text())
    except (OSError, ValueError):
        rec = {"ok": False, "why": f"the {stage} step stopped (exit {proc.returncode})"}
    return int(proc.returncode), rec


def snappy_layers_dict(spec: dict) -> str:
    """Route iB: snappyHexMesh layers-only on the tetrahedra, the plan's stack on the wall patch (metres)."""
    from meshpipeline.engines.bodyfit.runner import _HDR
    p = spec.get("interior_point") or [0.0, 0.0, 0.0]
    n, g, h1 = int(spec["layers"]), float(spec["layer_growth"]), float(spec["first_m"])
    return _HDR.format(obj="snappyHexMeshDict") + f"""castellatedMesh false; snap false; addLayers true;
geometry {{}}
castellatedMeshControls {{ maxLocalCells 10000000; maxGlobalCells 50000000; minRefinementCells 0; nCellsBetweenLevels 2;
 features (); refinementSurfaces {{}} resolveFeatureAngle 30; refinementRegions {{}}
 locationInMesh ({p[0]:.9g} {p[1]:.9g} {p[2]:.9g}); allowFreeStandingZoneFaces true; }}
snapControls {{ nSmoothPatch 3; tolerance 2.0; nSolveIter 30; nRelaxIter 5; }}
addLayersControls {{ relativeSizes false; layers {{ {spec['wall_name']} {{ nSurfaceLayers {n}; }} }}
 expansionRatio {g:.6g}; firstLayerThickness {h1:.6g}; minThickness {0.1 * h1:.6g}; nGrow 0; featureAngle 130;
 slipFeatureAngle 30; nRelaxIter 5; nSmoothSurfaceNormals 1; nSmoothNormals 3; nSmoothThickness 10;
 maxFaceThicknessRatio 0.5; maxThicknessToMedialRatio 0.3; minMedialAxisAngle 90; nBufferCellsNoExtrude 0;
 nLayerIter 20; nRelaxedIter 10; }}
meshQualityControls {{ maxNonOrtho 65; maxBoundarySkewness 20; maxInternalSkewness 4; maxConcave 80; minVol 1e-30;
 minTetQuality 1e-15; minArea -1; minTwist 0.02; minDeterminant 0.001; minFaceWeight 0.05; minVolRatio 0.01;
 minTriangleTwist -1; nSmoothScale 4; errorReduction 0.75; relaxed {{ maxNonOrtho 75; }} }}
mergeTolerance 1e-6;
"""


def _route(ws: Path, route: str, spec: dict, *, bashrc: str, deadline: float, threads: int, filler: str = "") -> dict:
    """One internal route (`_route_once`); a step of it stopped by the memory guard, a stall or its time ends THAT
    route only, recorded with the reason (LAD-cfd-21). INT-tmp22: with a hex core built (spec[HX.SPEC_KEY]), route
    iP / iP1 is built with the cubes first and with plain tetrahedra when a cube step stops (hexcore_block.filled,
    LAD-cfd-24) - `filler` names the one being built."""
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import hexcore_block as HB
    from meshpipeline.engines.bodyfit import runner as R
    if not filler and spec.get(HX.SPEC_KEY) and route in P_ROUTES:
        return HB.filled(_route, ws, route, spec, bashrc=bashrc, deadline=deadline, threads=threads)
    t0 = time.monotonic()
    try:
        return _route_once(ws, route, spec, bashrc=bashrc, deadline=deadline, threads=threads, filler=filler)
    except subprocess.TimeoutExpired as exc:
        entry = {"route": route, "why": R._stopped_words(exc), "seconds": round(time.monotonic() - t0, 1),
                 "stopped": "memory" if getattr(exc, "out_of_memory", False) else
                 "stall" if getattr(exc, "stalled", False) else "time"}
        if getattr(exc, "out_of_memory", False):
            entry["used_gib"] = float(getattr(exc, "used_gib", 0.0))
        logger.warning("bodyfit internal: route %s %s", route, entry["why"])
        return entry


def gate_changed_wall(surf: dict) -> bool:
    """CFDREQ-61: whether the gate pass left the wall finer than planned - sizes scaled, and the pass neither skipped
    (predicted past the limit), undone at the limit nor given back after a failed re-mesh. Only then is the finer
    wall's fill probed (a probe costs the bare fill: 100-250 s on the board's big walls)."""
    return (int(surf.get("gate_points_scaled") or 0) > 0 and not surf.get("gate_skipped_at_limit")
            and not surf.get("gate_undone_at_limit") and not surf.get("gate_undone_after_error"))


def ib_layer_ranks() -> int:
    """REPEATABLE (engines/determinism.py): route iB's snappy layer ranks from the job's configuration, as the external
    route B reads them (runner._snappy_ranks: determinism.snappy_ranks), not the cores this machine has - the
    decomposition is part of the result, so iB gives the same mesh on any machine."""
    from meshpipeline.engines.bodyfit import runner as R
    return int(R._snappy_ranks())


#: INT-tmp10: the fill probe's mesh, kept for route iB, and its record (the wall it was built on)
RULE_PROBE_REUSE = "INT-tmp10"
PROBE_MSH = "bodyfit_iBprobe.msh"
PROBE_KEPT = "bodyfit_iBprobe_kept.json"


def _wall_stamp(ws: Path) -> list:
    """INT-tmp10: the fluid wall's file stamp (size, mtime) - the probe's mesh stands for iB only on this same wall."""
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    f = ws / IM.SURFACE_MSH
    try:
        st = f.stat()
    except OSError:
        return []
    return [int(st.st_size), int(st.st_mtime_ns)]


def probe_mesh_for_b(ws: Path) -> dict | None:
    """INT-tmp10: route iB's gmsh record when the fill probe already built its mesh on the same wall (the mesh moved
    into place as bodyfit_iB.msh); None when it did not, or the wall has changed since."""
    kept, msh = ws / PROBE_KEPT, ws / PROBE_MSH
    try:
        rec = json.loads(kept.read_text())
    except (OSError, ValueError):
        return None
    if not msh.exists() or not rec.get("wall") or rec.get("wall") != _wall_stamp(ws):
        return None
    msh.replace(ws / "bodyfit_iB.msh")
    kept.unlink(missing_ok=True)
    out = dict(rec.get("rec") or {})
    out["reused_probe"] = RULE_PROBE_REUSE
    return out


def fill_probe(ws: Path, *, deadline: float, threads: int) -> dict:
    """LAD-cfd-21, THE FILL PROBE on the internal wall: route iB's gmsh step (the bare wall filled with tetrahedra), at
    most PROBE_SECONDS. {"ok": True | False | None (it ran out of its time), "hxt": whether HXT filled it, "why",
    "seconds"}. Route iP fills its core with HXT; iP1 (gmsh's Delaunay filler) does not depend on it."""
    from meshpipeline.engines.bodyfit import runner as R
    t0 = time.monotonic()
    try:
        rc, rec = _stage(ws, "iBprobe", timeout=min(R.PROBE_SECONDS, max(30.0, deadline - time.monotonic())),
                         threads=threads)
    except subprocess.TimeoutExpired as exc:
        return {"ok": None, "hxt": None, "why": R._stopped_words(exc), "seconds": round(time.monotonic() - t0, 1)}
    msh = ws / "bodyfit_iB.msh"
    ok = rc == 0 and msh.exists()
    if ok:
        # INT-tmp10: the probe IS route iB's gmsh step (same wall, same options): kept, so iB never builds it twice
        msh.replace(ws / PROBE_MSH)
        (ws / PROBE_KEPT).write_text(json.dumps({"wall": _wall_stamp(ws), "rec": rec}, default=str))
    msh.unlink(missing_ok=True)
    return {"ok": ok, "hxt": bool(ok and int(rec.get("algo3d") or 0) == HXT_ALGO),
            "why": None if ok else (rec.get("why") or f"exit {rc}"), "seconds": round(time.monotonic() - t0, 1)}


#: INT-tmp17: every route failing is never the end while one built a sound mesh - route iB's fill is kept when its
#: layers cannot be added, and a space that gives no mesh is told while the others are delivered
RULE_KEEP_SOUND = "INT-tmp17"


def keep_fill(ws: Path, fill: Path, entry: dict) -> bool:
    """INT-tmp17: route iB's fill put back as its mesh when snappyHexMesh could not add the layers (the fill as it was
    before; `entry` says so). False when there is no whole fill to put back."""
    from meshpipeline.engines.bodyfit import runner as R
    pm = ws / "constant" / "polyMesh"
    if not fill.is_dir() or any(not (fill / f).is_file() or (fill / f).stat().st_size == 0 for f in R._POLYMESH):
        return False
    shutil.rmtree(pm, ignore_errors=True)
    shutil.copytree(fill, pm)
    shutil.rmtree(fill, ignore_errors=True)
    entry.update(layers_failed=True, layers_failed_why=entry.get("why"), rule_keep=RULE_KEEP_SOUND,
                 why=f"{entry.get('why')}: the fill was kept without its layers")
    return True


def _route_once(ws: Path, route: str, spec: dict, *, bashrc: str, deadline: float, threads: int,
                filler: str = "") -> dict:
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import runner as R
    t0 = time.monotonic()
    entry: dict = {"route": route}
    cubes = filler == HX.CUBES and route in P_ROUTES
    reused = probe_mesh_for_b(ws) if route == "iB" else None
    if reused is not None:
        rc, rec = 0, reused                                   # INT-tmp10: the probe's mesh, not built twice
    else:
        rc, rec = _stage(ws, route, timeout=deadline - time.monotonic(), threads=threads,
                         extra=("hexcore",) if cubes else ())
    entry.update({k: rec.get(k) for k in ("ok", "why", "cells", "elements3d", "volume_s", "algo3d", "notes", "reused_probe",
                                          "layer_total_mm", "wall_full_stack_share", "bl_scale_min",
                                          "bl_untangle_bad_left", "top_rim_loops", "port_surfaces",
                                          "join_triangles", "join_surfaces", "band_cells", "band_flat_tets")
                  if rec.get(k) is not None})
    msh = ws / f"bodyfit_{route}.msh"
    pm = ws / "constant" / "polyMesh"
    if route in P_ROUTES:
        # route iP writes its polyMesh itself (prisms + tetrahedra stitched, every patch typed)
        missing = [f for f in R._POLYMESH if not (pm / f).is_file() or (pm / f).stat().st_size == 0]
        if rc != 0 or missing:
            entry["why"] = entry.get("why") or f"the layer stack or its fill stopped (exit {rc})"
            entry["seconds"] = round(time.monotonic() - t0, 1)
            return entry
        if cubes:
            # INT-tmp22: the band of tetrahedra stitched to the cubes at the join (as external flow's, LAD-cfd-23)
            from meshpipeline.engines.bodyfit import hexcore_block as HB
            why = HB.join_core(ws, foam=R._foam, bashrc=bashrc, deadline=deadline)
            if why:
                entry.update(why=f"hex core: {why}", seconds=round(time.monotonic() - t0, 1))
                return entry
    else:
        if rc != 0 or not msh.exists():
            entry["why"] = entry.get("why") or f"gmsh stopped (exit {rc})"
            entry["seconds"] = round(time.monotonic() - t0, 1)
            return entry
        shutil.rmtree(pm, ignore_errors=True)
        (ws / "constant").mkdir(exist_ok=True)
        crc = R._foam(ws, f"gmshToFoam {msh.name}", f"log.gmshToFoam.{route}", bashrc=bashrc,
                      timeout=deadline - time.monotonic())
        msh.unlink(missing_ok=True)
        missing = [f for f in R._POLYMESH if not (pm / f).is_file() or (pm / f).stat().st_size == 0]
        if crc != 0 or missing:
            entry.update(why=f"gmshToFoam rc {crc}, missing {missing}", seconds=round(time.monotonic() - t0, 1))
            return entry
        R.retype_walls(pm, [spec["wall_name"]])
        R._drop_empty_default(pm)
    if route == "iB" and int(spec.get("layers") or 0) > 0:
        (ws / "system" / "snappyHexMeshDict").write_text(snappy_layers_dict(spec))
        # INT-tmp17: the fill as built, kept aside - when the layers cannot be added it is the route's mesh (sound,
        # no layers, said by the pick), never thrown away
        fill = ws / R.KEEP_DIR / "polyMesh.iB_fill"
        shutil.rmtree(fill, ignore_errors=True)
        fill.parent.mkdir(exist_ok=True)
        shutil.copytree(pm, fill)
        t = time.monotonic()
        ranks = ib_layer_ranks()
        try:
            src = R._snappy_layers(ws, bashrc=bashrc, timeout=deadline - time.monotonic(), ranks=ranks)
        except subprocess.TimeoutExpired:
            src = -1
            entry["snappy_timed_out"] = True
        entry.update(snappy_ranks=ranks, snappy_s=round(time.monotonic() - t, 1), snappy_rc=src)
        if src != 0:
            entry["why"] = f"snappyHexMesh (layers) rc {src}"
            if not keep_fill(ws, fill, entry):
                entry["seconds"] = round(time.monotonic() - t0, 1)
                return entry
        else:
            shutil.rmtree(fill, ignore_errors=True)
    shutil.rmtree(pm / "sets", ignore_errors=True)
    q = R._check(ws, bashrc=bashrc)
    entry.update(mesh_ok=bool(q.get("mesh_ok")), fatal=list(q.get("fatal") or []),
                 failed_checks=int(q.get("failed_checks") or (0 if q.get("mesh_ok") else 1)),
                 severe_non_ortho_faces=int(q.get("severe_non_ortho_faces") or 0),
                 cells=q.get("cells") or entry.get("cells"), max_non_ortho=q.get("max_non_ortho"),
                 max_skewness=q.get("max_skewness"), quality=q,
                 cell_types={k: q[k] for k in R.CELL_TYPES if q.get(k) is not None})
    from meshpipeline.engines.bodyfit import plan as P
    # LAD-cfd-17 amended: a mesh past the cells built without asking is never delivered (plan.pick)
    entry["over_cell_ceiling"] = int(entry.get("cells") or 0) > P.cell_ceiling(spec)
    if q.get("failed_check_names"):
        entry["failed_check_names"] = list(q["failed_check_names"])
    if not entry["fatal"]:
        entry.update({k: v for k, v in R._census(ws, [spec["wall_name"]], int(spec.get("layers") or 0),
                                                 spec.get("first_m")).items()
                      if k in ("layer_area_any_pct", "layer_area_full_pct")})
    entry["seconds"] = round(time.monotonic() - t0, 1)
    return entry


def _undo_gate_if_unfillable(ws: Path, spec: dict, surf: dict, record: dict, *, deadline: float,
                              threads: int) -> tuple[int, dict]:
    """CFDREQ-61: the bare wall the gate pass refined, filled once (fill_probe); when no filler fills it, the plan's
    own sizes are put back and the wall meshed again without the gate pass. (rc, surface record)."""
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    from meshpipeline.engines.bodyfit import plan as P
    probe = fill_probe(ws, deadline=deadline, threads=threads)
    record["gate_fill_probe"] = probe
    plan_file = ws / IM.SIZE_PLAN_FILE
    if probe.get("ok") is not False or not plan_file.exists():
        return 0, surf
    (ws / spec["size_file"]).write_text(plan_file.read_text())
    P.write_spec(ws, {**spec, "gate_passes": 0})
    record["gate_undone_unfillable"] = True
    try:
        rc, again = _stage(ws, "isurface", timeout=deadline - time.monotonic(), threads=threads)
    except subprocess.TimeoutExpired:
        return 1, {**surf, "why": "the wall meshed again at the plan's sizes ran out of time"}
    again["gate_undone_unfillable"] = True
    record["surface"] = again
    return rc, again


def run(ws: Path, spec: dict, *, timeout: float, bashrc: str) -> dict:
    """The internal native run (LAD-cfd-25); the same result shape as runner._run_bodyfit_local. A fluid of several
    separate spaces, each with its own inlet and outlet (the plan's "spaces", INS-53), is meshed space by space and the
    meshes put side by side in one (run_spaces)."""
    spaces = [sp for sp in spec.get("spaces") or [] if isinstance(sp, dict) and sp.get("openings")]
    if len(spaces) > 1:
        return run_spaces(ws, spec, spaces, timeout=timeout, bashrc=bashrc)
    return _run_one(ws, spec, timeout=timeout, bashrc=bashrc)


#: LAD-cfd-25, SEPARATE SPACES: each space's own case (its solid or wall, its caps, the plan's sizes), under the case
SPACES_DIR = "_spaces"


def space_spec(spec: dict, space: dict, weight: float) -> dict:
    """One space's plan: the case's, with only that space's openings, its own point inside and volume, and its share
    (`weight`, by volume) of the cell estimate."""
    names = set(space.get("openings") or [])
    sub = {k: v for k, v in spec.items() if k != "spaces"}
    sub["ports"] = [p for p in spec.get("ports") or [] if p.get("name") in names]
    if space.get("point"):
        sub["interior_point"] = [float(v) for v in space["point"]]
    if space.get("volume_m3"):
        sub["volume_m3"] = float(space["volume_m3"])
    for k in ("estimated_cells", "volume_cells"):
        if spec.get(k):
            sub[k] = max(1, int(float(spec[k]) * weight))
    return sub


def stage_space(ws: Path, sub: Path, spec: dict, space: dict, weight: float) -> dict:
    """One space's case in `sub`: its solid (bodyfit_fluid.brep) or its wrapped wall (fluid_boundary.stl), the fluid
    record with its caps alone, the plan's size file and its plan (space_spec). Returns the plan."""
    from meshpipeline.engines.bodyfit import plan as P
    shutil.rmtree(sub, ignore_errors=True)
    sub.mkdir(parents=True)
    names = set(space.get("openings") or [])
    try:
        fl = json.loads((ws / "bodyfit_fluid.json").read_text())
    except (OSError, ValueError):
        fl = {}
    fl = {k: v for k, v in fl.items() if k != "spaces"}
    fl["caps"] = [c for c in fl.get("caps") or [] if c.get("name") in names]
    if space.get("volume_m3"):
        fl["volume_m3"] = float(space["volume_m3"])
    (sub / "bodyfit_fluid.json").write_text(json.dumps(fl, default=str))
    if space.get("brep"):
        shutil.copyfile(ws / str(space["brep"]), sub / "bodyfit_fluid.brep")
    if space.get("stl"):
        shutil.copyfile(ws / str(space["stl"]), sub / "fluid_boundary.stl")
    if spec.get("size_file") and (ws / spec["size_file"]).exists():
        shutil.copyfile(ws / spec["size_file"], sub / spec["size_file"])
    return P.write_spec(sub, space_spec(spec, space, weight))


def space_not_meshed_words(openings: list[str], why: str) -> str:
    """INT-tmp17: the sentence for a separate space that gave no mesh while the others were meshed."""
    names = ", ".join(openings) if openings else "no opening"
    return (f"the separate space with {names} could not be meshed ({str(why).rstrip('.')[:160]}), so it is not in "
            "the mesh; the other spaces were meshed in full. Run that space as its own job to mesh it")


def run_spaces(ws: Path, spec: dict, spaces: list[dict], *, timeout: float, bashrc: str) -> dict:
    """LAD-cfd-25 ON SEPARATE SPACES (INS-53): each space is its own case under SPACES_DIR, run by the internal routes
    in turn (its share of the time by its share of the volume), and the meshes are put side by side in the case's own
    mesh (mergeMeshes: a patch of one name on several spaces is one patch - the wall). A space that gives no mesh ends
    the run: its openings would come back with no faces. The merged mesh is measured as one (checkMesh, the passage
    measure, the layer census) and the spaces are recorded (fluid_passages.PASSAGES_FILE, its "spaces") so its checks
    hold each space on its own (one reference pressure per space)."""
    from meshpipeline.cad.fluid_passages import PASSAGES_FILE
    from meshpipeline.engines.bodyfit import plan as P
    from meshpipeline.engines.bodyfit import runner as R
    from meshpipeline.sandbox.safe_exec import describe_native_result
    t0 = time.monotonic()
    deadline = t0 + float(timeout)
    budget = float(spec.get("time_budget_s") or 0.0) or float(timeout)
    vol = [max(float(sp.get("volume_m3") or 0.0), 0.0) for sp in spaces]
    weights = [v / sum(vol) for v in vol] if sum(vol) > 0 else [1.0 / len(spaces)] * len(spaces)
    record: dict = {"flow": "internal", "spaces": [], "routes": [],
                    "plan": {k: spec.get(k) for k in ("cells_across", "wall_m", "h_narrow_m", "h_max_m", "layers",
                                                      "first_m", "layer_growth", "estimated_cells")}}
    timing: dict = {}
    log_lines: list[str] = [f"[bodyfit] {len(spaces)} separate spaces, each meshed on its own and put side by side"]
    subs: list[Path] = []
    failed = ""
    left = 1.0
    for k, (sp, w) in enumerate(zip(spaces, weights, strict=True), start=1):
        sub = ws / SPACES_DIR / f"s{k}"
        sub_spec = stage_space(ws, sub, spec, sp, w)
        share = max(60.0, (deadline - time.monotonic()) * (w / left if left > 0 else 1.0))
        left = max(left - w, 0.0)
        # LAD-cfd-21's clock per space: its share of the job's time budget
        sub_spec["time_budget_s"] = budget * w
        P.write_spec(sub, sub_spec)
        out = _run_one(sub, sub_spec, timeout=share, bashrc=bashrc, finish=False)
        rec = out.get("bodyfit") or {}
        pick = rec.get("pick") or {}
        names = [str(n) for n in sp.get("openings") or []]
        entry = {"space": k, "openings": names, "route": pick.get("route"),
                 "why": pick.get("why"), "cells": (rec.get("built") or {}).get("cells"),
                 "seconds": (rec.get("timing") or {}).get("total_s"),
                 **({"surface": {"pieces_dropped": (rec.get("surface") or {})["pieces_dropped"]}}
                    if (rec.get("surface") or {}).get("pieces_dropped") else {})}
        record["spaces"].append(entry)
        record["routes"] += [{**r, "space": k} for r in rec.get("routes") or [] if isinstance(r, dict)]
        if out.get("returncode") not in (0, None) or not (sub / "constant" / "polyMesh" / "owner").exists():
            # INT-tmp17: a space that gives no mesh is told and left out; the spaces meshed are delivered (each holds
            # its own inlet and outlet); only when none meshes does the run end on it
            why = (rec.get("surface") or {}).get("why") or "no route built a sound mesh"
            record.setdefault("spaces_not_meshed", []).append(
                {"space": k, "openings": names, "why": why, "rule": RULE_KEEP_SOUND,
                 "words": space_not_meshed_words(names, why)})
            continue
        log_lines.append(f"[bodyfit] space {k} ({', '.join(names)}): route {entry['route']}, "
                         f"{entry['cells']} cells")
        subs.append(sub)
    if not subs:
        failed = "; ".join(f"space {e['space']} ({', '.join(e['openings'])}) gave no mesh: {e['why']}"
                           for e in record.get("spaces_not_meshed") or []) or "no space gave a mesh"
    rc = 1
    q: dict = {}
    pm = ws / "constant" / "polyMesh"
    if not failed:
        R._write_system(ws)
        shutil.rmtree(pm, ignore_errors=True)
        (ws / "constant").mkdir(exist_ok=True)
        shutil.copytree(subs[0] / "constant" / "polyMesh", pm)
        t = time.monotonic()
        for k, sub in enumerate(subs[1:], start=2):
            R._write_system(sub)
            rel = sub.relative_to(ws).as_posix()
            mrc = R._foam(ws, f"mergeMeshes -overwrite . {rel}", f"log.mergeMeshes.s{k}", bashrc=bashrc,
                          timeout=max(60.0, deadline - time.monotonic()))
            if mrc != 0:
                failed = f"space {k} could not be put beside the others (mergeMeshes rc {mrc})"
                break
        timing["merge_s"] = round(time.monotonic() - t, 1)
    if not failed:
        rc = 0
        q = R._check(ws, bashrc=bashrc)
        t = time.monotonic()
        try:
            from meshpipeline.engines.passage import passage_of_polymesh
            q.update(passage_of_polymesh(ws, budget_s=PASSAGE_BUDGET_S))
        except Exception:  # noqa: BLE001 - evidence, not a verdict
            logger.warning("bodyfit internal: passage measure failed; omitted", exc_info=True)
        timing["passage_measure_s"] = round(time.monotonic() - t, 1)
        q.update(R._census(ws, [spec["wall_name"]], int(spec.get("layers") or 0), spec.get("first_m")))
        not_meshed = {e["space"] for e in record.get("spaces_not_meshed") or []}
        meshed = [e for e in record["spaces"] if e["space"] not in not_meshed]
        routes = [str(e["route"]) for e in meshed]
        route = max(dict.fromkeys(routes), key=routes.count)
        why = f"{len(meshed)} separate spaces meshed one by one (routes {', '.join(routes)}) and put side by side"
        if not_meshed:
            why += f"; {len(not_meshed)} more gave no mesh and {'is' if len(not_meshed) == 1 else 'are'} not in it"
        record["pick"] = {"route": route, "why": why, "rule": RULE_ROUTES, "space_routes": routes}
        q["bodyfit"] = {"route": route, "why": why, "flow": "internal", "spaces": record["spaces"],
                        **({"spaces_not_meshed": record["spaces_not_meshed"]} if not_meshed else {})}
        try:
            t = time.monotonic()
            R.export_volume_vtk(ws, bashrc=bashrc)
            timing["foamToVTK_s"] = round(time.monotonic() - t, 1)
        except Exception:  # noqa: BLE001 - an export never loses a mesh
            logger.warning("bodyfit internal: foamToVTK failed", exc_info=True)
        (ws / R.QUALITY_FILE).write_text(json.dumps(q, default=str))
        # the case's passages record (cad/fluid_passages): no further surfaces ("runs"), its spaces side by side
        (ws / PASSAGES_FILE).write_text(json.dumps({"runs": [], "spaces": len(meshed), "by": "bodyfit",
                                                    "openings": [e["openings"] for e in meshed]}))
        record["built"] = {"route": route, "cells": q.get("cells")}
        for sub in subs:
            shutil.rmtree(sub / "constant", ignore_errors=True)
    else:
        log_lines.append(f"[bodyfit] {failed}")
        record["surface"] = {"ok": False, "why": failed}
    timing["total_s"] = round(time.monotonic() - t0, 1)
    record["timing"] = timing
    (ws / R.REPORT_FILE).write_text(json.dumps(record, indent=1, default=str))
    (ws / R.TIMING_FILE).write_text(json.dumps(timing))
    out = describe_native_result(returncode=rc, args=[MODULE], stage="bodyfit", output="\n".join(log_lines))
    if q:
        out["quality"] = q
    out["timing"] = timing
    out["bodyfit"] = record
    return out


def cubes_inside(ws: Path, spec: dict, record: dict, *, bashrc: str, deadline: float, threads: int) -> None:
    """INT-tmp22, ONCE PER RUN, behind its switch (hexcore.internal_cubes_on): the fluid's closed wall written for the
    core (internal_mesh.core_surface), then the hex core built inside it (hexcore_block.prepare, internal) - sets
    spec[HX.SPEC_KEY] when it is built, so route iP / iP1 fill with it (_route). record["hexcore"] says what happened."""
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import hexcore_block as HB
    from meshpipeline.engines.bodyfit import runner as R
    if not HX.internal_cubes_on(spec):
        return
    use, words = HX.choose_inside(spec, None)
    if not use:
        record["hexcore"] = {"ok": False, "why": HX.WHY_RULE, "words": words, "inside": True}
        return
    stop = {"ok": False, "inside": True, "words": "the cube fill could not be built for this part"}
    try:
        rc, rec = _stage(ws, "icore", timeout=deadline - time.monotonic(), threads=threads)
    except subprocess.TimeoutExpired as exc:
        record["hexcore"] = {**stop, "why": "the closed wall for the cubes " + R._stopped_words(exc)}
        return
    if rc != 0:
        record["hexcore"] = {**stop, "why": rec.get("why") or f"the closed wall for the cubes stopped (exit {rc})"}
        return
    HB.prepare(ws, spec, record, foam=R._foam, bashrc=bashrc, deadline=deadline, ranks=R._snappy_ranks(),
               internal=True)


def cubes_settle(ws: Path, spec: dict, record: dict, route: str | None, entry: dict | None, *, bashrc: str,
                 deadline: float, threads: int) -> None:
    """INT-tmp22 after the pick (LAD-cfd-24, hexcore_block.settle): a delivered iP / iP1 cube mesh that missed a check
    is weighed once against the same route with tetrahedra; then the core's files are cleared."""
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import hexcore_block as HB
    from meshpipeline.engines.bodyfit import runner as R
    if not record.get("hexcore"):
        return
    if spec.get(HX.SPEC_KEY) and route in P_ROUTES:
        HB.settle(_route, ws, str(route), entry, spec, record=record, bashrc=bashrc, deadline=deadline,
                  threads=threads, min_left=R.B_MIN_SECONDS)
    shutil.rmtree(ws / HX.CORE_DIR, ignore_errors=True)
    (ws / HX.JOIN_FILE).unlink(missing_ok=True)


def cube_share(ws: Path, q: dict, record: dict, entry: dict | None) -> dict:
    """INT-tmp22 + 23, THE RESULT SAYS HOW MUCH IS CUBES: with the cubes planned (record["hexcore"]), the delivered
    mesh's census by kind - by count (checkMesh) and by volume - the cube share both ways (the join's cubes keep their
    shape as seven-face cells, counted as polyhedra: their number is said beside), and the fill's sentence
    (record["filler"], said with the result; q["bodyfit"]["filler"]). {} when no cubes were planned."""
    from meshpipeline.engines import cell_census as CC
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import hexcore_block as HB
    core = record.get("hexcore")
    if not core:
        return {}
    out: dict = {"cell_census": CC.census(q), "cell_census_layered": True}
    try:
        from meshpipeline.engines.cfd_cell_measures import kind_volume_shares
        vol = kind_volume_shares(ws)
    except Exception:  # noqa: BLE001 - a share not measured is left out, never a lost mesh
        logger.warning("bodyfit internal: cell kinds by volume not measured", exc_info=True)
        vol = {}
    if vol:
        out["cell_census_volume_pct"] = vol
    filler = (entry or {}).get("filler")
    c = out["cell_census"]
    jc = int(core.get("join_cubes") or 0) if filler == HX.CUBES else 0
    cells = sum(int((c.get(k) or {}).get("count") or 0) for k in CC.KINDS)
    poly = int((c.get("polyhedra") or {}).get("count") or 0)
    # the join's cubes are polyhedra to checkMesh: their share of the polyhedra's volume is taken as their share of
    # the polyhedra's count (the stitch's other polyhedra are few)
    vol_join = float(vol.get("polyhedra") or 0.0) * min(1.0, jc / poly) if vol and poly else 0.0
    hexa = int((c.get("hexahedra") or {}).get("count") or 0)
    out["cube_share"] = {"count_pct": round(100.0 * (hexa + jc) / cells, 1) if cells else 0.0,
                         "volume_pct": round(float(vol.get("hexahedra") or 0.0) + vol_join, 1) if vol else None,
                         "hexahedra_pct": CC.pct(c, "hexahedra"), "join_cubes": jc,
                         "filler": filler or HX.TETS, "rule": HX.RULE_ROOM}
    if core.get("ok") and entry is not None and not filler:
        # the delivered mesh came from a route that builds no cubes (iA, iB): said so, never shown as the cube fill
        entry = {**entry, "filler": HX.TETS, "filler_why": HX.WHY_STOP,
                 "filler_words": "the mesh delivered came from a route that builds no cubes"}
    if filler == HX.CUBES:
        entry = {**(entry or {}), "cube_count_pct": out["cube_share"]["count_pct"],
                 "cube_volume_pct": out["cube_share"]["volume_pct"]}
    record["filler"] = HB.filler_record(record, entry)
    if isinstance(q.get("bodyfit"), dict):
        q["bodyfit"]["filler"] = record["filler"]
    return out


def _run_one(ws: Path, spec: dict, *, timeout: float, bashrc: str, finish: bool = True) -> dict:
    """One fluid's internal routes (LAD-cfd-25). `finish` False (a space of several): the chosen route's mesh and its
    checks only - the passage measure, the census and the export are made once, on the merged mesh."""

    from meshpipeline.engines.bodyfit import plan as P
    from meshpipeline.engines.bodyfit import runner as R
    from meshpipeline.sandbox.safe_exec import NativeOutcome, describe_native_result
    t0 = time.monotonic()
    deadline = t0 + float(timeout)
    from meshpipeline.engines import determinism as det
    threads = det.job_cpus()
    R._write_system(ws)
    record: dict = {"flow": "internal", "plan": {k: spec.get(k) for k in (
        "cells_across", "wall_m", "h_narrow_m", "h_max_m", "layers", "first_m", "layer_growth", "estimated_cells")},
        "routes": []}
    timing: dict = {}
    log_lines: list[str] = []
    # LAD-cfd-21: the routes' share of the job's time, binding while no sound mesh is built
    budget = float(spec.get("time_budget_s") or 0.0) or float(timeout)
    # INT-tmp35: no next mesher runs on its own (the user named the hex core): the first share is not kept for one
    first_share = ROUTES_SHARE_ALL if spec.get("routes_alone") else R.ROUTES_SHARE
    share_by = t0 + first_share * budget
    share_all_by = t0 + ROUTES_SHARE_ALL * budget
    record["clock"] = {"budget_s": round(budget, 1), "share": first_share, "share_all": ROUTES_SHARE_ALL,
                       "rule": P.RULE_CLOCK, **({"alone": RULE_SHORT_TIME} if spec.get("routes_alone") else {})}
    try:
        rc_s, surf = _stage(ws, "isurface", timeout=min(deadline, share_by) - time.monotonic(), threads=threads)
    except subprocess.TimeoutExpired as exc:
        rc_s, surf = 1, {"ok": False, "why": "the fluid surface " + R._stopped_words(exc),
                         "stopped": "memory" if getattr(exc, "out_of_memory", False) else "time",
                         "used_gib": float(getattr(exc, "used_gib", 0.0) or 0.0)}
    record["surface"] = surf
    timing["surface_s"] = surf.get("seconds")
    if rc_s == 0 and gate_changed_wall(surf):
        # CFDREQ-61: a wall the gate pass made finer that no 3D filler can fill goes back to the plan's sizes (147264:
        # HXT, Delaunay and the frontal filler all stopped on the finer wall, the planned one filled)
        rc_s, surf = _undo_gate_if_unfillable(ws, spec, surf, record, deadline=min(deadline, share_by),
                                              threads=threads)
    a = b = pr = None
    built = None
    timed_out = False
    layers = int(spec.get("layers") or 0)

    def kept(r: dict | None) -> dict | None:
        return r if r is not None and "mesh_ok" in r else None

    def sound(*rs) -> bool:
        return any(r is not None and "mesh_ok" in r and not r.get("fatal") for r in rs)

    def route_deadline() -> float:
        return min(deadline, share_all_by) if sound(a, b, pr) else min(deadline, share_by)

    def run_route(route: str, until: float | None = None) -> dict:
        r = _route(ws, route, spec, bashrc=bashrc, deadline=until or route_deadline(), threads=threads)
        record["routes"].append({k: v for k, v in r.items() if k != "quality"})
        log_lines.append(f"[bodyfit] route {route}: {'clean' if P.clean(r) else r.get('why') or r.get('fatal') or 'checks missed'}")
        if "mesh_ok" in r:
            R._keep(ws, route)
        else:
            shutil.rmtree(ws / "constant" / "polyMesh", ignore_errors=True)
        return r

    def until_for(route: str, have_sound: bool) -> float:
        # INT-tmp30: route iB whose fill is already built (the probe's, kept) may run to the second share while no
        # sound mesh is built - only its layers are left, and stepping aside would throw the paid fill away
        if route == "iB" and not have_sound and (ws / PROBE_KEPT).exists():
            return min(deadline, share_all_by)
        return route_deadline()

    def starts(route: str, need: float, have_sound: bool) -> bool:
        # INT-tmp11 / INT-tmp30 / INT-tmp35 (route_starts): with a sound mesh, only when the expected time fits; with
        # none, while B_MIN_SECONDS are left or less when this run measured the route to take less
        return route_starts(until_for(route, have_sound) - time.monotonic(), need, have_sound)

    def skip_said(route: str, need: float, have_sound: bool = True) -> None:
        left = int(until_for(route, have_sound) - time.monotonic())
        why = (f"not started: about {int(need)} s expected, {left} s left" if need else f"not started: {left} s left")
        record["routes"].append({"route": route, "why": why, "rule": RULE_LADDER})
        log_lines.append(f"[bodyfit] route {route} {why}")
    probe: dict = {}
    if rc_s == 0:
        # INT-tmp22: the cubes inside the wide passages, behind their switch (one core per run, every iP fill uses it)
        cubes_inside(ws, spec, record, bashrc=bashrc, deadline=min(deadline, share_by), threads=threads)
        if layers > 0:
            # LAD-cfd-21: before a layer route spends minutes, the cheap fill it depends on
            probe = fill_probe(ws, deadline=route_deadline(), threads=threads)
            record["fill_probe"] = probe
            routes_p = P_ROUTES if probe.get("hxt") is not False else P_ROUTES[1:]
            said = "HXT fills the bare wall" if probe.get("hxt") else (probe.get("why") or "not filled by HXT")
            log_lines.append(f"[bodyfit] fill probe: {said} ({probe.get('seconds')} s)")
            if routes_p != P_ROUTES:
                skipped = {"route": "iP", "why": "skipped: gmsh's HXT filler could not fill the bare wall (fill probe)"}
                record["routes"].append(skipped)
                log_lines.append(f"[bodyfit] route iP: {skipped['why']}")
            # LAD-cfd-25: route P first (our own layers, none on an opening's rim), iP1 when HXT gave no mesh
            for route in routes_p:
                if route_deadline() - time.monotonic() < R.B_MIN_SECONDS:
                    break
                pr = run_route(route)
                if "mesh_ok" in pr:
                    break
        # INT-tmp11: after the layer route, iB (its fill is the probe's, kept: only its layers are left to build), and
        # iA only while no sound mesh is built; once one is, a later route starts only when its expected time fits
        if not P.clean(kept(pr)):
            need = later_route_seconds("iB", probe_s=probe.get("seconds"), p_s=(pr or {}).get("seconds"))
            if starts("iB", need, sound(pr)):
                b = run_route("iB", until_for("iB", sound(pr)))
                timed_out = bool(b.get("snappy_timed_out"))
            else:
                skip_said("iB", need, sound(pr))
        if layers > 0 and not sound(pr) and not P.clean(kept(b)):
            need = later_route_seconds("iA", probe_s=probe.get("seconds"), p_s=(pr or {}).get("seconds"))
            if starts("iA", need, sound(b)):
                a = run_route("iA")
            else:
                skip_said("iA", need, sound(b))
        choice, why = P.pick(kept(a), kept(b), None, kept(pr))
        picked = {"A": "iA", "B": "iB"}.get(choice or "", choice)
        if picked:
            R._restore(ws, picked)
            built = {"route": picked, "why": why}
        record["pick"] = {"route": picked, "why": why, "rule": RULE_ROUTES}
        # INT-tmp22: a delivered cube mesh that missed a check is weighed once against the same route's tetrahedra
        cubes_settle(ws, spec, record, picked, pr, bashrc=bashrc, deadline=deadline, threads=threads)
    else:
        log_lines.append(f"[bodyfit] fluid surface: {surf.get('why') or 'failed'}")
    if built is None and time.monotonic() >= share_by:
        record["clock"]["stepped_aside"] = True
        log_lines.append(f"[bodyfit] no sound mesh within {first_share:.0%} of the job's {budget / 60:.0f} minutes: "
                         "hex core steps aside so the next mesher has the rest")
    shutil.rmtree(ws / R.KEEP_DIR, ignore_errors=True)
    for f in (PROBE_MSH, PROBE_KEPT):
        (ws / f).unlink(missing_ok=True)
    q: dict = {}
    rc = 1
    if built is not None and not finish:
        rc = 0
        chosen = {"iA": a, "iB": b, "iP": pr, "iP1": pr}.get(built["route"])
        record["built"] = {"route": built["route"], "cells": ((chosen or {}).get("quality") or {}).get("cells")}
    elif built is not None:
        rc = 0
        chosen = {"iA": a, "iB": b, "iP": pr, "iP1": pr}.get(built["route"])
        q = dict((chosen or {}).get("quality") or {})
        t = time.monotonic()
        try:
            from meshpipeline.engines.passage import passage_of_polymesh
            q.update(passage_of_polymesh(ws, budget_s=PASSAGE_BUDGET_S))
        except Exception:  # noqa: BLE001 - evidence, not a verdict
            logger.warning("bodyfit internal: passage measure failed; omitted", exc_info=True)
        timing["passage_measure_s"] = round(time.monotonic() - t, 1)
        t = time.monotonic()
        q.update(R._census(ws, [spec["wall_name"]], layers, spec.get("first_m")))
        timing["layer_census_s"] = round(time.monotonic() - t, 1)
        q["bodyfit"] = {"route": built["route"], "why": built["why"], "routes": record["routes"], "flow": "internal"}
        # INT-tmp22 + 23: with the cubes planned, the census by count and by volume, the cube share and the fill's words
        q.update(cube_share(ws, q, record, chosen))
        try:
            t = time.monotonic()
            R.export_volume_vtk(ws, bashrc=bashrc)
            timing["foamToVTK_s"] = round(time.monotonic() - t, 1)
        except Exception:  # noqa: BLE001 - an export never loses a mesh
            logger.warning("bodyfit internal: foamToVTK failed", exc_info=True)
        (ws / R.QUALITY_FILE).write_text(json.dumps(q, default=str))
        record["built"] = {"route": built["route"], "cells": q.get("cells")}
    timing["total_s"] = round(time.monotonic() - t0, 1)
    record["timing"] = timing
    (ws / R.REPORT_FILE).write_text(json.dumps(record, indent=1, default=str))
    (ws / R.TIMING_FILE).write_text(json.dumps(timing))
    tail = ""
    if (ws / R.LOG_FILE).exists():
        tail = "\n".join((ws / R.LOG_FILE).read_text(errors="replace").splitlines()[-40:])
    out = describe_native_result(returncode=rc, args=[MODULE], stage="bodyfit",
                                 output="\n".join([*log_lines, tail]).strip(),
                                 outcome=NativeOutcome.timed_out if timed_out and rc else None)
    if q:
        out["quality"] = q
    mem = [r for r in [surf, *record["routes"]] if r.get("stopped") == "memory"]
    if built is None and mem:
        # nothing built and a step was stopped for memory: said, so the same case may run one machine up (RUN-3)
        out["out_of_memory"] = True
        out["used_gib"] = max(float(r.get("used_gib") or 0.0) for r in mem)
    out["timing"] = timing
    out["bodyfit"] = record
    return out


__all__ = ["HXT_ALGO", "RULE_ROUTES", "SPACES_DIR", "fill_probe", "run", "run_spaces", "snappy_layers_dict",
           "space_spec", "stage_space"]
