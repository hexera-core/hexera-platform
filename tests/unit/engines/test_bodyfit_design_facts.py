# Responsibility: Verify the hex core's design receipt says the same facts as every other route (owner, 6 Dec): the
#                 element type and the base size, beside the planned count - words only, never a change to the mesh.
from __future__ import annotations

from meshpipeline.engines.bodyfit import plan as P


def test_an_outside_flow_plan_says_its_cells_and_its_base_size():
    facts = dict(P.design_facts({"far_m": 0.024, "wall_m": 0.0008, "estimated_cells": 192000}))
    assert facts["Element"].startswith("Hexahedral cells")
    assert facts["Base size"] == "Base cells 24 mm across, refined down to 0.8 mm at the walls."


def test_an_inside_flow_plan_says_its_narrowest_passage():
    facts = dict(P.design_facts({"h_max_m": 0.01, "h_narrow_m": 0.002}))
    assert facts["Base size"] == "Base cells 10 mm across, refined down to 2 mm in the narrowest passage."


def test_a_plan_without_sizes_still_says_its_element():
    assert [k for k, _ in P.design_facts({})] == ["Element"]
