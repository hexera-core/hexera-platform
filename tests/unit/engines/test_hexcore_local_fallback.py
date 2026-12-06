"""One bad spot never fails the cube fill: a cut still pinched gives way round the pinch only (LAD-cfd-tmp80), a join
point the distance cannot place is placed by its neighbours (LAD-cfd-tmp81), and a cube fill that cannot be built at
all past the cell ceiling asks (LAD-cfd-tmp82, tests/unit/engines/test_bodyfit_wrap.py)."""
from __future__ import annotations

import numpy as np
import pytest
from tests.unit.engines.test_bodyfit_hexcore import _slanted_plate

from meshpipeline.engines.bodyfit import hexcore as HX
from meshpipeline.engines.bodyfit import hexcore_block as HB


def _pinched(m, removed):
    f, _kept = HB.interface(m["owner"], m["neighbour"], removed)
    return HB.pinched_faces(m["verts"], m["start"], m["size"], f)


@pytest.fixture
def no_room(monkeypatch):
    # the cut's own rounds get no room to give way: the pinch is still there after them (the case that used to drop
    # the whole core: "the cut stayed pinched after N rounds")
    monkeypatch.setattr(HB, "PINCH_GIVE_UP_SHARE", -1.0)


def test_the_old_way_a_pinch_left_after_the_rounds_is_the_stop(monkeypatch, no_room):
    monkeypatch.setattr(HB, "LOCAL_FALLBACK", [False])
    m, removed, body = _slanted_plate()
    _out, rec = HB.cut_and_repair(m, removed, body, rounds=0)
    assert rec["pinch_rounds"][-1] > 0 and "fallback" not in rec


def test_a_pinch_left_after_the_rounds_gives_way_round_it_only(no_room):
    m, removed, body = _slanted_plate()
    out, rec = HB.cut_and_repair(m, removed, body, rounds=0)
    # the cut is sound (a band can be closed on it): no pinched face is left
    assert rec["pinch_rounds"][-1] == 0 and not _pinched(m, out).any()
    fb = rec["fallback"]
    assert fb["rule"] == HB.RULE_LOCAL_FALLBACK and fb["places"] >= 1 and fb["places_mm"]
    assert fb["steps"] and fb["steps"][0]["cubes"] > 0
    # only cubes were taken away (every kept cube is a cube of the octree as it was) and most of the core stays cubes
    assert not (removed & ~out).any()
    assert (~out).sum() > 0.5 * len(out)


def test_the_local_fallback_is_the_same_every_time(no_room):
    m, removed, body = _slanted_plate()
    a, ra = HB.cut_and_repair(m, removed, body, rounds=0)
    b, rb = HB.cut_and_repair(m, removed, body, rounds=0)
    assert np.array_equal(a, b) and ra == rb


def test_the_cubes_given_up_are_priced_against_the_cell_ceiling(monkeypatch):
    from meshpipeline.engines.bodyfit import plan as P
    monkeypatch.setattr(P, "cell_aim", lambda: 1_000_000)
    rec, why, words = HB.price_fallback({"pinch_given_up": 10_000}, {"estimated_cells": 500_000})
    assert why == "" and words == "" and rec["extra_tets"] == 60_000 and rec["ceiling"] == 1_000_000
    rec, why, words = HB.price_fallback({"pinch_given_up": 100_000}, {"estimated_cells": 500_000})
    assert "1,100,000 cells, past 1,000,000" in why
    assert "built without asking" in words and "pinch" not in words
    # a user's own larger count is the ceiling (plan.cell_ceiling)
    _rec, why, _w = HB.price_fallback({"pinch_given_up": 100_000}, {"estimated_cells": 500_000, "budget": 2_000_000})
    assert why == ""


def test_the_places_are_said_in_plain_words():
    said = HB.fallback_words({"places": 5, "places_mm": [[1.0, 2.5, 3.0], [4.0, 5.0, 6.0], [7, 8, 9], [1, 1, 1]]})
    assert said.startswith("At 5 spots the edge of the cubes")
    assert "near 1, 2.5, 3; 4, 5, 6; 7, 8, 9 mm and 2 more" in said
    assert "tetrahedra fill the space there" in said
    assert HB.fallback_words({}) == ""


def test_the_fill_sentence_tells_where_the_cubes_gave_way():
    core = {"ok": True, "fallback_words": "At 1 spot the edge of the cubes round the body would not come out clean."}
    entry = {"filler": HX.CUBES, "filler_why": HX.WHY_CUBES, "cells": 1000,
             "join_words": "1 point where the band of tetrahedra meets the cubes slid too far."}
    out = HB.filler_record({"hexcore": core}, entry)
    assert core["fallback_words"] in out["sentence"] and entry["join_words"] in out["sentence"]
    # a core that was not built says nothing of local spots
    out = HB.filler_record({"hexcore": {"ok": False, "fallback_words": "x", "words": "w"}}, entry)
    assert "local_words" not in out


