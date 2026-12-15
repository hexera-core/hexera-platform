# Responsibility: A bodyfit preflight refusal writes the keys the product's own reader reads, so the customer's two sentences carry numbers.
# Owns: engines/bodyfit/preflight.py's facts, against contracts/failure_cause.py's reader.
# Boundaries: the record and its reading. Whether the plan deserves a refusal is plan.py's tests' business.
"""The refusal was correct, deterministic, and told the customer nothing.

`contracts/failure_cause.py` builds the two sentences a customer sees from named keys, and it is
written to say nothing rather than guess when one is missing. `preflight.py` wrote the first key of
each pair and not the second, so both sentences came out with no numbers in them at all:

    UNDER_RESOLVED   reads `cells_across` AND `needed`   ->  "The mesh is too coarse where the
                                                              passage is narrowest."
    CELL_BUDGET      reads `cells` AND `limit`           ->  "The mesh came out too big for one
                                                              job."

Both are true and neither is actionable. The reader was not missing - it was there, reading keys
nobody wrote.

AND THE REFUSAL WAS MARKED RETRYABLE. `retry_can_help` only stops a retry when a deterministic
refusal ALSO says `ladder_exhausted`, and this one is pure arithmetic over the same inputs: a second
attempt builds the identical plan and earns the identical refusal. Job ac1daa3e meshed a car for 26
minutes twice before failing on something readable from the case.
"""
from __future__ import annotations

from meshpipeline.contracts.failure_cause import FailureCause, describe, retry_can_help
from meshpipeline.engines.bodyfit.plan import Box, plan_for_passages
from meshpipeline.engines.bodyfit.preflight import check_plan

CHANNEL = 100.63e-6
BAND = 1.500e-3

#: THE BOUNDS THE PLACEMENT REFUSAL MEASURES AGAINST, which `check_plan` now asks for and does not
#: default, so that it cannot be skipped by omission. This is the plate's own fin field, the box
#: `_plate` sizes its plan from, so the domain holds 100.00% of it and the placement refusal is
#: silent - which is the point here: this file is about the two refusals that come AFTER it, and
#: they have to be reachable with a domain that is in the right place.
ON_THE_PART: dict = {"coolant": ((0.0361, 0.0216102, 0.0286), (0.0938, 0.0231102, 0.0786))}


def _plate():
    """The plate domain with NO depth planes, so 52,950,580 is the right answer here and is the
    uniform arithmetic rather than the plate's price. The mesh the chain builds is a block stack
    of 67,845,128 cells - `test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py` owns that
    and the refusal it earns. This fixture is here for the facts KEYS, not for the figure."""
    dom = Box("plate", (0.0, 0.0201102, 0.0), (0.1775, 0.0619462, 0.101))
    fine = Box("fine", (0.0361, 0.0216102, 0.0286), (0.0938, 0.0231102, 0.0786))
    return plan_for_passages(dom, fine, CHANNEL, BAND)


def _coarse():
    """A plan whose passage is genuinely under-resolved: a 20 um passage on the plate's cell."""
    return _plate()


def test_a_size_refusal_tells_the_customer_the_cell_count_and_the_limit():
    r = check_plan(_plate(), passage_m=CHANNEL, available_bytes=13e9,
                   surface_bounds=ON_THE_PART)
    assert r is not None and r.cause == FailureCause.CELL_BUDGET.value
    assert r.facts["cells"] == 52_950_580
    assert r.facts["limit"] > 0
    what, _ = describe(r.cause, r.facts)
    assert "52,950,580 cells" in what or "52.95" in what, what
    assert "limit" in what
    # 13 GB at 1,610 B/cell is about 8.1 million cells
    assert 8_000_000 < r.facts["limit"] < 8_200_000


def test_a_resolution_refusal_tells_the_customer_what_it_got_and_what_it_needs():
    r = check_plan(_coarse(), passage_m=20e-6, available_bytes=1e15,
                   surface_bounds=ON_THE_PART)
    assert r is not None and r.cause == FailureCause.UNDER_RESOLVED.value
    assert r.facts["needed"] == 12
    what, _ = describe(r.cause, r.facts)
    assert "cells across" in what
    assert "needs at least" in what, (
        f"without `needed` the sentence stops at 'too coarse' and carries no number: {what!r}")


def test_the_across_cell_in_the_facts_is_the_delivered_cell_on_the_across_axis():
    """It used to be `min(target_m)`, which is the cell the plan ASKED for on whichever axis
    happened to be smallest - so the number in the refusal was not the number in the count."""
    p = _plate()
    r = check_plan(p, passage_m=20e-6, available_bytes=1e15, surface_bounds=ON_THE_PART)
    assert r is not None
    want = round(p.delivered_m[p.across_axis] * 1e6, 4)
    assert r.facts["across_cell_um"] == want
    assert r.facts["cells_across"] == round(20e-6 / p.delivered_m[p.across_axis], 4)


def test_an_arithmetic_refusal_is_not_retryable_because_a_retry_builds_the_same_plan():
    for passage, avail in ((20e-6, 1e15), (CHANNEL, 13e9)):
        r = check_plan(_plate(), passage_m=passage, available_bytes=avail,
                       surface_bounds=ON_THE_PART)
        assert r is not None
        assert r.facts["deterministic"] is True
        assert r.facts["ladder_exhausted"] is True, (
            "`deterministic` alone leaves the refusal retryable, and this is pure arithmetic over "
            "the same inputs")
        assert retry_can_help(r.cause, r.facts) is False


def test_a_plan_that_fits_and_resolves_earns_no_refusal():
    assert check_plan(_plate(), passage_m=CHANNEL, available_bytes=1e15,
                      surface_bounds=ON_THE_PART) is None
