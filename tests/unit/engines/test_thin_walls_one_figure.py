# Responsibility: Verify CHAT-N6 (dev, 12 Dec, d64996e70, exercise_jion, "FEA please, static stress, 2 mm on the whole
#       part"): after the run one screen said three figures for one wall - the result note the PLANNED "0.76 through the
#       1.52 mm wall" (and said the size held twice), the panel "0.9", the chat "0.86 ... Target: 2". Now: the note says
#       it once, from the mesh (0.86 through the 1.68 mm spot at Face_7, how many walls get fewer than 2, the way to
#       refine); every screen rounds the count alike; the chat is told the user's size was held, never a missed target;
#       the plan step's facts say the size held and the count it gives; the close-up hides CAD edges behind the part
#       and is told to make no edge claims without a measure. A count asked through the walls (thin2) is untouched.
# Boundaries: made-up records and plans; pure, no mesh run and no model.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import fea_plan as P

THIN, THICK, TYPED = 0.00152, 0.008, 0.002     # m: the plan's 1.52 mm thin spot, an 8 mm wall, "2 mm on the whole part"
WHOLE = {"Part_1": {"min_m": TYPED, "max_m": TYPED, "whole": True}}


def _zones() -> list[dict]:
    return [{"id": "T7_1", "kind": "wall_spot", "faces": ["Face_7"], "size_m": THIN / P.WALL_ELEMENTS,
             "reach_m": THIN, "rule": "PLAN-fea-3", "thickness_m": THIN, "capped": False, "radius_m": 0.003,
             "at_m": [0.004, -0.032, 0.009]},
            {"id": "W2", "kind": "wall", "faces": ["Face_2"], "size_m": THICK / P.WALL_ELEMENTS, "reach_m": THICK,
             "rule": "PLAN-fea-3", "thickness_m": THICK, "capped": False}]


def _held() -> dict:
    held = P.held_walls(P.user_sized(_zones(), WHOLE))
    assert held is not None
    return {**held, "walls": 57}                                 # the dev part: 57 walls held under 2


def _fea(**more) -> dict:
    """quality.fea as the FEA adapter keeps it for the dev run: 0.86 measured at the 1.68 mm spot on Face_7."""
    least = {"face": "Face_7", "thickness_mm": 1.6839, "elements": 0.86, "spot": True}
    return {"plan": True, "through_wall_min": 0.86, "through_wall_held": _held(),
            "rules": {"through_wall": {"min": 0.86, "needed": 2, "walls": 60, "least": least, "fewer": 57,
                                       "short": [{**least, "zone": "T7_3", "needed": 2, "ok": False}]}}, **more}


def test_one_figure_everywhere_two_significant_figures():
    from meshpipeline.contracts.narration import wall_across, wall_count
    assert [wall_count(x) for x in (0.86, 0.855, 2.56, 1.84, 12.4, 2.0, 1.0)] == [
        "0.86", "0.85", "2.6", "1.8", "12", "2", "1"]
    assert wall_across(0.86) == "0.86 elements across" and wall_across(1.0) == "1 element across"
    assert wall_across(2.56) == "2.6 elements across"           # as before for counts over 1


def test_the_result_note_says_the_held_walls_once_from_the_mesh_measured():
    from meshpipeline.engines.verdict_limits import fea_limits, through_wall_built, words
    assert through_wall_built(_fea()) == {"through": 0.86, "thickness_mm": 1.6839, "face": "Face_7", "fewer": 57}
    rows = {r["key"]: r for r in fea_limits({"fea": _fea(), "element_order": 2})}
    said = words(rows["through_wall_held"])
    assert said == ("Thin walls: your 2 mm was held, so the thinnest gets about 0.86 elements through (1.68 mm wall at "
                    "Face_7); 57 walls get fewer than 2. Say \"2 elements through the thin walls\" to refine them."), said
    assert "0.76" not in said and said.count("held") == 1 and "as you asked" not in said
    # the plan's figure stays on the check's own row, marked planned
    assert "0.76 planned, at the 2 mm you asked" in rows["through_wall_min"]["label"]
    # an older record (no `least`/`fewer`): the place from the short wall with that count, no count of walls guessed
    old = _fea()
    old["rules"]["through_wall"] = {k: v for k, v in old["rules"]["through_wall"].items() if k not in ("least", "fewer")}
    said = P.held_walls_built_words(_held(), through_wall_built(old))
    assert said.startswith("your 2 mm was held, so the thinnest gets about 0.86 elements through (1.68 mm wall at "
                           "Face_7). Say"), said
    # nothing measured: the plan's words, marked planned
    assert P.held_walls_built_words(_held(), {}).startswith("Planned before the run: 2 mm held on the thin walls")


def test_a_count_asked_through_the_walls_is_untouched():
    from meshpipeline.engines.verdict_limits import fea_limits, through_wall_planned
    asked = _fea(through_wall_asked=2, through_wall_min=2.0)
    assert through_wall_planned(asked) == (2, pytest.approx(1.8), ", as your notes ask")
    assert "through_wall_held" not in {r["key"] for r in fea_limits({"fea": asked, "element_order": 2})}


