# Responsibility: Hold SHMESH-190, the washer box: a hole of a gridded face sits in a box of k x k cells with ONE ring of
# 4k near-square quads round it, each quarter from ring to box side mapped one to one; the box's sides drawn out to the
# face's edges so rows run straight across the face; with nothing said of the pattern the face is still sectioned.
# Boundaries: pure planning functions, and gmsh/OpenCASCADE in this process on made-up plates; no solver.
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_first_washer as SFW
from meshpipeline.engines.gmsh import shell_structured as ST

H, LO, HI = 3.0, 1.5, 4.5


@pytest.mark.parametrize("d", [14.0, 20.0, 30.0])
def test_one_ring_box_is_one_ring_of_4k_with_box_sides_of_k(d):
    n, rows, ratio, b = ST._one_ring_box(d / 2, H, LO, HI)
    k = n // 4
    assert rows == 1 and n % 4 == 0 and n >= ST.WASHER_MIN
    seg = 2 * b / k
    assert ST.BOX_SEG[0] * H - 1e-9 <= seg <= ST.BOX_SEG[1] * H + 1e-9     # box segments about the face size
    R = ratio * d / 2
    rim = math.pi * d / n
    assert rim >= ST.EDGE_MARGIN * LO - 1e-9                                 # inside the user's shortest edge
    assert ST.ONE_RING_THIN * ST._ring_width(d / 2, n) - 1e-9 <= R - d / 2 <= ST._ring_width(d / 2, n) + 1e-9
    rows_out, worst = ST._one_ring_rows(R, b, math.sqrt(2) * b, seg, e_lo=ST.EDGE_MARGIN * LO, e_hi=0.98 * HI)
    assert math.isfinite(worst)
    assert (b - R) / rows_out >= ST.EDGE_MARGIN * LO - 1e-9                    # side-middle row
    assert (math.sqrt(2) * b - R) / rows_out <= 0.98 * HI + 1e-9              # corner row


def test_a_small_hole_takes_one_row_from_hole_to_box_with_the_smallest_k(monkeypatch):
    # a 6.5 mm hole at 3 mm: rim 12 (1.7 mm), box of 3 segments, one row 2 mm deep mid-side and under 4.5 at the corner
    monkeypatch.setattr(ST, "ONE_ROW_HOLES", True)
    n, rows, ratio, b = ST._one_ring_box(3.25, H, LO, HI)
    assert (n, rows, ratio) == (12, 1, 1.0)
    seg = 2 * b / 3
    assert b - 3.25 >= ST.EDGE_MARGIN * LO - 1e-9
    assert math.sqrt(2) * b - 3.25 <= min(0.98 * HI, ST.ONE_ROW_CORNER * seg) + 1e-9


def test_one_ring_rows_is_one_where_the_box_is_tight_and_more_only_for_long_corners():
    assert ST._one_ring_rows(5.0, 7.0, 7.0 * math.sqrt(2), 3.0)[0] == 1
    # a corner 10 long past the ring cannot be one row under a 4.4 longest edge
    assert ST._one_ring_rows(10.0, 14.0, 20.0, 3.0, e_hi=4.4)[0] >= 3


def test_box_side_is_a_whole_side_only():
    bx = (0.0, 10.0, 0.0, 10.0)
    whole = np.array([[0.0, 0.0], [5.0, 0.0], [10.0, 0.0]])
    part = np.array([[0.0, 0.0], [5.0, 0.0]])
    across = np.array([[0.0, 0.0], [5.0, 5.0], [10.0, 10.0]])
    assert ST._box_side(whole, bx, 1e-6)
    assert ST._box_side(whole[::-1], bx, 1e-6)
    assert not ST._box_side(part, bx, 1e-6)
    assert not ST._box_side(across, bx, 1e-6)


def _requirements(size: float) -> dict:
    return {"sizes": {"global_mm": size, "min_edge_mm": 0.5 * size, "max_edge_mm": 1.5 * size},
            "kind": {}, "cells": {}, "layers": {}, "local": [], "physics": {}, "limits": []}


