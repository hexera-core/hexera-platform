# Responsibility: The CFD job meshed by the AI mesh engineer (engineer/session.py): every CFD run - external flow round a body and internal flow through a part, from CAD or from a triangle file (STL, OBJ, GLB, 3DM) - on the hex core, the engineer's commands as the plan's inputs, each build run on the mesh machine, the chosen case delivered exactly as the platform's hex core leaves one.
# Owns: which CFD runs are the engineer's (applies / driver_for: all of them), the CFD job kinds the shared engineer run takes (engines/fea_engineer.drive_with: CfdJob round a body, InternalCfdJob through a part), the CFD final check, the delivery of the chosen case, and the marker that says the engineer delivered it.
# Boundaries: no meshing decision of its own - the engineer decides, engineer/routes/hexcore (round a body) and engineer/routes/hexcore_internal (through a part) build. Finding the fluid inside a part is engines/bodyfit/internal.stage_fluid's; nothing here plans a mesh by rule.
# Collaborates with: engines/fea_engineer.py (drive_with, EngineerJob), engineer/routes/hexcore.py, engineer/routes/hexcore_internal.py, engines/bodyfit/spec.py (the run driver), pipeline/graph.py and agents/reviewer/visual.py (the engineer's review stands), engines/openfoam_criteria.py (the gating bar).
from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from meshpipeline.contracts.display_names import MESH_ENGINE_WHY, engine_builds
from meshpipeline.engines.fea_engineer import EngineerJob, drive_with

logger = logging.getLogger(__name__)

#: the delivered case's quality file (engines/bodyfit/foam_exec) carries the engineer's block under this key
MARK_KEY = "engineer"
#: the run's end when no mesh could be made (the ladder does not go on to another engine: the engineer said why)
BUILD_FAILED = "cfd_engineer_build_failed"
#: the engine the engineer's external CFD route builds with (engines/bodyfit)
ROUTE_ENGINE = "bodyfit"
#: the run box's engine row on the engineer's CFD run: the engine that runs and why it, settled before the run starts
#: (dev, 18 Dec: "chosen by Opus" named no engine)
ENGINE_LINE = f"Mesh engine: {engine_builds(ROUTE_ENGINE)} - {MESH_ENGINE_WHY[ROUTE_ENGINE]}"


def applies(state: Mapping | None) -> bool:
    """Every CFD run is the engineer's (every mesh on every route goes through Opus): flow round a body
    and flow through a part, from CAD or from a triangle file."""
    s = state or {}
    purpose = str(s.get("purpose") or "").strip()
    flow = str(s.get("flow_topology") or "").strip()
    return purpose in ("external_cfd", "internal_cfd") or (purpose in ("", "cfd") and flow in ("external", "internal"))


#: upload formats that keep a pipeline of their own: an ECXML thermal model is the electronics-thermal route's
OWN_PIPELINE_FORMATS = ("ecxml",)


def cad_upload(ref: Any) -> bool:
    """The uploaded file is CAD (the engineer reads its faces): its suffix hint, else its file name's suffix. A
    triangle file, or anything unknown, is not - those keep the platform's own route."""
    if ref is None:
        return False
    from pathlib import PurePath

    from meshpipeline.contracts.intake_formats import is_cad
    suffix = str(getattr(ref, "suffix_hint", "") or "") or PurePath(str(getattr(ref, "original_filename", "")
                                                                         or "")).suffix
    try:
        return bool(suffix) and bool(is_cad(suffix))
    except Exception:  # noqa: BLE001 - unknown is the platform's route
        return False


def engineer_upload(ref: Any) -> bool:
    """A CFD session's upload the engineer meshes: CAD or a triangle file (STL, OBJ, GLB, 3DM ...), by its suffix hint
    or its file name's suffix - never an ECXML thermal model (its own pipeline), and no upload is not one."""
    if ref is None:
        return False
    from pathlib import PurePath

    from meshpipeline.contracts.intake_formats import format_for_suffix, is_cad, is_surface
    suffix = str(getattr(ref, "suffix_hint", "") or "") or PurePath(str(getattr(ref, "original_filename", "")
                                                                         or "")).suffix
    try:
        fmt = format_for_suffix(suffix.lower()) if suffix else None
        return fmt is not None and fmt.key not in OWN_PIPELINE_FORMATS and (is_cad(suffix) or is_surface(suffix))
    except Exception:  # noqa: BLE001 - an unknown file is not the engineer's
        return False


def internal_flow(state: Mapping | None) -> bool:
    """The run is a flow through a part (its purpose, else the flow's kind the run carries)."""
    s = state or {}
    purpose = str(s.get("purpose") or "").strip()
    return purpose == "internal_cfd" or (purpose in ("", "cfd") and str(s.get("flow_topology") or "") == "internal")


