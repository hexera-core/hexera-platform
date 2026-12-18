# Responsibility: ONE WORKER OPUS ENGINEER'S TURN (workspace package 04, spec 6.2): the build a lead's brief asked for,
#   made by a full engineer (engineer/session.py EngineerSession) with its own record on the part's CAD, through the
#   engineer's own routes, in the mode the brief gives (as_set: build exactly once; fix: local fixes after the first
#   build; free: change anything to meet the limits) - then its build finished in the ledger and its place in the
#   round settled. It never talks to the user; it reports to the lead (report_to_lead, engineer/ws_tools/worker.py).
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
from pathlib import Path
from typing import Any

from meshpipeline.application import study_service as SS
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
    "as_set": "AS SET: build these commands exactly once and measure. Change nothing, rebuild nothing: this build is "
              "compared fairly with the others.",
    "fix": "FIX BAD SPOTS: build these commands first; after that you may fix bad spots locally (rework_region and "
           "local commands) and rebuild. Keep the commands the brief set everywhere else.",
    "free": "FREE: start from these commands and change anything you need to meet the study's limits.",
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
    fields: dict[str, Any] = {"status": status, "facts": dict(out.get("facts") or {}), "summary": summary,
                              "started_at": started, "ended_at": SS.now_iso(),
                              "seconds": round(time.monotonic() - t0, 1)}
    for k in ("steps", "tries", "pictures", "engine"):
        if out.get(k):
            fields[k] = out[k]
    try:
        SS._ledger().finish_build(sid, int(build), **fields)
    except Exception:  # noqa: BLE001 - the study's own record still says it
        logger.warning("study worker: build #%s was not finished in the ledger", build, exc_info=True)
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


def held_to_ceiling(out: dict, ceiling: int) -> dict:
    """THE CELL CAP (spec 6.2): a mesh past the ceiling (CELL_BUILD_WITHOUT_ASKING, or the count the user typed) is
    not delivered, with its count said."""
    cells = (out.get("facts") or {}).get("cells")
    if isinstance(cells, int | float) and cells > ceiling and out.get("status") in ("passed", "notes"):
        out = {**out, "status": "not_delivered",
               "reason": f"It came out at {int(cells):,} cells, past the {int(ceiling):,} a build may have without "
                         "a count the user typed."}
    return out


# ================================================================================================== the engineer
def worker_dir(session_id: str, study_id: str, build: int) -> Path:
    import meshpipeline.settings.runtime as rtcfg
    return Path(rtcfg.JOBS_DIR) / str(session_id) / "study" / str(study_id) / f"w{int(build)}"


def as_worker_record(here: Path, brief: Mapping[str, Any], purpose: str = "fea") -> None:
    """The part's record turned into this worker's own: the part's scene and named faces kept, the conversation,
    builds and commands cleared, and the brief's commands set as its commands - so it starts from them alone. A part
    with no record yet (never talked about) gets a fresh one, on the engine its purpose starts on."""
    from meshpipeline.engineer import catalog as CAT
    path = here / "session.json"
    s = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    keep = {"purpose": purpose, "engine": CAT.default_engine(str(s.get("purpose") or purpose))}
    keep.update({k: s[k] for k in ("purpose", "engine", "scene_from", "unit", "named", "groups") if k in s})
    commands = [dict(c) for c in brief.get("commands") or [] if isinstance(c, Mapping) and c.get("op") != "engine"]
    for i, c in enumerate(commands, 1):
        c["id"] = f"C{i}"
    s = {**{"engine_as_asked": False, "messages": [], "said": [], "looks": {}, "builds": {}, "turns": [],
            "delivered": None, "proposed_engine": None, "chat": [], "card_plan": "", "plan_to_build": False},
         **keep, "controls": commands, "next_control": len(commands) + 1, "next_build": 1}
    if brief.get("engine"):
        s["engine"] = str(brief["engine"])
        s["engine_as_asked"] = True
    here.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(s, indent=1), encoding="utf-8")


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
    if brief.get("held"):
        lines.append("Held by the cap: " + "; ".join(brief["held"]) + ".")
    if brief.get("note"):
        lines.append("The lead's note: " + str(brief["note"]))
    want = list(brief.get("report") or []) or list(study.get("card_numbers") or [])
    if want:
        lines.append("Measure and report: " + ", ".join(want) + ".")
    lines.append("When the mesh is ready: call report_to_lead with a two-line summary and the one or two pictures that "
                 "show it best (their look ids), then deliver with report as always.")
    return "\n".join(lines)


def _session_info(session_id: str) -> tuple[dict | None, str]:
    """The part's upload (the chat's source payload) and its purpose ("fea" or "cfd"), from the session row."""
    from concurrent.futures import ThreadPoolExecutor

    async def read() -> tuple[dict | None, str]:
        from meshpipeline.application.engineer_chat import purpose_of
        from meshpipeline.application.engineer_followup import _own_db
        from meshpipeline.contracts.geometry_source import GeometrySourceRef
        from meshpipeline.persistence.repositories.session_repository import SessionRepository
        async with _own_db() as db:
            row = await SessionRepository().get_internal(db, uuid.UUID(str(session_id)))
            if row is None:
                return None, "fea"
            src = row.geometry_source            # (loaded with the row: lazy="selectin")
            return (GeometrySourceRef.from_row(src).to_payload() if src is not None else None), purpose_of(row)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(read())).result(timeout=60)


