# Responsibility: Verify MIDMESH-1..6 (cad/midmesh): the master side of every wall is chosen so the walls stay joined
# (a parity union-find over pairs and shared edges), a node moves to the crossing of its faces' mid-planes (least-norm),
# junction nodes that meet are made one, and on real B-rep shapes (a T, an L, a plate with a hole) the plan picks one
# connected skin, bridges the T and keeps the hole.
# Boundaries: small shapes drawn here (tests/shell_fixtures); no mesher run, no store.
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.cad import midmesh as mm


def test_parity_keeps_links_that_agree_and_refuses_one_that_contradicts():
    uf = mm.Parity(3)
    assert uf.link(0, 1, 1)
    assert uf.link(1, 2, 1)
    assert uf.find(0)[1] == uf.find(2)[1]            # 0 and 2 on one side
    assert not uf.link(0, 2, 1)                       # opposite would contradict
    assert uf.link(0, 2, 0)


def test_sides_follow_the_longer_shared_edges_then_the_area():
    # two walls (0|1) and (2|3); 0-2 share a long edge, 1-3 a long one too, 0-3 a short one: 0-3 is refused
    master, counts = mm.choose_sides(4, [(0, 1), (2, 3)], [(0, 2, 5.0), (1, 3, 5.0), (0, 3, 1.0)], [2, 1, 2, 1])
    assert master == {0, 2}
    assert counts["links_refused"] == 1 and counts["groups"] == 1


def test_a_tee_opens_toward_the_rib_side():
    # plate: bottom 0 pairs with tops 1 and 2; rib: 3 | 4. Rib 3 shares an edge with top 1, rib 4 with top 2: the
    # side with the tops and one rib face holds the shared edge, so it is the master even though the bottom is larger
    master, _c = mm.choose_sides(5, [(0, 1), (0, 2), (3, 4)], [(1, 3, 100.0), (2, 4, 100.0)],
                                 [200.0, 95.0, 95.0, 60.0, 60.0])
    assert {1, 2} <= master and 0 not in master
    assert len(master & {3, 4}) == 1


def test_least_norm_move_is_the_bisector_at_a_square_corner():
    n = np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 0.0]])
    d, how = mm.least_norm_move(n, np.array([2.0, 3.0]))
    assert how == "corner"
    assert np.allclose(d, [3.0, 0.0, 2.0])


def test_least_norm_move_on_one_face_or_tangent_faces_is_along_the_normal():
    n = np.array([[0.0, 0.0, 1.0], [math.sin(0.05), 0.0, math.cos(0.05)]])
    d, how = mm.least_norm_move(n, np.array([2.0, 2.0]))
    assert how == "normal"
    assert abs(np.linalg.norm(d) - 2.0) < 1e-9


def test_merge_close_joins_junction_nodes_and_drops_the_collapsed_band():
    # two quads either side of a zero-width band quad (nodes 2,3 and 4,5 coincide pairwise after a junction move)
    xyz = np.array([[0, 0, 0], [0, 1, 0], [1, 0, 0], [1, 1, 0], [1, 0, 0], [1, 1, 0], [2, 0, 0], [2, 1, 0]], float)
    els = [np.array([0, 2, 3, 1]), np.array([2, 4, 5, 3]), np.array([4, 6, 7, 5])]
    among = np.array([False, False, True, True, True, True, False, False])
    new_xyz, new_els, old_to_new, kept = mm.merge_close(xyz, els, among, 0.1)
    assert len(new_xyz) == 6 and kept == [0, 2]
    assert old_to_new[2] == old_to_new[4] and old_to_new[3] == old_to_new[5]
    assert mm.pieces(len(new_xyz), new_els) == 1
    assert len(mm.free_edges(new_els)) == 6


def test_pieces_and_free_edges():
    els = [np.array([0, 1, 2]), np.array([3, 4, 5])]
    assert mm.pieces(6, els) == 2
    assert len(mm.free_edges(els)) == 6


pytest.importorskip("OCP.BRepPrimAPI")


def _plan(shape):
    return mm.plan(shape, mm_per_unit=1.0)


def test_tee_plan_is_one_skin_with_a_bridge_under_the_rib():
    from tests import shell_fixtures as sx

    p = _plan(sx.t_joint(5.0, 4.0))
    assert len(p.pairs) >= 3 and abs(p.t_med - 5.0) < 1.01
    assert p.bridges == 1
    # the plate's top faces (either side of the rib) and one rib face are the master
    assert len(p.master) == 3


def test_angle_plan_takes_one_side_and_no_bands():
    from tests import shell_fixtures as sx

    p = _plan(sx.l_angle(4.0, 4.0))
    assert len(p.master) == 2 and not p.bands


def test_plate_with_hole_keeps_its_hole():
    from tests import shell_fixtures as sx

    p = _plan(sx.plate_with_hole(3.0, 10.0))
    assert len(p.master) == 1
    assert len(mm.hole_loops(p)) == 1


def test_a_node_on_the_plate_moves_half_the_wall_in_and_reads_the_wall():
    from tests import shell_fixtures as sx

    p = _plan(sx.flat_plate(5.0))
    k = next(iter(p.master))
    z = 5.0 if mm.FaceProbe(p.faces[k], 0.5, 1.0).near(np.array([50.0, 50.0, 5.0]))[0] < 1e-6 else 0.0
    moved = mm.move_nodes(np.array([[50.0, 50.0, z]]), p)
    assert abs(moved.xyz[0, 2] - 2.5) < 1e-6
    assert abs(moved.wall[0] - 5.0) < 1e-6
    assert moved.r_err[0] < 1e-6
