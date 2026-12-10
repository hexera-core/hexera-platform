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
    assert _call(live, "countsWords", 117669, 45787) == "Elsewhere: the mesh got coarser, 117,669 -> 45,787 elements."
    assert _call(live, "countsWords", 5568, 8477) == "Elsewhere: the mesh got finer, 5,568 -> 8,477 elements."
    assert _call(live, "countsWords", 1000, 1020) == "Elsewhere: about the same element count, 1,000 -> 1,020."
    assert _call(live, "countsWords", 0, 1020) == ""


def test_the_spot_size_is_said_across_as_its_row_says_it(live):
    """c2, 10 Dec: "Spot size 13 mm" beside "about 26 mm across" for the same spot."""
    got = live.evaluate("""(async () => { const m = await import('/static/js/viewer/changes.js');
      return m.spotAcross((r) => Math.round(r) + ' mm', 13); })()""")
    assert got == "26 mm across"


def test_button_words_are_lowercase_mid_line_in_the_chat(live):
    got = _call(live, "saidOf", [{"label": "Flat 143 × 31 mm face", "ask": "coarser"}], "")
    assert got == "1. Flat 143 × 31 mm face: coarser here"
