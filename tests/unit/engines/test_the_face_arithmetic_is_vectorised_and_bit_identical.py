# Responsibility: The per-face Newell/centroid arithmetic in engines/bodyfit/measure.py is ONE
# vectorised helper, used by both readers, and gives the IDENTICAL float64 the per-face loop gave.
# Owns: measure.face_geometry, measure._unit_and_area, and the fallback record every route through
# distance_to_surface keeps so that a serial answer is never silent about being serial - the four
# inside _parallel_chunks and the four that never reach it.
# Boundaries: arithmetic and bookkeeping only. What the centroids are then measured FOR is the
# chord-scan and wall-position tests' business; nothing here meshes or reads a real run.
"""20,000 faces/s is 2.5 hours for ONE number off the plate.

py-spy caught the live plate measurement inside `_mean (numpy/core/_methods.py:181)` <-
`internal_faces (measure.py:661)` <- `cell_pitch`. Both readers walked faces ONE AT A TIME in
Python, and the plate's root mesh has 59,058,510 cells and about 177 M internal faces. The
interface patch alone is 4,434,103 faces and 220 s.

MEASURED 2026-12-02 on `runs/unit_cell_100um-4across/constant/polyMesh` in WSL, four runs: the same
300,000 internal faces went 3.54 to 4.87 s -> 0.070 to 0.096 s, 62k to 85k faces/s against 3.1 M to
4.0 M, a 43.6x to 59.8x speedup, and the 67,604 face `xmin` patch 0.76 to 0.96 s -> 0.012 to
0.017 s, 46.7x to 62.6x. That mesh carries 68 triangles, 2,059,878 quads, 7,136 pentagons and
1,300 hexagons, so grouping by vertex count is not a hypothetical.

BIT-IDENTICAL IS THE REQUIREMENT, NOT CLOSE, so every comparison here is `np.array_equal`. A
measurement that moved in the last bit would be a new instrument, and the numbers already
published off the old one would stop being comparable to the next run's.

AND THE OLD LOOP LIVES IN THIS FILE. `ref_face_geometry` below is the original, copied verbatim
before it was deleted from `measure.py`. A test that compared the new code against itself would
pass on any arithmetic at all.
"""
from __future__ import annotations

import concurrent.futures
import sys
import warnings
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from meshpipeline.engines.bodyfit import measure as M  # noqa: E402

#: The module under test, taken from the IMPORT and never from this file's own location.
#:
#: WHICH TREE IS BEING MEASURED IS NOT OBVIOUS HERE. The venv's editable install puts its own `src`
#: on sys.path, so a run inside a frozen copy of the repo can import the LIVE module while the
#: source-level tests read the frozen file - a pass for code that is not there, which is exactly
#: how a proof against a pre-change tree silently measures the fixed one. Deriving the path from
#: `M.__file__` makes the two the same file by construction, and it is printed on failure.
MEASURE_PY = Path(M.__file__).resolve()


# #
# the old loop, kept here so the comparison survives its deletion from the module
# #
def ref_face_geometry(P, conn, off, first, count):
    """`internal_faces`/`patch_geometry` as they were, verbatim, before the helper existed.

    Not a tidied version of them. The accumulation order is the whole thing under test: `n[0] +=`
    over q = 0..len(v)-1 in source order, and `v.mean(axis=0)` on a (nverts, 3) array.
    """
    cent = np.zeros((count, 3))
    nvec = np.zeros((count, 3))
    for k in range(first, first + count):
        v = P[conn[off[k]:off[k + 1]]]
        cent[k - first] = v.mean(axis=0)
        n = np.zeros(3)
        for q in range(len(v)):
            a, b = v[q], v[(q + 1) % len(v)]
            n[0] += (a[1] - b[1]) * (a[2] + b[2])
            n[1] += (a[2] - b[2]) * (a[0] + b[0])
            n[2] += (a[0] - b[0]) * (a[1] + b[1])
        nvec[k - first] = 0.5 * n
    return cent, nvec


def ref_unit_and_area(nvec):
    area = np.linalg.norm(nvec, axis=1)
    return nvec / np.where(area[:, None] > 0, area[:, None], 1.0), area


# #
# fixtures: an ASCII polyMesh, and raw arrays
# #
def _head(cls: str, obj: str) -> str:
    # A nested sub-block on purpose: `_body` matches FoamFile's brace rather than the first one,
    # and every real polyMesh this chain writes carries a `note` or an `arch` block.
    return (f'FoamFile\n{{\n    version 2.0;\n    format ascii;\n    arch "LSB;label=32;'
            f'scalar=64";\n    class {cls};\n    location "constant/polyMesh";\n'
            f'    object {obj};\n}}\n\n')


def write_polymesh(tmp_path, pts, faces, patches):
    """An ASCII polyMesh with `faces` in order and `patches` as (name, nFaces) from the tail.

    No topology is implied. These readers answer geometric questions off `points`, `faces` and
    `boundary` and read no `owner`, so a face list that is not a closed cell is still a legal thing
    to ask them about - which is exactly what the chord-scan tests already rely on.
    """
    d = tmp_path / "polyMesh"
    d.mkdir(parents=True, exist_ok=True)
    body = "".join(f"({repr(float(x))} {repr(float(y))} {repr(float(z))})\n" for x, y, z in pts)
    (d / "points").write_text(f"{_head('vectorField', 'points')}{len(pts)}\n(\n{body})\n")
    fb = "".join(f"{len(f)}({' '.join(str(int(i)) for i in f)})\n" for f in faces)
    (d / "faces").write_text(f"{_head('faceList', 'faces')}{len(faces)}\n(\n{fb})\n")
    start = len(faces) - sum(nf for _, nf in patches)
    blocks = []
    for name, nf in patches:
        blocks.append(f"    {name}\n    {{\n        type wall;\n        nFaces {nf};\n"
                      f"        startFace {start};\n    }}\n")
        start += nf
    (d / "boundary").write_text(f"{_head('polyBoundaryMesh', 'boundary')}{len(patches)}\n(\n"
                                + "".join(blocks) + ")\n")
    return d


