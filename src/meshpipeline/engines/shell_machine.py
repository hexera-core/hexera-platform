# Responsibility: Run a shell, surface or mixed run on the mesh machine instead of the worker: the run's own process,
# started there through the gmsh engine's native path, its files back in the workspace as if it had run here.
# Owns: the job file the worker writes (SHELL_JOB_FILE), the dispatch through the mesh executor and its fall back to
# this machine, and the mesh machine's side (run_job: the run's process, under the same two stops).
# Boundaries: decides nothing about the mesh and reads none of its files: the run's own process writes them, and the
# caller reads them as before. The exchange itself (upload, the remote job, the beacon, the way home) is the mesh
# executor's (contracts/mesh_execution); the steps and frames on the way are engines/shell_progress's and
# runtime/mesh_runner's.
# Collaborates with: engines/fea_driver.shell_pass, engines/surface_run.surface_pass (call `run` in place of
# shell_adapter.run_following), engines/gmsh/gmsh_runner._run_gmsh_local (calls `run_job` on the mesh machine).
"""THE SHELL RUN ON THE MESH MACHINE.

A shell run used to be a process of the worker's own: four cores shared with the worker itself. Now the worker
writes what it would have started (the module, its arguments, its two stops) as SHELL_JOB_FILE in the workspace and
hands the workspace to the mesh executor as the gmsh engine - the same road the solid FEA mesh takes - and the mesh
machine (the Cloud Run mesh job, 8 CPUs) starts that same process there, under the same stops, through the same
shell_adapter.run_following. The workspace comes home with every file the run wrote; the caller reads them as it
always did.

When the mesh machine cannot be reached - no executor, a run never started, a result never collected - the run is
made here, as before, and the user is told so in plain words.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)

#: what the worker asks the mesh machine to run (module, arguments, stops); its presence makes a gmsh native run a
#: shell job (engines/gmsh/gmsh_runner._run_gmsh_local)
SHELL_JOB_FILE = "shell_job.json"
#: the runs that may be started this way - nothing else is ever run from a job file
MODULES = frozenset({"meshpipeline.engines.shell_run", "meshpipeline.engines.surface_run",
                     "meshpipeline.engines.mixed_run"})
#: off: every shell run on the worker, as before
REMOTE = True
#: the workspace in a job's arguments, written for the machine it runs on
WS_MARK = "@ws"
#: the native run's timeout past the run's own hard cap: the writing of its files after the mesh
JOB_MARGIN_S = 300
#: what the mesh machine takes off the run's stops for the time the trip there took, at most
SPENT_MAX_S = 900.0


def _mesh_machine_ready() -> bool:
    from meshpipeline.contracts import mesh_execution as ME

    return REMOTE and ME.mesh_executor_bound()


def machine_words() -> str | None:
    """Where the next shell run meshes, in the user's words: the mesh machine's ("Meshing on the standard
    machine"); None when it meshes here (shell_progress.machine_words says so then)."""
    if not _mesh_machine_ready():
        return None
    from meshpipeline.engines import shell_ai_fix as SAF

    if SAF.enabled():
        return None         # AILOOP-11: shell and surface runs are made here while the AI fix loop is on
    from meshpipeline.contracts import narration as N

    return N.machine_words(_decision())


def _decision() -> dict:
    """The machine a shell run is sent to: the Cloud Run mesh job (a shell mesh's memory is small beside it)."""
    from meshpipeline.contracts import mesh_machine as MM

    d = MM.choose(process_gib=2.0, workspace_gib=1.0, why="shell")
    d["words"] = "A shell mesh runs on the Cloud Run mesh job: it needs little memory, and the worker keeps its own cores."
    return d


def _job_args(argv: list[str], ws: Path) -> list[str]:
    """The run's arguments for the machine it runs on: the workspace and the files in it as WS_MARK paths."""
    root = ws.resolve()
    out: list[str] = []
    for a in argv:
        try:
            p = Path(a).resolve()
        except (OSError, ValueError):
            out.append(a)
            continue
        if p == root:
            out.append(WS_MARK)
        elif root in p.parents and Path(a).is_absolute():
            out.append(f"{WS_MARK}/{p.relative_to(root).as_posix()}")
        else:
            out.append(a)
    return out


def run(argv: list[str], *, base_s: float, cap_s: float, folder: Path | str, env: dict | None = None):
    """shell_adapter.run_following's place in the worker: the run `argv` ([python, -m, module, args...]) made on the
    mesh machine when one is bound, else here. Returns (CompletedProcess, the seconds it was allowed); raises
    subprocess.TimeoutExpired when the run was stopped at its stop - as run_following does."""
    from meshpipeline.engines.gmsh import shell_adapter as sa

    ws = Path(folder)
    from meshpipeline.engines import shell_ai_fix as SAF

    ai_argv = SAF.placed(argv)
    if ai_argv is not None:
        # AILOOP-11: the AI fix loop is on - the run is made here (the mesh job holds no model key), started through
        # the entry that installs the model router, its outer stop moved out by the loop's own room (the shell mesh
        # keeps the very stops it had; the loop's time is counted apart)
        room = SAF.room_s()
        SAF.stamp_end(ws, time.time() + max(float(base_s), float(cap_s)) + room)
        return sa.run_following(ai_argv, base_s=base_s, cap_s=cap_s, folder=ws, env=env, after_s=room)
    if not _mesh_machine_ready() or len(argv) < 3 or argv[1] != "-m" or argv[2] not in MODULES:
        return sa.run_following(argv, base_s=base_s, cap_s=cap_s, folder=ws, env=env)
    result = _remote(argv, ws, base_s=base_s, cap_s=cap_s)
    from meshpipeline.contracts.mesh_execution import RC_INFRASTRUCTURE

    if (not isinstance(result, dict) or (result.get("rc") == RC_INFRASTRUCTURE and not result.get("timed_out"))
            or result.get("too_big_for_worker")):
        why = str((result or {}).get("log_tail") or "no result")[:300] if isinstance(result, dict) else "no result"
        logger.warning("shell run: the mesh machine did not run it (%s); it runs on this machine", why)
        _say_here()
        return sa.run_following(argv, base_s=base_s, cap_s=cap_s, folder=ws, env=env)
    if result.get("timed_out"):
        raise subprocess.TimeoutExpired(argv, float((result.get("shell_job") or {}).get("allowed_s") or cap_s))
    allowed = float((result.get("shell_job") or {}).get("allowed_s") or cap_s)
    return subprocess.CompletedProcess(argv, int(result.get("rc") or 0), "", str(result.get("log_tail") or "")), allowed


def _say_here() -> None:
    from meshpipeline.contracts import mesh_progress

    n = os.cpu_count() or 1
    mesh_progress.report({"key": "shell_local", "label": "shell_local",
                          "words": f"The mesh machine could not be reached, so it meshes on this machine "
                                   f"({n} core{'' if n == 1 else 's'})"})


def _remote(argv: list[str], ws: Path, *, base_s: float, cap_s: float) -> dict | None:
    """The run on the mesh machine, through the gmsh engine's native path; the workspace's machine decision is the
    shell's for the run and put back after it. None when it could not be sent at all."""
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.contracts.native_time import CLOUD_RUN_WALL_S
    from meshpipeline.engines.runtime import get_engine

    job = {"module": argv[2], "args": _job_args(argv[3:], ws), "base_s": float(base_s), "cap_s": float(cap_s),
           "sent_at": time.time()}
    machine_file = ws / MM.MACHINE_FILE
    before = machine_file.read_bytes() if machine_file.exists() else None
    try:
        (ws / SHELL_JOB_FILE).write_text(json.dumps(job, indent=1))
        MM.write(ws, _decision())
        timeout = int(min(float(cap_s) + JOB_MARGIN_S, CLOUD_RUN_WALL_S))
        return get_engine("gmsh").run_cartesian_mesh(ws, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - then it runs here, as before
        logger.warning("shell run: not sent to the mesh machine (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None
    finally:
        # (never left for a later native run of this workspace: a solid pass would take it for a shell job)
        (ws / SHELL_JOB_FILE).unlink(missing_ok=True)
        if before is None:
            machine_file.unlink(missing_ok=True)
        else:
            machine_file.write_bytes(before)


# # the mesh machine's side

def is_job(workspace) -> bool:
    return (Path(workspace) / SHELL_JOB_FILE).is_file()


def read_job(workspace) -> dict:
    """The job in `workspace`, checked: a run of MODULES, its arguments strings; ValueError when it is not one."""
    job = json.loads((Path(workspace) / SHELL_JOB_FILE).read_text())
    if not isinstance(job, dict) or job.get("module") not in MODULES:
        raise ValueError("a shell job names a run that is not a shell, surface or mixed run")
    args = job.get("args")
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ValueError("a shell job's arguments are not a list of strings")
    return job


def _expanded(args: list[str], ws: Path) -> list[str]:
    out = []
    for a in args:
        if a == WS_MARK:
            out.append(str(ws))
        elif a.startswith(WS_MARK + "/"):
            rel = a[len(WS_MARK) + 1:]
            if ".." in Path(rel).parts:
                raise ValueError("a shell job's path leaves its workspace")
            out.append(str(ws / rel))
        else:
            out.append(a)
    return out


def run_job(workspace, *, timeout: int) -> dict:
    """ON THE MESH MACHINE: the shell job in `workspace` (SHELL_JOB_FILE), run as the worker would have run it -
    its own process through shell_adapter.run_following, under its two stops less the time the trip here took, never
    past `timeout`. A native result: rc the run's exit code; timed_out when it was stopped at its stop."""
    from meshpipeline.engines.gmsh import shell_adapter as sa

    ws = Path(workspace)
    try:
        job = read_job(ws)
        argv = [sys.executable, "-m", job["module"], *_expanded(job["args"], ws)]
    except (OSError, ValueError) as exc:
        return {"rc": 2, "timed_out": False, "log_tail": f"[SHELL_JOB] unreadable: {exc}"}
    finally:
        (ws / SHELL_JOB_FILE).unlink(missing_ok=True)
    spent = min(SPENT_MAX_S, max(0.0, time.time() - float(job.get("sent_at") or time.time())))
    base = max(60.0, float(job.get("base_s") or 0.0) - spent)
    cap = min(max(base, float(job.get("cap_s") or 0.0) - spent), max(60.0, float(timeout) - JOB_MARGIN_S / 2))
    base = min(base, cap)
    t0 = time.monotonic()
    try:
        # (this machine's environment forwarded whole, as the worker forwards its own: fea_driver.shell_env)
        from meshpipeline.engines.fea_driver import shell_env

        proc, allowed = sa.run_following(argv, base_s=base, cap_s=cap, folder=ws, env=shell_env())
    except subprocess.TimeoutExpired as exc:
        return {"rc": -1, "timed_out": True, "log_tail": f"[SHELL_JOB] stopped at its stop ({exc.timeout:.0f} s)",
                "shell_job": {"module": job["module"], "allowed_s": float(exc.timeout or cap),
                              "seconds": round(time.monotonic() - t0, 1), "cores": os.cpu_count()}}
    tail = ((proc.stdout or "") + "\n" + (proc.stderr or ""))[-2000:]
    return {"rc": int(proc.returncode), "timed_out": False, "log_tail": tail,
            "shell_job": {"module": job["module"], "allowed_s": float(allowed),
                          "seconds": round(time.monotonic() - t0, 1), "cores": os.cpu_count()}}


__all__ = ["JOB_MARGIN_S", "MODULES", "REMOTE", "SHELL_JOB_FILE", "is_job", "machine_words", "read_job", "run",
           "run_job"]
