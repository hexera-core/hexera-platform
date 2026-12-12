# Responsibility: Verify CHAT-llm12 with a stubbed model: a turn where the app did nothing with the message gives the
# writer their message and the context only (no did-list, next step or plain sentence to read back); words before any
# route are answered by the writer, not the intake's questionnaire; the reader's click question is never returned to
# be posted as a bubble; the thinnest wall is the part panel's (value and face) and a body's wall is labelled typical;
# the plan is said as the plan only when it is the cost of the notes as they stand; and the did-list agrees with it
# before the model speaks.
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import meshpipeline.agents.intake.message as msg
from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import geometry_hold as gh

PART = {"bodies": [{"name": "exercise jion", "size_mm": [76.0, 74.0, 42.0], "typical_wall_mm": 9.94}],
        "body_count": 1}


class Stub:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.sent: list = []

    async def __call__(self, messages, *, job_id="", user_id=""):
        self.sent.append(messages)
        got = self.answers.pop(0)
        if isinstance(got, BaseException):
            raise got
        return got


def _note(sent) -> dict:
    return json.loads(sent[-1]["content"].split("\n", 1)[1])


# 3. a turn where nothing was set

def test_a_nothing_turn_is_their_message_and_the_context_only():
    b = RW.brief(words="roughly how many elements will that be", stage="plan",
                 did=[RW.item("roughly how many elements", RW.NOTHING)], part=PART,
                 plan={"elements": 110890}, next_step=RW.PLAN_NEXT, plain="Nothing changed. Say go or press Proceed.")
    for gone in ("did_this_turn", "nothing_was_set", "next_step", "plain_truth"):
        assert gone not in b, gone
    assert b["their_message"]["words"].startswith("roughly") and b["part"] == PART and b["plan"]


def test_a_turn_that_did_something_keeps_its_did_list_and_next_step():
    did = [RW.item("2 mm on face 3", RW.SET, where="face 3")]
    b = RW.brief(words="2 mm here", stage="plan", did=did, next_step=RW.PLAN_NEXT, plain="I've set 2 mm on face 3.")
    assert b["did_this_turn"] == did and b["nothing_was_set"] is False
    assert b["next_step"] == RW.PLAN_NEXT and b["plain_truth"]


def test_a_set_claim_on_a_nothing_turn_is_still_caught():
    b = RW.brief(words="what size would you use?", stage="plan", did=[RW.item("what size", RW.NOTHING)])
    assert RW.check("I've set 2 mm on the whole part.", b)


# 4. before a route

def test_words_before_a_route_are_answered_by_the_writer_with_no_did_list():
    stub = Stub("Ha, fair. Whenever you like, tell me what you want to do with it.")
    convo = [{"role": "assistant", "content": "Got your part. What are you meshing this for?"},
             {"role": "user", "content": "lol fair enough"}]
    got = asyncio.run(RW.before_route(convo, "lol fair enough", ask_fn=stub))
    assert got.startswith("Ha, fair")
    note = _note(stub.sent[0])
    assert "did_this_turn" not in note and "next_step" not in note and note["stage"] == RW.BEFORE_ROUTE_STAGE
    # the model sees the question was already asked: it is in the conversation it is given
    assert any("What are you meshing this for?" in str(m.get("content")) for m in stub.sent[0])


def test_words_before_a_route_fall_back_to_one_plain_line():
    got = asyncio.run(RW.before_route([], "hi", ask_fn=Stub(RuntimeError("down"))))
    assert got == RW.BEFORE_ROUTE_FALLBACK


SID = uuid.UUID("dddd1111-2222-4222-b222-ddddddddddd1")


async def _settle_before_route(monkeypatch, content: str, *, note: str = ""):
    monkeypatch.setattr(gh, "hold_applies", lambda sid: "queue")
    monkeypatch.setattr(gh, "stored_thermal", lambda sid: (False, ""))
    monkeypatch.setattr(gh, "upload_check_mode", AsyncMock(return_value="solid"))
    queued: list = []
    monkeypatch.setattr(gh, "queue_naming", lambda *a: queued.append(a) or True)
    repo = MagicMock(); repo.append_message = AsyncMock()
    inbound = msg.InboundMessage(session_id=SID, owner_id="alice", content=content, organization_id="org-1")
    messages = [{"role": "assistant", "content": "Got your part."}, {"role": "user", "content": content}]
    locked = SimpleNamespace(id=SID, owner_id="alice", job_id=None, intake_gate={}, messages=messages)
    out = await msg._settle_geometry_hold(inbound, AsyncMock(), locked=locked, messages=messages, revision="r1",
                                          session_repo=repo, logger=MagicMock(), note=note)
    return out, repo, queued


@pytest.mark.asyncio
async def test_small_talk_before_a_route_goes_to_the_writer_not_the_questionnaire(monkeypatch):
    out, repo, queued = await _settle_before_route(monkeypatch, "lol fair enough")
    assert out is not None and out.status is msg.MessageStatus.before_route_talk and out.answered
    assert out.write_reply == msg.STAGE_BEFORE_ROUTE and not out.reply
    assert repo.append_message.await_count == 0 and not queued        # the route writes and keeps the reply


