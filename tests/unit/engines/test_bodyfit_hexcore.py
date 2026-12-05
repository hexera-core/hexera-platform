"""The hex core of the CAD-fitted route (LAD-cfd-23 / LAD-cfd-24): the cube sizes, the cut, the pinch repair, the
join split, the choice and its words, the per-route fallback to tetrahedra."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import hexcore as HX
from meshpipeline.engines.bodyfit import hexcore_block as HB


def _spec(**kw) -> dict:
    s = {"wall_m": 0.01, "far_m": 0.32, "min_m": 0.0005, "growth_rate": 0.15, "domain_min": [-1.0, -0.5, -0.5],
         "domain_max": [3.0, 0.5, 0.5], "layers": 5, "first_m": 0.001, "layer_growth": 1.2, "wake_m": 0.02,
         "wake_min": [0.0, -0.1, -0.1], "wake_max": [2.0, 0.1, 0.1], "flow_axis": 0, "flow_sign": 1,
         "wall_name": "body", "far_name": "farfield"}
    s.update(kw)
    return s


# ------------------------------------------------------------------------------------------- sizes (LAD-cfd-23)
def test_levels_reach_the_far_cell_and_never_past_it():
    assert HX.levels(0.01, 0.32) == 5
    assert HX.levels(0.01, 0.33) == 5          # never coarser than the far cell
    assert HX.levels(0.01, 0.0099) == 0
    assert HX.levels(0.01, 1e9) == HX.MAX_LEVELS


def test_block_counts_round_the_box_into_coarse_cubes():
    assert HX.block_counts([0, 0, 0], [3.2, 1.0, 0.31], 0.32) == [10, 3, 1]
    assert HX.block_counts([0, 0, 0], [0.01, 0.01, 0.01], 1.0) == [1, 1, 1]


def test_each_cube_size_reaches_to_where_the_tetrahedra_are_twice_its_edge():
    lv = HX.distance_levels(0.01, 0.15, 3)
    assert [k for _r, k in lv] == [3, 2, 1]
    r = [d for d, _k in lv]
    assert r == sorted(r)
    for d, k in lv:
        edge = 0.01 * 2 ** (3 - k)
        assert 0.01 + 0.15 * d == pytest.approx(2 * edge)


def test_the_wake_keeps_cubes_no_larger_than_its_cell():
    assert HX.wake_level(0.32, 0.02, 5) == 4                  # 0.32 / 2^4 = 0.02
    assert HX.wake_level(0.32, 0.03, 5) == 4
    assert HX.wake_level(0.32, 0.5, 5) == 0
    assert HX.wake_level(0.32, 1e-9, 5) == 5


def test_the_cut_leaves_a_band_its_first_cells_thick_at_its_thinnest():
    assert HX.BAND_FIRST_CELLS == 1.5                          # LAD-cfd-tmp4: the band grows from the top's size
    cut = HX.cut_distance(0.004, 0.01)
    assert cut == pytest.approx(0.004 + (HX.BAND_FIRST_CELLS - 0.366) * 0.01)
    # a kept cube of the wall cell, its face parallel to the wall: the band under it is BAND_FIRST_CELLS wall cells
    centre = cut + HX.HALF_DIAGONAL * 0.01
    assert centre - 0.005 - 0.004 == pytest.approx(HX.BAND_FIRST_CELLS * 0.01, abs=1e-5)
    taken = HX.cut_cells([0.01, 0.02, 0.05], [0.01, 0.01, 0.01], 0.004, 0.01)
    assert taken.tolist() == [True, True, False]              # 0.02 < 0.01534 + 0.00866


def test_the_band_top_is_the_wall_cell_unless_the_last_layer_is_too_thin():
    assert HX.top_size(0.01, 0.0) == 0.01
    assert HX.top_size(0.01, 0.002) == 0.01                   # the plan's usual last layer: no change
    # a last layer of 0.12 wall cells: the first tetrahedron must stand at most 0.12 / 0.30 = 0.4 wall cells tall
    top = HX.top_size(0.01, 0.002)
    assert top == 0.01
    top = HX.top_size(0.01, 0.0012)
    assert HX.FIRST_CELL_PER_SIZE * top == pytest.approx(0.0012 / HX.L3_FLOOR)
    assert HX.top_size(0.01, 0.0001) == pytest.approx(HX.TOP_MIN_SHARE * 0.01)   # never far finer than the tets
    assert HX.last_layer(_spec()) == pytest.approx(0.001 * 1.2 ** 4)
    assert HX.last_layer(_spec(layers=0)) == 0.0


def test_the_finest_cubes_reach_past_the_cut_under_a_deep_stack():
    plain = HX.distance_levels(0.01, 0.15, 3)
    assert HX.distance_levels(0.01, 0.15, 3, 0.02) == plain    # a usual cut is well inside the finest reach
    deep = HX.distance_levels(0.01, 0.15, 3, 0.2)
    assert deep[0] == (pytest.approx(0.2 + HX.JOIN_REACH * 0.01), 3)
    r = [d for d, _k in deep]
    assert r == sorted(r) and all(d >= 0.2 + HX.JOIN_REACH * 0.01 * 2 ** i for i, d in enumerate(r))


def test_plan_core_from_the_plan():
    c = HX.plan_core(_spec())
    assert c["levels"] == 5 and c["cube_max_m"] == pytest.approx(0.32)
    assert c["block_counts"] == [12, 3, 3]
    assert c["stack_m"] == pytest.approx(0.001 * (1.2 ** 5 - 1) / 0.2)
    assert c["cut_m"] == pytest.approx(c["stack_m"] + (HX.BAND_FIRST_CELLS - HX.FACE_MARGIN) * 0.01)
    assert c["top_m"] == 0.01
    assert c["wake_level"] == 4
    assert HX.plan_core(_spec(layers=0))["stack_m"] == 0.0


# ------------------------------------------------------------------------------------------- choice (LAD-cfd-24)
def test_the_cubes_are_chosen_on_an_open_box_that_grows():
    assert HX.choose(_spec()) == (True, "")


def test_cells_that_barely_grow_step_aside_to_tetrahedra():
    use, words = HX.choose(_spec(far_m=0.03))
    assert not use and "save nothing" in words


def test_a_body_on_the_ground_takes_the_cubes():
    assert HX.choose(_spec(ground={"name": "ground", "axis": 2, "side": "min", "at_m": -0.5})) == (True, "")


def test_the_floor_is_a_wall_face_of_the_cube_block():
    g = {"name": "ground", "axis": 2, "side": "min", "at_m": -0.5}
    assert HB.ground_face(_spec(ground=g)) == (2, 0)
    assert HB.ground_face(_spec()) is None
    text = HB.block_mesh_dict(_spec(ground=g), HX.plan_core(_spec()))
    assert "ground { type wall; faces ((0 3 2 1)); }" in text
    assert "(0 3 2 1)" not in text.split("ground {")[0]          # the floor is not also far field


def test_a_face_that_is_not_open_far_field_steps_aside():
    use, words = HX.choose(_spec(), ["farfield", "symmetry"])
    assert not use and "symmetry" in words


def test_the_finest_cube_is_the_wall_cell():
    c = HX.plan_core(_spec())
    assert c["cube_min_m"] == 0.01 and c["cube_max_m"] == pytest.approx(0.01 * 2 ** c["levels"])
    assert c["cube_max_m"] <= 0.32
    # the band: BAND_FIRST_CELLS wall cells at its thinnest
    assert c["cut_m"] == pytest.approx(c["stack_m"] + (HX.BAND_FIRST_CELLS - HX.FACE_MARGIN) * 0.01)


# ------------------------------------------------- the cubes follow the wall's size (LAD-cfd-tmp1), the band (tmp4)
def test_each_wall_triangle_asks_for_cubes_by_its_own_size():
    w = 0.016
    k = HX.size_class([0.02, 0.016, 0.009, 0.006, 0.004, 0.0005], w, max_finer=3)
    assert k.tolist() == [0, 0, 0, 1, 2, 3]          # floor(log2(wall / size)), never past the most halvings asked
    assert HX.size_class([0.0005], w, max_finer=0).tolist() == [0]   # 0: one cube size, the wall cell


def test_the_join_over_finer_triangles_is_the_band_grown_from_them():
    w, g = 0.016, 0.15
    grown = 1.0 - g * (HX.BAND_FIRST_CELLS - HX.FACE_MARGIN)
    assert HX.join_size(w / 4, g, w) == pytest.approx(w / 4 / grown)
    assert HX.join_size(w, g, w) == w                # never over the wall cell
    # the power-of-two step of the wall cell nearest that size, never finer than the triangles' own class
    assert [HX.join_level(k, w, g, 0.01) for k in (0, 1, 2)] == [0, 1, 2]
    assert HX.join_level(3, w, 0.6, 0.01) < 3        # a fast-growing band meets coarser cubes


def test_finer_cube_levels_reach_past_their_own_cut():
    w, g, n, stack = 0.016, 0.15, 5, 0.02
    assert HX.class_levels(w, g, n, 0, stack) == []   # the wall cell's own triangles: the plain levels serve them
    lv = HX.class_levels(w, g, n, 2, stack)
    assert [k for _r, k in lv] == [n + 2, n + 1]     # finest first, one level per halving
    r = [d for d, _k in lv]
    assert r == sorted(r)
    cut = HX.cut_distance(stack, HX.join_size(w / 4, g, w))
    assert all(d >= cut + HX.JOIN_REACH * w / 2 ** j for d, j in zip(r, (2, 1), strict=True))


def test_the_cut_follows_the_band_size_where_it_is_given():
    stack, w = 0.02, 0.016
    d, e = [0.035], [0.004]                           # a fine cube 15 mm over the stack
    assert HX.cut_cells(d, e, stack, w).tolist() == [True]                 # cut on the wall cell: too near
    assert HX.cut_cells(d, e, stack, w, size_m=[0.004]).tolist() == [False]  # on its own band size: kept
    assert HX.cut_cells(d, e, stack, w, size_m=[1.0]).tolist() == [True]     # never cut on more than the wall cell


def test_the_band_grows_to_the_wall_cell_within_its_grading_cells():
    assert HX.BAND_GRADE_CELLS > 0
    assert HX.band_grade_mm(16.0) == pytest.approx(HX.BAND_GRADE_CELLS * 16.0)
    assert HX.band_grade_mm(-1.0) == 0.0


def test_the_words_for_each_filler():
    assert "cubes" in HX.filler_words({"why": HX.WHY_CUBES, "cells": 250_000})
    assert "250 thousand" in HX.filler_words({"why": HX.WHY_CUBES, "cells": 250_000})
    assert HX.filler_words({"why": HX.WHY_RULE, "words": "x"}).startswith("Plain tetrahedra fill the air: x")
    assert "could not be built" in HX.filler_words({"why": HX.WHY_STOP})
    assert "clearly better" in HX.filler_words({"why": HX.WHY_WORSE})
    assert HX.filler_words(None) == ""


# ------------------------------------------------------------------------------------------- a small grid mesh
def _grid(n: int) -> dict:
    """An n x n x n grid of unit cubes as a polyMesh dict (cfd_cell_measures.read's keys); boundary faces last."""
    P = np.array([(i, j, k) for k in range(n + 1) for j in range(n + 1) for i in range(n + 1)], float)

    def pid(i, j, k):
        return i + (n + 1) * (j + (n + 1) * k)

    def cid(i, j, k):
        return i + n * (j + n * k)
    internal, boundary = [], []
    for k in range(n):
        for j in range(n):
            for i in range(n):
                c = cid(i, j, k)
                for ax in range(3):
                    for side in (0, 1):
                        o = [i, j, k]
                        o[ax] += side
                        u, w = [a for a in range(3) if a != ax]
                        q = []
                        for du, dw in ((0, 0), (1, 0), (1, 1), (0, 1)):
                            x = list(o)
                            x[u] += du
                            x[w] += dw
                            q.append(pid(*x))
                        nb = [i, j, k]
                        nb[ax] += 1 if side else -1
                        if 0 <= nb[ax] < n:
                            if side:
                                internal.append((q, c, cid(*nb)))
                        else:
                            boundary.append((q, c))
    faces = [f for f, _o, _n in internal] + [f for f, _o in boundary]
    own = np.array([o for _f, o, _n in internal] + [o for _f, o in boundary])
    nei = np.array([nb for _f, _o, nb in internal])
    size = np.full(len(faces), 4)
    return {"points": P, "verts": np.array(faces).ravel(), "start": np.arange(len(faces)) * 4, "size": size,
            "owner": own, "neighbour": nei, "n_cells": n ** 3}


def _cid(n, i, j, k):
    return i + n * (j + n * k)


def test_one_cube_cut_out_leaves_a_sound_surface():
    m = _grid(3)
    removed = np.zeros(27, bool)
    removed[_cid(3, 1, 1, 1)] = True
    f, _kept = HB.interface(m["owner"], m["neighbour"], removed)
    assert len(f) == 6
    assert not HB.pinched_faces(m["verts"], m["start"], m["size"], f).any()


def test_two_cubes_meeting_on_an_edge_are_pinched_and_repaired():
    n = 5
    m = _grid(n)
    removed = np.zeros(n ** 3, bool)
    a, b = _cid(n, 1, 1, 2), _cid(n, 2, 2, 2)
    removed[[a, b]] = True
    f, _kept = HB.interface(m["owner"], m["neighbour"], removed)
    assert HB.pinched_faces(m["verts"], m["start"], m["size"], f).any()
    out, rec = HB.cut_and_repair(m, removed, np.array([a, b]))
    assert out[[a, b]].all() and out.sum() > 2
    f, _kept = HB.interface(m["owner"], m["neighbour"], out)
    assert not HB.pinched_faces(m["verts"], m["start"], m["size"], f).any()
    assert rec["pinch_rounds"][-1] == 0


def test_two_cubes_meeting_at_a_corner_are_a_bow_tie():
    n = 5
    m = _grid(n)
    removed = np.zeros(n ** 3, bool)
    removed[[_cid(n, 1, 1, 1), _cid(n, 2, 2, 2)]] = True
    f, _kept = HB.interface(m["owner"], m["neighbour"], removed)
    bad = HB.pinched_faces(m["verts"], m["start"], m["size"], f)
    assert bad.sum() == 6                                     # the three faces of each cube at the shared corner


def _slanted_plate(n: int = 20):
    """A thin round plate at an odd angle in an n-grid (a knife edge the cubes meet on a slant) and the cut round it."""
    m = _grid(n)
    ijk = np.array([(i, j, k) for k in range(n) for j in range(n) for i in range(n)], float) + 0.5
    nrm = np.array([0.1888, -0.1984, 0.9618])
    nrm /= np.linalg.norm(nrm)
    c = np.array([10.1049, 9.4643, 10.3616])
    off = (ijk - c) @ nrm
    inside = np.linalg.norm(ijk - c - np.outer(off, nrm), axis=1) < 0.3 * n
    return m, inside & (np.abs(off) < 1.0853), np.where(inside & (np.abs(off) < 0.5))[0]


def test_a_pinch_on_a_slant_gives_way_locally_where_the_owner_only_repair_zips_along():
    m, removed, body = _slanted_plate()
    own, nei = m["owner"], m["neighbour"]
    # THE MECHANISM (the repair before 1 Dec): only the kept cube that owns a pinched face is taken out - on a stepped
    # slant that moves the pinch one cube along, round after round, and it grows (board prop12: 30 rounds, 91 faces
    # left; the founder's aircraft: 8 faces after 30 rounds)
    old = removed.copy()
    counts = []
    for _ in range(30):
        f, kept = HB.interface(own, nei, old)
        bad = HB.pinched_faces(m["verts"], m["start"], m["size"], f)
        counts.append(int(bad.sum()))
        if not bad.any():
            break
        old[np.unique(kept[bad])] = True
    assert counts[-1] > 0 and len(counts) == 30
    assert counts[3] == counts[1]                             # the same pinch, moved on
    # THE FIX: every kept cube round the pinched points goes at once - clean in one more round, far fewer cubes
    out, rec = HB.cut_and_repair(m, removed, body)
    f, _kept = HB.interface(own, nei, out)
    assert not HB.pinched_faces(m["verts"], m["start"], m["size"], f).any()
    assert rec["pinch_rounds"][-1] == 0 and len(rec["pinch_rounds"]) <= 3
    assert out.sum() < 0.5 * old.sum()
    assert rec["pinch_given_up"] == int(out.sum() - removed.sum()) - rec["island_cells"]
    assert 0 < rec["pinch_given_up_share"] < HB.PINCH_GIVE_UP_SHARE


def test_a_pinch_still_there_after_the_planned_rounds_goes_on_giving_way_locally():
    # LAD-cfd-tmp33: the slanted plate needs one round; with none planned the cut goes on round the pinch (it was a
    # stop for the whole core) and ends clean, giving up only a few cubes
    m, removed, body = _slanted_plate()
    out, rec = HB.cut_and_repair(m, removed, body, rounds=0)
    f, _kept = HB.interface(m["owner"], m["neighbour"], out)
    assert not HB.pinched_faces(m["verts"], m["start"], m["size"], f).any()
    assert rec["pinch_rounds"][-1] == 0 and rec["pinch_extra_rounds"] >= 1
    assert rec["local_cut_rule"] == HB.RULE_LOCAL_CUT
    assert rec["pinch_given_up_share"] < HB.PINCH_GIVE_UP_SHARE


def test_a_pinch_that_would_eat_the_core_is_still_the_stop(monkeypatch):
    m, removed, body = _slanted_plate()
    monkeypatch.setattr(HB, "PINCH_GIVE_UP_SHARE", -1.0)          # no room at all to give way
    _out, rec = HB.cut_and_repair(m, removed, body, rounds=0)
    assert rec["pinch_rounds"][-1] > 0 and "pinch_extra_rounds" not in rec


def test_a_cube_left_on_the_body_is_cut_there_not_a_stop():
    # LAD-cfd-tmp33: a cube touching the body that the distance cut kept is the band's - cut, not the whole core lost
    n = 5
    m = _grid(n)
    removed = np.zeros(n ** 3, bool)
    a, b = _cid(n, 1, 1, 1), _cid(n, 2, 1, 1)
    removed[a] = True
    out, rec = HB.cut_and_repair(m, removed, np.array([a, b]))
    assert out[a] and out[b]
    assert rec["body_cubes_cut"] == 1 and rec["local_cut_rule"] == HB.RULE_LOCAL_CUT


def test_point_cells_lists_every_cube_round_a_point():
    m = _grid(3)
    cells, start = HB.point_cells(m)
    centre = 1 + 4 * (1 + 4 * 1)                              # the grid point (1, 1, 1)
    assert sorted(cells[start[centre]:start[centre + 1]].tolist()) == sorted(
        _cid(3, i, j, k) for i in (0, 1) for j in (0, 1) for k in (0, 1))
    assert start[0 + 1] - start[0] == 1                       # a box corner has one cube


def test_a_cut_away_from_the_body_is_put_back():
    n = 5
    m = _grid(n)
    removed = np.zeros(n ** 3, bool)
    body, stray = _cid(n, 1, 1, 1), _cid(n, 3, 3, 3)
    removed[[body, stray]] = True
    out, rec = HB.cut_and_repair(m, removed, np.array([body]))
    assert out[body] and not out[stray]
    assert rec["shells"] == 1 and rec["restored_cells"] == 1


# ------------------------------------------------------------------------------------------- the join split
def _normal(P, v):
    return np.cross(P[v[1]] - P[v[0]], P[v[2]] - P[v[0]])


def test_a_square_becomes_two_triangles_in_its_plane_facing_its_way():
    P = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], float)
    tris = HB.split_face(np.array([0, 1, 2, 3]), P)
    assert len(tris) == 2
    for t in tris:
        assert _normal(P, t)[2] > 0
    assert sum(0.5 * np.linalg.norm(_normal(P, t)) for t in tris) == pytest.approx(1.0)


