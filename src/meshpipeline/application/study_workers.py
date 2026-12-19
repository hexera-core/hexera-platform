# Responsibility: ONE WORKER OPUS ENGINEER'S TURN (workspace package 04, spec 6.2): the build a lead's brief asked for,
#   made by a full engineer (engineer/session.py EngineerSession) with its own record on the part's CAD, through the
#   engineer's own routes, in the mode the brief gives (fix, the default: look at the mesh and fix its bad spots after
#   the first build; free: change anything to meet the limits; as_set: build exactly once, only when the user asked for
#   untouched meshes) - then its build finished in the ledger, its commands kept (a family puts the same fix on every
#   level from them), and its place in the round settled. It never talks to the user; it reports to the lead (report_to_lead, engineer/ws_tools/worker.py).
# Owns: the worker's folder and record key (settings/study.WORKER_KEY), the brief's words to the worker, the facts of
#   its build from the engineer's record, the cell ceiling checked on the measured mesh, the pictures and mesh kept
#   in the store under the study, and the plain reason when nothing was delivered.
# Boundaries: Opus decides what to build, look at and report; this code starts it, measures nothing itself (the record's
#   numbers only, a key not measured stays absent) and caps. One failed worker is recorded as Not delivered with its
#   reason and never ends the round. No time limit: a build stops only on the engineer's own stall rule.
# Collaborates with: application/study_service.py (the round's record), application/engineer_part.py (the part read as
#   the chat reads it), engineer/session.py, engineer/record.py, application/build_ledger.py,
#   adapters/pipeline_execution/celery.py (study_worker_turn calls run_worker).
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from meshpipeline.application import study_service as SS
from meshpipeline.application import worker_records as WR
from meshpipeline.settings import study as cfg

logger = logging.getLogger(__name__)

Runner = Callable[..., dict]
"""runner(*, study, build, round_n, brief, doing) -> {status, facts, steps, summary, tries, pictures, seconds, engine,
reason}. `doing(words, step=None, of=None)` reports what it is doing now."""

_runner: Runner | None = None


def use_runner(runner: Runner | None) -> Runner | None:
    """Install the worker's runner (tests: a fake; None: the engineer). Returns the one it replaces."""
    global _runner
    old, _runner = _runner, runner
    return old


#: the steps of one worker's turn, as its bar counts them (read the part, build, look, report)
STEPS = 4
#: the brief's mode in the worker's own words
MODE_WORDS = {
    "fix": "LOOK AND FIX: build these commands first. Then look at the mesh like any build (look_views on its bad "
           "spots, look_bad_elements) and fix every bad spot where it is - elements under the quality floor first - "
           "with a local command, and rebuild, until none is left or a fix gives no gain. Keep the commands the brief "
           "set everywhere else. Your report says what you fixed and anything left: where, and how many.",
    "free": "FREE: start from these commands and change anything you need to meet the study's limits; look at the "
            "mesh and fix its bad spots too.",
    "as_set": "AS SET, AS THE USER ASKED: build these commands exactly once and measure. Change nothing, rebuild "
              "nothing. Your report says where the bad spots are and how many: they stay as they are.",
}


# ================================================================================================== the turn
def run_worker(study_id: str, build: int) -> dict:
    """THE CELERY TASK'S BODY (study_worker_turn): one worker, start to end. Never raises: a worker that fails is
    recorded as Not delivered with the reason, and the round goes on."""
    got = SS.worker_brief(str(study_id), int(build))
    if got is None:
        logger.warning("study worker: no brief for study=%s build=%s", study_id, build)
        return {"status": "missing"}
    if got.get("state") in ("done", "failed"):
        return {"status": "already settled"}
    if not SS.worker_started(str(study_id), int(build)):
        return {"status": "stopped"}
    st = got["study"]
    sid = str(st["session_id"])
    started = SS.now_iso()
    t0 = time.monotonic()

    def doing(words: str, step: int | None = None, of: int | None = None) -> None:
        try:
            SS.worker_doing(str(study_id), int(build), words, step=step, of=of)
        except Exception:  # noqa: BLE001 - a status line never stops a build
            logger.info("study worker: a status line was not kept", exc_info=True)

    try:
        out = (_runner or engineer_runner)(study=st, build=int(build), round_n=int(got["round"]),
                                           brief=dict(got["brief"]), doing=doing)
    except Exception as exc:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL
        logger.warning("study worker: the turn failed - study=%s build=%s", study_id, build, exc_info=True)
        out = {"status": "not_delivered", "reason": f"Its engineer stopped on an error ({type(exc).__name__})."}
    out = held_to_ceiling(out, SS.cell_ceiling(st))
    status = out.get("status") if out.get("status") in ("passed", "notes", "not_delivered", "stopped") \
        else "not_delivered"
    reason = str(out.get("reason") or "")
    if status == "not_delivered" and not reason:
        reason = "No mesh was delivered."
    report = SS.worker_report_of(str(study_id), int(build))
    summary = str(report.get("summary") or out.get("summary") or "").strip()
    if status == "not_delivered":
        summary = f"Not delivered: {reason}" + (f" {summary}" if summary else "")
    elif not summary:
        summary = summary_of(status, out.get("facts") or {})
    if status != "not_delivered" and out.get("caveat"):
        summary = f"{summary} {out['caveat']}".strip()
    facts = dict(out.get("facts") or {})
    if status != "not_delivered":
        facts.setdefault("seconds", round(time.monotonic() - t0, 1))   # (a fact: the ledger has no seconds field)
    fields: dict[str, Any] = {"status": status, "facts": facts, "summary": summary,
                              "started_at": started, "ended_at": SS.now_iso()}
    for k in ("steps", "tries", "pictures", "engine"):
        if out.get(k):
            fields[k] = out[k]
    try:
        SS._ledger().finish_build(sid, int(build), **fields)
    except Exception:  # noqa: BLE001 - the study's own record still says it
        logger.warning("study worker: build #%s was not finished in the ledger", build, exc_info=True)
    # THE SAME CHECKS AS ANY BUILD (18 Dec): the part's check list marked on this build's facts, written into its row,
    # before its round settles - the lead's "best = passes every check" reads them
    check_study_build(sid, int(build), st.get("limits") or [])
    SS.worker_finished(str(study_id), int(build), ok=status != "not_delivered", status=status,
                       numbers=fields["facts"], reason=reason if status == "not_delivered" else "")
    return {"status": status}


_SAID = {"passed": "Passed", "notes": "Passed with notes", "stopped": "Stopped"}


def count_words(n: float) -> str:
    """3400000 -> "3.4 M", 120000 -> "120 k", 950 -> "950"."""
    if n >= 1e6:
        return f"{n / 1e6:.1f} M".replace(".0 M", " M")
    if n >= 1e4:
        return f"{n / 1e3:.0f} k"
    return f"{int(n)}"


def summary_of(status: str, facts: Mapping[str, Any]) -> str:
    """The build's line when its worker wrote none: its status and the measured numbers that are there."""
    parts = []
    if isinstance(facts.get("cells"), int | float):
        parts.append(f"{count_words(float(facts['cells']))} cells")
    if isinstance(facts.get("worst_shape"), int | float):
        parts.append(f"worst shape {facts['worst_shape']:.2f}")
    head = _SAID.get(status, "Built")
    return head + (" at " + parts[0] if parts else "") + ("; " + "; ".join(parts[1:]) if len(parts) > 1 else "") + "."