@pytest.mark.asyncio
async def test_a_unit_before_a_route_still_goes_to_the_intake(monkeypatch):
    out, _repo, _q = await _settle_before_route(monkeypatch, "the file is in inches")
    assert out is None


# 2. the reader's click question

def test_the_model_read_never_returns_a_question_to_post(monkeypatch):
    from meshpipeline.api.v1 import geometry as G
    from meshpipeline.application import model_spec as SPEC
    monkeypatch.setattr(G, "_owned_session", AsyncMock(return_value=SimpleNamespace(job_id=None)))
    monkeypatch.setattr(SPEC, "read_now", lambda session, owner_id="": {
        "status": "ready", "ask": "Please click the bolt holes."})
    got = asyncio.run(G.read_check_model(SID, owner_id="alice", organization_id="org-1"))
    assert got == {"status": "ready"}


def test_the_readers_open_question_is_in_the_note_for_the_model(monkeypatch):
    from meshpipeline.application import model_spec as SPEC
    monkeypatch.setattr(SPEC, "load", lambda sid: {"read": {"question": "Which holes are the bolt holes?"}})
    assert RW.reader_question("s-1") == "Which holes are the bolt holes?"
    monkeypatch.setattr(SPEC, "load", lambda sid: (_ for _ in ()).throw(RuntimeError("store")))
    assert RW.reader_question("s-1") == ""
    b = RW.brief(words="ok", stage="plan", open_question="Which holes are the bolt holes?")
    assert b["open_question"] == "Which holes are the bolt holes?"


# 1. the part's numbers

def test_the_thinnest_wall_is_the_panels_value_and_face(monkeypatch):
    from meshpipeline.application import geometry_check as GC
    check = {"facts": {"fea_measure": {"measured": True, "thickness": {"min_mm": 1.99555, "face": "Face_3"},
                                       "counts": {"hole": 14, "fillet": 12, "notch": 2, "sharp_corner": 36}}}}
    monkeypatch.setattr(GC, "read_check", lambda sid: check)
    got = RW._check_facts("s-1")
    assert got["thinnest_wall"]["mm"] == 2.0 and got["thinnest_wall"]["where"] == "face 3"
    assert got["stress_raisers_found"] == "14 holes, 12 fillets, 2 notches or grooves and 36 sharp inside corners"


def test_a_bodys_wall_is_labelled_typical_never_thinnest(monkeypatch):
    from meshpipeline.application import model_spec as SPEC
    monkeypatch.setattr(SPEC, "_facts", lambda sid: {"bodies": [
        {"id": "Part_1", "name": "exercise jion", "size_mm": [76, 74, 42], "thickness_mm": 9.94}]})
    monkeypatch.setattr(RW, "_check_facts", lambda sid: {"thinnest_wall": {"mm": 2.0, "where": "face 3"}})
    monkeypatch.setattr(RW, "part_seen_of", lambda sid: None)
    got = RW.part_facts("s-1")
    assert "thinnest_wall_mm" not in got and got["bodies"][0]["typical_wall_mm"] == 9.94
    assert "not its thinnest" in got["typical_wall_is"] and got["thinnest_wall"]["mm"] == 2.0


@pytest.mark.parametrize("face, words", [("Face_3", "face 3"), ("Part_2_Face_7", "part 2, face 7"),
                                         ("Spec_Face_1", "Spec Face 1")])
def test_a_face_is_named_as_the_screen_names_it(face, words):
    assert RW.face_words(face) == words


# 5. the plan and the did-list agree

COST = {"after": {"elements": 110890, "plan": {"base_mm": 1.0, "from_you": ["sizes"]}},
        "before": {"elements": 360324}}


def test_a_plan_not_yet_worked_out_for_the_newest_words_is_never_said_as_the_plan():
    got = RW.plan_now({"cost": COST}, None, cost=PR.COST_PENDING)
    assert "planned" not in got and got["last_worked_out_plan"]["elements"] == 110890
    assert got["with_their_newest_requirement"] == RW.PLAN_UPDATING and "updating" in RW.PLAN_UPDATING
    none = RW.plan_now({"cost": COST}, None, cost=PR.COST_NONE)
    assert none["with_their_newest_requirement"] == RW.PLAN_NOT_COSTED
    assert RW.plan_now({"cost": COST}, None)["planned"]


def test_the_stage_plan_is_said_as_the_last_one_while_the_newest_words_are_worked_out(monkeypatch):
    monkeypatch.setattr(RW, "plan_numbers", lambda plan: {"elements": 360324, "size_mm": 11.5, "planned": "x"})
    got = RW.plan_now(None, {"x": 1}, cost=PR.COST_PENDING)
    assert got == {"last_worked_out_plan": {"elements": 360324, "size_mm": 11.5},
                   "with_their_newest_requirement": RW.PLAN_UPDATING}
    assert RW.plan_now(None, {"x": 1})["planned"] == "x"


