# Responsibility: THE BUILD LEDGER (workspace A1, spec F3): one row per build the user sees - a first mesh, a rebuild after
#   a send-back or a chat change, a study point - numbered per part (chat session) and never reused, with its parent, its
#   status, its facts (every setting Opus used and every measured number), checks, steps, tries and pictures.
# Owns: the ledger's calls every package uses (list_builds, get_build, reserve_build, attach_job, finish_build, add_facts,
#   set_checks, set_version, part_checks, set_part_checks), and the backend they go to (use()).
# Boundaries: it decides nothing. It records what was built and measured; a key that was not measured is absent, never
#   null or 0. The seam gives the calls and their shapes; the database backend lands with A1's full work. Until then the
#   default backend refuses every call (NotImplementedError) and tests install tests/unit/workspace/conftest.fake_ledger.
# Collaborates with: contracts/workspace.py (Build, Check), engineer/ws_tools/builds.py (look_builds, look_build),
#   api/v1/workspace/builds.py, packages 03 (checks), 04 and 05 (study builds), 06 (versions).
from __future__ import annotations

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


class _NotYet:
    """The seam's backend: the database rows land with A1's full work."""

    def __getattr__(self, name: str):
        def refuse(*_a: Any, **_k: Any) -> Any:
            raise NotImplementedError(f"build_ledger.{name}: the database ledger lands with A1 (package 00)")
        return refuse


_backend: Any = _NotYet()


def use(backend: Any) -> Any:
    """Install the ledger's backend; returns the one it replaces (a test puts it back)."""
    global _backend
    old, _backend = _backend, backend
    return old


def backend() -> Any:
    return _backend


# ---------------------------------------------------------------------------------------------------------- the calls
def list_builds(session_id: str, *, study_id: str | None = None) -> list[Build]:
    """The part's builds in number order (a study's only, when given); [] when there are none."""
    return _backend.list_builds(str(session_id), study_id=study_id)


def get_build(session_id: str, number: int) -> Build | None:
    """One build of the part, all fields; None when the part has no build with that number."""
    return _backend.get_build(str(session_id), int(number))


def reserve_build(session_id: str, *, parent: int | None, study_id: str | None, round: int | None,
                  started_by: str, worker_mode: str | None, engine: str | None) -> int:
    """A new build's number, after the highest ever given for this part (never reused), with status "building"."""
    return _backend.reserve_build(str(session_id), parent=parent, study_id=study_id, round=round,
                                  started_by=started_by, worker_mode=worker_mode, engine=engine)


def attach_job(session_id: str, number: int, job_id: str) -> None:
    """The pipeline job this build runs in."""
    _backend.attach_job(str(session_id), int(number), str(job_id))


def finish_build(session_id: str, number: int, **fields: Any) -> None:
    """The build's end: status, facts, steps, summary, tries, pictures, ended_at ... (Build's own field names)."""
    _backend.finish_build(str(session_id), int(number), **fields)


def add_facts(session_id: str, number: int, facts: dict) -> None:
    """Merge measured numbers into the build's facts; a key not measured stays absent (None values are dropped)."""
    _backend.add_facts(str(session_id), int(number), dict(facts or {}))


def set_checks(session_id: str, number: int, checks: list[Check]) -> None:
    """The build's checks against the part's check list (its `fails` follows from them)."""
    _backend.set_checks(str(session_id), int(number), list(checks or []))


def set_version(session_id: str, number: int, label: str | None) -> None:
    """The version label the build carries ("Wing v1.2"), or None to clear it."""
    _backend.set_version(str(session_id), int(number), label)


def part_checks(session_id: str) -> list[dict]:
    """The part's check list (what every build is checked against); [] when none is set."""
    return _backend.part_checks(str(session_id))


def set_part_checks(session_id: str, checks: list[dict]) -> None:
    """Replace the part's check list."""
    _backend.set_part_checks(str(session_id), [dict(c) for c in checks or []])


def read_builds(session_id: str) -> list[Build]:
    """The part's builds for code that only reads them (the engineer's session.builds_of): list_builds, but never
    raises - [] when the ledger cannot answer, with a warning in the log."""
    try:
        return list_builds(session_id)
    except Exception:  # a read for context must not end a turn
        _log.warning("build ledger: reading builds of %s failed", session_id, exc_info=True)
        return []


__all__ = ["LedgerBackend", "add_facts", "attach_job", "backend", "finish_build", "get_build", "list_builds",
           "part_checks", "read_builds", "reserve_build", "set_checks", "set_part_checks", "set_version", "use"]
