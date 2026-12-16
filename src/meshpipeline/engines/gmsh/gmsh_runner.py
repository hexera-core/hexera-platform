# Responsibility: Drive a Gmsh run: mesh the solid and write the element deck.
# Boundaries: the driver runs as a module of the installed distribution, so image and wheel cannot drift.
from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path

from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT
from meshpipeline.sandbox.safe_exec import (
    NativeOutcome,
    describe_native_result,
    run_guarded,
)

logger = logging.getLogger(__name__)

SICN_FLOOR = 0.1   # the gate + criteria threshold of the legacy gmsh solid route (not an FEA plan's or engineer's mesh)


def quality_shortfalls(q: dict) -> list[dict]:
    """The bars this mesh misses, by the bar its quality report says it is judged by: a FLOW mesh
    ("cfd") by a near-flat-cell floor and face non-orthogonality (driver.CFD_SICN_FLOOR,
    driver.CFD_MAX_NON_ORTHO), a solid ("fea", or a report that does not say) by SICN_FLOOR - except an FEA plan's
    or the AI engineer's solid, which fails only on an invalid element (#1130).
    [] when it clears them; each miss is {key, label, measured, op, threshold}."""
    from meshpipeline.engines.gmsh.driver import CFD_MAX_NON_ORTHO, CFD_SICN_FLOOR
    cfd = str(q.get("quality_bar") or "") == "cfd"
    floor = CFD_SICN_FLOOR if cfd else SICN_FLOOR
    out = []
    sicn = q.get("min_sicn")
    if (q.get("fea") or {}).get("shell"):
        # A DELIVERED SHELL (engines/shell_delivery): plates have no SICN; it fails only when an element is folded
        bad = int(q.get("fea_inverted") or 0)
        return [{"key": "fea_inverted", "label": "folded or flat shell elements", "measured": bad, "op": "==",
                 "threshold": 0}] if bad else []
    if (q.get("fea") or {}).get("made_by") == "engineer" and not cfd:
        # AN FEA SOLID THE AI ENGINEER DELIVERED (#1130, 16 Dec): only an invalid element fails it - gmsh minSICN not
        # above 0, or an element the solver measure finds inverted (a 10-node tet invalid when curved included).
        # Elements past the shape limit (the corner scaled Jacobian under contracts/quality_limits.
        # FEA_SCALED_JACOBIAN_LIMIT) are counted, shown and worked on in the engineer's loop - never a refusal
        if sicn is not None and float(sicn) <= 0.0:
            out.append({"key": "min_sicn", "label": "element quality (SICN)", "measured": float(sicn),
                        "op": ">", "threshold": 0.0})
        bad = int(q.get("fea_inverted") or 0)
        if bad:
            out.append({"key": "fea_inverted", "label": "inverted elements", "measured": bad, "op": "==",
                        "threshold": 0})
        return out
    if (q.get("fea") or {}).get("plan") and sicn is not None:
        # AN FEA PLAN'S MESH fails only when it is not valid (a degenerate element); under the 0.1
        # floor is a note on the delivery (Areen, 21 Oct)
        if float(sicn) <= 0.0:
            out.append({"key": "min_sicn", "label": "element quality (SICN)", "measured": float(sicn),
                        "op": ">", "threshold": 0.0})
        return out
    if sicn is None or float(sicn) < floor:
        out.append({"key": "min_sicn", "label": "element quality (SICN)",
                    "measured": None if sicn is None else float(sicn), "op": ">=",
                    "threshold": floor})
    nonortho = q.get("max_non_ortho")
    if cfd and nonortho is not None and float(nonortho) > CFD_MAX_NON_ORTHO:
        out.append({"key": "max_non_ortho", "label": "face non-orthogonality (degrees)",
                    "measured": float(nonortho), "op": "<=", "threshold": CFD_MAX_NON_ORTHO})
    return out


# geometry staging + inspection

#: THE STAGING RUNS IN A PROCESS OF ITS OWN (FEA hunt, 27 Oct): gmsh and OpenCASCADE are native code, and on real
#: files they crashed the staging process itself - gmsh writing its own B-rep of an I-DEAS export, the surface
#: picture, OCC's name readers - and with it the worker and the run. A crash or a hang here costs a retry
#: without the optional parts (gmsh's B-rep, the face names), never the caller.
STAGE_TIMEOUT_S = 4 * 3600
#: THE OPTIONAL PARTS GET THEIR OWN WALL, and a much shorter one. `full` writes the staged solid and then
#: gmsh's B-rep, the file's face names and the surface picture - none of which the driver meshes - and the
#: picture is a curvature-driven surface mesh that on a large thin-walled part (the Formula car, 213 faces
#: over 4.3 m) runs for hours after the solid is written. Charged the staging wall, that time is spent for
#: a report picture the OCC tessellator draws instead: the repair promotion proof stages (pipeline/
#: repair_promote.stages_for) under its own CAD_REPAIR_TIMEOUT_S, and a sound repair of that car was
#: refused - "the staging proof exceeded 3600s" - with the run falling back to geometry it had measured as
#: unmeshable. Past this bound the part is staged again as `plain`: the same staged solid, no extras.
STAGE_EXTRAS_TIMEOUT_S = 300
#: what the staging process prints when it is done (gmsh and OCC write their own chatter to stdout)
_STAGED = "GMSH_STAGED "
#: ... and as it goes: a crash after the staged solid is written keeps it
_STEP_DONE, _BREP_DONE = "GMSH_STAGED_STEP", "GMSH_STAGED_BREP"
#: the ways a file is staged, each tried when the one before it crashed or hung: gmsh with everything, gmsh with
#: the staged solid only, and OpenCASCADE alone writing the staged solid (gmsh's own STEP writer died on an
#: I-DEAS export, FEA hunt 27 Oct)
STAGE_MODES = ("full", "plain", "occ")
_NEXT = {"full": "again without gmsh's B-rep, the face names or the picture",
         "plain": "again with OpenCASCADE alone", "occ": "no further"}


