"""AI-fea-11: the AI is shown each edge band and thin run as one row and decides it - refine, or a count through
the wall - and the rules apply that choice to every band of it."""
from __future__ import annotations

import json

import pytest

from meshpipeline.engines import fea_ai as FA

RECORD = {"faces": {}, "hot_spots": [], "thickness": {"min_mm": 0.4}}


def _zones() -> list[dict]:
    band = {"kind": "taper", "faces": ["F4", "F10"], "rule": "PLAN-fea-42", "capped": False}
    ball = {"kind": "wall_spot", "faces": ["F7"], "rule": "PLAN-fea-43", "capped": False, "run": "RF7_1",
            "size_m": 0.0005, "reach_m": 0.001, "thickness_m": 0.001, "radius_m": 0.003}
    return [
        {**band, "id": "BF4_1_1", "size_m": 0.0002, "reach_m": 0.002, "thickness_m": 0.0004},
        {**band, "id": "BF4_1_2", "size_m": 0.0004, "reach_m": 0.006, "thickness_m": 0.0008},
        {**ball, "id": "RF7_1_1_1", "at_m": [0.010, 0.0, 0.0]},
        {**ball, "id": "RF7_1_1_2", "at_m": [0.013, 0.002, 0.0]},
        {"id": "W1", "kind": "wall", "faces": ["F1"], "size_m": 0.001, "reach_m": 0.002, "thickness_m": 0.002,
         "rule": "PLAN-fea-3", "capped": False},
    ]


def _brief(zones):
    return FA.brief(RECORD, {}, zones, diag_m=0.1, limit=1_000_000)


def test_an_edge_band_and_a_thin_run_are_each_one_row_the_model_can_choose():
    b = _brief(_zones())
    rows = {r["id"]: r for r in b["zones"]}
    assert set(rows) == {"BF4_1", "RF7_1", "W1"}                       # never a row a band or a ball
    edge, run = rows["BF4_1"], rows["RF7_1"]
    assert edge["kind"] == "edge_band" and edge["faces"] == ["F4", "F10"] and edge["bands"] == 2
    assert edge["wall_mm"] == [pytest.approx(0.4), pytest.approx(0.8)] and edge["reach_mm"] == pytest.approx(6.0)
    assert run["kind"] == "thin_run" and run["box_mm"][0][0] == pytest.approx(10.0)
    assert run["box_mm"][1][0] == pytest.approx(13.0)
    assert "trailing edge" in b[FA.BANDS_KEY] and "through_wall" in b[FA.BANDS_KEY]
    plain = _brief([z for z in _zones() if z["id"] == "W1"])
    assert FA.BANDS_KEY not in plain and [r["id"] for r in plain["zones"]] == ["W1"]   # asked what it always was


def test_the_count_through_the_wall_is_offered_only_with_a_band():
    def item(tool):
        return tool["function"]["parameters"]["properties"]["zones"]["items"]["properties"]
    assert "through_wall" not in item(FA.decision_tool())
    assert item(FA.decision_tool(with_bands=True))["through_wall"]["enum"] == [2, 3, 4]


def _answer(zones):
    return json.dumps({"analysis": "static", "matters": "the trailing edge", "zones": zones, "features": [],
                       "joints": [], "target_elements": 0, "target_min": 0, "target_max": 0, "words": ["ok"]})


def test_a_count_is_taken_on_a_band_row_only_and_from_the_declared_counts():
    b = _brief(_zones())
    d, notes = FA.validate(_answer([
        {"id": "BF4_1", "priority": "standard", "reason": "finer along the trailing edge", "through_wall": 4},
        {"id": "RF7_1", "priority": "refine", "reason": "asked 2", "through_wall": 2},
        {"id": "W1", "priority": "refine", "reason": "a wall", "through_wall": 4},
        {"id": "BF4_1_1", "priority": "refine", "reason": "a band alone"}]), b)
    assert d["zones"]["BF4_1"] == {"priority": "refine", "reason": "finer along the trailing edge", "through": 4}
    assert d["zones"]["RF7_1"]["priority"] == "standard"                # the rules' own 2
    assert d["zones"]["W1"] == {"priority": "refine", "reason": "a wall"}
    assert "BF4_1_1" not in d["zones"] and any("W1" in n for n in notes) and any("BF4_1_1" in n for n in notes)
    d, notes = FA.validate(_answer([{"id": "BF4_1", "priority": "refine", "reason": "r", "through_wall": 7}]), b)
    assert d["zones"]["BF4_1"] == {"priority": "refine", "reason": "r"} and any("7" in n for n in notes)


