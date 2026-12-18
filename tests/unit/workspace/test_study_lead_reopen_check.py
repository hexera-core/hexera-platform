# Responsibility: Verify that Opus can change what the mesh is for, and open the openings for marking again, once every
#   typed message is its to read (clean-out rule 3): its reopen_part_check, through the REAL chat route, message
#   authority, card record and history. Both directions (FEA to CFD, CFD to FEA), the openings again on the same route,
#   words no pattern reads, a question that only mentions CFD, words that are not the user's, a run going, a check that
#   cannot open again, the old plan and any card withdrawn, the poll answered twice, the reload, the new route's first
#   plan, and the record of the engineer's session on the new job. And the other words no rule reads any more: the tool
#   that carries each one out is there.
# Boundaries: Opus's turn is scripted (the tools it would call); the database, the naming worker and the model are stood
#   in for (tests/unit/agents/intake/test_standard_questionnaire). No network, no model.
from __future__ import annotations

from types import SimpleNamespace

import pytest
from tests.unit.agents.intake.test_standard_questionnaire import (
    EXTERNAL_DECL,
    FEA_DECL,
    INTERNAL_DECL,
    SID,
    OpusChat,
    _run,
)

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.agents.intake import approval as ap  # noqa: E402
from meshpipeline.agents.intake import flow  # noqa: E402
from meshpipeline.agents.intake import message as msg  # noqa: E402
from meshpipeline.api.v1 import chat  # noqa: E402
from meshpipeline.application import card_rule as CR  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402
from meshpipeline.application import fea_check  # noqa: E402
from meshpipeline.application import geometry_hold as gh  # noqa: E402
from meshpipeline.application import purpose_map as pm  # noqa: E402
from meshpipeline.application.geometry_check import is_fea_purpose  # noqa: E402
from meshpipeline.engineer import ws_registry as WR  # noqa: E402
from meshpipeline.engineer.ws_tools import study_lead as T  # noqa: E402


def _reopens(analysis="", said=None, why="what the mesh is for changes"):
    return lambda s, text: T.reopen_part_check(
        s, {"said": text if said is None else said, "why": why, **({"analysis": analysis} if analysis else {})})


@pytest.fixture
def named(monkeypatch):
    """What the naming was queued with, each time: the words it reads the route from."""
    words: list[str] = []

    def watch(world):
        real = gh.queue_naming

        def queue(sid, owner, purpose, interpretation):
            words.append(purpose)
            return real(sid, owner, purpose, interpretation)
        monkeypatch.setattr(gh, "queue_naming", queue)
        return words
    return watch


async def _fea(monkeypatch, turn=None, **kw):
    world = await _run(monkeypatch, [("say", "FEA"), ("stage", FEA_DECL)])
    assert EC.applies(world.session) and EC.purpose_of(world.session) == "fea"
    return world, OpusChat(world, monkeypatch, turn, **kw)


async def _cfd(monkeypatch, turn=None):
    from meshpipeline.contracts.geometry_source import GeometrySourceRef
    world = await _run(monkeypatch, [("say", "CFD, air flowing around this car")])
    world.session.geometry_source = SimpleNamespace(suffix_hint=".step", original_filename="car.step")
    part = GeometrySourceRef.from_payload({
        "source_id": "src-1", "owner_id": "alice", "object_key": "geometry/src-1/car.step", "sha256": "0" * 64,
        "size_bytes": 10, "original_filename": "car.step", "suffix_hint": ".step", "detected_format": "step"})
    monkeypatch.setattr(GeometrySourceRef, "from_row", classmethod(lambda cls, row: part))
    opus = OpusChat(world, monkeypatch, None, reply="Here is the plan.")
    await world.proceed_on_stage(EXTERNAL_DECL)
    assert EC.applies(world.session) and EC.purpose_of(world.session) == "cfd"
    opus.turn, opus.reply = turn, "Opening the part check again."
    return world, opus


async def _history():
    return await chat.get_chat_history(SID, owner_id="alice", organization_id="")


