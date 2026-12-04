# Responsibility: Verify NOTE-xx at the plan step: the same ask phrased many ways gets replies that never contradict -
#       the reply and the count line after it carry the numbers the plan holds, a count is answered with the plan's own
#       count met or not, a count that cannot be met says why before the run, "finer" on the whole part beside a count is
#       the count's, and "finer at the edges" is said at the edges with no guess.
# Boundaries: pure over views and costs given as data (the checklist's rows as the reading makes them); no model, no
#       planner.
from __future__ import annotations

import re

import pytest

from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import plan_talk as PT
from meshpipeline.application import part_matches as PM
from meshpipeline.contracts import user_notes as UN


def _notes(text):
    return UN.clean([UN.make(text, source=UN.SOURCE_CHAT, turn=1)])


def _row(nid, text, kind):
    """A row of the parts reading for these words: a finer place, the whole part, or the edges."""
    base = {"note": nid, "quote": text, "words": text[:60], "parts": ["Part_1"]}
    if kind == "edges":
        return {**base, "size": "finer", "parts_text": "the edges", "edges": True}
    if kind in ("finer", "coarser"):
        return {**base, "size": kind, "parts_text": "the whole part"}
    if kind == "size":
        return {**base, "size": "2 mm", "parts_text": "the whole part"}
    return None


def _cost(before, after, target=None, bigger=False):
    a = {"elements": after, "standard": not bigger}
    if target:
        a["target"] = target
    return {"rule": "NOTE-26", "before": {"elements": before, "standard": True}, "after": a,
            "factor": round(after / before, 2), "bigger_machine": bigger}


def _said(text, kind, cost):
    notes = _notes(text)
    nid = str(UN.own_notes(notes)[-1]["id"])
    rows = [r for r in [_row(nid, text, kind)] if r]
    view = PM.with_counts({"status": "done", "rows": rows, "unsure": []}, notes, flow=False)
    if cost:
        view = PM.with_cost(view, cost)
    note = notes[-1]
    reply = PT.reply_for(note, view, note_id=nid)
    mine = PT.mine(note, view, note_id=nid)[0]
    c = PT.cost_mine(view, mine)
    typed = next((str(r["count"]["typed"]) for r in mine if r.get("count")), "")
    line = PT.cost_line(c, asked_typed=typed) if c else ""
    facts = PR.facts(note, view, note_id=nid)
    return reply, line, facts


def _numbers(s):
    return re.findall(r"\d[\d,.]*\s*(?:k|million)?", s)


HIT = {"asked": 500_000, "mode": "about", "hit": True}
#: (words, the parts reading's row kind, the plan's cost, the reply must say, the count line must say, must not say)
TABLE = [
    ("about 500k elements", None, _cost(57_000, 489_000, HIT), "I'll aim for about 500k elements.",
     "The plan comes to about 0.5 million elements.", ["from about"]),
    ("500,000 elements please", None, _cost(57_000, 489_000, HIT), "about 500,000 elements",
     "The plan comes to about 0.5 million elements.", []),
    ("half a million cells", None, _cost(57_000, 489_000, HIT), "about 0.5 million elements",
     "The plan comes to about 0.5 million elements.", []),
    ("around 500k cells for this", None, _cost(57_000, 489_000, HIT), "about 500k elements",
     "The plan comes to about 0.5 million elements.", []),
    ("I want the mesh to be fine around all the edges, around 500k cells for this", "edges",
     _cost(57_000, 497_000, HIT), "I've set a finer mesh at the edges. I'll aim for about 500k elements in total.",
     "The plan comes to about 0.5 million elements.", ["whole part", "guess", "30,000"]),
    ("make the mesh fine, like aim for about 300k cells", "finer",
     _cost(57_000, 298_000, {**HIT, "asked": 300_000}), "I'll aim for about 300k elements. The count sets how fine",
     "The plan comes to about 0.3 million elements.", ["finer mesh on the whole part"]),
    ("make it coarser, under 20k elements", "coarser", _cost(57_000, 19_000, {"asked": 20_000, "mode": "at_most"}),
     "I'll keep it under 20k elements.", "The plan comes to about 19,000 elements.", ["coarser mesh on the whole"]),
    ("finer at the edges", "edges", _cost(57_000, 80_000), "I've set a finer mesh at the edges.",
     "That takes it from about 57,000 to about 80,000 elements.", ["guess", "whole part"]),
    ("make it finer", "finer", _cost(57_000, 300_000), "I've set a finer mesh on the whole part.",
     "That takes it from about 57,000 to about 0.3 million elements.", []),
    ("2 mm elements and about 300k elements", "size",
     _cost(57_000, 69_700, {"asked": 300_000, "mode": "about", "sizes_first": True, "sizes_mm": [2.0, 2.0]}),
     "If that can't hold with the sizes you typed, your sizes win", "not the 300k you asked for: you asked for "
     "elements at 2 mm, and your sizes come before the count.", []),
    ("about 300k elements", None,
     _cost(57_000, 69_700, {"asked": 300_000, "mode": "about", "sizes_first": True, "from_settings": True,
                            "sizes_words": "a shortest edge of 2.5 mm and a longest edge of 7.5 mm"}),
     "I'll aim for about 300k elements.", "The plan comes to about 70,000 elements, not the 300k you asked for: your "
     "saved meshing settings keep a shortest edge of 2.5 mm and a longest edge of 7.5 mm", []),
    ("about 5k elements", None, _cost(57_000, 21_000, {"asked": 5_000, "mode": "about", "lowest": True}),
     "I'll aim for about 5k elements.", "not the 5k you asked for: that is the fewest this part can have with every "
     "element still valid.", []),
    ("about 50 million elements", None,
     _cost(57_000, 9_000_000, {"asked": 50_000_000, "mode": "about", "machine": True}, bigger=True),
     "I'll aim for about 50 million elements.", "not the 50 million you asked for: that is the most the largest "
     "machine holds, and it needs a bigger machine.", []),
    ("at least 1 million elements", None, _cost(57_000, 1_050_000, {"asked": 1_000_000, "mode": "at_least"}),
     "I'll make it at least 1 million elements.", "The plan comes to about 1.1 million elements.", []),
]


