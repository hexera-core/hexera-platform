# Responsibility: Run OpenFOAM commands for the body-fitted route with a bounded, secret-scrubbed environment.
# Boundaries: every command runs under its progress watch (INT-tmp48: stopped on a stall or a crawl, never at a time),
# and parse-time code directives are refused before any mesher starts.
# ENGINE-LOCAL copy of engines/netgen/foam_exec.py (each OpenFOAM-family bundle owns its stack; divergence allowed).
# The body-fitted route hands over a finished polyMesh (gmshToFoam), so the delivery, quality and solvability
# machinery is the OpenFOAM family's; comments that tell another engine's history are kept as they were.
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import meshpipeline.settings.runtime as rtcfg
from meshpipeline.engines.checkmesh_validity import CHECKMESH_FATAL, fatal_defects

logger = logging.getLogger(__name__)

_DEFAULT_BASHRC = rtcfg.OPENFOAM_BASHRC   # single source of truth (env-overridable there)

# The pre-execution guard is ONE authoritative implementation (sandbox.foam_case_guard) shared by
# every OpenFOAM-family bundle, so a security check can never drift between engines. It scans BOTH
# system/ and constant/ and refuses every executable/include/library-loading construct (#codeStream,
# #calc, #system, #include*, libs, dynamicCode …). This bundle re-exports it under the name every
# runner + dispatch already call, so there is no second copy of the logic here.
from meshpipeline.sandbox.foam_case_guard import scan_case_dicts  # noqa: F401  (bundle re-export)


def _foam_env() -> dict:
    from meshpipeline.sandbox.safe_exec import scrubbed_subprocess_env
    return scrubbed_subprocess_env()


# #
# checkMesh  (native - quality report + fatal-only verdict)
# #
_CM = {
    "cells": re.compile(r"cells:\s+(\d+)"),
    "faces": re.compile(r"faces:\s+(\d+)"),
    "hexahedra": re.compile(r"hexahedra:\s+(\d+)"),
    "polyhedra": re.compile(r"polyhedra:\s+(\d+)"),
    # the other cell kinds (the hex core's rows count cubes, band tetrahedra and layer prisms, LAD-cfd-24)
    "prisms": re.compile(r"\bprisms:\s+(\d+)"),
    "pyramids": re.compile(r"\bpyramids:\s+(\d+)"),
    "tetrahedra": re.compile(r"\btetrahedra:\s+(\d+)"),
    "max_non_ortho": re.compile(r"non-orthogonality Max:\s+([\d.]+)"),
    "max_skewness": re.compile(r"[Mm]ax skewness\s*=\s*([\d.eE+-]+)"),
    # checkMesh prints "N highly skew faces detected" ONLY when some exceed the threshold.
    # The COUNT (not the max) is what tells production-grade from broken: a handful of skewed
    # faces localized at a wing-body junction (out of millions) is normal + solvable; the single
    # worst value is not representative. Absent pattern ⇒ zero skewed faces.
    "skew_faces": re.compile(r"(\d+)\s+highly skew faces"),
}
# checkMesh's validity failures: ONE reading for every OpenFOAM engine (engines/checkmesh_validity)
_FATAL = CHECKMESH_FATAL
#: INT-tmp48: checkMesh's watch - no healthy log of it was measured, so the longest measured window (progress_watch
#: "mesher"), said as the mesh check
CHECK_KIND = "mesher"
CHECK_PLAIN = "mesh check"
#: how often a checkMesh or foamToVTK run is looked at (seconds): each run is a few seconds, so the watch's own 5 s
#: step was up to half of it (LAD-cfd-tmp96: a local rework checks the mesh after every area)
FOAM_POLL_S = 1.0