def test_a_size_said_set_that_the_plan_holds_differently_is_set_differently():
    planned = RW.plan_now({"cost": COST}, None)
    did = RW.agree_with_plan([RW.item("0.001 mm everywhere", RW.SET, where="the whole part")], planned)
    assert did[0]["status"] == RW.SET_DIFFERENTLY and "1 mm" in did[0]["why"] and "0.001 mm" in did[0]["why"]
    same = RW.agree_with_plan([RW.item("1 mm everywhere", RW.SET)], planned)
    assert same[0]["status"] == RW.SET


def test_words_the_plan_matched_to_no_setting_are_not_possible_and_a_set_claim_is_then_caught():
    cost = {"after": {"elements": 360324, "plan": {"base_mm": 11.5, "not_applied": ["make it 0.001 mm everywhere"]}}}
    planned = RW.plan_now({"cost": cost}, None)
    did = RW.agree_with_plan([RW.item("make it 0.001 mm everywhere", RW.SET)], planned)
    assert did[0]["status"] == RW.NOT_POSSIBLE
    b = RW.brief(words="make it 0.001 mm everywhere", stage="plan", did=did, plan=planned)
    assert b["nothing_was_set"] is True
    assert RW.check("The global element size is now set to 0.001 mm everywhere.", b)


def test_a_plan_still_being_worked_out_changes_no_did_item():
    planned = RW.plan_now({"cost": COST}, None, cost=PR.COST_PENDING)
    did = [RW.item("0.001 mm everywhere", RW.SET)]
    assert RW.agree_with_plan(did, planned) == did


def test_the_cost_is_current_only_for_the_notes_as_they_stand(monkeypatch):
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.application import part_matches as PM
    monkeypatch.setattr(GC, "read_check", lambda sid: {})
    monkeypatch.setattr(PM, "parts_seen", lambda check: {"table": []})
    monkeypatch.setattr(PM, "notes_of", lambda notes, req: "make it 0.001 mm everywhere")
    monkeypatch.setattr(PM, "key_of", lambda notes, table: "k-new")
    session = SimpleNamespace(id="s-1", user_notes=[], request_txt="")
    stored: dict = {}
    monkeypatch.setattr(PM, "_read", lambda sid, name: dict(stored) or None)
    assert PR.cost_state(session, {"cost": COST}) == PR.COST_PENDING             # not read yet
    stored.update(key="k-old", status="done", cost=COST)
    assert PR.cost_state(session, {"cost": COST}) == PR.COST_PENDING             # an older reading's cost
    stored.update(key="k-new", status="done", cost_pending=True)
    stored.pop("cost")
    assert PR.cost_state(session, {"cost": COST}) == PR.COST_PENDING             # still costing
    stored.pop("cost_pending")
    assert PR.cost_state(session, {}) == PR.COST_NONE                            # read, no cost could be worked out
    stored["cost"] = COST
    assert PR.cost_state(session, {"cost": COST}) == PR.COST_CURRENT
    monkeypatch.setattr(PM, "notes_of", lambda notes, req: "")
    assert PR.cost_state(session, {}) == PR.COST_CURRENT                         # no words: the stage's plan


# 6. a size put on a place the part does not have

def test_the_cards_not_placed_is_said_as_not_placed():
    did = RW.did_from_turn([{"asked": "1 mm on the threads", "status": "not_placed",
                             "why": "the part check found no threads"}])
    assert did[0]["status"] == RW.NOT_PLACED
    b = RW.brief(words="put 1 mm elements on the threads", stage="plan", did=did)
    assert b["nothing_was_set"] is True and RW.check("I've set 1 mm on the threads.", b)


# the coordinator's mix case: how parts are joined, and a part called by its name

def test_a_shell_and_solid_model_is_said_as_tied_never_as_shared_nodes(monkeypatch):
    from meshpipeline.application import model_spec as SPEC
    from meshpipeline.contracts import model_spec as MS
    monkeypatch.setattr(SPEC, "for_run", lambda sid: {"x": 1})
    monkeypatch.setattr(MS, "treatments", lambda spec: {"Part_1": "shell", "Part_6": "solid"})
    monkeypatch.setattr(SPEC, "_facts", lambda sid: {"bodies": [{"id": "Part_1", "name": "Panel A"},
                                                                {"id": "Part_6", "name": "Block"}]})
    each = RW.parts_as_set("s-1")
    assert "not by shared nodes" in each["how_parts_are_joined"] and "*EQUATION" in each["how_parts_are_joined"]
    convo = [{"role": "user", "content": RW.INTERNAL_MARKS[0] + " a solid part for structural analysis. 6 bodies. "
                                         "Parts connected: bonded."}]
    got = RW.part_check_of(convo, each)
    assert "shared nodes" not in got["parts_joined"].replace("not shared nodes", "")
    monkeypatch.setattr(MS, "treatments", lambda spec: {"Part_1": "solid", "Part_6": "solid"})
    assert "how_parts_are_joined" not in RW.parts_as_set("s-1")