def test_an_outline_with_a_hanging_point_is_cut_with_no_new_point():
    P = np.array([[0, 0, 0], [0.5, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], float)
    tris = HB.split_face(np.arange(5), P)
    assert len(tris) == 3
    assert {int(x) for t in tris for x in t} == set(range(5))
    for t in tris:
        assert _normal(P, t)[2] > 1e-12
    assert sum(0.5 * np.linalg.norm(_normal(P, t)) for t in tris) == pytest.approx(1.0)


def test_wall_distance_is_exact_on_a_triangle():
    tri = np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]]], float)
    d = HB.WallDistance(tri)(np.array([[0.2, 0.2, 0.5], [2.0, 0.0, 0.0], [-1.0, -1.0, 0.0]]))
    assert d == pytest.approx([0.5, 1.0, np.sqrt(2.0)])


# ------------------------------------------------------------------------------------------- the fallback
class _Routes:
    def __init__(self, cubes: dict, tets: dict):
        self.out = {HX.CUBES: cubes, HX.TETS: tets}
        self.calls: list[str] = []

    def __call__(self, ws, route, spec, *, filler, **_kw):
        self.calls.append(filler)
        pm = ws / "constant" / "polyMesh"
        pm.mkdir(parents=True, exist_ok=True)
        (pm / "which").write_text(filler)
        return dict(self.out[filler], route=route)


