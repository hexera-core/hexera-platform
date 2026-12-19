# Responsibility: Verify THE PROJECTS LIST (19 Dec): one row per part's conversation with its runs inside (a redo in
#   the same chat is a run, never a row), newest activity first, titled by the user's name, else the file; read in TWO
#   lean queries that never select a job's whole dispatch payload or final record (the run list did, and the page gave
#   up); fast on a user with hundreds of runs; and a rename that persists, is the caller's own and keeps its place.
# Boundaries: the application module and the routes over a recording session double; Postgres timing lives in
#   tests/integration/test_projects_list_postgres.py.
from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from meshpipeline.api.v1 import projects as route
from meshpipeline.api.v1.simulation import mesh_kind_of
from meshpipeline.application import projects as P
from meshpipeline.persistence.models import ChatSession, SimulationJob

pytestmark = pytest.mark.asyncio

T0 = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
PASSED = {"status": "succeeded", "reviewer_verdict": "passed", "requirement_caveats": [], "purpose": "structural",
          "mesh_size": {"noun": "elements"}}


def part(sid, *, name=None, file="fea_bracket.step", label="bracket", at=T0):
    return SimpleNamespace(id=sid, name=name, domain=label, file=file, created_at=at, updated_at=at)


def run(sid, *, at, status="succeeded", final=PASSED, number=None, file="fea_bracket.step", rerun=False):
    return SimpleNamespace(id=uuid.uuid4(), status=status, created_at=at, ended_at=at + timedelta(minutes=4),
                           current_attempt=1, failed_reason=None, is_rerun=rerun,
                           session_id=str(sid) if sid else None, purpose="structural", final=final,
                           file=file, label="bracket", build_number=number)


def grouped(parts, runs):
    return P.group(parts, sorted(runs, key=lambda r: r.created_at, reverse=True), kind_of=mesh_kind_of)


async def test_a_redo_in_the_same_chat_is_a_run_of_the_project_not_a_row():
    a, b = uuid.uuid4(), uuid.uuid4()
    runs = [run(a, at=T0 + timedelta(hours=1), number=1), run(a, at=T0 + timedelta(hours=2), number=2),
            run(a, at=T0 + timedelta(hours=3), number=3), run(b, at=T0 + timedelta(minutes=30), file="wing_v3.step")]
    got = grouped([part(a), part(b, file="wing_v3.step")], runs)
    assert [p["id"] for p in got] == [str(a), str(b)], "one row per project, the newest activity first"
    first = got[0]
    assert first["run_count"] == 3 and [r["build_number"] for r in first["runs"]] == [3, 2, 1]
    assert first["latest_run_id"] == first["runs"][0]["id"], "the row opens the chat at its newest run"
    assert first["title"] == "Fea bracket" and got[1]["title"] == "Wing v3"
    assert first["review_outcome"] == "passed" and first["mesh_kind"] == "fea_solid"
    assert (first["tone"], first["status_words"], first["kind_words"]) == ("ok", "Ready", "FEA solid")


async def test_the_marks_read_as_the_run_list_reads_them():
    assert P.mark("succeeded", "passed_with_notes") == {"tone": "warn", "status_words": "Ready",
                                                          "verdict": "Passed, with notes"}
    assert P.mark("failed", "wrong_problem")["verdict"] == "Failed: the mesh did not fit the request"
    assert P.mark("running", None)["tone"] == "live"
    assert P.mark("some_new_state", None)["status_words"] == "Some new state"


async def test_a_part_with_no_run_yet_is_a_project_and_a_run_with_no_chat_is_its_own():
    a = uuid.uuid4()
    lone = run(None, at=T0 + timedelta(hours=5), file="duct.stp")
    got = grouped([part(a, at=T0)], [lone])
    by_id = {p["id"]: p for p in got}
    assert by_id[str(a)]["run_count"] == 0 and by_id[str(a)]["latest_run_id"] is None
    solo = by_id[f"run:{lone.id}"]
    assert solo["session_id"] is None and solo["run_count"] == 1 and solo["title"] == "Duct"


async def test_the_users_name_wins_over_the_file_and_a_rename_is_cleaned():
    a = uuid.uuid4()
    assert grouped([part(a, name="Left bracket, rev B")], [])[0]["title"] == "Left bracket, rev B"
    assert P.clean_name("  Left \n bracket  ") == "Left bracket"
    assert P.clean_name("   ") is None, "nothing typed puts the file's name back"
    assert len(P.clean_name("x" * 500)) == P.NAME_MAX
    assert P.project_title(name=None, file=None, label=None) == "Untitled project"


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class _Recorder:
    """An AsyncSession double that records every statement and answers with the rows it was given."""

    def __init__(self, parts=(), runs=()):
        self.statements = []
        self.parts, self.runs = list(parts), list(runs)

    async def execute(self, statement):
        self.statements.append(statement)
        first = statement.selected_columns[0].table.name
        return _Result(self.runs if first == "simulation_jobs" else self.parts)


