# Responsibility: Verify CHAT-llm11: the stage's stored record never reaches the user through the chat - the writer
# sees it only as fields (part.part_check), a reply quoting it is sent back once and never said, and the intake
# loop's answer leaves such a paragraph out; a model whose parts the user set differently (one solid, the rest
# shells) is given part by part (part.each_part) and the declaration says the mix; the plan in the note is the plan as
# it stands with the requirements so far, never the check's first plan once a requirement moved it.
from __future__ import annotations

import asyncio
import json

from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import geometry_confirmation as GC
from meshpipeline.application import shell_check as SC

DECL = ("GEOMETRY CHECK (confirmed by the user): a solid part for structural analysis (FEA) (Bottom_Plate), input_kind "
        "solid-body: 6 bodies. An assembly of Block and 5 plates, meshed together as one shell model (each part's "
        "mid-surface; a part with no plate in it kept solid). Parts connected: bonded (welded or glued) - one mesh. "
        "Meshed as: a shell - the mid-surface with plate elements. You asked for a shell mesh. Part size: 200 x 120 x "
        "40 mm. Clean check: the geometry is clean.")
CONV = [{"role": "user", "content": "I want this to be solid, everything else a shell"},
        {"role": "assistant", "content": DECL},
        {"role": "user", "content": "how will the parts be meshed?"}]
MIX = {"each_part": [{"part": "Block", "meshed_as": "a solid (tetrahedra)"},
                     {"part": "Bottom_Plate", "meshed_as": "a shell (mid-surface, plate elements)"}],
       "from": "the user's model for the run"}


def test_the_record_is_never_in_the_writers_history_and_its_facts_are_fields():
    hist = RW._history(CONV)
    assert all("GEOMETRY CHECK" not in m["content"] and "input_kind" not in m["content"] for m in hist)
    assert hist[-1] == {"role": "user", "content": "(confirmed the part on the part check - what it settled is in the "
                                                   "note: part.part_check)"}
    got = RW.part_check_of(CONV, MIX)
    assert got["for"] == "structural analysis (FEA)" and got["bodies"] == 6
    assert got["parts_joined"].startswith("bonded") and got["size"] == "200 x 120 x 40 mm"
    assert got["meshed_as"] == "each part as the user set it (each_part)"    # never "a shell" over the mix
    assert RW.part_check_of(CONV)["meshed_as"] == "a shell (mid-surface, plate elements)"
    assert RW.part_check_of(CONV[:1]) is None


def test_the_note_carries_each_part_and_the_reply_says_it_in_its_own_words(monkeypatch):
    monkeypatch.setattr(RW, "parts_as_set", lambda sid: MIX)
    monkeypatch.setattr(RW, "part_views", lambda *a, **k: [])
    sent = []

    async def ask(messages, **_kw):
        sent.append(messages)
        return "The Block is meshed as a solid in tetrahedra and the five plates as shells, bonded where they meet."
    b = RW.brief(words="how will the parts be meshed?", stage="plan", did=[RW.item("a question", RW.NOTHING)])
    got = asyncio.run(RW.write(b, conversation=CONV, fallback="PLAIN", session_id="s-1", ask_fn=ask))
    assert got["source"] == RW.SOURCE_MODEL
    note = json.loads(sent[0][-1]["content"].split("\n", 1)[1])
    assert note["part"]["each_part"] == MIX and note["part"]["part_check"]["for"] == "structural analysis (FEA)"
    assert "GEOMETRY CHECK" not in json.dumps(sent[0])


def test_a_reply_quoting_the_record_is_sent_back_and_never_said(monkeypatch):
    monkeypatch.setattr(RW, "parts_as_set", lambda sid: None)
    monkeypatch.setattr(RW, "part_views", lambda *a, **k: [])
    replies = iter([DECL, "Confirmed: six parts, bonded."])
    asks = []

    async def ask(messages, **_kw):
        asks.append(messages)
        return next(replies)
    b = RW.brief(words="what did I confirm?", stage="plan", did=[RW.item("a question", RW.NOTHING)])
    got = asyncio.run(RW.write(b, conversation=CONV, fallback="PLAIN", session_id="s-1", ask_fn=ask))
    assert got["text"] == "Confirmed: six parts, bonded." and "internal record" in asks[1][-1]["content"]
    # still quoting it after the one ask: the plain sentence, never the record
    replies2 = iter([DECL, DECL])

    async def ask2(messages, **_kw):
        return next(replies2)
    got = asyncio.run(RW.write(b, conversation=CONV, fallback="PLAIN", session_id="s-1", ask_fn=ask2))
    assert got["text"] == "PLAIN" and got["source"] == RW.SOURCE_FALLBACK


def test_the_intake_answer_leaves_a_quoting_paragraph_out():
    text = f"Here is what you confirmed:\n\n{DECL}\n\nThe Block stays solid; the plates are shells."
    assert RW.without_internal(text) == "Here is what you confirmed:\n\nThe Block stays solid; the plates are shells."
    assert RW.leaks("The plates are shells.") == ""
    assert RW.leaks("a solid-body") and RW.leaks("input_kind")


def test_the_declaration_says_the_mix_part_by_part():
    line = SC.mix_declaration_words("Shell: 5 parts; solid: Block")
    assert "each part as the user set it - Shell: 5 parts; solid: Block" in line and "You asked for" not in line
    assert SC.mix_declaration_words("") == ""

    class Body:
        part, bodies, parts_summary, fea_connection, fea_mesh_as = "Bottom_Plate", 6, "Block and 5 plates", "bonded", "shell"
        fea_mix_summary, mesh_as_summary = "Shell: 5 parts; solid: Block", line
    said = GC.fea_confirmation_message(Body())
    assert "one shell model" not in said and "each part as the user set it (Shell: 5 parts; solid: Block)" in said


def test_the_plan_is_the_plan_as_it_stands_now():
    view = {"cost": {"before": {"elements": 360000},
                     "after": {"elements": 1450000, "plan": {"base_mm": 2.0, "element": "10-node tetrahedra",
                                                             "from_you": ["sizes"]}}}}
    first = {"coarsest_mm": 11.5, "elements": "about 360k", "known": True}
    got = RW.plan_now(view, first, set_now=True)
    assert got["elements"] == 1450000 and got["size_mm"] == 2.0 and got["elements_before_this_message"] == 360000
    assert 11.5 not in got.values()                      # never the stale card
    # set now, the new plan not worked out yet: the first plan only as what it was before
    got = RW.plan_now({}, first, set_now=True)
    assert got["before_this_message"]["coarsest_mm"] == 11.5 and "being worked out" in got["with_this_message"]
    # nothing set: the plan as it is
    assert RW.plan_now(None, first)["coarsest_mm"] == 11.5