class StagingCrashed(RuntimeError):
    """The CAD kernel stopped (crashed, hung) on this file every way it was staged."""


def tessellate_to_stl(geom_path, out_stl, *, context=None, prepared=None,
                      stage_timeout_s: float | None = None) -> Path:
    out_stl = Path(out_stl)
    ws = out_stl.parent
    ws.mkdir(parents=True, exist_ok=True)
    factor = _metre_factor(prepared)

    import gmsh
    if gmsh.isInitialized():
        # the caller's own gmsh session: staged in it, as it always was
        drawn = _stage_here(gmsh, geom_path, out_stl, factor, extras=True)
    else:
        drawn = _stage_guarded(geom_path, out_stl, factor,
                               timeout_s=(stage_timeout_s if stage_timeout_s
                                          else STAGE_TIMEOUT_S))
    if not drawn:
        from meshpipeline.cad.cad_tessellate import tessellate_to_stl as _occ_tessellate
        _occ_tessellate(geom_path, out_stl, prepared=prepared)
    return out_stl


#: TIME-22 (rulebook 132): A STAGE STOPPED BY ITS CLOCK KEEPS WHAT IT HAD FINISHED. `full` writes the staged solid and
#: gmsh's B-rep in about a second and then draws the report's picture; on a 0.16 m blade (one B-spline face, 7,990
#: STEP entities) the curvature-driven picture was still meshing at the 300 s wall, the process was stopped, the
#: finished B-rep deleted and the part staged again without it. Now the files the process said it finished are kept,
#: the picture is drawn by the shared OCC tessellator, and STAGE_NOTE_FILE says so in plain words.
STAGE_CLOCK_RULE = "TIME-22"
#: what the staging says of itself when its clock ran out (read by the run's narration and the lab tools)
STAGE_NOTE_FILE = "staging_note.json"


def stage_clock_words(wall_s: float) -> str:
    """TIME-22's one line for the user."""
    return (f"Drawing the preview picture of your file did not finish in {wall_s / 60:g} minutes, so it was drawn the "
            "quicker way. Your geometry was read in full and the mesh goes ahead.")


def _kept_past_clock(ws: Path, out_stl: Path, stdout, wall_s: float) -> bool:
    """TIME-22: after a stop by the clock, keep the staged solid (and the B-rep) the process said it had finished.
    True when the staged solid is kept (the partial picture is removed; the caller draws it with OCC)."""
    text = stdout.decode(errors="replace") if isinstance(stdout, bytes) else str(stdout or "")
    lines = text.splitlines()
    if _STEP_DONE not in lines or not (ws / "geometry.step").exists():
        return False
    if _BREP_DONE not in lines:
        (ws / "geometry.brep").unlink(missing_ok=True)
    (ws / out_stl.name).unlink(missing_ok=True)
    try:
        (ws / STAGE_NOTE_FILE).write_text(json.dumps({"rule": STAGE_CLOCK_RULE, "wall_s": float(wall_s),
                                                      "kept": sorted(n for n in ("geometry.step", "geometry.brep")
                                                                     if (ws / n).exists()),
                                                      "words": stage_clock_words(wall_s)}, indent=1))
    except OSError:
        logger.info("gmsh staging: the staging note was not written")
    return True


def _stage_guarded(geom_path, out_stl: Path, factor: float, *, timeout_s: float = STAGE_TIMEOUT_S,
                   extras_timeout_s: float = STAGE_EXTRAS_TIMEOUT_S) -> bool:
    """_stage_here in a process of its own (run_guarded); a crash or a hang is staged again without the
    optional parts. Returns whether gmsh drew the surface picture.

    `full` is bounded by `extras_timeout_s` rather than the staging wall: everything it does beyond the
    staged solid is a report's, so a part slow to draw is staged again as `plain` in minutes instead of
    holding its caller's clock for hours (STAGE_EXTRAS_TIMEOUT_S)."""
    ws = out_stl.parent
    why = ""
    for mode in STAGE_MODES:
        for f in ("geometry.step", "geometry.brep", out_stl.name):
            (ws / f).unlink(missing_ok=True)
        args = [sys.executable, "-m", "meshpipeline.engines.gmsh.gmsh_runner", "stage",
                str(Path(geom_path).resolve()), str(out_stl.resolve()), repr(float(factor)), mode]
        wall = min(float(extras_timeout_s), float(timeout_s)) if mode == "full" else float(timeout_s)
        try:
            proc = run_guarded(args, timeout=wall, capture_output=True, text=True)
        except subprocess.TimeoutExpired as exc:
            why = f"it ran past {int(wall)} s"
            if _kept_past_clock(ws, out_stl, exc.stdout, wall):
                # TIME-22: the staged solid (and gmsh's B-rep) were written before the clock ran out - only the
                # report's extras were still running: they are kept, never staged again without the B-rep
                logger.warning("gmsh staging: %s %s after the staged solid was written - kept, the picture drawn "
                               "by the shared OCC tessellator", Path(geom_path).name, why)
                return False
            logger.warning("gmsh staging: %s %s - staging it %s", Path(geom_path).name, why, _NEXT[mode])
            continue
        lines = (proc.stdout or "").splitlines()
        said = [ln for ln in lines if ln.startswith(_STAGED)]
        if proc.returncode == 0 and said and (ws / "geometry.step").exists():
            return said[-1][len(_STAGED):].strip() == "drawn"
        why = f"the CAD kernel stopped (exit {proc.returncode})"
        if _STEP_DONE in lines and (ws / "geometry.step").exists():
            # it stopped AFTER the staged solid was written: that is kept (a B-rep it was still writing is
            # not), and the picture is drawn by the shared OCC tessellator
            if _BREP_DONE not in lines:
                (ws / "geometry.brep").unlink(missing_ok=True)
            (ws / out_stl.name).unlink(missing_ok=True)
            logger.warning("gmsh staging: %s - %s after the staged solid was written - kept", Path(geom_path).name, why)
            return False
        logger.warning("gmsh staging: %s - %s - staging it %s", Path(geom_path).name, why, _NEXT[mode])
    raise StagingCrashed(f"the CAD file could not be staged: {why}")


