# Responsibility: Prove a mark on a finished shell changes the mesh at the mark, the way asked, and nowhere else (docs/RULES.md VER-shmark1..4): asks sized from what stood there, the finished plan kept, the change made on the finished mesh, and the facts counted.
import json

import numpy as np
from tests.unit.engines.test_shell_region_tools import _plate, _round_hole_plate

from meshpipeline.engines import shell_mark as SM
from meshpipeline.engines import shell_places as SP
from meshpipeline.engines.gmsh import shell_region_tools as RT


def _mark(kind, ordinal=1, centre=(6.0, 6.0, 0.0), r_mm=3.0, **ask):
    return {"ordinal": ordinal, "ask": {"kind": kind, **ask}, "center_m": [v / 1000.0 for v in centre],
            "radius_m": r_mm / 1000.0, "picked": False, "faces": [], "change_of": "J1", "words": kind}


# VER-shmark1: what a relative ask means at the mark

def test_finer_and_coarser_are_shares_of_the_size_measured_there():
    assert SM.resolve({"kind": "finer"}, 2.4) == (1.2, "measured")
    h, _ = SM.resolve({"kind": "finer", "factor": 0.75}, 2.0)       # "a bit finer"
    assert abs(h - 1.4) < 1e-9
    assert SM.resolve({"kind": "coarser"}, 2.4) == (4.8, "measured")
    # (no measured size: the plan's standing size, never the global base)
    assert SM.resolve({"kind": "finer"}, None, 15.4) == (7.7, "planned")


def test_a_typed_size_wins_and_finer_is_never_coarser_than_what_stood():
    assert SM.resolve({"kind": "size", "size_mm": 3.0}, 1.0) == (3.0, "typed")
    h, _ = SM.resolve({"kind": "finer", "factor": 1.2}, 2.0)        # a bad factor still never coarsens
    assert h < 2.0
    h, _ = SM.resolve({"kind": "coarser", "factor": 0.9}, 2.0)
    assert h > 2.0
    assert SM.resolve({"kind": "finer"}, None, None) == (None, "")


def test_a_spot_place_is_sized_in_its_ball_from_the_measured_size_and_no_face_is_resized():
    rows = [{"size_mm": 15.4, "curve_mm": 1.27, "wall_mm": 3.0}, {"size_mm": 15.4, "wall_mm": 3.0}]
    owners = ["Mid_1", "Mid_2"]
    e = {"ask": "refine", "spot_m": [0.001, 0.056, -0.511, 0.0047], "at_mark_mm": 2.4, "quote": "finer here"}
    p = SP.spot_place(0, e, {"id": "F1", "name": "the plate"}, [0], rows, owners)
    assert p["spot"] and p["set_mm"] == 1.2 and p["before_mm"] == 2.4 and p["from"] == "measured"
    assert abs(p["radius_mm"] - 4.7) < 1e-9 and p["mids"] == ["Mid_1"]
    assert rows[0]["size_mm"] == 15.4                                # the plate keeps its size
    # (no measured size: the finest the plan stands at on its faces, its holes' size included)
    q = SP.spot_place(0, {**e, "at_mark_mm": None}, {"id": "F1"}, [0], rows, owners)
    assert q["set_mm"] == 0.635 and q["from"] == "planned"


def test_a_place_asked_finer_never_takes_its_holes_coarser():
    from meshpipeline.engines.gmsh import shell_adapter as sa
    places = {"places": [{"ask": "refine"}, {"ask": "size"}]}
    assert sa._place_ask(places, {"place": 0}) == "refine"
    assert sa._place_ask(places, {"place": 1}) == "size"
    assert sa._place_ask(places, {}) == ""


# VER-shmark2: the finished run's plan kept

def test_a_change_keeps_each_mid_face_at_the_size_it_was_built():
    applied = {"faces": [{"mid": "Mid_1", "size_mm": 15.4, "curve_mm": 1.27}, {"mid": "Mid_2", "size_mm": 9.0}]}
    kept = SM.plan_rows(applied)
    rows = [{"size_mm": 7.0, "curve_mm": 0.9}, {"size_mm": 8.0, "curve_mm": 1.0}, {"size_mm": 5.0}]
    assert SM.keep_rows(rows, ["Mid_1", "Mid_2", "Mid_3"], kept) == 2
    assert rows[0] == {"size_mm": 15.4, "curve_mm": 1.27}
    assert rows[1] == {"size_mm": 9.0}
    assert rows[2] == {"size_mm": 5.0}                                 # a face the finished run had not