def check_study_build(session_id: str, build: int, limits: list[Mapping[str, Any]] | None = None) -> list[dict] | None:
    """A study build checked as every build is (application/build_checks.check_build, the job-end path of a chat build):
    the part's check list - Opus's set_checks, else Hexera's defaults for the route - marked passed, failed or not
    measured on the build's facts and written into its ledger row; then THE STUDY'S OWN LIMITS (18 Dec) added as checks
    of the same shape ({name, field, op, limit, value, result}; not_measured where the build carries no number), so
    the Plot series, the study card and study_pick read one list. A limit the part's list already checks the same way
    is not repeated. None when not written (never raises). Only on the ledger itself: a test's own ledger port carries
    no check list."""
    from meshpipeline.application import build_ledger
    if SS._ledger() is not build_ledger:
        return None
    from meshpipeline.application import build_checks as BC
    rows = BC.check_build(str(session_id), int(build))
    if rows is None or not limits:
        return rows
    try:
        b = build_ledger.get_build(str(session_id), int(build))
        facts = dict(getattr(b, "facts", None) or {}) if b is not None else {}
        have = {(r["field"], r["op"], float(r["limit"])) for r in rows}
        specs = []
        for lim in limits:
            field, op, value = str(lim.get("field") or ""), str(lim.get("op") or ""), lim.get("value")
            if not isinstance(value, (int, float)) or isinstance(value, bool) or (field, op, float(value)) in have:
                continue
            label = BC.FIELDS.get(field, (field,))[0]
            specs.append({"name": f"{label} (study limit)", "field": field, "op": op, "limit": value})
        extra = BC.evaluate(specs, facts)
        if not extra:
            return rows
        both = rows + extra
        try:
            from meshpipeline.contracts.workspace import Check
            kept: list = [Check(**r) for r in both]
        except Exception:  # noqa: BLE001 - the same fields as dicts
            kept = both
        build_ledger.set_checks(str(session_id), int(build), kept)
        return both
    except Exception:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: the part's checks stand
        logger.warning("study worker: the study's limits were not written as checks on #%s", build, exc_info=True)
        return rows


# ================================================================================================== surface measures
#: the engine whose viewer hook measures each kind of delivered mesh (engines/registry: the pipeline job's own hook)
FEA_VIEWER, CFD_VIEWER = "gmsh", "bodyfit"