def engineer_reads_words(engine: str, state: Mapping | None) -> bool:
    """The engineer runs this attempt and reads the user's words itself: the platform's notes reader stays out of it
    (the audit, 16 Dec)."""
    return engine == ROUTE_ENGINE and applies(state)


def start_engine(purpose: str, geometry_source: Any, asked: str, engine_source: str) -> tuple[str, str] | None:
    """The engine a CFD run on the engineer starts on: (engine, the line said), or None to keep `asked`. The
    engineer's route is the hex core, so the run starts there unless the user named another engine themself
    (engine_source user_direct or dispute: their engine meshes, as before). Policy kept here, beside the route, never
    as an engine-name test in the application. `geometry_source` is not read: CAD and triangle files alike."""
    if not applies({"purpose": str(purpose or "")}):
        return None
    if engine_source in ("user_direct", "dispute"):
        return None
    if asked != ROUTE_ENGINE:
        logger.info("cfd engineer: the run starts on the hex core (was %r)", asked)
    return ROUTE_ENGINE, ENGINE_LINE


def driver_for(state: Mapping | None):
    """engines/bodyfit/spec's run driver (EngineSpec.build_driver_for), or None for the platform's own driver."""
    return drive if applies(state) else None


def staged_cad(ws: Path) -> Path | None:
    """The CAD body the hex core was staged with (engines/bodyfit/staging); None for a triangle file or nothing."""
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    try:
        rec = json.loads((ws / CAD_RECORD).read_text())
    except (OSError, ValueError):
        return None
    f = ws / str(rec.get("file") or "")
    return f if rec.get("file") and f.is_file() else None


def staged_body(ws: Path) -> Path | None:
    """What the engineer reads of the staged part: its CAD body, else - a triangle file (STL, OBJ, GLB, 3DM, staged as
    one metre surface) - that surface. None with neither."""
    cad = staged_cad(ws)
    if cad is not None:
        return cad
    stl = Path(ws) / "input.stl"
    return stl if stl.is_file() else None


def staged_to_metres(ws: Path) -> float:
    """The staged CAD's own unit in metres (engines/bodyfit/staging keeps the file's unit and records it); a triangle
    file's surface is staged in metres."""
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    try:
        k = float(json.loads((ws / CAD_RECORD).read_text()).get("to_metres") or 1.0)
    except (OSError, ValueError, TypeError):
        return 1.0
    return k if k > 0 else 1.0


def final_check(rec: Mapping, facts: Mapping) -> list[dict]:
    """The CFD gating bar on a built case, inside the engineer's loop: no fatal checkMesh fault (the platform's own
    gating criterion, engines/openfoam_criteria.FATAL_TOPOLOGY). Non-orthogonality and skewness are said, not gated."""
    q = dict(facts.get("quality") or {})
    misses: list[dict] = []
    if int(q.get("inverted") or 0):
        misses.append({"what": "checkMesh faults", "measured": int(q["inverted"]), "floor": 0, "op": "=="})
    elif q.get("mesh_ok") is False:
        misses.append({"what": "checkMesh faults", "measured": 1, "floor": 0, "op": "=="})
    return misses


def deliver_case(ws: Path, case: Path, *, build: Mapping, report: str, floor: Mapping, delivered: str) -> None:
    """The chosen build's case (the platform's hex core files: constant/polyMesh, system, mesh_quality.json, the
    report, the exports) laid into the run's workspace as the platform's own run leaves them, and marked as the
    engineer's: the finalize, the downloads and the viewer read it as any hex core run."""
    from meshpipeline.contracts.mesh_execution import NATIVE_PASS_FACT
    for item in case.iterdir():
        if item.name == NATIVE_PASS_FACT:
            continue        # the build's own pass on the mesh machine, never the run's
        dst = ws / item.name
        if item.is_dir():
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(item, dst)
        else:
            shutil.copy2(item, dst)
    qp = ws / "mesh_quality.json"
    q = json.loads(qp.read_text()) if qp.exists() else {}
    q[MARK_KEY] = {"made_by": "engineer", "build": delivered, "controls": list(build.get("controls") or []),
                   "report": report, "floor": dict(floor or {}), "numbers": dict(build.get("numbers") or {})}
    gap = (build.get("numbers") or {}).get("gap_to_cad")
    if gap:
        # how far the wall sits from the CAD, mm (engineer/cad_gap), beside the checkMesh figures
        q["gap_to_cad"] = dict(gap)
    qp.write_text(json.dumps(q, indent=1, default=str))
    native = case.parent / "native.json"
    pick = ((json.loads(native.read_text()) if native.exists() else {}).get("bodyfit") or {}).get("pick")
    if isinstance(pick, dict):
        (ws / "bodyfit_outcome.json").write_text(json.dumps(pick, default=str))


