# Responsibility: The CFD simplification check as one remote job: several product-rendered snappy cases packed into one workspace, each meshed by the product's own snappy runner and, when asked, solved in the standard test flow; what comes back is each case's cells and forces, never its mesh.
# Boundaries: packs and runs cases; renders none (engines/snappy/snappy_runner) and decides nothing (the verdicts are the caller's: engines/snappy/flow_check). Runs where OpenFOAM is (the mesh image).
# Collaborates with: engines/snappy/native._run_snappy_local (each case's mesh, as a run's), engines/snappy/flow_check (the flow setup and its reading), sandbox/foam_case_guard + sandbox/safe_exec (every case scanned, every command guarded), runtime/mesh_runner (runs it under contracts/cfd_check_remote.CFD_CHECK_ENGINE).
"""ONE JOB, SEVERAL CASES.

A check is the original and its candidates - a B-rep package, a relaxed refinement - each a case the product rendered,
meshed the way a run meshes (the cost gate's cells) and, for the flow check, solved in the standard test flow. They
travel together: one machine, one exchange, one wall clock shared case by case, one case at a time.

THE REFERENCE FIRST: when the manifest names the case the others are judged against, it is solved at each Reynolds
number in turn until its flow settles (flow_check.settled), and every other case is solved at that one. If it settles at
none - or did not mesh or solve at all - the others are meshed for their cells and not solved: nothing could be said of
their flow, and an unsettled solve is the slowest there is (lbracket_b: 68 minutes to refuse two candidates).
 The manifest (MANIFEST) names each case,
whether it is solved, and its test flow; the result names each case's cells, mesh quality and flow. The meshes stay
behind: only numbers and logs are sent back."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from meshpipeline.engines.snappy.flow_check import TestFlow, read_flow, settled, solve_commands, write_flow_setup

#: the check's manifest, at the workspace's root: {"cases": [{"name", "solve", "flow", "length_m", "body"}],
#: "reference"?: {"name", "budget", "re": [...]}}
MANIFEST = "cfd_check.json"
#: where the cases are, under the workspace
CASES = "cases"
#: what of a case is not sent back: the mesh and every solved field (numbers and logs are)
_HEAVY = ("constant/polyMesh", "processor*", "0", "[1-9]*", "constant/extendedFeatureEdgeMesh")
#: a case is not started with less than this left of the wall
MIN_START_S = 60.0


def pack(workspace: Path | str, cases: Sequence[Mapping], *, reference: Mapping | None = None) -> Path:
    """Write the manifest for the rendered cases already in `workspace/cases/<name>`: each {"name", "solve"} and, when
    solved, its test flow ("flow" direction, "length_m", "body" patch). `reference` names the case the
    others are judged against, the budget they are judged by and the Reynolds numbers to try it at ({"name", "budget",
    "re"}); it is packed first. Returns the manifest's path."""
    ws = Path(workspace)
    rows = []
    for c in cases:
        name = str(c["name"])
        if not (ws / CASES / name).is_dir():
            raise FileNotFoundError(f"no rendered case {name!r} under {ws / CASES}")
        row = {"name": name, "solve": bool(c.get("solve"))}
        if row["solve"]:
            row.update(flow=[float(v) for v in c["flow"]], length_m=float(c["length_m"]),
                       body=str(c.get("body") or "body"))
        rows.append(row)
    packed: dict = {"cases": rows}
    if reference is not None:
        name = str(reference["name"])
        rows.sort(key=lambda r: r["name"] != name)
        packed["reference"] = {"name": name, "budget": float(reference["budget"]),
                               "re": [float(v) for v in reference["re"]]}
    (ws / MANIFEST).write_text(json.dumps(packed, indent=1))
    return ws / MANIFEST


def _trim(cd: Path) -> None:
    for pattern in _HEAVY:
        for p in cd.glob(pattern):
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)


def _solve(cd: Path, tf: TestFlow, *, bashrc: str, until: float, nproc: int = 1) -> dict:
    """The case's flow: its fields in place, simpleFoam, then the forces - each command guarded and watched for a
    stall, all inside `until`."""
    from meshpipeline.contracts.native_time import STALL_WINDOW_S
    from meshpipeline.sandbox.safe_exec import MemoryExpired, StalledExpired, StoppedByWatch, run_guarded
    logs = ("log.fields", "log.simpleFoam", "log.forces")
    for cmd, log in zip(solve_commands(tf, nproc=nproc), logs, strict=True):
        left = until - time.monotonic()
        if left <= 0:
            return {"ok": False, "why": "out of time before the flow was solved"}
        try:
            with (cd / log).open("w") as fh:
                proc = run_guarded(["bash", "-lc", f"source {bashrc} >/dev/null 2>&1 && {cmd}"], cwd=str(cd),
                                   stdout=fh, stderr=subprocess.STDOUT, timeout=max(1.0, left),
                                   stall_s=STALL_WINDOW_S)
        except (StalledExpired, subprocess.TimeoutExpired):
            return {"ok": False, "why": f"{log[4:]} stalled or ran out of time"}
        except (MemoryExpired, StoppedByWatch):
            return {"ok": False, "why": f"{log[4:]} was stopped"}
        if proc.returncode != 0:
            return {"ok": False, "why": f"{log[4:]} failed (rc {proc.returncode})"}
    return read_flow(cd, tf)


