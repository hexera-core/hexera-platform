# Responsibility: Verify the Plot view's spreads of one mesh (render/plot_spreads): every element is counted once and the
#   ones past the limit are the result's own count, bars are shared between meshes, the step between neighbours is the
#   size ratio across a shared side, an older mesh gives only what its files hold and says the rest, and a mesh of
#   millions of elements is counted in seconds.
from __future__ import annotations

import base64
import time

import numpy as np
import pytest

from meshpipeline.contracts.workspace import Spreads
from meshpipeline.render import plot_spreads as PS


def _b64(a):
    return base64.b64encode(np.asarray(a, dtype="<f4").tobytes()).decode()


def test_every_element_is_counted_once_and_the_past_ones_are_the_limits_own():
    rng = np.random.default_rng(1)
    v = np.concatenate([rng.uniform(0.02, 0.99, 5000), [0.1, np.nan]])
    r = PS.count("scaled_jacobian", v, limit=0.1, low=True)
    assert r["n"] == 5001 == sum(r["counts"])
    assert r["past"] == int((v[:5000] < 0.1).sum()) == sum(r["past_counts"])
    at = r["edges"].index(0.1)                                   # the limit is an edge: no bar is half past it
    assert sum(r["counts"][:at]) == r["past"] and not any(r["past_counts"][at:])
    # 0.1 itself, stored in 32 bits as a hair under or over, is in the bar that starts there
    assert PS.count("scaled_jacobian", np.float32([0.1, 0.12]))["edges"][0] == 0.1


def test_two_meshes_share_their_bar_edges():
    a, b = PS.count("size", np.geomspace(0.5, 20, 900)), PS.count("size", np.geomspace(3, 70, 900))
    lo, hi = max(a["edges"][0], b["edges"][0]), min(a["edges"][-1], b["edges"][-1])
    inside = [[e for e in r["edges"] if lo <= e <= hi] for r in (a, b)]
    assert a["scale"] == b["scale"] == "log" and len(inside[0]) > 5
    coarse, fine = sorted(inside, key=len)
    assert all(min(abs(e - f) for f in fine) < 1e-4 * e for e in coarse)
    angles = [PS.count("max_dihedral", v)["edges"] for v in ([72.0, 133.0], [90.5, 171.0])]
    assert angles == [list(range(70, 136, 5)), list(range(90, 176, 5))]


def test_values_past_the_last_bar_are_held_in_it_and_said():
    r = PS.count("size_step", [1.05, 1.2, 2.0, 7.0, 12.0])
    assert r["edges"][-1] == 3.0 and r["counts"][-1] == 2 and r["held_high"] and not r["held_low"]
    assert not PS.count("size_step", [1.05, 1.2])["held_high"]


def test_whole_layer_counts_get_a_bar_each():
    r = PS.count("layers", [0, 3, 3, 4, 4, 4], noun="wall face", where="wall")
    assert r["edges"] == [-0.5, 0.5, 1.5, 2.5, 3.5, 4.5] and r["counts"] == [1, 0, 0, 2, 3]


def test_a_bar_says_how_many_of_its_elements_are_on_the_surface():
    seen = PS.on_surface(5, np.array([0, 0, -1]), np.array([3]))
    assert seen.tolist() == [True, False, False, True, False]
    r = PS.count("scaled_jacobian", [0.52, 0.53, 0.54, 0.61, np.nan], seen=seen)
    assert r["counts"] == [3, 0, 1] and r["seen_counts"] == [1, 0, 1]
    f: dict = {}
    PS.add(f, "scaled_jacobian", [0.52, 0.53, 0.54, 0.61, np.nan], seen=seen)
    got = PS.spreads_of({"quality_fields": {"metrics": {}, "patches": {}, **f}})
    assert [b.get("seen") for b in got["measures"][0]["bins"]] == [1, 0, 1]
    assert Spreads.model_validate({"build": 1, **got}).measures[0].bins[0].seen == 1
    assert "seen" not in PS._bars(PS.count("size", [1.0, 2.0]))[0]          # not counted: not said


def test_nothing_measured_is_absent_and_nothing_here_raises():
    assert PS.count("size", []) is None and PS.count("size", [np.nan, np.inf]) is None
    f: dict = {}
    PS.add(f, "size", "not numbers")
    PS.add(f, "size", [])
    PS.add_step(f, np.ones(2), [(np.array([[0, 1, 2, 3]]), None)])
    PS.add_plates(f, None, None, unit_mm=1.0)
    assert f == {}
    assert PS.count("aspect_ratio", [1.0, 2.0, 1e300])["n"] == 3       # an endless one never sets the bars


