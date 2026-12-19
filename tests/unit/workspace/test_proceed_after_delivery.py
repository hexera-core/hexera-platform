# Responsibility: Replay Areen's dev case of 18 Dec (FEA, mesh #1 delivered): he asked in words for a finer ring around
#   the big flange hole, Opus put the plan on the card, he typed "yes, start meshing" (nothing may start), then pressed
#   Proceed - and was refused "the engine selection behind that summary is no longer confirmed", because the engine he
#   confirmed for mesh #1 lapses an hour after it was confirmed. The press is his confirmation: it starts the run however
#   long mesh #1 and the talk about it took. The words never do.
# Boundaries: the REAL chat route, card record, card press, message authority (arm_for_press) and approval check
#   (approval.verify, run exactly as approval._open_transaction runs it under the row lock); only the job creation and
#   queue behind a passed check are faked (test_study_lead_proceed_route's harness).
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from fastapi import HTTPException  # noqa: E402

from meshpipeline.agents.intake import approval as ap  # noqa: E402
from meshpipeline.agents.intake import engine_selection as es  # noqa: E402
from meshpipeline.agents.intake import message as msg  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402

from .test_study_lead_proceed_route import JOB, SID, plan_up, route  # noqa: E402,F401

START_GATE = True
RING = "a finer ring around the 66 mm flange hole: about 1.2 mm, coarsening to 2.4 mm over 10 mm"


def _after_mesh_1(row, *, confirmed_ago_s: float) -> None:
    """The session as mesh #1 left it: its plan dispatched (so done with), the engine confirmed `confirmed_ago_s` ago."""
    now = time.time()
    row.intake_gate = {
        "approval": {"id": "a1", "status": ap.DISPATCHED, "owner": "alice", "session": str(SID), "selection_id": "sel1",
                     "payload": {"mesh_engine": "gmsh", "purpose": "fea"}, "summary": ap.PROCEED_ASK,
                     "created_at": now - confirmed_ago_s, "expires_at": now - confirmed_ago_s + 600,
                     "expected_confirmation_msg_count": 2, "job_id": "job-1", "dispatched_at": now - confirmed_ago_s},
        "selection": {"id": "sel1", "engine": "gmsh", "state": es.CONFIRMED, "session_id": str(SID),
                      "owner_id": "alice", "expires_at": now - confirmed_ago_s + es.CONFIRMED_TTL_S}}
    row.geometry_source_id = "src1"
    row.job_id = None


@pytest.fixture
def checked(route, monkeypatch):  # noqa: F811
    """The approval authority's own check under the lock; a run is queued only when it passes."""
    async def _confirm(session, session_repo, owner_id, session_id, **kw):
        locked = route.repo.row
        gate = dict(locked.intake_gate or {})
        users = len([m for m in locked.messages if isinstance(m, dict) and m.get("role") == "user"])
        ok, why = ap.verify(gate.get("approval"), owner_id=owner_id, session_id=str(session_id),
                            selection=gate.get("selection"), user_msg_count=users)
        if not ok:
            return SimpleNamespace(ok=False, job_id=None, status=ap.ConfirmStatus.refused,
                                   message=f"I did not start anything: {why}.")
        route.jobs.append(session_id)
        return SimpleNamespace(ok=True, job_id=JOB, message="Mesh generation accepted and queued.", status=None)
    monkeypatch.setattr(ap, "confirm_pending_approval", _confirm)
    monkeypatch.setattr(msg.uc, "needs_confirmation", lambda locked: False)     # (his unit was confirmed for mesh #1)
    return route


@pytest.mark.parametrize("confirmed_ago_s", [90 * 60, 10 * 60])
async def test_proceed_on_a_change_to_a_delivered_mesh_starts_it_however_long_ago_the_engine_was_confirmed(
        checked, confirmed_ago_s):
    _after_mesh_1(checked.repo.row, confirmed_ago_s=confirmed_ago_s)
    card = plan_up(RING, size=1.2, delivered=1)
    assert card["kind"] == "plan" and card["state"] == "waiting"
    # the go in words: nothing starts, the card is as it was
    await checked.send("yes, start meshing")
    assert checked.jobs == []
    now = await checked.card()
    assert now["id"] == card["id"] and now["can_approve"] is True, now.get("missing")
    # the press starts it
    try:
        got = await checked.press(now["id"], now["revision"])
    except HTTPException as exc:
        pytest.fail(f"Proceed was refused: {exc.detail}")
    assert checked.jobs == [SID] and got.job_id == JOB


@pytest.mark.parametrize("reply", [
    "I'm starting the build now with the 1.2 mm ring.",
    "Starting the remesh now.",
    "The build has started: a 1.2 mm ring around the hole.",
    "On it. I'll start the mesh with the finer ring.",
])
def test_a_reply_that_says_a_run_started_is_held_to_the_card(reply):
    out = EC.held_to_the_card(reply)
    assert "start" not in out.lower().replace("nothing has started", "") and out.endswith(EC.PRESS_LINE), out


@pytest.mark.parametrize("reply", [
    "Done: a 1.2 mm ring around the 66 mm hole, coarsening to 2.4 mm over 10 mm. Press Proceed on the card to build it.",
    "Mesh #1 had 390,849 elements; the ring adds about 40,000.",
    "I'll build it as soon as you press Proceed.",
])
def test_a_reply_that_claims_nothing_is_kept_as_it_is(reply):
    assert EC.held_to_the_card(reply) == reply
