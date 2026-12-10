# Responsibility: Verify a change sent with words and no mark gets one row of its own (VER-mark12), so the changed mesh's screen says what was asked and what came of it; and that a marked face's result line is still found when it names the face as the face picker says it.
# Boundaries: pure over notes and the result's "From your notes" lines (application/mark_results); no run, no mesher.
from __future__ import annotations

from meshpipeline.application import mark_results as MRS
from meshpipeline.cad.part_words import face_said
from meshpipeline.contracts import user_notes as UN

HALVED = ("You asked for finer elements on your part: its own size is halved, from 13.8 mm to 6.91 mm; what was "
          "already finer there keeps its size.")


def _note(text: str, *, change_of: str = "", **kw) -> dict:
    return UN.make(text, source=UN.SOURCE_CONSOLE, change_of=change_of, **kw)


def test_a_change_of_words_alone_is_one_row_with_what_came_of_it():
    """10 Dec (c1): "make the mesh a bit finer overall" sent from the panel - the new mesh had no "Your change"."""
    notes = UN.clean([_note("make the mesh a bit finer overall", change_of="job-1")])
    rows = MRS.rows({"user_notes": notes},
                    remarks=["your note set no limit, so nothing in the mesh changed because of it.", HALVED])
    assert rows == [{"ordinal": 0, "where": {"whole": True, "faces": []},
                     "asked": {"kind": "words", "words": "make the mesh a bit finer overall"}, "measured": [],
                     "status": "done", "said": HALVED}]


def test_words_nothing_acted_on_are_said_as_not_done_and_a_run_that_is_no_change_has_no_row():
    notes = UN.clean([_note("make it look nicer", change_of="job-1")])
    (row,) = MRS.rows({"user_notes": notes}, remarks=[])
    assert row["status"] == "not_done" and row["why_not"] and row["said"] == ""
    # notes typed before the first run are no change
    assert MRS.rows({"user_notes": UN.clean([_note("2 mm elements")])}, remarks=[HALVED]) == []
    assert MRS.rows({}, remarks=[]) == []


def test_a_picked_face_is_said_as_the_face_picker_says_it():
    """10 Dec: "the spot you marked on Face 9 · flat 143 × 112 mm" - the face's own id reached the chat."""
    assert face_said("Face 9 · flat 143 × 112 mm") == "the flat face, 143 × 112 mm"
    assert face_said("Part 2 face 5 · round Ø20 mm") == "the round face, Ø20 mm"
    assert face_said("Face_9") == "" and face_said("Face 12") == "" and face_said("") == ""
    assert face_said("inlet duct") == "inlet duct"
