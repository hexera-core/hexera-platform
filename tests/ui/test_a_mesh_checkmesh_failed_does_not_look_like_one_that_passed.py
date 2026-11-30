# Responsibility: the delivered-mesh panel shows checkMesh's verdict, and shows it first.
# Boundaries: the panel is text; a 400-face sheet is all the surface these tests need, and no mesh
# interior is cut anywhere here.
# Collaborates with: the sibling panel test, whose browser helpers are imported rather than copied -
# this repo has already paid once for giving one measurement two spellings.
"""The delivered Corintis plate shipped with checkMesh having failed five checks in EACH region, and
the panel it was shown in implied a pass.

checkMesh printed "Failed 5 mesh checks." on the coolant and on the metal. `finalize` wrote
`mesh_ok: false` into the manifest. No gate read it, no criterion read it, and
`mesh_facts.quality` did not forward it, so the only summary figures a customer had were twelve
layer percentages and a cell-type census whose hexahedra row carried the one filled progress bar on
the page - 97%, reading exactly like a quality score.

The one row that WAS the illegal-face count printed its ratio with maximumFractionDigits:0, and 8
faces over 33,117,875 cells is 0.2416 per million, so it rendered as the word "0". The panel read
"Faces in error 8 / 0 per million" on a mesh that had eight of them.

A unit test can prove the payload carries the verdict. Only a browser can prove a reader SEES it,
and it was a browser that caught the first attempt at this change: `const verdict=[]` clashed with
an existing `const verdict=key=>{` in the same scope, Chrome threw "Identifier 'verdict' has already
been declared", and the whole page stopped rendering. `node --check` had passed it.
"""
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_the_panel_says_which_layer_floors_the_run_missed import (
    _facts,
    _group_of,
    _open,
    _payload,
    _row_text,
    _rows_for,
)

from meshpipeline.render.mesh_facts import quality

pytestmark = pytest.mark.ui

#: THE DELIVERED PLATE, job cba7ac69 / f55ef23e, read off its own stored mesh_manifest.json and
#: its two checkMesh logs. Not invented: 279,281,786 cells, mesh_ok false, fatal empty, checkMesh's
#: only Error class at 8 faces, 1,340,586 concave cells, max non-orthogonality 70.8361, and the
#: layer pass's own tally of 8 faces in error over the 33,117,875 cells it added.
REAL_PLATE: dict = {
    "mesh_ok": False,
    "fatal": [],
    "cells": 279_281_786,
    "low_quality_tet_faces": 8,
    "concave_cells": 1_340_586,
    "small_determinant_cells": 87_993,
    "max_non_ortho": 70.8361,
    "layer_faces_in_error": 8,
    "layer_cells_added": 33_117_875,
    "hexahedra": 270_000_000,
}


def panel_quality(**q) -> dict:
    """The payload block the panel is built from, through the one shipped reader.

    `mesh_units` and not `completed_mesh_unit`: that is the key
    `contracts/mesh_units.MESH_UNITS_KEY` requires, and spelling it anything else makes
    `quality()` raise in the units check before a single assertion here is reached.
    """
    return quality({"mesh_mode": "cfmesh_conjugate", "mesh_units": "m",
                    "cell_count": q.get("cells"), "quality": dict(q)})


# #
# the verdict itself
# #
def test_a_mesh_that_failed_checkmesh_says_did_not_pass(live):
    """THE REGRESSION. mesh_ok false was in the manifest and nowhere on the page."""
    q = panel_quality(**REAL_PLATE)
    assert q["mesh_ok"] is False, "the premise: the payload carries the failed verdict"
    _open(live, _payload(q))

    text = _facts(live)
    assert "did not pass" in text, (
        f"checkMesh failed five checks on this mesh and the panel does not say so:\n{text}")
    assert "checkmesh verdict" in text, f"the verdict has no label:\n{text}"


def test_the_verdict_is_drawn_before_the_cell_counts(live):
    """It is what a CFD engineer checks first; it sat nowhere at all."""
    _open(live, _payload(panel_quality(**REAL_PLATE)))
    assert "does it pass" in _group_of(live, "mesh_ok").lower(), (
        "the verdict is not in the pass/fail group drawn first; it reads as one quality indicator "
        "among eleven")


def test_a_mesh_that_passed_is_not_told_it_failed(live):
    """The other half, so the row is a reading and not a slogan."""
    q = panel_quality(**{**REAL_PLATE, "mesh_ok": True})
    _open(live, _payload(q))
    row = _row_text(live, "mesh_ok")
    assert "mesh ok" in row, f"a clean mesh must say so:\n{row}"
    assert "did not pass" not in row, f"a clean mesh must not be called failed:\n{row}"


def test_no_fatal_defect_is_not_offered_as_proof_of_a_clean_mesh(live):
    """`fatal` is substring matching over checkMesh's log, so a checkMesh that died before its
    verdict also yields []. The row may say none was named; it may not say the mesh is sound."""
    _open(live, _payload(panel_quality(**REAL_PLATE)))
    row = _row_text(live, "fatal")
    assert row, "the fatal-defect row is not drawn at all"
    assert "none" in row, f"an empty finding list should read as none named:\n{row}"
    for lie in ("mesh ok", "passed", "clean", "sound"):
        assert lie not in row, (
            f"the fatal row claims {lie!r} on a mesh checkMesh failed five checks on:\n{row}")


