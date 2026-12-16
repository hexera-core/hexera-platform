# Responsibility: The CFD simplification check as one remote job: several product-rendered snappy cases packed into one workspace, each meshed by the product's own snappy runner and, when asked, solved in the standard test flow; what comes back is each case's cells and forces, never its mesh.
# Boundaries: packs and runs cases; renders none (engines/snappy/snappy_runner) and gives no verdict (the caller's, by the rule in engines/snappy/flow_check, which here only says whether a case is worth another mesh). Runs where OpenFOAM is (the mesh image).
# Collaborates with: engines/snappy/native._run_snappy_local (each case's mesh, as a run's), engines/snappy/flow_check (the flow setup and its reading), sandbox/foam_case_guard + sandbox/safe_exec (every case scanned, every command guarded), runtime/mesh_runner (runs it under contracts/cfd_check_remote.CFD_CHECK_ENGINE).
"""ONE JOB, SEVERAL CASES.

A check is the original and its candidates - a B-rep package, a relaxed refinement - each a case the product rendered,
meshed the way a run meshes (the cost gate's cells) and, for the flow check, solved in the standard test flow. They
travel together: one machine, one exchange, one wall clock shared case by case, one case at a time.

THE REFERENCE FIRST: when the manifest names the case the others are judged against, it is solved first. If its flow
never settles (flow_check.settled) - or it did not mesh or solve at all - the others are meshed for their cells and not
solved: nothing could be said of their flow, and an unsettled solve is the slowest there is (lbracket_b: 68 minutes to
refuse two candidates). A case that meshes to no fewer cells than the reference is not solved either: it can never be
kept, whatever its flow does (ctc04's package: 16% more cells).

AGAIN WHERE ONE MESH CANNOT TELL: the same candidate reads a change a tenth of a point or two different with the mesh's
cells placed elsewhere, so one near the budget is measured again on another placement of the background grid, the
reference first on the same one, until their mean is clear of the budget or the placements packed run out
(flow_check.verdict - the rule the caller judges by). One already decided is never repeated: a refusal may be on the
first mesh, a keep takes two.

A LEVEL FURTHER IS NOT TRIED PAST ONE REFUSED: a row may name the case it goes further than ("after": two feature
levels relaxed, after one). Once that is refused this one is too, and is neither meshed nor solved: a coarser mesh that
happens to agree where the finer did not agrees by luck.

The manifest (MANIFEST) names each case, whether it is solved, and its test flow; the result names each case's cells,
mesh quality and flow, and those of each further placement. The meshes stay behind: only numbers and logs are sent
back, and of a further placement only the numbers."""
from __future__ import annotations

import filecmp
import json
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from meshpipeline.engines.snappy.flow_check import (
    STANDARD_RE,
    TestFlow,
    compared,
    read_flow,
    settled,
    solve_commands,
    verdict,
)

#: the check's manifest, at the workspace's root: {"cases": [{"name", "solve", "flow", "length_m", "body", "re", "after"?}],
#: "reference"?: {"name", "budget", "noise", "placements"}}
MANIFEST = "cfd_check.json"
#: where the cases are, under the workspace
CASES = "cases"
#: the same cases on other placements of the background grid: <n>/<case>, n from 1, each holding only the files that
#: differ from the case's own (the box and what is laid out in it; never the surface again)
PLACEMENTS = "placements"
#: what of a case is not sent back: the mesh, the volume export a run's reviewer slices, and every solved field
#: (numbers and logs are)
_HEAVY = ("constant/polyMesh", "VTK", "processor*", "0", "[1-9]*", "constant/extendedFeatureEdgeMesh")
#: a case is not started with less than this left of the wall
MIN_START_S = 60.0


def pack(workspace: Path | str, cases: Sequence[Mapping], *, reference: Mapping | None = None) -> Path:
    """Write the manifest for the rendered cases already in `workspace/cases/<name>`: each {"name", "solve"} and, when
    solved, its test flow ("flow" direction, "length_m", "body" patch, "re"). `reference` names the case the
    others are judged against and what they are judged by ({"name", "budget", "noise"?}); it is packed first. The cases
    rendered again in `workspace/placements/<n>/<name>` are thinned to what differs. Returns the manifest's path."""
    ws = Path(workspace)
    rows = []
    for c in cases:
        name = str(c["name"])
        if not (ws / CASES / name).is_dir():
            raise FileNotFoundError(f"no rendered case {name!r} under {ws / CASES}")
        row = {"name": name, "solve": bool(c.get("solve"))}
        if row["solve"]:
            row.update(flow=[float(v) for v in c["flow"]], length_m=float(c["length_m"]),
                       body=str(c.get("body") or "body"), re=float(c.get("re") or STANDARD_RE))
        if c.get("after"):
            row["after"] = str(c["after"])
        rows.append(row)
    packed: dict = {"cases": rows}
    if reference is not None:
        name = str(reference["name"])
        rows.sort(key=lambda r: r["name"] != name)
        packed["reference"] = {"name": name, "budget": float(reference["budget"]),
                               "noise": float(reference.get("noise") or 0.0), "placements": _thin(ws, rows)}
    (ws / MANIFEST).write_text(json.dumps(packed, indent=1))
    return ws / MANIFEST


