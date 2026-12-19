# Responsibility: Verify the card's repair choice (18 Dec): direct by default on every card; suggested, with why, when the
#   part check found open edges, gaps or overlapping bodies; changed at once on the card (POST /chat/card/{sid}/repair)
#   or by the user's words through Opus, never by an older revision; shown as text only on a version, a change, a study
#   and a family; Proceed sends what the card shows, whatever the form chose before; and a direct run whose CAD could not
#   be meshed brings its card back with "repair" chosen and why, starting nothing.
# Boundaries: the harness is test_study_lead_proceed_route's (the real route, authority, card, press and gate).
# ruff: noqa: F811 - the fixtures `live` and `route` are imported from the harness
from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from fastapi import HTTPException  # noqa: E402

from meshpipeline.agents.intake import approval as ap  # noqa: E402
from meshpipeline.api.v1 import chat_card  # noqa: E402
from meshpipeline.application import card_rule as CR  # noqa: E402
from meshpipeline.engineer.ws_tools import card_repair as TOOL  # noqa: E402

from .test_live_card_rule import KINDS, _up, live  # noqa: E402,F401
from .test_study_lead_proceed_route import JOB, SID, route  # noqa: E402,F401

START_GATE = True


async def _choose(live, choice: str, card_id: str | None = None, revision: int | None = None):
    now = await live.card() or {}
    return await chat_card.choose_repair(
        SID, chat_card.RepairIn(id=card_id or now["id"], revision=revision or now["revision"], choice=choice),
        owner_id="alice", organization_id="")


def _check_found(monkeypatch, *codes: str) -> None:
    from meshpipeline.application import geometry_check
    monkeypatch.setattr(geometry_check, "read_check", lambda sid: {"facts": {"validity": {"reasons": [
        {"code": c, "severity": "error"} for c in codes]}}})


@pytest.fixture
def sent(live, monkeypatch):  # noqa: F811
    """What each press handed the approval authority as the card's repair choice."""
    real = ap.confirm_pending_approval
    said: list = []

    async def confirm(*a, **kw):
        said.append(kw.get("card_repair"))
        return await real(*a, **kw)
    monkeypatch.setattr(ap, "confirm_pending_approval", confirm)
    live.repair_sent = said
    return live


# ------------------------------------------------------------------------------------------------- what the card shows
@pytest.mark.parametrize("kind", KINDS)
async def test_every_card_is_direct_by_default(live, kind, monkeypatch):
    _check_found(monkeypatch)
    await _up(live, kind)
    rep = (await live.card())["repair"]
    assert rep["choice"] == "direct" and rep["suggested"] is False
    assert rep["locked"] is (kind in CR.REPAIR_LOCKED)


@pytest.mark.parametrize(("codes", "words"), [(("open_shell",), "open edges"), (("loose_tolerance",), "gaps"),
                                              (("bodies_overlap", "open_boundary"), "open edges and overlapping bodies")])
async def test_repair_is_suggested_with_why_when_the_check_found_defects(live, monkeypatch, codes, words):
    _check_found(monkeypatch, *codes)
    await _up(live, "plan")
    rep = (await live.card())["repair"]
    assert rep == {"choice": "direct", "suggested": True, "why": f"The part check found {words}.", "locked": False}


async def test_a_clean_part_suggests_nothing(live, monkeypatch):
    _check_found(monkeypatch, "tiny_feature")
    await _up(live, "plan")
    assert (await live.card())["repair"]["suggested"] is False


# ----------------------------------------------------------------------------------------------------- the choice route
async def test_choosing_repair_is_the_cards_next_revision_at_once(live, monkeypatch):
    _check_found(monkeypatch)
    await _up(live, "plan")
    before = await live.card()
    got = (await _choose(live, "repair")).card.model_dump(mode="json")
    assert got["id"] == before["id"] and got["revision"] == before["revision"] + 1
    assert got["repair"]["choice"] == "repair" and got["can_approve"] is True
    assert await live.card() == got and live.asked == []          # (no Opus turn)


async def test_an_older_revision_is_refused_with_the_card_as_it_is(live, monkeypatch):
    _check_found(monkeypatch)
    await _up(live, "plan")
    old = await live.card()
    await _choose(live, "repair")
    with pytest.raises(HTTPException) as ei:
        await _choose(live, "direct", old["id"], old["revision"])
    assert ei.value.status_code == 409 and ei.value.detail["card"]["repair"]["choice"] == "repair"


async def test_the_same_choice_again_changes_nothing(live, monkeypatch):
    _check_found(monkeypatch)
    await _up(live, "plan")
    before = await live.card()
    assert (await _choose(live, "direct")).card.model_dump(mode="json") == before


