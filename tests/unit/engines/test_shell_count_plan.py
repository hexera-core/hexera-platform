"""SHMESH-192: the part-wide count plan (engines/gmsh/shell_count_plan) on small drafts."""
from __future__ import annotations

from meshpipeline.engines.gmsh import shell_count_plan as CP


def _face(fid, sides, size=3.0):
    return {"id": fid, "four_sided": bool(sides), "sides": sides, "default": {"size_mm": size},
            "edges": sorted({e for s in sides or [] for e in s})}


def _edge(eid, length, faces):
    return {"id": eid, "length_mm": float(length), "faces": faces, "free": len(faces) == 1}


def _two_panels(far=13.0):
    """Two four-sided faces side by side sharing E3; the far side E6 is longer than the near side E1."""
    faces = [_face("F1", [["E1"], ["E2"], ["E3"], ["E4"]]), _face("F2", [["E3"], ["E5"], ["E6"], ["E7"]])]
    edges = [_edge("E1", 10, ["F1"]), _edge("E2", 6, ["F1"]), _edge("E3", 10, ["F1", "F2"]), _edge("E4", 6, ["F1"]),
             _edge("E5", 6, ["F2"]), _edge("E6", far, ["F2"]), _edge("E7", 6, ["F2"])]
    return {"faces": faces, "edges": edges, "holes": [], "strips": []}


def test_opposite_sides_agree_across_a_run_of_faces():
    got = CP.solve(_two_panels())
    assert got is not None
    n = got["counts"]
    assert n["E1"] == n["E3"] == n["E6"]
    assert n["E2"] == n["E4"] and n["E5"] == n["E7"]
    assert set(got["faces"]) == {"F1", "F2"}
    assert got["said"]["rows_faces"] == 2


def test_sides_too_unlike_are_not_forced_to_one_count():
    got = CP.solve(_two_panels(far=30.0))
    assert got is not None
    assert "F2" not in got["faces"]
    assert got["counts"]["E6"] > got["counts"]["E3"]
    # the edge between a face laid as rows and one that is not is even (the quad mesher meshes to it)
    assert got["counts"]["E3"] % 4 == 2


def test_a_count_the_quad_mesher_meshes_to_is_two_over_a_multiple_of_four():
    d = _two_panels(far=30.0)
    d["faces"][1]["default"]["size_mm"] = 1.0       # (F2 is not rows: its edges aim at 6, 13... and 30)
    got = CP.solve(d)
    assert got is not None and "F2" not in got["faces"]
    for e in ("E3", "E5", "E6", "E7"):
        assert got["counts"][e] % 4 == 2


def test_an_edge_of_a_face_that_has_not_four_sides_is_even():
    d = _two_panels()
    d["faces"].append({"id": "F3", "four_sided": False, "sides": None, "default": {"size_mm": 3.0},
                       "edges": ["E1", "E8", "E9"]})
    d["edges"][0]["faces"] = ["F1", "F3"]
    d["edges"] += [_edge("E8", 9, ["F3"]), _edge("E9", 9, ["F3"])]
    got = CP.solve(d)
    assert got is not None
    assert all(got["counts"][e] % 2 == 0 for e in ("E1", "E8", "E9"))


def test_a_face_with_a_hole_is_left_out_and_its_rim_is_not_counted():
    d = _two_panels()
    d["holes"] = [{"id": "H1", "face": "F2", "edges": ["E9"]}]
    d["edges"].append(_edge("E9", 9.4, ["F2"]))
    got = CP.solve(d)
    assert got is not None
    assert "E9" not in got["counts"] and "F2" not in got["faces"] and "F1" in got["faces"]
    assert got["counts"]["E3"] % 4 == 2


def test_the_users_shortest_and_longest_edge_bound_the_counts():
    got = CP.solve(_two_panels(), low_mm=2.0, high_mm=4.0)
    assert got is not None
    for e, L in (("E1", 10.0), ("E6", 13.0), ("E2", 6.0)):
        assert 2.0 - 1e-9 <= L / got["counts"][e] <= 4.0 + 1e-9


def test_a_strips_wished_rows_stand_and_come_back_in_the_plan():
    d = _two_panels()
    plan = {"strips": {"F1": {"rows": 3}}}
    said = CP.add_to(plan, d)
    assert said is not None and said["strips_rows"] == 1
    # (F1's ends are its shorter pair, E2 and E4)
    assert plan["counts"]["E2"] == plan["counts"]["E4"] == plan["strips"]["F1"]["rows"]
    assert plan["faces"]["F1"] == {"mapped": True}


def test_nothing_to_plan_is_no_plan():
    assert CP.solve({"faces": [], "edges": [], "holes": []}) is None
    plan = {"strips": {}}
    assert CP.add_to(plan, {"faces": [], "edges": [], "holes": []}) is None and "counts" not in plan


def test_a_run_of_edges_the_mesher_joins_is_counted_as_one_edge():
    """E1 is cut in two pieces in line (E1 and E8) at a point nothing else meets: one count for the run."""
    d = _two_panels()
    d["faces"][0]["sides"][0] = ["E1", "E8"]
    d["edges"][0] = {**_edge("E1", 4, ["F1"]), "ends": [[0, 0, 0], [4, 0, 0]], "dirs": [[1, 0, 0], [1, 0, 0]]}
    d["edges"].append({**_edge("E8", 6, ["F1"]), "ends": [[4, 0, 0], [10, 0, 0]], "dirs": [[1, 0, 0], [1, 0, 0]]})
    got = CP.solve(d)
    assert got is not None and got["said"]["runs_joined"] == 1
    assert got["counts"]["E1"]["run"] == ["E1", "E8"] and "E8" not in got["counts"]
    assert got["counts"]["E1"]["count"] == got["counts"]["E3"] == got["counts"]["E6"]


def test_edges_meeting_at_a_corner_stay_two_edges():
    d = _two_panels()
    d["edges"][0] = {**_edge("E1", 10, ["F1"]), "ends": [[0, 0, 0], [10, 0, 0]], "dirs": [[1, 0, 0], [1, 0, 0]]}
    d["edges"][1] = {**_edge("E2", 6, ["F1"]), "ends": [[10, 0, 0], [10, 6, 0]], "dirs": [[0, 1, 0], [0, 1, 0]]}
    got = CP.solve(d)
    assert got is not None and got["said"]["runs_joined"] == 0
    assert isinstance(got["counts"]["E1"], int) and isinstance(got["counts"]["E2"], int)
