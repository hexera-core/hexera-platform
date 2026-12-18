# Responsibility: The workspace packages' shared test helpers (seam, package 00): fake_session (what a registered tool or
#   hook may read of a session), fake_ledger (an in-memory build ledger installed behind application/build_ledger),
#   fixtures_dir (the contract's examples) and registry_snapshot (registrations made in a test are undone after it).
# Boundaries: no network, no database, no mesher. Every workspace package's unit tests use these; only package 00 edits.
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from meshpipeline.application import build_ledger
from meshpipeline.contracts.workspace import Build, Check

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "workspace"

STATUS_WORDS = {"building": "Building", "passed": "Passed", "notes": "Passed with notes",
                "not_delivered": "Not delivered", "stopped": "Stopped"}


@dataclass
class FakeSession:
    """What a registered tool or hook may read of an engineer session: session_id, role, t (the turn) and brief."""

    session_id: str = "s_test"
    role: str = "lead"
    t: dict[str, Any] = field(default_factory=lambda: {"mode": "talk", "running": False, "phase": "talk"})
    brief: dict[str, Any] | None = None


class MemoryLedger:
    """The build ledger in memory, with the database ledger's rules: numbers per part, after the highest ever given
    (never reused); a fact that was not measured is absent; list_builds in number order."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[int, dict[str, Any]]] = {}
        self.top: dict[str, int] = {}
        self.checks: dict[str, list[dict]] = {}

    def _row(self, sid: str, n: int) -> dict[str, Any]:
        try:
            return self.rows[sid][n]
        except KeyError:
            raise KeyError(f"part {sid} has no build #{n}") from None

    def _build(self, row: dict[str, Any]) -> Build:
        return Build.model_validate({k: v for k, v in row.items() if not k.startswith("_")})

    def list_builds(self, session_id: str, *, study_id: str | None = None) -> list[Build]:
        rows = sorted((self.rows.get(session_id) or {}).values(), key=lambda r: r["number"])
        return [self._build(r) for r in rows if study_id is None or r.get("study_id") == study_id]

    def get_build(self, session_id: str, number: int) -> Build | None:
        row = (self.rows.get(session_id) or {}).get(int(number))
        return self._build(row) if row is not None else None

    def reserve_build(self, session_id: str, *, parent: int | None, study_id: str | None, round: int | None,
                      started_by: str, worker_mode: str | None, engine: str | None) -> int:
        n = self.top.get(session_id, 0) + 1
        self.top[session_id] = n
        self.rows.setdefault(session_id, {})[n] = {
            "number": n, "id": f"b_{session_id}_{n}", "job_id": "", "parent": parent, "study_id": study_id,
            "round": round, "version": None, "status": "building", "status_words": STATUS_WORDS["building"],
            "engine": engine or "", "started_by": "opus" if started_by == "opus" else "user",
            "worker_mode": worker_mode, "started_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "ended_at": None, "seconds": None, "facts": {}, "checks": [], "fails": 0, "summary": "", "steps": [],
            "tries": [], "pictures": []}
        return n

    def attach_job(self, session_id: str, number: int, job_id: str) -> None:
        self._row(session_id, number)["job_id"] = str(job_id)

    def finish_build(self, session_id: str, number: int, **fields: Any) -> None:
        row = self._row(session_id, number)
        if "facts" in fields:
            fields["facts"] = {k: v for k, v in (fields["facts"] or {}).items() if v is not None}
        row.update(fields)
        row["status_words"] = STATUS_WORDS.get(row["status"], row["status"])

    def add_facts(self, session_id: str, number: int, facts: dict) -> None:
        row = self._row(session_id, number)
        row["facts"] = {**row["facts"], **{k: v for k, v in facts.items() if v is not None}}

    def set_checks(self, session_id: str, number: int, checks: list[Check]) -> None:
        row = self._row(session_id, number)
        row["checks"] = [c.model_dump(mode="json") if isinstance(c, Check) else dict(c) for c in checks]
        row["fails"] = sum(1 for c in row["checks"] if c.get("result") == "failed")

    def set_version(self, session_id: str, number: int, label: str | None) -> None:
        self._row(session_id, number)["version"] = label

    def part_checks(self, session_id: str) -> list[dict]:
        return [dict(c) for c in self.checks.get(session_id) or []]

    def set_part_checks(self, session_id: str, checks: list[dict]) -> None:
        self.checks[session_id] = [dict(c) for c in checks]


@pytest.fixture
def fake_session():
    """fake_session(role="lead", session_id="s_test", t=None, brief=None) -> FakeSession."""
    def make(role: str = "lead", session_id: str = "s_test", t: dict | None = None,
             brief: dict | None = None) -> FakeSession:
        s = FakeSession(session_id=session_id, role=role, brief=brief)
        if t is not None:
            s.t = dict(t)
        return s
    return make


@pytest.fixture
def fake_ledger():
    """An in-memory ledger behind application/build_ledger for this test; the one before is put back after it."""
    ledger = MemoryLedger()
    old = build_ledger.use(ledger)
    yield ledger
    build_ledger.use(old)


@pytest.fixture
def fixtures_dir() -> Path:
    """tests/fixtures/workspace: the contract's own examples, word for word."""
    return FIXTURES


@pytest.fixture
def registry_snapshot():
    """Whatever a test registers in engineer/ws_registry is undone after it (the packages' own tools stay)."""
    from meshpipeline.engineer import ws_registry as R
    held = (dict(R._tools), list(R._prompts), {k: list(v) for k, v in R._hooks.items()}, set(R._loaded))
    yield R
    R._tools.clear()
    R._tools.update(held[0])
    R._prompts[:] = held[1]
    R._hooks.clear()
    R._hooks.update(held[2])
    R._loaded.clear()
    R._loaded.update(held[3])
