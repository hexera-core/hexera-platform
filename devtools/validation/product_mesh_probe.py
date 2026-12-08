#!/usr/bin/env python3
"""Mesh a CAD file with the PRODUCT's own FEA pass (plan + gmsh FEA adapter), locally, and say whether the product
would accept the mesh. EVAL ONLY.

    PYTHONPATH=src python devtools/validation/product_mesh_probe.py part.step [--mm] [--timeout 1800] [--json out.json]

One pass of what a customer run does (engines/fea_driver.drive), without the database, the LLM (`ai=None`: the
rules' own plan), Cloud Run or the lever ladder's passes 2-3 / fTetWild:
stage at metre scale -> closed shells as solids -> measure -> assembly prepared (several bodies) -> choose_plan ->
write_plan -> `python -m meshpipeline.engines.gmsh.driver <ws>` (the FEA adapter: HXT, Delaunay refill,
millimetre retry, order 2) -> the workspace's quality.json.

So it is a LOWER bound on the product: a file that passes here passes the product's first pass; one that fails may
still pass on a later rung. Why it exists (2026-12-05): the repair panel's gmsh_prod sizes at most 24 walls, runs
no retries and needs min SICN >= 0.01, while the product sizes every wall and accepts any valid mesh.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def plan(src: Path, ws: Path, to_metres: float) -> dict:
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines.fea_plan_options import stage_file

    stage_file(src, ws, to_metres=to_metres)
    FD.solids_from_shells(ws)
    record, surface, diag_m = FD.measure_staged(ws)
    if int(record.get("bodies") or 1) > 1:
        record = FD.prepare_assembly(ws, record, surface, connection="bonded", source_path=str(src))
    p = FD.choose_plan(record, surface, diag_m, ai=None)
    FD.write_plan(ws, p)
    return {"bodies": int(record.get("bodies") or 1), "diag_m": diag_m}


def probe(src: Path, *, to_metres: float, timeout_s: float, keep: bool = False) -> dict:
    t0 = time.monotonic()
    ws = Path(tempfile.mkdtemp(prefix="prodmesh_"))
    out: dict = {"file": str(src), "workspace": str(ws) if keep else None}
    try:
        planner = subprocess.run([sys.executable, __file__, "--plan-only", str(src), str(ws), str(to_metres)],
                                 capture_output=True, text=True, timeout=timeout_s)
        if planner.returncode != 0:
            return {**out, "status": "plan_failed", "error": (planner.stderr or "")[-600:],
                    "seconds": round(time.monotonic() - t0, 1)}
        out.update(json.loads(planner.stdout.strip().splitlines()[-1]))
        left = max(30.0, timeout_s - (time.monotonic() - t0))
        try:
            run = subprocess.run([sys.executable, "-m", "meshpipeline.engines.gmsh.driver", str(ws)],
                                 capture_output=True, text=True, timeout=left)
            out["rc"] = run.returncode
            out["stderr_tail"] = (run.stderr or "")[-400:]
        except subprocess.TimeoutExpired:
            return {**out, "status": "timeout", "seconds": round(time.monotonic() - t0, 1)}
        q = ws / "quality.json"
        quality = json.loads(q.read_text()) if q.is_file() else {}
        keys = ("min_sicn", "fatal", "valid", "elements", "fea_algorithm3d", "min_sicn_curved", "notes")
        out["quality"] = {k: quality.get(k) for k in keys if k in quality}
        fatal = quality.get("fatal")
        ok = out["rc"] == 0 and bool(quality) and not fatal and quality.get("valid", True) is not False
        out["status"] = "pass" if ok else "fail"
        out["seconds"] = round(time.monotonic() - t0, 1)
        return out
    except subprocess.TimeoutExpired:
        return {**out, "status": "timeout", "seconds": round(time.monotonic() - t0, 1)}
    finally:
        if not keep:
            subprocess.run(["rm", "-rf", str(ws)], check=False)


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--plan-only":
        src, ws, scale = Path(argv[1]), Path(argv[2]), float(argv[3])
        print(json.dumps(plan(src, ws, scale), default=str))
        return 0
    p = argparse.ArgumentParser()
    p.add_argument("src", type=Path)
    p.add_argument("--to-metres", type=float, default=1e-3, help="the file's unit in metres (1e-3: millimetres)")
    p.add_argument("--timeout", type=float, default=1800.0)
    p.add_argument("--keep", action="store_true")
    p.add_argument("--json", type=Path)
    a = p.parse_args(argv)
    os.environ.setdefault("FEA_AI", "off")
    r = probe(a.src, to_metres=a.to_metres, timeout_s=a.timeout, keep=a.keep)
    text = json.dumps(r, indent=1, default=str)
    if a.json:
        a.json.write_text(text)
    print(text)
    return 0 if r.get("status") == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
