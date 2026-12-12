# Responsibility: Verify the one conversational reply writer (CHAT-llm1..llm6) with a stubbed model: the system prompt
# is only who it is, what it sees and the truth; the did-list, the part and the conversation reach the prompt; only a
# claim that the app did something it did not is checked (advice and textbook numbers never are), named once to the
# model, and its corrected reply is said as written; only a failed or slow call says the plain sentence; small talk at the plan
# step is read as small talk and answered by the model, never kept as a requirement or met with a route question; a
# plain "go" starts with no model call; a question with a number in it is a question; a row the "Your model" card holds
# as not found yet is never said as set; a message during a run is answered by the model with no run id.
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import change_reply as CR
from meshpipeline.agents.intake import message as M
from meshpipeline.agents.intake import plan_go as PG
from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import plan_talk as PT
from meshpipeline.agents.intake import reply_writer as RW

FACES = [{"id": f"Face_{i}", "label": f"Face {i} · curved 13 × 6.54 mm"} for i in (11, 12, 60, 61, 31)]
NOTE = {"text": "on everything ive selected here, mesh at 0.5mm", "faces": FACES, "source": "chat", "turn": 3}
CONVERSATION = [
    {"role": "assistant", "content": "Got your part. Say what you need, or click faces or bodies on it."},
    {"role": "user", "content": "FEA"},
    {"role": "assistant", "content": "Here's the plan. Tell me any mesh requirements here, then say go or press "
                                     "Proceed."},
    {"role": "user", "content": NOTE["text"], "faces": FACES},
]
PART = {"bodies": [{"name": "exercise jion", "size_mm": [76.0, 74.0, 42.0], "typical_wall_mm": 3.0,
                    "holes": [{"diameter_mm": 6.0, "count": 4}]}], "body_count": 1}