def engineer_runner(*, study: Mapping[str, Any], build: int, round_n: int, brief: dict, doing) -> dict:
    """The worker's turn on the engineer: the part's record restored into the worker's own folder and made its own,
    the part read as the chat reads it, one build turn from the brief, the record kept under the worker's key."""
    from meshpipeline.application.engineer_part import talk_part
    from meshpipeline.engineer import record as REC
    from meshpipeline.engineer.ports import router_checker, router_engineer
    from meshpipeline.engineer.session import Caps, EngineerSession

    sid, owner = str(study["session_id"]), str(study["owner_id"])
    key = cfg.WORKER_KEY.format(sid=sid, build=int(build))
    here = worker_dir(sid, study["id"], build)
    shutil.rmtree(here, ignore_errors=True)
    here.mkdir(parents=True, exist_ok=True)
    try:
        doing("Reading the part", step=1, of=STEPS)
        source, purpose = _session_info(sid)
        REC.restore(sid, here)
        as_worker_record(here, brief, purpose)
        part = talk_part(here, sid, source, purpose, lambda w: doing(w, step=1, of=STEPS))
        caps = Caps(rebuilds=0) if brief.get("mode") == "as_set" else Caps()
        session = EngineerSession(here, purpose=purpose, routes={part.name: part.route},
                                  engineer=router_engineer(key, owner), checker=router_checker(key, owner),
                                  final_check=part.check, caps=caps)
        # (the seam's handler fields: a worker's tools and hooks know it is a worker of this study)
        session.role = "worker"
        session.brief = {**brief, "study_id": study["id"], "build": int(build), "round": int(round_n),
                         "session_id": sid}
        seen = {"step": 1}

        def on_tool(words: str) -> None:
            w = str(words or "")
            if session.t.get("builds"):
                seen["step"] = max(seen["step"], 3)
            elif w.lower().startswith(("build", "mesh")):
                seen["step"] = max(seen["step"], 2)
            doing(w.rstrip("….") or "Working", step=seen["step"], of=STEPS)
        session.on_tool = on_tool
        out = asyncio.run(session.turn(brief_words(study, brief, build, round_n)))
        session.save()
        REC.save(here, key)
        rec = session.s["builds"].get(str(out.delivered or ""), {}) if out.delivered else {}
        doing("Reporting", step=STEPS, of=STEPS)
        result = facts_of_record(rec, session.s.get("controls") or [])
        result["tries"] = [{"id": b, "kept": b == out.delivered,
                            "why": str(session.s["builds"].get(b, {}).get("note") or "")[:200]}
                           for b in session.t.get("builds") or []]
        result["pictures"] = keep_pictures(here, study, build)
        if out.mesh_path and Path(out.mesh_path).exists():
            keep_mesh(Path(out.mesh_path), study, build)
            misses = list(rec.get("final_check") or [])
            result["status"] = "notes" if misses else "passed"
        else:
            result["status"] = "stopped" if SS.stopping(study["id"]) else "not_delivered"
            result["reason"] = ("Stopped by the user." if result["status"] == "stopped" else
                                _no_mesh_reason(session, rec))
        result["summary"] = ""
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
    for c in rec.get("controls") or controls or []:
        op = c.get("op")
        if op == "size" and _whole(c.get("where")):
            _put(facts, "base_size_mm", c.get("size_mm"))
        elif op == "growth":
            _put(facts, "growth", c.get("rate"))
        elif op == "layers":
            _put(facts, "layers", c.get("count"))
            _put(facts, "first_layer_mm", c.get("first_mm"))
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
    """Where a study build's own files are kept: its mesh and the pictures its worker chose."""
    return f"studies/{study_id}/b{int(build)}/{name}"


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


def picture_url(study: Mapping[str, Any], build: int, name: str) -> str:
    return f"/api/v1/parts/{study['session_id']}/studies/{study['id']}/builds/{int(build)}/pictures/{name}"


def keep_pictures(here: Path, study: Mapping[str, Any], build: int) -> list[dict[str, str]]:
    """The pictures the worker chose for the lead (report_to_lead), found among its looks and kept under the study.
    A picture not found is left out."""
    report = SS.worker_report_of(study["id"], build)
    out: list[dict[str, str]] = []
    for p in report.get("pictures") or []:
        ref = str((p.get("look") or p.get("id") or p.get("name")) if isinstance(p, Mapping) else p or "").strip()
        caption = str(p.get("caption") or "") if isinstance(p, Mapping) else ""
        if not ref:
            continue
        found = sorted(f for f in here.rglob("*.png") if ref in f.name)
        if not found:
            continue
        name = f"{len(out) + 1}_{found[0].name}"[:120]
        try:
            _store().upload_file(local_path=found[0], object_key=study_key(study["id"], build, f"pictures/{name}"),
                                 content_type="image/png")
            out.append({"url": picture_url(study, build, name), "caption": caption[:200]})
        except Exception:  # noqa: BLE001
            logger.info("study worker: picture %s was not kept", name, exc_info=True)
    return out


__all__ = ["MODE_WORDS", "STEPS", "as_worker_record", "brief_words", "engineer_runner", "facts_of_record",
           "held_to_ceiling", "keep_mesh", "keep_pictures", "picture_url", "run_worker", "study_key", "use_runner",
           "worker_dir"]