def test_a_plate_with_one_hole_is_sectioned_by_default_into_three_by_three(tmp_path, monkeypatch):
    monkeypatch.setattr(SFW, "FIRST_WASHER", False)   # (the box stage itself, before SHMESH-191)
    # the founder's drawing: a panel, a round hole in the middle, a cross of strips out to the four edges - with
    # nothing said of the pattern (the whole quasi-structured route)
    from tests.unit.engines.test_shell_structured import _plate_with_holes

    from meshpipeline.engines.gmsh import shell_adapter as SA

    brep, rec = _plate_with_holes(tmp_path, [(60.0, 50.0, 20.0)], size=(120.0, 100.0, 2.0))
    mesh, _applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=_requirements(H))
    xyz, Q = np.asarray(mesh.xyz), np.asarray(mesh.quads)
    assert len(mesh.trias) == 0 and len(Q)
    # rows run straight across: the columns of nodes below the box are the columns above it
    lo_x = set(np.round(xyz[xyz[:, 1] < 10.0][:, 0], 1))
    hi_x = set(np.round(xyz[xyz[:, 1] > 90.0][:, 0], 1))
    assert lo_x == hi_x and len(lo_x) <= 60
    # ONE ring: the nodes one edge out from the rim all lie on one circle; the rim's count is 4k
    rad = np.linalg.norm(xyz[:, :2] - np.array([60.0, 50.0]), axis=1)
    rim = set(np.flatnonzero(np.abs(rad - 10.0) < 0.05).tolist())
    assert len(rim) % 4 == 0 and len(rim) >= 8
    out: set[int] = set()
    for q in Q.tolist():
        for i in range(4):
            a, b = q[i], q[(i + 1) % 4]
            if (a in rim) != (b in rim):
                out.add(b if a in rim else a)
    ring_r = rad[sorted(out)]
    assert len(out) == len(rim)
    assert float(ring_r.max() - ring_r.min()) <= 0.02 * float(ring_r.mean())


def test_box_corners_stay_on_the_straight_lines_to_the_edges(tmp_path, monkeypatch):
    monkeypatch.setattr(SFW, "FIRST_WASHER", False)   # (the box stage itself, before SHMESH-191)
    # three holes in a row (two boxes sharing a side) under a 45 degree smallest-angle line: a box corner's quads are
    # 45 degrees by design, and relaxed they moved the corner 1 mm into its box (kinked rows). Every node where five
    # quads meet away from the holes is a box corner: it stands on a column running to the bottom edge and on a row
    # running to the left edge
    from tests.unit.engines.test_shell_structured import _plate_with_holes

    from meshpipeline.engines.gmsh import shell_adapter as SA

    holes = [(35.0, 40.0, 14.0), (85.0, 40.0, 14.0), (110.0, 40.0, 14.0)]
    brep, rec = _plate_with_holes(tmp_path, holes, size=(160.0, 80.0, 2.0))
    req = _requirements(H)
    req["limits"] = [{"measure": "min_angle", "shape": "quad", "op": ">=", "target": 45.0, "share": 0.01},
                     {"measure": "max_angle", "shape": "quad", "op": "<=", "target": 135.0, "share": 0.01}]
    mesh, _applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=req)
    xyz, Q = np.asarray(mesh.xyz), np.asarray(mesh.quads)
    assert len(mesh.trias) == 0 and len(Q)
    valence = np.bincount(Q.ravel(), minlength=len(xyz))
    cols = np.round(xyz[xyz[:, 1] < 0.01][:, 0], 2)
    rows = np.round(xyz[xyz[:, 0] < 0.01][:, 1], 2)
    far = np.min([np.linalg.norm(xyz[:, :2] - np.array(c[:2]), axis=1) - c[2] / 2 for c in holes], axis=0)
    corners = np.flatnonzero((valence == 5) & (far > 6.0))
    assert len(corners) >= 8
    for v in corners.tolist():
        assert np.min(np.abs(cols - xyz[v, 0])) <= 0.02, xyz[v]
        assert np.min(np.abs(rows - xyz[v, 1])) <= 0.02, xyz[v]


