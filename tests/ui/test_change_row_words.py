# Responsibility: Verify the words of a changed mesh's "Your change" rows and the Changes box in a real browser (VER-mark23 / VER-mark24): each sentence once, starting with a capital; the reason only when the line does not hold it; what to try when not done; what moved elsewhere; the spot's size said across, as its row says it; button words lowercase mid-line.
# Boundaries: the shipped ui/js/viewer/changes.js helpers only, evaluated in the page; no viewer, no network.
from __future__ import annotations

import json


def _call(live, fn: str, *args):
    return live.evaluate(f"""(async () => {{ const m = await import('/static/js/viewer/changes.js');
      return m.{fn}(...{json.dumps(list(args))}); }})()""")


def test_a_not_done_row_says_each_thing_once_with_a_capital_and_what_to_try(live):
    """c3, 10 Dec: "Not done. the face you picked: not changed - ... the face you picked: not changed - ..."."""
    said = "the face you picked kept its size: about 8 mm before, about 8 mm now"
    w = _call(live, "rowWords", {"status": "not_done", "said": said, "why_not": said,
                                 "try": 'You can try typing a size here, for example "16 mm on this face".'})
    assert w["main"] == ('Not done. The face you picked kept its size: about 8 mm before, about 8 mm now. '
                         'You can try typing a size here, for example "16 mm on this face".'), w
    assert w["main"].count("kept its size") == 1


def test_a_row_says_what_moved_elsewhere_as_measured(live):
    """c2, 10 Dec: the spot was finer but 61 % of the part's elements went, and nothing was said."""
    w = _call(live, "rowWords", {"status": "done", "said": "The spot you marked went from about 7.9 mm to about 2.1 mm.",
                                 "elsewhere": {"said": "Elsewhere: the mesh got coarser, 117,669 -> 45,787 elements.",
                                               "moved": True}})
    assert w["main"] == "The spot you marked went from about 7.9 mm to about 2.1 mm."
    assert w["elsewhere"] == "Elsewhere: the mesh got coarser, 117,669 -> 45,787 elements." and w["moved"]


def test_the_counts_fallback_says_the_measured_counts_and_nothing_unmeasured(live):
    # CHAT-N3: the totals say nothing of elsewhere (most of a rise can be the marked face itself): totals only
    assert _call(live, "countsWords", 117669, 45787) == "The mesh went from 117,669 to 45,787 elements."
    assert _call(live, "countsWords", 5568, 8477) == "The mesh went from 5,568 to 8,477 elements."
    assert _call(live, "countsWords", 1000, 1020) == "The mesh went from 1,000 to 1,020 elements."
    assert _call(live, "countsWords", 0, 1020) == ""


def test_the_spot_size_is_said_across_as_its_row_says_it(live):
    """c2, 10 Dec: "Spot size 13 mm" beside "about 26 mm across" for the same spot."""
    got = live.evaluate("""(async () => { const m = await import('/static/js/viewer/changes.js');
      return m.spotAcross((r) => Math.round(r) + ' mm', 13); })()""")
    assert got == "26 mm across"


def test_button_words_are_lowercase_mid_line_in_the_chat(live):
    got = _call(live, "saidOf", [{"label": "Flat 143 × 31 mm face", "ask": "coarser"}], "")
    assert got == "1. Flat 143 × 31 mm face: coarser here"


def test_no_cad_or_internal_id_is_shown_as_a_name(live):
    """c5, 10 Dec: "Confirmed: ID_1", "Case ID_1 Static stress FEA", "PART_1" in the Your model panel."""
    got = live.evaluate("""(async () => { const f = await import('/static/js/core/format.js');
      return [f.plainName('PART_1'), f.plainName('PART_2', {alone: false}), f.plainName('Bracket'),
              f.plainName('ID_1 Static stress FEA', {strip: true}), f.realName('ID_1'), f.realName('Bracket v2')]; })()""")
    assert got == ["Your part", "Part 2", "Bracket", "Static stress FEA", "", "Bracket v2"]
