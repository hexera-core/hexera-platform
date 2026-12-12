"""VER-mark18: "better quality here" on a solid - the straight elements in the mark's ball reshaped in place, the worst
one there never worse, nothing outside the ball moved, the row in plain words."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.gmsh import fea_mark_quality as FMQ


def test_the_marks_asking_quality_or_look_are_read_with_their_ball():
    asks = [{"ordinal": 1, "center_m": [0, 0, 0], "radius_m": 0.01, "ask": {"kind": "quality"}},
            {"ordinal": 2, "center_m": [1, 0, 0], "radius_m": 0.01, "ask": {"kind": "finer", "factor": 0.5}},
            {"ordinal": 3, "center_m": [2, 0, 0], "radius_m": 0.02, "ask": {"kind": "look"}},
            {"ordinal": 4, "center_m": None, "radius_m": 0.02, "ask": {"kind": "quality"}}]
    got = FMQ.quality_marks(asks)
    assert [g["ordinal"] for g in got] == [1, 3] and got[1]["radius_m"] == 0.02


def test_a_bad_inner_node_is_moved_and_the_worst_element_rises():
    # an octahedron of 8 tetrahedra round one inner node, pushed far off the middle
    X = np.array([[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1], [0.7, 0.6, 0.5]], float)
    T = []
    for a in (0, 1):
        for b in (2, 3):
            for c in (4, 5):
                t = [a, b, c, 6]
                P = X[t]
                if np.dot(np.cross(P[1] - P[0], P[2] - P[0]), [0, 0, 0] - P[0]) < 0:
                    t = [b, a, c, 6]
                T.append(t)
    T = np.array(T)
    q0 = FMQ.mean_ratio(X[T]).min()
    Y, moved = FMQ.smooth(X, T, [6])
    assert moved >= 1 and FMQ.mean_ratio(Y[T]).min() > q0 + 0.2
    assert np.array_equal(Y[:6], X[:6])                   # only the movable node moved
    Y2, _m = FMQ.smooth(X, T, [6])
    assert np.array_equal(Y, Y2)                           # the same mesh in, the same mesh out


def test_rows_say_done_partly_or_not_done_from_the_numbers():
    rows = FMQ.rows([{"ordinal": 1, "worst_before": 0.21, "worst_after": 0.33, "moved": 40},
                     {"ordinal": 2, "worst_before": 0.21, "worst_after": 0.215, "moved": 3, "worst_on_face": True,
                      "mean_before": 0.7, "mean_after": 0.74},
                     {"ordinal": 3, "worst_before": 0.4, "worst_after": 0.4, "moved": 0},
                     {"ordinal": 4, "why": "no element of the mesh lies inside the mark", "elements": 0}])
    assert [r["status"] for r in rows] == ["done", "partly", "not_done", "not_done"]
    assert "0.21 to 0.33" in rows[0]["said"] and rows[0]["measured"][0]["after"] == 0.33
    assert "touches the part's surface" in rows[1]["said"] and "0.70 -> 0.74" in rows[1]["said"]
    assert rows[3]["said"] == "no element of the mesh lies inside the mark"
    assert all(r["kind"] == "quality" and r["rule"] == FMQ.RULE for r in rows)


def test_on_a_gmsh_box_only_the_ball_moves_and_its_worst_element_is_never_worse():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("b")
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.15)
        gmsh.option.setNumber("Mesh.Optimize", 0)
        gmsh.model.mesh.generate(3)
        tags, xyz, _p = gmsh.model.mesh.getNodes(3, -1, False, False)
        X = np.asarray(xyz).reshape(-1, 3)
        rng = np.random.default_rng(3)
        near = np.linalg.norm(X - 0.5, axis=1) <= 0.3
        for t, x in zip(np.asarray(tags)[near], X[near], strict=True):
            gmsh.model.mesh.setNode(int(t), (x + rng.normal(0, 0.02, 3)).tolist(), [])
        all_tags, all_xyz, _ = gmsh.model.mesh.getNodes()
        before = dict(zip(np.asarray(all_tags).tolist(), np.asarray(all_xyz).reshape(-1, 3).tolist(), strict=True))
        rec = FMQ.improve(gmsh, [{"ordinal": 1, "centre_m": [0.5, 0.5, 0.5], "radius_m": 0.3}])[0]
        assert rec["worst_after"] >= rec["worst_before"] and rec["moved"] > 0
        assert rec["worst_after"] > rec["worst_before"] + FMQ.DONE_GAIN and rec["mean_after"] >= rec["mean_before"]
        all_tags, all_xyz, _ = gmsh.model.mesh.getNodes()
        for t, x in zip(np.asarray(all_tags).tolist(), np.asarray(all_xyz).reshape(-1, 3), strict=True):
            if np.linalg.norm(np.asarray(before[t]) - 0.5) > 0.3 + 1e-9:
                assert np.allclose(x, before[t])
    finally:
        gmsh.finalize()