@pytest.mark.parametrize("text,kind,cost,reply_has,line_has,never", TABLE)
def test_the_same_ask_any_way_gets_replies_that_agree(text, kind, cost, reply_has, line_has, never):
    reply, line, facts = _said(text, kind, cost)
    assert reply_has in reply
    assert line_has in line
    for w in never:
        assert w not in reply and w not in line
    # the count line never moves away from a typed count without saying why
    t = (cost.get("after") or {}).get("target")
    if t and not PT.count_reached(t, cost["after"]["elements"]):
        assert "not the" in line and ":" in line
    if t:
        assert "from about" not in line
    # what the model is handed holds the plain sentence, and nothing says "finer on the whole part" beside a count
    assert facts["plain_version_that_is_exactly_right"] == reply
    if facts.get("the_count_sets_how_fine"):
        assert PR.check("Okay, I've set a finer mesh on the whole part and I'll aim for about 300k elements.", facts)


def test_a_count_typed_is_always_answered_even_when_the_plan_barely_moves():
    """The 300k ask, 3 Dec: about 57,000 -> about 69,700 is under a quarter, so nothing was said - and the plan was
    nowhere near 300k."""
    _reply, line, _f = _said("make the mesh fine, like aim for about 300k cells", "finer",
                             _cost(57_000, 69_700, {"asked": 300_000, "mode": "about", "sizes_first": True,
                                                    "from_settings": True, "sizes_mm": [2.5, 12.5]}))
    assert line.startswith("The plan comes to about 70,000 elements, not the 300k you asked for: your saved meshing "
                           "settings keep every element between 2.5 and 12.5 mm")


def test_the_real_500k_session_before_and_after():
    """Before: "I've set a finer mesh on the whole part. I'll aim for about 500k elements." then "That takes it from
    about 57,000 to about 30,000 elements." - two bubbles that disagree."""
    reply, line, _f = _said("I want the mesh to be fine around all the edges, around 500k cells for this", "edges",
                            _cost(57_000, 497_000, HIT))
    assert reply == "I've set a finer mesh at the edges. I'll aim for about 500k elements in total."
    assert line == "The plan comes to about 0.5 million elements."


def test_holes_and_edges_with_a_count_says_both_places_and_the_count_in_total():
    """The second live case, 3 Dec (a public box part): "I want the mesh fine around all the holes and edges, about 200k
    elements" was said as "at 4 holes, 3 mm across and on the whole part ... I'll aim for about 200k elements." with no
    count line, planned with every zone locked, and built 778k."""
    text = "I want the mesh fine around all the holes and edges, about 200k elements"
    notes = _notes(text)
    nid = str(UN.own_notes(notes)[-1]["id"])
    holes = {"note": nid, "quote": "fine around all the holes", "words": "fine around all the holes", "size": "finer",
             "parts": ["Feature_1"], "parts_text": "4 holes, 3 mm across"}
    edges = {"note": nid, "quote": text, "words": text[:60], "size": "finer", "parts": ["Part_1"],
             "parts_text": "the edges", "edges": True}
    view = PM.with_counts({"status": "done", "rows": [holes, edges], "unsure": []}, notes, flow=False)
    view = PM.with_cost(view, _cost(60_000, 204_000, {"asked": 200_000, "mode": "about", "hit": True}))
    reply = PT.reply_for(notes[-1], view, note_id=nid)
    assert reply == ("I've set a finer mesh at 4 holes, 3 mm across and set a finer mesh at the edges. That's my guess "
                     "from your words; click it on the model if you meant another spot. I'll aim for about 200k "
                     "elements in total.")
    mine = PT.mine(notes[-1], view, note_id=nid)[0]
    assert PT.cost_line(PT.cost_mine(view, mine), asked_typed="200k") == "The plan comes to about 0.2 million elements."
