# Responsibility: THE BUILD LEDGER (workspace A1, spec F3): one row per build the user sees - a first mesh, a rebuild after
#   a send-back or a chat change, a study point - numbered per part (chat session) and never reused, with its parent, its
#   status, its facts (every setting Opus used and every measured number), checks, steps, tries and pictures.
# Owns: the ledger's calls every package uses (list_builds, get_build, reserve_build, attach_job, finish_build, add_facts,
#   set_checks, set_version, part_checks, set_part_checks), and the backend they go to (use()).
# Boundaries: it decides nothing. It records what was built and measured; a key that was not measured is absent, never
#   null or 0. The backend is the database (application/build_ledger_db.DbLedger) unless one is installed with use();
#   tests install tests/unit/workspace/conftest.fake_ledger. Every call has an async twin (alist_builds ...) for async
#   callers: the endpoints, Opus's tools and the job-end writer.
# Collaborates with: contracts/workspace.py (Build, Check), engineer/ws_tools/builds.py (look_builds, look_build),
#   api/v1/workspace/builds.py, packages 03 (checks), 04 and 05 (study builds), 06 (versions).
from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

from meshpipeline.contracts.workspace import Build, Check

_log = logging.getLogger(__name__)


class LedgerBackend(Protocol):
    """Where the ledger's rows live: the database (A1) or an in-memory ledger (tests)."""

    def list_builds(self, session_id: str, *, study_id: str | None = None) -> list[Build]: ...

    def get_build(self, session_id: str, number: int) -> Build | None: ...

    def reserve_build(self, session_id: str, *, parent: int | None, study_id: str | None, round: int | None,
                      started_by: str, worker_mode: str | None, engine: str | None) -> int: ...

    def attach_job(self, session_id: str, number: int, job_id: str) -> None: ...

    def finish_build(self, session_id: str, number: int, **fields: Any) -> None: ...

    def add_facts(self, session_id: str, number: int, facts: dict) -> None: ...

    def set_checks(self, session_id: str, number: int, checks: list[Check]) -> None: ...

    def set_version(self, session_id: str, number: int, label: str | None) -> None: ...

    def part_checks(self, session_id: str) -> list[dict]: ...

    def set_part_checks(self, session_id: str, checks: list[dict]) -> None: ...


_backend: Any = None


def use(backend: Any) -> Any:
    """Install the ledger's backend; returns the one it replaces (a test puts it back). None = the database."""
    global _backend
    old, _backend = _backend, backend
    return old


def backend() -> Any:
    """The installed backend, else the database ledger."""
    global _backend
    if _backend is None:
        from meshpipeline.application.build_ledger_db import DbLedger
        _backend = DbLedger()
    return _backend


async def _twin(name: str, *args: Any, **kw: Any) -> Any:
    """The async call: the backend's own a<name> when it has one, else its blocking call on a thread."""
    b = backend()
    own = getattr(b, "a" + name, None)
    if own is not None:
        return await own(*args, **kw)
    return await asyncio.to_thread(getattr(b, name), *args, **kw)


# ---------------------------------------------------------------------------------------------------------- the calls
def list_builds(session_id: str, *, study_id: str | None = None) -> list[Build]:
    """The part's builds in number order (a study's only, when given); [] when there are none."""
    return backend().list_builds(str(session_id), study_id=study_id)


def get_build(session_id: str, number: int) -> Build | None:
    """One build of the part, all fields; None when the part has no build with that number."""
    return backend().get_build(str(session_id), int(number))


def reserve_build(session_id: str, *, parent: int | None, study_id: str | None, round: int | None,
                  started_by: str, worker_mode: str | None, engine: str | None) -> int:
    """A new build's number, after the highest ever given for this part (never reused), with status "building"."""
    return backend().reserve_build(str(session_id), parent=parent, study_id=study_id, round=round,
                                  started_by=started_by, worker_mode=worker_mode, engine=engine)