def check_mesh(workspace, *, bashrc: str = _DEFAULT_BASHRC, region: str = "") -> dict:
    ws = Path(workspace)
    # A measurement taken WHERE THE MESH WAS BUILT wins, because here it may be impossible:
    # on the Cloud Run path the mesh is built in a container that has checkMesh and read back
    # by a worker that does not. native._run_cartesian_mesh_local writes this file next to the
    # polyMesh it measured; it arrives with it (same contract as engines/snappy/foam_exec).
    if not region:
        cached = ws / "mesh_quality.json"
        if cached.is_file():
            try:
                measured = json.loads(cached.read_text())
                if isinstance(measured, dict) and measured:
                    return measured
            except (OSError, ValueError):
                logger.warning("mesh_quality.json unreadable; measuring locally instead")
    reason = scan_case_dicts(ws)
    if reason:
        return {"mesh_ok": False, "fatal": [f"case dicts rejected: {reason}"],
                "skew_faces": 0, "skew_fraction": 0.0}
    _reg = f" -region {region}" if region else ""
    cmd = f"source {bashrc} >/dev/null 2>&1 && checkMesh -constant{_reg}"
    import subprocess

    from meshpipeline.engines.watched_step import run_captured, stop_words
    try:
        # INT-tmp48: checkMesh runs to its end while its log moves (one section after another); no clock stops it
        proc = run_captured(["bash", "-lc", cmd], CHECK_KIND, log_path=ws / f"log.checkMesh{region and '.' + region}",
                            cwd=ws, env=_foam_env(), plain=CHECK_PLAIN, poll_s=FOAM_POLL_S)
    except subprocess.TimeoutExpired as exc:
        # #31: A BUILT MESH IS NEVER DROPPED BECAUSE ITS CHECK WAS STOPPED - the check is unmeasured, said plainly, and the
        # mesh stands as sound with a check missed (no fatal defect was read), never thrown away
        words = stop_words(exc, then="so the mesh is kept unmeasured by that check")
        facts = getattr(getattr(exc, "record", None), "facts", lambda **_k: None)(
            then="so the mesh is kept unmeasured by that check")
        return {"mesh_ok": False, "fatal": [], "failed_checks": 1, "check_unmeasured": True,
                "failed_check_names": ["the mesh check did not finish"], "check_words": words,
                **({"check_watch": facts} if facts else {}), "skew_faces": 0, "skew_fraction": 0.0}
    out = proc.stdout + proc.stderr
    q: dict = {"mesh_ok": "Mesh OK" in out}
    for k, pat in _CM.items():
        m = pat.search(out)
        if m:
            v = m.group(1)
            q[k] = float(v) if any(c in v for c in ".eE") else int(v)
    q["fatal"] = fatal_defects(out)
    # how many of checkMesh's checks failed (route A is delivered only with none, LAD-cfd-17)
    mf = re.search(r"Failed\s+(\d+)\s+mesh\s+checks", out)
    q["failed_checks"] = int(mf.group(1)) if mf else 0
    # ...and which, in checkMesh's own words (its "***" lines, the number stripped off)
    names = []
    for line in out.splitlines():
        t = line.strip()
        if t.startswith("***"):
            w = re.split(r"[,:=]", t.lstrip("*").strip(), maxsplit=1)[0].strip()
            if w and w not in names:
                names.append(w[:80])
    if names:
        q["failed_check_names"] = names[:8]
    # faces past checkMesh's 70-degree line: a warning to checkMesh, a corrector to the solver (LAD-cfd-17 weighs it)
    ms = re.search(r"Number of severely non-orthogonal \(> 70 degrees\) faces:\s*(\d+)", out)
    q["severe_non_ortho_faces"] = int(ms.group(1)) if ms else 0
    # skewness LOCALIZATION: fraction of faces flagged skewed. A production external-aero mesh has
    # a few skewed faces at the wing-body junction (a known limit of octree-hex+prism meshers) and
    # is fully solvable; this fraction - not the single worst value - is the honest quality signal.
    q.setdefault("skew_faces", 0)
    q["skew_fraction"] = (q["skew_faces"] / q["faces"]) if q.get("faces") else 0.0
    mr = re.search(r"Number of regions:\s*(\d+)", out)
    if mr:
        # Region count is INFORMATION, not a hard gate. A disconnected region is a defect
        # for single-region flow, but LEGITIMATE for multi-region simulations (conjugate
        # heat transfer = solid + fluid regions by design). Whether 2+ regions is wrong
        # depends on the user's request - that's the reviewer's judgment, not a blind gate.
        # The fatal gate stays reserved for universally-invalid defects.
        q["regions"] = int(mr.group(1))
    mb = re.search(r"Overall domain bounding box \(([-\d.eE+\s]+?)\)\s*\(([-\d.eE+\s]+?)\)", out)
    if mb:
        try:
            mn = [float(x) for x in mb.group(1).split()]
            mx = [float(x) for x in mb.group(2).split()]
            if len(mn) == 3 and len(mx) == 3:
                q["bounds"] = mn + mx  # [xmin,ymin,zmin,xmax,ymax,zmax] of the ACTUAL mesh
        except Exception:
            pass
    return q