CLEAN = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 0, "layer_area_full_pct": 90.0}
MISSED = {"mesh_ok": False, "fatal": [], "failed_checks": 1, "severe_non_ortho_faces": 0, "layer_area_full_pct": 90.0}


def _filled(tmp_path, routes, route="A"):
    (tmp_path / HX.CORE_DIR).mkdir(exist_ok=True)
    return HB.filled(routes, tmp_path, route, _spec(), bashrc="", deadline=0.0, threads=1)


def test_a_route_with_a_mesh_keeps_its_cubes_and_the_tetrahedra_never_run(tmp_path):
    r = _Routes(MISSED, CLEAN)
    e = _filled(tmp_path, r)
    assert r.calls == [HX.CUBES] and e["filler"] == HX.CUBES and e["filler_why"] == HX.WHY_CUBES


def test_a_stopped_hex_core_step_gives_the_tetrahedra_at_once(tmp_path):
    r = _Routes({"why": "hex core: stitchMesh rc 1"}, CLEAN)
    e = _filled(tmp_path, r)
    assert r.calls == [HX.CUBES, HX.TETS]
    assert e["filler"] == HX.TETS and e["filler_why"] == HX.WHY_STOP and "stitchMesh" in e["filler_words"]


def test_broken_cubes_on_the_last_route_are_rebuilt_with_tetrahedra(tmp_path):
    broken = dict(MISSED, fatal=["negative-volume cells"], failed_checks=3)
    r = _Routes(broken, CLEAN)
    e = _filled(tmp_path, r, route="B")
    assert r.calls == [HX.CUBES, HX.TETS]
    assert e["filler"] == HX.TETS and e["filler_why"] == HX.WHY_WORSE and e["other_filler"]["fatal"]
    assert (tmp_path / "constant" / "polyMesh" / "which").read_text() == HX.TETS
    r = _Routes(broken, CLEAN)
    assert _filled(tmp_path, r, route="A")["filler"] == HX.CUBES and r.calls == [HX.CUBES]   # B still to come


