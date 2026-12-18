# Responsibility: WHERE STUDIES ARE KEPT (workspace package 04): the `studies` and `study_rounds` rows (alembic 0029) read
#   and written as plain dicts, every change a read-modify-write under a row lock, and the pool's claim - the waiting
#   workers given the free places, in one transaction under one lock, so two processes never start the same worker
#   or fill the pool twice. An in-memory twin with the same behaviour serves the unit tests and packages 05 and 06's.
# Owns: the two tables' shapes in SQLAlchemy Core (persistence/models.py is package 00's: they may move there later,
#   unchanged), the background loop each process talks to the database on, and the memory store.
# Boundaries: rows only. What a study means, what a worker may do and who gets a place are application/study_service's
#   decisions (the claim takes its picker as an argument). Nothing here reads a word for meaning.
# Collaborates with: application/study_service.py (the only caller), alembic/versions/0029_studies.py (the same tables).
from __future__ import annotations

import asyncio
import copy
import os
import threading
import uuid
import zlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

#: Must equal alembic 0029_studies.STATUSES and contracts/workspace.StudyStatus.
STATUSES = ("waiting_proceed", "running", "ended", "stopped")
#: the study fields that are times (ISO strings in the dicts, timestamps in the rows)
_TIMES = ("started_at", "ended_at", "created_at")

