# Responsibility: Verify one live card waits across kinds (18 Dec), through the real chat route and card record: each
#   kind's title; a card put up in another's place marks the older one Replaced for good, stops its study without a wake
#   or a notice, and only the card in front can be pressed; the plan step's old card draws as Replaced while another kind
#   waits; and the lead's real prompt text says the rule.
# Boundaries: what starts and what does not is test_live_card_rule's. The harness is test_study_lead_proceed_route's.
from __future__ import annotations

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from fastapi import HTTPException  # noqa: E402

from meshpipeline.application import card_rule as CR  # noqa: E402
from meshpipeline.application import study_service as SS  # noqa: E402
from meshpipeline.application import version_service as VS  # noqa: E402
from meshpipeline.engineer import ws_registry as WR  # noqa: E402

from .test_study_lead_proceed_route import SID, _study, plan_up, route  # noqa: E402,F401

START_GATE = True        # (the real gate: tests/unit/conftest)


def _replaced(route) -> list[tuple]:  # noqa: F811
    return [(c["kind"], c["ref"], c["buttons"]) for c in route.lead.cards if c.get("state") == "replaced"]


async def test_each_kinds_card_title_starts_with_its_kind(route):  # noqa: F811
    _study(route)
    assert (await route.card())["title"] == "Study · Bracket base size vs worst shape"
    v = VS.version_card("vp_1", {"name": "Wing", "major": 1, "minor": 2, "build": 14, "labels": []}, None)
    assert v["title"] == "Version · Wing v1.2"
    assert CR.title("family", "Wing") == "Mesh family · Wing" and CR.title("plan") == "Single mesh"
    assert CR.title("change", "the delivered mesh") == "Change · the delivered mesh"
    # the plan step's card is shown as replaced while a study waits, without a Proceed of its own
    got = await route.send("how long will it take?")
    assert got.brief["title"] == "Single mesh" and got.brief["mesh_plan"]["state"] == "replaced"
    assert "proceed_ask" not in got.brief and got.awaiting_confirmation is False


async def test_a_study_put_up_in_anothers_place_stops_the_old_one_quietly(route):  # noqa: F811
    a = _study(route)
    old = await route.card()
    b = _study(route, 4, name="Bracket, 4 builds")
    assert b != a and SS.get_study(a).status == "stopped" and _replaced(route) == [("study", a, [])]
    assert route.lead.woken == [] and route.lead.notices == []
    with pytest.raises(HTTPException):
        await route.press(old["id"], old["revision"])
    assert (await route.press()).study_id == b and SS.get_study(a).status == "stopped"


async def test_opus_s_new_plan_takes_a_waiting_studys_place_and_its_press_builds_the_plan(route):  # noqa: F811
    st = _study(route)
    plan_up()
    card = await route.card()
    assert card["kind"] == "plan" and card["revision"] == 2 and SS.get_study(st).status == "stopped"
    assert _replaced(route) == [("study", st, [])]
    await route.press()
    assert route.jobs == [SID]


async def test_a_version_card_takes_a_waiting_studys_place(route):  # noqa: F811
    st = _study(route)
    CR.put_up(str(SID), "version", "vp_9", CR.title("version", "Wing v1.2"))
    assert SS.get_study(st).status == "stopped" and _replaced(route) == [("study", st, [])]
    assert (await route.card())["kind"] == "version" and route.jobs == []


async def test_the_part_check_opened_again_takes_the_card_back(route):  # noqa: F811
    st = _study(route)
    old = await route.card()
    CR.withdraw(str(SID))
    assert await route.card() is None and SS.get_study(st).status == "stopped"
    with pytest.raises(HTTPException):
        await route.press(old["id"], old["revision"])
    assert route.jobs == []


def test_the_lead_prompt_says_the_rule():
    WR.load_all()
    text = " ".join(WR.prompt_text("lead").split())
    for line in ("ONE LIVE CARD, STARTED ONLY BY ITS PROCEED BUTTON", "FEA, shell, external and",
                 "No base mesh comes first, whatever the part", "ONE card for all of them",
                 "EVERY MESSAGE THAT CHANGES WHAT SHOULD BE BUILT CHANGES THE CARD", "For FEA stress, lead with (a)",
                 "Never say that something has started or is starting unless the card says it was approved",
                 "A bigger budget, another analysis or a new size needs the card changed"):
        assert line in text, line
    tools = {t["function"]["name"] for t in WR.tools("lead")}
    assert "start_plan" not in tools                        # (Opus has no tool that starts the plan)
    for gone in ("as `said`", "first the medium", "start_plan", "base build first"):
        assert gone not in text, gone