def test_pinch_places_group_near_points_and_keep_their_order():
    xyz = np.array([[0.0, 0, 0], [0.001, 0, 0], [1.0, 1.0, 1.0]])
    places, n = HB.pinch_places(xyz, h=0.01)
    assert n == 2 and places[0] == [0.5, 0.0, 0.0] and places[1] == [1000.0, 1000.0, 1000.0]


# ----------------------------------------------------------------------------------------------- the join points
def _sheet(n: int = 6, h: float = 1.0):
    """A flat n x n grid of points (h apart) and its triangles."""
    P = np.array([(i * h, j * h, 0.0) for j in range(n) for i in range(n)])
    T = []
    for j in range(n - 1):
        for i in range(n - 1):
            a, b, c, d = j * n + i, j * n + i + 1, (j + 1) * n + i + 1, (j + 1) * n + i
            T += [(a, b, c), (a, c, d)]
    return P, np.array(T)


def _band(n: int = 6, slid: dict | None = None, seed: int = 3):
    truth, tri = _sheet(n)
    perm = np.random.default_rng(seed).permutation(len(truth))       # the band numbers its points its own way
    moved = truth[perm] + 1e-4
    inv = np.argsort(perm)
    for p, shift in (slid or {}).items():
        moved[inv[p]] += shift
    faces = [inv[t] for t in tri]
    return moved, truth, tri, faces, perm


def test_a_point_slid_far_was_the_stop_for_the_whole_join(monkeypatch):
    monkeypatch.setattr(HB, "PIN_BY_FACES", [False])
    moved, truth, tri, faces, _perm = _band(slid={14: np.array([0.45, 0.4, 0.0])})
    with pytest.raises(ValueError, match="a join point slid"):
        HB.pin_targets(moved, truth, 0.1, {}, moved_faces=faces, truth_tris=tri)


def test_a_point_slid_far_is_placed_by_its_neighbours():
    moved, truth, tri, faces, perm = _band(slid={14: np.array([0.45, 0.4, 0.0])})
    far: dict = {}
    idx, d = HB.pin_targets(moved, truth, 0.1, far, moved_faces=faces, truth_tris=tri)
    assert np.array_equal(idx, perm)                          # every point back on its own cube point
    assert far["by_faces"]["rule"] == HB.RULE_PIN_FACES and far["by_faces"]["points"] == 1
    assert far["by_faces"]["shift_max_mm"] == pytest.approx(1000 * np.hypot(0.4501, 0.4001), rel=1e-3)
    # without the faces the distance alone still decides (and refuses), as before
    with pytest.raises(ValueError):
        HB.pin_targets(moved, truth, 0.1, {})


def test_two_points_slid_onto_one_cube_point_are_told_apart_by_their_neighbours():
    # point 14 slid onto point 15's place: both claim it
    moved, truth, tri, faces, perm = _band(slid={14: np.array([0.98, 0.0, 0.0])})
    idx, _d = HB.pin_targets(moved, truth, 0.1, {}, moved_faces=faces, truth_tris=tri)
    assert np.array_equal(idx, perm)


def test_a_point_no_neighbour_can_place_is_still_the_stop():
    moved, truth, tri, faces, _perm = _band(slid={14: np.array([0.45, 0.4, 0.0])})
    with pytest.raises(ValueError, match="neither by distance"):
        HB.pin_targets(moved, truth, 0.1, {}, moved_faces=[], truth_tris=tri)


def _two_tets(apex):
    """Two tetrahedra sharing face (1, 2, 3), the second's far point `apex` (owner-outward faces, boundary last)."""
    P = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], apex], float)
    cells = [(0, 1, 2, 3), (1, 2, 3, 4)]
    cc = [P[list(c)].mean(axis=0) for c in cells]

    def out(face, c):
        f = list(face)
        n = np.cross(P[f[1]] - P[f[0]], P[f[2]] - P[f[0]])
        return f if np.dot(n, P[f].mean(axis=0) - cc[c]) > 0 else f[::-1]
    faces, own = [out((1, 2, 3), 0)], [0]
    for c, (a, b, e, g) in enumerate(cells):
        for f in ((a, b, e), (a, b, g), (a, e, g), (b, e, g)):
            if set(f) != {1, 2, 3}:
                faces.append(out(f, c))
                own.append(c)
    return {"points": P, "verts": np.array(faces).ravel(), "start": np.arange(len(faces)) * 3,
            "size": np.full(len(faces), 3), "owner": np.array(own), "neighbour": np.array([1]), "n_cells": 2}


def test_a_put_back_that_would_turn_a_cell_inside_out_is_found():
    m = _two_tets([1.0, 1.0, 1.0])
    assert len(HB.turned_cells(m, np.array([4]))) == 0
    m["points"] = m["points"].copy()
    m["points"][4] = [-0.2, -0.2, -0.2]                       # pushed back through the shared face
    assert list(HB.turned_cells(m, np.array([4]))) == [1]


def test_the_join_words_are_plain():
    said = HB.join_words(1, [[1.0, 2.0, 3.0]])
    assert said.startswith("1 point where the band of tetrahedra meets the cubes")
    assert "was put back by the points round it (near 1, 2, 3 mm)" in said
    assert "right way out" in said
    assert "were put back by the points round them" in HB.join_words(3, [])