def mixed_arrays(seed=1, n_faces=900, n_pts=400):
    """Random float64 coordinates at this part's 0.03 m scale, with mixed vertex counts.

    The SCALE matters. On coordinates of order 0.02 m the Newell terms cancel into the last bits of
    a double, which is where an accumulation order that was reordered would show up; on tidy
    integers it would not.
    """
    rng = np.random.default_rng(seed)
    # 3 to 8 are the counts REAL meshes here carry: measured over all 28 ASCII polyMeshes under
    # `runs/`, 2.7 MB to 594.1 MB of `faces`, the maximum per-face vertex count anywhere on this
    # box is EIGHT, and the largest population of them is 280 in 5,433,386 faces. 67 is SYNTHETIC,
    # kept as a robustness case for the grouping: an earlier version of this comment called it
    # "the real one" off a mesh nobody here can produce.
    sizes = rng.choice([3, 4, 5, 6, 8, 67], size=n_faces,
                       p=[0.08, 0.62, 0.1, 0.1, 0.05, 0.05]).astype(np.int32)
    off = np.zeros(len(sizes) + 1, dtype=np.int64)
    np.cumsum(sizes, out=off[1:])
    P = rng.uniform(-0.03, 0.03, size=(n_pts, 3))
    conn = rng.integers(0, n_pts, size=int(off[-1]), dtype=np.int64)
    return P, conn, off, sizes


# #
# bit-identical, which is the requirement
# #
@pytest.mark.parametrize("block", [1, 7, 128, M.FACE_BLOCK])
def test_the_vectorised_arithmetic_is_bit_identical_on_a_mixed_mesh(block):
    P, conn, off, _ = mixed_arrays()
    count = len(off) - 1
    want_c, want_n = ref_face_geometry(P, conn, off, 0, count)
    got_c, got_n = M.face_geometry(P, conn, off, 0, count, block=block)
    assert np.array_equal(got_c, want_c), (
        f"{int((got_c != want_c).sum())} of {want_c.size} centroid floats differ, the worst by "
        f"{np.abs(got_c - want_c).max():.3e}")
    assert np.array_equal(got_n, want_n), (
        f"{int((got_n != want_n).sum())} of {want_n.size} area-vector floats differ, the worst by "
        f"{np.abs(got_n - want_n).max():.3e}")


def test_the_block_size_does_not_change_the_answer():
    """Every face reads only its own vertices, so blocking is a memory choice and not a numeric one.

    It is asserted rather than argued because the block exists for a reason that has nothing to do
    with the answer. A gathered quad is 4 verts x 3 coords x 8 B = 96 B, so the plate's roughly
    177 M internal faces are 177e6 x 96 B = 17.0 GB of coordinates, and the gather holds two int64
    (m, 4) index arrays at the same time at 177e6 x 4 x 8 B = 5.7 GB each: a 28.3 GB peak on a
    15 GB box. An earlier version of this docstring said 34 GB, which is 96 B counted twice.
    """
    P, conn, off, _ = mixed_arrays(seed=5)
    count = len(off) - 1
    whole = M.face_geometry(P, conn, off, 0, count, block=count + 10)
    for block in (1, 3, 97, 500):
        part = M.face_geometry(P, conn, off, 0, count, block=block)
        assert np.array_equal(part[0], whole[0]), f"block {block} moved a centroid"
        assert np.array_equal(part[1], whole[1]), f"block {block} moved an area vector"