def _stage_here(gmsh, geom_path, out_stl: Path, factor: float, *, extras: bool, progress: bool = False) -> bool:
    """Stage `geom_path` in metres in this process: geometry.step (the staged solid), and with `extras`
    gmsh's own B-rep beside it, the file's face names and the surface picture. Returns whether gmsh drew
    the picture (else the caller draws it with the shared OCC tessellator)."""
    ws = out_stl.parent
    staged_brep = ws / "geometry.step"
    _mine = not gmsh.isInitialized()
    if _mine:
        gmsh.initialize(interruptible=False)
        _pin_gmsh(gmsh)
    drawn = False
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("tess")
        # The metre scale is applied AS the shapes are read (a uniform similarity, OCC's
        # BRepBuilderAPI_Transform), not by occ.dilate afterwards: dilate is a general affine map
        # that rebuilds every curve, and on the Toyota Supra STEP it stopped staging with
        # "Geom_TrimmedCurve::parameters out of range" before any mesher ran (2026-10-04).
        gmsh.option.setNumber("Geometry.OCCScaling", float(factor))
        # an IGES reaches gmsh as the product's own reading of it (cad/iges_read: B-splines kept whole)
        from meshpipeline.cad.iges_read import gmsh_import_path
        try:
            with gmsh_import_path(geom_path) as imported:
                gmsh.model.occ.importShapes(str(imported))
        finally:
            gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
        gmsh.model.occ.synchronize()
        # the metre-normalised B-rep IS the staged geometry - the driver reads this, unscaled
        gmsh.write(str(staged_brep))
        if progress:
            print(_STEP_DONE, flush=True)
        if not extras:
            gmsh.model.remove()
            return False
        # and gmsh's own B-rep file beside it: lossless, where the STEP round trip loses faces on
        # some parts (the FEA path reads this first - engines/fea_plan.STAGED_SOLIDS, PLAN-fea-15)
        gmsh.write(str(ws / "geometry.brep"))
        if progress:
            print(_BREP_DONE, flush=True)
        # gmsh's STEP writer drops the names a CAD file gives single faces: record them from the
        # upload, by where each face is, for the FEA deck to write beside Face_k
        from meshpipeline.cad.face_names import record_for_staging
        record_for_staging(gmsh, geom_path, ws)
        # The staged SURFACE (input.stl) is a picture of that B-rep for the report and review,
        # never what the driver meshes. A size floor keeps a degenerate CAD edge from asking for
        # a zero size (CRM high-lift: "Wrong mesh element size lc = 0" stopped staging, lab
        # 2026-10-04); a surface gmsh still cannot draw is drawn by the shared OCC tessellator.
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
        diag = ((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) ** 0.5
        gmsh.option.setNumber("Mesh.MeshSizeMin", max(diag * 1e-5, 1e-9))
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 24)
        try:
            gmsh.model.mesh.generate(2)
            gmsh.write(str(out_stl))
            drawn = True
        except Exception as exc:  # noqa: BLE001 - the B-rep is staged; only the picture failed
            logger.warning("gmsh staging: the surface picture could not be meshed (%s) - drawing "
                           "it with the shared OCC tessellator", exc)
            drawn = False
        gmsh.model.remove()
    finally:
        if _mine:
            gmsh.finalize()
    return drawn


def _stage_occ(geom_path, out_stl: Path, factor: float) -> None:
    """The staged solid written by OpenCASCADE alone (no gmsh): the file read, scaled to metres as gmsh would
    scale it, written as geometry.step."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Pnt, gp_Trsf
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from meshpipeline.cad.scout import read_cad

    shape = read_cad(Path(geom_path))
    trsf = gp_Trsf()
    # read_cad gives millimetres; gmsh's OCCScaling takes them by `factor` (metres per millimetre-unit read)
    trsf.SetScale(gp_Pnt(0.0, 0.0, 0.0), float(factor))
    scaled = BRepBuilderAPI_Transform(shape, trsf, True).Shape()
    # written as gmsh writes it: the metre numbers under OCC's own millimetre label, so the driver reads them back as
    # they are (engines/fea_plan.STAGED_SOLIDS)
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    writer = STEPControl_Writer()
    writer.Transfer(scaled, STEPControl_AsIs)
    writer.Write(str(out_stl.parent / "geometry.step"))


def _stage_main(argv: list[str]) -> int:
    """The guarded staging's own process: stage <geom> <out_stl> <factor> <mode: full | plain | occ>."""
    geom, out_stl, factor, mode = argv[0], Path(argv[1]), float(argv[2]), argv[3]
    if mode == "occ":
        _stage_occ(geom, out_stl, factor)
        print(_STEP_DONE, flush=True)
        print(_STAGED + "not drawn", flush=True)
        return 0
    import gmsh

    drawn = _stage_here(gmsh, geom, out_stl, factor, extras=mode == "full", progress=True)
    print(_STAGED + ("drawn" if drawn else "not drawn"), flush=True)
    return 0


