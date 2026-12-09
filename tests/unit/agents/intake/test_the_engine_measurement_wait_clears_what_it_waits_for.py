"""The wait for the measurement that picks the engine clears the measurement it waits for.

Every engine declaration in the registry is conditional on the geometry being measured. The turf
rows that would keep a sealed-coolant cold plate away from `snappy_multiregion` - that engine's own
`coolant_inside is True -> outside` row - are read through `fitness`, and `home_turf` will not
declare an engine outside on a fact nobody measured. So a turn that runs out of patience does not
fall back to a weaker rule; it falls back to NO rule, and the log line says so in those words:
"nothing measured constrains the engine the model names".

The budget was 45.0 s. The measurements it was set against, all on the one real customer assembly
(ColdPlateAssembly_CLEAN.step, 15,883,539 bytes), are 41.3 s, 42.7 s and 44 s end to end - the
last from `shape_traits.measure_file_bounded`'s own docstring, which is the figure this side waits
for because it includes the child's start-up. One second of margin.

These tests pin the relationship rather than the number, so raising either side keeps them honest.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from meshpipeline.agents.intake.measured_choice import MEASURE_WAIT_S
from meshpipeline.cad.shape_traits import MEASURE_CHILD_BUDGET_S

#: Seconds, measured on the real customer assembly through `shape_traits.measure_file`, and the
#: slowest of them end to end. Raise these only with a new measurement beside them.
MEASURED_S = (41.3, 42.7, 44.0)

#: The margin a budget has to keep over the slowest measurement. Not 1.0: a measurement that
#: landed three times inside a second of the budget is a coin flip on a busier box.
MIN_MARGIN = 1.4


def test_the_wait_clears_the_slowest_measurement_with_margin():
    worst = max(MEASURED_S)
    assert MEASURE_WAIT_S >= worst * MIN_MARGIN, (
        f"the engine-picking measurement is recorded at {worst:g}s on the real customer file and "
        f"the wait is {MEASURE_WAIT_S:g}s, a margin of {MEASURE_WAIT_S / worst:.2f}x. When it "
        "misses, nothing measured constrains the engine the model names")


def test_the_wait_stays_under_the_childs_own_budget():
    """The invariant the constant's own docstring calls the one that matters: the child keeps
    measuring after this side gives up, so a missed turn still leaves a cached answer. A wait
    longer than the child's budget would make this side wait for a dead child."""
    assert MEASURE_WAIT_S < MEASURE_CHILD_BUDGET_S, (MEASURE_WAIT_S, MEASURE_CHILD_BUDGET_S)


def test_the_wait_still_leaves_the_child_room_to_finish_after_a_miss():
    """So the cache the next turn reads can actually be filled."""
    assert MEASURE_CHILD_BUDGET_S - MEASURE_WAIT_S >= 30.0, (
        "a miss leaves the child under 30 s to finish, so the next turn has no cached answer "
        "either and the wait bought nothing")


def test_the_constant_records_the_measurements_it_was_set_against():
    """A budget with no measurement beside it is a guess, and this one has been raised twice."""
    src = Path(__file__).resolve().parents[4] / "src" / "meshpipeline" / "agents" / "intake" \
        / "measured_choice.py"
    text = src.read_text(encoding="utf-8")
    at = text.index("MEASURE_WAIT_S =")
    head = text[:at]
    for s in MEASURED_S:
        spelling = f"{s:g}"
        assert spelling in head, (
            f"{spelling}s is one of the measurements this budget is set against and the comment "
            "above it does not say so")


@pytest.mark.parametrize("engine,row", [("snappy_multiregion", "coolant_inside")])
def test_the_row_a_missed_measurement_silences_is_still_declared(engine, row):
    """The reason the margin matters, stated as the thing that goes unconsulted. If this row is
    ever removed, the argument above weakens and this test should be revisited rather than
    deleted."""
    from meshpipeline.engines.registry import get_spec

    rows = get_spec(engine).home_turf or ()
    names = [r.fact for r in rows]
    assert row in names, (engine, names)
    assert any(r.fact == row and r.severity == "outside" for r in rows), [
        (r.fact, r.severity) for r in rows]


def test_the_timeout_path_says_what_is_lost_and_not_just_that_it_timed_out():
    """Because the log line is what an operator reads when the wrong engine was picked, and
    "still being measured" on its own reads as a slow turn rather than an unconstrained one."""
    src = Path(__file__).resolve().parents[4] / "src" / "meshpipeline" / "agents" / "intake" \
        / "measured_choice.py"
    text = src.read_text(encoding="utf-8")
    assert "nothing measured constrains the engine" in text
    assert re.search(r"note_time_limit\(\s*[\"']intake\.recommendation", text), (
        "the miss is not recorded as a time limit, so a run cannot tell afterwards that this is "
        "what happened")