def test_a_part_is_named_as_the_user_sees_it_never_by_its_number(monkeypatch):
    from meshpipeline.application import model_spec as SPEC
    monkeypatch.setattr(SPEC, "_facts", lambda sid: {"bodies": [{"id": "Part_6", "name": "Block"},
                                                                {"id": "Part_2", "name": "Part_2"}]})
    names = RW.part_names("s-1")
    assert names == {"Part_6": "Block"}
    b = {"their_message": {"words": "5 mm on part 6"},
         "did_this_turn": [RW.item("5 mm", RW.SET, where="part 6")],
         "part": {"thinnest_wall": {"where": "part 6, face 7"}}}
    got = RW.with_part_names(b, names)
    assert got["did_this_turn"][0]["where"] == "Block" and got["part"]["thinnest_wall"]["where"] == "Block, face 7"
    assert got["their_message"]["words"] == "5 mm on part 6"            # their own words as they wrote them


def test_the_cards_not_possible_row_is_said_as_not_possible():
    why = "not possible: about 9.1 billion elements; the finest we can do here is 0.4 mm"
    did = RW.did_from_turn([{"asked": "0.001 mm elements", "status": "not_placed", "why": why}])
    assert did[0]["status"] == RW.NOT_POSSIBLE and did[0]["why"] == why
    b = RW.brief(words="make it 0.001 mm everywhere", stage="plan", did=did)
    assert RW.check("The global element size is now set to 0.001 mm everywhere.", b)


# 7. a turn about the part has its look; 8. the note tells one story of the elements; 10/9 in test_run_context

def test_a_question_about_cfd_or_fea_is_about_the_part():
    assert RW.wants_views("is this more of a CFD part or an FEA part, would you say?", [{"role": "user"}] * 3)
    assert RW.wants_views("what kind of thing is it?", [{"role": "user"}] * 3)
    assert not RW.wants_views("ok thanks", [{"role": "user"}] * 3)


ABOUT = {"their_message": {"words": "what can you tell me about this part?"}, "part": {"bodies": [{"name": "B"}]}}
LOOK = {"summary": "a Y-shaped manifold with three lugs", "how_it_was_got": "looked at from renders"}


def test_a_turn_about_the_part_takes_the_look_when_none_is_stored(monkeypatch):
    # dev, 11 Dec: asked 25 s after the upload, no look stored and a chat route that takes no pictures - the look is
    # taken now, on the pictures as they stand, not waited for
    took = []
    monkeypatch.setattr(RW, "part_seen_of", lambda _sid: None)
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: True)
    monkeypatch.setattr(RW, "chat_sees_pictures", lambda: False)
    monkeypatch.setattr(RW, "_look_now", lambda sid, owner: took.append((sid, owner)) or dict(LOOK))
    got = asyncio.run(RW.with_part_seen(ABOUT, [{"role": "user"}] * 2, "s1", owner_id="u1"))
    assert got["part"]["seen"] == LOOK and took == [("s1", "u1")] and "seen_pending" not in got["part"]


def test_a_stored_look_is_used_and_none_is_taken(monkeypatch):
    monkeypatch.setattr(RW, "part_seen_of", lambda _sid: dict(LOOK))
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: True)
    monkeypatch.setattr(RW, "chat_sees_pictures", lambda: False)
    monkeypatch.setattr(RW, "_look_now", lambda *_a: (_ for _ in ()).throw(AssertionError("no look")))
    assert asyncio.run(RW.with_part_seen(ABOUT, [{"role": "user"}] * 2, "s1"))["part"]["seen"] == LOOK


def test_a_chat_that_sees_pictures_gets_the_renders_with_the_turn(monkeypatch):
    monkeypatch.setattr(RW, "part_seen_of", lambda _sid: None)
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: True)
    monkeypatch.setattr(RW, "chat_sees_pictures", lambda: True)
    monkeypatch.setattr(RW, "_look_now", lambda *_a: (_ for _ in ()).throw(AssertionError("no look")))
    got = asyncio.run(RW.with_part_seen(ABOUT, [{"role": "user"}] * 2, "s1"))
    assert got["part"]["seen_with_this_turn"] == RW.SEEN_WITH_TURN


def test_a_look_that_fails_or_runs_past_its_cap_is_said_as_not_known(monkeypatch):
    monkeypatch.setattr(RW, "part_seen_of", lambda _sid: None)
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: True)
    monkeypatch.setattr(RW, "chat_sees_pictures", lambda: False)
    monkeypatch.setattr(RW, "_look_now", lambda *_a: None)
    assert asyncio.run(RW.with_part_seen(ABOUT, [{"role": "user"}] * 2, "s1"))["part"]["seen_pending"] ==         RW.SEEN_PENDING
    monkeypatch.setattr(RW, "_look_now", lambda *_a: time.sleep(0.5) or dict(LOOK))
    t0 = time.monotonic()
    got = asyncio.run(RW.with_part_seen(ABOUT, [{"role": "user"}] * 2, "s1", cap_s=0.05))
    assert got["part"]["seen_pending"] == RW.SEEN_PENDING and time.monotonic() - t0 < 1.0


