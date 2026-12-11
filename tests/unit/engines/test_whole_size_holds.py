# Responsibility: Verify PLAN-fea-33 as Areen decided it (11 Dec, "Yes, hold 5 mm"): a size typed for the whole mesh is
# held on thin walls too, and it is judged where it is the size - away from the places the rules hold finer (by the
# size their rule wanted, or held valid) and from the user's own finer places; where nearly every element is at such a
# place the row says finer than asked with the true reason, never "not met" for what no mesher can build.
# Boundaries: plain data and a stubbed measure; no mesh.
from __future__ import annotations

import numpy as np

from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import fea_requirements as FR


def test_the_size_typed_is_held_on_a_wall_thinner_than_it():
    sizes = FR.whole_sizes({}, {"sizes": {"global_mm": 5.0}}, ["Part_1"], base_m=0.02)
    wall = {"id": "W3", "kind": "wall", "faces": ["Face_3"], "size_m": 0.001, "reach_m": 0.002, "thickness_m": 0.002}
    (z,) = P.user_sized([wall], sizes)
    assert z["size_m"] == 0.005 and z["rule_size_m"] == 0.001


def test_a_zone_its_rule_wanted_finer_is_a_refined_place_whatever_size_it_was_left_at():
    base = 0.004
    assert FR._refined({"kind": "wall", "size_m": 0.005, "rule_size_m": 0.001}, base)
    assert FR._refined({"kind": "hole", "size_m": 0.003, "valid_held": "curve"}, base)
    assert not FR._refined({"kind": "wall", "size_m": 0.005, "rule_size_m": 0.006}, base)
    assert not FR._refined({"kind": "part", "size_m": 0.001}, base)


def test_the_reason_a_typed_size_came_out_finer_is_the_parts_own():
    plan = {"zones": [{"kind": "wall", "thickness_m": 0.002, "size_m": 0.005},
                      {"kind": "hole", "valid_held": "curve", "size_m": 0.002}]}
    why = FR.finer_why(plan, 5.0)
    assert "walls are thinner than the 5 mm asked (the thinnest is 2 mm)" in why and "3 elements per quarter-turn" in why
    assert FR.finer_why({"zones": [{"kind": "wall", "thickness_m": 0.008}]}, 5.0) == ""


def test_too_few_elements_away_from_the_rules_places_is_judged_away_from_the_users_own(monkeypatch):
    sizes = np.array([0.0005] * 6 + [0.004] * 4)
    plan = {"base_size_m": 0.004, "user_sizes": {"Pick_1": {"faces": ["Face_31"]}},
            "zones": [{"kind": "wall", "size_m": 0.005, "rule_size_m": 0.001, "faces": ["Face_1"]},
                      {"kind": "area", "size_m": 0.0005, "faces": ["Face_31"], "user": "Pick_1"}]}

    def away(mesh, plan, face_tags=None):
        # a thin-walled part: every element is at a wall; 6 lie at the user's own picked faces
        return np.zeros(10, bool) if len(plan["zones"]) > 1 else np.array([False] * 6 + [True] * 4)

    monkeypatch.setattr(FR, "away_from_refined", away)
    typical, used = FR._typical(object(), {"mean_edge": sizes}, plan, None, 1000.0)
    assert typical == 4.0 and used is False