def test_the_step_is_the_size_ratio_to_the_neighbour_it_differs_from_most():
    # three tetrahedra in a row: 0-1 share face (1,2,3), 1-2 share (2,3,4)
    T = np.array([[0, 1, 2, 3], [1, 2, 3, 4], [2, 3, 4, 5]])
    faces = ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))
    a, b = PS.shared_sides([(T, faces)])
    assert sorted(tuple(sorted(p)) for p in zip(a.tolist(), b.tolist(), strict=True)) == [(0, 1), (1, 2)]
    f: dict = {}
    PS.add_step(f, np.array([1.0, 1.5, 3.0]), [(T, faces)])
    assert PS.step_between(np.array([1.0, 1.5, 3.0]), a, b).tolist() == [1.5, 2.0, 2.0]
    assert f["spreads"]["size_step"]["n"] == 3
    assert np.isnan(PS.step_between(np.array([1.0, 1.0, 1.0]), a[:1], b[:1]).sum())      # one of the three has no neighbour here


def test_a_hexahedron_and_a_wedge_meet_on_a_four_sided_face_and_plates_on_an_edge():
    from meshpipeline.engines import solid_shape as SS
    hexa = np.array([[0, 1, 2, 3, 4, 5, 6, 7]])
    wedge = np.array([[1, 8, 2, 5, 9, 6]])                                          # shares 1-2-6-5
    got = PS.shared_sides([(hexa, SS.faces_of("CHEXA")), (wedge, SS.faces_of("CPENTA"))])
    assert got is not None and sorted([*got[0].tolist(), *got[1].tolist()]) == [0, 1]
    P = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [3, 0, 0.0]])
    f: dict = {}
    PS.add_plates(f, P, [(0, 1, 2, 3), (1, 4, 2)], unit_mm=1000.0)
    tri = (2 + np.hypot(2, 1) + 1) / 3
    assert f["spreads"]["size"]["n"] == 2 and f["spreads"]["size"]["edges"][0] <= 1000
    assert f["spreads"]["size_step"]["edges"][0] <= tri <= f["spreads"]["size_step"]["edges"][-1]


def test_a_mesh_finished_before_gives_what_its_files_hold_and_says_the_rest():
    qf = {"metrics": {"scaled_jacobian": {"limit": 0.1, "low": True, "spread": {
              "noun": "element", "n": 10, "past": 1, "edges": [0.9, 0.5, 0.1, 0.05], "counts": [6, 3, 1],
              "past_counts": [0, 0, 1], "limit_at": None, "open_top": False, "worst": []}}},
          "workspace_metrics": {"size": {"unit": "m"}},
          "patches": {"F1": {"size_b64": _b64([0.001, 0.002])}, "F2": {"size_b64": _b64([0.004])}}}
    got = PS.spreads_of({"mesh_units": "m", "quality_fields": qf})
    Spreads.model_validate({"build": 1, **got})
    shape, size = got["measures"]
    assert [b["count"] for b in shape["bins"]] == [1, 3, 6] and shape["bins"][0]["band"] == "past" and shape["past"] == 1
    assert size["n"] == 3 and size["where"] == "surface" and size["unit"] == "mm" and size["bins"][0]["from"] >= 0.9
    assert got["note"] == ("Made before largest angle and growth between neighbours were counted: mesh again to see "
                           "them.")
    # a thinned grid's faces stand for many: its sizes are not the mesh's
    assert [m["measure"] for m in PS.spreads_of({"quality_fields": {**qf, "thinned": True}})["measures"]] == ["scaled_jacobian"]
    assert PS.spreads_of({})["measures"] == [] and PS.spreads_of(None)["default"] is None


def test_a_flow_mesh_opens_on_non_orthogonality_and_says_cells():
    qf: dict = {"metrics": {"non_ortho": {"limit": 70.0}}, "patches": {"w": {"non_ortho_b64": _b64([1.0])}}}
    PS.add(qf, "non_ortho", [10.0, 71.0], noun="face", limit=70.0)
    PS.add(qf, "size", [0.01, 0.02], noun="cell", scale=1000.0)
    PS.add(qf, "layer_stack_mm", [0.001], noun="wall face", where="wall", scale=1000.0)
    got = PS.spreads_of({"quality_fields": qf})
    assert got["default"] == "non_ortho" and got["note"] == ""
    assert [(m["measure"], m["label"], m["drawn"]) for m in got["measures"]] == [
        ("non_ortho", "Non-orthogonality", True), ("size", "Cell size", False),
        ("layer_stack_mm", "Wall layer thickness", False)]
    assert got["measures"][0]["past"] == 1


@pytest.mark.parametrize("n", [3_000_000])
def test_millions_of_elements_are_counted_in_seconds_and_sent_as_a_few_kilobytes(n):
    import json
    rng = np.random.default_rng(2)
    qf: dict = {"metrics": {}, "patches": {}}
    t0 = time.monotonic()
    PS.add(qf, "size", rng.lognormal(0, 0.6, n))
    PS.add(qf, "scaled_jacobian", rng.beta(6, 3, n), limit=0.1, low=True)
    assert time.monotonic() - t0 < 20
    body = json.dumps(PS.spreads_of({"quality_fields": qf}))
    assert len(body) < 20_000 and PS.spreads_of({"quality_fields": qf})["measures"][0]["n"] == n
