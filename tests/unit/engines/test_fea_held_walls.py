# Responsibility: Verify PLAN-fea-45 - a wall the user's typed size holds coarser than 2 elements through is said as
#       held everywhere (plan step, card, check, result), and a count through the walls asked in the words still gets
#       the finer zone. Dev, 12 Dec (exercise_jion, "2 mm on the whole part"): the mesh was built at the 2 mm asked
#       (Areen, 11 Dec: a typed size holds on thin walls, warned), but the plan step told the chat the rules' 0.76 mm
#       and "2 through" at Face_7, and the check said "2 planned, limit at least 1.8" against 0.86 measured.
# Boundaries: a made-up plan with one thin wall (a 1.5 mm thin spot) and one thick wall; pure, no mesh.
from __future__ import annotations

import copy

import pytest

from meshpipeline.engines import fea_plan as P

THIN, THICK = 0.0015, 0.008                     # m: a 1.5 mm thin spot, an 8 mm wall
TYPED = 0.002                                   # m: "2 mm on the whole part"


def _zones() -> list[dict]:
    return [{"id": "T7_1", "kind": "wall_spot", "faces": ["Face_7"], "size_m": THIN / P.WALL_ELEMENTS,
             "reach_m": THIN, "rule": "PLAN-fea-3", "thickness_m": THIN, "capped": False, "radius_m": 0.003,
             "at_m": [0.01, 0.02, 0.03]},
            {"id": "W2", "kind": "wall", "faces": ["Face_2"], "size_m": THICK / P.WALL_ELEMENTS, "reach_m": THICK,
             "rule": "PLAN-fea-3", "thickness_m": THICK, "capped": False}]


WHOLE = {"Part_1": {"min_m": TYPED, "max_m": TYPED, "whole": True}}


def _held_zones() -> list[dict]:
    return P.user_sized(_zones(), WHOLE)


def _plan(zones: list[dict]) -> dict:
    return {"zones": zones, "base_size_m": 0.0016, "estimate": {"elements": 19_000}, "element": {"order": 2},
            "user_sizes": {"Part_1": {**WHOLE["Part_1"], "set_m": 0.0016}}}


def test_a_size_typed_for_the_whole_part_holds_on_the_thin_wall_and_is_said_as_held():
    zs = _held_zones()
    thin = next(z for z in zs if z["id"] == "T7_1")
    assert thin["size_m"] == pytest.approx(TYPED)                  # Areen's ruling: the typed size holds there
    assert thin["crossed"] == "PLAN-fea-3" and thin["rule_size_m"] == pytest.approx(THIN / 2)
    held = P.held_walls(zs)
    assert held == {"walls": 1, "thickness_mm": 1.5, "size_mm": 2.0, "rules_size_mm": 0.75, "through": 0.75,
                    "faces": ["Face_7"], "rule": P.RULE_HELD_WALLS}
    words = P.held_walls_words(held)
    assert words.startswith("2 mm held on the thin walls as you asked: about 0.75 elements through the 1.5 mm wall "
                            "at Face_7")
    assert "2 elements through the thin walls" in words           # the way back, said with it
    assert P.held_walls(_zones()) is None                         # nothing typed: nothing held


def test_elements_through_the_walls_asked_get_the_finer_zone_with_or_without_a_typed_size():
    from meshpipeline.engines.control_appliers import fea_wall_elements

    for zones in (_zones(), _held_zones()):                       # the count alone, and the count with the 2 mm
        target = {"zones": copy.deepcopy(zones)}
        status, _said = fea_wall_elements(target, 2)
        thin = next(z for z in target["zones"] if z["id"] == "T7_1")
        assert status == "applied" and thin["size_m"] == pytest.approx(THIN / 2)
        assert not thin.get("crossed") and P.held_walls(target["zones"]) is None
        thick = next(z for z in target["zones"] if z["id"] == "W2")
        # both asks met: the 8 mm wall keeps the 2 mm typed (4 through), never the count's coarser 4 mm (lab, 12 Dec:
        # the 6.5 mm walls went to 3.25 mm under a 2 mm typed size)
        assert thick["size_m"] == pytest.approx(TYPED if thick.get("user") else THICK / 2)


