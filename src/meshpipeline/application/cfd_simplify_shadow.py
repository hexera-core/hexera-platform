# Responsibility: The CFD simplification in shadow: after an external CFD run has ended, its part and the candidates for simplifying it - the B-rep package, and the mesh relaxed one and two feature levels - sent to a machine of their own as one check (cost gate and flow check), watched, judged against the original, and recorded. Nothing of it reaches the run or its customer.
# Boundaries: decides, records and watches; meshes and solves nothing itself (engines/snappy/cfd_check_job on the VM, through contracts/cfd_check_remote) and never touches the run's result, its mesh or its files. Never raises to its caller.
# Collaborates with: application/post_terminal.py (starts it), contracts/cfd_simplify_shadow.py (its queue), application/geometry_materializer.py and cad/staging.py (the run's part, staged as a run stages it), cad/simplify/cfd_package.py (the B-rep candidate), engines/snappy/cfd_check_case.py (each case), engines/snappy/flow_check.py (the verdicts), capture/logger.py (the record).
"""THE CFD SIMPLIFICATION, IN SHADOW (owner, 14 Dec: shadow first, the gate and the flow check, built general).

After an external CFD run ends, the part it meshed is checked as the CFD simplification would check it, and the
answer is recorded beside the run - in the worker's log and in the capture store - so that real runs say how often a
candidate would save cells inside the flow budget before any run is ever simplified for CFD:

1. the run's own part, fetched and staged as the run staged it;
2. the candidates: the B-rep package (cad/simplify/cfd_package - every feature a flow mesh may lose, fastener seats
   kept) and the original relaxed one and two feature levels (mesh-level: no geometry touched);
3. one check on a machine of its own: every case meshed by the product's snappy runner at the check's budget and
   solved in the standard test flow - the original first, and the candidates only when its flow settled and they save
   cells - and one too near the budget to tell measured again on other placements of the mesh
   (engines/snappy/cfd_check_job);
4. each candidate judged against the original: the cells it saves, and each flow quantity's change against the
   budget (0.5%, owner 12 Dec), as means over the placements it took.

It runs on every external CFD run of a deployment that asks for it (CAD_SIMPLIFY_CFD=shadow, personal environments):
it changes nothing anyone sees, so it asks nobody. Simplifying a customer's CFD run (live) will be the customer's to
ask for."""
from __future__ import annotations

import logging
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path

import meshpipeline.settings.cad_simplify as scfg

logger = logging.getLogger(__name__)

#: how often a running check is looked at, and how long it may run before it is given up
WATCH_EVERY_S = 120
GIVE_UP_S = 4 * 3600
#: the case the candidates are judged against
ORIGINAL = "original"
PACKAGE = "package"
#: the B-rep package with the part's rounds and chamfers kept: its holes alone (cfd_package.SHAPING)
HOLES = "holes"


def _relax_levels() -> list[int]:
    out = []
    for part in str(scfg.CAD_SIMPLIFY_CFD_RELAX or "").split(","):
        try:
            k = int(part.strip())
        except ValueError:
            continue
        if k > 0:
            out.append(k)
    return out


def unwanted(final_state: Mapping) -> str:
    """Why this run gets no shadow check, or "" when it does."""
    if str(scfg.CAD_SIMPLIFY_CFD or "off").lower() != "shadow":
        return "off"
    if str(final_state.get("flow_topology") or "") != "external":
        return "not an external flow"
    if not final_state.get("geometry"):
        return "no geometry"
    return ""


def flow_direction(flow_axis) -> tuple[float, float, float] | None:
    """A run's declared flow axis (`+x`, `-y`, `z`...) as a unit vector, or None when it named none."""
    s = str(flow_axis or "").strip().lower()
    if not s or s.lstrip("+-")[:1] not in ("x", "y", "z"):
        return None
    k = "xyz".index(s.lstrip("+-")[:1])
    sign = -1.0 if s.startswith("-") else 1.0
    return tuple(sign if i == k else 0.0 for i in range(3))  # type: ignore[return-value]


def facts_of(job_id: str, final_state: Mapping) -> dict:
    """What the shadow needs of the run, as JSON (it rides in the queue's arguments)."""
    return {"job_id": str(job_id), "geometry": final_state.get("geometry"),
            "flow_axis": final_state.get("flow_axis"), "engine": final_state.get("engine")}


def _stage(geometry, dest: Path):
    from meshpipeline.cad.staging import prepare_surface
    return prepare_surface(geometry, dest, engine="snappy")


