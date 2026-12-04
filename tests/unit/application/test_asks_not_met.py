"""WORD-tmp1: a typed ask the built mesh did not meet is never dressed as a pass.

The headline (review_outcome_of), the API's count (asks_of), the review line and the closing words all read one tally
(engines/mesh_requirements.asks_tally) and say it in one set of words (asks_missed_words)."""
from __future__ import annotations

from meshpipeline.application import final_result as fr
from meshpipeline.contracts.narration import review_line
from meshpipeline.engines.mesh_requirements import asks_missed_words, asks_tally


def _rows(*rows):
    return {"rows": list(rows)}


def test_the_tally_counts_only_what_someone_typed():
    rep = _rows({"key": "a", "met": True}, {"key": "b", "met": False},
                {"key": "c", "met": None, "applied": False},          # typed, never applied: a miss
                {"key": "d", "met": False, "proposed": True})         # our own proposal: no ask of theirs
    assert asks_tally(rep) == {"total": 3, "missed": 2}


def test_a_shell_aim_not_reached_and_an_ask_already_finer_are_not_misses():
    rep = _rows({"key": "a", "met": None, "aim_not_reached": True, "applied": False},
                {"key": "b", "met": None, "applied": False, "already_finer": True},
                {"key": "c", "met": None, "applied": True})
    assert asks_tally(rep) == {"total": 3, "missed": 0}


def test_nothing_typed_counts_nothing():
    assert asks_tally(None) == {"total": 0, "missed": 0}
    assert asks_tally({"rows": []}) == {"total": 0, "missed": 0}


def test_the_words_agree_in_number():
    assert asks_missed_words(1, 3) == "1 of the 3 things you asked for was not met"
    assert asks_missed_words(2, 3) == "2 of the 3 things you asked for were not met"
    assert asks_missed_words(1, 1) == "the one thing you asked for was not met"
    assert asks_missed_words(2, 0) == "2 things you asked for were not met"
    assert asks_missed_words(1, 0) == "1 thing you asked for was not met"
    assert asks_missed_words(0, 4) == ""


def _record(*, outcome="concerns", asks=None, missed=()):
    measured = {"kind": fr.MEASURED_VERDICT, "outcome": outcome, "rule": "r", "rules_version": 1,
                "missed": list(missed)}
    if asks is not None:
        measured["asks"] = asks
    return {"status": "succeeded", "requirement_caveats": [measured]}


def test_a_typed_ask_missed_is_never_passed_with_notes():
    rec = _record(asks={"missed": 1, "total": 3})
    assert fr.review_outcome_of(rec) == "asks_not_met"
    assert "asks_not_met" in fr.REVIEW_OUTCOMES
    assert fr.asks_of(rec) == {"missed": 1, "total": 3}


def test_a_typed_ask_not_applied_is_not_a_pass_even_when_every_limit_passed():
    assert fr.review_outcome_of(_record(outcome="pass", asks={"missed": 1, "total": 2})) == "asks_not_met"


def test_our_own_limits_past_their_mark_stay_passed_with_notes():
    rec = _record(asks={"missed": 0, "total": 2},
                  missed=[{"key": "max_skewness", "label": "Skewness", "measured": 0.97, "op": "<=", "limit": 0.95}])
    assert fr.review_outcome_of(rec) == "passed_with_notes"
    assert fr.review_outcome_of(_record(outcome="pass")) == "passed"


def test_an_older_record_counts_its_typed_misses_without_a_total():
    rec = _record(missed=[{"key": "asked_max_size", "label": "You asked: largest element 3 mm"},
                          {"key": "asked_layers", "label": "Our default: 5 wall layers"},
                          {"key": "max_skewness", "label": "Skewness"}])
    assert fr.asks_of(rec) == {"missed": 1, "total": 0}
    assert fr.review_outcome_of(rec) == "asks_not_met"


def test_no_measured_verdict_has_no_ask_count():
    assert fr.asks_of({"status": "succeeded", "requirement_caveats": []}) is None
    assert fr.asks_of(None) is None


def test_the_review_line_says_the_headlines_words():
    said = review_line(passed=True, asks_missed=1, asks_total=3)
    assert said == "The review found the mesh sound, but 1 of the 3 things you asked for was not met; the result says which."