def test_a_spot_entry_measured_on_the_finished_mesh():
    mesh = _plate(12, 12, tri_block=((0, 0), (0, 0)))
    req = {"places": {"entries": [{"ask": "refine", "spot_m": [0.006, 0.006, 0.0, 0.002]}, {"ask": "size"}]}}
    got = SM.with_measured(req, mesh)
    assert abs(got["places"]["entries"][0]["at_mark_mm"] - 1.0) < 0.05
    assert "at_mark_mm" not in got["places"]["entries"][1]
    assert "at_mark_mm" not in req["places"]["entries"][0]             # the requirements read are not changed


# VER-shmark3: which changes go the local route

def test_only_mark_asks_go_the_local_route_and_every_other_says_why():
    one = {"marks": [_mark("finer")], "other_notes": 0}
    assert SM.local_reasons(one, mode="on") == ""
    assert "switched off" in SM.local_reasons(one, mode="off")
    assert "whole part" in SM.local_reasons({**one, "other_notes": 1}, mode="on")
    assert "several bodies" in SM.local_reasons(one, mode="on", parts=2)
    assert "could not be read" in SM.local_reasons(one, mode="on", parent=False)
    assert "only a new mesh" in SM.local_reasons({"marks": [_mark("layers")], "other_notes": 0}, mode="on")
    assert SM.local_reasons({"marks": [], "other_notes": 0}, mode="on")


def test_the_rest_is_promised_kept_only_when_the_local_route_will_run():
    notes = [{"text": "make it finer here", "change_of": "J1",
              "mark": {"ordinal": 1, "center_m": [0, 0, 0], "radius_m": 0.004, "ask": {"kind": "finer"}}}]
    assert SM.promise_rest_kept(notes, mode="on")
    assert not SM.promise_rest_kept(notes, mode="off")
    assert not SM.promise_rest_kept([*notes, {"text": "and 3 mm overall", "change_of": "J1"}], mode="on")


def test_the_marks_are_kept_for_the_shell_run_and_counted_one_per_mark_or_note(tmp_path):
    notes = [{"text": "finer here", "change_of": "J1",
              "mark": {"ordinal": 1, "center_m": [0, 0, 0], "radius_m": 0.004, "ask": {"kind": "finer"}}},
             {"text": "coarser here", "change_of": "J1",
              "mark": {"ordinal": 2, "center_m": [0.1, 0, 0], "radius_m": 0.004, "ask": {"kind": "coarser"}}},
             {"text": "the first run's note"}]
    got = SM.write_marks(tmp_path, notes)
    assert got["job"] == "J1" and len(got["marks"]) == 2 and got["other_notes"] == 0
    assert SM.marks_in(tmp_path) == json.loads((tmp_path / SM.MARKS_FILE).read_text())
    assert SM.asked_count(got) == 2
    assert SM.write_marks(tmp_path, [{"text": "no change"}]) is None and not (tmp_path / SM.MARKS_FILE).exists()


def test_the_graded_size_is_the_edge_spacing_at_the_edge_and_the_target_inside():
    expr = RT.graded_size_expr(1.0, [([(0.0, 0.0)], 4.0)], 1.5)
    assert "4" in expr and "1" in expr and "0.5" in expr


def test_a_finer_hole_is_laid_again_round_with_rings_and_nothing_outside_moves():
    mesh, _n0 = _round_hole_plate()
    mesh = RT._consistent(mesh)
    h = SM.hole_at(mesh, (6.0, 6.0, 0.0), 2.0)
    assert h is not None and h["count"] == 16
    got = RT.apply_tool(mesh, None, "hole_size", {"hole": [h["nodes"][0]], "size_mm": h["spacing_mm"] / 2, "rings": 2})
    assert got.ok, got.note
    after = SM.hole_at(got.mesh, (6.0, 6.0, 0.0), 2.0)
    assert after["count"] == 32
    new, gone = RT.changed_elements(mesh, got.mesh)
    C = SM.centres(mesh)
    # (only elements near the hole were replaced; the plate's far corners are the same elements)
    assert all(np.linalg.norm(C[e][:2] - (6, 6)) < 6.0 for e in gone)
    assert RT._limits(got.mesh)["past"] <= RT._limits(mesh)["past"]


def test_a_spot_asked_coarser_is_redone_on_the_finished_mesh_with_the_rest_frozen():
    mesh = _plate(16, 16, tri_block=((0, 0), (0, 0)))
    mesh = RT._consistent(mesh)
    change = {"marks": [_mark("coarser", centre=(8.0, 8.0, 0.0), r_mm=3.0)], "other_notes": 0}
    new, info = SM.local(mesh, None, change, None)
    if info["route"] != "local":
        # (a change that would leave a clean grid with triangles or knots is not kept: the rebuild, said)
        assert "triangles or knots" in info["detail"], info
        return
    assert not SM.flaws_rise(mesh, info["region"], new, RT.changed_elements(mesh, new)[0], info["marks"][0]["laid"])
    fx = SM.facts(mesh, new, change, route="local", region=info["region"])
    before, after = fx["marks"][0]["size_mm"]
    assert after > 1.3 * before
    assert fx["changed_outside"] == 0 and fx["rest_kept"]
    assert fx["asked"] == 1