def test_an_a2_pass_keeps_its_thinning_for_the_weighing(tmp_path):
    (tmp_path / "bodyfit_collapse.json").write_text("{}")
    e = _filled(tmp_path, _Routes(MISSED, CLEAN), route="A2")
    assert (tmp_path / HX.CORE_DIR / e["hexcore_collapse"]).exists()


def _settle(tmp_path, entry, routes, route="A", left=1e9, oq_of=lambda ws: None):
    import time
    (tmp_path / HX.CORE_DIR).mkdir(exist_ok=True)
    pm = tmp_path / "constant" / "polyMesh"
    pm.mkdir(parents=True, exist_ok=True)
    (pm / "which").write_text(HX.CUBES)
    record: dict = {"routes": []}
    HB.settle(routes, tmp_path, route, entry, _spec(), record=record, bashrc="", deadline=time.monotonic() + left,
              threads=1, min_left=120, oq_of=oq_of)
    return record


def test_a_clean_delivered_cube_mesh_is_never_weighed(tmp_path):
    r = _Routes(CLEAN, CLEAN)
    entry = dict(CLEAN, filler=HX.CUBES)
    _settle(tmp_path, entry, r)
    assert r.calls == [] and entry["filler"] == HX.CUBES


def test_clearly_better_tetrahedra_replace_the_delivered_cubes(tmp_path):
    r = _Routes(CLEAN, CLEAN)
    entry = dict(MISSED, filler=HX.CUBES, route="A")
    rec = _settle(tmp_path, entry, r)
    assert r.calls == [HX.TETS]
    assert entry["filler"] == HX.TETS and entry["filler_why"] == HX.WHY_WORSE and entry["other_filler"]["failed_checks"] == 1
    assert (tmp_path / "constant" / "polyMesh" / "which").read_text() == HX.TETS
    assert rec["routes"][-1]["weighed"]


