# Responsibility: ONE pass of the product's own FEA mesh on a CAD file, outside a job: does Hexera mesh it?
# Owns: `plan`, `run` (the pass and its pass/fail rule), `passes`, CHECK_VERSION.
# Boundaries: no database, no model (`ai=None`: the rules' own plan), no Cloud Run, no lever ladder. It stages, plans
#             and runs the gmsh FEA adapter in child processes and reads the workspace's quality.json; it judges
#             nothing beyond "the product's first pass accepted the mesh".
# Collaborates with: engines/fea_driver.py (stage -> measure -> assembly -> plan), engines/gmsh/driver.py (the
#                    adapter run), cad/repair_v4/verdict/product_member.py (the CRS panel member that runs this in
#                    a worker), devtools/validation/product_mesh_probe.py (the command-line probe).
"""Mesh a CAD file with the PRODUCT's own FEA pass (plan + gmsh FEA adapter) and say whether the product would accept
the mesh.

One pass of what a customer run does (`engines/fea_driver.drive`), without the database, the LLM (`ai=None`), Cloud
Run or the lever ladder's later passes / fTetWild: stage at metre scale -> closed shells as solids -> measure ->
assembly prepared (several bodies) -> `choose_plan` -> `write_plan` -> `python -m meshpipeline.engines.gmsh.driver <ws>`
(the FEA adapter: HXT, Delaunay refill, millimetre retry, order 2) -> the workspace's quality.json.

So it is a LOWER bound on the product: a file that passes here passes the product's first pass; one that fails may
still pass on a later rung. PASS = the adapter exited 0, wrote quality.json, reported no `fatal`, and did not call the
mesh invalid. Unlike the repair panel's `gmsh_prod` member (at most 24 walls sized, no retries, min SICN >= 0.01), it
sizes every wall and accepts any valid mesh - which is what a customer meshing with Hexera gets.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

#: bump when the pass or its pass rule changes, so a cached CRS verdict made by an older pass is not reused
CHECK_VERSION = 1
#: the unit of the STEP files CRS judges (its workspaces and their exports are millimetres), in metres
DEFAULT_TO_METRES = 1e-3
QUALITY_KEYS = ("min_sicn", "fatal", "valid", "elements", "fea_algorithm3d", "min_sicn_curved", "notes")


def plan(src: Path, ws: Path, to_metres: float, threads: int | None = None) -> dict:
    """Stage `src` into workspace `ws` and write the rules' own plan there, as the product's first pass does.
    `threads` (when given) caps the plan's mesher threads; None leaves the product's own choice (every core)."""
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines.fea_plan_options import stage_file

    stage_file(src, ws, to_metres=to_metres)
    FD.solids_from_shells(ws)
    record, surface, diag_m = FD.measure_staged(ws)
    if int(record.get("bodies") or 1) > 1:
        record = FD.prepare_assembly(ws, record, surface, connection="bonded", source_path=str(src))
    p = FD.choose_plan(record, surface, diag_m, ai=None)
    if threads:
        p.setdefault("mesh", {})["threads"] = int(threads)
    FD.write_plan(ws, p)
    return {"bodies": int(record.get("bodies") or 1), "diag_m": diag_m}


def passes(rc: int | None, quality: dict) -> bool:
    """The product's acceptance of one pass: exit 0, a quality record, no fatal finding, not called invalid."""
    return rc == 0 and bool(quality) and not quality.get("fatal") and quality.get("valid", True) is not False


def _run_child(cmd: list[str], timeout_s: float) -> tuple[int | None, str, str, bool]:
    """(returncode, stdout, stderr, timed_out) of `cmd` in its OWN process group, killed whole at `timeout_s` so the
    adapter's helper processes never outlive the check."""
    # the children inherit this process's settings; no model is asked from them (`plan` passes `ai=None`, and the
    # adapter meshes the written plan)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True)
    try:
        out, err = proc.communicate(timeout=max(1.0, timeout_s))
        return proc.returncode, out or "", err or "", False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        out, err = proc.communicate()
        return None, out or "", err or "", True


def run(src: Path, *, to_metres: float = DEFAULT_TO_METRES, timeout_s: float = 1800.0, keep: bool = False,
        python: str | None = None, threads: int | None = None) -> dict:
    """One product pass on `src` within `timeout_s` (planning and meshing together). A record, never raises:
    `status` is `pass`, `fail` (the adapter ran and the product would not accept the mesh), `plan_failed` (staging or
    planning failed), `timeout` (the pass did not finish inside `timeout_s`) or `crashed` (the adapter was killed by a
    signal: `signal` says which). `seconds`, `quality` (the record's keys in QUALITY_KEYS), `rc`, `stderr_tail`."""
    t0 = time.monotonic()
    exe = python or sys.executable
    ws = Path(tempfile.mkdtemp(prefix="prodmesh_"))
    out: dict[str, Any] = {"file": str(src), "workspace": str(ws) if keep else None, "check_version": CHECK_VERSION}

    def done(status: str, **extra: Any) -> dict:
        return {**out, **extra, "status": status, "seconds": round(time.monotonic() - t0, 1)}

    try:
        rc, stdout, stderr, late = _run_child(
            [exe, "-m", "meshpipeline.engines.product_mesh_check", "--plan-only", str(src), str(ws), str(to_metres)]
            + ([str(int(threads))] if threads else []),
            timeout_s)
        if late:
            return done("timeout", stage="plan")
        if rc != 0:
            return done("plan_failed", rc=rc, error=(stderr or "")[-600:])
        try:
            out.update(json.loads(stdout.strip().splitlines()[-1]))
        except (ValueError, IndexError):
            return done("plan_failed", rc=rc, error=f"unreadable plan record: {(stdout or '')[-200:]}")
        left = timeout_s - (time.monotonic() - t0)
        if left < 1.0:
            return done("timeout", stage="plan")
        rc, _stdout, stderr, late = _run_child([exe, "-m", "meshpipeline.engines.gmsh.driver", str(ws)], left)
        if late:
            return done("timeout", stage="mesh")
        out["rc"] = rc
        out["stderr_tail"] = (stderr or "")[-400:]
        q = ws / "quality.json"
        try:
            quality = json.loads(q.read_text()) if q.is_file() else {}
        except ValueError:
            quality = {}
        out["quality"] = {k: quality.get(k) for k in QUALITY_KEYS if k in quality}
        if isinstance(rc, int) and rc < 0 and not quality:
            return done("crashed", signal=-rc)
        return done("pass" if passes(rc, quality) else "fail")
    finally:
        if not keep:
            shutil.rmtree(ws, ignore_errors=True)


def main(argv: list[str]) -> int:
    """`--plan-only SRC WS TO_METRES`: the planning child (`run` starts it), printing its record as the last line."""
    if argv and argv[0] == "--plan-only":
        src, ws, scale = Path(argv[1]), Path(argv[2]), float(argv[3])
        threads = int(argv[4]) if len(argv) > 4 else None
        print(json.dumps(plan(src, ws, scale, threads), default=str))
        return 0
    print("usage: python -m meshpipeline.engines.product_mesh_check --plan-only SRC WS TO_METRES [THREADS]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