# #
# eight illegal faces, no longer rounded to nothing
# #
def test_eight_illegal_faces_are_not_shown_as_zero_per_million(live):
    """0.2416 per million was printed as the word "0" by maximumFractionDigits:0."""
    _open(live, _payload(panel_quality(**REAL_PLATE)))
    row = _row_text(live, "layer_faces_in_error")
    assert "0.24 per million" in row, (
        f"the ratio is rounded away again; eight illegal faces over 33,117,875 cells is 0.2416 "
        f"per million, and the row reads:\n{row}")
    assert "0 per million" not in row.replace("0.24 per million", ""), (
        f"something still prints this ratio as a bare zero:\n{row}")


def test_the_row_says_whose_count_it_is(live):
    """Two different counts exist and the panel draws both: the layer mover's own tally at the end
    of its pass, and checkMesh on the mesh that ships. Measured on two jobs they read 49 and 10,
    and 8 and 8, so an unlabelled number cannot be placed."""
    _open(live, _payload(panel_quality(**REAL_PLATE)))
    row = _row_text(live, "layer_faces_in_error")
    assert "layer" in row and "not checkmesh" in row, (
        f"the row does not say which of the two counts it is:\n{row}")


def test_checkmesh_only_error_class_is_called_what_it_is(live):
    """It was labelled "Low-quality tet faces", which reads like one more advisory maximum."""
    _open(live, _payload(panel_quality(**REAL_PLATE)))
    row = _row_text(live, "low_quality_tet_faces")
    assert "illegal faces" in row, f"checkMesh's only Error class is not named as such:\n{row}"
    assert "error" in row and "0" in row, (
        f"the row does not say checkMesh calls this an error against a bar of 0:\n{row}")


# #
# which five, not how many
# #
#: Two of the five the real plate failed, verbatim off its own checkMesh logs, region-prefixed the
#: way finalize publishes them (the coolant and the metal are checked separately, so the same line
#: in each is a different fact).
FAILED_NAMES = [
    "fluid:***Concave cells (using face planes) found, number of cells: 1339532",
    "fluid:***Error in face tets: 10 faces with low quality or negative volume decomposition tets.",
    "solid:***Concave cells (using face planes) found, number of cells: 3280831",
]


def test_the_failed_checks_are_drawn_by_name_and_not_only_counted(live):
    """"Failed 5 mesh checks" was the whole of what a reader got, and the names existed one dict
    away the entire time - parsed, carried onto RegionReport, carried across native._as_dict, and
    then read by nothing in finalize or mesh_facts."""
    _open(live, _payload(panel_quality(**REAL_PLATE, checkmesh_failed_names=FAILED_NAMES)))
    row = _row_text(live, "checkmesh_failed_names")
    assert "concave cells" in row, f"the failed checks are not named on the panel:\n{row}"
    assert "error in face tets" in row, f"only some of the failed checks are named:\n{row}"
    # region-prefixed, because the same check failing in the metal is a different fact
    assert "fluid" in row and "solid" in row, f"the row does not say which region:\n{row}"
    assert "3" in row, f"the row does not carry the count beside the names:\n{row}"


def test_an_empty_list_says_every_check_passed_rather_than_drawing_nothing(live):
    """`[]` is a reading - every region was judged and named nothing - so it is drawn as one."""
    _open(live, _payload(panel_quality(**REAL_PLATE, checkmesh_failed_names=[])))
    row = _row_text(live, "checkmesh_failed_names")
    assert "every check" in row and "passed" in row, (
        f"a judged-and-clean mesh does not say so:\n{row}")


def test_a_mesh_no_region_judged_draws_no_row_at_all(live):
    """ABSENT IS THE THIRD STATE. finalize publishes the list only when every region returned a
    verdict, so no key means nobody judged it - and a row here would be a claim about a
    measurement that was never taken.

    ONE STATE PER TEST, and that is not a style choice: `_open` installs a fetch stub and renders
    once, so a SECOND `_open` in the same test leaves the first payload's panel on screen.
    Measured - opening all three states in one test printed the first one's row text three times,
    found=True every time. A test that did that would assert against the wrong page and pass or
    fail for the wrong reason."""
    _open(live, _payload(panel_quality(**REAL_PLATE)))
    assert not _group_of(live, "checkmesh_failed_names"), (
        "a mesh nothing judged draws a failed-checks row anyway")


def test_a_mesh_judged_and_clean_still_draws_the_row(live):
    """The other half of that pair, in its own test for the reason above: `[]` is a reading and
    must be visibly different from absent, or the three states collapse into two for the reader."""
    _open(live, _payload(panel_quality(**REAL_PLATE, checkmesh_failed_names=[])))
    assert _group_of(live, "checkmesh_failed_names"), (
        "a judged-and-clean mesh draws no row, so [] and absent look the same to a reader")