def _big_columns(statement):
    """The whole JSON columns a statement selects (a key read inside jsonb_build_object is not one)."""
    whole = {SimulationJob.__table__.c.dispatch_payload, SimulationJob.__table__.c.final_result,
             ChatSession.__table__.c.messages}
    return [c for c in statement.selected_columns if any(c is w for w in whole)]


def _many(projects=60, runs_each=8):
    parts, runs = [], []
    for i in range(projects):
        sid = uuid.uuid4()
        parts.append(part(sid, file=f"part_{i}.step", at=T0 + timedelta(minutes=i)))
        for n in range(runs_each):
            runs.append(run(sid, at=T0 + timedelta(minutes=i, seconds=n), number=n + 1))
    runs.sort(key=lambda r: r.created_at, reverse=True)
    return parts, runs


async def test_the_list_is_two_queries_and_never_reads_the_big_columns():
    parts, runs = _many()
    db = _Recorder(parts, runs)
    got = await P.list_projects(db, "engineer@example.com", kind_of=mesh_kind_of)
    assert len(db.statements) == 2, "one read of the parts and one of the runs, never a read per row"
    for st in db.statements:
        assert not _big_columns(st), f"the list selects a whole JSON column: {_big_columns(st)}"
    assert len(got["items"]) == 60 and all(p["run_count"] == 8 for p in got["items"]) and got["more"] is False


async def test_hundreds_of_runs_group_in_well_under_a_second():
    parts, runs = _many(projects=150, runs_each=12)        # 1,800 runs
    db = _Recorder(parts, runs)
    t = time.perf_counter()
    got = await P.list_projects(db, "engineer@example.com", kind_of=mesh_kind_of)
    took = time.perf_counter() - t
    assert len(got["items"]) == 150
    assert took < 0.5, f"grouping 1,800 runs took {took:.2f} s"


async def test_more_says_when_older_projects_were_left_out(monkeypatch):
    parts, runs = _many(projects=5, runs_each=1)
    got = await P.list_projects(_Recorder(parts, runs), "e", limit=3, kind_of=mesh_kind_of)
    assert len(got["items"]) == 3 and got["more"] is True


async def test_the_reads_are_scoped_to_the_caller():
    db = _Recorder()
    await P.list_projects(db, "engineer@example.com", kind_of=mesh_kind_of)
    for st in db.statements:
        sql = str(st.compile(compile_kwargs={"literal_binds": True}))
        assert "engineer@example.com" in sql, "every read carries the tenant predicate"


class _NullDb:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return False


async def test_a_rename_of_someone_elses_project_is_not_found(monkeypatch):
    async def none(*a, **k):
        return None

    monkeypatch.setattr(route, "get_db", lambda: _NullDb())
    monkeypatch.setattr(route.P, "rename_project", none)
    with pytest.raises(HTTPException) as e:
        await route.rename_project(uuid.uuid4(), route.RenameIn(name="Mine now"), owner_id="o", organization_id="")
    assert e.value.status_code == 404


async def test_a_rename_persists_through_the_repository_and_answers_the_new_title(monkeypatch):
    sid, stored = uuid.uuid4(), {}

    async def rename(db, session_id, owner_id, *, organization_id="", name):
        stored[session_id] = name
        return True

    async def one(db, session_id, owner_id, *, organization_id=""):
        return part(session_id, name=stored.get(session_id))

    monkeypatch.setattr(P.repo, "rename", rename)
    monkeypatch.setattr(P.repo, "part", one)
    got = await P.rename_project(object(), sid, "o", "  Left  bracket ")
    assert stored[sid] == "Left bracket" and got["title"] == "Left bracket" and got["name"] == "Left bracket"
    got = await P.rename_project(object(), sid, "o", "")
    assert stored[sid] is None and got["title"] == "Fea bracket", "an empty name puts the file's name back"


async def test_the_rename_keeps_the_projects_place_in_the_list():
    from meshpipeline.persistence.repositories.project_repository import ProjectRepository

    class _Db:
        async def execute(self, statement):
            self.statement = statement
            return SimpleNamespace(rowcount=1)

    db = _Db()
    assert await ProjectRepository().rename(db, uuid.uuid4(), "o", name="New") is True
    sql = str(db.statement.compile())
    assert "updated_at=chat_sessions.updated_at" in sql.replace(" ", ""), "a rename is not activity"