# #
# one pass per block, which is the 2.5 hours. Blocking cannot move the answer, so none of the
# bit-identical tests above can see it being wrong either.
# #
@pytest.fixture()
def passes(monkeypatch):
    """A counter of the BLOCKS `face_geometry` processes. Not of passes over faces.

    `np.unique` is called exactly once per block, on that block's vertex counts, and nowhere else
    in the helper, so its call count is the BLOCK count. Counting a call and not the clock is
    deliberate: a wall-time assertion on a shared box is a flake, and this repo runs 16-rank solves
    beside its tests.

    WHAT THIS DOES NOT CATCH, and the docstring used to claim it did. A per-face Python loop
    reintroduced INSIDE a block leaves the block count unchanged, so every assertion built on this
    fixture stays green. That was proved by mutation, not argued: the gather, the mean and the
    Newell sum were wrapped back into `for j in range(len(rows)):` inside the block and nothing in
    this file went red. The guard against the per-face loop is the BIT-IDENTITY plus the timing
    comparison against the retyped old loop, not this counter.
    """
    real = np.unique
    state = {"n": 0}

    def counting(*a, **k):
        state["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(np, "unique", counting)

    def run(P, conn, off, count, **kw) -> int:
        state["n"] = 0
        cent, nvec = M.face_geometry(P, conn, off, 0, count, **kw)
        assert np.isfinite(cent).all() and np.isfinite(nvec).all(), (
            "the measurement itself failed, so the pass count is not about anything")
        assert state["n"], (
            "`np.unique` was not called at all, so it is no longer the once-per-block call this "
            "counts and the instrument needs rewiring, not the helper")
        return state["n"]

    return run


def test_the_default_makes_one_pass_over_five_thousand_faces_and_not_five_thousand(passes):
    """BLOCKING IS THE ONE THING THE BIT-IDENTICAL TESTS CANNOT SEE.

    `FACE_BLOCK = 1` is one block per face, which is the per-face Python loop py-spy caught the
    plate inside, and it is BIT-IDENTICAL to the default, so every assertion above this one passes
    on it. MEASURED 2026-12-02 in WSL on 300,000 mixed faces at 0.03 m scale: 0.100 s at 2,992,892
    faces/s against 19.249 s at 15,586 faces/s, 192x, with `np.array_equal` True on both the
    centroids and the area vectors. At 15,586 faces/s the plate's 177,175,530 internal faces are
    3.2 h, which is the number this whole file exists about.
    """
    assert M.FACE_BLOCK >= 10_000, (
        f"FACE_BLOCK is {M.FACE_BLOCK}, so the default walks faces {M.FACE_BLOCK} at a time and "
        f"the helper is a per-face Python loop again at exactly the same answer")
    P, conn, off, _ = mixed_arrays(seed=61, n_faces=5000, n_pts=500)
    n = passes(P, conn, off, 5000)
    assert n == 1, (
        f"5,000 faces took {n} pass(es) at a block of {M.FACE_BLOCK}, which holds all of them, so "
        f"this is one pass per {5000 / n:.0f} face(s)")


def test_the_block_argument_is_read_and_is_the_faces_per_pass(passes):
    """The block is a MEMORY choice, and a memory choice that is ignored is an OOM.

    The plate's roughly 177 M internal faces are 17.0 GB of gathered quads on a 15 GB box, and
    28.3 GB with the two int64 index arrays the gather holds at the same time (see
    `measure.FACE_BLOCK`, where the arithmetic is written out and measured). That is the only
    reason the argument exists. Ignoring it and always using `FACE_BLOCK` is invisible to every
    other test here, because blocking does not move the answer.
    """
    P, conn, off, _ = mixed_arrays(seed=62, n_faces=5000, n_pts=500)
    for block, want in ((500, 10), (1000, 5), (2500, 2), (5000, 1)):
        got = passes(P, conn, off, 5000, block=block)
        assert got == want, (
            f"block={block} over 5,000 faces made {got} pass(es) where 5,000/{block} is {want}, "
            f"so the block argument is not the number of faces in a pass")


def test_a_sub_range_is_bit_identical_which_is_what_a_patch_asks_for():
    """`patch_geometry` asks for faces [startFace, startFace + nFaces), never from zero."""
    P, conn, off, _ = mixed_arrays(seed=9)
    first, count = 311, 402
    want_c, want_n = ref_face_geometry(P, conn, off, first, count)
    got_c, got_n = M.face_geometry(P, conn, off, first, count)
    assert np.array_equal(got_c, want_c)
    assert np.array_equal(got_n, want_n)


def test_np_sum_over_the_vertex_axis_is_not_bit_identical_and_that_is_why_the_loop_is_there():
    """The measured trap. Do not simplify the q loop into a reduction.

    MEASURED 2026-12-02 on 4,000 mixed faces at 0.03 m scale: `np.sum` over the vertex axis
    differed from the old loop in 774 of 12,000 floats by up to 2.602085e-18, because numpy's
    pairwise summation reorders the addition. `allclose` would have called that a pass.
    """
    P, conn, off, sizes = mixed_arrays(seed=3, n_faces=4000)
    count = len(off) - 1
    _, want_n = ref_face_geometry(P, conn, off, 0, count)
    reduced = np.zeros((count, 3))
    for nv in np.unique(sizes):
        nv = int(nv)
        rows = np.nonzero(sizes == nv)[0]
        V = P[conn[off[rows][:, None] + np.arange(nv, dtype=np.int64)[None, :]]]
        Vn = np.roll(V, -1, axis=1)
        reduced[rows, 0] = ((V[:, :, 1] - Vn[:, :, 1]) * (V[:, :, 2] + Vn[:, :, 2])).sum(axis=1)
        reduced[rows, 1] = ((V[:, :, 2] - Vn[:, :, 2]) * (V[:, :, 0] + Vn[:, :, 0])).sum(axis=1)
        reduced[rows, 2] = ((V[:, :, 0] - Vn[:, :, 0]) * (V[:, :, 1] + Vn[:, :, 1])).sum(axis=1)
    reduced *= 0.5
    assert not np.array_equal(reduced, want_n), (
        "np.sum over the vertex axis came out bit-identical here, so this numpy build does not "
        "reorder it. The shipped helper still accumulates over q, which is identical on both.")
    assert np.allclose(reduced, want_n, rtol=1e-12, atol=0.0), (
        "the reduction should differ only in the last bits; a larger gap means this test is "
        "measuring a bug and not a summation order")
    # And the shipped helper is on the right side of that line.
    assert np.array_equal(M.face_geometry(P, conn, off, 0, count)[1], want_n)


# #
# mixed vertex counts, with closed forms rather than only a diff against the old loop
# #
def test_a_mesh_of_triangles_quads_and_one_pentagon_is_right_for_all_three():
    """Exact values, so a group that silently dropped or padded a face would show.

    Integer coordinates in the z = 0 plane: the areas are shoelace areas and the centroids are
    vertex means, both exactly representable, so these are equalities and not tolerances.
    """
    pts = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0),        # 0..3 unit square, CCW
           (2, 0, 0), (3, 0, 0), (2, 1, 0),                   # 4..6 right triangle, CCW
           (0, 0, 0), (2, 0, 0), (3, 1, 0), (1, 2, 0), (-1, 1, 0)]   # 7..11 pentagon, CCW
    faces = [(0, 1, 2, 3), (4, 5, 6), (7, 8, 9, 10, 11)]
    off = np.array([0, 4, 7, 12], dtype=np.int64)
    conn = np.array([i for f in faces for i in f], dtype=np.int64)
    P = np.asarray(pts, dtype=float)
    cent, nvec = M.face_geometry(P, conn, off, 0, 3)
    unit, area = M._unit_and_area(nvec)

    assert np.array_equal(cent[0], np.array([0.5, 0.5, 0.0]))
    assert np.array_equal(nvec[0], np.array([0.0, 0.0, 1.0]))
    # vertex mean of the triangle is (7/3, 1/3, 0); its area is 1/2
    assert np.array_equal(cent[1], np.array([(2 + 3 + 2) / 3, (0 + 0 + 1) / 3, 0.0]))
    assert np.array_equal(nvec[1], np.array([0.0, 0.0, 0.5]))
    # shoelace of (0,0) (2,0) (3,1) (1,2) (-1,1) is 10, so the area is 5
    assert np.array_equal(cent[2], np.array([1.0, 0.8, 0.0]))
    assert np.array_equal(nvec[2], np.array([0.0, 0.0, 5.0]))
    assert np.array_equal(area, np.array([1.0, 0.5, 5.0]))
    assert np.array_equal(unit, np.array([[0.0, 0.0, 1.0]] * 3))
    # and the grouping did not reorder anything: the old loop agrees face for face
    want_c, want_n = ref_face_geometry(P, conn, off, 0, 3)
    assert np.array_equal(cent, want_c) and np.array_equal(nvec, want_n)


