"""The wall measurement is 4.5 hours on one core and the box has sixteen.

MEASURED: the plate's interface patch has 5,387,302 faces and the bucketed tree path runs at 333
points/s on ONE core. Each point needs the exact distance to the nearest of about 1,748 candidate
triangles, and every point's answer is independent of every other's.

That 333 points/s is the figure I had been quoting as "the cost of the measurement", and it is the
cost of one sixteenth of it. It is also why this measurement has never been run at plate scale: a
4.5 hour job kept being scheduled behind other work and killed twice, where a 17 minute job would
have been run on the first day.

THE ONLY THING THAT MATTERS HERE IS THAT THE ANSWER DOES NOT CHANGE. These assert bit-identical
output, with np.array_equal rather than allclose, because "fast and nearly the same" is not a
measurement of anything.
"""
import os
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from meshpipeline.engines.bodyfit import measure as M  # noqa: E402


def soup(n, rng, scale=1.0e-3):
    """A triangle soup at one scale, as a fin field's walls are."""
    a = rng.random((n, 3)) * scale
    return np.stack([a, a + rng.normal(0, scale * 0.3, (n, 3)),
                     a + rng.normal(0, scale * 0.3, (n, 3))], axis=1)


def wide(rng, n=300):
    """Mostly small triangles with a few enormous ones over them: the real surface's shape."""
    small = soup(n, rng, scale=1.0e-3)
    big = np.array([[[-4e-2, -4e-2, 1e-3], [4e-2, -4e-2, 1e-3], [0.0, 4e-2, 1e-3]],
                    [[-4e-2, -4e-2, -2e-3], [4e-2, -4e-2, -2e-3], [0.0, 4e-2, -2e-3]]])
    return np.concatenate([small, big])


# #
# the answer must not change. not approximately.
# #
@pytest.mark.parametrize("workers", [2, 4])
def test_the_parallel_answer_is_bit_identical_to_the_serial_one(workers):
    rng = np.random.default_rng(1)
    tri = soup(400, rng)
    pts = rng.random((900, 3)) * 1.0e-3
    serial = M.distance_to_surface(pts, tri, tree_chunk=100)
    par = M.distance_to_surface(pts, tri, tree_chunk=100, workers=workers)
    assert par.shape == serial.shape
    assert np.array_equal(par, serial), (
        f"{int((par != serial).sum())} of {len(pts)} points differ; the worst by "
        f"{np.abs(par - serial).max():.3e}")


def test_bit_identical_on_the_wide_radius_range_that_broke_the_last_optimisation():
    # The plenum-against-fin-wall case: one global bound here made the tree path 4.0x SLOWER than
    # the dense one, and that regression shipped because the benchmark used uniform triangles.
    rng = np.random.default_rng(4)
    tri = wide(rng)
    pts = rng.random((600, 3)) * 1.0e-3
    serial = M.distance_to_surface(pts, tri, tree_chunk=100)
    par = M.distance_to_surface(pts, tri, tree_chunk=100, workers=4)
    assert np.array_equal(par, serial)


def test_it_also_matches_the_dense_path_which_is_the_definition():
    rng = np.random.default_rng(7)
    tri = soup(150, rng)
    pts = rng.random((400, 3)) * 1.0e-3
    dense = M.distance_to_surface(pts, tri, dense=True)
    par = M.distance_to_surface(pts, tri, tree_chunk=50, workers=4)
    assert np.allclose(par, dense, rtol=1e-12, atol=0.0)


def test_a_point_count_that_does_not_divide_the_chunk_is_still_right():
    rng = np.random.default_rng(9)
    tri = soup(120, rng)
    pts = rng.random((257, 3)) * 1.0e-3        # 257 over chunks of 50 is 5 chunks and a remainder
    serial = M.distance_to_surface(pts, tri, tree_chunk=50)
    par = M.distance_to_surface(pts, tri, tree_chunk=50, workers=4)
    assert np.array_equal(par, serial)
    assert len(par) == 257


# #
# the serial path must be untouched, and a pool that cannot start must not lose the answer
# #
def test_workers_one_never_reaches_the_pool(monkeypatch):
    called = []
    monkeypatch.setattr(M, "_parallel_chunks",
                        lambda *a, **k: called.append(a) or (_ for _ in ()).throw(
                            AssertionError("the pool was used for workers=1")))
    rng = np.random.default_rng(2)
    M.distance_to_surface(rng.random((300, 3)) * 1e-3, soup(80, rng), tree_chunk=50)
    assert not called


def test_a_pool_that_cannot_start_still_answers(monkeypatch):
    # Every reason a pool fails - no fork, a daemonic parent, no /dev/shm in the container - is a
    # reason to be slower and not a reason to have no answer.
    monkeypatch.setattr(M, "_parallel_chunks", lambda *a, **k: None)
    rng = np.random.default_rng(3)
    tri = soup(200, rng)
    pts = rng.random((500, 3)) * 1e-3
    got = M.distance_to_surface(pts, tri, tree_chunk=50, workers=8)
    want = M.distance_to_surface(pts, tri, dense=True)
    assert np.allclose(got, want, rtol=1e-12, atol=0.0)


