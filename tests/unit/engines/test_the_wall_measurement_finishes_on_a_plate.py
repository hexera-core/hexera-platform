"""The wall-position measurement has to give the same answer faster, not a different answer faster.

MEASURED 2026-12-02. The corrected plate mesh finished at 00:10:43, every region `Mesh OK`. The
engine then sat in `wall_position_error` for 2 h 26 m, one running thread of 32, and was killed so
the mesh could be taken off the box. The same call is seconds on the 0.8 mm reference window. The
dense prefilter is O(points x triangles), so the window never showed it.

The replacement is a KD-tree ball query of radius `best + rad_max`, which is a provable SUPERSET of
the candidates the dense path keeps. Every test here exists to hold that claim up, because a
prefilter that drops the true nearest triangle produces a WALL POSITION THAT LOOKS GOOD: it reports
a smaller error, not a bigger one, so nothing downstream complains.
"""
import numpy as np
import pytest

from meshpipeline.engines.bodyfit import measure as M


def soup(n, rng, *, scale=1.0e-3):
    """A triangle soup with a wide spread of triangle SIZES, which is what the bound turns on."""
    base = rng.random((n, 3)) * scale
    size = (10 ** rng.uniform(-2.0, 0.0, size=(n, 1, 1))) * scale * 0.6
    return base[:, None, :] + rng.random((n, 3, 3)) * size


def both(points, tri):
    fast = M.distance_to_surface(points, tri)
    slow = M.distance_to_surface(points, tri, dense=True)
    return fast, slow


# #
# the same answer
# #
@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4])
def test_the_tree_and_the_dense_matrix_agree_on_a_random_soup(seed):
    rng = np.random.default_rng(seed)
    tri = soup(400, rng)
    pts = rng.random((250, 3)) * 1.0e-3
    fast, slow = both(pts, tri)
    assert np.allclose(fast, slow, rtol=1e-12, atol=0.0)


def test_they_agree_when_every_triangle_is_enormous_compared_with_the_gaps():
    # rad_max is what the ball radius is built from, so one huge triangle in the set is the case
    # that makes the ball cover almost everything. It must still be CORRECT, not just slow.
    rng = np.random.default_rng(7)
    tri = soup(200, rng)
    tri = np.concatenate([tri, np.array([[[-1e-2, -1e-2, 0.0], [2e-2, -1e-2, 0.0],
                                          [0.0, 2e-2, 0.0]]])])
    pts = rng.random((120, 3)) * 1.0e-3
    fast, slow = both(pts, tri)
    assert np.allclose(fast, slow, rtol=1e-12, atol=0.0)


def test_they_agree_when_the_points_sit_exactly_on_the_surface():
    # Zero distance is the degenerate case for a ball of radius `best + rad_max`: best is 0, so the
    # radius is rad_max alone.
    rng = np.random.default_rng(11)
    tri = soup(150, rng)
    pts = tri.mean(axis=1)
    fast, slow = both(pts, tri)
    assert np.allclose(fast, slow, rtol=1e-12, atol=0.0)
    assert fast.max() == pytest.approx(0.0, abs=1e-18)


def test_a_collapsed_triangle_does_not_report_zero_from_everywhere_on_either_path():
    # The dense path carries a comment about this: a zero-area triangle has a zero normal, so the
    # perpendicular distance came out 0 from every point in space and one degenerate triangle put
    # the whole wall exactly on the CAD. rad is 0 for it, so no prefilter excludes it. The tree
    # path must inherit the same handling, which it does by using the same _point_triangle.
    p = np.array([[0.0, 0.0, 1.0e-3]])
    good = np.array([[[0.0, 0.0, 0.0], [1e-3, 0.0, 0.0], [0.0, 1e-3, 0.0]]])
    flat = np.array([[[5e-3, 5e-3, 5e-3]] * 3])
    tri = np.concatenate([good, flat])
    fast, slow = both(p, tri)
    assert fast[0] == pytest.approx(1.0e-3, rel=1e-9), "a collapsed triangle reported zero"
    assert np.allclose(fast, slow, rtol=1e-12, atol=0.0)


# #
# a real wall, where the number is known in advance
# #
def test_a_wall_100_um_away_tessellated_coarsely_measures_100_um():
    # The docstring's own case: a 100 um channel cut into 1.5 mm triangles. A point-to-VERTEX
    # distance reports hundreds of microns here, which is the whole reason this is exact.
    z = 0.0
    big = 1.5e-3
    tri = np.array([
        [[-big, -big, z], [big, -big, z], [big, big, z]],
        [[-big, -big, z], [big, big, z], [-big, big, z]],
    ])
    pts = np.array([[0.0, 0.0, 100e-6], [0.3e-3, -0.2e-3, 100e-6]])
    fast, slow = both(pts, tri)
    assert np.allclose(fast, 100e-6, rtol=1e-9)
    assert np.allclose(fast, slow, rtol=1e-12, atol=0.0)