class Stub:
    """A model that answers from a list, recording what it was sent."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.sent: list[list[dict]] = []

    async def __call__(self, messages, *, job_id="", user_id=""):
        self.sent.append(messages)
        got = self.answers.pop(0)
        if isinstance(got, BaseException):
            raise got
        return got


def _quick_did():
    rows = PT.plain_face_rows(NOTE)
    return RW.did_from_plan_facts(PR.facts(NOTE, {"status": "done", "rows": rows, "unsure": []}))


def test_the_rule_ids_are_cited():
    assert RW.RULE == "CHAT-llm1"
    assert PG.CHAT_RULE == "CHAT-llm2"


# the prompt

def test_the_did_list_the_part_and_the_conversation_reach_the_prompt():
    did = _quick_did()
    assert did and did[0]["status"] == RW.SET and "0.5 mm" in did[0]["what"]
    b = RW.brief(words=NOTE["text"], stage="plan", did=did, faces=FACES, part=PART, plan={"coarsest_mm": 11.5},
                 next_step=RW.PLAN_NEXT, plain="I've set 0.5 mm elements on the 5 faces you picked.")
    msgs = RW.messages_for(b, CONVERSATION)
    assert msgs[0]["role"] == "system" and msgs[0]["content"] == RW.compose_system()
    assert [m["content"] for m in msgs[1:4]] == [m["content"] for m in CONVERSATION[:3]]   # the history, not the new
    last = json.loads(msgs[-1]["content"].split("\n", 1)[1])
    assert last["did_this_turn"] == did and last["part"] == PART
    assert last["their_message"]["faces_picked"][0] == "Face 11 · curved 13 × 6.54 mm"
    assert last["next_step"] == RW.PLAN_NEXT and last["nothing_was_set"] is False


def test_the_prompt_is_only_who_it_is_what_it_sees_and_the_truth():
    system = RW.compose_system()
    assert system == RW.SYSTEM_PROMPT
    assert "Hexera's meshing agent" in system and "FEA and CFD meshing" in system          # who it is
    for field in ("their_message", "part", "plan", "did_this_turn", "next_step"):           # what it sees
        assert field in system
    assert "truthful" in system and "only when did_this_turn says so" in system              # the truth, as context
    # Areen, 11 Dec: no length, tone, examples, off-topic script or closing line
    for steer in ("sentence", "short", "example", "warm", "tone", "emoji", "exclamation", "markdown", "off topic",
                  "small talk", "end with", "end on", "steer", "nudge", "Want me to", "STYLE", "never ask"):
        assert steer.casefold() not in system.casefold(), steer


# the guard

def _nothing_brief():
    return RW.brief(words="is 5 mm a sensible size for this bracket?", stage="plan",
                    did=[RW.item("is 5 mm a sensible size", RW.NOTHING)], part=PART,
                    plan={"coarsest_mm": 11.5, "elements": "about 360k elements"})


@pytest.mark.parametrize("reply", [
    "5 mm is coarser than your 3 mm wall, so you'd get about one element through it. I'd go 1.5 mm there.",
    "A bit coarse for this one. Around 2 mm suits a stress run better. Want me to set 2 mm, or keep 5?",
    "The plan has about 360k elements at 11.5 mm over most of the part.",
    "Ha, I can't see the weather from here. Your plan is ready: add a size, or say go.",
    # textbook numbers and recommendations are never checked, however they are put
    "For stress you usually want three quadratic elements through a wall, so on a 9 mm plate that's 3 mm.",
    "An external aero case typically needs 5 to 20 million cells, with y+ around 1 and a 1.2 growth rate.",
    "Hex meshes reach the same accuracy with far fewer elements - often 1/5 of the tets. Is this for stress or flow?",
    "**Short answer:** tets. Longer answer below.\n- fit any shape\n- 10-node for stress",
    "I'd set 2 mm on the bore. Nothing is set yet - say the word and I will.",
])
def test_the_guard_lets_true_advice_and_textbook_replies_through(reply):
    assert RW.check(reply, _nothing_brief()) == ""


@pytest.mark.parametrize("reply,why", [
    ("I've set 5 mm on the whole part.", "nothing was set"),
    ("Done - 2 mm is now set on the flanges.", "nothing was set"),
    ("I've changed the plan to 3 mm.", "nothing was set"),
    ("That comes to about 900k elements.", "the note does not hold"),
    ("With 5 mm, your mesh will be about 1.4 million elements.", "the note does not hold"),
    ("", "empty"),
])
def test_the_guard_names_each_miss(reply, why):
    assert why in RW.check(reply, _nothing_brief())


def test_a_size_said_as_set_must_be_a_set_value():
    b = RW.brief(words=NOTE["text"], stage="plan", did=_quick_did(), faces=FACES)
    assert RW.check("I've set 0.5 mm on the 5 faces you picked.", b) == ""
    assert "is said as set" in RW.check("I've set 0.8 mm on the 5 faces you picked.", b)


def test_a_not_found_yet_row_on_the_card_is_never_said_as_set():
    card = [{"target": {"kind": "unplaced", "name": "Not found yet: the selection"}, "status": "applied",
             "quote": "on everything ive selected here, mesh at 0.5mm", "why": ""}]
    did = RW.downgrade_by_card(_quick_did(), card, NOTE["text"])
    assert [i["status"] for i in did] == [RW.NOT_PLACED]
    b = RW.brief(words=NOTE["text"], stage="plan", did=did, faces=FACES)
    assert "nothing was set" in RW.check("I've set 0.5 mm elements on the 5 faces you picked.", b)
    assert RW.check("That isn't placed yet, so nothing is set. Click the faces on the model and send it again.",
                    b) == ""
    # a card row about other words changes nothing
    assert RW.downgrade_by_card(_quick_did(), [{**card[0], "quote": "2 mm on the flange"}], NOTE["text"]) == \
        _quick_did()


# the call: retry, fallback, counting

def test_a_reply_claiming_an_unset_size_is_caught_and_written_again_with_the_miss_named():
    stub = Stub("I've set 5 mm on the whole part.", "Nothing is set yet - 5 mm would be fine for most of it.")
    got = asyncio.run(RW.write(_nothing_brief(), fallback="PLAIN", where="t_retry", ask_fn=stub))
    assert got["source"] == RW.SOURCE_RETRY and got["text"].startswith("Nothing is set yet")
    retry = stub.sent[1]
    assert retry[-2] == {"role": "assistant", "content": "I've set 5 mm on the whole part."}
    assert "nothing was set by this message" in retry[-1]["content"]


def test_the_corrected_reply_is_said_as_written_and_a_miss_left_in_it_is_counted():
    before = RW.STATS.get("t_missed", {}).get(RW.SOURCE_MISSED, 0)
    stub = Stub("I've set 5 mm.", "I've applied 5 mm.")
    got = asyncio.run(RW.write(_nothing_brief(), fallback="PLAIN", where="t_missed", ask_fn=stub))
    assert got["text"] == "I've applied 5 mm." and got["source"] == RW.SOURCE_RETRY and got["why"]
    assert RW.STATS["t_missed"][RW.SOURCE_MISSED] == before + 1
    assert len(stub.sent) == 2                                       # one correction ask, never more


def test_the_models_words_are_said_exactly_as_written():
    said = "  Tets, mostly.\n\nHex would need a sweepable shape - this elbow isn't one. \"Quadratic\" tets for stress.  "
    got = asyncio.run(RW.write(_nothing_brief(), fallback="PLAIN", ask_fn=Stub(said)))
    assert got["text"] == said.strip() and got["source"] == RW.SOURCE_MODEL


def test_a_failed_or_slow_model_falls_back():
    got = asyncio.run(RW.write(_nothing_brief(), fallback="PLAIN", ask_fn=Stub(RuntimeError("down"))))
    assert got["text"] == "PLAIN" and "no answer" in got["why"]

    async def slow(messages, **_kw):
        await asyncio.sleep(1)
        return "late"
    got = asyncio.run(RW.write(_nothing_brief(), fallback="PLAIN", ask_fn=slow, timeout_s=0.05))
    assert got["text"] == "PLAIN"
    got = asyncio.run(RW.write(_nothing_brief(), fallback="PLAIN", ask_fn=Stub("", "  ")))       # nothing written
    assert got["text"] == "PLAIN" and got["source"] == RW.SOURCE_FALLBACK
    # the correction call failing is the model call failing: the plain sentence, never the false claim
    got = asyncio.run(RW.write(_nothing_brief(), fallback="PLAIN", ask_fn=Stub("I've set 5 mm.", RuntimeError("x"))))
    assert got["text"] == "PLAIN"


def test_an_extra_truth_check_is_named_once_like_the_guards():
    stub = Stub("Fine.", "Also fine.")
    got = asyncio.run(RW.write(_nothing_brief(), fallback="PLAIN", ask_fn=stub,
                               extra_check=lambda t: "a run said to start" if t == "Fine." else ""))
    assert got["text"] == "Also fine." and got["source"] == RW.SOURCE_RETRY
    assert "a run said to start" in stub.sent[1][-1]["content"]


# the plan step's reading

def test_a_plain_go_starts_with_no_model_call():
    stub = Stub(RuntimeError("never asked"))
    for text in ("go", "go ahead", "start it", "proceed"):
        got = asyncio.run(PG.read(text, ask_fn=stub))
        assert (got.reading, got.by) == (PT.GO, PG.BY_CODE), text
    assert stub.sent == []
    got = asyncio.run(PG.read("wait", ask_fn=stub))
    assert (got.reading, got.by) == (PT.HOLD, PG.BY_CODE) and stub.sent == []


@pytest.mark.parametrize("text", ["what's the weather", "lol", "who are you", "thanks"])
def test_small_talk_is_read_as_small_talk_never_kept(text):
    stub = Stub("chat")
    got = asyncio.run(PG.read(text, ask_fn=stub, recent=CONVERSATION[:3]))
    assert got.reading == PG.CHAT and got.by == PG.BY_MODEL
    # the conversation is in view when the model reads it
    body = json.loads(stub.sent[0][-1]["content"])
    assert body["conversation_before"][1]["said"] == "FEA"


def test_with_no_model_small_talk_keeps_the_old_reading():
    got = asyncio.run(PG.read("lol", ask_fn=Stub(RuntimeError("down"))))
    assert got.reading == PT.NOTE and got.by == PG.BY_FALLBACK


def test_a_question_with_a_number_is_a_question_not_a_setting():
    got = asyncio.run(PG.read("is 5 mm a sensible size for this bracket?", ask_fn=Stub("question")))
    assert got.reading == PT.QUESTION
    got = asyncio.run(PG.read("can you do 1 mm on the bore?", ask_fn=Stub("requirement")))
    assert got.reading == PT.NOTE
    got = asyncio.run(PG.read("is 5 mm a sensible size for this bracket?", ask_fn=Stub(RuntimeError("down"))))
    assert got.reading == PT.QUESTION and got.by == PG.BY_FALLBACK      # no model: it asks whether 5 mm is good
    got = asyncio.run(PG.read("can you do 1 mm on the bore?", ask_fn=Stub(RuntimeError("down"))))
    assert got.reading == PT.NOTE and got.by == PG.BY_FALLBACK          # a request in question form stays one
    stub = Stub(RuntimeError("never asked"))
    assert asyncio.run(PG.read("5 mm nominal element size", ask_fn=stub)).reading == PT.NOTE and stub.sent == []


def test_a_question_about_the_plan_is_asked_of_the_model():
    got = asyncio.run(PG.read("why did you pick that engine", ask_fn=Stub("question")))
    assert got.reading == PT.INTAKE and PG.label_of(got.raw) == "question"


# the plan step's replies through the writer

@pytest.fixture
def no_store(monkeypatch):
    from meshpipeline.application import fea_check
    monkeypatch.setattr(RW, "part_facts", lambda _sid: dict(PART))
    monkeypatch.setattr(fea_check, "planned_sizes", lambda _sid, facts=None: {
        "known": True, "coarsest_mm": 11.5, "finest_mm": 0.442, "finest_where": "the fillets",
        "elements": "about 360k elements"})
    monkeypatch.setattr(RW, "card_rows", lambda _s: [])
    monkeypatch.setattr(RW, "card_view", lambda _s: {"status": "none"})    # off the card's route
    monkeypatch.setattr(RW, "turn_spec", lambda _sid: None)       # no stored card: the run's own rule for a pick
    # (the plan given is the plan as it stands: whether it is current is tests/.../test_chat_llm12.py's)
    monkeypatch.setattr(PR, "cost_state", lambda _s, _v: PR.COST_CURRENT)
    # ...and the plan with the notes is the one they are costed for (CHAT-N8: a plan still being worked out is given
    # no figure - tests/.../test_chat_plan_while_notes_settle.py)
    from meshpipeline.application import mesh_lookup as ML
    monkeypatch.setattr(ML, "notes_state", lambda _sid, _session=None: ML.NOTES_CURRENT)


def _session(messages=CONVERSATION):
    return SimpleNamespace(id="s-1", messages=list(messages), user_notes=[NOTE], intake_gate={})


def test_off_topic_at_the_plan_step_gets_the_models_reply_not_a_route_question(no_store):
    stub = Stub("No idea about the weather from in here. Your plan's ready: add a size, or say go to start.")
    RW_ask, RW._ask = RW._ask, stub
    try:
        got = asyncio.run(PR._question_said(_session([*CONVERSATION[:3], {"role": "user", "content": "whats the "
                                                                           "weather"}]),
                                            "whats the weather", None, None, owner_id="u", chat=True))
    finally:
        RW._ask = RW_ask
    assert got["source"] == RW.SOURCE_MODEL and "weather" in got["text"]
    assert "CFD" not in got["text"] and "FEA" not in got["text"]
    body = json.loads(stub.sent[0][-1]["content"].split("\n", 1)[1])
    # CHAT-llm12: nothing was done with it, so the note is their message and the context - no did-list to read back
    assert "did_this_turn" not in body and "next_step" not in body and body["part"] == PART
    assert body["plan"]["coarsest_mm"] == 11.5


def test_small_talk_falls_back_to_one_plain_line(no_store):
    RW_ask, RW._ask = RW._ask, Stub(RuntimeError("down"))
    try:
        got = asyncio.run(PR._question_said(_session(), "lol", None, None, owner_id="u", chat=True))
    finally:
        RW._ask = RW_ask
    assert got["text"] == RW.CHAT_FALLBACK


def test_the_short_way_is_written_from_the_did_list_and_the_card(no_store, monkeypatch):
    card = [{"target": {"kind": "unplaced"}, "status": "applied", "quote": NOTE["text"]}]
    monkeypatch.setattr(RW, "card_rows", lambda _s: card)
    monkeypatch.setattr(RW, "card_view", lambda _s: {"status": "ready", "rows": card})
    stub = Stub("I've set 0.5 mm on those 5 faces.", "That's not set yet - I couldn't tell which faces you meant.")
    RW_ask, RW._ask = RW._ask, stub
    try:
        view = {"status": "done", "rows": PT.plain_face_rows(NOTE), "unsure": []}
        reply, source = asyncio.run(PR.requirement_said(_session(), NOTE, view, note_id="", owner_id="u"))
    finally:
        RW._ask = RW_ask
    body = json.loads(stub.sent[0][-1]["content"].split("\n", 1)[1])
    assert body["did_this_turn"][0]["status"] == RW.NOT_PLACED
    assert "nothing was set by this message" in stub.sent[1][-1]["content"]          # the miss named once
    assert source == RW.SOURCE_RETRY and reply.startswith("That's not set yet")


# during a run, and a change request

def test_a_message_during_a_run_is_answered_by_the_model_and_no_run_id_is_said():
    assert "{job_id}" not in M.STILL_RUNNING_REPLY and "job" not in M.STILL_RUNNING_REPLY.casefold()
    stub = Stub("Thanks - it's still meshing, so nothing can change in this run. Once it's done, ask me anything.")
    got = asyncio.run(RW.while_running(CONVERSATION, "how long left?", ask_fn=stub))
    assert got.startswith("Thanks")
    assert asyncio.run(RW.while_running(CONVERSATION, "hi", ask_fn=Stub(RuntimeError("x")))) == RW.RUNNING_FALLBACK


def test_a_change_requests_did_list():
    facts = {"message": {"words": "2 mm here", "faces_picked": ["Face 4"]},
             "what_happens": "a new run of the same part starts now, with their words as a requirement",
             "applied": [{"what": "what their words ask", "where": "Face 4", "place": "they marked it on the model"}],
             "marks_not_on_the_part": "one mark was not on the part"}
    did = CR.did_of(facts)
    assert [i["status"] for i in did] == [RW.SET, RW.KEPT, RW.NOT_POSSIBLE]
    # only claims about what the app did are checked; what a reply leaves unsaid is the model's call
    assert CR.own_check("2 mm on Face 4. Starting a new run now.", facts) == ""
    assert CR.own_check("2 mm on Face 4.", facts) == ""
    assert "the whole part is meshed again" in CR.own_check("2 mm on Face 4; everything else stays unchanged.", facts)
    assert "none does" in CR.own_check("Starting a new run now.", {**facts, "what_happens": "nothing starts: no mark"})


def test_the_first_plan_lead_is_the_models_own_words(no_store):
    lead = "A second-order tet mesh, about 11.5 mm over most of the part and 0.442 mm at the fillets."
    assert asyncio.run(RW.plan_lead(CONVERSATION, session_id="s-1", ask_fn=Stub(lead))) == lead
    asked = "About 11.5 mm over most of it, 0.442 mm at the fillets. Is this for a static stress run?"
    assert asyncio.run(RW.plan_lead(CONVERSATION, session_id="s-1", ask_fn=Stub(asked))) == asked
    assert asyncio.run(RW.plan_lead(CONVERSATION, session_id="s-1", ask_fn=Stub(RuntimeError("x")))) == ""


def test_the_intake_is_told_where_things_stand_while_the_plan_stands(monkeypatch):
    from meshpipeline.agents.intake import approval as ap
    monkeypatch.setattr(ap, "is_live", lambda a: bool(a))
    block = RW.intake_next_step_block({"intake_gate": {"approval": {"status": "awaiting"}}})
    assert "plan is on the card" in block and "adds nothing after your reply" in block and "steer" not in block
    assert RW.intake_next_step_block({"intake_gate": {}, "messages": [{"role": "user", "content": "FEA"}]}) == ""


# the before-cases from dev (2026-12-11 transcripts)

def test_before_a_route_the_intake_answers_first_and_asks_no_route_question(monkeypatch):
    from meshpipeline.agents.intake import approval as ap
    monkeypatch.setattr(ap, "is_live", lambda a: False)
    block = RW.intake_next_step_block({"intake_gate": {}, "messages": [{"role": "user", "content": "lol fair enough"}]},
                                      PART)
    assert "no analysis is chosen yet" in block and "asks what the mesh is for only when they ask to start" in block
    assert '"typical_wall_mm": 3.0' in block                       # "what can you tell me about this part?"
    assert "Do not" not in block and "steer" not in block           # context, not instructions


def test_a_general_meshing_question_never_picks_the_route():
    from meshpipeline.application import purpose_map as pm
    asked = [{"role": "user", "content": "how does a tet mesh differ from a hex mesh?"}]
    assert not pm.reading_for(asked).settled
    assert not pm.reading_for([*asked, {"role": "user", "content": "thanks"}]).settled    # nor on a later turn
    assert pm.reading_for([{"role": "user", "content": "can you make a hex mesh of this?"}]).settled
    assert pm.reading_for([{"role": "user", "content": "FEA"}]).settled


def test_a_question_or_our_advice_is_never_said_as_their_ask():
    view = {"status": "done", "rows": [
        {"quote": "what would you recommend around the bolt holes for a stress analysis?", "size": "finer"},
        {"quote": "is 5 mm a sensible element size for this part?", "size": "5 mm"},
        {"quote": "can you do 1 mm on the bore?", "size": "1 mm"},
        {"quote": "2 mm on the flanges", "size": "2 mm"}]}
    assert [r["quote"] for r in RW.their_asks(view)["rows"]] == ["can you do 1 mm on the bore?", "2 mm on the flanges"]
    assert RW.their_asks(None) is None


def test_a_question_about_the_plan_reads_as_a_question_with_or_without_the_model():
    assert PG.asks_advice("why did you pick that engine")
    assert not PG.asks_advice("use cfMesh instead")


def test_words_while_the_part_is_drawn_get_a_real_answer_under_the_drawing_mark():
    from meshpipeline.application.geometry_hold import DRAWING_MARK, WAIT_REPLY
    assert M._words_owed_an_answer("hello?") and M._words_owed_an_answer("what's a y+?")
    assert not M._words_owed_an_answer("ok") and not M._words_owed_an_answer("")
    got = asyncio.run(RW.while_checking(CONVERSATION[:1], "hello?", fallback=WAIT_REPLY,
                                        ask_fn=Stub("Hi. Your part is still being checked; confirm it on the right.")))
    assert got.startswith(DRAWING_MARK + " Hi.")
    assert asyncio.run(RW.while_checking([], "hello?", fallback=WAIT_REPLY,
                                         ask_fn=Stub(RuntimeError("x")))) == WAIT_REPLY


def test_the_run_reply_gets_the_runs_real_state():
    from datetime import UTC, datetime, timedelta
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    job = SimpleNamespace(status=SimpleNamespace(value="running"), started_at=now - timedelta(minutes=7),
                          created_at=now - timedelta(minutes=9), current_attempt=1)
    assert RW.run_facts(job, now=now) == {"state": "being made", "minutes_so_far": 7}
    assert RW.run_facts(None) == {}
    stub = Stub("It's been going 7 minutes - nothing in it can change now; ask me once it's done.")
    assert asyncio.run(RW.while_running([], "how long?", ask_fn=stub, run=RW.run_facts(job, now=now))).startswith("It")
    assert json.loads(stub.sent[0][-1]["content"].split("\n", 1)[1])["facts"]["the_run"]["minutes_so_far"] == 7


def test_the_chat_role_is_the_intakes_unless_set(monkeypatch):
    from meshpipeline.agents.intake import settings as icfg
    assert icfg.chat_route() is icfg.INTAKE_ROUTE
    monkeypatch.setattr(icfg, "CHAT_MODEL", "a-stronger-model")
    r = icfg.chat_route()
    assert r.primary.model == "a-stronger-model" and r.primary.provider == icfg.INTAKE_ROUTE.primary.provider
    assert r.primary.circuit_group == "chat" and r.role == icfg.INTAKE_ROUTE.role


def test_a_router_with_no_chat_role_asks_the_intakes(monkeypatch):
    from meshpipeline.contracts import model_inference as MI

    class OnlyIntake:
        async def call_intake_model(self, *, messages, job_id="", user_id="", name="", tools=None):
            return SimpleNamespace(ok=True, assistant_text=f"intake:{name}", failure_marker="")
    monkeypatch.setattr(MI, "_router", OnlyIntake())
    got = asyncio.run(MI.call_chat_model([{"role": "user", "content": "hi"}]))
    assert got.assistant_text == "intake:ChatReply"


# the card's own account of a message (engines/promises.turn_outcome, merged from integ)

def test_the_did_list_is_built_on_the_cards_account_of_the_message():
    from meshpipeline.engines import promises as PK
    entries = [{"asked": "1 mm elements", "where": "Face 31", "status": PK.SET, "why": "", "quote": "1 mm here"},
               {"asked": "finer on the fillets", "where": "a place not found yet", "status": PK.WAITING, "why": "",
                "quote": "finer on the fillets"},
               {"asked": "0.001 mm everywhere", "where": "the whole model", "status": PK.SET_DIFFERENTLY,
                "why": "the smallest size this mesher can make is 0.05 mm", "quote": "0.001 mm everywhere"},
               {"asked": "1 mm on the threads", "where": "a place not found yet", "status": PK.NOT_PLACED,
                "why": "the part has no threads", "quote": "1 mm on the threads"}]
    did = RW.did_from_turn(entries)
    assert [i["status"] for i in did] == [RW.SET, RW.WAITING, RW.SET_DIFFERENTLY, RW.NOT_PLACED]
    assert "one click" in did[1]["why"]
    plain = RW.plain_of(did)
    assert "1 mm elements: set on Face 31." in plain and "the part has no threads" in plain
    assert "0.05 mm" in plain and "not set yet" in plain
    b = RW.brief(words="1 mm here and finer on the fillets", stage="plan", did=did)
    assert b["nothing_was_set"] is False
    assert RW.check("1 mm is set on Face 31. The finest this mesher goes is 0.05 mm, so that is what the whole part "
                    "gets. The fillets and threads are not set yet: click them on the model and send it again.",
                    b) == ""
    assert "is said as set" in RW.check("I've set 0.001 mm everywhere.", b)


def test_a_typed_size_with_a_pick_is_set_by_the_runs_own_rule_before_the_card_reads_it():
    from meshpipeline.engines import promises as PK
    got = RW.did_from_turn(PK.turn_outcome(NOTE, None))
    assert [i["status"] for i in got] == [RW.SET] and "0.5 mm" in got[0]["what"]