def test_the_choice_is_applied_to_every_band_of_the_edge_and_said_once():
    zones = _zones()
    decision = {"zones": {"BF4_1": {"priority": "refine", "reason": "the trailing edge", "through": 4}},
                "features": {}}
    out, applied = FA.apply_zones(zones, decision, RECORD, diag_m=0.1)
    got = {z["id"]: z for z in out}
    assert got["BF4_1_1"]["size_m"] == pytest.approx(0.0001) and got["BF4_1_2"]["size_m"] == pytest.approx(0.0002)
    assert got["BF4_1_1"]["wall_elements"] == pytest.approx(4.0) and got["BF4_1_1"]["ai"] == "refine"
    assert [z["size_m"] for z in out if z["id"].startswith("R") or z["id"] == "W1"] == [0.0005, 0.0005, 0.001]
    rows = [a for a in applied if a["id"] == "BF4_1"]
    assert len(applied) == 1 and rows[0]["rule"] == "AI-fea-11" and "4 elements through the wall" in rows[0]["words"]
    # refine with no count: 3 through the wall along the run, every ball of it
    out, applied = FA.apply_zones(zones, {"zones": {"RF7_1": {"priority": "refine", "reason": "r"}}, "features": {}},
                                  RECORD, diag_m=0.1)
    balls = [z for z in out if z["id"].startswith("R")]
    assert all(z["size_m"] == pytest.approx(0.001 / 3, rel=1e-3) for z in balls) and len(applied) == 1


def test_a_band_choice_is_kept_on_a_change_run():
    prev = {"status": "used", "decision": {"zones": {"BF4_1": {"priority": "refine", "reason": "r", "through": 4}},
                                           "features": {}}}
    ids = {z["id"] for z in _zones()} | {g for g in (FA.band_of(z) for z in _zones()) if g}
    now = FA.section({"zones": {}, "features": {}}, [], status="used", key="k")
    assert FA.carried(now, prev, zone_ids=ids)["decision"]["zones"]["BF4_1"]["through"] == 4


def test_a_count_asked_for_one_place_is_set_there_and_not_on_every_wall():
    """AI-fea-12."""
    from meshpipeline.engines import control_appliers as CA
    decision = {"zones": {"BF4_1": {"priority": "refine", "reason": "r", "through": 4}}, "features": {}}
    out, applied = FA.apply_zones(_zones(), decision, RECORD, diag_m=0.1)
    asked = {"wall_elements": {"id": "c1", "value": 4, "choice": "", "place": "the trailing edge"}}
    placed = FA.placed_controls(applied, asked)
    assert "4 elements through the wall along 1 thin edge" in placed["wall_elements"]
    assert "the trailing edge" in placed["wall_elements"]
    knobs = {"zones": out, "growth": 1.3, "gentle": False}
    got = CA.apply("fea_solid", {"controls": asked}, knobs, placed=placed)["wall_elements"]
    assert got["status"] == "applied" and got["placed"] and "value" not in got
    sizes = {z["id"]: z["size_m"] for z in knobs["zones"]}
    assert sizes["W1"] == 0.001 and sizes["BF4_1_1"] == pytest.approx(0.0001)   # the other wall keeps its 2
    assert CA.asked_count({"controls": {"wall_elements": got}}) is None
    # nothing placed (another count than asked, or no place named): the whole mesh, as it always was
    assert FA.placed_controls(applied, {"wall_elements": {"value": 3, "place": "the trailing edge"}}) == {}
    assert FA.placed_controls(applied, {"wall_elements": {"value": 4, "place": ""}}) == {}
    assert FA.placed_controls([], asked) == {}
    knobs = {"zones": [dict(z) for z in _zones()], "growth": 1.3, "gentle": False}
    got = CA.apply("fea_solid", {"controls": asked}, knobs, placed={})["wall_elements"]
    assert got["status"] == "nearest" and got["value"] == 4
    assert {z["id"]: z["size_m"] for z in knobs["zones"]}["W1"] == pytest.approx(0.0005)