def _metre_factor(prepared) -> float:
    if prepared is None:
        raise ValueError(
            "the gmsh bundle needs the typed coordinate state to stage its B-rep; without it the "
            "physical size of the imported model would be a guess")
    return prepared.to_metres


#: A surface upload staged for internal flow (cad/internal_surface): the closed fluid boundary, one
#: named solid per patch - the wall and each confirmed opening. The driver fills it when there is
#: no CAD solid (geometry.step) to mesh.
FLUID_BOUNDARY = "fluid_boundary.stl"


def stage_declared(workspace, *, geometry_path, prepared, intake_patches: list,
                   input_kind: str = "") -> dict | None:
    """A fluid with declared openings whose volume is not the uploaded solid itself - a triangle
    surface (STL, OBJ, PLY, ...), or a CAD part declared to be the WALL around the fluid: the
    shared internal-flow staging closes the staged surface at the confirmed openings and names
    every patch, and the result is staged as FLUID_BOUNDARY for the driver to fill (it takes
    precedence over geometry.step, which would be the metal). None when it does not apply - a CAD
    solid that is the fluid or the part itself (meshed from geometry.step as before), or nothing
    declared to open."""
    import shutil

    from meshpipeline.cad.internal_surface import is_cad, stage_internal_surface
    ws = Path(workspace)
    ports = [p for p in (intake_patches or []) if isinstance(p, dict)
             and str(p.get("type") or "").strip() in ("inlet", "outlet")]
    if not ports or not (ws / "input.stl").exists():
        return None
    if is_cad(geometry_path) and str(input_kind or "").strip() != "body-surface":
        return None
    t = stage_internal_surface(ws / "input.stl", ws / "_internal_stls",
                               intake_patches=intake_patches, input_kind=input_kind)
    shutil.copy2(t["fluid_boundary"], ws / FLUID_BOUNDARY)
    from meshpipeline.engines.region_check import record_port_openings
    record_port_openings(ws, t["openings"], intake_patches=intake_patches)
    record = {k: t[k] for k in ("openings", "interior_point", "bbox_min", "bbox_max", "wall_name")}
    record["patches"] = t["facts"]["patches"]
    (ws / "internal_surface.json").write_text(json.dumps(record, indent=1))
    return {"ports": list(t["openings"]), **record}


def _discrete_surfaces(gmsh) -> list[dict]:
    """Tag, patch name, area and centroid of every discrete surface, from its own triangles."""
    import numpy as np
    ntags, coords, _ = gmsh.model.mesh.getNodes()
    ntags = np.asarray(ntags, dtype=np.int64)
    pts = np.asarray(coords, dtype=float).reshape(-1, 3)
    index = np.zeros(int(ntags.max()) + 1 if len(ntags) else 1, dtype=np.int64)
    index[ntags] = np.arange(len(ntags))
    out = []
    for _, tag in gmsh.model.getEntities(2):
        _types, _tags, nodes = gmsh.model.mesh.getElements(2, tag)
        if not len(nodes):
            continue
        conn = np.asarray(nodes[0], dtype=np.int64).reshape(-1, 3)
        tri = pts[index[conn]]
        a = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
        c = (tri.mean(axis=1) * a[:, None]).sum(axis=0) / max(float(a.sum()), 1e-300)
        out.append({"tag": tag, "name": gmsh.model.getEntityName(2, tag), "area": round(float(a.sum()), 8),
                    "centroid": [round(float(v), 6) for v in c]})
    return out


