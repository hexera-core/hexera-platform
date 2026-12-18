# Responsibility: Review 4's must-fix items for messages sent during a run, proven one test each: the store's atomic
# create is required (never a check then a write) and the bucket probe tells an atomic store from one that is not;
# the job's end does nothing while the job goes on under another worker, and only a finalized crash calls it; a run
# parked on a repair question is not handed over and its message waits; a cancel tells the user what became of their
# message; the change run's prompt never claims a mesh that was not made, and a run picked up by a new worker takes
# its messages into its own mesh; the console's reply poll learns when the run's follow-up is settled.
# Boundaries: an in-memory object store; the job's row and the chat as stand-ins; real gmsh builds on a synthetic part
# with recorded model replies for the two runs that need a build.
# Collaborates with: meshpipeline.engineer.record, meshpipeline.application.engineer_followup,
# meshpipeline.application.job_cancel, meshpipeline.application.engineer_chat, meshpipeline.engines.fea_engineer,
# tools/probe_create_once.py.
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.unit.engineer.test_engineer_review_3 import (
    SID,
    _a_record,
    _job,
    _left_in_the_record,
    _note,
    _plan_build_report,
    _Store,
    _wired,
    gmsh_needed,
)

from meshpipeline.engineer.ports import Recorded


class _NoAtomic(_Store):
    """A store with no atomic create at all."""

    create_object_if_absent = None


class _Racy(_Store):
    """A store whose "create if absent" is a check then a write: what a bucket that ignores the precondition gives."""

    def create_object_if_absent(self, *, local_path, object_key, content_type=None):
        if self.exists(object_key=object_key):
            return False
        self.upload_file(local_path=local_path, object_key=object_key)
        return True

    def get_bytes(self, *, object_key):
        return self.objects[object_key]


class _Atomic(_Store):
    def get_bytes(self, *, object_key):
        return self.objects[object_key]


# ------------------------------------------------------------- 1. an atomic create, or a refusal said out loud
def test_without_an_atomic_create_a_message_is_refused_loudly_and_the_probe_tells_the_stores_apart(
        tmp_path, monkeypatch, caplog, capsys):
    from meshpipeline.contracts import object_storage as OS
    from meshpipeline.engineer import record as REC
    plain = _NoAtomic()
    # said at the start, and refused - never a check then a write
    assert not OS.can_create_atomically(plain) and OS.can_create_atomically(_Store())
    with caplog.at_level(logging.ERROR):
        assert OS.say_if_no_atomic_create(logging.getLogger("t"), plain) is False
    assert OS.NO_ATOMIC_CREATE in caplog.text
    assert REC.add_midrun(tmp_path, SID, _note("finer holes", "m1"), store=plain) is False
    assert not [k for k in plain.objects if "/midrun/slot/" in k]
    with pytest.raises(OS.StorageError):
        REC.claim_midrun(SID, "m1", "jobA", store=plain)

    # the bucket probe (tools/probe_create_once.py): two writers at once, exactly one wins, the key is removed
    import sys

    from tools import probe_create_once as P
    monkeypatch.setattr(sys, "argv", ["probe", "--rounds", "3"])
    good = _Atomic(delay=0.2)
    monkeypatch.setattr(P, "build_object_store", lambda: good)
    assert P.main() == 0 and good.objects == {}
    assert "PASS" in capsys.readouterr().out
    bad = _Racy(delay=0.2)
    monkeypatch.setattr(P, "build_object_store", lambda: bad)
    assert P.main() == 1 and bad.objects == {}
    assert "NOT atomic" in capsys.readouterr().out