# ------------------------------------------------------------------------------------------- both directions
@pytest.mark.parametrize("words,analysis,topology", [
    ("actually it is CFD, air flowing through it", "internal_cfd", "internal"),
    ("no no, I want to know how the wind goes past it", "external_cfd", "external"),      # no pattern reads these
    ("sorry, wrong one: I care about how smoke moves in there", "cfd", ""),
])
async def test_fea_to_cfd_lands_on_cfd_whatever_the_words(monkeypatch, named, words, analysis, topology):
    world, opus = await _fea(monkeypatch, _reopens(analysis))
    queued = named(world)
    await world.say(words)
    got = await opus.poll()
    assert got["restage"] is True and world.restaged == 1
    assert got["reply"] == "Opening the part check again." and got["then"]["reply"] == gh.HOLD_REPLY
    msgs = world.session.messages
    assert not flow.latest_declaration(msgs) and world.session.intake_patches == []
    reading = pm.reading_for(msgs)
    assert (reading.route, reading.topology) == (pm.ROUTE_FLOW, topology)
    assert flow.route_of(msgs) == flow.ROUTE_CFD and fea_check.stage_route({}, msgs) == fea_check.STAGE_FLOW
    # the naming reads the route from the words it is queued with, its last line first
    assert len(queued) == 1 and not is_fea_purpose(queued[0])
    # the chat keeps both lines, in the order they were said
    assert [m["content"] for m in msgs[-2:]] == [got["reply"], got["then"]["reply"]]


async def test_cfd_to_fea_lands_on_fea_whatever_the_words(monkeypatch, named):
    world, opus = await _cfd(monkeypatch, _reopens("fea"))
    queued = named(world)
    await world.say("hang on, I need to know if it cracks when I sit on it")
    got = await opus.poll()
    assert got["restage"] is True and world.restaged == 1
    msgs = world.session.messages
    assert pm.reading_for(msgs).route == pm.ROUTE_FEA and flow.route_of(msgs) == flow.ROUTE_FEA
    assert fea_check.stage_route({}, msgs) == fea_check.STAGE_FEA
    assert is_fea_purpose(queued[0]) and got["then"]["reply"].startswith(gh.DRAWING_MARK)


async def test_the_new_analysis_reaches_the_naming_after_a_long_chat(monkeypatch, named):
    world, opus = await _fea(monkeypatch, _reopens("external_cfd"))
    queued = named(world)
    world.session.messages = [{"role": "user", "content": "stress in the bracket, please. " * 100},
                              *world.session.messages]
    await world.say("how does the wind go past it")
    await opus.poll()
    assert len(queued[0]) <= 2000 and not is_fea_purpose(queued[0])


# ------------------------------------------------------------------------------------- the openings, same route
async def test_the_openings_are_marked_again_on_the_same_route(monkeypatch):
    world, opus = await _cfd(monkeypatch, _reopens())
    world.session.intake_patches = [{"name": "inlet", "type": "inlet"}]
    await world.say("I marked the wrong face as the inlet")
    got = await opus.poll()
    assert got["restage"] is True and world.restaged == 1 and world.session.intake_patches == []
    reading = pm.reading_for(world.session.messages)
    assert (reading.route, reading.topology) == (pm.ROUTE_FLOW, "external")


async def test_the_same_route_stands_though_an_earlier_question_named_the_other(monkeypatch):
    world, opus = await _fea(monkeypatch)
    await world.say("could we run CFD on it later?")
    await opus.poll()
    opus.turn = _reopens()
    await world.say("show me the part check again, I got something wrong there")
    got = await opus.poll()
    assert got["restage"] is True and pm.reading_for(world.session.messages).route == pm.ROUTE_FEA


# ------------------------------------------------------------------------------------------- nothing reopens
async def test_a_question_that_mentions_cfd_opens_nothing_and_the_stage_stays_fea(monkeypatch):
    world, opus = await _fea(monkeypatch, reply="CFD meshes the air round it; FEA meshes the part.")
    await world.say("what would a CFD run of this need?")
    got = await opus.poll()
    assert "restage" not in got and "then" not in got and world.restaged == 0
    assert flow.latest_declaration(world.session.messages) and EC.applies(world.session)
    assert fea_check.stage_route({}, world.session.messages) == fea_check.STAGE_FEA
    assert (await _history())["restage"] is False


@pytest.mark.parametrize("args,refusal", [
    ({"said": "make it CFD", "analysis": "cfd"}, "own words"),
    ({"said": "", "analysis": "cfd"}, "own words"),
    ({"said": "is this right", "analysis": "thermal"}, "not an analysis"),
])
async def test_words_that_are_not_the_users_are_refused(monkeypatch, args, refusal):
    world, opus = await _fea(monkeypatch, lambda s, text: T.reopen_part_check(s, {"why": "x", **args}))
    await world.say("is this right?")
    got = await opus.poll()
    assert refusal in opus.said["refused"] and "restage" not in got and world.restaged == 0
    assert flow.latest_declaration(world.session.messages)


async def test_a_turn_nobody_typed_and_a_run_going_are_refused(monkeypatch):
    world, opus = await _fea(monkeypatch)
    s = SimpleNamespace(session_id=str(SID), role="lead", s={}, brief=None, t={
        "words": "Study round 1 has finished. (Started by Hexera, not typed by the user.)", "context": {}})
    assert "not typed by the user" in T.reopen_part_check(s, {"said": "has finished", "why": "x"})["refused"]
    s.t = {"words": "actually CFD", "running": True, "context": {}}
    assert "press Stop" in T.reopen_part_check(s, {"said": "actually CFD", "why": "x"})["refused"]