def _solve_reference(cd: Path, tf: TestFlow, ladder: Sequence[float], budget: float, *, bashrc: str, until: float,
                     nproc: int) -> dict:
    """The reference's flow at the first Reynolds number it settles at, or - settling at none - at the first one tried,
    said so: a flow with its "re" and whether it "settled"."""
    first: dict | None = None
    for re_ in ladder:
        at = replace(tf, re=float(re_))
        write_flow_setup(cd, at)
        flow = _solve(cd, at, bashrc=bashrc, until=until, nproc=nproc)
        flow.update(re=at.re, settled=settled(flow, budget))
        if flow["settled"]:
            return flow
        first = first or flow
        if not flow.get("ok"):
            break
    return first or {"ok": False, "why": "no Reynolds number to try", "settled": False}


def run_cfd_check(workspace: Path | str, *, timeout: int, bashrc: str | None = None) -> dict:
    """The remote side: every case of the manifest meshed by the product's snappy runner (its guard, its stall watch,
    its quality record) and solved when asked, on one wall of `timeout` seconds. {"rc", "timed_out", "cases": {name:
    {"ok", "why", "cells", "mesh_ok", "seconds", "flow"?}}}; rc 0 once the manifest was read, whatever each case did."""
    from meshpipeline.engines.snappy.foam_exec import _DEFAULT_BASHRC
    from meshpipeline.engines.snappy.native import _rank_count, _run_snappy_local
    from meshpipeline.sandbox.foam_case_guard import scan_case_dicts
    ws = Path(workspace)
    shell = bashrc or _DEFAULT_BASHRC
    until = time.monotonic() + float(timeout)
    try:
        plan = json.loads((ws / MANIFEST).read_text())
    except (OSError, ValueError) as exc:
        return {"rc": 1, "timed_out": False, "cases": {}, "log_tail": f"no readable check manifest: {exc}"}
    out: dict = {"rc": 0, "timed_out": False, "cases": {}}
    reference = plan.get("reference") or {}
    at_re: float | None = None          # the Reynolds number the reference settled at
    unjudged = ""                       # why no other case's flow could be judged, once the reference is done
    for case in plan.get("cases") or []:
        name = str(case.get("name") or "")
        cd = ws / CASES / name
        t0 = time.monotonic()
        rec: dict = {"ok": False, "why": ""}
        out["cases"][name] = rec
        if until - t0 < MIN_START_S:
            rec["why"] = "out of time before it was meshed"
            out["timed_out"] = True
            continue
        refused = scan_case_dicts(cd)
        if refused:
            rec["why"] = f"refused by the case guard: {refused}"
            continue
        meshed = _run_snappy_local(cd, bashrc=shell, timeout=int(until - t0))
        quality = meshed.get("quality") or {}
        rec.update(cells=quality.get("cells"), mesh_ok=quality.get("mesh_ok"), mesh_rc=meshed.get("rc"))
        if meshed.get("rc") != 0 or not quality.get("cells"):
            rec["why"] = "the case did not mesh"
        elif case.get("solve"):
            tf = TestFlow(flow=tuple(case["flow"]), length_m=float(case["length_m"]), body=str(case.get("body") or "body"))
            # on as many ranks as the machine affords, as the mesh was (native._rank_count: memory, not just cores)
            if name == reference.get("name"):
                rec["flow"] = _solve_reference(cd, tf, reference.get("re") or (tf.re,), float(reference["budget"]),
                                               bashrc=shell, until=until, nproc=_rank_count())
                at_re = rec["flow"].get("re") if rec["flow"].get("settled") else None
            elif unjudged:
                rec["flow"] = {"ok": False, "why": unjudged}
            else:
                if at_re is not None:
                    tf = replace(tf, re=at_re)
                    write_flow_setup(cd, tf)
                rec["flow"] = _solve(cd, tf, bashrc=shell, until=until, nproc=_rank_count())
                rec["flow"]["re"] = tf.re
            rec["ok"] = bool(rec["flow"].get("ok"))
            rec["why"] = "" if rec["ok"] else str(rec["flow"].get("why") or "the flow was not solved")
        else:
            rec["ok"] = True
        if name == reference.get("name") and at_re is None:
            unjudged = "not solved: the original's flow " + ("did not settle" if rec["ok"] else "was not solved")
        rec["seconds"] = round(time.monotonic() - t0, 1)
        _trim(cd)
    return out


__all__ = ["CASES", "MANIFEST", "pack", "run_cfd_check"]