# ---------------------------------------- 2. nothing while the job goes on; only a finalized crash calls it
def test_the_jobs_end_does_nothing_while_the_job_goes_on_and_a_crash_calls_it_only_when_finalized(tmp_path,
                                                                                                  monkeypatch):
    from meshpipeline.engineer import record as REC
    store = _Store()
    _left_in_the_record(tmp_path, store, _note("make it 2 mm instead", "m7"))
    job = _job("running")                     # a fenced crash: another worker carries the job on
    EF, db, start, keep, started, kept = _wired(monkeypatch, job)
    assert asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep)) == {}
    assert started == [] and kept == []
    assert not REC.run_over(SID, "jobA", store=store) and REC.claimer(SID, "m7", store=store) is None
    assert not REC.settled(SID, "jobA", store=store)
    # the new owner's run ends without a mesh: the message waits on the card, said truly
    job.status = _job("failed").status
    got = asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep))
    assert got["card"] is True and started == []
    assert kept[0][2].startswith("This run did not deliver a mesh. The change you sent while it was building is on the card")
    assert REC.claimer(SID, "m7", store=store) == {"id": "m7", "by": "jobA", "delivered": False}
    assert REC.settled(SID, "jobA", store=store)
    # the worker's crash path calls it only when ITS failure was written (finalize_crash's outcome)
    src = (Path(__file__).resolve().parents[3] / "src/meshpipeline/application/pipeline_run.py").read_text()
    crash = src[src.index("_crash = await _finalize_crash("):]
    crash = crash[:crash.index("raise")]
    assert 'if req.session_id and getattr(_crash, "finalized", False):' in crash and "_engineer_followup(" in crash


# ------------------------------------------------- 3. a run parked on a repair question is not handed over
def test_a_run_parked_on_a_question_is_not_handed_over_and_its_message_waits(tmp_path, monkeypatch):
    from meshpipeline.engineer import record as REC
    store = _Store()
    _left_in_the_record(tmp_path, store, _note("make it 2 mm instead", "m7"))
    job = _job("pending_review")
    EF, db, start, keep, started, kept = _wired(monkeypatch, job)
    assert asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep)) == {}
    assert started == [] and kept == [] and not REC.run_over(SID, "jobA", store=store)
    assert [n["id"] for n in REC.leftovers(SID, store=store)] == ["m7"]      # still queued, unclaimed
    assert REC.claimer(SID, "m7", store=store) is None
    # the user answers and the run goes on to deliver: now it is handed over
    job.status = _job("succeeded").status
    asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep))
    assert kept[0][2].startswith("Here's the mesh. The change you sent while it was building is on the card: “make it "
                                 "2 mm instead”.") and started == []


# ------------------------------------------------------------- 4. a stop tells the user what became of it
def test_a_cancel_tells_the_user_their_message_is_kept_for_the_next_run(tmp_path, monkeypatch):
    from tests.unit.application.test_job_cancel import JOB, ORG, OWNER, _Jobs, _Lease, _Outbox, _row, _Session

    import meshpipeline.application.outbox_publisher as obp
    import meshpipeline.contracts.pipeline_execution as pe
    from meshpipeline.application import engineer_followup as EF
    from meshpipeline.application import job_cancel
    from meshpipeline.engineer import record as REC
    log, ended = [], []

    class _Launcher:
        async def revoke(self, job_id):
            return None
    monkeypatch.setattr(pe, "_launcher", _Launcher())

    async def deliver(session_factory, job_id, *, repo=None):
        log.append(("delivered",))
    monkeypatch.setattr(obp, "deliver_own_terminal_event", deliver)

    async def after_run(job_id, *, db_factory=None, **k):
        ended.append((job_id, [e[0] for e in log]))
        return {}
    monkeypatch.setattr(EF, "after_run", after_run)
    row = _row()
    out = asyncio.run(job_cancel.cancel_job(JOB, owner_id=OWNER, organization_id=ORG,
                                            session_factory=lambda: _Session(log), job_repo=_Jobs(row, log),
                                            lease_repo=_Lease(row, log), outbox_repo=_Outbox(log)))
    assert out.result is job_cancel.CancelResult.cancelled
    # the cancel takes the same step as every other ending, once the cancel is written and announced
    assert ended == [(str(JOB), ["lock", "evict", "transition", "final_result", "outbox", "commit", "delivered"])]

    # ...which says the message was not built, is kept, and how it gets built; it stays for the next run
    monkeypatch.undo()
    store = _Store()
    _left_in_the_record(tmp_path, store, _note("finer holes", "m8"))
    EF, db, start, keep, started, kept = _wired(monkeypatch, _job("cancelled"))
    asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep))
    assert started == []
    assert kept[0][2] == ("The run was stopped, so the change you sent while it was building was not made. It is on "
                          "the card: “finer holes”. Press Proceed to start it.")
    assert kept[0][3] == {"followup_of": "jobA", "followup": ["m8"]}
    assert [n["id"] for n in REC.leftovers(SID, store=store)] == ["m8"]


