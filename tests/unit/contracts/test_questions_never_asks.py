# Responsibility: Verify NOTE-53 - a question or small talk is never kept as a mesh ask, by any reader of the user's
# words (the notes, the model reading of the "Your model" card, its word rules), and the asks said after a run reach
# the next one. Dev, 11 Dec, fault 8: "how does a tet mesh differ from a hex mesh?" was kept as a note and read as
# "mesh part 1 as a hex solid" (the run went down the hex route and ignored "use 2 mm on the whole part"); the
# revision "make it finer around the bolt holes" typed after the delivery reached no note, and the second run made
# the same mesh.
# Boundaries: pure - the model is stood in for (a fake answer, or none: the code's reading); no store, no network.
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import message as msg
from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.agents.intake.flow import route_answer_asks_more, route_question
from meshpipeline.contracts import model_spec as MS
from meshpipeline.contracts import said_kind as SK
from meshpipeline.contracts import user_notes as un

#: the coordinator's sentences, none of which sets anything
NOT_ASKS = ["lol fair enough", "what can you tell me about this part?", "how does a tet mesh differ from a hex mesh?",
            "is this more of a CFD part or an FEA part, would you say?",
            "is 5 mm a sensible element size for this part?", "lol", "what's the weather like?",
            "roughly how many elements will that be?", "why did you pick that engine?", "would hex be better here?",
            "can you do 1 mm?", "what happens if I use 2 mm?"]
#: and these must set
ASKS = ["use hex", "1 mm please", "use 2 mm on the whole part"]

ROUTE_Q = ("What should this mesh support: fluid flowing through or around the part (CFD), or the part's own "
           "strength, stress, or vibration (FEA)?")
FACTS = {"bodies": [{"id": "Part_1", "name": "", "size_mm": [76.0, 74.5, 42.5], "thickness_mm": 9.94,
                     "holes": [{"id": "Feature_3", "name": "5 holes, 11 mm across", "count": 5, "diameter_mm": 11.0}]}],
         "neighbours": [], "up": "z"}


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    """No model in a unit test: every reading the model would make is the code's (a failed call)."""
    async def fails(*_a, **_k):
        raise RuntimeError("no model here")
    monkeypatch.setattr(SK, "_ask_model", fails)
    SK._KNOWN.clear()
    yield
    SK._KNOWN.clear()


# #
# the reading itself
# #

@pytest.mark.parametrize("text", NOT_ASKS)
def test_the_code_never_reads_a_question_or_small_talk_as_an_ask(text):
    assert SK.by_code(text) in (SK.QUESTION, SK.CHAT), text


@pytest.mark.parametrize("text", ASKS)
def test_the_code_reads_an_ask_as_one(text):
    assert SK.by_code(text) == SK.ASK, text


def test_small_talk_is_chat_and_a_mesh_question_a_question():
    assert SK.by_code("lol") == SK.CHAT and SK.by_code("what's the weather like?") == SK.CHAT
    assert SK.by_code("is 5 mm a sensible element size for this part?") == SK.QUESTION


def test_a_message_that_also_asks_for_something_is_an_ask():
    assert SK.by_code("is 5 mm ok? if so use it everywhere") == SK.ASK
    assert SK.by_code("could you use 2 mm on the bore please") == SK.ASK


def test_the_model_reading_is_taken_and_remembered():
    async def model(messages):
        body = json.loads(messages[-1]["content"])
        assert [m["they_said"] for m in body["messages"]] == ["can you make it finer?", "lol"]
        return json.dumps({"kinds": ["ask", "chat"]})

    got = asyncio.run(SK.read(["can you make it finer?", "lol"], ask_fn=model))
    assert got == ["ask", "chat"]
    assert SK.of("can you make it finer?") == SK.ASK            # remembered: the code alone would say question
    assert SK.by_code("can you make it finer?") == SK.QUESTION


def test_no_model_answer_means_the_code_reads_it():
    async def nonsense(_messages):
        return "sure!"
    assert asyncio.run(SK.read(NOT_ASKS + ASKS, ask_fn=nonsense)) == [SK.by_code(t) for t in NOT_ASKS + ASKS]
    assert all(k != SK.ASK for k in asyncio.run(SK.read(NOT_ASKS)))   # the stood-in call fails: the code reads