def measure_delivered(here: Path, mesh_path: Path, rec: Mapping[str, Any], bid: str, route: Any, *,
                      keep: Callable[[Path, str], Any] | None = None,
                      named: list[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """THE SURFACE FACTS A PIPELINE JOB'S BUILD GETS (cad_gap_max_mm, layer_cover_pct, y_plus_est_max,
    cells_across_min and the sizes), measured on this worker's delivered mesh the way a job's are: the mesh laid into a
    job-shaped workspace by the engineer's own delivery (fea_engineer / cfd_engineer `deliver`) and finalized by the
    engine's own finalize, as pipeline/executor does; then the engine's own viewer hook (package 03's measures run
    inside it) and render.surface_extras.summary_facts. Only what was measured: {} when nothing could be (logged), so
    a check on it reads not measured, never passed. `keep(ws, engine)` then runs on the same workspace (the build's
    downloads, keep_outputs); a keep that fails costs nothing measured."""
    from meshpipeline.render.surface_extras import summary_facts
    ws = here / "_measure"
    shutil.rmtree(ws, ignore_errors=True)
    ws.mkdir(parents=True)
    try:
        facts: dict[str, Any] = {}
        engine = CFD_VIEWER if mesh_path.name == "polyMesh" else FEA_VIEWER
        try:
            if engine == CFD_VIEWER:
                resp = _cfd_surface(ws, mesh_path, rec, bid, route)
            else:
                resp = _fea_surface(ws, mesh_path, rec, bid, route, named=named)
            facts = summary_facts(resp) if resp else {}
            _write_spreads(ws, resp)
        except Exception:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: the build stands; these facts read not measured
            logger.warning("study worker: the surface measures were not made on %s", bid, exc_info=True)
        if keep is not None:
            try:
                keep(ws, engine)
            except Exception:  # noqa: BLE001 - the build and its facts stand; its downloads are said as not kept
                logger.warning("study worker: the downloads of %s were not kept", bid, exc_info=True)
        return facts
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def _write_spreads(ws: Path, resp: Mapping[str, Any] | None) -> None:
    """The Plot view's spreads of this mesh (render/plot_spreads: counts only), written beside its outputs."""
    from meshpipeline.render import plot_spreads as PS
    try:
        if resp:
            (ws / PS.NAME).write_text(json.dumps({"v": PS.VERSION, **PS.spreads_of(resp)}), encoding="utf-8")
    except Exception:  # noqa: BLE001 - a plot is never worth the build
        logger.warning("study worker: the spreads were not written", exc_info=True)


def spreads_key(study_id: Any, build: int) -> str:
    from meshpipeline.render import plot_spreads as PS
    return study_key(study_id, build, PS.NAME)


def finalize_like_a_job(ws: Path, engine: str, route: Any) -> bool:
    """The engine's own finalize on the delivered workspace, called as pipeline/executor calls it (the manifest, the
    quality report, the review surface: what the job's delivery and its viewer read). False when it did not pass
    (logged); what it wrote stands."""
    from meshpipeline.engines.runtime import get_engine
    state = _route_state(route)
    flow = str(state.get("flow_topology") or "")
    try:
        out = get_engine(engine).finalize(str(ws), list(state.get("intake_patches") or []), engine,
                                          "internal flow" if flow == "internal" else "", flow == "internal",
                                          dict(state.get("engine_params") or {}), flow)
    except Exception:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL
        logger.warning("study worker: the %s finalize failed", engine, exc_info=True)
        return False
    ok = bool((out or {}).get("success")) if isinstance(out, Mapping) else False
    if not ok:
        logger.warning("study worker: the %s finalize did not pass: %s", engine,
                       str((out or {}).get("output") if isinstance(out, Mapping) else out)[:300])
    return ok


def _route_state(route: Any) -> Mapping[str, Any]:
    state = getattr(route, "state", None)
    return state if isinstance(state, Mapping) else {}


def _fea_surface(ws: Path, mesh: Path, rec: Mapping[str, Any], bid: str, route: Any, *,
                 named: list[Mapping[str, Any]] | None = None) -> dict | None:
    """A gmsh FEA mesh as an FEA job delivers it (write_delivery: metres, quality.json), the CAD beside it in metres
    (geometry.brep: what the distance to the CAD is measured against), then the gmsh engine's viewer hook."""
    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT
    from meshpipeline.engines.fea_engineer import EngineerJob
    from meshpipeline.engines.registry import get_spec
    job = EngineerJob()
    # (the faces the user named keep their roles in the delivered files, as a single run's do)
    job.named = list(named or [])
    job.deliver(ws, mesh, build=rec, report="", floor={}, delivered=bid)
    _stage_brep(ws, route)
    _stage_reference(ws, route)
    finalize_like_a_job(ws, FEA_VIEWER, route)
    hook = get_spec(FEA_VIEWER).viewer_surface
    return hook(ws, roles={}, units=COMPLETED_MESH_UNIT.value) if hook is not None else None


def _reference_names() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(files, folders) of the route's own staging a job's distance to the input is measured against
    (engines/cad_fidelity: inside a part the staged fluid boundary, else the uploaded surface in metres), as the
    staging names them."""
    from meshpipeline.cad.triangle_solid import SURFACE_FILE
    from meshpipeline.engines.bodyfit.internal import FLUID_BOUNDARY, STAGED_DIR
    return (SURFACE_FILE, FLUID_BOUNDARY), (STAGED_DIR,)


def _stage_reference(ws: Path, route: Any) -> None:
    """THE SURFACE THE DISTANCE TO THE INPUT IS MEASURED AGAINST, AS A JOB'S WORKSPACE HAS IT (19 Dec: a study build
    from a triangle file read "not measured"): the route's own staging (route.base: the uploaded surface in metres and,
    inside a part, the staged fluid boundary), else a part read from triangles (an STL in the route's units) written
    as input.stl in metres. A CAD part's B-rep is _stage_brep's. LOCAL FIX, NEVER FATAL: what cannot be laid reads
    not measured."""
    try:
        files, folders = _reference_names()
        surface = files[0]
        base = Path(str(getattr(route, "base", "") or ""))
        if str(getattr(route, "base", "") or "") and base.is_dir():
            for name in files:
                if (base / name).is_file() and not (ws / name).exists():
                    shutil.copy2(base / name, ws / name)
            for name in folders:
                if (base / name).is_dir() and not (ws / name).exists():
                    shutil.copytree(base / name, ws / name)
        cad = Path(str(getattr(route, "cad", "") or ""))
        if not (ws / surface).exists() and cad.is_file() and cad.suffix.lower() == ".stl":
            from meshpipeline.cad.stl_io import write_stl_binary
            from meshpipeline.engineer.gmsh_facts import surface_triangles
            k = float(getattr(route, "k", 1.0) or 1.0) * 1e-3
            write_stl_binary(ws / surface, surface_triangles(cad) * k)
    except Exception:  # noqa: BLE001 - the build stands; its distance to the input reads not measured
        logger.warning("study worker: the input surface was not laid beside the build", exc_info=True)


def _stage_brep(ws: Path, route: Any) -> None:
    """The part's CAD as geometry.brep in metres, as a job stages it. Left out when the part was read from triangles
    (_stage_reference lays its surface instead) or cannot be read again."""
    cad = Path(str(getattr(route, "cad", "") or ""))
    if not cad.is_file() or cad.suffix.lower() not in (".step", ".stp", ".iges", ".igs", ".brep", ".brp"):
        return
    import gmsh
    started = not gmsh.isInitialized()
    if started:
        gmsh.initialize(["-noenv"], interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("study_measure_cad")
        if cad.suffix.lower() in (".brep", ".brp"):
            # a B-rep carries no unit: the route's own millimetres per unit, to metres
            gmsh.model.occ.importShapes(str(cad))
            k = float(getattr(route, "k", 1.0) or 1.0) * 1e-3
            ents = gmsh.model.occ.getEntities(3) or gmsh.model.occ.getEntities(2)
            gmsh.model.occ.dilate(ents, 0, 0, 0, k, k, k)
        else:
            gmsh.option.setString("Geometry.OCCTargetUnit", "M")
            gmsh.model.occ.importShapes(str(cad))
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "geometry.brep"))
        gmsh.model.remove()
    finally:
        if started and gmsh.isInitialized():
            gmsh.finalize()


def _cfd_surface(ws: Path, polymesh: Path, rec: Mapping[str, Any], bid: str, route: Any) -> dict | None:
    """A hex core case as a CFD job delivers it (cfd_engineer.deliver_case: the case's files into the workspace), its
    manifest written with what the job's finalize records (the case's quality, the flow, each patch's role), then the
    hex core's viewer hook."""
    from meshpipeline.engines.cfd_engineer import CfdJob
    from meshpipeline.engines.registry import get_spec
    from meshpipeline.engines.workspace_facts import read_flow_topology
    CfdJob().deliver(ws, polymesh, build=rec, report="", floor={}, delivered=bid)
    _stage_reference(ws, route)
    state = _route_state(route)
    if finalize_like_a_job(ws, CFD_VIEWER, route) and (ws / "mesh_manifest.json").exists():
        manifest = json.loads((ws / "mesh_manifest.json").read_text(encoding="utf-8"))
        roles = {str(k): str(v) for k, v in (manifest.get("patch_types") or {}).items()} or patch_roles(ws, state)
        hook = get_spec(CFD_VIEWER).viewer_surface
        return hook(ws, roles=roles, units="m") if hook is not None else None
    q = json.loads((ws / "mesh_quality.json").read_text(encoding="utf-8")) if (ws / "mesh_quality.json").exists() \
        else {}
    flow = read_flow_topology(ws) or str(state.get("flow_topology") or "") or "external"
    roles = patch_roles(ws, state)
    (ws / "mesh_manifest.json").write_text(json.dumps({
        "mesh_units": "m", "mesh_mode": CFD_VIEWER, "flow_topology": flow, "patch_types": roles, "quality": q,
        "cell_count": q.get("cells")}, default=str), encoding="utf-8")
    hook = get_spec(CFD_VIEWER).viewer_surface
    return hook(ws, roles=roles, units="m") if hook is not None else None


def patch_roles(ws: Path, state: Mapping[str, Any] | None = None) -> dict[str, str]:
    """Each boundary patch's role, as the job's manifest gives it: the user's named patches (intake_patches) first;
    else the mesh's own boundary types - a wall is a wall, the far field (bodyfit_spec far_name) is the far field, an
    opening named inlet or outlet is that, the rest a patch."""
    from meshpipeline.engines.bodyfit.polymesh_surface import read_boundary_patches
    given = {str(p.get("name")): str(p.get("type")) for p in (state or {}).get("intake_patches") or []
             if isinstance(p, Mapping) and p.get("name") and p.get("type")}
    spec_path = ws / "bodyfit_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8")) if spec_path.exists() else {}
    far = str(spec.get("far_name") or "")
    roles: dict[str, str] = {}
    for p in read_boundary_patches(ws / "constant" / "polyMesh"):
        name, kind = str(p["name"]), str(p.get("type") or "").lower()
        low = name.lower()
        if name in given:
            roles[name] = given[name]
        elif kind == "wall":
            roles[name] = "wall"
        elif name == far:
            roles[name] = "farfield"
        elif "inlet" in low:
            roles[name] = "inlet"
        elif "outlet" in low:
            roles[name] = "outlet"
        else:
            roles[name] = "patch"
    return roles


def held_to_ceiling(out: dict, ceiling: int) -> dict:
    """THE CELL CAP (spec 6.2), AS A CAVEAT (NODE-1): a mesh that came out past the ceiling (CELL_BUILD_WITHOUT_ASKING,
    or the count the user typed) is already built and valid, so it is delivered with notes and its count said - never
    thrown away for its size. The cap itself is kept where it saves work: before a build, in the plan."""
    cells = (out.get("facts") or {}).get("cells")
    if isinstance(cells, int | float) and cells > ceiling and out.get("status") in ("passed", "notes"):
        out = {**out, "status": "notes", "facts": {**(out.get("facts") or {}), "past_ceiling": int(ceiling)},
               "caveat": f"It came out at {int(cells):,} cells, past the {int(ceiling):,} a build may have without "
                         "a count the user typed. It is delivered as built; type a count to hold it lower."}
    return out


# ================================================================================================== the engineer
def worker_dir(session_id: str, study_id: str, build: int) -> Path:
    import meshpipeline.settings.runtime as rtcfg
    return Path(rtcfg.JOBS_DIR) / str(session_id) / "study" / str(study_id) / f"w{int(build)}"