def test_a_near_tie_keeps_the_cubes_and_their_mesh(tmp_path):
    cubes = dict(MISSED, severe_non_ortho_faces=12, layer_area_full_pct=65.9, filler=HX.CUBES)
    tets = dict(MISSED, severe_non_ortho_faces=10, layer_area_full_pct=66.6)
    r = _Routes(CLEAN, tets)
    _settle(tmp_path, cubes, r)
    assert cubes["filler"] == HX.CUBES and "kept" in cubes["filler_compared"]
    assert (tmp_path / "constant" / "polyMesh" / "which").read_text() == HX.CUBES


def _oq(values):
    return lambda ws: values[(ws / "constant" / "polyMesh" / "which").read_text()]


def test_clean_cubes_with_slivers_lose_to_tetrahedra_without(tmp_path):
    r = _Routes(CLEAN, CLEAN)
    entry = dict(CLEAN, filler=HX.CUBES, route="A2")
    _settle(tmp_path, entry, r, route="A", oq_of=_oq({HX.CUBES: 0.003, HX.TETS: 0.25}))
    assert r.calls == [HX.TETS] and entry["filler"] == HX.TETS and entry["filler_why"] == HX.WHY_WORSE
    assert entry["other_filler"]["fill_min_orthogonal_quality"] == 0.003


def test_slivers_in_both_keep_the_cubes(tmp_path):
    r = _Routes(CLEAN, CLEAN)
    entry = dict(CLEAN, filler=HX.CUBES)
    _settle(tmp_path, entry, r, oq_of=_oq({HX.CUBES: 0.003, HX.TETS: 0.005}))
    assert entry["filler"] == HX.CUBES and "kept" in entry["filler_compared"]
    r = _Routes(CLEAN, CLEAN)
    entry = dict(CLEAN, filler=HX.CUBES)
    _settle(tmp_path, entry, r, oq_of=_oq({HX.CUBES: 0.2, HX.TETS: 0.3}))
    assert r.calls == []                     # clean and above the floor: never weighed


def test_no_time_left_keeps_the_cubes_unweighed(tmp_path):
    r = _Routes(CLEAN, CLEAN)
    entry = dict(MISSED, filler=HX.CUBES)
    _settle(tmp_path, entry, r, left=10)
    # the real clock only as the safety stop: said as the run's limit, recorded as a guard
    assert r.calls == [] and "time limit" in entry["filler_compared"] and entry["guard_tripped"] == "refill"