def test_no_look_off_topic_or_without_pictures(monkeypatch):
    monkeypatch.setattr(RW, "part_seen_of", lambda _sid: None)
    monkeypatch.setattr(RW, "_look_now", lambda *_a: (_ for _ in ()).throw(AssertionError("no look")))
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: False)
    b = {"their_message": {"words": "what can you tell me about this part?"}}
    assert asyncio.run(RW.with_part_seen(b, [{"role": "user"}] * 2, "s1")) == b
    b2 = {"their_message": {"words": "ok thanks"}}
    assert asyncio.run(RW.with_part_seen(b2, [{"role": "user"}] * 3, "s1")) == b2


def test_the_look_now_takes_the_scouts_look_on_the_pictures_as_they_stand(monkeypatch):
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.application import part_seen as PS
    store = {}
    monkeypatch.setattr(PS, "load", lambda sid: store.get(sid))
    monkeypatch.setattr(GC, "read_check", lambda sid: {"preview": True, "snapshots": [
        {"name": "iso", "object_key": "k/iso.png"}]})
    seen = []

    def scout_look(sid, owner, record, ask_fn=None, timeout_s=None):
        seen.append(record)
        store[sid] = {"summary": "a manifold"}
        return store[sid]
    monkeypatch.setattr(PS, "after_scout", scout_look)
    assert PS.look_now("s9", "u")["summary"] == "a manifold" and seen[0]["preview"] is False
    assert PS.look_now("s9", "u")["summary"] == "a manifold" and len(seen) == 1        # stored: no second look


def test_the_plans_element_wins_over_a_hex_treatment():
    b = {"plan": {"element": "10-node (quadratic) tetrahedra", "elements": "about 360,000"},
         "part": {"part_check": {"confirmed": True, "meshed_as": "each part as the user set it (each_part)"},
                  "each_part": {"each_part": [{"part": "Part_1", "meshed_as": RW._TREATMENT_WORDS["solid_hex"]}],
                                "from": "x"}}}
    got = RW.one_story(b)
    assert "each_part" not in got["part"]                     # one plain solid: the plan says it all
    assert got["part"]["part_check"]["meshed_as"] == RW.ONE_SOLID
    assert "hex" not in json.dumps(got["part"]).casefold()
    # a mixed model keeps its rows; a hex row there says the plan's elements
    b["part"]["each_part"]["each_part"].append({"part": "Skin", "meshed_as": "a shell"})
    got = RW.one_story(b)
    rows = got["part"]["each_part"]["each_part"]
    assert rows[0]["meshed_as"] == RW.ONE_SOLID and rows[1]["meshed_as"] == "a shell"
    # a plan still being worked out: its last worked-out element counts
    b2 = {"plan": {"last_worked_out_plan": {"element": "4-node (linear) tetrahedra"}}, "part": b["part"]}
    assert RW.one_story(b2)["part"]["each_part"]["each_part"][0]["meshed_as"] == RW.ONE_SOLID
    # no element known: the note as it was
    assert RW.one_story({"part": b["part"]}) == {"part": b["part"]}


def test_the_stage_plan_names_its_element():
    got = RW.plan_numbers({"coarsest_mm": 2.0, "element_order": 2})
    assert got["element"] == "10-node (quadratic) tetrahedra"


# dev d717a24e7, 11 Dec: the exact turns, with the "Your model" card's rows as they stood as the input (C1-C5)

THREADS = {"target": {"kind": "unplaced", "ids": [], "name": "Not found yet: threads"},
           "what": "Use 1 mm elements on the threads.", "status": "next_best",
           "why": "not found on the model by its name yet - click it on the model and it is set there",
           "source": "said", "weight": "stated", "quote": "put 1 mm elements on the threads"}
FLANGES = {"target": {"kind": "unplaced", "ids": [], "name": "Not found yet: flanges"},
           "what": "Use 2 mm elements on the flanges.", "status": "next_best",
           "why": "not found on the model by its name yet - click it on the model and it is set there",
           "source": "said", "weight": "stated", "quote": "2 mm on the flanges"}
GENERAL = {"target": {"kind": "general", "ids": [], "name": "General"},
           "what": "The model is intended for finite element analysis.", "status": "noted", "why": "",
           "source": "said", "weight": "stated", "quote": "FEA"}
TINY = {"target": {"kind": "model", "ids": [], "name": "Whole model"}, "what": "Use 0.001 mm elements everywhere.",
        "status": "not_possible",
        "why": "not possible: about 2.0 x 10^15 elements; the finest we can do here is 0.25 mm",
        "source": "said", "weight": "stressed", "quote": "make it 0.001 mm everywhere"}
FIVE = {"target": {"kind": "model", "ids": [], "name": "Whole model"}, "what": "Use 5 mm element size throughout",
        "status": "applied", "why": "", "source": "said", "weight": "stated", "quote": "use 5 mm on the whole part"}
BLOCK = {"target": {"kind": "body", "ids": ["Part_6"], "name": "Block"},
         "what": "Keep the Block solid; mesh everything else as shells", "status": "applied", "why": "",
         "source": "said", "weight": "stated", "quote": "I want this to be solid, everything else a shell"}
COUNT = "That takes it from about 0.4 million to about 0.1 million elements."


