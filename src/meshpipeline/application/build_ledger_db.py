# Responsibility: THE BUILD LEDGER IN THE DATABASE (workspace A1): the rows behind application/build_ledger's calls - the
#   sync that puts every job of a part into the ledger (numbered by start time after the highest number given, with its
#   parent; run on every read and by the backfill), reserving a number before its job exists (a study point), the
#   writer at a job's end (facts, steps, tries, summary from the run's record) and an engineer try noted as it is built.
# Owns: DbLedger (async methods a<name> for async callers, the same calls blocking for sync ones), record_job_end,
#   note_try, to_build.
# Boundaries: it decides nothing; a write never touches a job's outcome (the hook callers log and carry on). A key that
#   was not measured is absent. Numbers are never reused: a part's rows are never deleted (only with the part).
# Collaborates with: persistence/repositories/build_repository.py, application/build_ledger_record.py (the rules),
#   engineer/ws_tools/builds.py (job_end and after_build hooks), settings/runtime.WORKSPACE_BASE (the job's files).
from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from meshpipeline.application import build_ledger_record as R
from meshpipeline.contracts.workspace import Build

logger = logging.getLogger(__name__)

#: the Build fields finish_build may set (each is the row column of the same name)
_FINISH = {"status", "engine", "facts", "checks", "steps", "tries", "pictures", "summary", "ended_at", "started_at",
           "version", "worker_mode", "round", "study_id"}


