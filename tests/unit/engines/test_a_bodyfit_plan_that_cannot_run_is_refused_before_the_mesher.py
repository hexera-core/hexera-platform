# Responsibility: A body-fitted plan that arithmetic already decides against is refused before the mesher starts, with the cause that does not blame the customer's file.
# Owns: engines/bodyfit/preflight.py and the failure cause each refusal carries.
# Boundaries: the refusal and its cause. Whether the plan is right is plan.py's tests' business.
"""Job ac1daa3e meshed a car for 26 minutes, twice, then failed on something readable beforehand.

Both refusals here are that shape, and both exist because the failure they prevent is silent:

  At 3.23 cells across, the snap reported `Finished meshing with 25 illegal faces` AND EXITED 0, so
  nothing downstream would have called it a failure.

  At 67.8M cells the route needs 109.2 GB in ONE process, 136.5 GB at the margin the refusal
  applies, and a run that dies at 80% costs the whole 80%.

And the CAUSE is tested, not just the refusal. A size refusal prices the mesh against a limit of
OURS - the file is sound, the setup is sound, and the number that stopped it is a box we did not
provision - so it carries `CELL_BUDGET`. `NOT_BUILT` would have the user reading "could not prepare
its input from your file" and hunting a fault that is not there.
"""
from __future__ import annotations

import json

from meshpipeline.contracts.failure_cause import FailureCause
from meshpipeline.engines.bodyfit.plan import Box, plan_for_passages
from meshpipeline.engines.bodyfit.preflight import REFUSAL_GATE, check_plan
from meshpipeline.engines.preflight import PREFLIGHT_RECORD, read_refusal

MM = 1e-3
UM = 1e-6
PLATE = Box("plate", (0.0, 20.1102 * MM, 0.0), (177.5 * MM, 61.9462 * MM, 101.0 * MM))
FIN = Box("fin_field", (0.0, 21.610162 * MM, 0.0), (57.71 * MM, 23.11 * MM, 50.01 * MM))
CHANNEL = 100.63 * UM
DEPTH = 1.4998 * MM
HUGE = 1e15          # a box with all the memory in the world

#: The PLACEMENT reading every call here passes, and it is the real one rather than an empty dict.
#: `check_plan` asks three things now and the first is whether the box is on the part at all; the
#: plate holds the whole fin field, so it clears that and the two refusals below are what is being
#: tested. `surface_bounds` is a REQUIRED keyword on purpose - a default would make the placement
#: refusal skippable by omission, which is how its predecessor came to have no caller in src/.
ON_THE_PART: dict = {"coolant": (FIN.lo, FIN.hi)}


def _plan():
    return plan_for_passages(PLATE, FIN, CHANNEL, DEPTH)


def test_a_plan_that_fits_and_resolves_is_not_refused():
    assert check_plan(_plan(), surface_bounds=ON_THE_PART, passage_m=CHANNEL, available_bytes=HUGE) is None


def test_a_plan_that_cannot_fit_is_refused_as_OUR_limit_and_not_their_file():
    r = check_plan(_plan(), surface_bounds=ON_THE_PART, passage_m=CHANNEL, available_bytes=13e9)
    assert r is not None
    assert r.cause == FailureCause.CELL_BUDGET.value, (
        f"a size refusal must be CELL_BUDGET, not {r.cause}: it prices the mesh against a box we "
        f"did not provision, and NOT_BUILT would send the user hunting a fault in their file")
    assert r.facts["ours_not_theirs"] is True
    assert r.facts["available_gb"] == 13.0
    assert r.facts["cells"] == 52_950_580
    assert "memory in ONE process" in r.facts["reason"]


def test_a_plan_that_does_not_resolve_its_passage_is_refused_as_under_resolved():
    """The passage is half what the plan was built for, so the plan gives half the cells across."""
    r = check_plan(_plan(), surface_bounds=ON_THE_PART, passage_m=CHANNEL / 2, available_bytes=HUGE)
    assert r is not None
    assert r.cause == FailureCause.UNDER_RESOLVED.value
    assert r.facts["cells_across"] < 12
    assert r.facts["passage_um"] < 60


def test_resolution_is_checked_before_memory():
    """A plan that fails both should say the one the customer can act on. An under-resolved plan is
    a resolution problem whatever box it would have run on."""
    r = check_plan(_plan(), surface_bounds=ON_THE_PART, passage_m=CHANNEL / 2, available_bytes=13e9)
    assert r.cause == FailureCause.UNDER_RESOLVED.value


def test_the_refusal_reaches_the_executor_through_the_shared_record(tmp_path):
    """The record is the only thing that crosses from the builder to the executor."""
    ws = tmp_path / "ws"
    ws.mkdir()
    r = check_plan(_plan(), surface_bounds=ON_THE_PART, passage_m=CHANNEL, available_bytes=13e9, workspace=ws)
    assert r is not None
    assert (ws / PREFLIGHT_RECORD).exists()
    back = read_refusal(ws)
    assert back is not None
    assert back.gate == REFUSAL_GATE
    assert back.cause == FailureCause.CELL_BUDGET.value
    assert back.builder_text.startswith(f"[{REFUSAL_GATE.upper()}]")
    # and the facts survive the round trip as JSON
    raw = json.loads((ws / PREFLIGHT_RECORD).read_text())
    assert raw["facts"]["cells"] == 52_950_580
    assert raw["facts"]["deterministic"] is True


def test_nothing_is_written_when_the_plan_is_fine(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    assert check_plan(_plan(), surface_bounds=ON_THE_PART, passage_m=CHANNEL, available_bytes=HUGE, workspace=ws) is None
    assert not (ws / PREFLIGHT_RECORD).exists(), (
        "a plan that passes must leave no refusal behind for the executor to find")


def test_the_refusal_text_carries_the_numbers_and_not_an_adjective():
    r = check_plan(_plan(), surface_bounds=ON_THE_PART, passage_m=CHANNEL, available_bytes=13e9)
    text = r.builder_text
    assert "GB" in text and "cells" in text
    assert "1610 B/cell" in text or "1610" in text
    for vague in ("too big", "large", "might"):
        assert vague not in text.lower(), f"{vague!r} is not a measurement"
