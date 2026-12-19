# Responsibility: Verify the approval authority is idempotent for a session whose run already exists.
import logging
import uuid
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import approval as ap


async def test_an_approval_of_an_already_linked_session_answers_its_job_and_dispatches_nothing(monkeypatch):
    existing_job = uuid.uuid4()
    session = SimpleNamespace(job_id=existing_job, geometry_source={"source_id": "s"}, request_txt="req",
                              intake_gate=None)

    def _boom(*a, **k):
        raise AssertionError("run_simulation must NOT be dispatched for an already-linked session")
    monkeypatch.setattr("meshpipeline.adapters.pipeline_execution.celery.run_simulation",
                        SimpleNamespace(apply_async=_boom), raising=False)
    try:
        got = await ap.confirm_pending_approval(session, None, "alice", uuid.uuid4(), logger=logging.getLogger("t"))
    except ap.ApprovalTransactionError as exc:
        got = exc.outcome
    assert got.ok and got.job_id == existing_job


@pytest.mark.parametrize("status,ok", [(ap.ConfirmStatus.already_running, True), (ap.ConfirmStatus.refused, False)])
def test_only_a_run_that_exists_is_ok(status, ok):
    assert ap.ConfirmOutcome(status).ok is ok
