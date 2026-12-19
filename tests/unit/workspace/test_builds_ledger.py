# Responsibility: Verify the build ledger (workspace A1): numbers per part never reused, a send-back rebuild gets its
#   parent, a study's reserved number takes its job, facts hold that build's settings and measured numbers (absent when
#   not measured), the backfill gives the same numbers twice, the steps add up, the job-end writer fills the row from
#   the run's record, and every row serves as the contract's Build.
from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from meshpipeline.application import build_ledger as BL
from meshpipeline.application import build_ledger_db as DB
from meshpipeline.application import build_ledger_record as R
from meshpipeline.application import change_request as CR
from meshpipeline.contracts import workspace as W

T0 = datetime(2026, 12, 17, 14, 0, tzinfo=UTC)


def _job(n: int, *, sid: str, payload: dict | None = None, cells: int | None = 1000, status: str = "succeeded",
         minutes: int = 10):
    fr = None
    if status in ("succeeded", "failed"):
        fr = {"schema_version": 5, "status": status, "engine": "gmsh",
              **({"mesh_size": {"cells": cells}} if cells else {}),
              **({"failure_detail": "The volume could not be filled."} if status == "failed" else {})}
    return SimpleNamespace(id=uuid.UUID(int=n), owner_id="u1", organization_id=None, status=status,
                           created_at=T0 + timedelta(hours=n), started_at=T0 + timedelta(hours=n),
                           ended_at=(T0 + timedelta(hours=n, minutes=minutes)) if fr else None,
                           dispatch_payload={"session_id": sid, "mesh_engine": "gmsh", **(payload or {})},
                           final_result=fr)


class _Db:
    async def flush(self):
        return None


def _row(**kw):
    base = {"id": uuid.uuid4(), "parent_build_id": None, "study_id": None, "round": None, "version": None,
            "status": "building", "engine": "", "started_by": "user", "worker_mode": None, "started_at": None,
            "ended_at": None, "facts": {}, "checks": [], "steps": [], "tries": [], "pictures": [], "summary": "",
            "final": False, "job_id": None}
    base.update(kw)
    return SimpleNamespace(**base)


class _Repo:
    def __init__(self, jobs, sid):
        self.jobs, self.rows = list(jobs), []
        self.the_part = SimpleNamespace(id=sid, owner_id="u1", organization_id=None)

    async def part(self, db, sid):
        return self.the_part

    async def lock_session(self, db, sid):
        return None

    async def list_for_session(self, db, sid):
        return list(self.rows)

    async def jobs_of_session(self, db, sid, owner_id):
        return sorted([j for j in self.jobs if j.dispatch_payload.get("session_id") == str(sid)],
                      key=lambda j: j.created_at)

    def new(self, db, *, session_id, owner_id, organization_id, number, job_id=None):
        row = _row(session_id=session_id, owner_id=owner_id, organization_id=organization_id, number=number,
                   job_id=job_id)
        self.rows.append(row)
        return row


def _change_payload(parent_id: uuid.UUID) -> dict:
    note = CR.change_note("finer here", [], of_job_id=str(parent_id))
    return {"user_notes": [note], "review_brief_txt": CR.brief_line("finer here", [], of_job_id=str(parent_id))}


@pytest.fixture
def part():
    sid = uuid.uuid4()
    first = _job(1, sid=str(sid), cells=1200)
    # a second look's rebuild of #1, then a change asked on #2
    second = _job(2, sid=str(sid), cells=1500, payload={"user_dispute": {"of_job_id": str(first.id),
                                                                          "mode": "rebuild"}})
    third = _job(3, sid=str(sid), cells=2100, payload=_change_payload(second.id))
    return sid, [first, second, third]


async def test_a_part_with_two_send_backs_lists_three_builds_with_their_parents_and_cells(part):
    sid, jobs = part
    repo = _Repo(reversed(jobs), sid)       # the order jobs come back in does not matter: start time numbers them
    rows = await DB.sync(_Db(), sid, repo=repo)
    numbers = {r.id: r.number for r in rows}
    builds = [DB.to_build(r, numbers=numbers) for r in rows]
    assert [b["number"] for b in builds] == [1, 2, 3]
    assert [b["parent"] for b in builds] == [None, 1, 2]
    assert [b["facts"]["cells"] for b in builds] == [1200, 1500, 2100]
    assert [b["job_id"] for b in builds] == [str(j.id) for j in jobs]
    for b in builds:
        W.Build.model_validate(b)