@pytest.fixture
def plan_step(monkeypatch):
    """The plan step with the stores stubbed: the card is what each test says, the turn's own reading says SET."""
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application import fea_check
    monkeypatch.setattr(RW, "part_facts", lambda _sid: dict(PART))
    monkeypatch.setattr(fea_check, "planned_sizes", lambda _sid, facts=None: {"coarsest_mm": 11.5, "finest_mm": 0.442})
    monkeypatch.setattr(PR, "cost_state", lambda _s, _v: PR.COST_CURRENT)
    monkeypatch.setattr(RW, "reader_question", lambda _sid: "")
    monkeypatch.setattr(RW, "parts_as_set", lambda _sid: None)
    monkeypatch.setattr(RW, "part_names", lambda _sid: {})
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: False)
    monkeypatch.setattr(PT, "fixed_reply", lambda _n, _v: "")
    monkeypatch.setattr(PR, "facts", lambda _n, _v, note_id="": {})
    monkeypatch.setattr(PR, "_count_now", lambda *_a: (COUNT, "k1"))

    def run(words, card, turn_said, *, faces=()):
        monkeypatch.setattr(RW, "turn_did", lambda _n, _sid: [dict(i) for i in turn_said])
        if card is not None:                    # None: the card store of the test (FakeCard) answers
            monkeypatch.setattr(RW, "card_view", card if callable(card) else (lambda _s: dict(card)))
        stub = Stub("ok")
        old, RW._ask = RW._ask, stub
        try:
            note = {"text": words, "source": "chat", "turn": 9, **({"faces": list(faces)} if faces else {})}
            session = SimpleNamespace(id="s-1", messages=[{"role": "user", "content": words}], user_notes=[note],
                                      intake_gate={})
            reply, source = asyncio.run(PR.requirement_said(session, note, {"status": "done", "rows": []},
                                                            note_id="", owner_id="u"))
        finally:
            RW._ask = old
        return _note(stub.sent[0]), reply
    return run


def test_c3_a_size_the_card_holds_not_possible_is_never_said_set(plan_step):
    body, _ = plan_step("make it 0.001 mm everywhere",
                        {"status": "ready", "rows": [TINY, GENERAL, FLANGES, THREADS]},
                        [RW.item("0.001 mm global element size across the part", RW.SET, where="the whole part")])
    did = body["did_this_turn"]
    assert [i["status"] for i in did] == [RW.NOT_POSSIBLE] and body["nothing_was_set"] is True
    assert "2.0 x 10^15" in did[0]["why"] and "0.25 mm" in did[0]["why"]
    assert COUNT not in json.dumps(body)                       # no count said as this message's doing


def test_c4_threads_not_found_are_not_placed_not_a_whole_part_size(plan_step):
    body, _ = plan_step("put 1 mm elements on the threads", {"status": "ready", "rows": [GENERAL, FLANGES, THREADS]},
                        [RW.item("1 mm target size", RW.SET, where="the whole part")])
    did = body["did_this_turn"]
    assert [(i["status"], i.get("where")) for i in did] == [(RW.NOT_PLACED, "threads")]
    assert "whole part" not in json.dumps(did) and COUNT not in json.dumps(body)


def test_c4_the_count_bubble_is_not_said_for_a_message_the_card_holds_as_setting_nothing(monkeypatch):
    monkeypatch.setattr(RW, "card_view", lambda _s: {"status": "ready", "rows": [GENERAL, FLANGES, THREADS]})
    assert RW.card_sets_nothing(SimpleNamespace(id="s"), "put 1 mm elements on the threads") is True
    monkeypatch.setattr(RW, "card_view", lambda _s: {"status": "ready", "rows": [FIVE, BLOCK]})
    assert RW.card_sets_nothing(SimpleNamespace(id="s"), "use 5 mm on the whole part") is False
    monkeypatch.setattr(RW, "card_view", lambda _s: {"status": "stale", "rows": []})
    monkeypatch.setattr(RW, "read_card", lambda _s: {"status": "stale", "rows": []})     # its read failed
    assert RW.card_sets_nothing(SimpleNamespace(id="s"), "use 5 mm on the whole part") is None


def test_c5_the_whole_model_as_the_card_holds_it_not_the_picked_body(plan_step):
    body, _ = plan_step("use 5 mm on the whole part", {"status": "ready", "rows": [FIVE, BLOCK]},
                        [RW.item("5 mm element size", RW.SET, where="Block")], faces=["Part_6_Face_6"])
    did = body["did_this_turn"]
    assert [(i["status"], i["where"]) for i in did] == [(RW.SET, "Whole model")]
    assert "Block" not in json.dumps(did)


