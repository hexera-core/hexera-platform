# Responsibility: Map an engine name to the callable that runs it in-process.
# Boundaries: dispatch only; every runner it names owns its own native lifecycle.
# Collaborates with: the seven engine runners and adapters/mesh_execution/local.py.
from __future__ import annotations

from typing import Any

# OpenFOAM engines carry LLM-authored dicts that must be scanned before executing; the
# scan is engine-owned (each bundle carries its own foam_exec clone). gmsh/vmtk author no
# such dicts.
_OPENFOAM_ENGINES = frozenset({"bodyfit", "cfmesh", "snappy", "snappy_multiregion"})


def engine_runners() -> dict:
    from meshpipeline.engines.bodyfit.runner import _run_bodyfit_local
    from meshpipeline.engines.cfmesh.native import _run_cartesian_mesh_local
    from meshpipeline.engines.gmsh.gmsh_runner import _run_gmsh_local
    from meshpipeline.engines.netgen.runner import _run_netgen_local
    from meshpipeline.engines.snapgrid.runner import _run_snapgrid_local
    from meshpipeline.engines.snappy.snappy_runner import _run_snappy_local
    from meshpipeline.engines.snappy_multiregion.multiregion_runner import _run_snappy_multiregion_local
    from meshpipeline.engines.vmtk.vmtk_runner import _run_vmtk_local
    return {
        "bodyfit":            _run_bodyfit_local,
        "cfmesh":             _run_cartesian_mesh_local,
        "snappy":             _run_snappy_local,
        "snappy_multiregion": _run_snappy_multiregion_local,
        "snapgrid":           _run_snapgrid_local,
        "gmsh":               _run_gmsh_local,
        "vmtk":               _run_vmtk_local,
        "netgen":             _run_netgen_local,
    }


def _run_stamped(runner, workspace: Any, *, engine: str, bashrc: str, timeout: int) -> Any:
    """Run `runner` pinned to the determinism settings (engines/determinism.py) and stamp the
    result: the case's hashes before the run, the threads/ranks/seeds/versions it ran with, and
    every time a clock changed a decision. The stamp rides home beside the mesh (STAMP_FILE) and
    in the result (`reproducibility`). A stamp that cannot be made never fails a run.

    `timeout` is the run's GUARD (contracts/work_limits, TIME-2): a run stopped by it is a guard
    trip, recorded in the stamp, and the attempt ends as an infrastructure failure (TIME-3)."""
    import logging
    import time

    from meshpipeline.engines import determinism as det

    log = logging.getLogger(__name__)
    started = time.monotonic()
    try:
        hashes = det.workspace_hashes(workspace)
    except Exception:  # noqa: BLE001 - the stamp is a record, never a prerequisite
        log.warning("reproducibility: could not hash the case", exc_info=True)
        hashes = {}
    det.pin_process_environment(engine)
    with det.recording() as rec:
        out = runner(workspace, bashrc=bashrc, timeout=int(timeout))
        # (a run that handed back the mesh it kept when its time stopped it - TIME-tmp1, the kept pass - is no trip: its
        # mesh is judged as built)
        if isinstance(out, dict) and out.get("timed_out") and not out.get("kept_pass") and not rec.guard_trips:
            # the runner did not say which of its steps hit the guard: the run itself did
            det.note_guard_trip(engine, guard_s=float(timeout))
        try:
            foam = ""
            if engine in _OPENFOAM_ENGINES or engine == "snapgrid":
                from meshpipeline.engines.snappy.native import _foam_version
                foam = _foam_version(bashrc)
            stamp = det.stamp(engine, record=rec, hashes=hashes, foam_version=foam,
                              started=started)
            det.write_stamp(workspace, stamp)
            if isinstance(out, dict):
                out["reproducibility"] = stamp
        except Exception:  # noqa: BLE001
            log.warning("reproducibility: could not stamp the run", exc_info=True)
    return out