async def test_running_the_backfill_twice_gives_the_same_numbers(part):
    sid, jobs = part
    repo = _Repo(jobs, sid)
    first = [(r.job_id, r.number) for r in await DB.sync(_Db(), sid, repo=repo)]
    again = [(r.job_id, r.number) for r in await DB.sync(_Db(), sid, repo=repo)]
    assert first == again and len(repo.rows) == 3


async def test_a_later_build_takes_the_next_number_and_numbers_are_never_reused(part):
    sid, jobs = part
    repo = _Repo(jobs, sid)
    await DB.sync(_Db(), sid, repo=repo)
    # a job of the part deleted later (its row stays, job_id SET NULL) and a new build started
    next(r for r in repo.rows if r.number == 2).job_id = None
    repo.jobs = [jobs[0], jobs[2], _job(4, sid=str(sid))]
    rows = await DB.sync(_Db(), sid, repo=repo)
    assert [r.number for r in rows] == [1, 2, 3, 4] and rows[-1].job_id == uuid.UUID(int=4)
    assert R.number_new([1, 2, 5], 2) == [6, 7]


async def test_a_study_point_takes_the_number_reserved_for_its_job(part):
    sid, jobs = part
    repo = _Repo(jobs[:1], sid)
    await DB.sync(_Db(), sid, repo=repo)
    reserved = repo.new(None, session_id=sid, owner_id="u1", organization_id=None, number=2)
    reserved.study_id = "st_1"
    repo.jobs.append(_job(5, sid=str(sid), payload={"study": {"id": "st_1", "round": 1, "worker_mode": "fix",
                                                               "build": 2}}))
    rows = await DB.sync(_Db(), sid, repo=repo)
    assert [r.number for r in rows] == [1, 2] and rows[1].job_id == uuid.UUID(int=5)
    assert (rows[1].round, rows[1].worker_mode, rows[1].started_by) == (1, "fix", "opus")


async def test_a_build_written_at_its_end_keeps_its_facts_through_the_sync(part):
    sid, jobs = part
    repo = _Repo(jobs, sid)
    rows = await DB.sync(_Db(), sid, repo=repo)
    rows[0].facts, rows[0].final = {"cells": 1200, "worst_shape": 0.31, "base_size_mm": 4.0}, True
    rows = await DB.sync(_Db(), sid, repo=repo)
    assert rows[0].facts["worst_shape"] == 0.31


def test_status_words():
    assert R.status_of("running", None) == "building"
    assert R.status_of("pending_review", None) == "building"
    assert R.status_of("succeeded", {}) == "passed"
    assert R.status_of("succeeded", {"requirement_caveats": [{"x": 1}]}) == "notes"
    assert R.status_of("failed", {}) == "not_delivered"
    assert R.status_of("cancelled", {}) == "stopped"


def test_a_first_mesh_has_no_parent_and_a_second_look_that_only_looks_has_none():
    assert R.parent_job_of({}, "a") is None
    assert R.parent_job_of({"user_dispute": {"of_job_id": "p", "mode": "review"}}, "a") is None
    assert R.parent_job_of({"user_dispute": {"of_job_id": "p"}}, "a") == "p"