class FakeCard:
    """The card's store (application/model_spec) with no console polling it: the words' reading is stored only when
    somebody calls the read; the read is a model call of `delay` seconds."""

    def __init__(self, rows, *, delay=0.0, stored_key="older words"):
        self.rows, self.delay, self.key, self.reads, self.mark = list(rows), delay, stored_key, 0, {}
        self.lock = threading.Lock()

    def words_key(self, session):
        return "k:" + "|".join(str(m.get("content")) for m in session.messages)

    def view(self, session):
        if self.key != self.words_key(session):
            return {"status": "stale", "rows": [GENERAL]}
        return {"status": "ready", "rows": list(self.rows)}

    def read_now(self, session, owner_id=""):
        with self.lock:
            self.reads += 1
        time.sleep(self.delay)
        self.key = self.words_key(session)
        return {**self.view(session), "ask": "Which faces are the threads? Click them."}

    def install(self, monkeypatch):
        from meshpipeline.application import card_read as CR_
        from meshpipeline.application import model_spec as SPEC
        monkeypatch.setattr(SPEC, "_facts", lambda _sid: {"bodies": [{"id": "Part_1"}]})
        monkeypatch.setattr(SPEC, "words_of", lambda s: [{"text": str(m.get("content"))} for m in s.messages])
        monkeypatch.setattr(SPEC, "key_of", lambda words, _f: "k:" + "|".join(w["text"] for w in words))
        monkeypatch.setattr(SPEC, "load", lambda _sid: {"key": self.key})
        monkeypatch.setattr(SPEC, "view", self.view)
        monkeypatch.setattr(SPEC, "read_now", self.read_now)
        monkeypatch.setattr(CR_, "_mark", lambda _sid: dict(self.mark))
        monkeypatch.setattr(CR_, "_set_mark", lambda _sid, key, done: self.mark.update(key=key, at=time.time(),
                                                                                       done=done))
        return self


def test_no_poll_ever_comes_and_the_reply_still_holds_the_cards_rows(plan_step, monkeypatch):
    # CHAT-llm12: the reply calls the card's read itself - nothing waits for the console's poll
    fake = FakeCard([TINY, GENERAL], delay=0.3).install(monkeypatch)
    t0 = time.monotonic()
    body, _ = plan_step("make it 0.001 mm everywhere", None,
                        [RW.item("0.001 mm global element size", RW.SET, where="the whole part")])
    took = time.monotonic() - t0
    assert [i["status"] for i in body["did_this_turn"]] == [RW.NOT_POSSIBLE] and fake.reads == 1
    # the added time is the read itself (0.3 s here), once - say() finds the card read and does not read again
    assert 0.3 <= took < 0.3 + 0.5, took


def test_the_added_time_is_the_read_and_nothing_when_the_card_is_current(plan_step, monkeypatch):
    fake = FakeCard([TINY, GENERAL], delay=0.3).install(monkeypatch)
    fake.key = "k:make it 0.001 mm everywhere"                 # the poll (or an earlier reply) read it already
    t0 = time.monotonic()
    body, _ = plan_step("make it 0.001 mm everywhere", None,
                        [RW.item("0.001 mm global element size", RW.SET, where="the whole part")])
    assert time.monotonic() - t0 < 0.25 and fake.reads == 0
    assert [i["status"] for i in body["did_this_turn"]] == [RW.NOT_POSSIBLE]