# #
# the notes
# #

def _talk(*user_lines, first_q=ROUTE_Q):
    out = [{"role": "assistant", "content": "Got your part. Say what you need."}]
    for i, line in enumerate(user_lines):
        out.append({"role": "user", "content": line})
        out.append({"role": "assistant", "content": first_q if i == 0 else "Noted."})
    return out


@pytest.mark.parametrize("text", NOT_ASKS)
def test_a_question_after_the_route_question_is_never_a_note(text):
    """NOTE-29 keeps a route answer that asks something of the mesh - never a question about meshes."""
    notes, _ = un.capture(_talk("lol fair enough", text, "FEA please, static stress"), (text,), consumer="intake",
                          route_question=route_question, asks_more=route_answer_asks_more)
    assert text not in [n["text"] for n in notes], notes


@pytest.mark.parametrize("text", NOT_ASKS)
def test_a_question_typed_first_or_quoted_is_never_a_note(text):
    notes, _ = un.capture([{"role": "user", "content": text}], (text,), consumer="intake",
                          route_question=route_question, asks_more=route_answer_asks_more)
    assert notes == []


@pytest.mark.parametrize("text", ASKS)
def test_an_ask_is_still_kept(text):
    notes, _ = un.capture(_talk("lol fair enough", text), (text,), consumer="intake",
                          route_question=route_question, asks_more=route_answer_asks_more)
    assert [n["text"] for n in notes] == [text]


def test_the_model_reading_given_to_capture_decides():
    text = "can you make it finer?"
    keep, _ = un.capture([{"role": "user", "content": text}], (text,), kind_of=lambda _t: SK.ASK)
    drop, _ = un.capture([{"role": "user", "content": text}], (text,), kind_of=lambda _t: SK.QUESTION)
    assert [n["text"] for n in keep] == [text] and drop == []


def test_a_question_with_a_document_keeps_the_document():
    m = {"role": "user", "content": "what do you make of this spec?",
         "attachments": [{"id": "a1", "name": "spec.pdf", "text": "Load 5 kN on the bolt holes."}]}
    notes, _ = un.capture([m], ())
    assert len(notes) == 1 and notes[0]["attachments"]


# #
# the "Your model" card's reading
# #

LOG = logging.getLogger("test")

THE_TALK = ["lol fair enough", "what can you tell me about this part?", "how does a tet mesh differ from a hex mesh?",
            "is this more of a CFD part or an FEA part, would you say?", "FEA please, static stress",
            "is 5 mm a sensible element size for this part?", "lol", "what's the weather like?",
            "roughly how many elements will that be?", "why did you pick that engine?", "use 2 mm on the whole part"]


def test_the_word_rules_set_no_hex_from_a_question():
    """The fault itself: NOTE-spec15 read "hex mesh" in the question as the part's treatment."""
    spec = R.read_sync([{"text": t} for t in THE_TALK], FACTS, use_model=False)
    assert MS.treatments(spec) == {}
    assert (spec.get("options") or {}).get("global_size_mm") == 2.0


def _model_rows(rows):
    async def ask(_messages):
        return json.dumps({"rows": rows, "question": ""})
    return ask


def _row(quote, point, sets, kind="model", ids=(), status="applied"):
    return {"about": {"kind": kind, "ids": list(ids), "name": ""}, "point": point, "weight": "stated", "quote": quote,
            "source": THE_TALK.index(quote) if quote in THE_TALK else 0, "status": status, "why": "", "set": sets}


def test_a_row_the_model_made_from_a_question_is_dropped():
    rows = [_row("how does a tet mesh differ from a hex mesh?", "Mesh part 1 as a hex solid",
                 [{"path": "bodies.Part_1.treatment", "value": "solid_hex"}], kind="part", ids=["Part_1"]),
            _row("roughly how many elements will that be?", "Estimate how many elements", [], kind="general",
                 status="noted"),
            _row("use 2 mm on the whole part", "Use 2 mm elements throughout",
                 [{"path": "options.global_size_mm", "value": 2.0}])]
    spec = R.read_sync([{"text": t} for t in THE_TALK], FACTS, ask_fn=_model_rows(rows))
    assert MS.treatments(spec) == {}
    assert [r["quote"] for r in spec["brief"]] == ["use 2 mm on the whole part"]
    assert spec["options"]["global_size_mm"] == 2.0