def build(facts: Mapping, ws: Path) -> dict:
    """Fetch the run's part, make the candidates and render every case into `ws/cases`: {"cases": [...manifest rows],
    "candidates": {name: what it is}, "skipped": {name: why}}. Raises when the original itself cannot be had."""
    from meshpipeline.application.geometry_materializer import materialize
    from meshpipeline.cad.simplify import cfd_package as P
    from meshpipeline.cad.simplify.contracts import FeatureKind
    from meshpipeline.contracts.geometry_source import MaterializedGeometry
    from meshpipeline.engines.snappy.cfd_check_case import longest_axis, placed_box, render_check_case, standard_box
    from meshpipeline.engines.snappy.cfd_check_job import CASES, PLACEMENTS
    from meshpipeline.pipeline.simplify_attempt import _derived_source

    held = MaterializedGeometry.from_state(facts.get("geometry"))
    if held is None:
        raise ValueError("the run's geometry could not be read")
    geometry = materialize(held.ref, held.interpretation, workspace=ws / "geometry", job_id=str(facts["job_id"]))
    original = _stage(geometry, ws / "staged" / "original.stl")
    budget = int(scfg.CAD_SIMPLIFY_CFD_CHECK_CELLS)
    from meshpipeline.cad.analysis import analyze_surface
    a = analyze_surface(original)
    flow = flow_direction(facts.get("flow_axis")) or longest_axis(a["bbox_min"], a["bbox_max"])
    length = float(a["L"])
    box = standard_box(a["bbox_min"], a["bbox_max"], length, flow)
    most = max(1, int(scfg.CAD_SIMPLIFY_CFD_PLACEMENTS))
    again = {n: placed_box(box, a, budget, n / most) for n in range(1, most)}
    rendered: dict = {}
    skipped: dict = {}
    candidates: dict = {}

    def case(name: str, surface, *, feature_offset: int = 0) -> None:
        rendered[name] = render_check_case(surface, ws / CASES / name, budget=budget, flow=flow, box=box,
                                           length_m=length, feature_offset=feature_offset)
        for n, placed in again.items():
            render_check_case(surface, ws / PLACEMENTS / str(n) / name, budget=budget, flow=flow, box=placed,
                              length_m=length, feature_offset=feature_offset)

    case(ORIGINAL, original)
    # THE B-REP CANDIDATES, when the part is a solid the kernel can read (an STL upload has no features to remove):
    # every feature the rules let go, and then its holes alone - the rounds and chamfers that shape the flow kept -
    # unless the first removed none of those, when the second would be the same part
    def package(name: str, kinds) -> P.CfdPackage | None:
        try:
            pkg = P.build_package(Path(geometry.path), ws / f"{name}.step", kinds=kinds)
            derived = _derived_source(geometry, ws / f"{name}.step", name=f"cfd_{name}")
            case(name, _stage(derived, ws / "staged" / f"{name}.stl"))
            candidates[name] = {"kind": "brep", "scope": "all" if kinds is None else "holes",
                                "removed": len(pkg.removed), "volume_change": pkg.volume_change,
                                "seconds": round(pkg.seconds, 1)}
            return pkg
        except P.PackageRefused as exc:
            skipped[name] = str(exc)
        except Exception as exc:  # noqa: BLE001 - one candidate that cannot be made costs only itself
            skipped[name] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return None

    if Path(geometry.path).suffix.lower() in (".step", ".stp"):
        whole = package(PACKAGE, None)
        if whole is not None and not set(whole.removed_kinds.values()) & {k.value for k in P.SHAPING}:
            skipped[HOLES] = "the package removed no round or chamfer: it is the same part"
        else:
            package(HOLES, {FeatureKind.hole})
    else:
        skipped[PACKAGE] = skipped[HOLES] = "the part is not a solid the kernel reads"
    # THE MESH-LEVEL CANDIDATES: the original surface, its feature refinement relaxed
    for k in _relax_levels():
        name = f"relax{k}"
        try:
            case(name, original, feature_offset=k)
            candidates[name] = {"kind": "mesh", "feature_offset": k}
        except Exception as exc:  # noqa: BLE001
            skipped[name] = f"{type(exc).__name__}: {str(exc)[:200]}"
    rows = [{"name": n, "solve": True, "flow": list(flow), "length_m": length} for n in rendered]
    return {"cases": rows, "candidates": candidates, "skipped": skipped, "rendered": rendered, "flow": list(flow),
            "length_m": length, "budget": budget, "placements": most}


