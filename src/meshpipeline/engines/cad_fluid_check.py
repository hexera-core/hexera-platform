# Responsibility: Build the fluid from the part's own CAD faces beside every internal run, whichever engine meshes it, so the verdict can hold the staged wall to it (VER-25).
# Owns: the cross-check's job from the shared staging record, its background process and its time cap.
# Boundaries: the fluid build itself is engines/bodyfit/fluid_solid (INS-50), run as its own process; the verdict row is engines/verdict_limits.wall_matches_row, fed by engines/workspace_facts.fluid_volumes through engines/manifest.
# Collaborates with: engines/snappy/drivers.py, engines/cfmesh/cfmesh_runner.py (start it once their staging is done).
from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

#: VER-25: the cross-check's time cap (seconds). On the CFD board's internal parts the build took 1.7 s at the median
#: and 36 s at the 95th percentile; one not built in the cap gives no row, and the run never waits for it
CROSS_CHECK_CAP_S = 60.0
CHECK_LOG = "log.cad_fluid_check"


def _tris(p) -> np.ndarray:
    from meshpipeline.cad.stl_io import read_stl_triangles
    return np.asarray(read_stl_triangles(Path(p)), float).reshape(-1, 3, 3)


def _abs(ws: Path, p) -> Path:
    q = Path(p)
    return q if q.is_absolute() else ws / q


def check_job(ws, t: dict, *, cad_path, to_metres: float, fluid_domain: bool = False) -> dict | None:
    """INS-50's job from the shared staging record `t` (its openings, their lids, its interior point) and the CAD file,
    with the staged inside's volume (the staged wall, its folded plugs and its lids, closed). None when the staged wall
    does not bound the fluid (it is a hollow part's metal skin: no staged inside to hold it to) or has no openings."""
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit.internal import closed_volume, lid_frame
    ws = Path(ws)
    stls = dict(t.get("stls") or {})
    openings = dict(t.get("openings") or {})
    if not t.get("wall_bounds_fluid") or not openings or not stls:
        return None
    ports: list[dict] = []
    for name, o in openings.items():
        lid = _tris(_abs(ws, stls[name])) if name in stls else np.zeros((0, 3, 3))
        c, n, a = lid_frame(lid, t.get("interior_point"))
        if o.get("normal"):
            n = [float(v) for v in o["normal"]]
        ports.append({"name": name, "role": "inlet" if not ports else "outlet",
                      "centroid": c if c is not None else [float(v) for v in o["centroid"]], "normal": n,
                      "area": a or float(o.get("area") or 0.0), "kind": o.get("kind"), "rim": FS.rim_of(lid).tolist()})
    parts = [_tris(_abs(ws, p)) for p in stls.values()]
    parts += [_tris(_abs(ws, p)) for p in (t.get("folded_stls") or {}).values()]
    allt = np.concatenate([p for p in parts if len(p)]) if any(len(p) for p in parts) else np.zeros((0, 3, 3))
    if not len(allt):
        return None
    return {"cad": str(cad_path), "scale": float(to_metres), "ports": ports, "fluid_domain": bool(fluid_domain),
            "interior_point": t.get("interior_point"), "staged_volume_m3": closed_volume(allt), "parallel": False,
            "max_faces": 6000}


def start(ws, t: dict, *, cad_path, to_metres, fluid_domain: bool = False,
          cap_s: float = CROSS_CHECK_CAP_S) -> subprocess.Popen | None:
    """VER-25: the fluid from the part's own faces built in the background beside the run (its record where the manifest
    reads it, workspace_facts.CAD_FLUID_RECORD), stopped at `cap_s`. Never raises and never waits: None when it does not
    apply (no CAD, no metre factor, no staged inside, a record already there) or could not start."""
    try:
        from meshpipeline.contracts.intake_formats import is_cad
        from meshpipeline.engines.bodyfit import fluid_solid as FS
        from meshpipeline.engines.workspace_facts import CAD_FLUID_RECORD
        ws = Path(ws)
        if not cad_path or not Path(cad_path).exists() or not is_cad(Path(cad_path)) or not to_metres:
            return None
        if (ws / CAD_FLUID_RECORD).exists():
            return None
        job = check_job(ws, t, cad_path=cad_path, to_metres=float(to_metres), fluid_domain=fluid_domain)
        if job is None:
            return None
        (ws / FS.JOB_FILE).write_text(json.dumps(job, default=float))
        import os

        import meshpipeline
        from meshpipeline.sandbox.safe_exec import scrubbed_subprocess_env
        root = str(Path(meshpipeline.__file__).resolve().parents[1])     # this code, not another copy on the path
        # this process's own import path after it (as fea_plan_options does), never a raw environment read
        env = scrubbed_subprocess_env({"PYTHONPATH": os.pathsep.join(dict.fromkeys([root] + [p for p in sys.path if p]))})
        with (ws / CHECK_LOG).open("w") as fh:
            proc = subprocess.Popen([sys.executable, "-u", "-m", "meshpipeline.engines.bodyfit.fluid_solid", str(ws)],
                                    cwd=str(ws), env=env, stdout=fh, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL)
        timer = threading.Timer(float(cap_s), _stop, args=(proc,))
        timer.daemon = True
        timer.start()
        return proc
    except Exception:  # noqa: BLE001 - a cross-check that cannot start gives no row, never a failed run
        logger.debug("cad fluid cross-check: not started", exc_info=True)
        return None