# ======================================================================================================== row -> Build
def _iso(dt: Any) -> str | None:
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def _when(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def to_build(row: Any, *, numbers: Mapping[Any, int]) -> dict[str, Any]:
    """A ledger row as the contract's Build, all fields (the list endpoint leaves out steps, tries and pictures)."""
    checks = [dict(c) for c in (getattr(row, "checks", None) or []) if isinstance(c, Mapping)]
    started, ended = getattr(row, "started_at", None), getattr(row, "ended_at", None)
    facts = R.clean_facts(getattr(row, "facts", None))
    seconds = facts.get("seconds")
    if seconds is None and isinstance(started, datetime) and isinstance(ended, datetime):
        seconds = round((ended - started).total_seconds())
    status = str(getattr(row, "status", "") or "building")
    return {
        "number": int(row.number),
        "id": "b_" + str(row.id).replace("-", "")[:12],
        "job_id": str(row.job_id) if getattr(row, "job_id", None) else "",
        "parent": numbers.get(getattr(row, "parent_build_id", None)),
        "study_id": getattr(row, "study_id", None),
        "round": getattr(row, "round", None),
        "version": getattr(row, "version", None) or None,
        "status": status,
        "status_words": R.STATUS_WORDS.get(status, status),
        "engine": str(getattr(row, "engine", "") or ""),
        "started_by": "opus" if str(getattr(row, "started_by", "") or "") == "opus" else "user",
        "worker_mode": getattr(row, "worker_mode", None),
        "started_at": _iso(started),
        "ended_at": _iso(ended),
        "seconds": seconds,
        "facts": facts,
        "checks": checks,
        "fails": sum(1 for c in checks if c.get("result") == "failed"),
        "summary": str(getattr(row, "summary", "") or ""),
        "steps": [dict(s) for s in (getattr(row, "steps", None) or []) if isinstance(s, Mapping)],
        "tries": [dict(t) for t in (getattr(row, "tries", None) or []) if isinstance(t, Mapping)],
        "pictures": [dict(p) for p in (getattr(row, "pictures", None) or []) if isinstance(p, Mapping)],
    }


# ============================================================================================================ the sync
def job_fields(job: Any) -> dict[str, Any]:
    """The fields of a ledger row the job alone says (no workspace): status, engine, times, and the facts its durable
    record carries. A finished build's richer facts come from record_job_end and are never thrown away by a sync."""
    payload = getattr(job, "dispatch_payload", None) or {}
    fr = getattr(job, "final_result", None) if isinstance(getattr(job, "final_result", None), dict) else None
    status = R.status_of(getattr(job, "status", None), fr)
    ladder = (fr or {}).get("engine_ladder") if isinstance((fr or {}).get("engine_ladder"), Mapping) else {}
    engine = str(ladder.get("delivered_engine") or (fr or {}).get("engine") or payload.get("mesh_engine") or "")[:32]
    started = getattr(job, "started_at", None) or getattr(job, "created_at", None)
    ended = getattr(job, "ended_at", None)
    seconds = (ended - started).total_seconds() if isinstance(started, datetime) and isinstance(ended, datetime) \
        else None
    facts = R.facts_of(final_result=fr, seconds=seconds) if status != "building" else {}
    st = R.study_of(payload)
    return {"status": status, "engine": engine, "started_at": started, "ended_at": ended, "facts": facts,
            "summary": R.summary_of(status, facts, fr), "study_id": st.get("id"), "round": st.get("round"),
            "worker_mode": st.get("worker_mode"), "started_by": "opus" if st else "user", "build": st.get("build")}


async def sync(db, session_id: uuid.UUID, *, part: Any = None, repo: Any = None) -> list[Any]:
    """THE BACKFILL, run on every read: every job of this part in the ledger - a job a study reserved a number for takes
    that row; any other gets the next number, by start time - with its parent build; a row not yet final refreshed from
    its job. Running it twice gives the same numbers. Returns the part's rows in number order (the caller commits)."""
    from meshpipeline.persistence.repositories.build_repository import BuildRepository

    repo = repo or BuildRepository()
    part = part if part is not None else await repo.part(db, session_id)
    if part is None:
        return []
    await repo.lock_session(db, session_id)
    rows = list(await repo.list_for_session(db, session_id))
    jobs = await repo.jobs_of_session(db, session_id, str(part.owner_id))
    by_job = {str(r.job_id): r for r in rows if r.job_id is not None}
    by_number = {int(r.number): r for r in rows}
    top = max(by_number or [0])
    for job in jobs:
        row = by_job.get(str(job.id))
        f = job_fields(job)
        if row is None and f["build"] in by_number and by_number[f["build"]].job_id is None:
            row = by_number[f["build"]]              # (a study point: the number reserved for this job)
            row.job_id = job.id
        if row is None:
            top += 1
            row = repo.new(db, session_id=session_id, owner_id=str(part.owner_id),
                           organization_id=getattr(part, "organization_id", None), number=top, job_id=job.id)
            rows.append(row)
            by_number[top] = row
        by_job[str(job.id)] = row
        parent = R.parent_job_of(getattr(job, "dispatch_payload", None), str(job.id))
        prow = by_job.get(str(parent)) if parent else None
        if prow is not None and prow.id != row.id and row.parent_build_id is None:
            row.parent_build_id = prow.id
        if not row.final:
            for k in ("status", "engine", "started_at", "ended_at", "summary"):
                if f[k] is not None and getattr(row, k, None) != f[k]:
                    setattr(row, k, f[k])
            for k in ("study_id", "round", "worker_mode"):
                if f[k] is not None and getattr(row, k, None) is None:
                    setattr(row, k, f[k])
            if f["started_by"] == "opus" and row.started_by != "opus":
                row.started_by = "opus"
            merged = {**(row.facts or {}), **f["facts"]}
            if merged != (row.facts or {}):
                row.facts = merged
        elif f["status"] == "stopped" and row.status != "stopped":
            row.status = "stopped"
    await db.flush()
    return sorted(rows, key=lambda r: r.number)


# ============================================================================================================ job end
def _newest(root: Path, name: str) -> Path | None:
    try:
        found = [p for p in root.rglob(name) if p.is_file()]
    except OSError:
        return None
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def _read_json(path: Path | None) -> Any:
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def workspace_record(workspace: str | Path | None) -> dict[str, Any]:
    """What the job's workspace holds for the ledger, the newest attempt's: the engineer's build file, the run's step
    times, the mesh's declared quality. A part absent is left out. Never raises."""
    out: dict[str, Any] = {}
    if not workspace or not Path(workspace).is_dir():
        return out
    ws = Path(workspace)
    try:
        eng = _read_json(_newest(ws, R.ENGINEER_FILE))
        if isinstance(eng, dict):
            out["engineer"] = eng
        from meshpipeline.engines import fea_times as FT
        times = _read_json(_newest(ws, FT.TIMES_FILE))
        if times is None:
            log = _newest(ws, FT.LOG_FILE)
            if log is not None:
                rows = FT.read(log.parent)
                times = FT.summary(rows, max([float(r.get("at") or 0) for r in rows] or [0])) if rows else None
        if isinstance(times, Mapping) and isinstance(times.get("stages"), list):
            out["stages"] = [dict(s) for s in times["stages"] if isinstance(s, Mapping)]
        q = _read_json(_newest(ws, "mesh_quality.json"))
        if isinstance(q, dict):
            out["quality"] = q
    except Exception:  # noqa: BLE001 - a record that cannot be read is a ledger row with fewer facts
        logger.info("build ledger: the workspace record was not read", exc_info=True)
    return out


def job_workspace(job_id: str) -> Path:
    from meshpipeline.settings import runtime as rtcfg
    return Path(rtcfg.WORKSPACE_BASE) / str(job_id)


async def record_job_end(job_id: str, session_id: str = "", *, workspace: str | Path | None = None,
                         db_factory: Any = None) -> dict | None:
    """THE WRITER AT JOB END (the job_end hook, after the job's terminal commit): this job's ledger row with the facts,
    steps, tries and summary from the run's record, written once (final). The part's other jobs are synced first, so
    the number follows the start time. Returns the row as a Build dict; None when the job belongs to no part."""
    from meshpipeline.persistence.repositories.build_repository import BuildRepository
    from meshpipeline.persistence.repositories.job_repository import JobRepository

    if db_factory is None:
        from meshpipeline.persistence.session import get_db as db_factory  # noqa: N813
    rec = await asyncio.to_thread(workspace_record, workspace or job_workspace(job_id))
    repo = BuildRepository()
    async with db_factory() as db:
        job = await JobRepository().get_internal(db, uuid.UUID(str(job_id)))
        if job is None:
            return None
        payload = getattr(job, "dispatch_payload", None) or {}
        sid = str(session_id or payload.get("session_id") or "")
        if not sid:
            return None
        rows = await sync(db, uuid.UUID(sid), repo=repo)
        row = next((r for r in rows if str(r.job_id) == str(job.id)), None)
        if row is None:
            return None
        fr = job.final_result if isinstance(job.final_result, dict) else None
        f = job_fields(job)
        eng = rec.get("engineer") if isinstance(rec.get("engineer"), Mapping) else None
        facts = R.facts_of(engineer=eng, final_result=fr, quality=rec.get("quality"),
                           seconds=f["facts"].get("seconds")) if f["status"] != "building" else {}
        row.status = f["status"]
        row.engine = f["engine"] or str((eng or {}).get("engine") or "")[:32]
        row.started_at, row.ended_at = f["started_at"], f["ended_at"]
        row.facts = {**R.clean_facts(row.facts), **facts}
        flow = str(payload.get("purpose") or "").endswith("_cfd") or bool((eng or {}).get("flow"))
        row.steps = R.steps_of(rec.get("stages"), flow=flow)
        tries = R.tries_of(eng)
        if tries:
            row.tries = tries
        row.summary = R.summary_of(f["status"], row.facts, fr)
        if f["status"] != "building":
            row.final = True
        await db.flush()
        numbers = {r.id: r.number for r in rows}
        return to_build(row, numbers=numbers)


async def note_try(job_id: str, session_id: str, try_id: str, *, ok: bool, db_factory: Any = None) -> None:
    """An engineer try built inside this job (the after_build hook): listed in the job's row at once, so the Builds list
    shows "Opus tried 2" while it runs. Which one was kept is written at the job's end."""
    from meshpipeline.persistence.repositories.build_repository import BuildRepository

    if not job_id or not session_id or not try_id:
        return
    if db_factory is None:
        from meshpipeline.persistence.session import get_db as db_factory  # noqa: N813
    async with db_factory() as db:
        rows = await sync(db, uuid.UUID(str(session_id)), repo=BuildRepository())
        row = next((r for r in rows if str(r.job_id) == str(job_id)), None)
        if row is None or row.final:
            return
        tries = [dict(t) for t in row.tries or []]
        if any(t.get("id") == str(try_id) for t in tries):
            return
        tries.append({"id": str(try_id), "kept": False, "why": "" if ok else "did not build"})
        row.tries = tries
        await db.flush()


# ============================================================================================================ DbLedger
class _LoopThread:
    """One event loop on its own thread for the ledger's blocking calls (a sync caller, or a sync call made from inside
    another loop): its database engine is its own, as persistence/session keeps one per loop."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def run(self, coro: Any, timeout: float = 60.0) -> Any:
        with self._lock:
            if self._loop is None or self._loop.is_closed():
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=self._loop.run_forever, name="build-ledger", daemon=True).start()
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)


_LOOP = _LoopThread()


class DbLedger:
    """application/build_ledger's backend in the database. Each a<name> is the async call; <name> blocks for it."""

    def __init__(self, db_factory: Any = None) -> None:
        self._factory = db_factory

    def _db(self):
        if self._factory is not None:
            return self._factory()
        from meshpipeline.persistence.session import get_db
        return get_db()

    @staticmethod
    def _sid(session_id: str) -> uuid.UUID:
        return uuid.UUID(str(session_id))

    # -------------------------------------------------------------------------------------------------------- reads
    async def alist_builds(self, session_id: str, *, study_id: str | None = None) -> list[Build]:
        async with self._db() as db:
            rows = await sync(db, self._sid(session_id))
            numbers = {r.id: r.number for r in rows}
            built = [to_build(r, numbers=numbers) for r in rows if study_id is None or r.study_id == study_id]
        return [Build.model_validate(b) for b in built]

    async def aget_build(self, session_id: str, number: int) -> Build | None:
        return next((b for b in await self.alist_builds(session_id) if b.number == int(number)), None)

    async def apart_checks(self, session_id: str) -> list[dict]:
        from meshpipeline.persistence.repositories.build_repository import BuildRepository
        async with self._db() as db:
            row = await BuildRepository().check_list(db, self._sid(session_id))
            return [dict(c) for c in (row.checks if row is not None else []) or []]

    # ------------------------------------------------------------------------------------------------------- writes
    async def _row(self, db, session_id: str, number: int):
        from meshpipeline.persistence.repositories.build_repository import BuildRepository
        repo = BuildRepository()
        await repo.lock_session(db, self._sid(session_id))
        row = await repo.get_number(db, self._sid(session_id), int(number))
        if row is None:
            raise KeyError(f"part {session_id} has no build #{number}")
        return row

    async def areserve_build(self, session_id: str, *, parent: int | None, study_id: str | None,
                             round: int | None, started_by: str, worker_mode: str | None,
                             engine: str | None) -> int:
        from meshpipeline.persistence.repositories.build_repository import BuildRepository
        repo = BuildRepository()
        sid = self._sid(session_id)
        async with self._db() as db:
            part = await repo.part(db, sid)
            if part is None:
                raise KeyError(f"no part {session_id}")
            rows = await sync(db, sid, part=part, repo=repo)
            number = max([r.number for r in rows] or [0]) + 1
            row = repo.new(db, session_id=sid, owner_id=str(part.owner_id),
                           organization_id=getattr(part, "organization_id", None), number=number)
            row.parent_build_id = next((r.id for r in rows if parent is not None and r.number == int(parent)), None)
            row.study_id, row.round, row.worker_mode = study_id, round, worker_mode
            row.started_by = "opus" if started_by == "opus" else "user"
            row.engine = str(engine or "")[:32]
            row.started_at = datetime.now(UTC)
            await db.flush()
            return number

    async def aattach_job(self, session_id: str, number: int, job_id: str) -> None:
        async with self._db() as db:
            row = await self._row(db, session_id, number)
            row.job_id = uuid.UUID(str(job_id))
            await db.flush()

    async def afinish_build(self, session_id: str, number: int, **fields: Any) -> None:
        unknown = set(fields) - _FINISH
        if unknown:
            raise ValueError(f"finish_build: not Build fields the ledger writes: {sorted(unknown)}")
        async with self._db() as db:
            row = await self._row(db, session_id, number)
            for k, v in fields.items():
                if k == "facts":
                    v = R.clean_facts(v)
                elif k in ("checks", "steps", "tries", "pictures"):
                    v = [x.model_dump(mode="json", by_alias=True) if hasattr(x, "model_dump") else dict(x)
                         for x in v or []]
                elif k in ("started_at", "ended_at"):
                    v = _when(v)
                setattr(row, k, v)
            if "ended_at" not in fields and row.ended_at is None and row.status != "building":
                row.ended_at = datetime.now(UTC)
            if row.status != "building":
                row.final = True
            await db.flush()

    async def aadd_facts(self, session_id: str, number: int, facts: dict) -> None:
        async with self._db() as db:
            row = await self._row(db, session_id, number)
            row.facts = {**R.clean_facts(row.facts), **R.clean_facts(facts)}
            await db.flush()

    async def aset_checks(self, session_id: str, number: int, checks: Sequence[Any]) -> None:
        async with self._db() as db:
            row = await self._row(db, session_id, number)
            row.checks = [c.model_dump(mode="json") if hasattr(c, "model_dump") else dict(c) for c in checks]
            await db.flush()

    async def aset_version(self, session_id: str, number: int, label: str | None) -> None:
        async with self._db() as db:
            row = await self._row(db, session_id, number)
            row.version = str(label)[:128] if label else None
            await db.flush()

    async def aset_part_checks(self, session_id: str, checks: list[dict]) -> None:
        from meshpipeline.persistence.repositories.build_repository import BuildRepository
        repo = BuildRepository()
        sid = self._sid(session_id)
        async with self._db() as db:
            await repo.lock_session(db, sid)
            row = await repo.check_list(db, sid)
            if row is None:
                part = await repo.part(db, sid)
                if part is None:
                    raise KeyError(f"no part {session_id}")
                row = repo.new_check_list(db, session_id=sid, owner_id=str(part.owner_id),
                                          organization_id=getattr(part, "organization_id", None))
            row.checks = [dict(c) for c in checks]
            await db.flush()

    # ---------------------------------------------------------------------------------------- the same calls, blocking
    def list_builds(self, session_id: str, *, study_id: str | None = None) -> list[Build]:
        return _LOOP.run(self.alist_builds(session_id, study_id=study_id))

    def get_build(self, session_id: str, number: int) -> Build | None:
        return _LOOP.run(self.aget_build(session_id, number))

    def reserve_build(self, session_id: str, **kw: Any) -> int:
        return _LOOP.run(self.areserve_build(session_id, **kw))

    def attach_job(self, session_id: str, number: int, job_id: str) -> None:
        _LOOP.run(self.aattach_job(session_id, number, job_id))

    def finish_build(self, session_id: str, number: int, **fields: Any) -> None:
        _LOOP.run(self.afinish_build(session_id, number, **fields))

    def add_facts(self, session_id: str, number: int, facts: dict) -> None:
        _LOOP.run(self.aadd_facts(session_id, number, facts))

    def set_checks(self, session_id: str, number: int, checks: Sequence[Any]) -> None:
        _LOOP.run(self.aset_checks(session_id, number, checks))

    def set_version(self, session_id: str, number: int, label: str | None) -> None:
        _LOOP.run(self.aset_version(session_id, number, label))

    def part_checks(self, session_id: str) -> list[dict]:
        return _LOOP.run(self.apart_checks(session_id))

    def set_part_checks(self, session_id: str, checks: list[dict]) -> None:
        _LOOP.run(self.aset_part_checks(session_id, checks))


__all__ = ["DbLedger", "job_fields", "job_workspace", "note_try", "record_job_end", "sync", "to_build",
           "workspace_record"]