def as_worker_record(here: Path, brief: Mapping[str, Any], purpose: str = "fea",
                     base: tuple[Path, str] | None = None) -> None:
    """The part's record turned into this worker's own: the part's scene and named faces kept, the conversation,
    builds and commands cleared, and the brief's commands set as its commands - so it starts from them alone. A part
    with no record yet (never talked about) gets a fresh one, on the engine its purpose starts on.

    A REWORK (brief.rework_of = n, spec 6.8: a region trial or the joining build): `base` is (the engineer folder that
    holds build #n, its id there). That build is copied in as the worker's own, with its files, and its commands come
    first, so the reworks go on its mesh through the engineer's own rework path; every "#n" in a rework's base is its
    id here."""
    from meshpipeline.engineer import catalog as CAT
    path = here / "session.json"
    s = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    keep = {"purpose": purpose, "engine": CAT.default_engine(str(s.get("purpose") or purpose))}
    keep.update({k: s[k] for k in ("purpose", "engine", "scene_from", "unit", "named", "groups") if k in s})
    from meshpipeline.application import build_commands as BC
    read, bad = BC.as_commands(brief.get("commands") or [])
    if bad:
        logger.warning("study worker: brief commands not read, left out: %s", json.dumps(bad, default=str)[:400])
    commands = [c for c in read if c.get("op") != "engine"]
    builds: dict[str, Any] = {}
    next_build = 1
    if base is not None:
        folder, bid = base
        n = rework_base(brief)
        entry, base_commands = _take_base(Path(folder), str(bid), here)
        builds[str(bid)] = entry
        next_build = _after(str(bid))
        for c in commands:
            if c.get("op") == "rework" and str(c.get("base") or "").lstrip("#") == str(n):
                c["base"] = str(bid)
        commands = base_commands + commands
        if entry.get("engine"):
            keep["engine"] = str(entry["engine"])
    for i, c in enumerate(commands, 1):
        c["id"] = f"C{i}"
    s = {**{"engine_as_asked": False, "messages": [], "said": [], "looks": {}, "builds": {}, "turns": [],
            "delivered": None, "proposed_engine": None, "chat": [], "card_plan": "", "plan_to_build": False},
         **keep, "builds": builds, "controls": commands, "next_control": len(commands) + 1,
         "next_build": next_build}
    if brief.get("engine"):
        s["engine"] = str(brief["engine"])
        s["engine_as_asked"] = True
    here.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(s, indent=1, default=str), encoding="utf-8")


# ================================================================================================== the base build
#: what a worker keeps of its delivered build, so a later trial or joining build can rework it (spec 6.8)
BASE_FILE = "base.tar.gz"
#: the base's own record beside its files, in that archive
BASE_RECORD = "base.json"


class BaseMissing(Exception):
    """Build #n cannot be had here; the message says why in plain words."""


def rework_base(brief: Mapping[str, Any]) -> int | None:
    """The ledger number of the build this brief reworks: brief.rework_of, else the one "#n" its reworks name."""
    n = brief.get("rework_of")
    if isinstance(n, int) and not isinstance(n, bool):
        return n
    if isinstance(n, str) and n.lstrip("#").isdigit():
        return int(n.lstrip("#"))
    named = {str(c.get("base") or "") for c in brief.get("commands") or []
             if isinstance(c, Mapping) and c.get("op") == "rework"}
    nums = {int(b.lstrip("#")) for b in named if b.startswith("#") and b[1:].isdigit()}
    return nums.pop() if len(nums) == 1 else None


def _after(bid: str) -> int:
    """The worker's next build number after the base's id ("b7" -> 8), so the base keeps its own id."""
    digits = "".join(ch for ch in bid if ch.isdigit())
    return int(digits) + 1 if digits else 1


def _repoint(value: Any, here: Path) -> Any:
    """A path written on another machine pointed at this folder (from builds/ or scene/ on), when that file is here."""
    if not isinstance(value, str):
        return value
    v = value.replace("\\", "/")
    for part in ("/builds/", "/scene/"):
        at = v.rfind(part)
        if at >= 0:
            moved = here / v[at + 1:]
            return str(moved) if moved.exists() else value
    return value