def test_the_weighing_is_decided_by_planned_work_not_the_clock(tmp_path, monkeypatch):
    # LAD-cfd-tmp26: a mesh too large to mesh again in its share of the job's stated time is not weighed, with all
    # the time in the world on the clock; a small one is
    from meshpipeline.engines.bodyfit import hexcore_block as HBk
    budget = 2100.0
    big = int(HBk.REFILL_CELLS_PER_S * HBk.REFILL_SHARE * budget) + 1
    r = _Routes(CLEAN, CLEAN)
    entry = dict(MISSED, filler=HX.CUBES, cells=big)
    (tmp_path / HX.CORE_DIR).mkdir(exist_ok=True)
    (tmp_path / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
    HB.settle(r, tmp_path, "A", entry, {**_spec(), "time_budget_s": budget}, record={"routes": []}, bashrc="",
              deadline=1e18, threads=1, min_left=120, oq_of=lambda ws: None)
    assert r.calls == [] and "too large to mesh twice" in entry["filler_compared"]
    small = dict(MISSED, filler=HX.CUBES, cells=1000)
    _settle(tmp_path, small, r)
    assert r.calls


def test_near_tie():
    base = {"fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 100, "layer_area_full_pct": 60.0}
    assert HX.near_tie(base, base)
    assert HX.near_tie(dict(base, severe_non_ortho_faces=110), base)       # 10% above
    assert not HX.near_tie(dict(base, severe_non_ortho_faces=111), base)
    assert HX.near_tie(dict(base, severe_non_ortho_faces=4), dict(base, severe_non_ortho_faces=0))   # 5 faces
    assert not HX.near_tie(dict(base, failed_checks=1), base)
    assert not HX.near_tie(dict(base, fatal=["open cells"]), base)
    assert not HX.near_tie(dict(base, layer_area_full_pct=58.9), base)
    assert HX.near_tie(dict(base, layer_area_full_pct=59.1), base)


def test_the_row_says_which_filler_delivered_and_why():
    by_rule = HB.filler_record({"hexcore": {"ok": False, "why": HX.WHY_RULE, "words": "w"}}, {"cells": 10})
    assert by_rule["filler"] == HX.TETS and by_rule["why"] == HX.WHY_RULE
    stopped = HB.filler_record({"hexcore": {"ok": False, "why": "blockMesh rc 1", "words": "w"}}, None)
    assert stopped["why"] == HX.WHY_STOP
    cubes = HB.filler_record({"hexcore": {"ok": True, "levels": 5}},
                             {"filler": HX.CUBES, "filler_why": HX.WHY_CUBES, "cells": 5,
                              "cell_types": {"hexahedra": 3, "tetrahedra": 2}})
    assert cubes["filler"] == HX.CUBES and cubes["cell_types"]["hexahedra"] == 3 and cubes["core"]["levels"] == 5
    assert "cubes" in cubes["sentence"]


# ------------------------------------------------------------------------------- route B: the join put back
_TET = np.array([[0.0, 0.0, 0.0], [0.01, 0.0, 0.0], [0.0, 0.01, 0.0], [0.0, 0.0, 0.01]])
_TET_FACES = ((0, 2, 1), (0, 1, 3), (1, 2, 3), (0, 3, 2))


def _tet_case(case, pts, join):
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True)
    HB.write_points(pm, pts)
    for name, cls, rows in (("faces", "faceList", [f"3({a} {b} {c})" for a, b, c in _TET_FACES]),
                            ("owner", "labelList", ["0"] * 4), ("neighbour", "labelList", [])):
        (pm / name).write_text(HB._HDR.format(cls=cls, extra="", obj=name)
                               + "\n".join([str(len(rows)), "(", *rows, ")"]) + "\n")
    HB.write_boundary(pm, [{"name": join, "nFaces": 1, "startFace": 0, "body": " type patch; nFaces 1; startFace 0; "},
                           {"name": "body", "nFaces": 3, "startFace": 1, "body": " type wall; nFaces 3; startFace 1; "}])


def test_join_points_the_layer_shrink_slid_are_put_back_on_the_cubes(tmp_path):
    from meshpipeline.engines import cfd_cell_measures as CM
    core = tmp_path / HX.CORE_DIR / "core"
    _tet_case(core, _TET + 1e-13, HX.JOIN_CORE)
    slid = _TET.copy()
    slid[[0, 1, 2]] += [4e-5, -3e-5, 2e-5]
    slid[3] += 1e-3                                   # off the join: the shrink's own move stays
    _tet_case(tmp_path, slid, HX.JOIN_BAND)
    out = HB.pin_join(tmp_path, {HX.SPEC_KEY: {"cube_min_m": 0.01}})
    assert out["join_points_put_back"] == 3
    got = CM.read(tmp_path)["points"]
    want = CM.read(core)["points"]
    assert np.array_equal(got[:3], want[:3])
    assert got[3] == pytest.approx(slid[3])


def test_a_join_point_slid_too_far_or_two_onto_one_is_not_put_back():
    truth = np.array([[0.0, 0, 0], [1.0, 0, 0]])
    with pytest.raises(ValueError, match="slid"):
        HB.pin_targets(truth + [0.3, 0, 0], truth, 0.25)
    with pytest.raises(ValueError, match="one point"):
        HB.pin_targets(np.array([[0.1, 0, 0], [0.05, 0, 0]]), truth, 0.25)
    with pytest.raises(ValueError, match="points"):
        HB.pin_targets(truth[:1], truth, 0.25)


# ------------------------------------------------------------------- when the tetrahedra are worth building (LAD-cfd-24)
def test_a_flagged_place_is_the_fills_from_the_layer_top_out():
    assert HX.in_fill([0.0005, 0.00095, 0.002], 0.001).tolist() == [False, True, True]


def test_the_tetrahedra_are_built_only_for_a_miss_the_fill_could_cause():
    missed = {"mesh_ok": True, "severe_non_ortho_faces": 3}
    assert HX.fill_may_cause(missed, "A", True)
    assert not HX.fill_may_cause(missed, "A", False)          # every flagged place inside the layers
    assert HX.fill_may_cause(missed, "A", None)                # nothing could be read: weighed, as before
    broken = {"mesh_ok": False, "fatal": ["negative volume"]}
    assert not HX.fill_may_cause(broken, "B", False) and HX.fill_may_cause(broken, "B", True)
    cover = {"mesh_ok": True, "severe_non_ortho_faces": 0, "layer_area_full_pct": 30.0}
    assert not HX.fill_may_cause(cover, "A", None)             # gmsh's own layers: the same with either filler
    assert HX.fill_may_cause(cover, "B", None)                 # snappy grows route B's layers on the band
    slivers = {"mesh_ok": True, "min_orthogonal_quality": 0.003}
    assert HX.fill_may_cause(slivers, "A", False)


def test_a_miss_inside_the_layers_is_not_weighed(tmp_path, monkeypatch):
    monkeypatch.setattr(HB, "fill_flagged", lambda ws, spec: False)
    calls = []

    def route_fn(ws, route, spec, *, filler, **kw):
        calls.append(filler)
        return {"route": route, "mesh_ok": True, "severe_non_ortho_faces": 0}
    entry = {"route": "A", "filler": HX.CUBES, "mesh_ok": True, "severe_non_ortho_faces": 4}
    HB.settle(route_fn, tmp_path, "A", entry, {}, record={}, bashrc="", deadline=1e18, threads=1, min_left=0,
              oq_of=lambda ws: 0.2)
    assert calls == [] and "inside the layers" in entry["filler_compared"]


# ------------------------------------------------------------------------- the floor under a body on the ground
def test_an_edge_on_the_floor_may_end_the_cut_surface():
    pts, verts, start, size = _two_cubes_side_by_side_faces()
    faces = np.arange(len(size))
    open_ok = np.isclose(pts[:, 2], 0.0)
    assert HB.pinched_faces(verts, start, size, faces).any()           # an open sheet is pinched in the air
    assert not HB.pinched_faces(verts, start, size, faces, open_ok).any()  # ... and sound where it ends on the floor


def test_the_floor_edges_of_a_big_core_read_as_32_bit_labels_are_still_the_floor_s():
    # LAD-cfd-914: the core's point labels are read 32-bit; on a core of 100 k points the edge keys (min x big + max)
    # wrapped, the ends read back from them were other points and the floor's own edges were taken for pinches (the
    # Windsor body on the ground: 145 'pinched' faces, every one a floor cube's side; 30 rounds, then no cubes at all)
    pts, verts, start, size = _two_cubes_side_by_side_faces()
    shift = 100_000
    big_pts = np.vstack([np.full((shift, 3), 5.0), pts])                 # the sheet's points labelled past 100 000
    v32 = (verts + shift).astype(np.int32)
    open_ok = np.isclose(big_pts[:, 2], 0.0)
    faces = np.arange(len(size))
    assert HB.PINCH_KEY_RULE == "LAD-cfd-914"
    assert not HB.pinched_faces(v32, start, size, faces, open_ok).any()
    assert HB.pinched_faces(v32, start, size, faces).any()                # still an open sheet in the air


def _two_cubes_side_by_side_faces():
    """The tops and the two outer sides of two unit cubes side by side on the floor z = 0 (a sheet that ends on it)."""
    pts = np.array([[x, y, z] for z in (0.0, 1.0) for y in (0.0, 1.0) for x in (0.0, 1.0, 2.0)], float)

    def pid(x, y, z):
        return int(z * 6 + y * 3 + x)
    quads = [[pid(0, 0, 1), pid(1, 0, 1), pid(1, 1, 1), pid(0, 1, 1)], [pid(1, 0, 1), pid(2, 0, 1), pid(2, 1, 1), pid(1, 1, 1)],
             [pid(0, 0, 0), pid(0, 0, 1), pid(0, 1, 1), pid(0, 1, 0)], [pid(2, 0, 0), pid(2, 1, 0), pid(2, 1, 1), pid(2, 0, 1)],
             [pid(0, 0, 0), pid(1, 0, 0), pid(1, 0, 1), pid(0, 0, 1)], [pid(1, 0, 0), pid(2, 0, 0), pid(2, 0, 1), pid(1, 0, 1)],
             [pid(0, 1, 0), pid(0, 1, 1), pid(1, 1, 1), pid(1, 1, 0)], [pid(1, 1, 0), pid(1, 1, 1), pid(2, 1, 1), pid(2, 1, 0)]]
    verts = np.array(sum(quads, []), np.int64)
    size = np.full(len(quads), 4)
    return pts, verts, np.cumsum(size) - size, size


def test_rims_chain_into_loops_and_nest_by_the_even_odd_rule():
    from meshpipeline.engines.bodyfit import hexcore_band as HBand
    T = np.array([[0, 1, 2], [0, 2, 3]])                     # a square: its rim is one loop of four edges
    E = HBand.boundary_edges(T)
    assert len(E) == 4
    (loop,) = HBand.chain_loops(E)
    assert sorted(loop.tolist()) == [0, 1, 2, 3]
    with pytest.raises(ValueError):
        HBand.chain_loops(np.array([[0, 1], [1, 2]]))         # a rim that does not close
    sq = lambda c, r: np.array([[c - r, c - r], [c + r, c - r], [c + r, c + r], [c - r, c + r]], float)  # noqa: E731
    # the cubes' edge round two wheels' contacts, and a second region inside a ring-shaped contact
    regions = HBand.nest_loops([sq(0, 10), sq(-5, 1), sq(5, 2), sq(5, 1)])
    assert regions == [(0, [1, 2]), (3, [])]


def test_route_b_layers_on_the_band_get_room_the_join_does_not_take():
    from meshpipeline.engines.bodyfit import runner as R
    spec = _spec(layers=5, first_m=0.001, layer_growth=1.2, wall_name="body")
    assert "maxThicknessToMedialRatio 0.3;" in R.snappy_layers_dict(spec)
    band = R.snappy_layers_dict(spec, band=True)
    assert f"maxThicknessToMedialRatio {HX.BAND_MEDIAL_RATIO:g};" in band
    assert f"slipFeatureAngle {HX.BAND_SLIP_ANGLE:g};" in band and "slipFeatureAngle 30;" in R.snappy_layers_dict(spec)


def test_a_sliver_is_judged_in_the_fill_only():
    assert HX.under_floor({"min_orthogonal_quality": 0.003})                       # nothing placed: the whole mesh
    assert not HX.under_floor({"min_orthogonal_quality": 0.003, "fill_min_orthogonal_quality": 0.1})
    assert HX.under_floor({"min_orthogonal_quality": 0.003, "fill_min_orthogonal_quality": 0.004})


def test_a_build_stopped_by_memory_ends_that_build_only(tmp_path):
    import subprocess

    class Stop(subprocess.TimeoutExpired):
        def __init__(self):
            super().__init__(["x"], 1.0)
            self.used_gib = 21.0
    calls = []

    def route_fn(ws, route, spec, *, filler, **kw):
        calls.append(filler)
        if filler == HX.TETS:
            raise Stop()
        return {"route": route, "why": "hex core: the join could not be put back"}
    e = HB.filled(route_fn, tmp_path, "P1", _spec())
    assert calls == [HX.CUBES, HX.TETS] and "mesh_ok" not in e and "out of memory" in e["why"]

    def cubes_stop(ws, route, spec, *, filler, **kw):
        calls.append(filler)
        raise Stop()
    calls.clear()
    e = HB.filled(cubes_stop, tmp_path, "P", _spec())
    assert calls == [HX.CUBES] and e["stopped"] == "memory"      # the same route with tetrahedra is not tried


def test_a_flat_or_inverted_band_tetrahedron_is_counted():
    from meshpipeline.engines.bodyfit import hexcore_band as HBand
    X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 0]], float)
    assert HBand.flat_tets(X, [[0, 1, 2, 3]], 1.0) == 0           # a sound tetrahedron
    assert HBand.flat_tets(X, [[0, 1, 2, 4]], 1.0) == 1           # four corners in one cube plane
    assert HBand.flat_tets(X, [[0, 2, 1, 3]], 1.0) == 1           # inverted


