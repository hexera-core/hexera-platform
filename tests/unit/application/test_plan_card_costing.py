# Responsibility: Verify NOTE-50 (dev, 11 Dec, K01/F01): while what the user typed is still being read or costed, the
#       plan card never shows the numbers that typed size already replaced as the plan - the base row says it is being
#       updated and no count is shown; once the cost lands the costed plan is shown; asks kept before the plan (the first
#       message's "5mm elements overall") start their reading as soon as the plan stands; and a whole-mesh size typed is
#       said as typed, never as the a-little-smaller size the mesher is set to.
# Boundaries: pure over briefs, plans and stubs (no store, no model, no mesher).
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from meshpipeline.api.v1 import chat as CHAT
from meshpipeline.application import intake_brief as IB
from meshpipeline.engines import fea_plan as P

STAGE = {"known": True, "element_order": 2, "coarsest_mm": 11.5, "finest_mm": 0.442, "planned": 360_324}
BRIEF = {"purpose": "structural"}
COSTED = {"status": "done", "rows": [], "cost": {"after": {"elements": 9843, "plan": {
    "base_mm": 5.0, "finest_mm": 1.18, "elements": 9843, "from_you": ["sizes"], "element": "10-node"}}}}


def test_the_default_is_not_shown_as_the_plan_while_typed_words_are_costed():
    for pm in ({"status": "reading"}, {"status": "ready"}, {**COSTED, "cost_pending": True},
               {**COSTED, "status": "reading", "stale": True}):
        plan = IB.mesh_plan_of(BRIEF, pm, STAGE, costing=IB.costing_now(pm, typed=True))
        assert plan["base_size_why"].endswith(IB.UPDATING) and "planned" not in plan, pm


def test_nothing_typed_shows_the_stage_plan_as_it_is():
    plan = IB.mesh_plan_of(BRIEF, {"status": "ready"}, STAGE, costing=IB.costing_now({"status": "ready"}, typed=False))
    assert plan["base_size_why"] == "our default" and plan["planned"] == 360_324


def test_the_costed_plan_once_it_lands():
    plan = IB.mesh_plan_of(BRIEF, COSTED, STAGE, costing=IB.costing_now(COSTED, typed=True))
    assert plan["base_size_mm"] == 5.0 and plan["base_size_why"] == "from you" and plan["planned"] == 9843


def test_a_typed_whole_size_is_said_as_typed():
    plan = {"base_size_m": 0.004, "user_sizes": {"Part_1": {"asked": "5 mm elements", "max_m": 0.005, "min_m": 0.005,
                                                            "set_m": 0.004, "whole": True}}}
    words = P._base_words(plan)
    assert words.startswith("Base size 5 mm: from the sizes you asked for") and "set to 4 mm" in words
    plain = {"base_size_m": 0.005, "user_sizes": {"Part_1": {"max_m": 0.005, "min_m": 0.005, "whole": True}}}
    assert P._base_words(plain) == "Base size 5 mm: from the sizes you asked for, the rules refine below it."


def _run_kept(session, view):
    calls = []
    from meshpipeline.application import meshing_standard_service as MSS
    from meshpipeline.application import part_matches as PM

    async def standard(*a, **k):
        return None

    orig = (PM.view, PM.finalize, MSS.for_reading)
    PM.view = lambda s, owner_id="": view
    PM.finalize = lambda s, owner_id="", **kw: calls.append("finalize") or {"status": "reading"}
    MSS.for_reading = standard
    try:
        asyncio.run(CHAT._read_kept_notes(session, "o", None))
    finally:
        PM.view, PM.finalize, MSS.for_reading = orig
    return calls


def test_asks_kept_before_the_plan_are_read_once_it_stands():
    plan_made = SimpleNamespace(request_txt="FEA of the plate", job_id=None,
                                user_notes=[{"text": "mesh this for stress, 5mm elements overall"}])
    assert _run_kept(plan_made, {"status": "ready"}) == ["finalize"]
    assert _run_kept(plan_made, {"status": "reading"}) == []            # already being read
    assert _run_kept(SimpleNamespace(**{**vars(plan_made), "user_notes": []}), {"status": "ready"}) == []
    assert _run_kept(SimpleNamespace(**{**vars(plan_made), "job_id": "j"}), {"status": "ready"}) == []