def _take_base(folder: Path, bid: str, here: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build `bid` of the engineer folder copied into this worker's folder: its record entry (paths pointed here) and
    the commands that made it from the CAD (its reworks left out), so "other commands changed since the base" is false
    and the route takes the reworks on its mesh."""
    rec_path = folder / "session.json"
    if not rec_path.exists():
        rec_path = folder / BASE_RECORD
    src = json.loads(rec_path.read_text(encoding="utf-8"))
    entry = dict((src.get("builds") or {}).get(bid) or {})
    if not entry:
        raise BaseMissing(f"its record has no build {bid}")
    dest = here / "builds" / bid
    if (folder / "builds" / bid).is_dir():
        shutil.copytree(folder / "builds" / bid, dest, dirs_exist_ok=True)
    if not dest.is_dir():
        raise BaseMissing(f"its build {bid} left no files")
    for k in ("mesh_path", "facts_path", "arrays_path"):
        if entry.get(k):
            entry[k] = _repoint(entry[k], here)
    job_path = dest / "job.json"
    job: dict[str, Any] = {}
    if job_path.exists():
        job = json.loads(job_path.read_text(encoding="utf-8"))
        job = {k: _repoint(v, here) for k, v in job.items()}
        if job.get("scene") and not Path(str(job["scene"])).exists() and (here / "scene" / "scene.json").exists():
            job["scene"] = str(here / "scene" / "scene.json")
        job_path.write_text(json.dumps(job, indent=1, default=str), encoding="utf-8")
    made = job.get("controls") if isinstance(job.get("controls"), list) else entry.get("controls") or []
    base_commands = [{k: v for k, v in dict(c).items() if k != "id"} for c in made
                     if isinstance(c, Mapping) and c.get("op") not in ("rework", "engine")]
    return entry, base_commands


_base_fetch: Callable[[str, int, Path], tuple[Path, str]] | None = None


def use_base_fetch(fetch: Callable[[str, int, Path], tuple[Path, str]] | None) -> Callable | None:
    """Install how a worker gets build #n's folder (tests: a fake; None: the ledger, the store and the job's
    workspace). Returns the one it replaces."""
    global _base_fetch
    old, _base_fetch = _base_fetch, fetch
    return old


def base_folder(session_id: str, n: int, dest: Path) -> tuple[Path, str]:
    """(an engineer folder holding build #n of the part, the build's id there). A study build comes from what its
    worker kept (BASE_FILE); a build of the chat from its job's engineer folder (that job's workspace on this machine,
    else its review seed). Raises BaseMissing with the reason."""
    if _base_fetch is not None:
        return _base_fetch(str(session_id), int(n), dest)
    row = SS._ledger().get_build(str(session_id), int(n))
    if row is None:
        raise BaseMissing(f"the part has no build #{int(n)}")
    if row.study_id:
        import tarfile
        dest.mkdir(parents=True, exist_ok=True)
        tgz = dest / BASE_FILE
        try:
            _store().download_file(object_key=study_key(row.study_id, int(n), BASE_FILE), destination=tgz)
        except Exception as exc:  # noqa: BLE001 - said as the reason
            raise BaseMissing(f"build #{int(n)} kept no mesh to rework ({type(exc).__name__})") from exc
        with tarfile.open(tgz, "r:gz") as tar:
            tar.extractall(dest, filter="data")
        tgz.unlink(missing_ok=True)
        meta = json.loads((dest / BASE_RECORD).read_text(encoding="utf-8"))
        return dest, str(meta.get("delivered") or "")
    if row.job_id:
        from meshpipeline.engines import fea_engineer as FE
        folder = FE._parent_folder(str(row.job_id))
        if folder is None:
            raise BaseMissing(f"the files of build #{int(n)} are not on this machine or in its seed")
        got = json.loads((folder / "session.json").read_text(encoding="utf-8"))
        bid = str(got.get("delivered") or "")
        if not bid:
            raise BaseMissing(f"build #{int(n)} delivered no mesh")
        return folder, bid
    raise BaseMissing(f"build #{int(n)} has no mesh yet")


#: the record entry of a build fetched for the chat, beside its files (ledger_entry)
LEDGER_ENTRY = "entry.json"


def ledger_entry(session_id: str, n: int, root: Path) -> dict[str, Any] | None:
    """BUILD #n OF THE PART FOR THE CHAT'S ENGINEER (19 Dec): the record entry of its delivered mesh, its files on this
    machine - a family or study build's from what its worker kept (base_folder), a chat build's from its job's folder -
    so the chat's looks read any build of the part, not only the ones its own record made. Fetched once, into
    root/b<n>/. None when the build kept no mesh to read here."""
    here = Path(root) / f"b{int(n)}"
    done = here / LEDGER_ENTRY
    if done.exists():
        return json.loads(done.read_text(encoding="utf-8"))
    try:
        folder, bid = base_folder(str(session_id), int(n), here)
    except BaseMissing as exc:
        logger.info("study workers: build #%s of %s is not readable here: %s", n, session_id, exc)
        return None
    rec = folder / "session.json"
    if not rec.exists():
        rec = folder / BASE_RECORD
    src = json.loads(rec.read_text(encoding="utf-8")) if rec.exists() else {}
    entry = dict((src.get("builds") or {}).get(bid) or {})
    for k in ("mesh_path", "facts_path", "arrays_path"):
        if entry.get(k):
            entry[k] = _repoint(entry[k], folder)
    if not entry.get("ok") or not entry.get("facts_path") or not Path(str(entry["facts_path"])).exists():
        logger.info("study workers: build #%s of %s kept no measured mesh", n, session_id)
        return None
    entry["part_build"] = int(n)
    here.mkdir(parents=True, exist_ok=True)
    done.write_text(json.dumps(entry, default=str), encoding="utf-8")
    return entry


def keep_base(here: Path, bid: str, study: Mapping[str, Any], build: int) -> str:
    """The delivered build's whole folder and its record entry kept under the study, so a later trial or joining build
    can rework it. '' when not kept (that later worker then says the base could not be read)."""
    import tarfile
    import tempfile
    s = json.loads((here / "session.json").read_text(encoding="utf-8"))
    entry = (s.get("builds") or {}).get(bid)
    if not entry or not (here / "builds" / bid).is_dir():
        return ""
    key = study_key(study["id"], build, BASE_FILE)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            meta = Path(tmp) / BASE_RECORD
            meta.write_text(json.dumps({"delivered": bid, "builds": {bid: entry}}, default=str), encoding="utf-8")
            tgz = Path(tmp) / BASE_FILE
            with tarfile.open(tgz, "w:gz") as tar:
                tar.add(meta, arcname=BASE_RECORD)
                tar.add(here / "builds" / bid, arcname=f"builds/{bid}")
            _store().upload_file(local_path=tgz, object_key=key, content_type="application/gzip")
        return key
    except Exception:  # noqa: BLE001 - the build stands; only a rework of it would miss its files
        logger.warning("study worker: build #%s was not kept for a rework", build, exc_info=True)
        return ""


def brief_words(study: Mapping[str, Any], brief: Mapping[str, Any], build: int, round_n: int) -> str:
    """What the worker reads first: who it is, the study's aim and limits as the lead set them, its mode, the cap, the
    lead's note, and how to report. Every value comes from the record; nothing here reads a word."""
    lines = [f"[You are a worker engineer of the study \"{study.get('name') or 'study'}\": build #{build} of round "
             f"{round_n}. Nobody reads your messages but the lead engineer; the user approved this study's plan, so "
             "build now with no question.]",
             "Your commands are already set (look_plan shows them). " + MODE_WORDS.get(str(brief.get("mode")), ""),
             f"Never past {int(brief.get('cell_ceiling') or SS.cell_ceiling(study)):,} cells."]
    if study.get("aim"):
        lines.append("The study's aim: " + json.dumps(study["aim"]))
    if study.get("limits"):
        lines.append("Its limits: " + json.dumps(study["limits"]))
    if brief.get("base_id"):
        lines.append(f"You rework build #{rework_base(brief)} (its id here: {brief['base_id']}): its commands and mesh "
                     "are yours, and the rework commands are set on it. Every element outside the areas stays as it "
                     "was.")
    if brief.get("held"):
        lines.append("Held by the cap: " + "; ".join(brief["held"]) + ".")
    if brief.get("note"):
        lines.append("The lead's note: " + str(brief["note"]))
    want = list(brief.get("report") or []) or list(study.get("card_numbers") or [])
    if want:
        lines.append("Measure and report: " + ", ".join(want) + ".")
    lines.append("When the mesh is ready: call report_to_lead with everything the lead should know - a short summary, "
                 "every bad spot you found, what you fixed, what you left, and the pictures of those spots (their look "
                 "ids) - then deliver with report as always. Your whole record and every picture are kept for the "
                 "lead too.")
    return "\n".join(lines)


def _session_info(session_id: str) -> tuple[dict | None, str, list[dict[str, str]], dict]:
    """The part's upload (the chat's source payload), its purpose ("fea" or "cfd"), the faces the user named with a
    role (fea_engineer.named_roles of its intake patches) and a CFD session's flow through a part
    (engineer_chat.flow_of: {} round a body), from the session row."""
    from concurrent.futures import ThreadPoolExecutor

    async def read() -> tuple[dict | None, str, list[dict[str, str]], dict]:
        from meshpipeline.application.engineer_chat import flow_of, purpose_of
        from meshpipeline.application.engineer_followup import _own_db
        from meshpipeline.contracts.geometry_source import GeometrySourceRef
        from meshpipeline.persistence.repositories.session_repository import SessionRepository
        async with _own_db() as db:
            row = await SessionRepository().get_internal(db, uuid.UUID(str(session_id)))
            if row is None:
                return None, "fea", [], {}
            from meshpipeline.engines.fea_engineer import named_roles
            src = row.geometry_source            # (loaded with the row: lazy="selectin")
            purpose = purpose_of(row)
            named = [] if purpose == "cfd" else named_roles({"intake_patches": row.intake_patches})
            return ((GeometrySourceRef.from_row(src).to_payload() if src is not None else None), purpose, named,
                    flow_of(row))
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(read())).result(timeout=60)


