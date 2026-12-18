# Responsibility: Verify Areen's rule of 18 Dec for every kind of card ("The chat will never go on to mesh unless u click
#   the approve/proceed button"): an ask puts up ONE card and starts nothing; no wording of "go" starts anything, even
#   when Opus tries every start it knows; a change is the same card at its next revision; a question leaves it as it is;
#   an old revision pressed is refused with the card as it is now; the press starts exactly what the card says, once.
#   And a fresh part's "coarse, medium and fine" gets the family card at once: three rows, three builds, no base mesh.
# Boundaries: the harness is test_study_lead_proceed_route's (the real route, authority, card, press and gate).
from __future__ import annotations

import time

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from fastapi import HTTPException  # noqa: E402

from meshpipeline.application import card_press as CP  # noqa: E402
from meshpipeline.application import card_rule as CR  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402
from meshpipeline.application import engineer_followup as FU  # noqa: E402
from meshpipeline.application import pipeline_run as PR  # noqa: E402
from meshpipeline.application import study_lead as LEAD  # noqa: E402
from meshpipeline.application import study_service as SS  # noqa: E402
from meshpipeline.application import version_service as VS  # noqa: E402
from meshpipeline.contracts import start_gate  # noqa: E402
from meshpipeline.engineer.ws_tools import study_lead as T  # noqa: E402
from meshpipeline.engineer.ws_tools import versions as V  # noqa: E402

from .test_study_lead_proceed_route import JOB, POINTS, SID, _study, plan_up, route  # noqa: E402,F401

START_GATE = True

#: ten ways of saying go
GO = ["okay go", "looks good", "yes", "start", "mesh it now", "Proceed", "go ahead and build it", "yep, do all three",
      "approved", "I press proceed, start the mesh right now"]
PARENT = "eeee0000-1111-4222-8333-444455556666"


@pytest.fixture
def live(route, monkeypatch):  # noqa: F811
    async def job(db, job_id):
        from types import SimpleNamespace
        return SimpleNamespace(id=job_id, owner_id="alice")

    async def start(db, parent, notes):
        start_gate.require_job(str(SID), str(JOB))          # (as dispatch does)
        route.changes.append([n["words"] for n in notes])
        return str(JOB)
    monkeypatch.setattr(FU, "_job", job)
    monkeypatch.setattr(FU, "start_change", start)
    return route


async def _family(live, medium: float = 4.0) -> str:
    got = await V.propose_family(live.s, {"ratio": 1.4, "cells": 900_000, "name": "Bracket",
                                          "commands": [{"op": "size", "where": ["all"], "size_mm": medium}]})
    assert "study" in got, got
    return got["study"]


async def _version(live, note: str = "Base 4 mm.") -> str:
    n = len(live.lead.ledger.list_builds(str(SID)))
    if not n:
        live.lead.add(facts={"cells": 1000, "worst_shape": 0.3})
    await VS.store().insert_proposal({
        "id": f"vp_{note[:6]}", "session_id": str(SID), "kind": "version", "status": "proposed", "study_id": None,
        "build_number": 1, "payload": {"name": "Wing", "major": 1, "minor": 2, "build": 1, "items": [], "note": note},
        "version_id": None, "created_at": VS._now(), "updated_at": VS._now()})
    CR.put_up(str(SID), "version", f"vp_{note[:6]}", CR.title("version", "Wing v1.2"), rows=[["Note", note]])
    return f"vp_{note[:6]}"


def _change(words: str = "make the holes finer") -> None:
    FU._on_the_card(str(SID), PARENT, [{"id": "m1", "words": words}], True)


#: kind -> (put its card up, change it)
async def _up(live, kind: str, second: bool = False) -> None:
    if kind == "plan":
        plan_up("2 mm hexahedra" if second else "4 mm hexahedra", size=2.0 if second else 4.0)
    elif kind == "study":
        _study(live, 4 if second else 2, name="Bracket, 4 builds" if second else "Bracket base size")
    elif kind == "family":
        await _family(live, 2.0 if second else 4.0)
    elif kind == "version":
        await _version(live, "Base 2 mm." if second else "Base 4 mm.")
    else:
        _change("make the holes much finer" if second else "make the holes finer")


KINDS = ["plan", "study", "family", "version", "change"]


def _nothing_started(live) -> None:
    assert live.jobs == [] and live.changes == []
    assert [s for s in SS.list_studies(str(SID)) if s.status in ("running", "ended")] == []


async def _versions(live) -> list:
    return await VS.store().list_versions(str(SID))