@pytest.mark.parametrize("kind", sorted(CR.REPAIR_LOCKED))
async def test_a_text_only_repair_cannot_be_chosen(live, kind, monkeypatch):
    _check_found(monkeypatch)
    await _up(live, kind)
    with pytest.raises(HTTPException) as ei:
        await _choose(live, "repair")
    assert ei.value.status_code == 409 and "can't be changed" in ei.value.detail["message"]
    assert ei.value.detail["card"]["repair"]["choice"] == "direct"


async def test_a_plan_said_again_keeps_the_choice(live, monkeypatch):
    from .test_study_lead_proceed_route import plan_up
    _check_found(monkeypatch)
    await _up(live, "plan")
    await _choose(live, "repair")
    plan_up("2 mm hexahedra", size=2.0)
    assert (await live.card())["repair"]["choice"] == "repair"


# ---------------------------------------------------------------------------------------------- Proceed sends the card
@pytest.mark.parametrize(("choice", "goal"), [("direct", "off"), ("repair", "meshing")])
async def test_proceed_sends_what_the_card_shows(sent, monkeypatch, choice, goal):
    _check_found(monkeypatch)
    await _up(sent, "plan")
    await _choose(sent, choice)
    got = await sent.press()
    assert got.job_id == JOB and sent.repair_sent == [goal]


def test_the_cards_choice_wins_over_the_forms():
    def goal(approved: dict, confirmed: dict, chosen: str) -> str:
        return ap.repair_goal_for(approved, confirmed, bypass_allowed=True, chosen=chosen).get("goal", "meshing")
    assert goal({}, {"goal": "meshing"}, "off") == "off"
    assert goal({}, {"goal": "off"}, "meshing") == "meshing"
    assert goal({"repair_goal": "standalone"}, {}, "meshing") == "standalone"
    assert goal({"repair_goal": "meshing"}, {}, "off") == "off"


# ------------------------------------------------------------------------------------------------------- Opus, by words
async def test_opus_sets_it_from_the_users_words(live, monkeypatch):
    _check_found(monkeypatch)
    await _up(live, "plan")
    monkeypatch.setattr(CR, "quoted", lambda session, said: "")
    got = TOOL.set_repair(live.s, {"choice": "repair", "said": "repair it first", "why": "Asked in the chat."})
    assert got["set"] == "repair"
    rep = (await live.card())["repair"]
    assert rep["choice"] == "repair" and rep["why"] == "Asked in the chat."


async def test_opus_cannot_set_it_without_the_users_words(live, monkeypatch):
    _check_found(monkeypatch)
    await _up(live, "plan")
    monkeypatch.setattr(CR, "quoted", lambda session, said: "`said` must be the user's own words from this message")
    assert "refused" in TOOL.set_repair(live.s, {"choice": "repair", "said": "repair it"})
    assert (await live.card())["repair"]["choice"] == "direct"


# ---------------------------------------------------------------------------- a direct run whose CAD could not be meshed
def _job(repair_goal: str, category: str, detail: str = "The surface intersects itself near the flange.") -> object:
    return SimpleNamespace(id=JOB, status="failed", dispatch_payload={"session_id": str(SID), "repair_goal": repair_goal},
                           final_result={"failure_category": category, "failure_detail": detail})


def _jobs(monkeypatch, job) -> None:
    from meshpipeline.persistence import session as dbs
    from meshpipeline.persistence.repositories import job_repository

    @asynccontextmanager
    async def db():
        yield None

    class Repo:
        async def get_internal(self, _db, _id):
            return job
    monkeypatch.setattr(dbs, "get_db", db)
    monkeypatch.setattr(job_repository, "JobRepository", Repo)


async def test_a_direct_run_whose_cad_was_refused_brings_the_card_back_with_repair(live, monkeypatch):
    _check_found(monkeypatch)
    await _up(live, "plan")
    pressed = await live.press()
    _jobs(monkeypatch, _job("off", TOOL.CAD_REFUSED))
    await TOOL.repair_card_after_refused_cad(str(JOB), str(SID))
    now = await live.card()
    assert now["id"] == pressed.card.id and now["revision"] == pressed.card.revision + 1
    assert now["state"] == "waiting" and now["can_approve"] is True
    assert now["repair"]["choice"] == "repair" and "intersects itself" in now["repair"]["why"]
    assert live.jobs == [SID]                                       # (nothing started by itself)


@pytest.mark.parametrize(("goal", "category"), [("meshing", "input_rejected"), ("off", "gate_failed")])
async def test_other_failures_leave_the_card_as_it_is(live, monkeypatch, goal, category):
    _check_found(monkeypatch)
    await _up(live, "plan")
    await live.press()
    before = await live.card()
    _jobs(monkeypatch, _job(goal, category))
    await TOOL.repair_card_after_refused_cad(str(JOB), str(SID))
    assert await live.card() == before