def engineer_runner(*, study: Mapping[str, Any], build: int, round_n: int, brief: dict, doing) -> dict:
    """The worker's turn on the engineer: the part's record restored into the worker's own folder and made its own,
    the part read as the chat reads it, one build turn from the brief, the record kept under the worker's key."""
    from meshpipeline.application.engineer_part import talk_part
    from meshpipeline.engineer import record as REC
    from meshpipeline.engineer.ports import router_checker, router_engineer
    from meshpipeline.engineer.session import Caps, EngineerSession
    from meshpipeline.engines import fea_engineer as FE

    sid, owner = str(study["session_id"]), str(study["owner_id"])
    key = cfg.WORKER_KEY.format(sid=sid, build=int(build))
    here = worker_dir(sid, study["id"], build)
    shutil.rmtree(here, ignore_errors=True)
    here.mkdir(parents=True, exist_ok=True)
    try:
        doing("Reading the part", step=1, of=STEPS)
        info = _session_info(sid)
        source, purpose, flow = info[0], info[1], info[3]
        REC.restore(sid, here)
        # THE FACES THE USER NAMED WITH A ROLE (19 Dec: every route the same in single, family and study): read with the
        # session, else as the part's conversation last told them to Opus; the worker is told them and its check holds
        # each as a group in the solver files, as a single run's does
        named = list(info[2]) if len(info) > 2 else []
        if not named and str(purpose).startswith("fea"):
            told = json.loads((here / "session.json").read_text(encoding="utf-8")).get("named_told") \
                if (here / "session.json").exists() else None
            named = [dict(n) for n in told or [] if isinstance(n, Mapping) and n.get("name")]
        n = rework_base(brief)
        base = None
        if n is not None:
            doing(f"Reading build #{n}", step=1, of=STEPS)
            try:
                base = base_folder(sid, n, here / "_base")
            except BaseMissing as why:
                return {"status": "not_delivered", "facts": {}, "summary": "",
                        "reason": f"Its base, build #{n}, could not be read here: {why}."}
            brief = {**brief, "base_id": base[1]}
        as_worker_record(here, brief, purpose, base)
        shutil.rmtree(here / "_base", ignore_errors=True)
        part = talk_part(here, sid, source, purpose, lambda w: doing(w, step=1, of=STEPS), flow=flow)
        caps = Caps(rebuilds=0) if brief.get("mode") == "as_set" else Caps()
        # (the seam's handler fields: a worker's tools and hooks know it is a worker of this study, on this part)
        session = EngineerSession(here, purpose=purpose, routes={part.name: part.route},
                                  engineer=router_engineer(key, owner), checker=router_checker(key, owner),
                                  final_check=FE.with_named_check(part.check, named), caps=caps,
                                  session_id=sid, role="worker",
                                  brief={**brief, "study_id": study["id"], "build": int(build),
                                         "round": int(round_n), "session_id": sid})
        seen = {"step": 1}

        def on_tool(words: str) -> None:
            w = str(words or "")
            if session.t.get("builds"):
                seen["step"] = max(seen["step"], 3)
            elif w.lower().startswith(("build", "mesh")):
                seen["step"] = max(seen["step"], 2)
            doing(w.rstrip("….") or "Working", step=seen["step"], of=STEPS)
        session.on_tool = on_tool
        words = brief_words(study, brief, build, round_n)
        if named:
            words += FE.named_said(named)
            session.s["named_told"] = named
        out = asyncio.run(session.turn(words))
        session.save()
        REC.save(here, key)
        rec = session.s["builds"].get(str(out.delivered or ""), {}) if out.delivered else {}
        if out.delivered:
            keep_commands(study, build, list(brief.get("commands") or []), list(rec.get("controls") or []))
        doing("Reporting", step=STEPS, of=STEPS)
        result = facts_of_record(rec, session.s.get("controls") or [])
        result["tries"] = [{"id": b, "kept": b == out.delivered,
                            "why": str(session.s["builds"].get(b, {}).get("note") or "")[:200]}
                           for b in session.t.get("builds") or []]
        # THE LEAD SEES EVERYTHING (18 Dec): every picture the worker drew kept under the study, and its whole record
        # (application/worker_records), whatever its report_to_lead said; the build card shows the ones it chose
        report = SS.worker_report_of(study["id"], build)
        kept = WR.keep_all_pictures(here, study, build, session.s.get("looks"), report.get("pictures"))
        result["pictures"] = WR.build_pictures(kept)
        record = {**WR.record_of(session, out.delivered, study, build, report), "pictures": kept}
        if out.mesh_path and Path(out.mesh_path).exists():
            if Path(out.mesh_path).is_file():
                keep_mesh(Path(out.mesh_path), study, build)
            keep_base(here, str(out.delivered or ""), study, build)
            # THE SAME SURFACE FACTS AND THE SAME DOWNLOADS AS A JOB'S BUILD (18 Dec): the mesh delivered and finalized
            # as a job's, measured (distance to the CAD, layer cover, y+ estimate, cells across), then its downloads
            # planned by the job's own planner and kept under the study build (Fluent, OpenFOAM case, decks, bundle)
            doing("Measuring the mesh", step=STEPS, of=STEPS)
            result["facts"].update(measure_delivered(
                here, Path(out.mesh_path), rec, str(out.delivered or ""), part.route,
                keep=lambda ws, engine: keep_outputs(ws, engine, study, build), named=named))
            misses = list(rec.get("final_check") or [])
            result["status"] = "notes" if misses else "passed"
        else:
            result["status"] = "stopped" if SS.stopping(study["id"]) else "not_delivered"
            result["reason"] = ("Stopped by the user." if result["status"] == "stopped" else
                                _no_mesh_reason(session, rec))
        result["summary"] = ""
        WR.keep_record({**record, "status": result["status"], "reason": str(result.get("reason") or ""),
                        "facts": dict(result.get("facts") or {})}, study, build)
        return result
    finally:
        # the record is kept in the store; the folder's meshes are kept under the study (keep_mesh)
        shutil.rmtree(here, ignore_errors=True)


def _no_mesh_reason(session: Any, rec: Mapping[str, Any]) -> str:
    err = str(rec.get("error") or "").strip().splitlines()
    if err:
        return f"The mesher stopped: {err[-1][:200]}"
    if not session.t.get("builds"):
        return "Its engineer built nothing."
    return "Its engineer delivered no mesh."


# ================================================================================================== facts
def _num(v: Any) -> float | int | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return v


def _put(out: dict[str, Any], key: str, v: Any) -> None:
    n = _num(v)
    if n is not None:
        out[key] = n


_WHOLE = (None, "", "all", "everywhere", "part", "whole")


def _on_parts(where: Any) -> bool:
    """A command placed only on parts by id ("P1", ["P1", "P2"])."""
    items = where if isinstance(where, list | tuple) else [where]
    return bool(items) and all(isinstance(w, str) and len(w) > 1 and w[0] == "P" and w[1:].isdigit() for w in items)


def _whole(where: Any) -> bool:
    """A command placed on the whole part: no place, "all", or a list of only that (["all"])."""
    if isinstance(where, list | tuple):
        return bool(where) and all(_whole(w) for w in where)
    if isinstance(where, Mapping):
        return where.get("all") is True or where.get("kind") in ("all", "part")
    return where in _WHOLE