def test_the_check_and_the_result_are_held_to_what_the_typed_size_gives_and_say_it_as_a_note():
    from meshpipeline.engines.verdict_limits import fea_limits, through_wall_planned

    held = P.held_walls(_held_zones())
    fea = {"plan": True, "through_wall_min": 0.86, "through_wall_held": held}
    assert through_wall_planned(fea) == (0.75, pytest.approx(0.675), ", at the 2 mm you asked")
    rows = {r["key"]: r for r in fea_limits({"fea": fea, "element_order": 2})}
    wall = rows["through_wall_min"]
    assert wall["limit"] == pytest.approx(0.675) and "0.75 planned, at the 2 mm you asked" in wall["label"]
    assert "2 planned" not in wall["label"]
    note = rows["through_wall_held"]                               # told as a note, never a silent pass
    # CHAT-N6: said once, from the mesh measured (0.86), never the plan's 0.75 as if measured
    assert note["op"] == "empty" and note["measured"] and "about 0.86 elements through" in note["measured"][0]
    assert "0.75" not in note["said"] and note["said"].startswith("Thin walls: your 2 mm was held")
    # a count asked in the words: judged on it, and nothing held to say
    asked = {"plan": True, "through_wall_min": 2.1, "through_wall_asked": 2, "through_wall_held": held}
    assert through_wall_planned(asked) == (2, pytest.approx(1.8), ", as your notes ask")
    assert "through_wall_held" not in {r["key"] for r in fea_limits({"fea": asked, "element_order": 2})}
    # nothing typed: the rule's 2, as before
    assert through_wall_planned({"plan": True, "through_wall_min": 2.1}) == (2, pytest.approx(1.8), "")


def test_the_plan_step_says_the_held_size_on_the_card_and_to_the_chat():
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application import intake_brief as IB
    from meshpipeline.application import mesh_lookup as ML
    from meshpipeline.application import plan_cost as PC

    plan = _plan(_held_zones())
    facts = PC.plan_facts(plan)
    assert facts["thin_walls_held"]["through"] == 0.75 and facts["thin_walls"].startswith("2 mm held")
    assert "2 mm held on the thin walls as you asked" in PT.plan_facts_line(facts)
    card = IB.mesh_plan_of({"purpose": "structural"}, {"cost": {"after": {"plan": facts}}})
    assert card["thin_walls"] == "2 mm held: about 0.75 elements through the 1.5 mm wall"     # the card stays short
    # the chat: the plan made with the notes (its zones as kept) says the size held and the count it gives
    said = ML.planned_thinnest_wall({**PC.zones_kept(plan), "with_your_notes": True})
    assert said["planned_size_mm"] == 2.0 and said["planned_through_wall"] == 0.75 and said["held_by_your_size"]
    assert said["rules_size_mm"] == 0.75 and said["warning"] == facts["thin_walls"] and said["needed"] == 2.0
    # ...and so does the check's own plan (made before the notes), told the held walls of the costed reading
    rules_only = PC.zones_kept(_plan(_zones()))
    said = ML.planned_thinnest_wall(rules_only, held=facts["thin_walls_held"])
    assert said["planned_size_mm"] == 2.0 and said["planned_through_wall"] == 0.75 and said["face"] == "Face_7"
    # nothing typed: the rules' own size and count, as before
    alone = ML.planned_thinnest_wall(rules_only)
    assert alone["planned_size_mm"] == 0.75 and alone["planned_through_wall"] == 2.0
    assert "held_by_your_size" not in alone and "warning" not in alone


def test_the_report_says_the_wall_count_held_never_a_count_of_zero_planned():
    from meshpipeline.render import mesh_report as MRP

    held = P.held_walls(_held_zones())

    def walls(tw):
        return dict(MRP._key_numbers({"surface": {"fea": {"elements": 19_000, "through_wall": tw}}}))["Walls"]

    assert walls({"ok": True, "min": 0.86, "needed": 0.75, "held": held}) == (
        "thinnest wall 0.86 elements across, held at the 2 mm you asked")      # CHAT-N6: one figure everywhere
    assert walls({"ok": False, "min": 0.6, "needed": 0.75, "held": held}) == "thinnest wall 0.6 elements across, 0.75 planned"
    assert walls({"ok": False, "min": 1.4, "needed": 2}) == "thinnest wall 1.4 elements across, 2 planned"
