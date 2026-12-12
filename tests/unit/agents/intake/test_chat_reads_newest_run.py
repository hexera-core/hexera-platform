# Responsibility: Verify CHAT-F1 (dev, 11 Dec, session 4ada626d, exercise_jion): after a change run delivered (Face_31
# finer: 950 -> 3,741 triangles, median 1.85 -> 0.91 mm), "what changed on that face?" was answered from the FIRST run's
# mesh, and the session's job stayed on the first run. The session's last run is the newest change run marked in the
# conversation, the change run is linked to the session when it is kept, and the chat is given the picked face in both
# meshes - the run before (950 / 1.85) and this one (3,741 / 0.91).
# Boundaries: the database and the job store stubbed; the run's place indexes are the shapes the viewer payload stores.
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

from meshpipeline.agents.intake import message as msg
from meshpipeline.application import run_context as RC

FIRST = uuid.UUID("afad3050-0000-4000-8000-000000000001")
CHANGE = uuid.UUID("54b2a72d-0000-4000-8000-000000000002")
SID = uuid.UUID("4ada626d-7ae4-43b2-9ba5-165aa6f11114")
BEFORE = {"version": 1, "unit": "mm", "faces": {
    "Face_31": {"tris": 950, "edge_mm": [0.86, 1.85, 2.92], "measured_size_mm": 1.85},
    "Face_46": {"tris": 128, "edge_mm": [1.2, 1.85, 2.5], "measured_size_mm": 1.85}}}
AFTER = {"version": 1, "unit": "mm", "faces": {
    "Face_31": {"tris": 3741, "edge_mm": [0.45, 0.91, 1.5], "measured_size_mm": 0.91},
    "Face_46": {"tris": 128, "edge_mm": [1.2, 1.85, 2.5], "measured_size_mm": 1.85}}}
PICK = [{"id": "Face_31", "label": "Face 31"}]


def _conversation() -> list:
    return [{"role": "user", "content": "FEA please, static stress, 2 mm on the whole part"},
            {"role": "user", "content": "Proceed", "job_id": str(FIRST)},
            {"role": "user", "content": "make it finer here", "faces": PICK},
            {"role": "assistant", "content": "Starting a change run on Face_31.", "job_id": str(CHANGE)},
            {"role": "user", "content": "what changed on that face?", "faces": PICK}]


def test_the_newest_change_run_is_the_sessions_last_run_and_the_run_before_is_kept():
    # the link released after the change run ended: the approval still records the first run
    assert msg._run_chain(FIRST, _conversation()) == (CHANGE, str(FIRST))
    # still linked to the change run (the first message after it): the run before is still known
    assert msg._run_chain(CHANGE, _conversation()) == (CHANGE, str(FIRST))
    # a session with one run: as before
    assert msg._run_chain(FIRST, _conversation()[:2]) == (FIRST, "")
    # a run the conversation does not mark is left as it came
    other = uuid.uuid4()
    assert msg._run_chain(other, _conversation()) == (other, "")


def test_the_last_run_read_under_the_lock_is_the_change_run(monkeypatch):
    class _Jobs:
        async def get_internal(self, db, job_id):
            assert job_id == CHANGE, job_id
            return SimpleNamespace(status="succeeded", final_result={}, started_at=1)

    locked = SimpleNamespace(job_id=None, messages=_conversation())
    gate = {"approval": {"job_id": str(FIRST), "status": "dispatched"}}
    run = asyncio.run(msg._last_run(None, locked=locked, gate=gate, job_repo=_Jobs()))
    assert run.job_id == CHANGE and run.earlier_job_id == str(FIRST)
    state = run.previous.as_state()
    assert state["job_id"] == str(CHANGE) and state["earlier_job_id"] == str(FIRST)


def test_a_kept_change_run_is_linked_to_the_session():
    session = SimpleNamespace(id=SID, owner_id="u", job_id=FIRST, messages=_conversation()[:3])

    class _Repo:
        async def get_for_update(self, db, sid):
            return session

        async def append_message(self, db, sid, role, content, extra=None):
            session.messages.append({"role": role, "content": content, **(extra or {})})

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def commit(self):
            return None

    kept = asyncio.run(msg.keep_change_request(SID, "u", said="", reply="Starting a change run on Face_31.",
                                               job_id=str(CHANGE), session_repo=_Repo(), db_factory=_Db))
    assert kept and session.job_id == CHANGE
    assert session.messages[-1]["job_id"] == str(CHANGE)


def test_what_changed_at_the_picked_face_is_told_from_both_meshes():
    async def keyed(job_id):
        job = SimpleNamespace(status="succeeded", final_result={}, created_at=None, completed_at=None)
        return job, {"place_index": AFTER if job_id == str(CHANGE) else BEFORE}

    block = asyncio.run(RC.for_chat(str(CHANGE), "", reader=keyed, picked=PICK, this_turn=True,
                                    earlier_job_id=str(FIRST)))
    after = str(block["at_the_place_they_picked"])
    before = block["at_the_place_they_picked_in_the_run_before"]
    assert "3741" in after and "0.91" in after, after
    assert "950" in str(before) and "1.85" in str(before) and "BEFORE" in before["what_this_is"], before
    # a first run: no before
    alone = asyncio.run(RC.for_chat(str(FIRST), "", reader=keyed, picked=PICK, this_turn=True))
    assert "at_the_place_they_picked_in_the_run_before" not in alone
