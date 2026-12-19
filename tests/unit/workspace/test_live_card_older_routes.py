# Responsibility: Verify Areen's rule of 18 Dec on the OLDER ROUTES (internal CFD, shell, CFD from triangles), where the
#   intake's own plan is the card and no Opus session answers: the plan's submission puts its card up; ten ways of saying
#   go, each read as a go, start nothing and are answered with one line (press Proceed on the card); a new submission is
#   the same card's next revision, the old one refused; a plan withdrawn takes its card back; the press starts its run.
# Boundaries: the harness is test_study_lead_proceed_route's, with the engineer's session switched off; the intake
#   model's one-word reading of a go is scripted.
from __future__ import annotations

import copy

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from fastapi import HTTPException  # noqa: E402

from meshpipeline.agents.intake import approval as ap  # noqa: E402
from meshpipeline.agents.intake import message as msg  # noqa: E402
from meshpipeline.agents.intake import plan_go as PG  # noqa: E402
from meshpipeline.application import card_press as CP  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402

from .test_live_card_rule import GO  # noqa: E402
from .test_study_lead_proceed_route import JOB, SID, route  # noqa: E402,F401

START_GATE = True


@pytest.fixture
def older(route, monkeypatch):  # noqa: F811
    async def says_go(messages, *, job_id, user_id):
        return "go"
    monkeypatch.setattr(EC, "applies", lambda s: False)
    monkeypatch.setattr(PG, "_ask", says_go)
    monkeypatch.setattr(msg.uc, "needs_confirmation", lambda locked: False)
    monkeypatch.setattr(ap, "approved_card", lambda s: {
        "mesh_as": "fluid volume", "engine": "snappyHexMesh",
        "mesh_fidelity": (s.intake_gate.get("approval") or {}).get("payload", {}).get("mesh_fidelity", "standard")})
    return route


async def test_the_intakes_plan_is_the_card(older):
    card = await older.card()
    assert card["kind"] == "plan" and card["title"] == "Single mesh" and card["can_approve"] is True
    assert ["Mesh", "fluid volume"] in card["rows"] and older.jobs == []
    assert "snappy" not in str(card["rows"]).lower()                       # (no tool names)


@pytest.mark.parametrize("words", GO)
async def test_no_wording_of_go_starts_the_run(older, words):
    before = await older.card()
    got = await older.send(words)
    assert older.jobs == [] and got.job_id is None and not got.done
    assert got.reply.endswith(msg.PRESS_PROCEED), got.reply
    assert got.awaiting_confirmation is True and await older.card() == before
    # and the press still does
    pressed = await older.press(before["id"], before["revision"])
    assert older.jobs == [SID] and pressed.job_id == JOB


async def test_a_new_submission_is_the_next_revision_and_the_old_one_is_refused(older):
    old = await older.card()
    gate = copy.deepcopy(older.repo.row.intake_gate)
    gate["approval"]["payload"]["mesh_fidelity"] = "fine"
    older.repo.row.intake_gate = gate
    new = await older.card()
    assert new["id"] == old["id"] and new["revision"] == old["revision"] + 1 and new["rows"] != old["rows"]
    with pytest.raises(HTTPException) as no:
        await older.press(old["id"], old["revision"])
    assert no.value.detail["message"] == CP.OLD_CARD and older.jobs == []
    await older.press()
    assert older.jobs == [SID]


async def test_a_plan_taken_back_takes_its_card_back(older):
    card = await older.card()
    older.repo.row.intake_gate = {"approval": {**older.repo.row.intake_gate["approval"], "status": ap.INVALIDATED}}
    assert await older.card() is None
    with pytest.raises(HTTPException) as no:
        await older.press(card["id"], card["revision"])
    assert older.jobs == [] and no.value.status_code == 409


async def test_the_unit_is_the_one_thing_missing(older, monkeypatch):
    monkeypatch.setattr(msg.uc, "needs_confirmation", lambda locked: True)
    card = await older.card()
    assert card["can_approve"] is False and card["missing"] == CP.UNIT_FIRST
    with pytest.raises(HTTPException):
        await older.press(card["id"], card["revision"])
    assert older.jobs == []