def _index() -> dict:
    return {"faces": {"Face_7": {"centre_mm": [4.0, -32.0, 9.0], "walls_short": [
        {"thickness_mm": 1.6839, "elements": 0.86, "needed": 2, "ok": False, "spot": True}]}},
        "through_wall": {"min": 0.86, "needed": 2, "walls": 60}}


def test_after_the_run_the_chat_is_told_the_users_size_was_held_never_a_target_missed():
    from meshpipeline.application import mesh_lookup as ML
    from meshpipeline.application import run_context as RC
    viewer = {"surface": {"place_index": _index(), "fea": {"through_wall": {
        "ok": True, "min": 0.86, "needed": 0.76, "held": _held(), "words": "As planned - your 2 mm was held"}}}}
    index = ML.index_of(viewer)
    seen = ML.overview(index)
    whole = seen["through_wall_whole_mesh"]
    assert whole["min"] == 0.86 and whole["where"] == "a thin spot on Face_7" and "needed" not in whole, whole
    held = whole["your_size_held"]
    assert held["your_size_mm"] == 2.0 and held["planned_through_wall"] == 0.76 and held["walls_held"] == 57
    assert "never call 2 a target" in held["what_this_is"]
    assert "walls_short_of_their_count" not in seen
    assert all("needed" not in w for w in seen["walls_under_2_at_your_size"])
    block = {"measured": {"through_the_wall": dict(viewer["surface"]["fea"]["through_wall"])},
             "asks": [{"label": "Elements through the thinnest wall (0.76 planned, at the 2 mm you asked)"}]}
    RC.place_wall_figures(block, seen)
    assert block["thinnest_wall_is_at"]["your_size_held"] == held
    tw = block["measured"]["through_the_wall"]
    assert tw["your_size_held"] == held and "held" not in tw and tw["min"] == 0.86
    assert block["asks"][0]["your_size_held"] == held
    # nothing typed: the rule's count stays the figure's aim, as before
    plain = ML.overview(ML.index_of({"surface": {"place_index": _index()}}))
    assert plain["through_wall_whole_mesh"]["needed"] == 2 and "walls_short_of_their_count" in plain


def test_the_plan_steps_facts_say_the_typed_size_held_and_the_count_it_gives(monkeypatch):
    """N6 (d): the plan step said "2 elements through the thinnest wall ... 0.7603 mm ... a finer local size" beside the
    card's "2 mm held: about 0.76 through". The part facts the plan step's reply is written from (reply_writer.part_facts,
    plan_reply.say) say the size held, its count and the rules' finer size only as theirs."""
    from meshpipeline.agents.intake import reply_writer as RW
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.application import mesh_lookup as ML
    from meshpipeline.application import part_matches as PM
    from meshpipeline.application import plan_cost as PC
    plan = {"zones": P.user_sized(_zones(), WHOLE), "base_size_m": 0.002, "estimate": {"elements": 19_000},
            "element": {"order": 2}, "user_sizes": {"Part_1": {**WHOLE["Part_1"], "set_m": 0.002}}}
    monkeypatch.setattr(GC, "read_check", lambda _sid: {"facts": {}})
    monkeypatch.setattr(PM, "parts_seen", lambda _c: None)
    monkeypatch.setattr(ML, "kept_plan", lambda _sid: {**PC.zones_kept(plan), "with_your_notes": True})
    monkeypatch.setattr(ML, "costed_held_walls", lambda _sid: None)
    wall = RW._check_facts("sess")["thinnest_wall"]
    assert wall["held_by_your_size"] is True and wall["planned_size_mm"] == 2.0, wall
    assert wall["planned_through_wall"] == 0.76 and wall["mm"] == 1.52 and wall["face"] == "Face_7", wall
    assert wall["rules_size_mm"] == 0.76 and wall["warning"].startswith("2 mm held on the thin walls as you asked")


def test_the_close_up_hides_cad_edges_behind_the_part_and_makes_no_edge_claims():
    from meshpipeline.application import mesh_closeup as MCL
    from meshpipeline.render import mesh_closeup as MC
    # a square face facing the camera at depth 0; one CAD edge on it, one 5 mm behind it, one beside it
    verts = [np.array([[-2.0, -2.0], [2.0, -2.0], [2.0, 2.0], [-2.0, 2.0]])]
    depths = [np.zeros(4)]
    on = [[-1.0, 0.0, 0.0], [1.0, 0.0, 0.0]]
    behind = [[-1.0, 1.0, -5.0], [1.0, 1.0, -5.0]]
    beside = [[2.5, -1.0, -5.0], [2.5, 1.0, -5.0]]
    def drawn(seg) -> int:
        return len(MC._seen_pieces(np.array([seg]), verts, depths, 3.0))

    assert drawn(on) > 0 and drawn(behind) == 0 and drawn(beside) > 0
    assert "never say element edges cross, miss, cut or fail to trace a CAD edge" in MCL.SYSTEM
    assert "not measured" in MCL.TOOL["function"]["parameters"]["properties"]["against_cad"]["description"]