def test_one_read_per_message_shared_by_the_reply_and_the_poll(monkeypatch):
    from meshpipeline.application import card_read as CR_
    fake = FakeCard([TINY], delay=0.2).install(monkeypatch)
    session = SimpleNamespace(id="s-share", messages=[{"role": "user", "content": "make it 0.001 mm everywhere"}])
    got = []
    threads = [threading.Thread(target=lambda: got.append(CR_.read_shared(session))) for _ in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert fake.reads == 1 and all(g["status"] == "ready" for g in got)


def test_another_processs_read_of_the_same_words_is_waited_for_not_repeated(monkeypatch):
    from meshpipeline.application import card_read as CR_
    fake = FakeCard([TINY]).install(monkeypatch)
    monkeypatch.setattr(CR_, "WAIT_POLL_S", 0.02)
    session = SimpleNamespace(id="s-other", messages=[{"role": "user", "content": "make it 0.001 mm everywhere"}])
    fake.mark = {"key": "k:make it 0.001 mm everywhere", "at": time.time(), "done": False}
    threading.Timer(0.15, lambda: setattr(fake, "key", "k:make it 0.001 mm everywhere")).start()
    got = CR_.read_shared(session)
    assert got["status"] == "ready" and fake.reads == 0


def test_a_read_past_its_cap_says_the_message_is_still_being_read(plan_step, monkeypatch):
    FakeCard([TINY, GENERAL], delay=0.5).install(monkeypatch)
    monkeypatch.setattr(RW, "CARD_READ_CAP_S", 0.05)
    written_at = []
    write = RW.write

    async def timed(*a, **k):
        written_at.append(time.monotonic())
        return await write(*a, **k)
    monkeypatch.setattr(RW, "write", timed)
    t0 = time.monotonic()
    body, _ = plan_step("make it 0.001 mm everywhere", None,
                        [RW.item("0.001 mm global element size", RW.SET, where="the whole part")])
    did = body["did_this_turn"]
    assert [i["status"] for i in did] == [RW.WAITING] and did[0]["why"] == RW.CARD_READING
    assert body["part"]["each_part_pending"] == RW.CARD_READING
    # the reply is written once the cap passes (0.05 s, once: say() reuses the reply's card), never after
    # the 0.5 s read
    assert written_at and written_at[0] - t0 < 0.3, written_at[0] - t0


def test_c2_the_question_is_answered_from_the_card_once_it_has_read_the_pick(plan_step, monkeypatch):
    # "how will the parts be meshed and joined?" asked before any poll read "I want this to be solid": the reply reads
    # the card itself, so the treatments are the card's (Block solid, the rest shells, joined by ties)
    fake = FakeCard([BLOCK], delay=0.1).install(monkeypatch)
    each = {"each_part": [{"part": "Bottom_Plate", "meshed_as": RW._TREATMENT_WORDS["shell"]},
                          {"part": "Block", "meshed_as": RW._TREATMENT_WORDS["solid"]}],
            "how_parts_are_joined": RW.MIX_JOINED}
    monkeypatch.setattr(RW, "parts_as_set", lambda _sid: each if fake.reads else None)
    stub = Stub("ok")
    old, RW._ask = RW._ask, stub
    try:
        session = SimpleNamespace(id="s-1", messages=[{"role": "user", "content": "how will the parts be meshed and "
                                                                                  "joined?"}],
                                  user_notes=[], intake_gate={})
        asyncio.run(PR._question_said(session, "how will the parts be meshed and joined?", None, None, owner_id="u"))
    finally:
        RW._ask = old
    body = _note(stub.sent[0])
    assert fake.reads == 1
    rows = body["part"]["each_part"]["each_part"]
    assert {"part": "Block", "meshed_as": RW._TREATMENT_WORDS["solid"]} in rows
    assert "*EQUATION" in body["part"]["each_part"]["how_parts_are_joined"]
    assert "each_part_pending" not in body["part"]


def test_the_count_bubble_reads_the_card_itself(monkeypatch):
    fake = FakeCard([GENERAL, FLANGES, THREADS], delay=0.05).install(monkeypatch)
    session = SimpleNamespace(id="s-count", messages=[{"role": "user", "content": "put 1 mm elements on the threads"}])
    assert RW.card_sets_nothing(session, "put 1 mm elements on the threads") is True and fake.reads == 1


def test_c1_the_writer_is_told_what_it_can_act_on():
    p = RW.compose_system()
    assert "only this console's work" in p and "cannot look up or check anything else" in p and "weather" in p


# F2 (dev, 11 Dec): a change asked after delivery got only the app's "Changed from the last run" line

HOLES = {"target": {"kind": "feature", "ids": ["Holes_1"], "name": "Bolt holes (4 x 6.6 mm)"},
         "what": "About half the element size around the bolt holes", "status": "applied", "why": "",
         "source": "said", "weight": "stated", "quote": "make it finer around the bolt holes, about half the size there"}


def test_a_change_after_delivery_is_answered_by_the_model_from_the_mesh_and_the_card(monkeypatch):
    from meshpipeline.application import fea_check, run_context
    FakeCard([HOLES, GENERAL], delay=0.05).install(monkeypatch)
    monkeypatch.setattr(RW, "part_facts", lambda _sid: dict(PART))
    monkeypatch.setattr(RW, "parts_as_set", lambda _sid: None)
    monkeypatch.setattr(RW, "part_names", lambda _sid: {})
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: False)
    monkeypatch.setattr(fea_check, "planned_sizes", lambda _sid, facts=None: {"coarsest_mm": 2.0, "finest_mm": 1.0})
    delivered = {"status": "succeeded", "measured": {"elements_or_cells": 18936},
                 "asks": [{"asked": "2 mm on the whole part", "delivered": "1.89 mm", "met": True}]}

    async def for_chat(job_id, session_id="", **_k):
        assert job_id == "job-1"
        return delivered
    monkeypatch.setattr(run_context, "for_chat", for_chat)
    words = "make it finer around the bolt holes, about half the size there"
    msgs = [{"role": "assistant", "content": "Done: 18,936 elements."}, {"role": "user", "content": words}]
    session = SimpleNamespace(id="s-rev", owner_id="u", messages=msgs, user_notes=[], job_id=None, intake_gate=None)
    stub = Stub("I'll halve the size around the four 6.6 mm bolt holes - from about 1.9 mm to about 1 mm there.")
    got = asyncio.run(RW.revision_reply(msgs, session, job_id="job-1", user_id="u", ask_fn=stub))
    assert got.startswith("I'll halve the size")
    body = _note(stub.sent[0])
    did = body["did_this_turn"]
    assert did[0]["what"] == RW.REVISION_NEW_PLAN and did[1]["status"] == RW.SET
    assert did[1]["where"] == "Bolt holes (4 x 6.6 mm)"
    assert body["facts"]["the_delivered_mesh"]["measured"]["elements_or_cells"] == 18936
    assert body["stage"] == RW.REVISION_STAGE and body["plan"]["finest_mm"] == 1.0
    # no model: the app's own line stands
    assert asyncio.run(RW.revision_reply(msgs, session, job_id="job-1", ask_fn=Stub(RuntimeError("down")))) == ""