def test_a_small_hole_is_one_row_of_quads_out_to_a_straight_box(tmp_path, monkeypatch):
    monkeypatch.setattr(SFW, "FIRST_WASHER", False)   # (the box stage itself, before SHMESH-191)
    # a 6.5 mm hole at 3 mm: the corner cuts split the hole in four, every quad on the rim reaches the box in one row,
    # and the box's sides stay straight (a user whose Jacobian line is 0.55: the box's corner quads read 0.586)
    from tests.unit.engines.test_shell_structured import _plate_with_holes

    from meshpipeline.engines.gmsh import shell_adapter as SA

    monkeypatch.setattr(ST, "ONE_ROW_HOLES", True)
    monkeypatch.setattr(SA, "CUT_LINES_SLIDE", True)
    brep, rec = _plate_with_holes(tmp_path, [(30.0, 25.0, 6.5)], size=(60.0, 50.0, 2.0))
    req = _requirements(H)
    req["limits"] = [{"measure": "jacobian", "shape": "any", "op": ">=", "target": 0.55, "share": 0.01}]
    mesh, _applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=req)
    xyz, Q = np.asarray(mesh.xyz), np.asarray(mesh.quads)
    assert len(mesh.trias) == 0
    d = xyz[:, :2] - np.array([30.0, 25.0])
    rim = np.flatnonzero(np.abs(np.linalg.norm(d, axis=1) - 3.25) < 0.05)
    assert len(rim) == 12
    on_rim = Q[np.isin(Q, rim).any(axis=1)]
    assert len(on_rim) == 12
    outer = np.setdiff1d(np.unique(on_rim), rim)
    cheb = np.abs(d[outer]).max(axis=1)
    assert len(outer) == 12 and float(cheb.max() - cheb.min()) <= 0.02       # all on one square: the box


def test_the_rows_from_ring_to_box_are_the_fewest_inside_the_users_edges():
    # a 20 mm hole's ring at 11.9 mm in a 34.3 mm box: the corner is 12.4 mm past the ring - three rows under a
    # 4.41 mm longest edge, never more
    assert ST._one_ring_rows(11.91, 17.15, 24.26, 3.81, e_lo=1.65, e_hi=4.41)[0] == 3
    # one row's corner 4.9 mm is over the line, two fit: two
    assert ST._one_ring_rows(5.0, 7.0, 9.9, 3.0, e_lo=0.9, e_hi=4.41)[0] == 2
    # nothing said: the corner row no longer than ONE_RING_CORNER box segments
    rows = ST._one_ring_rows(11.91, 17.15, 24.26, 3.81)[0]
    cap = ST.ONE_RING_CORNER * 3.81
    assert (24.26 - 11.91) / rows <= cap and (rows == 1 or (24.26 - 11.91) / (rows - 1) > cap)


def test_the_free_fill_washer_is_one_ring_of_face_size_quads_paved_to_a_straight_box(tmp_path, monkeypatch):
    monkeypatch.setattr(SFW, "FIRST_WASHER", False)   # (the box stage itself, before SHMESH-191)
    # the founder's other look: one ring of near-square quads about the face size (20 round a 20 mm hole at 3 mm),
    # the space from the ring to its box paved free in quads, the strips beyond it straight to the edges
    from tests.unit.engines.test_shell_structured import _plate_with_holes

    from meshpipeline.engines.gmsh import shell_adapter as SA

    monkeypatch.setattr(ST, "ONE_RING_FREE_FILL", True)
    n, rows, ratio, b = ST._one_ring_box(10.0, H, LO, HI)
    assert (n, rows) == (20, 1) and ST._FREE_FILL[(n, rows, ratio, b)] * H >= 2 * b - H
    brep, rec = _plate_with_holes(tmp_path, [(60.0, 50.0, 20.0)], size=(120.0, 100.0, 2.0))
    mesh, _applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=_requirements(H))
    xyz = np.asarray(mesh.xyz)
    assert len(mesh.trias) == 0
    rad = np.linalg.norm(xyz[:, :2] - np.array([60.0, 50.0]), axis=1)
    assert int((np.abs(rad - 10.0) < 0.05).sum()) == 20
    lo_x = set(np.round(xyz[xyz[:, 1] < 10.0][:, 0], 1))
    hi_x = set(np.round(xyz[xyz[:, 1] > 90.0][:, 0], 1))
    assert lo_x == hi_x