def facts_of_record(rec: Mapping[str, Any], controls: list[Mapping[str, Any]]) -> dict[str, Any]:
    """The build's flat facts (contract 8.2) from the engineer's record: the settings it built with and the numbers
    it measured. A key not measured is absent, never null or 0."""
    facts: dict[str, Any] = {}
    on_parts: list[float] = []
    for c in rec.get("controls") or controls or []:
        op = c.get("op")
        if op == "size" and _whole(c.get("where")):
            _put(facts, "base_size_mm", c.get("size_mm"))
        elif op == "size" and _on_parts(c.get("where")) and _num(c.get("size_mm")):
            on_parts.append(float(_num(c.get("size_mm"))))
        elif op == "growth":
            _put(facts, "growth", c.get("rate"))
        elif op == "layers":
            _put(facts, "layers", c.get("count"))
            _put(facts, "first_layer_mm", c.get("first_mm"))
    if "base_size_mm" not in facts and on_parts:
        # A SIZE SET BY PART (Opus writes ["P1"] on a one-part model): the coarsest part size is the base size, so a
        # build always says the size it was built at (19 Dec, fam-number-guard's plate study: no base size recorded)
        _put(facts, "base_size_mm", max(on_parts))
    n = rec.get("numbers") or {}
    _put(facts, "cells", n.get("elements") if n.get("elements") is not None else rec.get("elements") or None)
    _put(facts, "nodes", n.get("nodes"))
    q = n.get("quality") or {}
    _put(facts, "worst_shape", q.get("min"))
    _put(facts, "under_floor", n.get("under_floor") if n.get("under_floor") is not None else q.get("under_limit"))
    sz = n.get("size_mm") or {}
    _put(facts, "size_min_mm", sz.get("min"))
    _put(facts, "size_median_mm", sz.get("median"))
    _put(facts, "size_max_mm", sz.get("max"))
    out: dict[str, Any] = {"facts": facts}
    if rec.get("engine"):
        out["engine"] = str(rec["engine"])
    if _num(rec.get("seconds")):
        out["steps"] = [{"name": "Building the mesh", "seconds": round(float(rec["seconds"]), 1), "reused": False}]
    return out


# ================================================================================================== kept in the store
def study_key(study_id: str, build: int, name: str) -> str:
    """Where a study build's own files are kept: its mesh, its downloads, its worker's record and every picture."""
    return f"studies/{study_id}/b{int(build)}/{name}"


#: a study build's commands: what its brief set and what its delivered mesh was built with (the worker's fixes are the
#: difference - a family's shared fix is made from them, application/version_service.level_fixes)
COMMANDS_FILE = "commands.json"


def keep_commands(study: Mapping[str, Any], build: int, brief: list[Any], delivered: list[Any]) -> str:
    """The brief's commands and the delivered mesh's, kept under the study build. '' when not kept (that build's fix
    then reads as not known, never as none)."""
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / COMMANDS_FILE
            f.write_text(json.dumps({"brief": brief, "delivered": delivered}, default=str), encoding="utf-8")
            key = study_key(study["id"], build, COMMANDS_FILE)
            _store().upload_file(local_path=f, object_key=key, content_type="application/json")
        return key
    except Exception:  # noqa: BLE001 - the build stands; only its fix is not known
        logger.warning("study worker: the commands of build #%s were not kept", build, exc_info=True)
        return ""