def test_the_new_keys_are_not_dumped_in_the_other_group(live):
    """THE TRAP. `other` is every key of the payload that KNOWN does not cover, drawn under its own
    raw spelling - so a published key that is not folded reads to a customer as
    "checkmesh failed names fluid:***Concave cells ...". Both keys are folded and drawn by hand."""
    _open(live, _payload(panel_quality(**REAL_PLATE, checkmesh_failed_names=FAILED_NAMES,
                                       checkmesh_verdict="failed")))
    where = _group_of(live, "checkmesh_failed_names")
    assert where and "other" not in where.lower(), (
        f"the failed-checks row landed in {where!r} rather than beside the verdict")
    # The RAW KEY is what the Other group renders, so its absence from the page is the test. Note
    # "checkMesh verdict" DOES appear and should: that is the `mesh_ok` row's own label, not a key.
    body = live.evaluate("""(() => document.querySelector('.mx').textContent)()""").lower()
    assert "checkmesh failed names" not in body, (
        "the raw key name is being shown to the reader, which is the Other group drawing it")
    assert "checkmesh_verdict" not in body and "checkmesh_failed_names" not in body, (
        "a raw key spelling reached the page")


# #
# an error warning the number has not earned
# #
#: The plate's own face count, off the same two checkMesh logs as REAL_PLATE. The fixture above
#: omits it, which is why the panel could not take a share and the nine assertions above passed
#: unchanged over the grading edit - so it is supplied explicitly here rather than added there.
PLATE_FACES = 752_277_309


def test_a_handful_of_illegal_faces_in_three_quarters_of_a_billion_is_not_an_alarm(live):
    """8 faces of 752,277,309 is 1.1e-8, and the row used to answer it with "checkMesh calls this
    an Error, and the bar is 0" - true, and read as a defect notice. The same panel has to carry
    1,340,586 concave cells, six orders of magnitude larger and genuinely worth acting on, so a
    warning the number has not earned is how a reader learns to discount the ones that have.

    WHAT IS STILL REQUIRED OF THE ROW: the count in full, and checkMesh's own bar of 0. This is a
    test that the WORDING is proportionate, never that the measurement is softened."""
    _open(live, _payload(panel_quality(**REAL_PLATE, faces=PLATE_FACES)))
    row = _row_text(live, "low_quality_tet_faces")
    assert "illegal faces" in row, f"the row is no longer named for what it is:\n{row}"
    assert "8" in row and "752,277,309" in row, (
        f"the row no longer states the count against the mesh it was counted on:\n{row}")
    assert "error" in row and "0" in row, (
        f"checkMesh's own bar is no longer stated, so the number cannot be placed:\n{row}")
    assert "1 in " in row, (
        f"the row does not give the share as a ratio, which is what makes 8 readable:\n{row}")
    assert "not something to act on" in row, (
        f"8 faces in 752 million is still presented as actionable:\n{row}")


def test_the_same_row_does_ask_for_action_when_the_share_earns_it(live):
    """The grading must have a live upper branch, or it is a way of never saying anything is wrong.
    At 1% of faces the row asks for action in its own words."""
    loud = {**REAL_PLATE, "low_quality_tet_faces": 7_522_773}
    _open(live, _payload(panel_quality(**loud, faces=PLATE_FACES)))
    row = _row_text(live, "low_quality_tet_faces")
    assert "worth acting on" in row, (
        f"a share of 1% of all faces is not presented as actionable:\n{row}")
    assert "error" in row and "0" in row, f"the bar is dropped on the loud branch:\n{row}"


# #
# and the bar that was never a bar
# #
def test_the_panel_draws_no_progress_bar_at_all(live):
    """The cell-type census had the only filled bar on the page. A hex fraction is composition, not
    an acceptance criterion, and 97% beside Hexahedra read as a headline score."""
    _open(live, _payload(panel_quality(**REAL_PLATE)))
    bars = int(live.evaluate(
        "document.querySelectorAll('.mx .mx-bar').length") or 0)
    assert bars == 0, (
        f"{bars} progress bar(s) are still drawn in the delivered-mesh panel; on a mesh that "
        "failed five checkMesh checks per region a filled bar is the most confident thing on it")


def test_the_new_keys_are_each_drawn_exactly_once(live):
    """Published and not folded means the catch-all draws the same answer a SECOND time under its
    own key name. That drift is what tests/layer_keys.py was written after, and counting rows is
    how to see it: searching the text for the key name cannot work, because the honest label for
    `fatal` is "Fatal topology defects" and contains the word."""
    _open(live, _payload(panel_quality(**REAL_PLATE)))
    for key in ("mesh_ok", "fatal", "low_quality_tet_faces", "layer_faces_in_error"):
        n = _rows_for(live, key)
        assert n == 1, (
            f"{key!r} is drawn {n} times; folded keys draw once in the row written for them, and "
            f"an unfolded one draws again in the catch-all under its raw name")
    assert_clean(live, "the viewer with the delivered plate's failed checkMesh verdict")