#: INS-54 (VER-25 before meshing): what the stage says while the run waits for the check (up to the cap)
CHECKING_WORDS = "Checking the fluid against your part's own faces (up to a minute)."


def check_now(ws, t: dict, *, cad_path, to_metres, fluid_domain: bool = False,
              cap_s: float = CROSS_CHECK_CAP_S) -> dict | None:
    """VER-25 BEFORE MESHING: the cross-check run and waited for, up to `cap_s`. Its record (bodyfit_fluid.json) when
    the fluid from the part's own faces was built in time, else None - the run then carries on as before and the
    verdict row reports what the check found. Never raises."""
    import time as _time
    proc = start(ws, t, cad_path=cad_path, to_metres=to_metres, fluid_domain=fluid_domain, cap_s=cap_s)
    if proc is None:
        return None
    try:
        proc.wait(timeout=float(cap_s) + 5.0)
    except subprocess.TimeoutExpired:
        _stop(proc)
        return None
    _time.sleep(0.05)
    try:
        from meshpipeline.engines.workspace_facts import CAD_FLUID_RECORD
        rec = json.loads((Path(ws) / CAD_FLUID_RECORD).read_text())
        return rec if isinstance(rec, dict) else None
    except (OSError, ValueError):
        return None


def hold(ws, t: dict, *, cad_path, to_metres, fluid_domain: bool = False, intake_patches=None, input_kind: str = "",
         out_dir=None, cap_s: float = CROSS_CHECK_CAP_S) -> dict:
    """INS-54 with VER-25: the staged record `t`, held to the fluid built from the part's own faces before meshing. When
    that fluid was built (within the cap) and the staged inside's volume is off it by more than VER-25's band, the
    inside wrap (cad/alpha_wrap/inside_stage) builds the fluid wall from the part's own surface instead, and the
    check's record then holds the wrap's volume. Any other outcome returns `t` unchanged (the verdict row reports)."""
    rec = check_now(ws, t, cad_path=cad_path, to_metres=to_metres, fluid_domain=fluid_domain, cap_s=cap_s)
    if not rec or not rec.get("ok"):
        return t
    from meshpipeline.engines.verdict_limits import STAGED_FLUID_BAND
    c, s = float(rec.get("volume_m3") or 0.0), float(rec.get("staged_volume_m3") or 0.0)
    if c <= 0.0 or s <= 0.0 or abs(s - c) / c <= STAGED_FLUID_BAND:
        return t
    try:
        from meshpipeline.cad.alpha_wrap.inside_stage import stage_by_inside_wrap
        why = (f"the fluid staged from your part was {abs(s - c) / c * 100.0:.0f}% "
               f"{'larger' if s > c else 'smaller'} than the fluid built from its own CAD faces")
        out = Path(out_dir) if out_dir else Path(ws) / "_internal_stls"
        wrapped = stage_by_inside_wrap(ws, out, intake_patches=intake_patches or [], input_kind=input_kind, why=why)
    except Exception:  # noqa: BLE001 - the staged wall stands; VER-25's row reports the mismatch
        logger.info("cad fluid cross-check: the inside wrap did not replace the staged wall", exc_info=True)
        return t
    if wrapped is None:
        return t
    try:
        from meshpipeline.cad.alpha_wrap.inside_stage import read_report
        from meshpipeline.engines.workspace_facts import CAD_FLUID_RECORD
        vol = float((read_report(ws) or {}).get("volume_mm3") or 0.0) * 1e-9
        if vol > 0.0:
            rec["staged_volume_m3"] = vol
            rec["staged_by"] = "inside wrap (INS-54)"
            (Path(ws) / CAD_FLUID_RECORD).write_text(json.dumps(rec, indent=1, default=float))
    except Exception:  # noqa: BLE001 - the row then compares the old staging, as before
        logger.debug("cad fluid cross-check: record not updated", exc_info=True)
    return wrapped


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


__all__ = ["CHECKING_WORDS", "CHECK_LOG", "CROSS_CHECK_CAP_S", "check_job", "check_now", "hold", "start"]