def test_a_fin_field_of_parallel_walls_measures_the_offset_not_the_pitch():
    # Walls every 100 um along x, each one coarsely tessellated. A point 2 um off one wall must
    # read 2 um, not the 50 um it would read if a neighbouring wall won.
    walls = []
    for k in range(12):
        x = k * 100e-6
        walls.append([[x, -1e-3, -1e-3], [x, 1e-3, -1e-3], [x, 1e-3, 1e-3]])
        walls.append([[x, -1e-3, -1e-3], [x, 1e-3, 1e-3], [x, -1e-3, 1e-3]])
    tri = np.array(walls)
    pts = np.array([[5 * 100e-6 + 2e-6, 0.0, 0.0], [7 * 100e-6 - 2e-6, 1e-4, -1e-4]])
    fast, slow = both(pts, tri)
    assert np.allclose(fast, 2e-6, rtol=1e-9)
    assert np.allclose(fast, slow, rtol=1e-12, atol=0.0)


# #
# the shapes that must not raise
# #
def test_one_point_and_one_triangle():
    tri = np.array([[[0.0, 0.0, 0.0], [1e-3, 0.0, 0.0], [0.0, 1e-3, 0.0]]])
    fast, slow = both(np.array([[0.0, 0.0, 3e-6]]), tri)
    assert fast[0] == pytest.approx(3e-6, rel=1e-9)
    assert np.allclose(fast, slow, rtol=1e-12, atol=0.0)


def test_no_points_gives_no_distances():
    tri = np.array([[[0.0, 0.0, 0.0], [1e-3, 0.0, 0.0], [0.0, 1e-3, 0.0]]])
    assert len(M.distance_to_surface(np.zeros((0, 3)), tri)) == 0


def test_a_list_of_points_works_like_an_array():
    # wall_position_error passes patch centres straight through, and a caller with a list should
    # not get a different code path. The tree path indexes `points[i]`, so this would have been a
    # TypeError on a list of lists.
    tri = np.array([[[0.0, 0.0, 0.0], [1e-3, 0.0, 0.0], [0.0, 1e-3, 0.0]]])
    out = M.distance_to_surface([[0.0, 0.0, 4e-6], [1e-4, 1e-4, 4e-6]], tri)
    assert np.allclose(out, 4e-6, rtol=1e-9)


# #
# and the fallback is reachable
# #
def test_the_dense_path_is_still_there_for_when_scipy_is_not(monkeypatch):
    # scipy is a de facto dependency here, used in ten modules, but it is not declared, so the
    # dense path has to stay correct rather than rot.
    rng = np.random.default_rng(3)
    tri = soup(120, rng)
    pts = rng.random((80, 3)) * 1.0e-3
    import builtins
    real = builtins.__import__

    def no_scipy(name, *a, **k):
        if name.startswith("scipy"):
            raise ImportError("no scipy")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_scipy)
    fell_back = M.distance_to_surface(pts, tri)
    monkeypatch.undo()
    assert np.allclose(fell_back, M.distance_to_surface(pts, tri, dense=True),
                       rtol=1e-12, atol=0.0)


# #
# the memory, which no correctness test can see
# #
def test_the_ball_query_is_chunked_rather_than_run_over_every_point_at_once(monkeypatch):
    # MEASURED, on the first version of this fix: `query_ball_point` returns one index array PER
    # POINT and builds them all before returning, so on a dense fin field it is billions of indices
    # in one allocation. It killed a 15 GB machine twice. Every test above still passed, because the
    # answer was right whenever there was enough memory to produce it.
    # cKDTree is an immutable C type, so its method cannot be replaced. What CAN be replaced is the
    # name the function under test imports, since it imports it at call time.
    import scipy.spatial as sp

    calls = []
    real_cls = sp.cKDTree

    class Counting:
        def __init__(self, data):
            self._t = real_cls(data)

        def query(self, *a, **k):
            return self._t.query(*a, **k)

        def query_ball_point(self, x, r, *a, **k):
            calls.append(len(np.atleast_2d(x)))
            return self._t.query_ball_point(x, r, *a, **k)

    monkeypatch.setattr(sp, "cKDTree", Counting)
    rng = np.random.default_rng(5)
    tri = soup(60, rng)
    pts = rng.random((1000, 3)) * 1.0e-3
    M.distance_to_surface(pts, tri, tree_chunk=100)
    # THE INVARIANT IS THE WIDTH, NOT THE COUNT. Triangles are bucketed by radius and each bucket
    # is queried separately, so the number of calls is chunks x buckets and depends on how wide the
    # radius range of this soup happens to be. What has to hold, and what the 15 GB machine died on,
    # is that no single call is handed more than a chunk's worth of points.
    assert calls, "no ball query was made at all, so the tree path did not run"
    assert max(calls) <= 100, f"a query was handed {max(calls)} points, over the chunk of 100"
    assert len(calls) % 10 == 0, (
        f"1000 points at 100 a chunk is 10 chunks, so the call count should be a multiple of 10 "
        f"(10 x the bucket count); got {len(calls)}")
    assert len(calls) >= 10