def export_volume_vtk(workspace, *, bashrc: str = _DEFAULT_BASHRC) -> str | None:
    """The volume view (VTK) of the case's polyMesh. INT-tmp48: watched, never clocked; a stopped export is logged and
    the mesh stands (an export never loses a mesh)."""
    ws = Path(workspace)
    reason = scan_case_dicts(ws)
    if reason:
        logger.warning("export_volume_vtk: %s", reason)
        return None
    cmd = f"source {bashrc} >/dev/null 2>&1 && foamToVTK -constant -noFaceZones"
    from meshpipeline.engines.watched_step import run_captured
    try:
        run_captured(["bash", "-lc", cmd], "export", log_path=ws / "log.foamToVTK", cwd=ws, env=_foam_env(),
                     plain="writing of the mesh view", poll_s=FOAM_POLL_S)
    except Exception:
        logger.exception("export_volume_vtk: foamToVTK failed")
        return None
    hits = sorted(ws.glob("VTK/**/internal.vtu"))
    return str(hits[0].relative_to(ws)) if hits else None


_DECOMPOSE_DICT = ("FoamFile {{ version 2.0; format ascii; class dictionary; object decomposeParDict; }}\n"
                   "numberOfSubdomains {n}; method scotch;\n")


def snappy_on_ranks(case: Path, foam, *, bashrc: str, ranks: int, kind: str = "", plain: str = "") -> int:
    """snappyHexMesh -overwrite in `case` on `ranks` MPI ranks - decomposePar (scotch), mpirun, reconstructParMesh
    -constant, as the snappy engine runs it (engines/snappy/native) - its polyMesh replaced by the joined one; serial on
    fewer than two ranks. `foam(case, cmd, log, bashrc=)` runs one command (INT-tmp48: watched, never clocked; `kind`
    and `plain` name snappy's step for its watch when it is not the layers). Returns the exit code of the step that
    stopped, 0 when all ran. The processor folders are removed either way."""
    import shutil
    snappy_kw = {k: v for k, v in (("kind", kind), ("plain", plain)) if v}
    try:
        if ranks < 2:
            return int(foam(case, "snappyHexMesh -overwrite", "log.snappyHexMesh", bashrc=bashrc, **snappy_kw))
        (case / "system" / "decomposeParDict").write_text(_DECOMPOSE_DICT.format(n=int(ranks)))
        for pd in case.glob("processor*"):
            shutil.rmtree(pd, ignore_errors=True)
        rc = foam(case, "decomposePar -force", "log.decomposePar", bashrc=bashrc)
        if rc == 0:
            rc = foam(case, f"mpirun --allow-run-as-root --oversubscribe -np {int(ranks)} snappyHexMesh -overwrite "
                            "-parallel", "log.snappyHexMesh", bashrc=bashrc, **snappy_kw)
        if rc == 0:
            shutil.rmtree(case / "constant" / "polyMesh", ignore_errors=True)
            rc = foam(case, "reconstructParMesh -constant -mergeTol 1e-6", "log.reconstructParMesh", bashrc=bashrc)
        return int(rc)
    finally:
        for pd in case.glob("processor*"):
            shutil.rmtree(pd, ignore_errors=True)