def _thin(ws: Path, rows: Sequence[Mapping]) -> int:
    """Drop from each further placement every file that is its case's own; how many placements there are, the first
    among them."""
    n = 1
    while (ws / PLACEMENTS / str(n)).is_dir():
        for row in rows:
            base, again = ws / CASES / row["name"], ws / PLACEMENTS / str(n) / row["name"]
            for f in [f for f in again.rglob("*") if f.is_file()]:
                own = base / f.relative_to(again)
                if own.is_file() and filecmp.cmp(f, own, shallow=False):
                    f.unlink()
        n += 1
    return n


def _fill(ws: Path, n: int, names: Sequence[str]) -> None:
    """Make each case of placement `n` whole again from the case's own files (_thin): before any is meshed, while those
    are still what was rendered."""
    for name in names:
        base, again = ws / CASES / name, ws / PLACEMENTS / str(n) / name
        if not again.is_dir():
            continue
        for f in [f for f in base.rglob("*") if f.is_file()]:
            to = again / f.relative_to(base)
            if not to.exists():
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, to)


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


def _meshed(cd: Path, *, bashrc: str, until: float) -> dict:
    """The case meshed by the product's snappy runner, once the guard has passed it: {"cells", "mesh_ok", "mesh_rc"} and
    "why" when there is no mesh to go on with."""
    from meshpipeline.engines.snappy.native import _run_snappy_local
    from meshpipeline.sandbox.foam_case_guard import scan_case_dicts
    refused = scan_case_dicts(cd)
    if refused:
        return {"why": f"refused by the case guard: {refused}"}
    meshed = _run_snappy_local(cd, bashrc=bashrc, timeout=int(until - time.monotonic()))
    quality = meshed.get("quality") or {}
    bad = meshed.get("rc") != 0 or not quality.get("cells")
    return {"cells": quality.get("cells"), "mesh_ok": quality.get("mesh_ok"), "mesh_rc": meshed.get("rc"),
            "why": "the case did not mesh" if bad else ""}


def _flow(cd: Path, case: Mapping, *, bashrc: str, until: float) -> dict:
    """The meshed case solved in its test flow, on as many ranks as the machine affords, as the mesh was
    (native._rank_count: memory, not just cores)."""
    from meshpipeline.engines.snappy.native import _rank_count
    tf = TestFlow(flow=tuple(case["flow"]), length_m=float(case["length_m"]),
                  body=str(case.get("body") or "body"), re=float(case.get("re") or STANDARD_RE))
    return {**_solve(cd, tf, bashrc=bashrc, until=until, nproc=_rank_count()), "re": tf.re}


def _judged(name: str, cases: Mapping[str, dict], reference: Mapping) -> dict | None:
    """The verdict on a case as far as it has been measured, beside the reference; None when there is none to give."""
    def flows(n: str) -> list[dict]:
        case = cases.get(n) or {}
        return [case.get("flow") or {}, *(p.get("flow") or {} for p in case.get("placements") or [])]

    if not reference or not flows(name)[0].get("ok"):
        return None
    changes, uncertain = compared(flows(name), flows(str(reference["name"])))
    if not changes:
        return None
    return verdict(changes, float(reference["budget"]), noise=float(reference["noise"]),
                   most=int(reference["placements"]), uncertain=uncertain)


def _refused(name: str, rows: Mapping[str, Mapping], cases: Mapping[str, dict], reference: Mapping) -> str:
    """The case `name` goes further than, when that one is already refused (or fell with the one before it)."""
    before = str((rows.get(name) or {}).get("after") or "")
    if not before:
        return ""
    got = _judged(before, cases, reference)
    return before if (got and got["decided"] and not got["accept"]) or _refused(before, rows, cases, reference) else ""