def test_every_vertex_count_in_one_mesh_is_measured_and_none_is_left_at_zero():
    """A group that was skipped would leave its rows as the zeros they were initialised to."""
    P, conn, off, sizes = mixed_arrays(seed=12, n_faces=600)
    cent, nvec = M.face_geometry(P, conn, off, 0, len(sizes))
    assert set(np.unique(sizes).tolist()) == {3, 4, 5, 6, 8, 67}
    for nv in np.unique(sizes):
        rows = np.nonzero(sizes == nv)[0]
        assert not np.allclose(cent[rows], 0.0), f"{nv}-vertex faces were never written"
        assert np.isfinite(cent[rows]).all() and np.isfinite(nvec[rows]).all()


# #
# winding and degeneracy
# #
def test_reversing_a_winding_flips_the_area_vector_and_leaves_the_centroid():
    """A face and its reverse are the same polygon seen from the other side.

    Integer coordinates on purpose: the centroid of the reversed face sums the same vertices in the
    opposite ORDER, which is only exactly equal when the values are exactly representable. The
    sign flip is exact either way, because IEEE negation is.
    """
    quad = [(0, 0, 0), (2, 0, 0), (2, 2, 1), (0, 2, 1)]
    P = np.asarray(quad + quad[::-1], dtype=float)
    conn = np.arange(8, dtype=np.int64)
    off = np.array([0, 4, 8], dtype=np.int64)
    cent, nvec = M.face_geometry(P, conn, off, 0, 2)
    unit, area = M._unit_and_area(nvec)
    assert np.array_equal(cent[0], cent[1]), "winding moved the centroid"
    assert np.array_equal(nvec[1], -nvec[0]), "reversing the winding did not flip the area vector"
    assert np.array_equal(unit[1], -unit[0])
    assert area[0] == area[1] and area[0] > 0


@pytest.mark.parametrize("face", [
    pytest.param([(0, 0, 0), (1, 0, 0), (0, 0, 0), (1, 0, 0)], id="repeated-pair-zero-area"),
    pytest.param([(0.5, 2.0, -1.0)] * 4, id="one-point-four-times"),
    pytest.param([(0, 0, 0), (1, 1, 1), (2, 2, 2)], id="collinear-triangle"),
])
def test_a_degenerate_face_is_zero_area_and_not_a_nan(face):
    """NaN clears every bar in `gates.py`, because a comparison against NaN is False both ways.

    That is the same failure class `read_points` refuses non-finite coordinates for, and a zero
    area vector divided by its own zero magnitude is how it would get in here. A zero-area face
    has no direction, so a zero unit normal is the honest answer.
    """
    P = np.asarray(face, dtype=float)
    conn = np.arange(len(face), dtype=np.int64)
    off = np.array([0, len(face)], dtype=np.int64)
    cent, nvec = M.face_geometry(P, conn, off, 0, 1)
    unit, area = M._unit_and_area(nvec)
    assert np.isfinite(cent).all(), cent
    assert np.isfinite(nvec).all() and np.isfinite(unit).all() and np.isfinite(area).all()
    assert area[0] == 0.0
    assert np.array_equal(unit[0], np.zeros(3))
    assert np.array_equal(cent[0], P.mean(axis=0))
    # and the old loop said the same, so this is not new behaviour being introduced
    want_c, want_n = ref_face_geometry(P, conn, off, 0, 1)
    assert np.array_equal(cent, want_c) and np.array_equal(nvec, want_n)