def test_a_rebuild_is_never_said_to_keep_the_rest_and_rows_get_the_measured_sizes():
    a = _plate(8, 8, tri_block=((0, 0), (0, 0)))
    b = _plate(8, 8, tri_block=((2, 4), (2, 4)))
    change = {"marks": [_mark("finer", centre=(3.0, 3.0, 0.0), r_mm=1.5)], "other_notes": 0}
    fx = SM.facts(a, b, change, route="rebuild", why="a note speaks of the whole part")
    assert fx["rest_kept"] is False and fx["route"] == "rebuild"
    rows = SM.rows_with_facts([{"ordinal": 1, "kind": "finer", "status": "partly"},
                               {"ordinal": 1, "kind": "finer", "status": "partly"}], fx)
    assert len(rows) == 1
    assert rows[0]["measured"][0]["what"] == "element size at the mark"
    assert rows[0]["facts"]["rest_kept"] is False


def test_a_hole_asked_finer_is_laid_in_rings_and_rows_with_no_more_triangles():
    # VER-shmark5: the rim at the size asked, rings round it and rows out to a loop of the kept mesh (the count change
    # in 2:1 rows) - no free fill scattering triangles
    mesh, _n0 = _round_hole_plate()
    mesh = RT._consistent(mesh)
    h = SM.hole_at(mesh, (6.0, 6.0, 0.0), 2.0)
    got = RT.apply_tool(mesh, None, "hole_size", {"hole": [h["nodes"][0]], "size_mm": h["spacing_mm"] / 2, "rings": 2})
    assert got.ok, got.note
    assert got.facts["laid"] in SM.LAID_IN_ROWS, got.note
    assert abs(SM.hole_at(got.mesh, (6.0, 6.0, 0.0), 2.0)["count"] - 32) <= 4
    new, gone = RT.changed_elements(mesh, got.mesh)
    assert not SM.flaws_rise(mesh, gone, got.mesh, new, got.facts["laid"])
    assert sum(1 for e in new if e >= len(got.mesh.quads)) <= sum(1 for e in gone if e >= len(mesh.quads))


def test_ring_band_widths_fill_the_depth_and_grow_by_one_ratio():
    best = RT._fill_widths(0.5, 4.0, 1.5)[0]
    step, wid = best
    assert abs(sum(wid) - 4.0) < 1e-6 and step < 1.6
    assert all(b / a <= step + 1e-9 for a, b in zip(wid, wid[1:], strict=False))


def test_better_quality_lays_a_triangle_patch_in_rows_and_says_how():
    # VER-shmark5: rows first; kept only when the area it changed has fewer triangles and knots
    mesh = RT._consistent(_plate(12, 10, tri_block=((4, 8), (3, 7))))
    change = {"marks": [_mark("quality", centre=(6.0, 5.0, 0.0), r_mm=1.5)], "other_notes": 0}
    new, info = SM.local(mesh, None, change, None)
    assert info["route"] == "local", info
    m = info["marks"][0]
    assert m["how"] == "rows" and m["laid"] in SM.LAID_IN_ROWS
    assert len(new.trias) < len(mesh.trias)


def test_a_spot_asked_finer_on_a_panel_is_a_grid_with_2_to_1_rows_and_no_triangles():
    mesh = RT._consistent(_plate(24, 24, tri_block=((0, 0), (0, 0))))
    change = {"marks": [_mark("finer", centre=(12.0, 12.0, 0.0), r_mm=1.0)], "other_notes": 0}
    new, info = SM.local(mesh, None, change, None)
    assert info["route"] == "local", info
    assert info["marks"][0]["laid"] == "grid", info["marks"][0]
    assert len(new.trias) == 0
    fx = SM.facts(mesh, new, change, route="local", region=info["region"])
    before, after = fx["marks"][0]["size_mm"]
    assert after < 0.8 * before and fx["changed_outside"] == 0


def test_a_spot_size_field_at_negative_coordinates_is_read_by_gmsh():
    # VER-shmark5 (lab, sh0001 rebuild): "z--511" killed the shell child (gmsh mathex parse error) - no mesh at all
    import gmsh

    from meshpipeline.engines.gmsh.shell_adapter import spot_size_expr
    expr = spot_size_expr(0.5, 1.4, (-1.0, -2.0, -511.18), 3.0)
    assert "--" not in expr
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("spot")
        gmsh.model.occ.addRectangle(-10, -10, 0, 20, 20)
        gmsh.model.occ.synchronize()
        f = gmsh.model.mesh.field.add("MathEval")
        gmsh.model.mesh.field.setString(f, "F", spot_size_expr(0.5, 1.4, (-1.0, -2.0, -0.5), 3.0))
        gmsh.model.mesh.field.setAsBackgroundMesh(f)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.model.mesh.generate(2)
        assert len(gmsh.model.mesh.getNodes()[0]) > 100
    finally:
        gmsh.finalize()