def test_a_single_chunk_does_not_pay_for_a_pool():
    rng = np.random.default_rng(5)
    tri = soup(60, rng)
    pts = rng.random((30, 3)) * 1e-3
    assert M._parallel_chunks(pts, tri, 8, 20_000) is None, (
        "one chunk cannot be split, so starting a pool for it is pure cost")
    got = M.distance_to_surface(pts, tri, workers=8)
    want = M.distance_to_surface(pts, tri, dense=True)
    assert np.allclose(got, want, rtol=1e-12, atol=0.0)


def test_the_dense_path_ignores_workers():
    rng = np.random.default_rng(6)
    tri = soup(90, rng)
    pts = rng.random((200, 3)) * 1e-3
    a = M.distance_to_surface(pts, tri, dense=True)
    b = M.distance_to_surface(pts, tri, dense=True, workers=8)
    assert np.array_equal(a, b)


def test_no_points_is_no_answers():
    tri = soup(10, np.random.default_rng(8))
    assert len(M.distance_to_surface(np.zeros((0, 3)), tri, workers=4)) == 0
    assert len(M.distance_to_surface(np.zeros((0, 3)), tri)) == 0


@pytest.mark.parametrize("kw", [{}, {"workers": 4}, {"dense": True}])
def test_a_surface_with_no_triangles_is_a_refusable_measurement_not_a_numpy_error(kw):
    """PRE-EXISTING and reachable, confirmed against the original HEAD.

    `distance_to_surface(5 points, 0 triangles)` raised
    `ValueError: zero-size array to reduction operation minimum which has no identity` from inside
    numpy, on the tree path and the dense path alike. It is reachable: the engine culls the STL to
    the patch's bounding box grown by 3 mm, so a patch that misses the surface culls every triangle.

    `inf` and not an exception, because `gates._unreadable` already turns a non-finite measurement
    into a refused gate that says which value was not finite - and an obscure numpy reduction error
    sixty lines down a traceback is not a reason anybody can act on.
    """
    got = M.distance_to_surface(np.zeros((5, 3)), np.zeros((0, 3, 3)), **kw)
    assert len(got) == 5
    assert np.isinf(got).all(), got
    # and the gate machinery that already exists refuses it rather than clearing every bar
    from meshpipeline.engines.bodyfit import gates as G
    refused = G._unreadable("wall position", area_weighted_mean_m=float(got[0]))
    assert refused is not None and refused.passed is False
    assert "not a finite measurement" in refused.why


# #
# one piece of arithmetic, not two that have to be kept agreeing
# #
def test_both_paths_call_the_same_chunk_solver():
    src = (ROOT / "src" / "meshpipeline" / "engines" / "bodyfit" / "measure.py").read_text(
        encoding="utf-8")
    assert src.count("_point_triangle(Q[i], A[pick], B[pick], C[pick])") == 1, (
        "the inner arithmetic appears more than once, so the serial and parallel paths can drift")
    assert "def _tree_chunk(" in src
    assert src.count("_tree_chunk(") >= 3, "the shared solver is not used by both paths"


def test_the_worker_builds_its_trees_once_not_once_per_chunk():
    # A worker that rebuilt the buckets per chunk would spend more on tree construction than it
    # saved. The initializer is what makes that once per process.
    src = (ROOT / "src" / "meshpipeline" / "engines" / "bodyfit" / "measure.py").read_text(
        encoding="utf-8")
    i = src.index("ProcessPoolExecutor(max_workers=")
    assert "initializer=_worker_init" in src[i:i + 300], src[i:i + 300]
    assert "def _worker_init(" in src


def test_the_chunks_are_mapped_in_order_because_that_is_what_keeps_it_identical():
    src = (ROOT / "src" / "meshpipeline" / "engines" / "bodyfit" / "measure.py").read_text(
        encoding="utf-8")
    i = src.index("def _parallel_chunks(")
    body = src[i:i + 2200]
    assert "pool.map(" in body, (
        "as_completed or submit-without-ordering would reorder the output and the answer would "
        "stop being identical to serial")


# #
# how many workers
# #
def test_default_workers_is_sane():
    n = M.default_workers()
    assert isinstance(n, int)
    assert 1 <= n <= max(1, (os.cpu_count() or 1))


def test_default_workers_counts_physical_cores_and_not_threads():
    # MEASURED on the mesh box: nproc says 32, lscpu says 2 sockets x 8 cores x 2 threads. Asking
    # for 32 oversubscribes 16 real cores. `core id` is only unique WITHIN a socket, so the pair
    # has to be counted - keying on core id alone halves every two-socket machine.
    n = M.default_workers()
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8")
    except OSError:
        pytest.skip("no /proc/cpuinfo")
    pairs = set()
    phys = core = None
    for line in text.splitlines() + [""]:
        if not line.strip():
            if phys is not None and core is not None:
                pairs.add((phys, core))
            phys = core = None
            continue
        if line.startswith("physical id"):
            phys = line.split(":", 1)[1].strip()
        elif line.startswith("core id"):
            core = line.split(":", 1)[1].strip()
    if pairs:
        assert n == len(pairs), f"{n} workers against {len(pairs)} physical core(s)"
        assert n <= (os.cpu_count() or n)