async def test_a_study_that_is_building_is_ended_first(monkeypatch):
    world, opus = await _fea(monkeypatch, _reopens("cfd"))
    monkeypatch.setattr(T.LEAD, "running_study", lambda sid: "Bracket sizes")
    await world.say("actually CFD")
    assert "'Bracket sizes' is still building" in opus.said["refused"] and "restage" not in await opus.poll()


@pytest.mark.parametrize("analysis,way", [("cfd", "say what the mesh is for"), ("", "mark its openings")])
async def test_a_check_that_cannot_open_again_gives_opus_the_reason_and_the_way_on(monkeypatch, analysis, way):
    world, opus = await _fea(monkeypatch, _reopens(analysis), reply="I can't open it again here.")
    monkeypatch.setattr(gh, "stage_can_reopen", lambda sid: False)
    await world.say("actually it is CFD")
    got = await opus.poll()
    assert "can't be shown again" in opus.said["refused"] and f"upload the part again and {way}" in opus.said["refused"]
    assert "restage" not in got and EC.applies(world.session)            # the plan stands


async def test_a_check_that_closes_meanwhile_is_said_once_with_the_way_on_and_the_plan_stands(monkeypatch):
    world, opus = await _fea(monkeypatch, _reopens("cfd"))
    await world.say("actually it is CFD")
    monkeypatch.setattr(gh, "stage_can_reopen", lambda sid: False)
    got = await opus.poll()
    assert got["then"]["reply"] == msg.REOPEN_FAILED and not got.get("restage") and world.restaged == 0
    await opus.poll()
    said = [m["content"] for m in world.session.messages]
    assert said.count(msg.REOPEN_FAILED) == 1
    assert flow.latest_declaration(world.session.messages) and EC.applies(world.session)


async def test_it_is_dropped_once_the_user_has_sent_another_message(monkeypatch):
    world, opus = await _fea(monkeypatch, _reopens("cfd"))
    await world.say("actually it is CFD")
    first = opus.key
    opus.turn = None
    await world.say("no wait, leave it")
    await opus.poll(first)
    await opus.poll()
    assert world.restaged == 0 and flow.latest_declaration(world.session.messages)


# ------------------------------------------------------------------------------------ the old plan and the cards
async def test_the_old_plan_and_a_waiting_card_are_withdrawn(monkeypatch):
    world, opus = await _fea(monkeypatch, _reopens("cfd"))
    CR._write(str(SID), {"kind": "version", "ref": "vp_1", "title": "Version \u00b7 Bracket v1.2", "at": 1.0,
                         "state": CR.WAITING})
    cards: list[dict] = []
    monkeypatch.setattr(WR, "emit_card", lambda sid, card: cards.append(card))
    assert world.session.request_txt
    await world.say("actually it is CFD")
    got = await opus.poll()
    assert [(c["kind"], c["state"]) for c in cards] == [("version", "replaced")]
    assert CR.front(str(SID))["kind"] == "plan" and not CR.holds_plan(str(SID))
    approval = world.session.intake_gate["approval"]
    assert approval["status"] == ap.INVALIDATED and approval[ap.PART_REOPENED] is True
    assert got["awaiting_confirmation"] is False and not got["brief"] and not world.session.request_txt
    # nothing offers the old plan again, whatever the record's flag says: not a second read, not a bare yes
    assert not await msg.offer_plan_again(SID, session_repo=world.repo, db_factory=world.db)
    assert not EC.applies(world.session)
    await world.say("Proceed")
    assert world.dispatched is False


async def test_no_start_and_reopening_in_one_turn(monkeypatch):
    def both(s, text):
        started = T.start_plan(s, {"said": text})
        opened = T.reopen_part_check(s, {"said": text, "why": "x", "analysis": "cfd"})
        return started, opened, T.start_plan(s, {"said": text})
    world, opus = await _fea(monkeypatch, both)
    await world.say("go, but as CFD")
    started, opened, again = opus.said
    assert started.get("starting") and opened.get("opens") and "withdrawn" in again["refused"]
    got = await opus.poll()
    assert got["restage"] is True and world.dispatched is False


async def test_a_reload_while_a_run_goes_never_offers_its_plan_again(monkeypatch):
    world, opus = await _fea(monkeypatch, reply="The plan stands.")
    await world.say("why that size?")
    await opus.poll()
    gate = {**world.session.intake_gate, "approval": {**world.session.intake_gate["approval"],
                                                      "status": ap.DISPATCHED, "job_id": "11"}}
    world.session.intake_gate, world.session.job_id = gate, "11"
    assert not await msg.offer_plan_again(SID, session_repo=world.repo, db_factory=world.db, again=False)
    assert world.session.intake_gate["approval"]["status"] == ap.DISPATCHED


