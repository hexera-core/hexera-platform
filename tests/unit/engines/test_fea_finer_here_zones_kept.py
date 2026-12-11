# Responsibility: Verify VER-mark32 (c08 on the console, 11 Dec): a face of a delivered solid mesh asked "finer here" is
# sized by the place's own zone (the size asked, graded back to what the mesh had there); the rules' zones on that face
# (its hole's, its wall's) keep the size and reach the delivered mesh had, and so does the AI's refinement of them.
# Before, the hole wall's wall zone was brought to 0.56 mm and held it over its 8.35 mm reach, then grew to the base:
# 117,159 -> 917,293 elements, the thin spots 4 -> 1.5 mm.
# Boundaries: plan rows built here; no CAD file, no mesher, no driver run.
from __future__ import annotations

import pytest

from meshpipeline.engines import fea_ai as FA
from meshpipeline.engines import fea_part_sizes as PS
from meshpipeline.engines import fea_plan as P

#: the c08 hole wall as the rules plan it: its hole zone (refined by the AI to 1.12 mm) and its wall's through-thickness
#: zone (4.17 mm over an 8.35 mm reach), both on Face_12 alone; a wall zone on another face
HOLE = {"id": "H4", "kind": "hole", "faces": ["Face_12"], "size_m": 0.00112312, "reach_m": 0.003575,
        "rule": "PLAN-fea-4", "spot": "H4", "radius_m": 0.00715, "thickness_m": 0.00834828, "wall_elements": 3}
WALL = {"id": "W12", "kind": "wall", "faces": ["Face_12"], "size_m": 0.00417414, "reach_m": 0.00834828,
        "rule": "PLAN-fea-3", "thickness_m": 0.00834828}
OTHER = {**WALL, "id": "W3", "faces": ["Face_3"]}


def _hole_wall(**kw) -> dict:
    """The size row a "finer here" on Face_12 of the delivered mesh gets (fea_part_sizes._changed_area)."""
    return {"Pick_1": {"faces": ["Face_12"], "min_m": 0.00055735, "max_m": 0.00055735, "scale": 0.5,
                       "change_of": "run1", "there_m": 0.0011147, **kw}}


def test_the_rules_zones_on_a_face_asked_finer_keep_their_size_and_reach():
    out = {z["id"]: z for z in P.user_sized([HOLE, WALL, OTHER], _hole_wall())}
    for z in (HOLE, WALL, OTHER):
        assert out[z["id"]] == z                             # untouched: size, reach, no user's size on them
    area = out["UP1"]
    assert area["faces"] == ["Face_12"] and area["size_m"] == pytest.approx(0.00055735)
    assert area["graded_to_m"] == pytest.approx(0.0011147)
    # held on the face only, then the plan's growth straight back (three rows held put c08 at 241,317 elements)
    assert area["reach_m"] == P.GRADED_REACH * area["size_m"] == 0.0
    # the finest size on the face is the one asked, and only the place's own zone holds it (a few layers, graded back)
    on_face = [z for z in out.values() if z["faces"] == ["Face_12"]]
    assert min(z["size_m"] for z in on_face) == pytest.approx(0.00055735)
    assert [z["id"] for z in on_face if z["size_m"] < 0.0011] == ["UP1"]


def test_a_rules_zone_on_the_face_keeps_the_size_the_parts_own_size_gave_it():
    """The delivered plan held the zone to the user's size for the whole part (a 3 mm mesh: nothing under 1.5 mm); the
    change keeps it so - sized as off the place, exactly as the delivered mesh had it."""
    part = {"Part_1": {"min_m": 0.0015, "max_m": 0.003}}
    last = {z["id"]: z for z in P.user_sized([HOLE, WALL], part)}
    now = {z["id"]: z for z in P.user_sized([HOLE, WALL], {**_hole_wall(), **part})}
    assert now["H4"]["size_m"] == last["H4"]["size_m"] == pytest.approx(0.0015)
    assert now["W12"]["size_m"] == last["W12"]["size_m"]


def test_coarser_and_the_plan_step_still_size_the_rules_zones_on_the_face():
    """Unchanged: a face asked coarser raises the zones on it to the ask (VER-mark29), and "finer at the hole" asked
    before any mesh (no delivered mesh to grade back to) brings them to its size (PLAN-fea-36)."""
    coarser = _hole_wall(min_m=0.0089, max_m=0.0089, scale=2.0, there_m=0.00445)
    out = {z["id"]: z for z in P.user_sized([HOLE, WALL], coarser)}
    assert out["H4"]["size_m"] == pytest.approx(0.0089) and out["W12"]["size_m"] == pytest.approx(0.0089)
    plan_step = _hole_wall(change_of="")
    plan_step["Pick_1"].pop("there_m")
    out = {z["id"]: z for z in P.user_sized([HOLE, WALL], plan_step)}
    assert out["H4"]["size_m"] == pytest.approx(0.00055735) and out["W12"]["size_m"] == pytest.approx(0.00055735)
    assert out["UP1"]["reach_m"] == pytest.approx(P.AREA_REACH * 0.00055735)     # an area's own reach, as before


def _decision() -> dict:
    return {"analysis": "static", "matters": "the holes", "features": {}, "joints": [], "target_elements": 0,
            "target_min": 0, "target_max": 0, "target_mode": "", "words": ["The holes matter."],
            "zones": {"H4": {"priority": "refine", "reason": "Hole edge is a primary static stress raiser."}}}


def test_the_ai_refinement_on_a_place_changed_on_a_delivered_mesh_stays():
    """The change run set aside the AI's refinement of the hole (1.87 -> 1.12 mm, carried from the delivered plan,
    AI-fea-10) as "your notes ask finer there": past the place's few graded layers the hole went back to the rules'
    1.87 mm. On a change of a delivered mesh it stays; a place asked finer before any mesh still settles it."""
    rules = {**HOLE, "size_m": 0.00187187}
    rows = {"Pick_1": {"faces": ["Face_12"], "min_m": 0.00055735, "max_m": 0.00055735, "scale": 0.5,
                       "change_of": "run1", "target_m": 0.00055735, "there_m": 0.0011147, "there_low_m": 0.0011147,
                       "around_m": 0.0184, "kept": False, "name": "the round face"}}
    settled = PS.settled(rows)
    assert settled["Pick_1"]["change"] is True
    record = {"faces": {"Face_12": {}}, "bodies": 1, FA.SETTLED_KEY: settled,
              "hot_spots": [{"id": "H4", "type": "hole", "shape": "through hole", "radius_mm": 7.15,
                             "at_mm": [26, 45, 15]}]}
    zs, applied = FA.apply_zones([rules], _decision(), record, diag_m=0.184)
    assert zs[0]["size_m"] < 0.0015 and not any(a.get("settled_by") for a in applied)
    rows["Pick_1"].pop("change_of")
    record[FA.SETTLED_KEY] = PS.settled(rows)
    assert "change" not in record[FA.SETTLED_KEY]["Pick_1"]
    zs, applied = FA.apply_zones([rules], _decision(), record, diag_m=0.184)
    assert zs[0]["size_m"] == rules["size_m"] and applied[0]["settled_by"] == "PLAN-fea-36"
