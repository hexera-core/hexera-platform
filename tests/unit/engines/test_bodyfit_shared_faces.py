# Responsibility: Verify the two fixes to the hex core's wall layers that took the worst skewness back under the base
# build: a pair of layer cells sharing a side written as stacked level faces gets one face (LAD-cfd-906), and a lowered
# column keeps its first layer only down to the wall functions' y+ 30 (CFDREQ-904 amended).
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import prism_layers as PL

# a side x = 0 split at half height into two level faces, both between layer cells 5 and 6
P = np.array([(0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1), (0, 0, 0.5), (0, 1, 0.5),
              (1, 0, 0), (1, 1, 0), (1, 1, 1)], float)


def test_stacked_faces_between_two_layer_cells_become_one():
    faces = np.array([[0, 1, 5, 4], [4, 5, 2, 3]])
    rec: dict = {}
    out = PL.merge_shared_faces(P, faces, np.array([5, 5]), np.array([6, 6]), 5, rec)
    assert out[1, 0] < 0
    loop = [int(x) for x in out[0] if x >= 0]
    assert sorted(loop) == [0, 1, 2, 3, 4, 5] and len(loop) == 6        # the mid points kept: neighbours use them
    assert rec["merged_shared_faces"] == {"rule": "LAD-cfd-906", "groups": 1, "faces_merged": 2}


def test_faces_that_fold_are_left_as_they_are():
    faces = np.array([[0, 1, 5, 4], [4, 5, 7, 6]])                    # the second turns 90 degrees out of the plane
    out = PL.merge_shared_faces(P, faces, np.array([5, 5]), np.array([6, 6]), 5)
    assert (out == faces).all()


def test_faces_of_a_tetrahedron_are_never_merged():
    faces = np.array([[0, 1, 5, 4], [4, 5, 2, 3]])
    out = PL.merge_shared_faces(P, faces, np.array([2, 2]), np.array([6, 6]), 5)
    assert (out == faces).all()


def test_the_loop_of_faces_that_do_not_tile_one_strip_is_none():
    assert PL._loop_of([[0, 1, 5, 4], [6, 7, 8]]) is None
    assert PL._loop_of([[0, 1, 5, 4], [4, 5, 2, 3]]) is not None


H = PL.stack_heights(1.0, 1.2, 5)                                        # total 7.44


def _row(table, s: float) -> np.ndarray:
    return PL.scaled_heights(H, [s], table)[0]


def test_a_column_lowered_a_little_is_scaled_whole():
    t = PL.profile_table(H, True, 0.6)
    assert np.allclose(_row(t, 0.8), 0.8 * H, rtol=1e-3)


def test_a_column_lowered_past_the_floor_keeps_its_first_layer_at_the_floor():
    t = PL.profile_table(H, True, 0.6)
    r = _row(t, 0.5)
    assert abs(r[1] - 0.6) < 0.01 and abs(r[-1] - 0.5 * H[-1]) < 1e-3
    assert np.all(np.diff(np.diff(r)) >= -1e-9)                          # still growing, more slowly


def test_a_column_too_low_for_its_floor_layers_is_even_layers():
    t = PL.profile_table(H, True, 0.6)
    r = _row(t, 0.3)
    assert np.allclose(np.diff(r), 0.3 * H[-1] / 5, rtol=1e-3)


def test_the_floor_is_the_wall_functions_y_plus_30_over_the_plan(monkeypatch):
    monkeypatch.setattr(PL, "KEEP_FIRST_ON", True)
    assert PL.first_floor_of({"layer_treatment": "functions", "y_plus": 50}) == pytest.approx(0.6)
    assert PL.first_floor_of({"layer_treatment": "functions"}) == pytest.approx(0.6)
    assert PL.first_floor_of({"layer_treatment": "functions", "y_plus": 30}) == 1.0
    assert PL.first_floor_of({"layer_treatment": "resolved"}) is None
    assert PL.first_floor_of({}) is None


def test_the_rule_is_off_by_default_so_lowered_columns_scale_whole():
    # measured worse than the old wall with it on (kp505 whole stack, saenotch skewness): off until mended
    assert PL.KEEP_FIRST_ON is False
    assert PL.first_floor_of({"layer_treatment": "functions", "y_plus": 50}) is None
