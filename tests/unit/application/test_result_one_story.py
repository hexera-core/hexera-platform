# Responsibility: Verify RESULT-1..3: a finished run tells one story, in plain words, in the route's own nouns.
# Boundaries: final_result's message, outcome and concerns over three fixture records cut from the 3 Dec console walk -
# the Windsor car (hex core, a sound mesh the layer-stack check refused and delivered), the sheet-metal bracket shell,
# and the solid FEA part with elements set aside at a sharp point.
from __future__ import annotations

from meshpipeline.application import final_result as fr
from meshpipeline.application.final_result import (
    FINAL_RESULT_SCHEMA_VERSION,
    GATE_CONCERN,
    MEASURED_VERDICT,
    REVIEWER_NOTES,
    FinalResult,
    TerminalStatus,
    render_message,
    review_concerns_of,
    review_outcome_of,
)
from meshpipeline.contracts.user_notes import PLAN_LEAD, result_lines

_YPLUS = ("Y+ of about 50 at the walls (wall functions, y+ 30-300, the proposal you accepted), for air at 20 °C at "
          "40 m/s (from your flow conditions): not fully met - first layer 0.8997 mm set, as asked; on the built "
          "mesh the wall's first cell is 0.5165 mm (median), so y+ there is about 28.7, not 50")

CAR = {
    "engine": "bodyfit", "purpose": "external_aero", "patch_contract_ok": True, "required_ready": True, "executor_success": True,
    "mesh_size": {"cells": 1_551_069, "noun": "cells", "machine": "the standard machine"},
    "requirement_caveats": [
        {"kind": MEASURED_VERDICT, "outcome": "concerns", "rule": "VER-2", "missed": [
            {"key": "max_non_ortho", "label": "Worst face non-orthogonality", "op": "<=", "limit": 70,
             "measured": 77.4, "words": "Worst face non-orthogonality: measured 77.4, limit at most 70 (127 faces "
                                        "past it)"},
            {"key": "req_y_plus", "label": "y+", "words": _YPLUS}]},
        {"kind": GATE_CONCERN, "gate": "layer_stack",
         "words": "The full 10-layer stack at the planned height stands on 26% of the wall; the check needs 80%. "
                  "Elsewhere the wall has fewer or thinner layers than planned",
         "more": "Counted at any height, all 10 layers stand on 75% of the wall, and at least one layer on 90%",
         "way_on": "fewer layers or a thicker first layer usually stand on more of the wall - say so in your notes "
                   "for a new run, or name cfMesh as the engine"},
        {"kind": REVIEWER_NOTES, "items": [
            {"label": "Cells degrade at sharp edges or where the layers meet the fill",
             "finding": "Cells degrade at sharp edges or where the layers meet the fill: CONCERN. The volume cuts "
                        "show a graded fine band. This is the adjudicated layer-stack deviation, not a "
                        "wrong-problem finding."}]}],
    "notes_remarks": ["From your notes: Of the 1 thing you asked for: 0 met, 1 not fully met. " + _YPLUS + "."],
    "engine_ladder": {"delivered_by": "bodyfit", "delivered_from": {
        "attempt": 1, "refused": True,
        "why": "the layer_stack check refused attempt 1's sound mesh, and no retry or other engine could change "
               "that (LAD-cfd-8)"}},
}

SHELL = {
    "engine": "gmsh", "purpose": "structural", "required_ready": True, "executor_success": True,
    "mesh_size": {"cells": 1344, "noun": "shell elements", "machine": "the standard machine"},
    "requirement_caveats": [{"kind": MEASURED_VERDICT, "outcome": "concerns", "rule": "VER-2", "missed": [
        {"key": "shell_min_angle", "label": "Smallest quad angle", "op": ">=", "limit": 45, "measured": 35.9,
         "words": "Smallest quad angle: measured 35.9, limit at least 45"}]}],
    "notes_remarks": ["From your notes: global element size 4 mm."],
}

FEA = {
    "engine": "gmsh", "purpose": "structural", "required_ready": True, "executor_success": True,
    "mesh_size": {"cells": 28_180, "noun": "elements", "machine": "the standard machine"},
    "requirement_caveats": [{"kind": MEASURED_VERDICT, "outcome": "concerns", "rule": "VER-2", "missed": [
        {"key": "fea_cusps", "op": "empty", "limit": [], "measured": ["(99.12, 15, -75) mm"],
         "label": "5 element(s) at a cusp in the CAD, set aside from the quality floor - the material runs to "
                  "nothing here, so stress at this point is not meaningful; round it off in CAD for a clean mesh",
         "words": "5 element(s) at a cusp in the CAD ...: measured (99.12, 15, -75) mm, limit none"}]}],
}