# ------------------------------------------------------------------------------------------------ the reload
async def test_a_reload_opens_the_part_check_again_whoever_collected_the_reply(monkeypatch):
    world, opus = await _fea(monkeypatch, _reopens("internal_cfd"))
    await world.say("actually it is CFD, air flowing through it")
    # the page was reloaded before it polled: the history does it, once
    h = await _history()
    assert h["restage"] is True and h["engineer_reply"] is None and world.restaged == 1
    assert h["brief"] is None and h["awaiting_confirmation"] is False
    assert [m["content"] for m in h["messages"][-2:]] == ["Opening the part check again.", gh.HOLD_REPLY]
    # read again, and a late poll of the same reply: the stage is open, nothing is done twice
    assert (await _history())["restage"] is True
    assert (await opus.poll())["restage"] is True
    assert world.restaged == 1
    # confirmed on its new stage: no reload opens it again
    await world.proceed_on_stage(INTERNAL_DECL)
    assert (await _history())["restage"] is False
    assert flow.route_of(world.session.messages) == flow.ROUTE_CFD and world.session.purpose == "internal_cfd"


async def test_the_plan_after_the_new_check_is_opus_s_on_the_new_route(monkeypatch):
    world, opus = await _cfd(monkeypatch, _reopens("fea"))
    await world.say("no, I need its strength")
    await opus.poll()
    opus.turn, n = None, len(opus.asked)
    out = await world.proceed_on_stage(FEA_DECL)
    assert EC.applies(world.session) and EC.purpose_of(world.session) == "fea"
    assert out.reply_later and out.engineer_reply == opus.key and len(opus.asked) == n + 1
    assert opus.asked[-1].get("purpose", "fea") == "fea"                # the turn runs on the new job
    assert not (await _history())["restage"]


def test_the_engineers_record_goes_on_as_the_new_job(tmp_path):
    from meshpipeline.engineer.session import EngineerSession
    s = EngineerSession(tmp_path, purpose="fea", routes={}, engineer=None, checker=None)
    s.s.update(controls=[{"id": "c1", "op": "size"}], messages=[{"role": "system", "content": "FEA"}],
               plan_to_build=True, card_plan="2 mm tets", delivered="b1", builds={"b1": {"ok": True}},
               chat=[{"role": "user", "text": "hello"}])
    s.save()
    same = EngineerSession(tmp_path, purpose="fea", routes={}, engineer=None, checker=None)
    assert same.s["controls"] and same.s["engine"] == "gmsh" and "changed_from" not in same.s
    new = EngineerSession(tmp_path, purpose="cfd", routes={}, engineer=None, checker=None)
    assert new.s["purpose"] == "cfd" and new.s["engine"] == "bodyfit" and new.s["changed_from"] == "fea"
    assert new.s["controls"] == [] and new.s["messages"] == [] and not new.s["plan_to_build"]
    assert new.s["delivered"] is None and new.s["builds"] and new.s["chat"]          # kept to be read


# ---------------------------------------------------------------------- the other words no rule reads any more
def test_each_of_the_other_words_has_a_tool_that_carries_it_out(tmp_path):
    from meshpipeline.engineer import tools as TOOLS
    from meshpipeline.engineer.session import EngineerSession
    WR.load_all()
    lead = {t["function"]["name"] for t in WR.tools("lead")}
    engine = {t["function"]["name"] for t in TOOLS.TOOLS} if hasattr(TOOLS, "TOOLS") else set()
    assert {"reopen_part_check", "start_plan"} <= lead
    if engine:
        assert {"set_unit", "look_y_plus", "set_layers", "set_flow"} <= engine
    prompt = WR.prompt_text("lead")
    for name in ("set_unit", "reopen_part_check", "look_y_plus", "set_layers", "set_flow", "start_plan"):
        assert name in prompt, name
    # y+ with a named fluid and speed: the height set_layers takes; a fluid that is not air or water by its viscosity
    s = EngineerSession(tmp_path, purpose="cfd", routes={}, engineer=None, checker=None)
    s.t = {"looks": []}
    s._look_id = lambda *a, **k: "L1"
    ask = {"y_plus": 1, "speed_m_s": 3, "length_mm": 500}
    air, water = (s._t_look_y_plus({**ask, "fluid": f}, None)["first_layer_mm"] for f in ("air", "water"))
    oil = s._t_look_y_plus({**ask, "nu_m2_s": 1e-4}, None)["first_layer_mm"]
    assert 0 < water < air < oil