Picker = Callable[[list[dict[str, Any]], list[dict[str, Any]]], list[tuple[str, int, int]]]
"""(active studies, their rounds) -> the workers to start now, as (study_id, round n, build)."""


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class StudyStore(Protocol):
    def create(self, study: dict[str, Any]) -> dict[str, Any]: ...
    def get(self, study_id: str) -> dict[str, Any] | None: ...
    def for_session(self, session_id: str) -> list[dict[str, Any]]: ...
    def update(self, study_id: str, change: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None: ...
    def add_round(self, study_id: str, rnd: dict[str, Any], change: Callable[[dict[str, Any]], None]) -> None: ...
    def rounds(self, study_id: str) -> list[dict[str, Any]]: ...
    def update_round(self, study_id: str, n: int,
                     change: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None: ...
    def claim(self, picker: Picker, mark: Callable[[dict[str, Any]], None]) -> list[tuple[str, int, int]]: ...


# ================================================================================================== memory
class MemoryStudyStore:
    """Every study and round in this process's memory, with the same locking as the database (one lock for all)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._studies: dict[str, dict[str, Any]] = {}
        self._rounds: dict[str, list[dict[str, Any]]] = {}

    def create(self, study: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            row = copy.deepcopy(study)
            row.setdefault("created_at", now_iso())
            self._studies[row["id"]] = row
            self._rounds[row["id"]] = []
            return copy.deepcopy(row)

    def get(self, study_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._studies.get(str(study_id))
            return copy.deepcopy(row) if row is not None else None

    def for_session(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = [r for r in self._studies.values() if str(r.get("session_id")) == str(session_id)]
            return copy.deepcopy(sorted(rows, key=lambda r: (r.get("created_at") or "", r["id"])))

    def update(self, study_id: str, change: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None:
        with self._lock:
            row = self._studies.get(str(study_id))
            if row is None:
                return None
            work = copy.deepcopy(row)
            change(work)
            self._studies[str(study_id)] = work
            return copy.deepcopy(work)

    def add_round(self, study_id: str, rnd: dict[str, Any], change: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            work = copy.deepcopy(self._studies[str(study_id)])
            change(work)
            self._studies[str(study_id)] = work
            self._rounds[str(study_id)].append(copy.deepcopy(rnd))

    def rounds(self, study_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(sorted(self._rounds.get(str(study_id), []), key=lambda r: r["n"]))

    def update_round(self, study_id: str, n: int, change: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None:
        with self._lock:
            for i, r in enumerate(self._rounds.get(str(study_id), [])):
                if r["n"] == int(n):
                    work = copy.deepcopy(r)
                    change(work)
                    self._rounds[str(study_id)][i] = work
                    return copy.deepcopy(work)
            return None

    def claim(self, picker: Picker, mark: Callable[[dict[str, Any]], None]) -> list[tuple[str, int, int]]:
        with self._lock:
            active = [copy.deepcopy(s) for s in self._studies.values() if s.get("status") == "running"
                      or _has_live_worker(self._rounds.get(s["id"], []))]
            rounds = [copy.deepcopy(r) | {"study_id": sid} for sid in (s["id"] for s in active)
                      for r in self._rounds.get(sid, [])]
            chosen = picker(active, rounds)
            for sid, n, build in chosen:
                for r in self._rounds.get(sid, []):
                    if r["n"] == n:
                        for w in r["workers"]:
                            if w.get("build") == build:
                                mark(w)
            return chosen


def _has_live_worker(rounds: list[dict[str, Any]]) -> bool:
    return any(w.get("dispatched") and w.get("state") in ("waiting", "working")
               for r in rounds for w in r.get("workers") or [])


# ================================================================================================== database
def _tables():
    import sqlalchemy as sa
    from sqlalchemy.dialects import postgresql

    md = sa.MetaData()
    must = {"nullable": False}
    studies = sa.Table(
        "studies", md,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), **must),
        sa.Column("owner_id", sa.String(256), **must),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.String(16), **must), sa.Column("name", sa.Text(), **must),
        sa.Column("status", sa.String(24), **must),
        sa.Column("aim", postgresql.JSONB()), sa.Column("limits", postgresql.JSONB(), **must),
        sa.Column("vary", postgresql.JSONB(), **must), sa.Column("worker_mode", sa.String(8), **must),
        sa.Column("plan", sa.Text(), **must),
        sa.Column("budget_builds", sa.Integer(), **must), sa.Column("used_builds", sa.Integer(), **must),
        sa.Column("estimate", postgresql.JSONB()), sa.Column("card_numbers", postgresql.JSONB(), **must),
        sa.Column("best", postgresql.JSONB()), sa.Column("user_cells", sa.BigInteger()),
        sa.Column("ended_hook", sa.Boolean(), **must),
        sa.Column("started_at", sa.DateTime(timezone=True)), sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), **must),
        sa.Column("updated_at", sa.DateTime(timezone=True), **must),
    )
    rounds = sa.Table(
        "study_rounds", md,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("study_id", sa.String(64), **must), sa.Column("n", sa.Integer(), **must),
        sa.Column("why", sa.Text(), **must), sa.Column("workers", postgresql.JSONB(), **must),
        sa.Column("done_hook", sa.Boolean(), **must),
        sa.Column("created_at", sa.DateTime(timezone=True), **must),
        sa.Column("updated_at", sa.DateTime(timezone=True), **must),
    )
    return studies, rounds


#: the advisory lock the pool's claim holds (its own namespace)
POOL_LOCK = zlib.crc32(b"study_pool") & 0x7FFFFFFF
_STUDY_COLS = ("id", "session_id", "owner_id", "organization_id", "kind", "name", "status", "aim", "limits", "vary",
               "worker_mode", "plan", "budget_builds", "used_builds", "estimate", "card_numbers", "best", "user_cells",
               "ended_hook", "started_at", "ended_at", "created_at")


def _to_dt(v: Any) -> datetime | None:
    if not v:
        return None
    if isinstance(v, datetime):
        return v
    return datetime.strptime(str(v), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _to_iso(v: Any) -> str | None:
    return v.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(v, datetime) else v


def _study_dict(row: Any) -> dict[str, Any]:
    m = dict(row._mapping)
    out = {k: m.get(k) for k in _STUDY_COLS}
    out["session_id"] = str(out["session_id"])
    out["organization_id"] = str(out["organization_id"]) if out.get("organization_id") else None
    for k in _TIMES:
        out[k] = _to_iso(out.get(k))
    return out


def _study_values(d: dict[str, Any]) -> dict[str, Any]:
    v = {k: d.get(k) for k in _STUDY_COLS if k != "id"}
    v["session_id"] = uuid.UUID(str(d["session_id"]))
    v["organization_id"] = uuid.UUID(str(d["organization_id"])) if d.get("organization_id") else None
    for k in _TIMES:
        v[k] = _to_dt(d.get(k))
    if v["created_at"] is None:
        v.pop("created_at")
    v["updated_at"] = datetime.now(UTC)
    return v


def _round_dict(row: Any) -> dict[str, Any]:
    m = dict(row._mapping)
    return {"study_id": m["study_id"], "n": int(m["n"]), "why": m.get("why") or "",
            "workers": list(m.get("workers") or []), "done_hook": bool(m.get("done_hook"))}


class SqlStudyStore:
    """The `studies` and `study_rounds` rows. Each process talks to the database on a loop of its own, in a thread of its
    own, made on first use (after a worker forks), so a sync caller anywhere - a tool handler, a Celery task, a request
    handler through asyncio.to_thread - shares one small pool."""

    def __init__(self) -> None:
        self._pid = -1
        self._loop: asyncio.AbstractEventLoop | None = None
        self._engine: Any = None
        self._lock = threading.Lock()
        self.studies, self.rounds_t = _tables()

    def _ensure(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._pid == os.getpid():
                return self._loop
            from sqlalchemy.ext.asyncio import create_async_engine

            import meshpipeline.settings.providers as provcfg
            loop = asyncio.new_event_loop()
            threading.Thread(target=loop.run_forever, name="study-store", daemon=True).start()
            connect_args = {"ssl": True} if provcfg.DB_SSL_REQUIRED else {}

            async def make() -> Any:
                return create_async_engine(provcfg.POSTGRES_DSN, echo=False, pool_size=2, max_overflow=2,
                                           pool_pre_ping=True, connect_args=connect_args)
            self._engine = asyncio.run_coroutine_threadsafe(make(), loop).result(timeout=30)
            self._loop, self._pid = loop, os.getpid()
            return loop

    def _run(self, work: Callable[[Any], Any]) -> Any:
        loop = self._ensure()

        async def go() -> Any:
            async with self._engine.begin() as conn:
                return await work(conn)
        return asyncio.run_coroutine_threadsafe(go(), loop).result(timeout=60)

    # ---------------------------------------------------------------------------------------------- studies
    def create(self, study: dict[str, Any]) -> dict[str, Any]:
        s = self.studies

        async def work(conn):
            await conn.execute(s.insert().values(id=study["id"], **_study_values(study)))
            row = (await conn.execute(s.select().where(s.c.id == study["id"]))).first()
            return _study_dict(row)
        return self._run(work)

    def get(self, study_id: str) -> dict[str, Any] | None:
        s = self.studies

        async def work(conn):
            row = (await conn.execute(s.select().where(s.c.id == str(study_id)))).first()
            return _study_dict(row) if row is not None else None
        return self._run(work)

    def for_session(self, session_id: str) -> list[dict[str, Any]]:
        s = self.studies
        try:
            sid = uuid.UUID(str(session_id))
        except ValueError:
            return []

        async def work(conn):
            rows = (await conn.execute(s.select().where(s.c.session_id == sid)
                                       .order_by(s.c.created_at, s.c.id))).all()
            return [_study_dict(r) for r in rows]
        return self._run(work)

    def update(self, study_id: str, change: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None:
        s = self.studies

        async def work(conn):
            row = (await conn.execute(s.select().where(s.c.id == str(study_id)).with_for_update())).first()
            if row is None:
                return None
            d = _study_dict(row)
            change(d)
            await conn.execute(s.update().where(s.c.id == str(study_id)).values(**_study_values(d)))
            return d
        return self._run(work)

    # ---------------------------------------------------------------------------------------------- rounds
    def add_round(self, study_id: str, rnd: dict[str, Any], change: Callable[[dict[str, Any]], None]) -> None:
        s, r = self.studies, self.rounds_t

        async def work(conn):
            row = (await conn.execute(s.select().where(s.c.id == str(study_id)).with_for_update())).first()
            d = _study_dict(row)
            change(d)
            await conn.execute(s.update().where(s.c.id == str(study_id)).values(**_study_values(d)))
            await conn.execute(r.insert().values(id=uuid.uuid4(), study_id=str(study_id), n=int(rnd["n"]),
                                                 why=str(rnd.get("why") or ""), workers=list(rnd["workers"]),
                                                 done_hook=False, updated_at=datetime.now(UTC)))
        self._run(work)

    def rounds(self, study_id: str) -> list[dict[str, Any]]:
        r = self.rounds_t

        async def work(conn):
            rows = (await conn.execute(r.select().where(r.c.study_id == str(study_id)).order_by(r.c.n))).all()
            return [_round_dict(x) for x in rows]
        return self._run(work)

    def update_round(self, study_id: str, n: int, change: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None:
        r = self.rounds_t

        async def work(conn):
            row = (await conn.execute(r.select().where(r.c.study_id == str(study_id), r.c.n == int(n))
                                      .with_for_update())).first()
            if row is None:
                return None
            d = _round_dict(row)
            change(d)
            await conn.execute(r.update().where(r.c.study_id == str(study_id), r.c.n == int(n))
                               .values(why=d["why"], workers=d["workers"], done_hook=d["done_hook"],
                                       updated_at=datetime.now(UTC)))
            return d
        return self._run(work)

    # ---------------------------------------------------------------------------------------------- the pool
    def claim(self, picker: Picker, mark: Callable[[dict[str, Any]], None]) -> list[tuple[str, int, int]]:
        import sqlalchemy as sa
        s, r = self.studies, self.rounds_t

        async def work(conn):
            await conn.execute(sa.text("SELECT pg_advisory_xact_lock(:k)"), {"k": POOL_LOCK})
            # running studies, and stopped or ended ones that still have a worker out (they hold places until done)
            live = sa.select(r.c.study_id).where(sa.text(
                "EXISTS (SELECT 1 FROM jsonb_array_elements(workers) w WHERE (w->>'dispatched')::boolean "
                "AND w->>'state' IN ('waiting', 'working'))"))
            rows = (await conn.execute(s.select().where(sa.or_(s.c.status == "running", s.c.id.in_(live)))
                                       .order_by(s.c.started_at, s.c.id))).all()
            active = [_study_dict(x) for x in rows]
            ids = [a["id"] for a in active]
            rnds = [_round_dict(x) for x in (await conn.execute(
                r.select().where(r.c.study_id.in_(ids)).with_for_update())).all()] if ids else []
            chosen = picker(active, rnds)
            touched: dict[tuple[str, int], dict[str, Any]] = {}
            for sid, n, build in chosen:
                rd = next(x for x in rnds if x["study_id"] == sid and x["n"] == n)
                for w in rd["workers"]:
                    if w.get("build") == build:
                        mark(w)
                touched[(sid, n)] = rd
            for (sid, n), rd in touched.items():
                await conn.execute(r.update().where(r.c.study_id == sid, r.c.n == n)
                                   .values(workers=rd["workers"], updated_at=datetime.now(UTC)))
            return chosen
        return self._run(work)


__all__ = ["MemoryStudyStore", "POOL_LOCK", "STATUSES", "SqlStudyStore", "StudyStore", "now_iso"]