def test_facts_hold_the_settings_and_the_measured_numbers_and_nothing_unmeasured():
    engineer = {
        "controls": [{"op": "size", "where": ["all"], "size_mm": 5.0}, {"op": "size", "where": ["F3"], "size_mm": 1},
                     {"op": "growth", "rate": 1.25}, {"op": "size", "where": ["all"], "size_mm": 4.0},
                     {"op": "layers", "where": ["P1"], "count": 8, "first_mm": 0.012},
                     {"op": "elements", "kind": "tetrahedra", "order": 2}],
        "numbers": {"elements": 3_400_000, "nodes": 3_610_000, "quality": {"min": 0.23, "inverted": 0},
                    "under_floor": 0, "size_mm": {"min": 0.4, "median": 3.1, "max": 38.0}, "growth": {"max": 1.3}},
        "summary": {"layers": {"all": 7.6}, "cfd": {"coverage_pct": 97.2}},
    }
    f = R.facts_of(engineer=engineer, final_result={"mesh_size": {"cells": 99}}, seconds=689.04)
    assert f["base_size_mm"] == 4.0                      # the later command on 'all' wins
    assert f["growth"] == 1.25 and f["layers"] == 8 and f["first_layer_mm"] == 0.012
    assert f["local_sizes"] == 1 and f["element_kind"] == "tetrahedra" and f["element_order"] == 2
    assert f["cells"] == 3_400_000                       # the engineer's measured count wins over the run's record
    assert f["worst_shape"] == 0.23 and f["under_floor"] == 0 and f["inverted"] == 0
    assert (f["size_min_mm"], f["size_median_mm"], f["size_max_mm"]) == (0.4, 3.1, 38.0)
    assert f["growth_max"] == 1.3 and f["layers_built"] == 7.6 and f["layer_cover_pct"] == 97.2
    assert f["seconds"] == 689.0
    for absent in ("y_plus_est_max", "cad_gap_max_mm", "cells_across_min", "max_non_ortho"):
        assert absent not in f
    assert all(v is not None for v in f.values())


def test_a_word_or_nan_is_never_a_measured_fact_and_null_is_never_kept():
    f = R.facts_of(engineer={"numbers": {"elements": float("nan"), "quality": {"min": "n/a"}}})
    assert "cells" not in f and "worst_shape" not in f
    assert R.clean_facts({"cells": None, "worst_shape": float("inf"), "engine": "", "kind": "tet", "n": 0}) == \
        {"kind": "tet", "n": 0}


def test_the_steps_add_up_to_the_steps_timed():
    stages = [{"key": "measuring", "seconds": 10}, {"key": "sizing", "seconds": 20}, {"key": "surface", "seconds": 100},
              {"key": "volume", "seconds": 300}, {"key": "optimising", "seconds": 40}, {"key": "writing", "seconds": 30}]
    steps = R.steps_of(stages)
    assert [s["name"] for s in steps] == ["Getting the machine ready", "Meshing the surface", "Filling the volume",
                                          "Improving the elements"]
    assert steps[0]["seconds"] is None                  # not timed: never 0
    assert sum(s["seconds"] or 0 for s in steps) == pytest.approx(sum(s["seconds"] for s in stages))
    flow = R.steps_of([{"key": "layers", "seconds": 211}], flow=True)
    assert [s["name"] for s in flow][3] == "Boundary layers" and flow[3]["seconds"] == 211


def test_tries_say_which_one_was_kept():
    tries = R.tries_of({"delivered": "b2", "tries": [{"id": "b1", "why": "worse than b2 on skew"}, {"id": "b2"},
                                                     {"id": "b3", "why": "did not build"}]})
    assert [t["kept"] for t in tries] == [False, True, False] and tries[0]["why"].startswith("worse")


def test_the_fewest_elements_through_a_wall_are_read_in_each_form_a_mesh_records_them():
    got = [R.measured_of({}, {"through_wall": w}).get("cells_across_min") for w in (
        {"min": 3.2}, [{"min": 4.0}, {"cells": 2.5}], {"F1": 27.84, "F5": 1.97, "F7": 9.32}, {}, {"min": None}, None)]
    assert got == [3.2, 2.5, 1.97, None, None, None]


def test_summary_is_written_from_the_record():
    assert R.summary_of("passed", {"cells": 3_400_000, "worst_shape": 0.234}) == \
        "Passed at 3.4 M cells; worst shape 0.23."
    assert R.summary_of("not_delivered", {}, {"failure_detail": "Layers  collapsed."}) == \
        "Not delivered: Layers collapsed."
    assert R.summary_of("building", {}) == ""


def test_a_row_serves_as_the_contract_build():
    row = _row(number=4, job_id=uuid.uuid4(), status="notes", engine="hexcore", started_by="opus", worker_mode="fix",
               version="Wing v1.2", started_at=T0, ended_at=T0 + timedelta(seconds=689),
               facts={"cells": 3, "worst_shape": 0.2, "nodes": None},
               checks=[{"name": "Cells", "field": "cells", "op": "<=", "limit": 2, "value": 3, "result": "failed",
                        "measure": None}],
               steps=[{"name": "Filling the volume", "seconds": 362, "reused": False}],
               tries=[{"id": "b1", "kept": True, "why": "kept"}], summary="x")
    full = DB.to_build(row, numbers={})
    W.Build.model_validate(full)
    assert full["fails"] == 1 and full["seconds"] == 689 and full["status_words"] == "Passed with notes"
    assert full["started_at"] == "2026-12-17T14:00:00Z" and full["version"] == "Wing v1.2"
    assert "nodes" not in full["facts"]


