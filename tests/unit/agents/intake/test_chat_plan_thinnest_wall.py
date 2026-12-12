# Responsibility: Verify CHAT-F3 (dev, 11 Dec, exercise_jion, "FEA please, static stress, 2 mm on the whole part"): at
# the plan step the reply said "the 2 mm thinnest wall would have about 1 element" - the part panel's wall rays - and
# named no face, while the plan holds a 1.68 mm thin spot on Face_7. The plan step's part facts now say the plan's
# thinnest wall (its face, point, thickness and planned count), keeping the rays' figure beside it, and a lookup of
# "the thinnest wall" puts the thinnest by thickness first.
# Boundaries: the stores stubbed; the plan's own sizing is engines/fea_plan's tests.
from __future__ import annotations

from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import mesh_lookup as ML

PLAN = {"base_size_m": 0.002, "zones": [
    {"id": "W3", "kind": "wall", "faces": ["Face_3"], "size_m": 0.00097, "thickness_m": 0.00194, "rule": "PLAN-fea-3"},
    {"id": "W5", "kind": "wall", "faces": ["Face_5", "Face_32"], "size_m": 0.001, "thickness_m": 0.002,
     "rule": "PLAN-fea-3"},
    {"id": "T7_3", "kind": "wall_spot", "faces": ["Face_7"], "size_m": 0.000842, "thickness_m": 0.0016839,
     "radius_m": 0.0015, "at_m": [0.004329, -0.031819, 0.009014], "rule": "PLAN-fea-3"},
    {"id": "H13", "kind": "hole", "faces": ["Face_13"], "size_m": 0.000589, "radius_m": 0.003, "rule": "PLAN-fea-4"}]}


def test_the_plans_thinnest_wall_is_the_thin_spot_with_its_face_and_point():
    got = ML.planned_thinnest_wall(PLAN)
    assert got["mm"] == 1.6839 and got["face"] == "Face_7" and got["where"] == "a thin spot on Face_7", got
    assert got["at_mm"] == [4.33, -31.82, 9.01] and got["planned_through_wall"] == 2.0, got
    assert ML.planned_thinnest_wall({"zones": [PLAN["zones"][-1]]}) == {}


def test_a_lookup_of_the_thinnest_wall_puts_the_thinnest_first():
    places = ML.planned_look(PLAN, {"kind": "thinnest wall"})["by_kind"]["places"]
    assert places[0]["faces"] == ["Face_7"] and places[0]["wall_mm"] == 1.6839, places
    walls = ML.planned_look(PLAN, {})["overview"]["thinnest_walls"]
    assert walls[0]["faces"] == ["Face_7"], walls


def test_the_plan_steps_part_facts_say_the_plans_thin_spot_over_the_panels_rays(monkeypatch):
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.application import part_matches as PM
    from meshpipeline.cad.fea_measure import FACT_KEY
    monkeypatch.setattr(GC, "read_check", lambda _sid: {"facts": {FACT_KEY: {"thickness": {"min_mm": 2.0,
                                                                                          "face": "Face_5"}}}})
    monkeypatch.setattr(PM, "parts_seen", lambda _c: None)
    monkeypatch.setattr(ML, "kept_plan", lambda _sid: dict(PLAN))
    facts = RW._check_facts("sess")
    assert facts["thinnest_wall"]["mm"] == 1.6839 and facts["thinnest_wall"]["face"] == "Face_7", facts
    assert facts["wall_rays_thinnest"]["mm"] == 2.0, facts
    # no plan held: the panel's figure stands
    monkeypatch.setattr(ML, "kept_plan", lambda _sid: {})
    assert RW._check_facts("sess")["thinnest_wall"]["mm"] == 2.0