def test_no_faces_at_all_is_an_empty_pair_and_not_an_error():
    P, conn, off, _ = mixed_arrays(seed=2, n_faces=10)
    cent, nvec = M.face_geometry(P, conn, off, 0, 0)
    assert cent.shape == (0, 3) and nvec.shape == (0, 3)


@pytest.mark.parametrize("first,count,old,match", [
    pytest.param(0, 11, "IndexError", "offsets", id="one-past-the-end"),
    pytest.param(8, 5, "IndexError", "offsets", id="straddles-the-end"),
    pytest.param(-1, 3, "silent-NaN", "negative", id="wrapped-to-the-last-offset"),
])
def test_a_range_the_offsets_do_not_cover_is_refused_rather_than_zeroed(first, count, old, match):
    """WHAT THE OLD LOOP DID IS NOT THE SAME IN ALL THREE CASES, and it was measured per case.

    Against `ref_face_geometry` above, which IS that loop, on these same 10 mixed faces, numpy
    1.26.4 in WSL, 2026-12-02:

        first=0,  count=11   IndexError: index 11 is out of bounds for axis 0 with size 11
        first=8,  count=5    IndexError: index 11 is out of bounds for axis 0 with size 11
        first=-1, count=3    NO EXCEPTION AT ALL. It returned, with row 0's centroid all `nan` and
                             its area vector zero, behind two RuntimeWarnings nobody reads:
                             "Mean of empty slice." and "invalid value encountered in divide"

    So an earlier version of this docstring, which said the loop raised IndexError "here" for all
    three, was right about two of them. The WRAPPED one was SILENTLY WRONG: `off[-1]` is the last
    offset, so `conn[off[-1]:off[0]]` is an empty slice. NaN clears every bar in `gates.py` because
    a comparison against NaN is False in both directions, which makes the guard a larger
    improvement on that case than on the two that already shouted.

    A numpy slice does not raise either: it comes back SHORT, and a short slice would leave the
    tail of the output at the zeros it was initialised to. Zero-area faces at the origin are
    exactly what `offaxis_share` and `cell_from_patch_areas` would then average in without a word,
    which is the same failure class `read_faces` checks its declared count for.

    The old behaviour is ASSERTED below and not only described, because a measurement that lives
    in a docstring is the thing this file was just corrected for.
    """
    P, conn, off, _ = mixed_arrays(seed=2, n_faces=10)
    if old == "IndexError":
        with pytest.raises(IndexError):
            ref_face_geometry(P, conn, off, first, count)
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            old_c, old_n = ref_face_geometry(P, conn, off, first, count)
        assert np.isnan(old_c[0]).all(), (
            f"the old loop was expected to return a NaN centroid for first={first}; it gave "
            f"{old_c[0]}")
        assert np.array_equal(old_n[0], np.zeros(3))
    # and the helper refuses all three, with a reason that names the actual problem
    with pytest.raises(ValueError, match=match):
        M.face_geometry(P, conn, off, first, count)


# #
# through the public readers, on a written polyMesh
# #
def _mesh_on_disk(tmp_path, seed=21):
    rng = np.random.default_rng(seed)
    pts = rng.uniform(-0.03, 0.03, size=(160, 3))
    sizes = [4, 3, 5, 4, 6, 4, 4, 8, 4, 3, 4, 4]          # 12 internal, mixed
    faces = []
    for k in sizes:
        faces.append(rng.integers(0, len(pts), size=k).tolist())
    for _ in range(6):                                     # 6 boundary faces, two patches
        faces.append(rng.integers(0, len(pts), size=4).tolist())
    d = write_polymesh(tmp_path, pts, faces, [("w_lo", 3), ("w_hi", 3)])
    return d, pts, faces


def test_internal_faces_is_bit_identical_through_the_public_reader(tmp_path):
    d, _, faces = _mesh_on_disk(tmp_path)
    P = M.read_points(d)
    conn, sizes = M.read_faces(d)
    off = np.zeros(len(sizes) + 1, dtype=np.int64)
    np.cumsum(sizes, out=off[1:])
    n_int = len(faces) - 6
    want_c, want_n = ref_face_geometry(P, conn, off, 0, n_int)
    want_u, want_a = ref_unit_and_area(want_n)
    cent, unit, area = M.internal_faces(d)
    assert len(cent) == n_int
    assert np.array_equal(cent, want_c)
    assert np.array_equal(unit, want_u)
    assert np.array_equal(area, want_a)


@pytest.mark.parametrize("patch", ["w_lo", "w_hi"])
def test_patch_geometry_is_bit_identical_through_the_public_reader(tmp_path, patch):
    d, _, faces = _mesh_on_disk(tmp_path)
    P = M.read_points(d)
    conn, sizes = M.read_faces(d)
    off = np.zeros(len(sizes) + 1, dtype=np.int64)
    np.cumsum(sizes, out=off[1:])
    nf, sf = M.read_boundary(d)[patch]
    want_c, want_n = ref_face_geometry(P, conn, off, sf, nf)
    want_u, want_a = ref_unit_and_area(want_n)
    p = M.patch_geometry(d, patch)
    assert len(p) == nf == 3
    assert np.array_equal(p.centre, want_c)
    assert np.array_equal(p.normal, want_u)
    assert np.array_equal(p.area, want_a)