def is_engineer_cfd(ws: str | Path) -> bool:
    """A CFD run the engineer delivered (its case's quality file says so)."""
    try:
        q = json.loads((Path(ws) / "mesh_quality.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    return ((q.get(MARK_KEY) or {}) if isinstance(q, dict) else {}).get("made_by") == "engineer"


class CfdJob(EngineerJob):
    """External CFD on the hex core, for the shared engineer run (engines/fea_engineer.drive_with): a CAD body, or a
    triangle file's surface (the hex core wraps it where it is not one clean closed wall, and says so)."""

    purpose = "cfd"
    route_name = "bodyfit"
    picks_engine = False
    first_words = "Mesh the air round this body for CFD."
    failure_marker = BUILD_FAILED
    hands_off = False
    no_part = "The body did not reach the mesher, so no mesh was made. Please upload the file again."
    unreadable = ("The body's CAD could not be read, so no mesh was made. Re-exporting it from your CAD tool as STEP "
                  "usually fixes this.")
    no_mesh = ("The hex core could not mesh the air round this body, not even with its own plain plan. That usually "
               "means the body's wall is not closed, or faces overlap. Repairing or re-exporting it should fix it.")

    def staged(self, ws: Path) -> Path | None:
        return staged_body(ws)

    def prepare(self, ws: Path) -> dict:
        # (the hex core sews loose faces in its own CAD import: engines/bodyfit/bodyfit_mesh._import_cad)
        return {}

    def to_metres(self, ws: Path) -> float:
        return staged_to_metres(ws)

    def route(self, cad: Path, k: float, *, ws: Path, state: Any, job_id: str) -> Any:
        from meshpipeline.engineer.routes.hexcore import HexCore
        return HexCore(cad, k, base=ws, state=state, job_id=job_id)

    def final_check(self, rec: Mapping, facts: Mapping) -> list[dict]:
        return final_check(rec, facts)

    def deliver(self, ws: Path, mesh_path: Path, *, build: Mapping, report: str, floor: Mapping,
                delivered: str) -> None:
        # mesh_path is the case's constant/polyMesh: the case is two folders up
        deliver_case(ws, Path(mesh_path).parent.parent, build=build, report=report, floor=floor,
                     delivered=delivered)


class InternalCfdJob(CfdJob):
    """Internal CFD on the hex core: the fluid inside the part, found once before the engineer reads the part
    (engines/bodyfit/internal.stage_fluid), then planned, built, looked at and fixed by the engineer like any CFD job
    (engineer/routes/hexcore_internal)."""

    first_words = "Mesh the fluid inside this part for CFD."
    no_mesh = ("The hex core could not mesh the fluid inside this part, not even with its own plain plan. That usually "
               "means the inside does not close between the openings, or faces overlap. Checking the openings, or "
               "repairing or re-exporting the part, should fix it.")

    async def find(self, ws: Path, state: Any, *, publish: Any, job_id: str, source_path: str = "") -> str:
        from meshpipeline.engines.bodyfit.internal import stage_fluid
        got = await stage_fluid(ws, state, job_id=job_id, publish=publish, source_path=source_path)
        return "" if got.get("ok") else str(got.get("words") or "The fluid inside the part could not be found, so "
                                                                  "nothing was meshed.")

    def turn_facts(self, ws: Path) -> str:
        from meshpipeline.engines.bodyfit.internal import staged_facts
        facts = staged_facts(ws)
        return ("[The fluid inside the part was found for this run (plan every build from it): "
                + json.dumps(facts, default=str) + "]") if facts else ""

    def route(self, cad: Path, k: float, *, ws: Path, state: Any, job_id: str) -> Any:
        from meshpipeline.engineer.routes.hexcore_internal import HexCoreInternal
        return HexCoreInternal(cad, k, base=ws, state=state, job_id=job_id)


def job_for(state: Mapping | None) -> CfdJob:
    """The CFD job kind of this run: through a part, or round a body."""
    return InternalCfdJob() if internal_flow(state) else CfdJob()


async def drive(workspace, state, *, job_id: str, publish, run, source_path: str = ""):
    """engines/bodyfit/driver.drive's contract, the engineer meshing every CFD run: the air round a body (CAD or a
    triangle file) or the fluid through a part."""
    return await drive_with(workspace, state, job_id=job_id, publish=publish, run=run, source_path=source_path,
                            kind=job_for(state))