def judge(result: Mapping, plan: Mapping) -> dict:
    """Each candidate against the original: the cells it saves (the cost gate) and each flow quantity's change (the
    flow check), each the mean over the placements it was measured on, and its verdict - kept only when it saves cells
    and every change is inside the budget; undecided when the check ended before it could tell."""
    from meshpipeline.engines.snappy.flow_check import compared, verdict
    cases = dict(result.get("cases") or {})
    ref = cases.get(ORIGINAL) or {}
    out: dict = {"original": {**{k: ref.get(k) for k in ("ok", "why", "cells", "seconds")}, **_solve_facts(ref)},
                 "candidates": {}}
    budget, noise = float(scfg.CAD_SIMPLIFY_CFD_BUDGET), float(scfg.CAD_SIMPLIFY_CFD_NOISE)
    most = int(plan.get("placements") or 1)
    refs = [ref, *(ref.get("placements") or [])]
    if len(refs) > 1:
        out["original"]["placements"] = [{k: p.get(k) for k in ("cells", "seconds", "why")} for p in refs[1:]]
    for name, meta in (plan.get("candidates") or {}).items():
        got = cases.get(name) or {}
        row: dict = {**meta, "ok": bool(got.get("ok")), "why": got.get("why") or "", "cells": got.get("cells"),
                     **_solve_facts(got)}
        if ref.get("cells") and got.get("cells"):
            gots = [got, *(got.get("placements") or [])]
            saved = [1.0 - float(g["cells"]) / float(r["cells"]) for g, r in zip(gots, refs, strict=False)
                     if g.get("cells") and r.get("cells")]
            row["cells_saved"] = sum(saved) / len(saved)
            flow_ref, flow = ref.get("flow") or {}, got.get("flow") or {}
            if row["cells_saved"] <= 0 and not flow.get("ok"):
                # nothing to gain, so its flow was never solved: refused on its cost alone
                row["verdict"] = "refuse"
            elif flow_ref.get("settled") is False:
                # the original's own flow never held still: no verdict either way, and its candidates were not solved
                row["verdict"] = "undecided"
            elif flow_ref.get("ok") and flow.get("ok"):
                # a solve that never converged is read over its tail, and the change widened by how far that may be off
                changes, widen = compared([g.get("flow") or {} for g in gots], [r.get("flow") or {} for r in refs])
                v = verdict(changes, budget, noise=noise, most=most, uncertain=widen)
                if any(any(w.values()) for w in widen):
                    row["uncertainty"] = {q: sum(w[q] for w in widen) / len(widen) for q in widen[0]}
                if len(changes) > 1:
                    row["each"] = [{q: round(x, 5) for q, x in c.items()} for c in changes]
                row["changes"], row["worst"], row["quantity"] = v["changes"], v["worst"], v["quantity"]
                row["verdict"] = ("refuse" if row["cells_saved"] <= 0 else "undecided" if not v["decided"]
                                  else "keep" if v["accept"] else "refuse")
        out["candidates"][name] = row
    out["skipped"] = dict(plan.get("skipped") or {})
    return out


def _solve_facts(case: Mapping) -> dict:
    """What a case's flow came to: its forces (so a record can be set beside the bench's), whether it converged and in
    how many iterations - an unconverged one is judged over its tail - and the Reynolds number it was solved at."""
    flow = case.get("flow") or {}
    return {k: flow[k] for k in ("drag", "lift", "side", "converged", "iterations", "spread", "re", "settled")
            if k in flow}


def _record(job_id: str, record: dict) -> None:
    import json as _json
    try:
        logger.info("cfd simplify shadow: record %s - job_id=%s %s", record.get("outcome"), job_id,
                    _json.dumps(record, default=str)[:6000])
    except Exception:  # noqa: BLE001 - a log line is never load-bearing
        pass
    try:
        from meshpipeline.capture.logger import TrainingLogger
        TrainingLogger(job_id).log("cfd_simplify_shadow", op_id="cfd_simplify:shadow", payload=record)
    except Exception:  # noqa: BLE001 - the corpus is never load-bearing
        pass