def test_the_workspace_record_reads_the_newest_attempts_files(tmp_path):
    attempt = tmp_path / "generation_1" / "attempt_2"
    attempt.mkdir(parents=True)
    (attempt / R.ENGINEER_FILE).write_text(json.dumps({"delivered": "b1", "controls": [], "tries": []}))
    (attempt / "fea_times.json").write_text(json.dumps({"rule": "RUN-11", "total_s": 30,
                                                        "stages": [{"key": "volume", "seconds": 30}]}))
    rec = DB.workspace_record(tmp_path)
    assert rec["engineer"]["delivered"] == "b1" and rec["stages"][0]["key"] == "volume"
    assert DB.workspace_record(None) == {} and DB.workspace_record(tmp_path / "nowhere") == {}


# ---------------------------------------------------------------------------------------------- the job-end writer
@pytest.fixture
def wired(part, monkeypatch):
    """record_job_end and note_try against the fake repository and a fake job store."""
    import meshpipeline.persistence.repositories.build_repository as BR
    import meshpipeline.persistence.repositories.job_repository as JR
    sid, jobs = part
    repo = _Repo(jobs, sid)
    monkeypatch.setattr(BR, "BuildRepository", lambda: repo)

    class _Jobs:
        async def get_internal(self, db, job_id):
            return next((j for j in repo.jobs if j.id == job_id), None)

    monkeypatch.setattr(JR, "JobRepository", _Jobs)

    @asynccontextmanager
    async def factory():
        yield _Db()

    return sid, jobs, repo, factory


async def test_the_job_end_writer_fills_the_row_from_the_runs_record(wired, tmp_path):
    sid, jobs, repo, factory = wired
    (tmp_path / R.ENGINEER_FILE).write_text(json.dumps({
        "engine": "gmsh", "delivered": "b2",
        "controls": [{"op": "size", "where": ["all"], "size_mm": 3.0}],
        "numbers": {"elements": 1510, "quality": {"min": 0.31}},
        "tries": [{"id": "b1", "why": "worse than b2 on shape"}, {"id": "b2"}]}))
    (tmp_path / "fea_times.json").write_text(json.dumps({"stages": [{"key": "volume", "seconds": 40}]}))
    got = await DB.record_job_end(str(jobs[1].id), str(sid), workspace=tmp_path, db_factory=factory)
    W.Build.model_validate(got)
    assert got["number"] == 2 and got["parent"] == 1 and got["status"] == "passed"
    assert got["facts"]["cells"] == 1510 and got["facts"]["base_size_mm"] == 3.0 and got["facts"]["worst_shape"] == 0.31
    assert [t["kept"] for t in got["tries"]] == [False, True]
    assert next(s for s in got["steps"] if s["name"] == "Filling the volume")["seconds"] == 40
    assert got["summary"] == "Passed at 1,510 cells; worst shape 0.31."
    assert repo.rows[1].final is True
    # a job of no part is left alone
    repo.jobs.append(SimpleNamespace(**{**vars(_job(9, sid="")), "dispatch_payload": {}}))
    assert await DB.record_job_end(str(uuid.UUID(int=9)), "", db_factory=factory) is None


async def test_an_engineer_try_is_listed_while_it_runs_and_once(wired):
    sid, jobs, repo, factory = wired
    running = _job(4, sid=str(sid), status="running")
    repo.jobs.append(running)
    for _ in range(2):
        await DB.note_try(str(running.id), str(sid), "b1", ok=True, db_factory=factory)
    await DB.note_try(str(running.id), str(sid), "b2", ok=False, db_factory=factory)
    row = next(r for r in repo.rows if r.job_id == running.id)
    assert row.tries == [{"id": "b1", "kept": False, "why": ""}, {"id": "b2", "kept": False, "why": "did not build"}]


def test_the_database_is_the_default_backend():
    old = BL.use(None)
    try:
        assert isinstance(BL.backend(), DB.DbLedger)
    finally:
        BL.use(old)