def kept_commands(study_id: str, build: int) -> dict[str, Any] | None:
    """{"brief", "delivered"} of a study build, as its worker kept them; None when none were kept."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="study_commands_") as tmp:
        dest = Path(tmp) / COMMANDS_FILE
        try:
            _store().download_file(object_key=study_key(study_id, build, COMMANDS_FILE), destination=dest)
            got = json.loads(dest.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - not kept: not known
            return None
    return got if isinstance(got, dict) else None


def _store() -> Any:
    from meshpipeline.contracts.object_storage import get_object_store
    return get_object_store()


def keep_mesh(mesh: Path, study: Mapping[str, Any], build: int) -> str:
    """The delivered mesh kept under the study (a worker's folder is gone when its turn ends). '' when not kept."""
    key = study_key(study["id"], build, "mesh" + mesh.suffix)
    try:
        _store().upload_file(local_path=mesh, object_key=key, content_type="application/octet-stream")
        return key
    except Exception:  # noqa: BLE001 - the build's facts stand; its mesh is said as not kept
        logger.warning("study worker: the mesh of build #%s was not kept", build, exc_info=True)
        return ""


#: the record of a study build's downloads, kept beside them: {engine, outputs: [{artifact_type, logical_key,
#: storage_key, size_bytes}]} - the rows a job's artifacts give the build's outputs route
OUTPUTS_FILE = "outputs.json"


def build_uuid(study_id: str, build: int) -> uuid.UUID:
    """The id the job's planner names a study build's files by (it is never a job's)."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"hexera:study:{study_id}:b{int(build)}")


def keep_outputs(ws: Path, engine: str, study: Mapping[str, Any], build: int) -> list[dict[str, Any]]:
    """A STUDY BUILD'S DOWNLOADS, AS A JOB'S (18 Dec): the job's own planner (application/artifact_uploader: the
    solver files the mesher wrote - the Fluent mesh, the OpenFOAM case and EnSight zips, an FEA mesh's decks - and the
    bundle, in the job's own archive) on the finalized workspace, each offered file uploaded and checked as the job
    uploads it, under the study build (studies/{study}/b{n}/outputs/<the job's own file name>), and their record
    (OUTPUTS_FILE) beside them. The viewer's own payloads are not offered and not kept. Returns the rows kept."""
    from meshpipeline.application import artifact_uploader as AU
    from meshpipeline.application.build_ledger_data import output_kind
    from meshpipeline.application.viewer_payload import VIEWER_LOGICAL_KEY
    store = _store()
    scratch: list[Path] = []
    rows: list[dict[str, Any]] = []
    viewed = False
    try:
        plan = AU.plan_artifacts(build_uuid(study["id"], build), ws, scratch, engine)
        names: set[str] = set()
        for p in plan:
            t = p.artifact_type.value
            if p.logical_key == VIEWER_LOGICAL_KEY and p.local_path.is_file():
                # THE 3D VIEW, AS A JOB'S (19 Dec): the job's own viewer payload kept as the build's view
                viewed = bool(put_view(p.local_path, study["id"], build))
                continue
            if output_kind(t, p.logical_key) is None:
                continue
            if p.chunks is None and not (p.local_path.is_file() and not p.local_path.is_symlink()):
                continue
            name = Path(p.object_key).name
            if name in names:
                name = f"{p.logical_key}_{name}"
            names.add(name)
            q = replace(p, object_key=study_key(study["id"], build, f"outputs/{name}"))
            try:
                stored = AU.upload_planned(store, q, scratch_dir=ws)
            except Exception:  # noqa: BLE001 - one download not kept never costs the others
                logger.warning("study worker: %s of build #%s was not kept", name, build, exc_info=True)
                continue
            rows.append({"artifact_type": t, "logical_key": p.logical_key, "storage_key": stored.object_key,
                         "size_bytes": stored.size_bytes})
    finally:
        if not viewed:
            # (the planner stopped before its viewer payload, or made none: the view made here, as the job makes it)
            keep_view(ws, study["id"], build)
        for f in scratch:
            Path(f).unlink(missing_ok=True)
    spreads = ws / Path(spreads_key(study["id"], build)).name
    if spreads.is_file():
        try:
            store.upload_file(local_path=spreads, object_key=spreads_key(study["id"], build),
                              content_type="application/json")
        except Exception:  # noqa: BLE001 - a plot is never worth the downloads
            logger.warning("study worker: the spreads of build #%s were not kept", build, exc_info=True)
    record = ws / OUTPUTS_FILE
    record.write_text(json.dumps({"engine": engine, "outputs": rows}, default=str), encoding="utf-8")
    store.upload_file(local_path=record, object_key=study_key(study["id"], build, OUTPUTS_FILE),
                      content_type="application/json")
    return rows


def view_key(study_id: str, build: int) -> str:
    """Where a study build's 3D view is kept: its viewer payload, the same shape as a job's (application/build_mesh)."""
    from meshpipeline.application.build_mesh import VIEW_FILE
    return study_key(study_id, build, VIEW_FILE)


def put_view(path: Path, study_id: str, build: int) -> str:
    """A viewer payload file kept as the study build's view. '' when not kept (logged)."""
    try:
        _store().upload_file(local_path=Path(path), object_key=view_key(study_id, build),
                             content_type="application/json")
        return view_key(study_id, build)
    except Exception:  # noqa: BLE001 - the build stands; its view is made again on the first read
        logger.warning("study worker: the 3D view of build #%s was not kept", build, exc_info=True)
        return ""


def keep_view(ws: Path, study_id: str, build: int) -> str:
    """The delivered workspace's viewer payload, made as the job's planner makes it (application/viewer_payload; an
    FEA mesh whose surface cannot be drawn gets the job's own FEA fallback), kept as the build's view. '' when none."""
    from meshpipeline.application.artifact_uploader import fea_viewer_fallback, is_fea_workspace
    from meshpipeline.application.viewer_payload import build_viewer_payload
    try:
        try:
            payload = build_viewer_payload(ws)
        except Exception as exc:  # noqa: BLE001 - only an FEA mesh has a fallback view
            if not is_fea_workspace(ws):
                raise
            payload = fea_viewer_fallback(ws, f"{type(exc).__name__}: {exc}")
        out = ws / "_view.json"
        out.write_text(json.dumps(payload, sort_keys=True, default=str), encoding="utf-8")
        try:
            return put_view(out, study_id, build)
        finally:
            out.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL
        logger.warning("study worker: no 3D view was made for build #%s", build, exc_info=True)
        return ""


def _kept(key: str) -> bool:
    try:
        return bool(_store().exists(object_key=key))
    except Exception:  # noqa: BLE001
        return False


def remake_view(study_id: str, build: int) -> dict[str, Any]:
    """THE BACKFILL OF A STUDY BUILD'S VIEW (19 Dec): a build delivered before its worker kept its 3D view gets it now,
    from the mesh the worker kept (BASE_FILE, else its mesh file), delivered and finalized as a job's - the same steps
    as measure_delivered - then its viewer payload kept (and its downloads and spreads, when those were not kept
    either). Never raises: {"status": "made" | "kept already" | "failed", "reason"}; a failure is marked, so a read
    stops waiting and says so."""
    import tempfile

    from meshpipeline.application import build_mesh as BM
    st = SS._store().get(str(study_id))
    if st is None:
        return {"status": "failed", "reason": "no such study"}
    study = {"id": str(st["id"]), "session_id": str(st["session_id"])}
    n = int(build)
    if _kept(view_key(study["id"], n)):
        return {"status": "kept already"}
    try:
        import meshpipeline.settings.runtime as rtcfg
        root = Path(rtcfg.JOBS_DIR)
        root.mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001 - any scratch folder will do
        root = None
    reason = ""
    with tempfile.TemporaryDirectory(prefix="study_view_", dir=str(root) if root else None) as tmp:
        here = Path(tmp)
        try:
            mesh, rec, bid = _kept_mesh(study, n, here)
            ws = here / "_measure"
            ws.mkdir(parents=True)
            resp = (_cfd_surface if mesh.name == "polyMesh" else _fea_surface)(ws, mesh, rec, bid, None)
            engine = CFD_VIEWER if mesh.name == "polyMesh" else FEA_VIEWER
            _write_spreads(ws, resp)
            if not _kept(study_key(study["id"], n, OUTPUTS_FILE)):
                keep_outputs(ws, engine, study, n)        # (keeps the view and the spreads too)
            else:
                keep_view(ws, study["id"], n)
                spreads = ws / Path(spreads_key(study["id"], n)).name
                if spreads.is_file() and not _kept(spreads_key(study["id"], n)):
                    _store().upload_file(local_path=spreads, object_key=spreads_key(study["id"], n),
                                         content_type="application/json")
            if _kept(view_key(study["id"], n)):
                logger.info("study worker: the 3D view of build #%s (study %s) was made from its kept mesh", n,
                            study["id"])
                return {"status": "made"}
            reason = "no 3D view could be drawn from its mesh"
        except BaseMissing as why:
            reason = str(why)
        except Exception as exc:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL
            logger.warning("study worker: the 3D view of build #%s was not remade", n, exc_info=True)
            reason = f"its mesh could not be read ({type(exc).__name__})"
    try:
        from meshpipeline.render.grid_payload import put_json_at
        put_json_at(study_key(study["id"], n, BM.REMAKE_MARK), {"at": time.time(), "failed": reason})
    except Exception:  # noqa: BLE001
        logger.info("study worker: the remake's failure was not marked", exc_info=True)
    return {"status": "failed", "reason": reason}


def _kept_mesh(study: Mapping[str, Any], build: int, here: Path) -> tuple[Path, dict[str, Any], str]:
    """(the delivered mesh, its record entry, its id) from what the worker kept: its whole build (BASE_FILE), else
    its mesh file alone. Raises BaseMissing."""
    try:
        folder, bid = base_folder(str(study["session_id"]), int(build), here / "base")
        meta_path = folder / BASE_RECORD if (folder / BASE_RECORD).exists() else folder / "session.json"
        entry = dict((json.loads(meta_path.read_text(encoding="utf-8")).get("builds") or {}).get(bid) or {})
        mesh = Path(_repoint(str(entry.get("mesh_path") or ""), folder)) if entry.get("mesh_path") else None
        if mesh is None or not mesh.exists():
            found = [p for p in (folder / "builds" / bid).rglob("*") if p.name == "polyMesh" or p.suffix == ".msh"]
            mesh = found[0] if found else None
        if mesh is not None and mesh.exists():
            return mesh, entry, bid
    except BaseMissing:
        logger.info("study worker: build #%s kept no base; its mesh file is tried", build)
    dest = here / "mesh.msh"
    try:
        _store().download_file(object_key=study_key(study["id"], build, "mesh.msh"), destination=dest)
    except Exception as exc:  # noqa: BLE001 - said as the reason
        raise BaseMissing(f"build #{int(build)} kept no mesh") from exc
    return dest, {}, f"b{int(build)}"


def study_outputs(study_id: str, build: int) -> tuple[str, list[tuple[str, str, str, int | None]]]:
    """A study build's downloads as the outputs route reads a job's artifacts: (engine, [(artifact_type, logical_key,
    storage_key, size_bytes)]). ("", []) when none were kept."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="study_outputs_") as tmp:
        dest = Path(tmp) / OUTPUTS_FILE
        try:
            _store().download_file(object_key=study_key(study_id, build, OUTPUTS_FILE), destination=dest)
            rec = json.loads(dest.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - no record: nothing was kept
            return "", []
    rows = [(str(r.get("artifact_type") or ""), str(r.get("logical_key") or ""), str(r.get("storage_key") or ""),
             r.get("size_bytes")) for r in rec.get("outputs") or [] if isinstance(r, Mapping) and r.get("storage_key")]
    return str(rec.get("engine") or ""), rows


def picture_url(study: Mapping[str, Any], build: int, name: str) -> str:
    return f"/api/v1/parts/{study['session_id']}/studies/{study['id']}/builds/{int(build)}/pictures/{name}"


__all__ = ["COMMANDS_FILE", "MODE_WORDS", "STEPS", "as_worker_record", "brief_words", "engineer_runner",
           "facts_of_record", "held_to_ceiling", "keep_commands", "keep_mesh", "keep_view", "kept_commands",
           "ledger_entry", "picture_url", "remake_view", "run_worker", "study_key", "use_runner", "view_key",
           "worker_dir"]