def test_no_internal_faces_still_returns_the_empty_triple(tmp_path):
    """A mesh whose every face is on a patch. The empty triple is what callers already handle:
    `cell_pitch` turns it into its own refusal rather than an answer."""
    rng = np.random.default_rng(31)
    pts = rng.uniform(-0.03, 0.03, size=(40, 3))
    faces = [rng.integers(0, len(pts), size=4).tolist() for _ in range(4)]
    d = write_polymesh(tmp_path, pts, faces, [("only", 4)])
    got = M.internal_faces(d)
    assert len(got) == 3
    assert got[0].shape == (0, 3) and got[1].shape == (0, 3) and got[2].shape == (0,)


# #
# one piece of arithmetic, not two that have to be kept agreeing
# #
def test_both_readers_go_through_the_one_helper():
    src = MEASURE_PY.read_text(encoding="utf-8")
    assert "def face_geometry(" in src
    assert src.count("face_geometry(P, conn, off,") == 2, (
        "patch_geometry and internal_faces must both call the shared helper, and nothing else "
        "should be hand-rolling the same sum")
    assert src.count("N[:, 0] += (A[:, 1] - B[:, 1]) * (A[:, 2] + B[:, 2])") == 1, (
        "the Newell sum appears more than once, so the two readers can drift")
    assert src.count("def _unit_and_area(") == 1
    # The definition plus every caller. THREE callers now: `patch_geometry`, `internal_faces` and
    # `surface_lattice`, which reads a CAD surface rather than a polyMesh and takes its triangle
    # normals and areas through the same guarded helper for the same reason.
    assert src.count("_unit_and_area(nvec)") == 4, (
        "every reader must take the unit normal and area from the same guarded helper")


def _code_of(name: str) -> str:
    """A module-level function's CODE, with its docstring removed.

    Not the raw source segment. The prose in this module quotes the old loop on purpose - that is
    how the choice is evidenced - so a plain substring search over the file would read the
    explanation as the mechanism, which is the mistake these source-level tests exist to catch in
    the other direction.
    """
    import ast
    src = MEASURE_PY.read_text(encoding="utf-8")
    fn = next(n for n in ast.parse(src).body
              if isinstance(n, ast.FunctionDef) and n.name == name)
    stmts = fn.body
    if stmts and isinstance(stmts[0], ast.Expr) and isinstance(stmts[0].value, ast.Constant):
        stmts = stmts[1:]
    return "\n".join(ast.get_source_segment(src, s) or "" for s in stmts)


@pytest.mark.parametrize("reader", ["internal_faces", "patch_geometry"])
def test_the_per_face_python_loop_is_gone_from_both_readers(reader):
    """The loop py-spy caught the plate inside. If it comes back, so does 2.5 hours per number."""
    code = _code_of(reader)
    assert "n[0] += (a[1] - b[1])" not in code, (
        f"the per-face scalar Newell loop is back in {reader}")
    assert "v.mean(axis=0)" not in code, f"a per-face centroid loop is back in {reader}"
    assert "for k in range(" not in code, f"{reader} walks faces one at a time again"
    assert "face_geometry(" in code


def test_the_helper_accumulates_over_the_vertex_index_and_does_not_reduce():
    """The measured trap, as a source guard: `np.sum` over the vertex axis is NOT bit-identical."""
    code = _code_of("face_geometry")
    assert "for q in range(nv):" in code
    assert "+= (A[:, 1] - B[:, 1])" in code
    assert ".sum(axis=1)" not in code and "np.sum(" not in code, (
        "a reduction over the vertex axis reorders the addition; see the test above")


# #
# a fallback that is slow must not also be silent
# #
class _Boom:
    """A pool that will not start, as a container with no /dev/shm gives."""

    def __init__(self, *a, **k):
        raise OSError("[Errno 38] Function not implemented: no /dev/shm in this container")


class _Short:
    """A pool that starts and then loses parts, which is a wrong answer and not a slow one."""

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def map(self, fn, chunks):
        return [None for _ in chunks]


def _soup(n, rng, scale=1.0e-3):
    a = rng.random((n, 3)) * scale
    return np.stack([a, a + rng.normal(0, scale * 0.3, (n, 3)),
                     a + rng.normal(0, scale * 0.3, (n, 3))], axis=1)


def test_a_pool_that_raises_records_the_exception_and_still_answers(monkeypatch):
    """THE DEFECT: `except Exception: return None` cost 45 minutes of wrong diagnosis.

    A serial next stage and a failed pool looked the same from outside, on a run that was being
    watched for exactly that. Falling back is still the behaviour; being silent is not.
    """
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", _Boom)
    rng = np.random.default_rng(41)
    tri = _soup(120, rng)
    pts = rng.random((400, 3)) * 1e-3
    assert M._parallel_chunks(pts, tri, 8, 50) is None, "the fallback itself must not raise"
    note = M.last_parallel_fallback()
    assert note is not None, "a pool that could not start left no record of why"
    assert note["error"] == "OSError"
    assert "/dev/shm" in note["message"]
    assert "pool" in note["reason"]
    assert note["workers"] == 8 and note["chunks"] == 8
    # and the answer is still the right one, taken serially. The record is read straight after the
    # workers=8 call, because the next call clears it - that is what makes it this call's reason.
    got = M.distance_to_surface(pts, tri, tree_chunk=50, workers=8)
    through = M.last_parallel_fallback()
    assert through is not None and through["error"] == "OSError", (
        "distance_to_surface must hand its caller the reason it answered on one core")
    want = M.distance_to_surface(pts, tri, tree_chunk=50)
    assert np.array_equal(got, want), "the serial fallback changed the answer"