def _fr(**kw) -> FinalResult:
    return FinalResult(schema_version=FINAL_RESULT_SCHEMA_VERSION, job_id="j", owner_id="o",
                       status=TerminalStatus.succeeded, **kw)


def test_the_car_tells_one_story_with_its_check_first():
    run = _fr(**CAR)
    text = render_message(run)
    # one verdict, everywhere: a check did not pass, so never "passed"
    assert review_outcome_of(run.to_dict()) == "delivered_with_concerns"
    assert "Verdict: delivered with concerns" in text
    assert text.index(fr.CHECK_MISSED_HEADING) < text.index(fr.PAST_A_LIMIT_HEADING)
    assert "Every automatic check on the mesh passed" not in text
    # no internal names, no engine to name, no "attempt 1" for the one mesh built
    for internal in ("LAD-", "VER-", "layer_stack", "gate_concern", "CONCERN", "adjudicat", "wrong-problem",
                     "cfMesh", "attempt 1"):
        assert internal not in text, internal
    # the coverage leads with the figure the check judges, and the looser two are named after it
    assert "full 10-layer stack at the planned height stands on 26%" in text
    assert "at least one layer on 90%" in text
    # the plan the user accepted is not said as their ask, and the y+ row is said once
    assert "as asked" not in text and "as planned" in text
    assert "From your notes" not in text and PLAN_LEAD in text
    assert text.count("so y+ there is about 28.7") == 1
    assert f"{PLAN_LEAD} Of the 1 thing in it: 0 met, 1 not fully met." in text and ".." not in text
    assert "Size: 1.55 million cells, built on the standard machine." in text


def test_reviewer_notes_are_shown_once_as_the_finding_itself():
    run = _fr(**CAR)
    # the chat points to the panel; the panel's note is the finding, with no canned title and no verdict token
    assert "The AI reviewer left a note for you to weigh" in render_message(run)
    assert "Cells degrade" not in render_message(run)
    assert fr.review_notes_of(run.to_dict()) == ["Reviewer note: The volume cuts show a graded fine band."]
    item = {"label": "The near-wall cells needed to resolve flow at the surface are missing",
            "finding": "The slices show wall-adjacent stacks [evidence: c-002] on 93.32% of the wall (c-001, c-004); "
                       "near_wall_layers_generated holds."}
    assert fr._note_text(item, labelled=False) == (
        "The slices show wall-adjacent stacks on 93.32% of the wall; near wall layers generated holds.")


def test_the_car_concerns_list_has_the_check_first_in_plain_words():
    said = review_concerns_of(_fr(**CAR).to_dict())
    assert said[0].startswith("The full 10-layer stack")
    assert not any("LAD-" in s or "as asked" in s for s in said)


def test_the_shell_says_shell_elements_and_no_boundary_claim():
    text = render_message(_fr(**SHELL))
    assert "Size: 1,344 shell elements, built on the standard machine." in text
    assert "cells" not in text
    assert "boundary you named" not in text
    assert text.count("The mesh is valid") == 1
    assert "From your notes: global element size 4 mm." in text


def test_the_fea_part_says_a_place_as_a_place():
    text = render_message(_fr(**FEA))
    assert "limit none" not in text and "measured (99.12" not in text
    assert "5 elements at a sharp point in the CAD" in text and "At (99.12, 15, -75) mm" in text
    assert "Size: 28.2k elements, built on the standard machine." in text and "cells" not in text


def test_counts_read_as_the_panel_rounds_them():
    assert [fr.count_words(n) for n in (685, 9_412, 189_802, 777_717, 999_700, 1_551_069)] == [
        "685", "9,412", "190k", "778k", "1 million", "1.55 million"]


def test_a_record_with_no_noun_takes_the_routes():
    assert fr.count_noun_of(_fr(purpose="structural", mesh_size={"cells": 10})) == "elements"
    assert fr.count_noun_of(_fr(purpose="external_aero", mesh_size={"cells": 10})) == "cells"


def test_the_plan_lead_is_kept_as_a_result_line():
    assert result_lines([f"{PLAN_LEAD} first layer 0.9 mm, as planned."], consumer="delivery") == [
        f"{PLAN_LEAD} first layer 0.9 mm, as planned."]