# --------------------------------------------------------------------------- 5. the prompts say what is true
def _full_record(tmp_path, store, *notes):
    """A real conversation's stored record (every field a session keeps), with these messages left untaken in it."""
    from meshpipeline.engineer import record as REC
    from meshpipeline.engineer import session as S
    run = tmp_path / "run"
    run.mkdir(parents=True)
    S.EngineerSession(run, purpose="fea", routes={}, engineer=None, checker=None).save()
    assert REC.save(run, SID, store=store)
    for n in notes:
        assert REC.add_midrun(tmp_path, SID, n, store=store)
    assert REC.save(run, SID, store=store)


def _drive_env(tmp_path, monkeypatch, store, replies):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes

    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.contracts import narration
    from meshpipeline.engineer import ports
    from meshpipeline.engineer import record as REC
    monkeypatch.setattr(REC, "_store", lambda s=None: store)
    monkeypatch.setattr(rtcfg, "WORKSPACE_BASE", str(tmp_path / "base"))
    said = []

    async def asay(publish, text, *, op_id="", quoted=()):
        said.append(text)
        return True
    monkeypatch.setattr(narration, "asay", asay)
    eng = Recorded(replies)
    monkeypatch.setattr(ports, "router_engineer", lambda job_id="", user_id="": eng)
    monkeypatch.setattr(ports, "router_checker", lambda job_id="", user_id="": checker_passes())
    return SP.bracket_with_holes(tmp_path), eng, said


@gmsh_needed
def test_the_change_run_after_a_failed_run_never_says_a_mesh_was_delivered(tmp_path, monkeypatch):
    from tests.unit.engineer.test_engineer_live import _Run, _stage

    from meshpipeline.contracts import user_notes as UN
    from meshpipeline.engineer import record as REC
    from meshpipeline.engineer.session import FOLLOWUP_FROM
    from meshpipeline.engines import fea_engineer as FE
    store = _Store()
    part, eng, said = _drive_env(tmp_path, monkeypatch, store,
                                 _plan_build_report(2.0, "2 mm", "2 mm everywhere. Engine: gmsh."))
    # the first run (jobA) failed: nothing was ever delivered; its end claimed the message for this change run
    _full_record(tmp_path, store, _note("make it 2 mm instead", "m7"))
    assert REC.claim_midrun(SID, "m7", "jobA", delivered=False, store=store)
    ws = tmp_path / "base" / "jobB" / "generation_0" / "attempt_0"
    _stage(part, ws)
    first = {"text": "Mesh it at 4 mm everywhere.", "source": "chat", "turn": 1}
    change = UN.make("make it 2 mm instead", source=UN.SOURCE_CONSOLE, change_of="jobA")
    state = {"purpose": "structural", "session_id": SID, "user_notes": [first, change]}
    assert asyncio.run(FE.drive(ws, state, job_id="jobB", publish=None, run=_Run()))[0]
    from meshpipeline.contracts.model_inference import is_effort_mark
    turn = json.dumps([m for m in eng.requests[0][0] if not is_effort_mark(m)][-1])
    assert "THE USER WROTE THESE DURING THE LAST RUN" in turn and "make it 2 mm instead" in turn
    assert "handed over" not in turn and "Start from the mesh delivered" not in turn
    assert "none was delivered before it" in turn and "start from scratch" in turn
    # with an earlier delivered mesh it starts from that one, and says so
    assert "Start from the last mesh delivered before it" in FOLLOWUP_FROM["earlier"]