def _band_gmsh():
    # a stand-in gmsh for close_on_join: one sound band tetrahedron (10 mm, millimetres as gmsh meshes)
    from unittest import mock
    g = mock.MagicMock()
    g.model.mesh.getMaxNodeTag.return_value = 10
    g.model.mesh.getNodes.return_value = (np.arange(1, 5), 10.0 * np.vstack([np.zeros(3), np.eye(3)]).ravel(), None)
    g.model.mesh.getElements.return_value = ([4], [np.array([1])], [np.array([1, 2, 3, 4])])
    return g


def test_the_band_fill_is_filled_again_where_gmsh_named_its_stop(tmp_path):
    # LAD-cfd-23 on route P: the band's HXT stops on the layer stack's filler surface like the plain fill does; the
    # stage's fill (LAD-cfd-19: columns lowered at the named point) answers False and the band asks for another fill
    from meshpipeline.engines.bodyfit import hexcore_band as HBand
    np.savez(tmp_path / HX.JOIN_FILE, points=np.eye(3), tris=np.array([[0, 1, 2]]), cube_min_mm=np.array(20.0))
    asked = []

    def stopped() -> bool:
        asked.append("fill")
        return False
    g, rec = _band_gmsh(), {}
    rc = HBand.close_on_join(g, tmp_path, _spec(), "P", rec, base=[(2, 1)], inner=[1], layer_vols=[],
                             generate=stopped)
    assert rc == HBand.FILL_AGAIN and asked == ["fill"] and "volume_s" not in rec
    g.model.mesh.generate.assert_not_called()                     # the stage's fill is the only one tried
    # a fill that is made goes on as before (here written as a file, no stack)
    g, rec = _band_gmsh(), {}
    assert HBand.close_on_join(g, tmp_path, _spec(), "P", rec, base=[(2, 1)], inner=[1], layer_vols=[],
                               generate=lambda: True) == 0
    assert rec["band_flat_tets"] == 0 and rec["band_cells"] == 1
    g.model.mesh.generate.assert_not_called()
    g.write.assert_called_once()
    # route B / A (no stack): gmsh's own fill, as before
    g = _band_gmsh()
    assert HBand.close_on_join(g, tmp_path, _spec(), "B", {}, base=[(2, 1)], inner=[1], layer_vols=[]) == 0
    g.model.mesh.generate.assert_called_once_with(3)