def _inspect_fluid_boundary(ws: Path) -> dict:
    import gmsh
    _mine = not gmsh.isInitialized()
    if _mine:
        gmsh.initialize(interruptible=False)
        _pin_gmsh(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("inspect_surface")
        # loaded EXACTLY as the driver loads it, so every tag reported here is the tag it meshes
        from meshpipeline.engines.gmsh.driver import _load_fluid_boundary
        _load_fluid_boundary(gmsh, ws / FLUID_BOUNDARY)
        surfaces = _discrete_surfaces(gmsh)
        xmin, ymin, zmin, xmax, ymax, zmax = gmsh.model.getBoundingBox(-1, -1)
        gmsh.model.remove()
    finally:
        if _mine:
            gmsh.finalize()
    return {
        "volumes": 1,
        "surfaces": surfaces,
        "curves": [],
        "bbox": [xmin, ymin, zmin, xmax, ymax, zmax],
        "diag": ((xmax - xmin) ** 2 + (ymax - ymin) ** 2 + (zmax - zmin) ** 2) ** 0.5,
        "note": ("The upload is a triangle surface, staged as ONE closed fluid volume: each surface "
                 "tag above is one patch, already named for the declaration (the wall and each "
                 "inlet/outlet). Map each contracted group to the surface of the same name; the "
                 "driver fills the volume they enclose."),
    }


def _inspect_surface(ws: Path, stl: Path) -> dict:
    """The face table of a SURFACE upload, classified exactly as the driver will classify it
    (engines/gmsh/surface_volume.py), so the tags a builder binds groups to are the tags meshed."""
    import gmsh

    from meshpipeline.engines.gmsh.surface_volume import classify_closed_surface, surface_table
    from meshpipeline.engines.workspace_facts import read_flow_topology, read_input_kind
    _mine = not gmsh.isInitialized()
    if _mine:
        gmsh.initialize(interruptible=False)
        _pin_gmsh(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("inspect_surface")
        try:
            tags = classify_closed_surface(gmsh, str(stl))
        except Exception as exc:  # noqa: BLE001 - reported, the builder cannot fix a surface
            tags, why = [], f" ({type(exc).__name__}: {exc})"
        else:
            why = ""
        if not tags:
            gmsh.model.remove()
            return {"error": ("the staged surface (input.stl) has no faces gmsh can close into a "
                              f"volume{why} - an empty or open surface bounds nothing. Supply a "
                              "closed surface (or a CAD solid)."),
                    "source": "surface"}
        xmin, ymin, zmin, xmax, ymax, zmax = gmsh.model.getBoundingBox(-1, -1)
        out = {
            "volumes": 0,
            "surfaces": surface_table(gmsh, tags),
            "curves": [],
            "bbox": [xmin, ymin, zmin, xmax, ymax, zmax],
            "diag": ((xmax - xmin) ** 2 + (ymax - ymin) ** 2 + (zmax - zmin) ** 2) ** 0.5,
            "source": "surface",
        }
        if read_flow_topology(ws) == "external" and read_input_kind(ws) in ("solid-body", "body-surface"):
            out["note"] = ("A triangulated BODY for external flow: the engine cuts it out of a "
                           "far-field box and names the groups itself (the body under the declared "
                           "wall, the box under the declared far field) - write gmsh_spec.json "
                           "without groups.")
        else:
            out["note"] = ("A triangulated surface, split into faces wherever it folds sharply "
                           "(a port lid against its wall). Bind each declared port to its face by "
                           "the centroids below, every other face to the wall - or leave groups "
                           "out and the engine binds the declared ports itself.")
        gmsh.model.remove()
        return out
    finally:
        if _mine:
            gmsh.finalize()


def inspect_stl(workspace, geometry_file: str = "input.stl", *, context=None) -> dict:
    ws = Path(workspace)
    geom = ws / "geometry.step"
    if (ws / FLUID_BOUNDARY).exists():
        return _inspect_fluid_boundary(ws)
    if not geom.exists():
        from meshpipeline.cad.internal_surface import staging_failure
        why = staging_failure(ws)
        if why:
            # the true reason the fluid boundary was never staged, not just a missing file
            return {"error": f"the geometry could not be staged for gmsh: {why}"}
        stl = ws / geometry_file
        if stl.exists():
            return _inspect_surface(ws, stl)
        return {"error": "neither geometry.step nor a staged surface (input.stl) is in the "
                         "workspace - nothing was staged for gmsh"}
    import gmsh
    _mine = not gmsh.isInitialized()
    if _mine:
        gmsh.initialize(interruptible=False)
        _pin_gmsh(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        # the size the builder is told is the surface's, not OpenCascade's loose envelope
        gmsh.option.setNumber("Geometry.OCCBoundsUseStl", 1)
        gmsh.model.add("inspect")
        gmsh.model.occ.importShapes(str(geom))
        gmsh.model.occ.synchronize()
        xmin, ymin, zmin, xmax, ymax, zmax = gmsh.model.getBoundingBox(-1, -1)
        n_volumes = len(gmsh.model.getEntities(3))
        surfaces = []
        for _, tag in gmsh.model.getEntities(2):
            area = gmsh.model.occ.getMass(2, tag)
            cx, cy, cz = gmsh.model.occ.getCenterOfMass(2, tag)
            surfaces.append({"tag": tag, "area": round(area, 8),
                             "centroid": [round(cx, 6), round(cy, 6), round(cz, 6)]})
        # curves too - but ONLY for a model with no solids: a 2D planar case maps its
        # contracted boundary groups onto CURVE tags (curve_tags), the way 3D maps onto
        # surface_tags. For a SOLID model the curve table binds nothing and is pure bulk:
        # on a 57-face pump volute it was 73% of the report and pushed it past the builder's
        # tool-output cap, which replaced the whole report with an error the model could not
        # act on - the builder never learned a single surface tag (job d0fc1033, 2026-08-28).
        curves = []
        if n_volumes == 0:
            for _, tag in gmsh.model.getEntities(1):
                ln = gmsh.model.occ.getMass(1, tag)
                mx, my, mz = gmsh.model.occ.getCenterOfMass(1, tag)
                curves.append({"tag": tag, "length": round(ln, 8),
                               "midpoint": [round(mx, 6), round(my, 6), round(mz, 6)]})
        out = {
            "volumes": n_volumes,
            "surfaces": surfaces,
            "curves": curves,
            "bbox": [xmin, ymin, zmin, xmax, ymax, zmax],
            "diag": ((xmax - xmin) ** 2 + (ymax - ymin) ** 2 + (zmax - zmin) ** 2) ** 0.5,
        }
        from meshpipeline.engines.workspace_facts import read_flow_topology, read_input_kind
        if read_flow_topology(ws) == "external" and read_input_kind(ws) in ("solid-body", "body-surface"):
            out["note"] = ("A BODY for external flow: the engine cuts it out of a far-field box "
                           "(box minus body) and names the groups itself - the body under the "
                           "declared wall, the box under the declared far field. The tags above "
                           "name the body BEFORE that cut; write gmsh_spec.json without groups.")
        gmsh.model.remove()
        return out
    finally:
        if _mine:
            gmsh.finalize()


# meshing (subprocess) + quality

def run_cartesian_mesh(workspace, *, timeout: int, context=None) -> dict:
    from meshpipeline.contracts.mesh_execution import run_mesh
    return run_mesh(workspace, engine="gmsh", timeout=timeout)


#: How long an FEA mesher may go without a sign of life (new output, a new stage, CPU being burned
#: or memory changing - sandbox/liveness) before it is stopped as stuck - never a guess at how long
#: the mesh should take (Areen, 24 Oct).
FEA_STALL_WINDOW_S = 900
#: The FEA mesher's own log, streamed as it runs: what the watchdog and the live stage line read.
FEA_LOG = "gmshfea.log"


def stall_window() -> float:
    return float(FEA_STALL_WINDOW_S)


def _note_fea_threads(ws: Path) -> None:
    """The threads the FEA mesher runs with, in the run's reproducibility stamp (engines/determinism)."""
    try:
        from meshpipeline.engines import determinism as det
        from meshpipeline.engines.gmsh.fea_adapter import mesh_threads
        n = mesh_threads((json.loads((ws / "fea_plan.json").read_text()) or {}).get("mesh") or {})
        det.note_setting("fea_gmsh_threads", {"general": n, "1D": 1, "2D": 1, "3D": n},
                         "the job's cores; curve and surface meshing on one thread; the HXT fill on the job's "
                         "cores, which may differ slightly run to run unless on one (MESH-25)")
    except Exception:  # noqa: BLE001 - the stamp is a record, never the run's
        logger.debug("fea threads not noted")


#: LAD-fea-14: gmsh's 3D refinement is SPINNING - inserting points and throwing nearly all of them
#: away - when, past REFINE_SPIN_MIN_ITERATIONS, the points it rejected outnumber the nodes it kept
#: REFINE_SPIN_RATIO times over, at two looks REFINE_SPIN_HOLD_S apart. A refinement that gets there
#: keeps printing and burning CPU, so the stall watch never stops it: g_c0103 (a 9-part Inventor
#: gripper mount, 1.4M elements planned) refined for 3.8 hours to the lab's limit, 9.3M iterations
#: for 211k nodes kept and 8.9M rejected after 8 minutes; a healthy refinement rejects none
#: (g_c0007: "It. 35000 - 35000 nodes created ... (nodes removed 0 0)"; lab, 27 Oct).
REFINE_SPIN_MIN_ITERATIONS = 1_000_000
REFINE_SPIN_RATIO = 10.0
REFINE_SPIN_HOLD_S = 300.0
#: how much of the log's end is read at each look
_REFINE_TAIL_BYTES = 4096


def refine_counts(text: str) -> tuple[int, int, int] | None:
    """(iterations, nodes kept, points rejected) from the last line of gmsh's 3D refinement in
    `text` ("It. N - M nodes created - worst tet radius R (nodes removed a b)"), else None."""
    import re
    found = re.findall(r"It\. (\d+) - (\d+) nodes created - worst tet radius [^(]*\(nodes removed (\d+) (\d+)\)",
                       text or "")
    if not found:
        return None
    it, kept, _a, rejected = (int(x) for x in found[-1])
    return it, kept, rejected


def spinning_now(counts: tuple[int, int, int] | None) -> bool:
    """One look: past the iteration floor, with rejected points over REFINE_SPIN_RATIO x the kept ones."""
    if counts is None:
        return False
    it, kept, rejected = counts
    return it >= REFINE_SPIN_MIN_ITERATIONS and rejected > REFINE_SPIN_RATIO * max(kept, 1)


class RefineSpin:
    """LAD-fea-14: asked at every watchdog look (sandbox/safe_exec.run_watched `spinning`): True once
    gmsh's 3D refinement has been spinning (spinning_now) for REFINE_SPIN_HOLD_S."""

    def __init__(self, log_path: Path, *, hold_s: float = REFINE_SPIN_HOLD_S, clock=None) -> None:
        import time
        self.log_path = Path(log_path)
        self.hold_s = float(hold_s)
        self._clock = clock or time.monotonic
        self._since: float | None = None
        self.counts: tuple[int, int, int] | None = None

    def _tail(self) -> str:
        try:
            with open(self.log_path, "rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(max(0, size - _REFINE_TAIL_BYTES))
                return fh.read().decode("utf-8", errors="replace")
        except OSError:
            return ""

    def __call__(self) -> bool:
        counts = refine_counts(self._tail())
        now = self._clock()
        if counts is not None and self.counts is not None and counts[0] < self.counts[0]:
            self._since = None          # a new refinement (the next volume, the next pass) starts afresh
        if counts is not None:
            self.counts = counts
        if not spinning_now(counts):
            self._since = None
            return False
        if self._since is None:
            self._since = now
        return now - self._since >= self.hold_s


def spin_words(counts) -> str:
    """The spin in plain words, for the why record."""
    it, kept, rejected = (int(x or 0) for x in (counts or (0, 0, 0)))
    return (f"gmsh's 3D refinement was spinning: after {it:,} iterations it had kept {kept:,} nodes and "
            f"rejected {rejected:,} points")


#: LAD-fea-15's budget for the pass, written by the driver (fea_driver.note_budget) and read here, on the
#: machine the mesher runs on.
BUDGET_FILE = "fea_budget.json"
#: The mesher's steps up to and including the fill (engines/gmsh/fea_adapter.note_stage keys): the
#: only steps the budget may stop. Past them the solid is filled - improving, curving, checking and
#: writing a mesh that exists - and only the stall watch or the machine's wall stops it (dev-areen
#: 9 Nov: a 2.4M-element helmet filled in 3 hours and its clean-up was due to be cut at 320 minutes,
#: with nothing delivered).
FILL_STEPS = frozenset({"", "sizing", "surface", "volume"})


class FillBudget:
    """LAD-fea-15 on the mesher's machine: over budget only while the mesher is still filling."""

    def __init__(self, ws: Path, budget_s: float):
        self.ws, self.budget_s = Path(ws), float(budget_s)

    def step(self) -> str:
        try:
            return str(json.loads((self.ws / "fea_stage.json").read_text()).get("key") or "")
        except (OSError, ValueError, AttributeError):
            return ""

    def __call__(self, elapsed_s: float) -> bool:
        return float(elapsed_s) >= self.budget_s and self.step() in FILL_STEPS


def fill_budget(ws: Path) -> FillBudget | None:
    try:
        s = float(json.loads((Path(ws) / BUDGET_FILE).read_text()).get("budget_s") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return FillBudget(ws, s) if s > 0 else None


def _run_fea_watched(ws: Path, *, timeout: int) -> dict:
    """AN FEA MESH, WATCHED: stopped only after FEA_STALL_WINDOW_S with no progress, or at `timeout`
    (the hard ceiling), or - while it is still filling - past LAD-fea-15's budget (BUDGET_FILE). What
    the watchdog saw is returned (`watchdog`) for the why-record."""
    from meshpipeline.sandbox.safe_exec import run_watched
    _note_fea_threads(ws)
    spin = RefineSpin(ws / FEA_LOG)
    budget = fill_budget(ws)
    # -u: its output reaches the log as it is written (the watchdog reads the log growing)
    w = run_watched([sys.executable, "-u", "-m", "meshpipeline.engines.gmsh.driver", str(ws)],
                    log_path=ws / FEA_LOG, hard_timeout=float(timeout), stall_s=stall_window(),
                    progress_paths=(ws / "fea_stage.json",), spinning=spin, over_budget=budget)
    seen = {"stopped": w.stopped, "seconds": w.seconds, "longest_silence_s": w.longest_silence_s,
            "silence_at_stop_s": w.silence_at_stop_s, "stall_window_s": stall_window(),
            "ceiling_s": float(timeout), "cpu_s": w.cpu_s,
            "budget_s": budget.budget_s if budget else None}
    if w.stopped == "spinning" and spin.counts:
        it, kept, rejected = spin.counts
        seen["refine"] = {"iterations": it, "kept": kept, "rejected": rejected}
    if w.stopped == "memory":
        # THE MEMORY GUARD stopped it (sandbox/safe_exec.run_watched) before the kernel's OOM killer:
        # the same outcome RUN-3 answers (fea_driver._out_of_memory), one machine up
        out = describe_native_result(returncode=-9, args=None, stage="gmsh driver",
                                     output=w.tail + "\n[MEMORY] stopped before the machine ran out of memory")
        out["out_of_memory"] = True
    elif w.stopped == "ok":
        out = describe_native_result(returncode=w.returncode, args=None, stage="gmsh driver", output=w.tail)
    else:
        out = describe_native_result(returncode=-1, args=None, stage="gmsh driver", output=w.tail,
                                     outcome=NativeOutcome.timed_out)
        # a refinement that spins is stopped as the stall watch stops a silent one: the part's,
        # never a reason to move the same plan to another machine (fea_driver RUN-5)
        out["stalled"] = w.stopped in ("stalled", "spinning")
        out["spinning"] = w.stopped == "spinning"
        out["budget_spent"] = w.stopped == "budget"
    out["watchdog"] = seen
    return out


def _run_gmsh_local(workspace, *, timeout: int, **_ignored) -> dict:
    ws = Path(workspace)
    from meshpipeline.engines import shell_machine
    if shell_machine.is_job(ws):
        # A SHELL, SURFACE OR MIXED RUN sent by the worker (engines/shell_machine): its own process, here
        return shell_machine.run_job(ws, timeout=timeout)
    if (ws / "fea_plan.json").exists():
        return _run_fea_watched(ws, timeout=timeout)
    # Invoked by FULL module path, as a module of the installed distribution. A shorter path
    # would only resolve with cwd inside the package, which puts its subpackages on sys.path as
    # top-level modules - the bare-namespace bypass the src layout exists to prevent.
    # A CFD MESH, WATCHED as the FEA one is (contracts/native_time): stopped only after the stall
    # window with no sign of life - no output, no CPU, no memory change - or at `timeout`, the
    # machine's wall. It was a fixed 25 minutes, and a fill still working was cut there.
    from meshpipeline.contracts.native_time import STALL_WINDOW_S
    try:
        proc = run_guarded(
            [sys.executable, "-m", "meshpipeline.engines.gmsh.driver", str(ws)],
            capture_output=True, text=True, timeout=timeout, stall_s=STALL_WINDOW_S,
        )
        tail = ((proc.stdout or "") + "\n" + (proc.stderr or ""))[-2000:]
        out = describe_native_result(returncode=proc.returncode, args=proc.args,
                                     stage="gmsh driver", output=tail)
        from meshpipeline.engines.gmsh.driver import FILL_ESTIMATE_FILE, FILL_OVERSIZE_FACTOR, RC_FILL_OVERSIZE
        if proc.returncode == RC_FILL_OVERSIZE:
            # SIZE, NOT TIME: the passage-sized fill was not started - far past what one job holds
            try:
                est = json.loads((ws / FILL_ESTIMATE_FILE).read_text())
            except (OSError, ValueError):
                est = {}
            cells = int(est.get("estimated_cells") or 0)
            budget = int(int(est.get("limit") or 0) / FILL_OVERSIZE_FACTOR) or 1
            out["oversize"] = {"stage": "passage-sized fill (estimated before meshing)", "cells": cells,
                               "budget": budget, "ratio": round(cells / budget, 2), "by_rule": True}
        return out
    except subprocess.TimeoutExpired as exc:
        tail = (((exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))
                + "\n" + ((exc.stderr or b"").decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")))[-2000:]
        out = describe_native_result(returncode=-1, args=exc.cmd, stage="gmsh driver",
                                     output=tail, outcome=NativeOutcome.timed_out)
        from meshpipeline.sandbox.safe_exec import why_it_stopped
        return why_it_stopped(exc, out)


def check_mesh(workspace) -> dict:
    ws = Path(workspace)
    qp = ws / "quality.json"
    if not qp.exists():
        return {"cells": 0, "fatal": ["quality.json missing - run_mesh has not "
                                      "produced a mesh yet"], "mesh_ok": False}
    q = json.loads(qp.read_text())
    q["mesh_ok"] = (not q.get("fatal")) and not quality_shortfalls(q)
    return q


# finalize: manifest + deliverable check (executor seam)

def _no_deck_reason(ws: Path) -> str:
    """Why there is no deck: gmsh's own reason when the driver stopped on an error (driver.run
    writes it), so the user reads what gmsh could not do - not a builder that failed to write."""
    from meshpipeline.engines.gmsh.driver import STOP_REASON
    try:
        why = (ws / STOP_REASON).read_text().strip()
    except OSError:
        why = ""
    if not why:
        return "[GMSH] no mesh.inp - the Builder did not produce a valid mesh deck"
    hint = ""
    low = why.lower()
    if "plc" in low or "intersect" in low or "recover" in low:
        hint = (" - two faces of the closed surface cross or touch, so gmsh cannot recover the "
                "boundary as a volume to fill")
    elif "no solid" in low or "no volume" in low:
        hint = " - the surface does not close a volume gmsh can fill"
    return f"[GMSH] no mesh.inp - gmsh stopped: {why}{hint}"


def finalize(workspace_dir: str, intake_patches: list, engine: str, domain: str = "",
             internal_flow: bool = False, engine_params: dict | None = None,
             flow_topology: str = "") -> dict:
    ws = Path(workspace_dir)
    # a big deck kept in the bucket is this result's deck all the same (engines/bucket_files, RUN-7)
    from meshpipeline.engines.bucket_files import present
    if not present(ws, "mesh.inp"):
        return {"success": False, "stdout": "", "stderr": "",
                "output": _no_deck_reason(ws)}
    q = check_mesh(ws)
    groups: dict = dict(q.get("groups", {}))
    # Include the default (unassigned-surfaces) group ONLY when the driver actually
    # created it - fabricating a group the deck lacks fails the patch contract as an
    # undeclared extra. Older quality.json (no flag) predates this and always created
    # it, so absent reads as True.
    if q.get("default_group_used", True):
        groups.setdefault(str(q.get("default_group", "free")), "free")
    bounds = q.get("bounds") or [0, 0, 0, 1, 1, 1]
    xmin, ymin, zmin, xmax, ymax, zmax = bounds
    # EXTERNAL: the body sits inside the far-field box the driver cut it from. The extent gate
    # measures that box around THAT body (engines/far_field.py sized it in the gate's own unit),
    # so the manifest records both, never the box as its own body.
    body_bbox = ((xmin, ymin, zmin), (xmax, ymax, zmax))
    requested_box = None
    if q.get("external") and q.get("domain_box") and q.get("body_bounds"):
        requested_box = [list(q["domain_box"][0]), list(q["domain_box"][1])]
        body_bbox = (tuple(q["body_bounds"][0]), tuple(q["body_bounds"][1]))
    from meshpipeline.engines.manifest import write_manifest
    write_manifest(
        ws,
        patch_types=groups,                       # group name → role
        patch_entities={n: [] for n in groups},
        bbox=tuple(bounds),
        quality=q,
        domain=domain or "structural FEA",
        body_bbox=body_bbox,
        requested_box=requested_box,
        reference_length=q.get("reference_length"),
        mesh_bounds=tuple(bounds),
        volume_path=str((ws / "mesh.inp").resolve()),   # the deliverable deck
        mesh_units=COMPLETED_MESH_UNIT.value,
        mesh_mode="gmsh",
        flow_topology=flow_topology,
        engine_params=engine_params or {},
    )
    _stamp_fea_plan(ws)
    out = (f"[GMSH] elements={q.get('cells')} nodes={q.get('nodes')} "
           f"order={q.get('element_order')} min_sicn={q.get('min_sicn')} "
           f"fatal={q.get('fatal', [])}")
    return {"success": not q.get("fatal"), "stdout": out, "stderr": "", "output": out}


def _stamp_fea_plan(ws: Path) -> None:
    """A mesh built from the deterministic FEA plan (engines/fea_driver) says so in its manifest:
    the plan file, its level and estimate, and the ladder's passes - so nobody has to infer from
    the logs whether the driver or the builder loop made it."""
    import json

    plan_p, passes_p, man_p = ws / "fea_plan.json", ws / "fea_passes.json", ws / "mesh_manifest.json"
    if not (plan_p.exists() and man_p.exists()):
        return
    try:
        plan = json.loads(plan_p.read_text())
        ladder = json.loads(passes_p.read_text()) if passes_p.exists() else {}
        man = json.loads(man_p.read_text())
        man["fea_plan"] = {
            "file": "fea_plan.json", "driver": "deterministic FEA driver (engines/fea_driver.py)",
            "level": (plan.get("detail") or {}).get("key"), "estimate": (plan.get("estimate") or {}).get("elements"),
            "base_size_m": plan.get("base_size_m"), "zones": len(plan.get("zones") or []),
            "passes": len(ladder.get("passes") or []), "delivered_pass": ladder.get("delivered"),
            "levers": [lv.get("lever") for lv in ladder.get("levers") or []]}
        man_p.write_text(json.dumps(man, indent=2))
    except (OSError, ValueError) as exc:
        logger.info("gmsh finalize: the FEA plan was not stamped on the manifest (%s)", exc)


def _pin_gmsh(gmsh) -> None:
    """One thread and a fixed seed (engines/determinism.py): threaded gmsh inserts points in the
    order threads finish, so the same surface could come out as a different staging."""
    from meshpipeline.engines.determinism import GMSH_RANDOM_SEED, GMSH_THREADS
    gmsh.option.setNumber("General.NumThreads", GMSH_THREADS)
    gmsh.option.setNumber("Mesh.RandomSeed", GMSH_RANDOM_SEED)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "stage":
        sys.exit(_stage_main(sys.argv[2:]))