def test_chunking_does_not_change_the_answer():
    rng = np.random.default_rng(9)
    tri = soup(200, rng)
    pts = rng.random((500, 3)) * 1.0e-3
    one = M.distance_to_surface(pts, tri, tree_chunk=10 ** 6)
    many = M.distance_to_surface(pts, tri, tree_chunk=7)
    assert np.allclose(one, many, rtol=0.0, atol=0.0), "chunk size changed the answer"
    assert np.allclose(one, M.distance_to_surface(pts, tri, dense=True), rtol=1e-12, atol=0.0)


# #
# the bound has to be tight per bucket, or the query returns most of the surface
# #
def test_triangles_are_bucketed_by_radius_rather_than_sharing_one_global_bound():
    # MEASURED on the real coolant surface: median radius 1.0006 mm, max 38.7959 mm, because 3.4%
    # of the triangles the engine keeps are plenum faces. With one global bound the query returned
    # 23,852 candidates a point against the dense path's 403, and the tree path came out 4.0x
    # SLOWER than the dense one it replaced.
    from scipy.spatial import cKDTree

    tc = np.array([[0.0, 0.0, 0.0], [1e-3, 0, 0], [2e-3, 0, 0], [3e-3, 0, 0]])
    rad = np.array([1e-6, 2e-6, 1e-3, 40e-3])
    buckets = M._radius_buckets(tc, rad, cKDTree)
    assert len(buckets) > 1, "one bucket means one global bound, which is the defect"
    # every triangle appears exactly once
    seen = np.concatenate([idx for idx, _t, _r in buckets])
    assert sorted(seen.tolist()) == [0, 1, 2, 3]
    # and the 40 mm triangle does not set the bound for the 1 um ones
    for idx, _tree, r_max in buckets:
        assert r_max == pytest.approx(rad[idx].max())
        assert r_max <= rad.max()
    smallest = min(buckets, key=lambda b: b[2])
    assert smallest[2] < 1e-5, "the finest bucket inherited a coarse bound"


def test_one_radius_everywhere_collapses_to_a_single_bucket():
    # A uniformly tessellated surface should not pay for several trees it does not need.
    from scipy.spatial import cKDTree

    tc = np.random.default_rng(1).random((50, 3)) * 1e-3
    rad = np.full(50, 1e-3)
    assert len(M._radius_buckets(tc, rad, cKDTree)) == 1


def test_bucketing_does_not_change_the_answer_on_a_wide_radius_range():
    # The case that motivated it: mostly small triangles with a few enormous ones over the top.
    rng = np.random.default_rng(4)
    small = soup(300, rng, scale=1.0e-3)
    big = np.array([[[-4e-2, -4e-2, 1e-3], [4e-2, -4e-2, 1e-3], [0.0, 4e-2, 1e-3]],
                    [[-4e-2, -4e-2, -2e-3], [4e-2, -4e-2, -2e-3], [0.0, 4e-2, -2e-3]]])
    tri = np.concatenate([small, big])
    pts = rng.random((200, 3)) * 1.0e-3
    fast = M.distance_to_surface(pts, tri)
    slow = M.distance_to_surface(pts, tri, dense=True)
    assert np.allclose(fast, slow, rtol=1e-12, atol=0.0)


def test_a_point_far_outside_everything_still_gets_the_true_nearest():
    # near_d is taken across buckets. Taking it from one bucket would leave a point whose nearest
    # centroid is in another bucket with a bound that is too small, and an empty candidate list
    # falls back to that bucket's nearest rather than the real one.
    rng = np.random.default_rng(8)
    small = soup(120, rng, scale=1.0e-3)
    big = np.array([[[1.0, 1.0, 1.0], [1.001, 1.0, 1.0], [1.0, 1.001, 1.0]]])
    tri = np.concatenate([small, big])
    pts = np.array([[5.0, 5.0, 5.0], [0.0005, 0.0005, 0.0005]])
    fast = M.distance_to_surface(pts, tri)
    slow = M.distance_to_surface(pts, tri, dense=True)
    assert np.allclose(fast, slow, rtol=1e-12, atol=0.0)