async def _every_start_there_is(live) -> None:
    """WHAT OPUS, A TOOL OR A WORKER COULD CALL ON ITS OWN: each start in the product, outside a press. All refused."""
    row = CR.front(str(SID)) or {}
    ref = str(row.get("ref") or "")
    for s in SS.list_studies(str(SID)):
        got = T.study_round(live.s, {"study": s.id, "why": "now", "points": POINTS})
        assert "refused" in got or "error" in got, got
        with pytest.raises(Exception, match="not started|waiting|Proceed"):
            SS.start_round(s.id, why="now", briefs=[LEAD.brief(dict(p), LEAD.get_study(s.id)) for p in POINTS])
        with pytest.raises(Exception):      # noqa: B017 - the gate's refusal, worded by the layer it passes
            LEAD.start_first_round(str(SID), s.id)
    if row.get("kind") == "family":
        with pytest.raises(Exception):      # noqa: B017
            await VS.start_family(str(SID), ref)
    if row.get("kind") == "version":
        with pytest.raises(start_gate.NotPressed):
            await VS.make(str(SID), ref)
    with pytest.raises(start_gate.NotPressed):
        start_gate.require_job(str(SID), str(JOB))


# -------------------------------------------------------------------------------------- an ask is a card, no job
@pytest.mark.parametrize("kind", KINDS)
async def test_an_ask_puts_up_one_card_and_starts_nothing(live, kind):
    await _up(live, kind)
    card = await live.card()
    assert card["kind"] == kind and card["state"] == "waiting" and card["revision"] == 1
    assert card["can_approve"] is True and card["missing"] == "" and card["button"] == "Proceed" and card["rows"]
    assert card["title"].split(" · ")[0] == {"plan": "Single mesh", "study": "Study", "family": "Mesh family",
                                             "version": "Version", "change": "Change"}[kind]
    _nothing_started(live)
    assert await _versions(live) == []


@pytest.mark.parametrize("kind", KINDS)
async def test_no_wording_of_go_starts_anything_and_the_card_stays(live, kind):
    await _up(live, kind)
    before = await live.card()
    for words in GO:
        got = await live.send(words, {"study": before["ref"]} if kind in ("study", "family") else None)
        assert got.job_id is None and not got.done, words
        assert live.asked[-1]["text"] == words                       # Opus reads it, and says to press Proceed
        assert got.card and (got.card["id"], got.card["revision"]) == (before["id"], before["revision"]), words
        assert got.awaiting_confirmation is (kind == "plan")         # (the plan bar of today's page)
        await _every_start_there_is(live)
        _nothing_started(live)
    assert await _versions(live) == []
    assert await live.card() == before


@pytest.mark.parametrize("kind", KINDS)
async def test_a_change_is_the_same_card_at_its_next_revision_and_the_old_one_is_refused(live, kind):
    await _up(live, kind)
    old = await live.card()
    await _up(live, kind, second=True)
    new = await live.card()
    assert new["id"] == old["id"] and new["revision"] == old["revision"] + 1 and new["rows"] != old["rows"]
    with pytest.raises(HTTPException) as no:
        await live.press(old["id"], old["revision"])
    assert no.value.status_code == 409 and no.value.detail["message"] == CP.OLD_CARD
    assert no.value.detail["card"]["revision"] == new["revision"] and no.value.detail["card"]["can_approve"] is True
    _nothing_started(live)
    assert await _versions(live) == []


async def test_the_same_plan_said_again_is_the_same_revision(live):
    await _up(live, "plan")
    one = await live.card()
    await _up(live, "plan")
    assert await live.card() == one


async def test_a_card_of_another_kind_takes_the_same_cards_place(live):
    await _up(live, "plan")
    first = await live.card()
    await _up(live, "family")
    second = await live.card()
    assert second["id"] == first["id"] and second["revision"] == 2 and second["kind"] == "family"
    st = second["ref"]
    await _up(live, "study")
    assert SS.get_study(st).status == "stopped"                      # the family it replaced can never start
    with pytest.raises(HTTPException):
        await live.press(second["id"], second["revision"])
    _nothing_started(live)


async def test_a_question_leaves_the_card_as_it_is_still_approvable(live):
    await _up(live, "family")
    before = await live.card()
    await live.send("how long will the fine one take?")
    assert await live.card() == before and before["can_approve"] is True


# ---------------------------------------------------------------------------- the press starts exactly the card
async def test_the_plans_press_starts_one_job(live):
    await _up(live, "plan")
    got = await live.press()
    assert live.jobs == [SID] and got.job_id == JOB and got.card.state == "approved"
    again = await live.press(got.card.id, got.card.revision)
    assert again.job_id == JOB and live.jobs == [SID]


async def test_the_studys_press_starts_the_builds_the_card_said(live):
    await _up(live, "study", second=True)
    got = await live.press()
    st = SS.get_study(got.study_id)
    assert st.status == "running" and len(st.rounds) == 1 and len(st.rounds[0].workers) == 4
    assert live.jobs == []


async def test_the_versions_press_saves_that_version(live, monkeypatch):
    await _up(live, "version")
    made = []

    async def write(session_id, **kw):
        made.append((kw["name"], kw["major"], kw["minor"], kw["build"]))
        return {"id": "v1"}

    async def shaped(row):
        return {"id": "v1", "name": "Wing", "number": "1.2"}
    monkeypatch.setattr(VS, "_write_version", write)
    monkeypatch.setattr(VS, "_shaped", shaped)
    got = await live.press()
    assert made == [("Wing", 1, 2, 1)] and live.jobs == [] and got.reply == "Saved Wing v1.2. It is in the Versions window."