def test_the_model_is_told_which_items_ask_nothing():
    seen = {}

    async def ask(messages):
        seen["input"] = json.loads(messages[-1]["content"])["INPUT"]
        return json.dumps({"rows": [], "question": ""})

    R.read_sync([{"text": t} for t in THE_TALK], FACTS, ask_fn=ask)
    marked = {w["text"] for w in seen["input"] if w.get("asks_nothing")}
    assert marked == set(THE_TALK) - {"FEA please, static stress", "use 2 mm on the whole part"}


def test_in_a_mixed_message_only_the_ask_sets():
    text = "is 5 mm ok? if so use 3 mm everywhere"
    rows = [_row("is 5 mm ok?", "Use 5 mm elements", [{"path": "options.global_size_mm", "value": 5.0}]),
            _row("if so use 3 mm everywhere", "Use 3 mm elements", [{"path": "options.global_size_mm", "value": 3.0}])]
    rows[0]["source"] = rows[1]["source"] = 0
    spec = R.read_sync([{"text": text}], FACTS, ask_fn=_model_rows(rows))
    assert [r["quote"] for r in spec["brief"]] == ["if so use 3 mm everywhere"]
    assert spec["options"]["global_size_mm"] == 3.0


# #
# the asks said after a run reach the next one
# #

AFTER = ["how is it going?", "what's the weather like?", "how did it come out?", "where is the mesh worst?",
         "did you manage to keep 2 mm on the whole part?",
         "make it finer around the bolt holes, about half the size there", "go"]


def _fault8_messages():
    out = [{"role": "user", "content": t} for t in THE_TALK]
    out.append({"role": "user", "content": "Proceed", "job_id": "2fa8d6d9"})
    for t in AFTER:
        out.append({"role": "user", "content": t})
        out.append({"role": "assistant", "content": "Should I read that as about 1 mm around the bolt holes?"
                    if t.startswith("make it") else "Here's the plan."})
    out.append({"role": "user", "content": "go"})
    return out


def test_the_words_since_the_last_run_are_found():
    since = msg.asks_since_run(_fault8_messages())
    texts = [m["content"] for _t, m in since]
    assert "go" not in texts and "Proceed" not in texts and "use 2 mm on the whole part" not in texts
    assert texts == AFTER[:-1]
    assert since[-1][0] == len(THE_TALK) + 1 + len(AFTER) - 1     # the note's turn counts the user's own messages


def test_no_run_yet_means_nothing_found():
    assert msg.asks_since_run([{"role": "user", "content": t} for t in THE_TALK] + [{"role": "user", "content": "go"}]
                              ) == []


class _Repo:
    def __init__(self):
        self.kept = []

    async def set_user_notes(self, _db, _sid, notes):
        self.kept.extend(notes)


def _inbound():
    return SimpleNamespace(session_id="s1", owner_id="u1", content="go")


def test_at_go_the_revision_is_kept_and_the_questions_are_not():
    repo = _Repo()
    locked = SimpleNamespace(user_notes=[un.make("use 2 mm on the whole part", source=un.SOURCE_CHAT, turn=11)])
    got = asyncio.run(msg.keep_asks_since_run(_inbound(), None, locked=locked, messages=_fault8_messages(),
                                              session_repo=repo, logger=LOG))
    assert [n["text"] for n in got] == ["make it finer around the bolt holes, about half the size there"]
    assert repo.kept == got and got[0]["source"] == un.SOURCE_CHAT


def test_an_ask_already_a_note_is_not_kept_twice():
    messages = _fault8_messages()
    turn = msg.asks_since_run(messages)[-1][0]
    locked = SimpleNamespace(user_notes=[un.make(AFTER[5], source=un.SOURCE_CHAT, turn=turn)])
    repo = _Repo()
    assert asyncio.run(msg.keep_asks_since_run(_inbound(), None, locked=locked, messages=messages,
                                               session_repo=repo, logger=LOG)) == []
    assert repo.kept == []