def test_a_pool_that_loses_parts_is_recorded_too(monkeypatch):
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", _Short)
    rng = np.random.default_rng(42)
    tri = _soup(80, rng)
    pts = rng.random((300, 3)) * 1e-3
    assert M._parallel_chunks(pts, tri, 4, 50) is None
    note = M.last_parallel_fallback()
    assert note is not None and note["error"] is None
    assert "empty" in note["reason"], note
    got = M.distance_to_surface(pts, tri, tree_chunk=50, workers=4)
    assert np.array_equal(got, M.distance_to_surface(pts, tri, tree_chunk=50))


def test_a_single_chunk_records_why_it_was_serial():
    """Not a failure, but the lead still could not tell it from one. One chunk cannot be split,
    so a pool for it is pure cost - and that is a reason, which is what was missing."""
    rng = np.random.default_rng(43)
    tri = _soup(60, rng)
    pts = rng.random((30, 3)) * 1e-3
    assert M._parallel_chunks(pts, tri, 8, 20_000) is None
    note = M.last_parallel_fallback()
    assert note is not None
    assert note["chunks"] == 1 and note["workers"] == 8
    assert "cannot split" in note["reason"], note


def test_a_pool_that_ran_leaves_no_reason_behind_it():
    rng = np.random.default_rng(44)
    tri = _soup(90, rng)
    pts = rng.random((400, 3)) * 1e-3
    out = M._parallel_chunks(pts, tri, 2, 100)
    assert out is not None, "this machine could not start a pool, so this assertion is untestable"
    assert M.last_parallel_fallback() is None, (
        "a pool that ran must not leave a stale reason for the next reader to believe")


def test_the_record_is_cleared_on_entry_so_it_describes_this_call():
    """A stale reason is worse than none: it says one core about a call that had sixteen."""
    rng = np.random.default_rng(45)
    tri = _soup(60, rng)
    pts = rng.random((30, 3)) * 1e-3
    M.distance_to_surface(pts, tri, tree_chunk=20_000, workers=8)      # one chunk, so a reason
    assert M.last_parallel_fallback() is not None
    M.distance_to_surface(pts, tri, tree_chunk=10, workers=2)          # a pool that can run
    assert M.last_parallel_fallback() is None


def test_workers_one_leaves_no_reason_because_no_pool_was_asked_for():
    rng = np.random.default_rng(46)
    tri = _soup(60, rng)
    pts = rng.random((300, 3)) * 1e-3
    M.distance_to_surface(pts, tri, tree_chunk=10, workers=8)
    M.distance_to_surface(pts, tri, tree_chunk=10, workers=1)
    assert M.last_parallel_fallback() is None


def test_the_wall_measurement_carries_the_reason_it_was_serial():
    """`distance_to_surface`'s own caller gets the reason, not just a module-level global."""
    rng = np.random.default_rng(47)
    tri = _soup(80, rng)
    c = rng.random((40, 3)) * 1e-3
    u = np.tile(np.array([[0.0, 1.0, 0.0]]), (40, 1))
    p = M.Patch("w", c, u, np.full(40, 1e-9))
    r = M.wall_position_error(p, tri, workers=16)
    assert r["workers"] == 16
    assert r["parallel_fallback"] is not None, (
        "40 face centres are one chunk, so this ran on one core and the report must say so")
    assert "cannot split" in r["parallel_fallback"]["reason"]


def test_the_fallback_is_recorded_rather_than_raised():
    """Source-level, because the alternative to a silent fallback is not an exception. Every
    reason a pool fails - no fork, a daemonic parent, no /dev/shm - is a reason to be slower."""
    import re
    src = MEASURE_PY.read_text(encoding="utf-8")
    i = src.index("def _parallel_chunks(")
    body = src[i:src.index("\ndef ", i + 10)]
    assert not re.search(r"\braise\b", body), "_parallel_chunks must fall back, not raise"
    assert body.count("_note_parallel_fallback(") == 5, (
        "every exit from _parallel_chunks must say why, including the successful one that clears "
        "the record")
    assert "except Exception as e" in body and "exc=e" in body, (
        "the bare `except Exception: return None` is what made a failed pool invisible")


# #
# and the routes that never reach the pool at all, which is where the first fix stopped
# #
#: Every way `distance_to_surface` can answer WITHOUT entering `_parallel_chunks`, and a fragment
#: the recorded reason has to carry.
#:
#: THE DEFECT, MEASURED. The record was written only inside `_parallel_chunks`, and that is reached
#: only on the cKDTree branch, so all four of these answered on one core with `workers=16` and left
#: `last_parallel_fallback()` at None - which is the single reading that reader promises means "the
#: pool ran, or none was asked for". It is the exact failure the record exists to prevent, one
#: branch over.
SERIAL_ROUTES = ("dense-forced", "no-scipy", "no-triangles", "no-points")


def _serial_route(name, monkeypatch, rng):
    """Set up one of `SERIAL_ROUTES`. Returns (points, tri, kwargs, reason fragment).

    No `_parallel_chunks` double anywhere: a test that patches the pool out cannot tell whether
    the real function reaches it, and reaching it is the whole question here.
    """
    tri = _soup(120, rng)
    pts = rng.random((400, 3)) * 1e-3
    if name == "dense-forced":
        return pts, tri, {"dense": True}, "dense=True"
    if name == "no-scipy":
        # The import is inside the function, so `None` in sys.modules is what an environment
        # without scipy looks like from in there: `from scipy.spatial import cKDTree` raises
        # ImportError and the function sets cKDTree to None.
        monkeypatch.setitem(sys.modules, "scipy.spatial", None)
        return pts, tri, {"tree_chunk": 50}, "cKDTree"
    if name == "no-triangles":
        return pts, np.zeros((0, 3, 3)), {"tree_chunk": 50}, "0 triangles"
    if name == "no-points":
        return np.zeros((0, 3)), tri, {"tree_chunk": 50}, "0 points"
    raise AssertionError(f"unknown route {name!r}")