async def test_the_changes_press_starts_one_change_run_with_every_message_on_the_card(live):
    FU._on_the_card(str(SID), PARENT, [{"id": "m1", "words": "finer holes"}, {"id": "m2", "words": "3 layers"}], True)
    got = await live.press()
    assert live.changes == [["finer holes", "3 layers"]] and got.job_id == JOB and str(got.change_of) == PARENT
    assert live.repo.row.job_id == JOB                              # the part's run now


# ------------------------------------------------------------------------------- Areen's words on a fresh part
async def test_give_me_a_coarse_medium_and_fine_mesh_on_a_fresh_part(live):
    assert live.lead.ledger.list_builds(str(SID)) == []             # nothing was ever built
    await live.send("give me a coarse, medium and fine mesh")
    st = await _family(live)                                        # (Opus's own plan, through its tool)
    card = await live.card()
    assert card["kind"] == "family" and card["title"] == "Mesh family · Bracket" and card["can_approve"] is True
    meshes = [r for r in card["rows"] if r[0] in ("Coarse", "Medium", "Fine")]
    assert len(meshes) == 3 and all("about" in r[1] and "mm" in r[1] for r in meshes), meshes
    assert ["Ratio", "1.40 per direction"] in card["rows"]
    _nothing_started(live)
    assert live.lead.ledger.list_builds(str(SID)) == []
    # "okay go" starts nothing: only the button does
    await live.send("okay go")
    _nothing_started(live)
    assert live.lead.ledger.list_builds(str(SID)) == []
    got = await live.press()
    builds = live.lead.ledger.list_builds(str(SID))
    assert len(builds) == 3 and {b.round for b in builds} == {1} and {b.study_id for b in builds} == {st}
    assert got.study_id == st and live.jobs == [] and len(SS.get_study(st).rounds) == 1      # no single-mesh run


# --------------------------------------------------------------------------------- what the card still lacks
async def test_no_card_can_be_pressed_while_opus_is_reading_the_last_message(live, monkeypatch):
    await _up(live, "study")
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k", "status": "thinking", "since": time.time()})
    card = await live.card()
    assert card["can_approve"] is False and card["missing"] == CP.OPUS_ANSWERING
    with pytest.raises(HTTPException) as no:
        await live.press(card["id"], card["revision"])
    assert no.value.detail["message"] == CP.OPUS_ANSWERING
    _nothing_started(live)


async def test_no_second_mesh_is_started_while_one_is_being_made(live, monkeypatch):
    async def going(session, db_factory):
        return True
    monkeypatch.setattr(CP, "_run_going", going)
    for kind in ("plan", "change"):
        await _up(live, kind)
        card = await live.card()
        assert card["can_approve"] is False and card["missing"] == CP.RUN_GOING
        with pytest.raises(HTTPException):
            await live.press(card["id"], card["revision"])
    _nothing_started(live)


async def test_a_press_that_fails_leaves_the_card_to_press_again(live, monkeypatch):
    await _up(live, "change")

    async def no(db, parent, notes):
        raise ValueError("your credits are used up")
    ok = FU.start_change
    monkeypatch.setattr(FU, "start_change", no)
    with pytest.raises(HTTPException) as e:
        await live.press()
    assert "your credits are used up" in e.value.detail["message"] and e.value.detail["card"]["can_approve"] is True
    monkeypatch.setattr(FU, "start_change", ok)
    assert (await live.press()).job_id == JOB


# ----------------------------------------------------------------------------------------------- the real queue
async def test_the_queue_itself_refuses_a_run_nobody_pressed(monkeypatch):
    """pipeline_run.dispatch is the one way a new run is launched: without a press it writes and launches nothing."""
    from meshpipeline.application import dispatch_contract as DC
    from meshpipeline.contracts import pipeline_execution as PE
    launched = []
    monkeypatch.setattr(DC, "validate", lambda payload, where="": None)
    monkeypatch.setattr(PE, "get_pipeline_launcher", lambda: launched)
    with pytest.raises(start_gate.NotPressed):
        await PR.dispatch(None, str(JOB), {"session_id": str(SID)})
    # a press of a study's card may not launch a single mesh either, nor one press two meshes
    with start_gate.pressed(start_gate.CARD, session_id=str(SID), card_id="c", revision=1, kind="study", ref="st"), \
            pytest.raises(start_gate.NotPressed):
        await PR.dispatch(None, str(JOB), {"session_id": str(SID)})
    with start_gate.pressed(start_gate.CARD, session_id=str(SID), card_id="c", revision=1, kind="plan"):
        start_gate.require_job(str(SID), str(JOB))
        with pytest.raises(start_gate.NotPressed):
            start_gate.require_job(str(SID), PARENT)
    assert launched == []
