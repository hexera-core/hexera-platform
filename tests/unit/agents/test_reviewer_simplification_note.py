# Responsibility: Verify the reviewer is told which features CAD simplification removed on purpose - only for a run
# whose simplification was promoted - and that the note rides the brief the reviewer reads, never the text a finding
# may quote.
from __future__ import annotations

import inspect
from pathlib import Path

from meshpipeline.agents.reviewer.context import simplification_note


def test_no_promoted_simplification_says_nothing():
    assert simplification_note({}) == ""
    assert simplification_note({"simplify_lineage": {}}) == ""
    assert simplification_note({"simplify_requested": True}) == ""      # asked is not done


def test_a_promoted_simplification_says_what_was_removed_and_why_it_is_not_a_finding():
    note = simplification_note({"simplify_lineage": {"features": ["hole0", "blend3", "blend7"],
                                                     "estimated_change": -0.00031}})
    assert "removed 2 small fillets and 1 small hole on purpose" in note
    assert "blend" not in note and "hole0" not in note          # the recogniser's ids mean nothing on a picture
    assert "0.031%" in note
    assert "is by design and is not a finding" in note
    assert "Every feature that remains must still be kept" in note


def test_many_are_counted_and_a_bad_estimate_is_left_out():
    note = simplification_note({"simplify_lineage": {"features": [f"hole{i}" for i in range(30)] + ["odd"],
                                                     "estimated_change": "junk"}})
    assert "removed 30 small holes and 1 small feature on purpose" in note and "stiffness" not in note


def test_the_note_rides_the_brief_never_the_quotable_text():
    import meshpipeline.agents.reviewer.visual as visual
    body = Path(inspect.getfile(visual)).read_text()
    assert '+ (f"\\n\\n{_simplified}" if _simplified else "")' in body
    quotable = body[body.index("brief_text="):].split("\n", 1)[0]
    assert "_simplified" not in quotable


def test_a_disputes_re_review_is_told_what_the_disputed_job_removed():
    # a dispute run promotes nothing: the note comes from the disputed job's record, carried in the dispute
    state = {"user_dispute": {"of_job_id": "p", "parent_simplify_lineage": {"features": ["hole1", "hole2"],
                                                                            "estimated_change": -2e-5}}}
    note = simplification_note(state)
    assert "removed 2 small holes on purpose" in note and "is not a finding" in note
    assert simplification_note({"user_dispute": {"of_job_id": "p"}}) == ""


def test_a_rebuild_in_a_dispute_is_not_told_the_disputed_jobs_removals():
    # only the first review is of the disputed job's mesh; a rebuild meshes this run's own, unsimplified geometry
    lineage = {"features": ["hole1"], "estimated_change": -2e-5}
    first = {"user_dispute": {"of_job_id": "p", "parent_simplify_lineage": lineage}, "retry_count": 0}
    assert "is not a finding" in simplification_note(first)
    assert simplification_note({**first, "retry_count": 1}) == ""


def test_an_estimate_nobody_measured_is_never_told_as_zero():
    note = simplification_note({"simplify_lineage": {"features": ["hole0"], "estimated_change": None}})
    assert "1 small hole" in note and "stiffness by" not in note and "0.000%" not in note


def test_a_tiny_change_and_a_slot_end_are_said_as_the_card_says_them():
    # measured, but rounding to nothing: "less than 0.001%", never "0.000%"; a slot end is named, never "a feature"
    note = simplification_note({"simplify_lineage": {"features": ["hole0", "slot_end2"], "estimated_change": 2e-6}})
    assert "stiffness by less than 0.001%" in note and "0.000%" not in note
    assert "1 small slot end" in note and "feature and" not in note


def test_an_estimate_that_is_no_number_is_never_said_as_one():
    # a degenerate energy gives NaN or infinity: the note names no size, never "nan%"
    for raw in (float("nan"), float("inf"), float("-inf")):
        note = simplification_note({"simplify_lineage": {"features": ["hole0"], "estimated_change": raw}})
        assert "nan" not in note and "inf" not in note and "stiffness by" not in note
        assert "1 small hole" in note


def test_a_malformed_record_names_no_feature_and_never_fails_the_review():
    note = simplification_note({"simplify_lineage": {"features": 7, "estimated_change": -1e-5}})
    assert isinstance(note, str) and "7" not in note