# VER-shmark6: told as far as it got, never "done" for no change, rows never skewed or one way only

def test_a_mark_that_got_less_far_than_asked_is_told_partly_with_how_far():
    fx = {"route": "local", "changed_outside": 0, "elements": [10, 9], "rest_kept": True,
          "marks": [{"ordinal": 1, "kind": "coarser", "size_mm": [1.0, 1.5]}],
          "marks_done": [{"ordinal": 1, "kind": "coarser", "size_mm": 2.0, "asked_mm": 2.0, "measured_mm": 1.0}]}
    row = SM.rows_with_facts([{"ordinal": 1, "kind": "coarser", "status": "done"}], fx)[0]
    assert row["status"] == "partly"
    assert "about 1.5 times coarser" in row["said"] and "too small" in row["said"]
    # (got there: done, nothing added)
    fx["marks"][0]["size_mm"] = [1.0, 1.9]
    assert SM.rows_with_facts([{"ordinal": 1, "kind": "coarser", "status": "done"}], fx)[0]["status"] == "done"
    # (held back by the surface's curve: said so)
    assert "curves" in SM.short_words("coarser", 1.0, 1.3, 2.0, curve=True)
    # (a hole's ask read from its rim spacing, not the size measured round the mark)
    assert SM.short_words("finer", 1.64, 0.78, 0.62, base=1.24) == ""


def test_better_quality_that_changed_nothing_is_never_told_done():
    words = SM.quality_kept_words(3, 1, True)
    assert words.startswith("Nothing was changed") and "3 triangles" in words and "try" in words
    fx = {"route": "local", "changed_outside": 0, "elements": [10, 10], "rest_kept": True,
          "marks": [{"ordinal": 1, "kind": "quality", "size_mm": [1.0, 1.0]}],
          "marks_done": [{"ordinal": 1, "kind": "quality", "how": "kept", "unchanged": True, "note": words}]}
    row = SM.rows_with_facts([{"ordinal": 1, "kind": "quality", "status": "done"}], fx)[0]
    assert row["status"] == "not_done" and row["said"] == words
    # (only smoothed: partly, said so)
    fx["marks_done"] = [{"ordinal": 1, "kind": "quality", "how": "evened out", "badness": [21.4, 18.2]}]
    row = SM.rows_with_facts([{"ordinal": 1, "kind": "quality", "status": "done"}], fx)[0]
    assert row["status"] == "partly" and row["said"].startswith("Only smoothed") and "21 -> 18" in row["said"]


def test_rows_more_skewed_than_the_mesh_allows_are_not_kept():
    import dataclasses
    mesh = RT._consistent(_plate(8, 8, tri_block=((0, 0), (0, 0))))
    ids = list(range(len(mesh.quads)))
    assert RT.skew_rise(mesh, ids, mesh, ids) == ""
    X = mesh.xyz.copy()
    X[:, 0] += 1.2 * X[:, 1]                         # every quad sheared hard: about 50 deg off square
    sheared = dataclasses.replace(mesh, xyz=X)
    assert "skewed" in RT.skew_rise(mesh, ids, sheared, ids)


def test_a_grid_lies_round_the_mark():
    sq = [(0, 0), (4, 0), (4, 4), (0, 4)]
    assert RT._covers(np.array([2.0, 2.0]), sq, 1.0)
    assert RT._covers(np.array([2.0, 2.0]), sq[::-1], 1.0)
    assert not RT._covers(np.array([3.6, 2.0]), sq, 1.0)
    assert not RT._covers(np.array([5.0, 2.0]), sq, 0.0)


def test_a_spot_asked_finer_changes_both_ways_and_coarser_grows_its_block():
    mesh = RT._consistent(_plate(24, 24, tri_block=((0, 0), (0, 0))))
    change = {"marks": [_mark("finer", centre=(12.0, 12.0, 0.0), r_mm=1.0)], "other_notes": 0}
    new, info = SM.local(mesh, None, change, None)
    assert info["route"] == "local", info
    assert "a 12 x 12 grid" in info["marks"][0]["note"], info["marks"][0]["note"]
    change = {"marks": [_mark("coarser", centre=(12.0, 12.0, 0.0), r_mm=3.0)], "other_notes": 0}
    new, info = SM.local(mesh, None, change, None)
    assert info["route"] == "local", info
    fx = SM.facts(mesh, new, change, route="local", region=info["region"])
    before, after = fx["marks"][0]["size_mm"]
    assert after > 1.6 * before