@gmsh_needed
def test_a_run_picked_up_by_a_new_worker_takes_its_messages_into_its_own_mesh(tmp_path, monkeypatch):
    from tests.unit.engineer.test_engineer_live import _Run, _stage

    from meshpipeline.engines import fea_engineer as FE
    store = _Store()
    part, eng, said = _drive_env(tmp_path, monkeypatch, store,
                                 _plan_build_report(2.0, "2 mm", "2 mm everywhere. Engine: gmsh."))
    # the first worker's run took the message in but died before its record was stored: the record holds it untaken
    _full_record(tmp_path, store, {**_note("make it 2 mm instead", "m7"), "about": "fits_plan"})
    ws = tmp_path / "base" / "jobA" / "generation_1" / "attempt_0"
    _stage(part, ws)
    first = {"text": "Mesh it at 4 mm everywhere.", "source": "chat", "turn": 1}
    state = {"purpose": "structural", "session_id": SID, "user_notes": [first]}
    assert asyncio.run(FE.drive(ws, state, job_id="jobA", publish=None, run=_Run()))[0]
    talk = json.dumps(eng.requests[0][0])
    assert "THE USER WROTE DURING THIS RUN, before its first build" in talk and "make it 2 mm instead" in talk
    assert "LAST RUN" not in talk and "handed over" not in talk and "Messages sent during the last run" not in talk
    assert "Mesh it at 4 mm everywhere." in talk
    assert any(line == "Your message is going into this mesh: “make it 2 mm instead”." for line in said)


# ------------------------------------------------------ 6. the console waits until the follow-up is settled
def test_the_reply_poll_says_waiting_until_the_runs_follow_up_is_settled(tmp_path, monkeypatch):
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.engineer import record as REC
    from meshpipeline.persistence.models import JobStatus
    store = _Store()
    monkeypatch.setattr(REC, "_store", lambda s=None: store)
    row = {"key": "k1", "status": "thinking", "job_id": "00000000-0000-0000-0000-00000000000a"}
    monkeypatch.setattr(EC, "owed", lambda sid: dict(row))
    job = SimpleNamespace(status=JobStatus.running, updated_at=datetime.now(UTC))

    @asynccontextmanager
    async def db():
        async def get(_model, _id):
            return job
        yield SimpleNamespace(get=get)

    def ask(messages=()):
        return asyncio.run(EC.followup(SID, "k1", messages=list(messages), db_factory=db))
    assert ask() == "waiting"                                    # still being answered
    row.update(status="done")
    assert ask() is None                                         # a question: nothing was kept to build
    row.update(note="m7")
    assert ask() == "waiting"                                    # the run goes on (hours, if it must)
    job.status = JobStatus.pending_review
    assert ask() == "waiting"                                    # parked on a question: it waits too
    job.status = JobStatus.succeeded
    assert ask() == "waiting"                                    # ended: its end has not dealt with it yet
    line = {"role": "assistant", "content": "Here's the mesh. Now making the change…", "job_id": "jobB",
            "change_of": row["job_id"], "followup_of": row["job_id"], "followup": ["m7"]}
    assert ask([line]) == {"line": line["content"], "job_id": "jobB", "change_of": row["job_id"]}
    REC.mark_settled(SID, row["job_id"])
    assert ask() is None                                         # dealt with, nothing to say: it went into the mesh
    store.objects.clear()
    job.updated_at = datetime.now(UTC) - timedelta(minutes=20)
    assert ask() is None                                         # an end that never said: the wait ends anyway
    row.update(key="k2")
    assert ask() is None                                         # a newer message owns the poll


def test_a_message_the_store_refuses_is_said_at_once(tmp_path, monkeypatch):
    # (item 1's other half: a refused keep is never a silent promise)
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.engineer import record as REC
    plain = _NoAtomic()
    _a_record(tmp_path, plain)
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(REC, "_store", lambda s=None: plain)
    written = []
    monkeypatch.setattr(EC, "_write_owed", lambda sid, r: written.append(r))
    monkeypatch.setattr(EC, "owed", lambda *a, **k: {})

    async def talk(here, **k):
        return "Noted: it goes into the next version.", "", _note("one more thing", "m9"), False
    monkeypatch.setattr(EC, "_talk", talk)
    EC.run_talk(session_id=SID, owner_id="u1", key="k1", text="one more thing", running=True, job_id="jobA")
    # said ALONE: never the engineer's promise and its refusal in one reply (live run 2, 15 Dec); the reason is kept
    assert written[-1]["reply"] == EC.NOT_KEPT and "note" not in written[-1]
    assert written[-1]["not_kept_why"]