def _again(ws: Path, n: int, rows: Mapping[str, Mapping], cases: Mapping[str, dict], reference: Mapping, *,
           bashrc: str, until: float) -> bool:
    """PLACEMENT `n`: the candidates one more mesh could still decide, each measured beside the reference on it. Each
    case's numbers are added to its own ("placements"). False when there was none to measure, or no time left."""
    ref = str(reference["name"])
    budget = float(reference["budget"])

    def open_(name: str) -> bool:
        if name == ref or _refused(name, rows, cases, reference):
            return False
        got = _judged(name, cases, reference)
        return got is not None and not got["decided"]

    names = [name for name in rows if name in cases and open_(name)]
    if not names:
        return False
    for name in (ref, *names):
        t0 = time.monotonic()
        if until - t0 < MIN_START_S:
            return False
        cd = ws / PLACEMENTS / str(n) / name
        rec = _meshed(cd, bashrc=bashrc, until=until)
        if not rec["why"]:
            rec["flow"] = _flow(cd, rows[name], bashrc=bashrc, until=until)
            rec["why"] = str(rec["flow"].get("why") or "")
            if name == ref:
                rec["flow"]["settled"] = settled(rec["flow"], budget)
        rec["seconds"] = round(time.monotonic() - t0, 1)
        cases[name].setdefault("placements", []).append(rec)
        _trim(cd)
        if name == ref and not (rec.get("flow") or {}).get("settled"):
            # nothing to set a candidate beside on this placement: each keeps its place in the order, unmeasured
            for other in names:
                cases[other].setdefault("placements", []).append({"why": "not solved: the original's flow was not had"})
            break
    return True


def run_cfd_check(workspace: Path | str, *, timeout: int, bashrc: str | None = None) -> dict:
    """The remote side: every case of the manifest meshed by the product's snappy runner (its guard, its stall watch,
    its quality record) and solved when asked, on one wall of `timeout` seconds. {"rc", "timed_out", "cases": {name:
    {"ok", "why", "cells", "mesh_ok", "seconds", "flow"?, "placements"?}}}; rc 0 once the manifest was read, whatever
    each case did."""
    from meshpipeline.engines.snappy.foam_exec import _DEFAULT_BASHRC
    ws = Path(workspace)
    shell = bashrc or _DEFAULT_BASHRC
    until = time.monotonic() + float(timeout)
    try:
        plan = json.loads((ws / MANIFEST).read_text())
    except (OSError, ValueError) as exc:
        return {"rc": 1, "timed_out": False, "cases": {}, "log_tail": f"no readable check manifest: {exc}"}
    out: dict = {"rc": 0, "timed_out": False, "cases": {}}
    rows = {str(c.get("name") or ""): c for c in plan.get("cases") or []}
    reference = plan.get("reference") or {}
    placements = int(reference.get("placements") or 1)
    for n in range(1, placements):
        _fill(ws, n, list(rows))
    unjudged = ""                       # why no other case's flow could be judged, once the reference is done
    ref_cells = 0                       # the reference's cells, once it is meshed: what a candidate has to come under
    for name, case in rows.items():
        cd = ws / CASES / name
        t0 = time.monotonic()
        rec: dict = {"ok": False, "why": ""}
        out["cases"][name] = rec
        if until - t0 < MIN_START_S:
            rec["why"] = "out of time before it was meshed"
            out["timed_out"] = True
            continue
        before = _refused(name, rows, out["cases"], reference)
        if before:
            rec["why"] = f"not tried: {before}, which it goes further than, is refused"
            continue
        rec.update(_meshed(cd, bashrc=shell, until=until))
        if rec["why"]:
            pass
        elif case.get("solve") and ref_cells and int(rec["cells"]) >= ref_cells:
            rec["why"] = "not solved: it saves no cells"
        elif case.get("solve"):
            rec["flow"] = ({"ok": False, "why": unjudged} if unjudged
                           else _flow(cd, case, bashrc=shell, until=until))
            if name == reference.get("name"):
                rec["flow"]["settled"] = settled(rec["flow"], float(reference["budget"]))
            rec["ok"] = bool(rec["flow"].get("ok"))
            rec["why"] = "" if rec["ok"] else str(rec["flow"].get("why") or "the flow was not solved")
        else:
            rec["ok"] = True
        if name == reference.get("name"):
            ref_cells = int(rec.get("cells") or 0)
            if not (rec.get("flow") or {}).get("settled"):
                unjudged = "not solved: the original's flow " + ("did not settle" if rec["ok"] else "was not solved")
        rec["seconds"] = round(time.monotonic() - t0, 1)
        _trim(cd)
    if not unjudged:
        for n in range(1, placements):
            if not _again(ws, n, rows, out["cases"], reference, bashrc=shell, until=until):
                break
    shutil.rmtree(ws / PLACEMENTS, ignore_errors=True)
    return out


__all__ = ["CASES", "MANIFEST", "PLACEMENTS", "pack", "run_cfd_check"]
