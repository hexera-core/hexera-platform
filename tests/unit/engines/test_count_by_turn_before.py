# Responsibility: Verify NOTE-60 - a short count read with the turn before it (dev, 11 Dec, the yacht: we proposed
# "about 800,000 elements", he answered "okay, so tagret 800 cells"; the run read 800 cells alone, dropped it as no mesh
# size and meshed his earlier 400k while the chat had told him 800k was kept). The counts our message named ride beside
# the note (never in its words), and the count reader takes the short figure as the count just named - and only then.
# Boundaries: pure - the notes' capture and rendering, and the requirement check on a given reading; no model call.
from __future__ import annotations

import json

from meshpipeline.contracts import user_notes as U
from meshpipeline.engines import mesh_requirements as MR

PROPOSED = ("I'd suggest increasing the initial target to **about 800,000 elements**. 400k: faster. "
            "1.2-1.5 million: preferable. I would use **800k as the first mesh**.")
CHAT = [{"role": "assistant", "content": "Here's the plan. Tell me any mesh requirements here."},
        {"role": "user", "content": "400k cells"},
        {"role": "assistant", "content": "I'll use a 400k-element target."},
        {"role": "user", "content": "okay so shud we up the count? what do u suggest"},
        {"role": "assistant", "content": PROPOSED},
        {"role": "user", "content": "okay,  so tagret 800 cells"}]


def _notes() -> list[dict]:
    notes, _ = U.capture(CHAT, ["400k cells", "okay,  so tagret 800 cells"], kind_of=lambda t: "ask")
    return notes


def _check(rows: list[dict]) -> tuple[dict, list[str]]:
    answer = {"stated_unit": "none", "sizes": [], "element_kind": [], "limits": [], "other": [], "counts": rows}
    req, dropped, _ = MR.check(json.dumps(answer), U.render(_notes()))
    return req, dropped


def test_the_counts_our_message_named_ride_beside_the_note():
    notes = _notes()
    last = notes[-1]
    assert last["text"] == "okay,  so tagret 800 cells" and last["counts_before"] == [800000.0]
    assert notes[0].get("counts_before") is None          # "Here's the plan" named no count
    shown = U.render(notes)
    assert U.COUNTS_BEFORE_MARK + "800,000]" in shown
    # kept through a store and a merge; never in the words
    assert U.merge(notes, [])[-1]["counts_before"] == [800000.0] and "800,000" not in last["text"]


def test_a_short_count_is_the_count_just_named():
    for value in (800, 800000):            # the reader may give the figure as written or as meant
        req, dropped = _check([{"what": "target", "value": 400000, "quote": "400k cells"},
                               {"what": "target", "value": value, "quote": "okay,  so tagret 800 cells"}])
        assert req["cells"]["target"] == 800000.0, value
        assert not any("not a mesh size" in d for d in dropped)


def test_without_the_turn_before_it_is_told_as_before():
    notes = [U.make("target 800 cells", source="chat", turn=1)]
    answer = {"stated_unit": "none", "sizes": [], "element_kind": [], "limits": [], "other": [],
              "counts": [{"what": "target", "value": 800, "quote": "target 800 cells"}]}
    req, dropped, _ = MR.check(json.dumps(answer), U.render(notes))
    assert req["cells"]["target"] is None and any("not a mesh size anyone means" in d for d in dropped)
    # a figure that is no thousandth of what we named is not read by it
    assert MR.read_by_turn_before(700, "target 700 cells", [800000.0]) is None
    assert MR.read_by_turn_before(800, "target 800 cells", []) is None
    assert MR.read_by_turn_before(2, "2 cells", [2000000.0]) == 2000000.0


def test_counts_are_read_from_our_words():
    assert U.counts_said(PROPOSED) == [800000.0]
    assert U.counts_said("a 400k-element target, about 1.2 million cells, 50 cells") == [400000.0, 1200000.0]


def test_the_run_and_the_checklist_take_the_count_meant():
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.engines import fea_driver

    notes = _notes()
    state = {"user_notes": notes}
    # the solid run's own reading (the count the chat said is the count the run plans)
    assert fea_driver.typed_count(state)["elements"] == 800000
    assert PT.count_rows(notes[-1], flow=False)[0]["count"]["value"] == 800000
    sec = MR.with_typed_count(None, state)
    assert sec["requirements"]["cells"]["target"] == 800000
    # with no count named before it, "800 cells" is still no count
    assert PT.count_asks("okay, so tagret 800 cells") == []
    assert PT.count_asks("okay, so tagret 800 cells", [400000.0]) == []