def run_engine_local(workspace: Any, *, engine: str, timeout: int) -> dict:
    from importlib import import_module

    runners = engine_runners()
    if engine not in runners:
        return {"rc": -4, "timed_out": False,
                "log_tail": f"[DISPATCH] unknown engine {engine!r} - known: {sorted(runners)}. "
                            "The mesh image is likely stale; redeploy it."}
    reason = (import_module(f"meshpipeline.engines.{engine}.foam_exec").scan_case_dicts(workspace)
              if engine in _OPENFOAM_ENGINES else None)
    if reason:
        return {"rc": -2, "timed_out": False, "log_tail": f"REJECTED: {reason}"}
    # a previous pass's record of files kept in the bucket, and its stand-ins, describe a mesh this
    # run replaces (engines/bucket_files, RUN-7)
    from meshpipeline.engines.bucket_files import clear
    from meshpipeline.engines.cfmesh.foam_exec import _DEFAULT_BASHRC  # identical across the clones
    clear(workspace)
    import time
    started = time.monotonic()
    out = _run_stamped(runners[engine], workspace, engine=engine, bashrc=_DEFAULT_BASHRC,
                       timeout=int(timeout))
    # A FLOW MESH FOR EVERY SOLVER (engines/cfd_exports.py): the OpenFOAM case as one zip, a Fluent mesh
    # and an EnSight case, written here where OpenFOAM's converters are - the user picks at download.
    # Inside what is left of the run's wall; a run that built nothing only loses a previous pass's files.
    from meshpipeline.engines.cfd_exports import after_run as cfd_exports
    # THE STEPS AFTER THE MESHER, TIMED: a tube bank's run spent 12.8 minutes between its exports and
    # the driver's verdict with nothing logged (CFD board, 20 Nov) - each step's seconds now ride home
    _t_mesh = time.monotonic()
    exports = cfd_exports(workspace, engine=engine, result=out, bashrc=_DEFAULT_BASHRC,
                          left_s=float(timeout) - (time.monotonic() - started))
    _stamps = {"mesher_s": round(_t_mesh - started, 1),
               "exports_s": round(time.monotonic() - _t_mesh, 1)}
    if exports and isinstance(out, dict):
        out["cfd_exports"] = exports
    _t_scope = time.monotonic()
    # WHAT RIDES HOME (engines/return_scope.py): the workspace is archived and extracted under a
    # size ceiling after this; scratch and, when it would not fit, the optional volume export stay
    # behind - a built mesh is never lost on the way back for a file the delivery can do without
    try:
        from meshpipeline.engines.return_scope import scope_return
        scope = scope_return(workspace)
    except Exception:  # noqa: BLE001 - trimming is an economy, never a reason to fail a run
        import logging
        logging.getLogger(__name__).warning("return scope failed; the workspace goes as it is",
                                            exc_info=True)
        scope = None
    if scope and isinstance(out, dict):
        out["return_scope"] = scope
    if isinstance(out, dict):
        # WHAT IS SENT HOME, MEASURED: the worker sizes the bounded extraction of an FEA mesh by these
        # bytes (adapters/mesh_execution/cloud_run_client.result_extraction_limits), so a valid FEA
        # mesh is never lost on the way back for being bigger than a flow mesh's per-cell guess
        try:
            out["returned_bytes"] = returned_bytes(workspace)
        except Exception:  # noqa: BLE001 - a measurement, never a reason to fail a run
            pass
        _stamps["return_scope_s"] = round(time.monotonic() - _t_scope, 1)
        out["post_mesh_s"] = _stamps
        import logging
        logging.getLogger(__name__).info("%s: after the mesher (s): %s", engine, _stamps)
    return out


def returned_bytes(workspace: Any) -> dict:
    """{raw, largest, fea}: the workspace's total file bytes, its largest file and whether it is an
    FEA plan's workspace - measured on the mesher just before the workspace is archived."""
    from pathlib import Path
    ws = Path(workspace)
    raw = largest = 0
    for f in ws.rglob("*"):
        if f.is_file() and not f.is_symlink():
            n = f.stat().st_size
            raw += n
            largest = max(largest, n)
    return {"raw": int(raw), "largest": int(largest), "fea": (ws / "fea_plan.json").exists()}
