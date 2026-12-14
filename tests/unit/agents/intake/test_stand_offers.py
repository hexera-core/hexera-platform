# Responsibility: Verify PLAN-fea-46 against NOTE-26 - the offers to mesh over small features are of the plan the stage
#       card counts and a run started with nothing typed meshes (plan_cost.stand: the team's standard and the AI step's
#       decision with it), never of the check's own sizing made before both (the fillet bracket on dev, 13 Dec: the card
#       said about 98,866 elements, the offer "31,214 -> 13,689").
# Boundaries: the knuckle-like part and its fakes from test_plan_cost_chain (built and planned in-process, the model a
#       fake router, the store in memory); the notes' state faked where the session has no notes.
from __future__ import annotations

import pytest

pytest.importorskip("OCP.BRepPrimAPI")
pytest.importorskip("gmsh")

from tests.unit.agents.intake.test_plan_cost_chain import (  # noqa: E402,F401 - `part` is the module's fixture
    _ModelRouter,
    _router,
    _sized_facts,
    _standard,
    _Store,
    _wire,
    part,
)

from meshpipeline.application import fea_check as FC  # noqa: E402
from meshpipeline.application import mesh_lookup as ML  # noqa: E402
from meshpipeline.application import plan_cost as PC  # noqa: E402
from meshpipeline.engines import fea_feature_offers as FO  # noqa: E402


def _world(monkeypatch, part):  # noqa: F811 - the imported fixture
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.contracts import object_storage
    _wire(monkeypatch, part)
    _router(monkeypatch, _ModelRouter(refine=True))
    store = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    facts = _sized_facts(part)
    monkeypatch.setattr(GC, "read_check", lambda sid: {"source": {"x": 1}, "facts": facts})
    return facts


def test_the_offers_are_of_the_plan_the_card_counts(monkeypatch, part):  # noqa: F811
    facts = _world(monkeypatch, part)
    got = PC.stand("s1", standard=_standard(), owner_id="u1")
    held = PC.stand_for("s1", facts, _standard())
    assert got and held
    card = int(held["side"]["elements"])
    assert card != int(facts[FC.PLAN_FACT_KEY]["full"]["elements"])      # the stand is not the check's own sizing
    offers = PC.stand_offers("s1", facts)
    assert offers is not None, "the stand keeps the offers of its own plan (none found: an empty list)"
    # VIEW-2: and its sizes face by face, for the Sizes view; none for another sizing
    sizes = PC.stand_plan("s1", facts)
    assert sizes and sizes.get("zones") and "offers" not in sizes, sizes
    assert PC.stand_plan("s1", {}) is None
    assert offers.get("offers"), "this part has holes and a fillet worth offering"
    for o in offers.get("offers") or ():
        # "with" is the count on the card: the saving is of the mesh the run will make
        assert int(o["elements_with"]) == card, (o, card)
        assert int(o["elements_without"]) < card
    # the stage and the chat read them when nothing typed changes the plan
    monkeypatch.setattr(ML, "notes_state", lambda sid, session=None: ML.NOTES_NONE)
    nxt = FO.next_run_offers("s1", None, facts)
    assert nxt is not None
    assert [o.get("elements_with") for o in nxt.get("offers") or ()] == \
           [o.get("elements_with") for o in offers.get("offers") or ()]


def test_another_sizing_or_a_stand_kept_without_offers_falls_back_to_the_checks_own(monkeypatch, part):  # noqa: E501,F811
    facts = _world(monkeypatch, part)
    PC.keep_stand("s1", facts, _standard(), {"side": {"elements": 9}, "row": {"elements": 9}, "ai_args": ""})
    assert PC.stand_offers("s1", facts) is None                          # kept before offers were planned with it
    monkeypatch.setattr(ML, "notes_state", lambda sid, session=None: ML.NOTES_NONE)
    assert FO.next_run_offers("s1", None, facts) is None                 # the check's own, as before
    PC.keep_stand("s1", facts, _standard(), {"side": {"elements": 9}, "row": {"elements": 9}, "ai_args": "",
                                             "offers_planned": True, "zones": {}})
    assert PC.stand_offers("s1", facts) == {"rule": "PLAN-fea-46", "offers": []}   # planned, none found: none shown
    assert PC.stand_offers("s1", {}) is None                             # not sized