def attach_job(session_id: str, number: int, job_id: str) -> None:
    """The pipeline job this build runs in."""
    backend().attach_job(str(session_id), int(number), str(job_id))


def finish_build(session_id: str, number: int, **fields: Any) -> None:
    """The build's end: status, facts, steps, summary, tries, pictures, ended_at ... (Build's own field names)."""
    backend().finish_build(str(session_id), int(number), **fields)


def add_facts(session_id: str, number: int, facts: dict) -> None:
    """Merge measured numbers into the build's facts; a key not measured stays absent (None values are dropped)."""
    backend().add_facts(str(session_id), int(number), dict(facts or {}))


def set_checks(session_id: str, number: int, checks: list[Check]) -> None:
    """The build's checks against the part's check list (its `fails` follows from them)."""
    backend().set_checks(str(session_id), int(number), list(checks or []))


def set_version(session_id: str, number: int, label: str | None) -> None:
    """The version label the build carries ("Wing v1.2"), or None to clear it."""
    backend().set_version(str(session_id), int(number), label)


def part_checks(session_id: str) -> list[dict]:
    """The part's check list (what every build is checked against); [] when none is set."""
    return backend().part_checks(str(session_id))


def set_part_checks(session_id: str, checks: list[dict]) -> None:
    """Replace the part's check list."""
    backend().set_part_checks(str(session_id), [dict(c) for c in checks or []])


# ------------------------------------------------------------------------------------------------- the async twins
async def alist_builds(session_id: str, *, study_id: str | None = None) -> list[Build]:
    return await _twin("list_builds", str(session_id), study_id=study_id)


async def aget_build(session_id: str, number: int) -> Build | None:
    return await _twin("get_build", str(session_id), int(number))


async def areserve_build(session_id: str, *, parent: int | None, study_id: str | None, round: int | None,
                         started_by: str, worker_mode: str | None, engine: str | None) -> int:
    return await _twin("reserve_build", str(session_id), parent=parent, study_id=study_id, round=round,
                       started_by=started_by, worker_mode=worker_mode, engine=engine)


async def aattach_job(session_id: str, number: int, job_id: str) -> None:
    await _twin("attach_job", str(session_id), int(number), str(job_id))


async def afinish_build(session_id: str, number: int, **fields: Any) -> None:
    await _twin("finish_build", str(session_id), int(number), **fields)


async def aadd_facts(session_id: str, number: int, facts: dict) -> None:
    await _twin("add_facts", str(session_id), int(number), dict(facts or {}))


async def aset_checks(session_id: str, number: int, checks: list[Check]) -> None:
    await _twin("set_checks", str(session_id), int(number), list(checks or []))


async def aset_version(session_id: str, number: int, label: str | None) -> None:
    await _twin("set_version", str(session_id), int(number), label)


async def apart_checks(session_id: str) -> list[dict]:
    return await _twin("part_checks", str(session_id))


async def aset_part_checks(session_id: str, checks: list[dict]) -> None:
    await _twin("set_part_checks", str(session_id), [dict(c) for c in checks or []])


def read_builds(session_id: str) -> list[Build]:
    """The part's builds for code that only reads them (the engineer's session.builds_of): list_builds, but never
    raises - [] when the ledger cannot answer, with a warning in the log."""
    try:
        return list_builds(session_id)
    except Exception:  # a read for context must not end a turn
        _log.warning("build ledger: reading builds of %s failed", session_id, exc_info=True)
        return []


__all__ = ["LedgerBackend", "aadd_facts", "aattach_job", "afinish_build", "aget_build", "alist_builds",
           "apart_checks", "areserve_build", "aset_checks", "aset_part_checks", "aset_version", "add_facts", "attach_job", "backend", "finish_build", "get_build", "list_builds",
           "part_checks", "read_builds", "reserve_build", "set_checks", "set_part_checks", "set_version", "use"]
