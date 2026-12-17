# Responsibility: Verify the change-result words of case 6 / 7 (10 Dec): a spot is "the place you marked"; a place row says one measured size, plainly, and agrees with the mark row ("finer" met when the cells there moved finer); "Verdict: passed" never stands alone beside a change not made; Proceed on the stage's unmeasured preview is held (VER-hold).
# Boundaries: pure, plus a 4 x 4 polyMesh in tmp_path for the place row (no mesher).
from __future__ import annotations

import pytest
from test_cfd_picked import _local_req, _polymesh

from meshpipeline.application import final_result as FR
from meshpipeline.application import geometry_confirmation as GC
from meshpipeline.engines import cfd_requirements as CR
from meshpipeline.engines import mesh_requirements as MR


def _note(picked: bool) -> dict:
    return {"text": "make it finer here", "faces": [{"id": "Face_1", "label": "Face 1 · round Ø539 mm"}],
            "mark": {"ordinal": 1, "center_m": [0.26, 0.0, 0.27], "radius_m": 0.026, **({"picked": True} if picked else {})}}


def test_a_spot_is_the_place_you_marked_and_a_picked_face_the_face_you_picked():
    assert MR._is_spot([_note(False)], 1) is True
    assert MR._is_spot([_note(True)], 1) is False
    assert MR.spot_where([]) == "the place you marked"
    assert MR.spot_where(_note(False)["faces"]).startswith("the place you marked")
    assert "picked" not in MR.spot_where(_note(False)["faces"])


def test_a_finer_ask_whose_cells_moved_finer_is_applied_with_one_plain_size(tmp_path):
    """Case 6: 22.6 -> ~14 mm at the mark read "not fully met - not applied - asked finer, built ... (median of 5,085
    wall faces ...; 90% at or under ...)" beside a done mark row."""
    _polymesh(tmp_path)
    finer = _local_req("finer", where="the place you marked")
    p = {"status": "applied", "built": "cells of 0.5 mm on the body's walls", "built_m": 0.0005,
         "patches": ["wall"], "before_m": 0.0016}
    got = CR._place_row(tmp_path, finer, finer["rows"][0], p)
    assert got["applied"] is True and got["delivered"] == "about 1.6 mm before, about 1 mm now"
    for jargon in ("median", "wall faces", "90%", "without the ask", "the mesher was set"):
        assert jargon not in got["delivered"]


def test_passed_never_stands_alone_beside_a_change_not_made():
    rows = [{"ordinal": 1, "status": "not_done"}]
    assert FR.marks_not_made_words(rows) == "the mesh passed its checks, but 1 change you asked for was not made."
    assert FR.marks_not_made_words(rows * 2).endswith("2 changes you asked for were not made.")
    assert FR.marks_not_made_words([{"status": "done"}]) == ""
    assert FR.marks_not_made_words(None) == ""


def test_proceed_on_the_preview_is_held_for_any_part_until_the_reading_lands_or_the_wait_is_over():
    preview = {"status": "scouted", "preview": "running", "written_at": 1000.0, "facts": {"preview": True}}
    assert GC.preview_hold(preview, 1010.0) == GC.STILL_MEASURING.format(s=50)
    assert GC.preview_hold(preview, 1000.0 + GC.PREVIEW_HOLD_S + 1) == ""       # told what is not known; goes on
    assert GC.preview_hold(dict(preview, preview="kept"), 1010.0) == ""          # nothing more is coming
    assert GC.preview_hold({"status": "scouted", "facts": {"openings": []}}, 1010.0) == ""   # measured
    assert GC.preview_hold({}, 1010.0) == ""


def test_the_stage_invites_no_proceed_while_the_part_is_still_measured():
    from meshpipeline.application import geometry_progress as GP
    for line in (GP.PREVIEW_NOTE, GP.PREVIEW_NOTE_FEA):
        assert "Proceed" not in line and "proceed" not in line and "still being measured" in line


@pytest.mark.parametrize("status", ["not_done", "partly"])
def test_a_change_not_made_counts_partly_too(status):
    assert FR.marks_not_made_words([{"status": status}])


def test_neither_the_purpose_nor_a_marks_words_come_back_as_could_not_be_applied(monkeypatch):
    """Case 7: "CFD mesh of the flow inside this pipe elbow, hex core with wall layers." and the mark's own
    "make the first layer thinner here" both read "no mesh setting of ours matches it yet"."""
    lines = ['Not applied: "CFD mesh of the flow inside this pipe elbow, hex core with wall layers." - no mesh '
             'setting of ours matches it yet.',
             'Not applied: "make the first layer thinner here" - no mesh setting of ours matches it yet.',
             'Not applied: "keep the cells round the logo tidy" - no mesh setting of ours matches it yet.']
    monkeypatch.setattr(MR, "words", lambda sec: lines)
    got = MR.not_applied_words({"status": "used"}, marks=["make the first layer thinner here"])
    assert got == [lines[2]]


def test_a_marks_row_is_not_counted_among_the_things_asked():
    rep = {"rows": [{"field": "engine", "met": True}, {"field": "layers:y_plus", "proposed": True, "met": None},
                    {"field": "local", "mark": 1, "met": False, "applied": False}]}
    assert MR.asks_tally(rep) == {"total": 1, "missed": 0}