def test_the_stage_fills_the_band_again_when_it_asks(monkeypatch, tmp_path):
    # bodyfit_mesh.volume(): a band that asks for another fill is filled again on a fresh gmsh model with tries + 1
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import hexcore_band as HBand
    seen = []

    class Stack:
        def filler_surface(self):
            return np.eye(3), np.array([[0, 1, 2]])

    def band(gmsh, ws, spec, route, rec, *, generate=None, **kw):
        seen.append(generate is not None)
        return HBand.FILL_AGAIN if len(seen) < 3 else 0
    monkeypatch.setattr(HBand, "close_on_join", band)
    monkeypatch.setattr(BM, "HEXCORE", [True])
    monkeypatch.setattr(BM, "_start", lambda gmsh, n: None)
    monkeypatch.setattr(BM, "_give_back_memory", lambda: None)
    from unittest import mock

    import gmsh as real_gmsh
    monkeypatch.setattr(real_gmsh, "model", mock.MagicMock())
    monkeypatch.setattr(real_gmsh, "finalize", lambda: None)
    assert BM.volume(tmp_path, _spec(), "P", {}, stack=Stack()) == 0
    assert seen == [True, True, True]


def test_route_p1_fills_its_band_with_the_delaunay_filler_as_its_plain_fill(tmp_path):
    # LAD-cfd-23: route P1 exists for a wall gmsh's HXT could not fill; its band was still filled by HXT and every P1
    # cube fill on the board stopped there (1 Dec) - it takes the Delaunay filler (1), route P keeps HXT (10)
    from meshpipeline.engines.bodyfit import hexcore_band as HBand
    np.savez(tmp_path / HX.JOIN_FILE, points=np.eye(3), tris=np.array([[0, 1, 2]]), cube_min_mm=np.array(20.0))
    for route, alg in (("P1", 1), ("P", 10), ("B", 10)):
        g = _band_gmsh()
        HBand.close_on_join(g, tmp_path, _spec(), route, {}, base=[(2, 1)], inner=[1], layer_vols=[])
        assert ("Mesh.Algorithm3D", alg) in [c.args for c in g.option.setNumber.call_args_list], route


def _box_tris(lo, hi, off, outward=True):
    P = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])], float)
    q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    T = np.array([t for a, b, c, d in q for t in ((a, b, c), (a, c, d))])
    return P, (T if outward else T[:, ::-1]) + off


def test_a_band_round_two_pieces_far_apart_is_one_volume_between_the_joins_two_shells_and_the_wall():
    """LAD-cfd-tmp24: the band of a body in two groups - one volume bounded by the join's two shells and the wall's two
    pieces - fills each gap round each piece, and nothing inside a piece or outside the join."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("bands")
        walls = [_box_tris([0, 0, 0], [1, 1, 1], 0), _box_tris([10, 0, 0], [11, 1, 1], 8)]
        joins = [_box_tris([-1, -1, -1], [2, 2, 2], 0), _box_tris([9, -1, -1], [12, 2, 2], 8)]

        def entity(parts, first):
            P = np.vstack([p for p, _t in parts])
            T = np.vstack([t for _p, t in parts])
            tag = gmsh.model.addDiscreteEntity(2)
            gmsh.model.mesh.addNodes(2, tag, (np.arange(len(P)) + first).tolist(), P.ravel().tolist())
            gmsh.model.mesh.addElementsByType(tag, 2, [], (T + first).ravel().tolist())
            return tag
        inner = entity(walls, 1)
        join = entity(joins, 1001)
        geo = gmsh.model.geo
        geo.addVolume([geo.addSurfaceLoop([join]), geo.addSurfaceLoop([inner])])
        geo.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.5)
        gmsh.option.setNumber("Mesh.Algorithm3D", 1)
        gmsh.model.mesh.generate(3)
        _t, tags, nodes = gmsh.model.mesh.getElements(3)
        _n, xyz, _p = gmsh.model.mesh.getNodes()
        X = np.zeros((int(_n.max()) + 1, 3))
        X[_n.astype(int)] = xyz.reshape(-1, 3)
        C = X[np.asarray(nodes[0], int).reshape(-1, 4)].mean(axis=1)
    finally:
        gmsh.finalize()
    inside_wall = ((C > [0, 0, 0]) & (C < [1, 1, 1])).all(axis=1) | ((C > [10, 0, 0]) & (C < [11, 1, 1])).all(axis=1)
    in_join = ((C > [-1, -1, -1]) & (C < [2, 2, 2])).all(axis=1) | ((C > [9, -1, -1]) & (C < [12, 2, 2])).all(axis=1)
    assert len(C) > 0 and not inside_wall.any() and in_join.all()
    assert (C[:, 0] < 5).any() and (C[:, 0] > 5).any()                       # both bands filled
    assert HB.BANDS_MAX >= 2


def test_a_stopped_core_never_says_the_command_line():
    import subprocess
    t = HB.stop_reason(subprocess.TimeoutExpired(["bash", "-lc", "source /x/bashrc && mpirun -np 4 snappyHexMesh"], 812.0))
    assert "bash" not in t and "mpirun" not in t and "812 s" in t
    c = HB.stop_reason(subprocess.CalledProcessError(1, ["bash", "-lc", "mpirun snappyHexMesh"]))
    assert "mpirun" not in c and "bash" not in c
