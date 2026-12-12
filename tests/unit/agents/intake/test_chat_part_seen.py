# Responsibility: Verify that the part's understanding from pictures (CHAT-llm9) reaches the chat - in the part facts
# every turn, with the part's renders on the turns they help and only when the route sees pictures - and that with no
# understanding the chat still answers from the numbers. Stubbed model and store.
from __future__ import annotations

import asyncio
import json

from meshpipeline.agents.intake import agent as A
from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import part_seen as PS

SEEN = {"summary": "a 90-degree pipe elbow with a bolted flange at each end",
        "features": ["two flanges, 4 bolt holes each", "walls about 3 mm"],
        "likely_use": ["internal flow", "static stress on the flanges"], "confidence": 0.8,
        "views_used": ["iso", "front", "side", "top"], "from": "pictures", "version": 1}
URL = "data:image/png;base64,AAAA"


class Stub:
    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    async def __call__(self, messages, *, job_id="", user_id=""):
        self.sent.append(messages)
        return self.answers.pop(0)


def _facts(monkeypatch, seen):
    from meshpipeline.application import model_spec
    monkeypatch.setattr(model_spec, "_facts", lambda _sid: {"bodies": [{"name": "elbow", "size_mm": [76, 74, 42]}]})
    monkeypatch.setattr(RW, "_check_facts", lambda _sid: {})
    monkeypatch.setattr(PS, "load", lambda _sid: dict(seen) if seen else None)


def test_the_understanding_is_in_the_part_facts_marked_as_from_pictures(monkeypatch):
    _facts(monkeypatch, SEEN)
    part = RW.part_facts("s-1")
    assert part["seen"]["summary"] == SEEN["summary"] and "not read from the CAD" in part["seen"]["how_it_was_got"]
    assert part["bodies"][0]["size_mm"] == [76, 74, 42]
    # the intake loop's system text carries it on every turn
    assert SEEN["summary"] in RW.intake_next_step_block({"intake_gate": {}, "messages": []}, part)
    # the writer's prompt says what part.seen is
    assert "part.seen" in RW.SYSTEM_PROMPT and "not read from the CAD" in RW.SYSTEM_PROMPT


def test_with_no_understanding_the_chat_still_answers_from_the_numbers(monkeypatch):
    _facts(monkeypatch, None)
    part = RW.part_facts("s-1")
    assert "seen" not in part and part["bodies"]
    b = RW.brief(words="what can you tell me about this part?", stage="before a route", part=part,
                 did=[RW.item("what can you tell me about this part?", RW.NOTHING)])
    got = asyncio.run(RW.write(b, fallback="PLAIN", ask_fn=Stub("One body, 76 x 74 x 42 mm.")))
    assert got["source"] == RW.SOURCE_MODEL


def test_the_renders_come_on_the_turns_they_help_and_only_with_vision(monkeypatch):
    monkeypatch.setattr(PS, "view_urls", lambda _sid, limit=PS.MAX_VIEWS: [URL, URL])
    convo = [{"role": "assistant", "content": "Got your part."}, {"role": "user", "content": "FEA"},
             {"role": "assistant", "content": "Here's the plan."}, {"role": "user", "content": "lol"}]
    monkeypatch.setattr(RW, "chat_sees_pictures", lambda: True)
    assert RW.part_views("s-1", "what does this part look like?", convo) == [URL, URL]
    assert RW.part_views("s-1", "lol", convo) == []                                  # the understanding alone
    assert RW.part_views("s-1", "hi", convo[:2]) == [URL, URL]                        # their first message
    monkeypatch.setattr(RW, "chat_sees_pictures", lambda: False)
    assert RW.part_views("s-1", "what is this?", convo) == []                         # no vision on the route
    # the writer sends them after the note
    monkeypatch.setattr(RW, "chat_sees_pictures", lambda: True)
    stub = Stub("Looks like a pipe elbow with two flanges.")
    b = RW.brief(words="what is this?", stage="plan", did=[RW.item("what is this?", RW.NOTHING)])
    asyncio.run(RW.write(b, conversation=convo, fallback="PLAIN", session_id="s-1", ask_fn=stub))
    last = stub.sent[0][-1]["content"]
    assert isinstance(last, list) and [p["type"] for p in last] == ["text", "image_url", "image_url"]
    assert json.loads(last[0]["text"].split("\n", 1)[1].rsplit("\n(Renders", 1)[0])["their_message"]["words"] == \
        "what is this?"


def test_the_intake_loop_places_the_renders_after_the_newest_words():
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "what can you tell me about this part?"}]
    out = A._with_part_views(msgs, [URL])
    assert out[1]["content"][0] == {"type": "text", "text": "what can you tell me about this part?"}
    assert out[1]["content"][-1] == {"type": "image_url", "image_url": {"url": URL}}
    assert msgs[1]["content"] == "what can you tell me about this part?"              # a new list
    assert A._with_part_views(msgs, []) is msgs
