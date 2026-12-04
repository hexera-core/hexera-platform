# Responsibility: Verify a result row for a wall treatment nobody chose ("our default") reads "as planned", never "as asked".
from meshpipeline.application.final_result import _plan_said
from meshpipeline.contracts.flow_conditions import DEFAULT_WORDS


def test_a_default_row_is_said_as_planned():
    row = (f"Y+ of about 50 at the walls (wall functions, y+ 30-300, {DEFAULT_WORDS}), for water at 1 m/s: "
           "not fully met - first layer 0.9 mm set, as asked")
    out = _plan_said(row)
    assert out.endswith("as planned") and "as asked" not in out


def test_an_older_records_row_is_still_said_as_planned():
    row = "Y+ of about 50 at the walls (wall functions, the proposal you accepted): first layer set, as asked"
    assert _plan_said(row).endswith("as planned")


def test_a_row_the_user_typed_keeps_its_words():
    row = "Global element size 2 mm: met, as asked"
    assert _plan_said(row) == row