@pytest.mark.parametrize("route", SERIAL_ROUTES)
def test_every_route_that_answers_serially_records_why(route, monkeypatch):
    """`workers=16` and a one-core answer must leave a reason, on every route and not just the pool's.

    This drives the real `distance_to_surface`. The three tests above it reach the pool and are
    about what the pool did; these four never reach it, and each one used to come back with the
    number and no word about how long it had taken to get it.
    """
    rng = np.random.default_rng(51)
    pts, tri, kw, fragment = _serial_route(route, monkeypatch, rng)
    out = M.distance_to_surface(pts, tri, workers=16, **kw)
    note = M.last_parallel_fallback()
    assert note is not None, (
        f"route {route!r} answered on one core for a 16-worker call and left no reason, so a "
        f"caller cannot tell it from a pool that ran")
    assert fragment in note["reason"], (route, note)
    assert note["workers"] == 16, note
    assert note["error"] is None and note["message"] is None, (
        "none of these four is an exception, so claiming one would be inventing a failure")
    assert len(out) == len(pts)


@pytest.mark.parametrize("route", SERIAL_ROUTES)
def test_one_worker_on_the_same_routes_leaves_no_reason(route, monkeypatch):
    """The other half of the claim. `None` has to keep meaning "a pool ran, or none was asked for",
    so a route asked for ONE core must not report a fallback it never fell back from."""
    rng = np.random.default_rng(52)
    pts, tri, kw, _ = _serial_route(route, monkeypatch, rng)
    M.distance_to_surface(pts, tri, workers=1, **kw)
    assert M.last_parallel_fallback() is None, (
        f"route {route!r} invented a fallback for a single-worker call: "
        f"{M.last_parallel_fallback()}")


def test_the_no_scipy_route_really_did_answer_on_the_dense_path(monkeypatch):
    """A reason is only worth having if it is attached to the route it describes.

    With `scipy.spatial` unimportable the answer comes back BIT-IDENTICAL to the dense path, which
    is how this route is known to be serial at all rather than assumed to be.
    """
    rng = np.random.default_rng(53)
    tri = _soup(150, rng)
    pts = rng.random((300, 3)) * 1e-3
    want = M.distance_to_surface(pts, tri, dense=True)
    monkeypatch.setitem(sys.modules, "scipy.spatial", None)
    got = M.distance_to_surface(pts, tri, tree_chunk=50, workers=16)
    assert np.array_equal(got, want), (
        "with no cKDTree the answer should be the dense path's, bit for bit; it was not, so this "
        "route is not the one the reason names")
    assert "cKDTree" in M.last_parallel_fallback()["reason"]


def test_the_dense_route_still_gives_the_dense_answer_while_it_records(monkeypatch):
    """Recording must not change the measurement. `dense=True` with and without workers is the
    same array, which is what `test_the_dense_path_ignores_workers` asserts from the other side."""
    rng = np.random.default_rng(54)
    tri = _soup(90, rng)
    pts = rng.random((200, 3)) * 1e-3
    a = M.distance_to_surface(pts, tri, dense=True)
    assert M.last_parallel_fallback() is None
    b = M.distance_to_surface(pts, tri, dense=True, workers=8)
    assert np.array_equal(a, b)
    assert M.last_parallel_fallback()["workers"] == 8


def test_the_no_work_routes_say_there_was_nothing_to_split_and_not_that_something_failed():
    """Zero triangles and zero points are not failures, and the reason has to read like it.

    Both carry `chunks=0`, because "0 chunks" is the honest count of work there was to divide, and
    a caller that greps the reason for a pool problem must not find one here.
    """
    rng = np.random.default_rng(55)
    tri = _soup(70, rng)
    got = M.distance_to_surface(np.zeros((5, 3)), np.zeros((0, 3, 3)), workers=16)
    note = M.last_parallel_fallback()
    assert np.isinf(got).all() and len(got) == 5
    assert note["chunks"] == 0 and note["error"] is None, note
    assert "0 triangles" in note["reason"] and "split" in note["reason"], note

    assert len(M.distance_to_surface(np.zeros((0, 3)), tri, workers=16)) == 0
    note = M.last_parallel_fallback()
    assert note["chunks"] == 0 and note["error"] is None, note
    assert "0 points" in note["reason"] and "split" in note["reason"], note


def test_the_readers_docstring_claim_is_the_one_the_code_keeps():
    """The claim is "None means the pool ran, or none was asked for". It was false on four routes.

    Source-level and deliberately so: the claim lives in a docstring, and the four behavioural
    tests above are what make it true. This one fails if the docstring goes back to describing a
    record that only `_parallel_chunks` writes.
    """
    doc = M.last_parallel_fallback.__doc__
    assert "the pool ran, or no pool was asked for" in doc
    for word in ("dense", "scipy", "no triangles", "no points"):
        assert word in doc, (
            f"{word!r} is a route that answers serially without reaching the pool, and the reader's "
            f"own docstring has to account for it or the claim is false again")
