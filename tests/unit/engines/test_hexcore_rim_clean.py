"""INT-tmp5: the slivers a wrapped internal wall keeps where it meets an opening's lid are taken out with every rim point
left exactly where it was, every patch kept, and the wall still one closed outward piece."""
from __future__ import annotations

import numpy as np

from meshpipeline.cad.alpha_wrap import gate as G
from meshpipeline.cad.alpha_wrap.mesh_ops import quality
from meshpipeline.engines.bodyfit import rim_clean as RC

# a unit box, its +z face a lid (patch 1); the +x face fanned round a wall point 0.001 under the lid's rim, which
# leaves a sliver on the rim
_V = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1],
               [1, 0.5, 0.999]], float)
_F = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [3, 7, 6], [3, 6, 2],
               [0, 4, 7], [0, 7, 3], [1, 2, 8], [2, 6, 8], [6, 5, 8], [5, 1, 8]])
_L = np.array([0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])


def test_the_box_has_a_rim_sliver_and_passes_the_gate():
    q = quality(_V, _F)
    assert (q < G.QBAD).sum() == 1
    ck = G.checks(_V, _F)
    # (joined 4: WALL-tmp37 names the rim sliver as a needle, so the strict verdict is off; the wall is still sound and
    # is handed on with it placed - WALL-join1 - for the fill's mend)
    assert not ck["passes"] and ck["sound_but_folds"] and ck["needles"] == 1 and ck["slivers"] == 1


def test_the_rim_sliver_is_taken_out_and_the_rim_kept():
    V, F, L, rec = RC.clean(_V, _F, _L, np.full(len(_V), 2.0), qbad=G.QBAD)
    assert rec["slivers_before"] == 1 and rec["slivers_after"] == 0
    assert rec["moves"]["collapse"] + rec["moves"]["flip"] >= 1
    assert (quality(V, F) >= G.QBAD).all()
    ck = G.checks(V, F)
    assert ck["passes"] and ck["pieces"] == 1 and abs(ck["volume_mm3"] - 1.0) < 1e-2
    # the lid keeps its two triangles and its four corners exactly
    lid = F[L == 1]
    assert len(lid) == 2
    assert {tuple(p) for p in V[np.unique(lid)].tolist()} == {(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)}


def test_a_point_too_far_to_move_is_left_and_said():
    # the wall size there is small: moving the point half a unit would be past MOVE_SHARE of it; the only flip would
    # fold the face (its quad is not convex), so the sliver stays and the wall is handed back as it was
    V, F, L, rec = RC.clean(_V, _F, _L, np.full(len(_V), 0.1), qbad=G.QBAD)
    assert rec["slivers_after"] == 1 and rec["moves"] == {"collapse": 0, "flip": 0}
    assert rec["refused"].get("too far") and len(V) == len(_V) and len(F) == len(_F)


def test_a_rim_point_never_moves():
    W = RC._Wall(_V, _F, _L, np.full(len(_V), 2.0))
    assert W.rim(5) and W.rim(6) and not W.rim(8)
    assert W.try_collapse(6, 8) is None and W.refused.get("rim point")


def test_a_rim_point_slides_along_its_rim_over_a_tiny_segment():
    # the lid's rim has a segment 0.01 long by a corner: a sliver on each side of it; the rim point slides onto the
    # corner along the rim, the lid keeps its four corners and the wall stays closed
    V = np.vstack([_V[:8], [[1, 0.99, 1]]])
    F = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 8], [4, 8, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [3, 7, 6], [3, 6, 2],
                  [0, 4, 7], [0, 7, 3], [1, 2, 6], [1, 6, 8], [1, 8, 5]])
    L = np.array([0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    assert G.checks(V, F)["passes"] and (quality(V, F) < G.QBAD).sum() == 2
    V2, F2, L2, rec = RC.clean(V, F, L, np.full(len(V), 1.0), qbad=G.QBAD)
    assert rec["slivers_after"] == 0 and rec["moves"]["collapse"] == 1
    assert G.checks(V2, F2)["passes"] and len(F2) == 12
    assert {tuple(p) for p in V2[np.unique(F2[L2 == 1])].tolist()} == {(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)}


def test_a_corner_of_three_patches_never_moves():
    # the same tiny segment, but the rim point is a corner where a second opening meets the lid: it stays
    V = np.vstack([_V[:8], [[1, 0.99, 1]]])
    F = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 8], [4, 8, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [3, 7, 6], [3, 6, 2],
                  [0, 4, 7], [0, 7, 3], [1, 2, 6], [1, 6, 8], [1, 8, 5]])
    L = np.array([0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 2])
    W = RC._Wall(V, F, L, np.full(len(V), 1.0))
    assert W.try_collapse(8, 6) is None


def test_a_wall_with_no_sliver_is_returned_as_it_is():
    F = np.array([f for f in _F.tolist() if 8 not in f] + [[1, 2, 6], [1, 6, 5]])
    L = np.array(list(_L[:10]) + [0, 0])
    V2, F2, L2, rec = RC.clean(_V, F, L, np.full(len(_V), 2.0), qbad=G.QBAD)
    assert rec["slivers_before"] == 0 and F2 is F