def start(facts: Mapping) -> str:
    """Build the check and send it away; its watch queued. What became of it, in a word. Never raises."""
    from meshpipeline.contracts import cfd_check_remote as seam
    from meshpipeline.contracts import cfd_simplify_shadow as queue
    from meshpipeline.engines.snappy.cfd_check_job import pack
    job_id = str(facts.get("job_id") or "")
    remote = seam.cfd_check_remote()
    if remote is None:
        _record(job_id, {"outcome": "no_route"})
        return "no route"
    try:
        with tempfile.TemporaryDirectory(prefix="cfd_shadow_") as tmp:
            ws = Path(tmp)
            plan = build(facts, ws)
            if not plan["candidates"]:
                _record(job_id, {"outcome": "no_candidate", "skipped": plan["skipped"]})
                return "no candidate"
            pack(ws, plan["cases"], reference={"name": ORIGINAL, "budget": float(scfg.CAD_SIMPLIFY_CFD_BUDGET),
                                                "noise": float(scfg.CAD_SIMPLIFY_CFD_NOISE)})
            for d in ("geometry", "staged"):
                import shutil
                shutil.rmtree(ws / d, ignore_errors=True)
            for made in ws.glob("*.step"):
                made.unlink()
            handle = remote.start(ws, key=job_id, timeout_s=int(scfg.CAD_SIMPLIFY_CFD_CHECK_S))
    except seam.CheckNotStarted as exc:
        _record(job_id, {"outcome": "not_started", "why": str(exc)[:300]})
        return "not started"
    except Exception as exc:  # noqa: BLE001 - a shadow never raises to the run that started it
        logger.warning("cfd simplify shadow: not started (%s: %s) - job_id=%s", type(exc).__name__,
                       str(exc)[:200], job_id)
        _record(job_id, {"outcome": "failed", "why": f"{type(exc).__name__}: {str(exc)[:300]}"})
        return "failed"
    meta = {"candidates": plan["candidates"], "skipped": plan["skipped"], "flow": plan["flow"],
            "budget": plan["budget"], "placements": plan.get("placements", 1), "rendered": plan["rendered"],
            "started_at": time.time()}
    if not queue.enqueue_watch(job_id=job_id, handle=handle, plan=meta, countdown=WATCH_EVERY_S):
        remote.release(handle, why="its watch could not be queued")
        _record(job_id, {"outcome": "not_watched"})
        return "not watched"
    logger.info("cfd simplify shadow: check started on %s (%d cases) - job_id=%s", handle.get("machine"),
                len(plan["cases"]), job_id)
    return "started"


def watch(job_id: str, handle: dict, plan: dict, *, now: float | None = None) -> str:
    """ONE LOOK at a running check: queued again while it runs; judged and recorded once done; released whatever its
    end. Never raises."""
    from meshpipeline.contracts import cfd_check_remote as seam
    from meshpipeline.contracts import cfd_simplify_shadow as queue
    now = time.time() if now is None else now
    remote = seam.cfd_check_remote()
    if remote is None:
        return "no route"
    try:
        started = plan.get("started_at")
        if started is not None and now - float(started) > GIVE_UP_S:
            remote.release(handle, why="past the shadow's clock")
            _record(job_id, {"outcome": "out_of_time"})
            return "out of time"
        seen = remote.look(handle)
        if seen.get("state") == "running":
            if queue.enqueue_watch(job_id=job_id, handle=handle, plan=plan, countdown=WATCH_EVERY_S):
                return "waiting"
            remote.release(handle, why="its next look could not be queued")
            _record(job_id, {"outcome": "not_watched"})
            return "not watched"
        if seen.get("state") == "done":
            with tempfile.TemporaryDirectory(prefix="cfd_shadow_back_") as tmp:
                result = remote.collect(handle, Path(tmp))
            remote.release(handle, why="collected")
            judged = judge(result, plan)
            _record(job_id, {"outcome": "judged", **judged, "flow": plan.get("flow"), "budget": plan.get("budget"),
                             "machine": handle.get("machine")})
            return "judged"
        remote.release(handle, why=str(seen.get("why") or "it was lost"))
        _record(job_id, {"outcome": "lost", "why": seen.get("why")})
        return "lost"
    except Exception as exc:  # noqa: BLE001
        logger.exception("cfd simplify shadow: its watch failed - job_id=%s", job_id)
        remote.release(handle, why=f"its watch failed ({type(exc).__name__})")
        _record(job_id, {"outcome": "failed", "why": type(exc).__name__})
        return "failed"


__all__ = ["GIVE_UP_S", "ORIGINAL", "PACKAGE", "WATCH_EVERY_S", "build", "facts_of", "flow_direction", "judge",
           "start", "unwanted", "watch"]
