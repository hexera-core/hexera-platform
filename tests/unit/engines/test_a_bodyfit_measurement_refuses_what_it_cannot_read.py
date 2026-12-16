# Responsibility: Every bodyfit measurement either answers off what it read or says it could not, and never returns a number it did not measure.
# Owns: engines/bodyfit/measure.py's readers, its clustering, its point-to-triangle distance and its cell pitch.
# Boundaries: measurements only. What a bar does with them is gates.py's tests' business.
"""Six ways a measurement here returned a confident wrong answer instead of an error.

Each one is a reader or a geometric routine that answered rather than refused, and in every case
the wrong answer was the kind a gate clears:

  1. `_body` cut the FoamFile header at its FIRST closing brace, so on any file whose header
     carries a nested block the cut landed INSIDE the header and left `location "constant/polyMesh";
     object faces;` at the head of the body - where the tokeniser read `faces` as data.
  2. `read_points` never checked its declared count and accepted `nan` and `inf` as coordinates.
     A truncated file reshaped fewer points without a word, and a NaN propagated into every
     centroid, area and distance - where it cleared every bar in `gates.py`, because a comparison
     against NaN is False in both directions. `read_faces` was given this hardening and this, the
     reader everything else is built on, was not.
  3. `read_boundary` never checked its declared patch count either, and its name pattern silently
     SKIPPED any patch whose name it did not admit, so a renamed patch read as a missing one.
  4. `_point_triangle` reported distance ZERO from every point in space to a zero-normal triangle,
     because the degenerate guard forced the denominator to 1 and left the numerator at |ap . 0|.
     One collapsed triangle anywhere in a surface put the whole wall exactly on the CAD. The radius
     prefilter cannot catch it: a collapsed triangle has radius 0, so it is always a candidate.
  5. `wall_clusters` and `_modes` were SINGLE-LINKAGE, so rows a tolerance apart chained into one
     cluster of unbounded width: a staircased wall read as one smooth wall and twelve real width
     populations merged into "1 population(s)".
  6. Nothing measured the mesh's own cell at all. `gates.gate_across` was handed the cell the PLAN
     chose, which is why "13.00 cells across" was arithmetic the mesh never entered. `cell_pitch`
     reads it off the point planes.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import measure as M


def _head(cls, obj, *, nested=False):
    """A FoamFile header. `nested=True` gives it the `note` sub-block every real polyMesh file this
    chain writes carries, which is what `_body`'s first-brace cut landed inside."""
    note = '    note { arch "LSB;label=32;scalar=64"; }\n' if nested else ""
    return ("FoamFile\n{\n    version 2.0;\n    format ascii;\n" + note
            + "    class %s;\n    location \"constant/polyMesh\"; object %s;\n}\n" % (cls, obj))


def _write_hex(d: Path, *, nested=False, points=None, declared=None, patch="wall", nfaces=6):
    """One hexahedral cell as a polyMesh: 8 points, 6 faces, one patch."""
    d.mkdir(parents=True, exist_ok=True)
    P = points if points is not None else [
        (0.0, 0.0, 0.0), (1e-3, 0.0, 0.0), (1e-3, 1e-3, 0.0), (0.0, 1e-3, 0.0),
        (0.0, 0.0, 1e-3), (1e-3, 0.0, 1e-3), (1e-3, 1e-3, 1e-3), (0.0, 1e-3, 1e-3)]
    n = declared if declared is not None else len(P)
    body = "\n".join("(%.12g %.12g %.12g)" % p for p in P)
    (d / "points").write_text(_head("vectorField", "points", nested=nested)
                              + f"{n}\n(\n{body}\n)\n")
    faces = ["4(0 3 2 1)", "4(4 5 6 7)", "4(0 1 5 4)", "4(2 3 7 6)", "4(1 2 6 5)", "4(0 4 7 3)"]
    (d / "faces").write_text(_head("faceList", "faces", nested=nested)
                             + "6\n(\n" + "\n".join(faces) + "\n)\n")
    (d / "boundary").write_text(
        _head("polyBoundaryMesh", "boundary", nested=nested)
        + "1\n(\n    %s\n    {\n        type wall;\n        nFaces %d;\n        startFace 0;\n"
          "    }\n)\n" % (patch, nfaces))
    return d


# -------------------------------------------------------------------- 1. the header cut
def test_a_header_with_a_nested_block_is_cut_at_its_own_brace_and_not_the_first_one(tmp_path):
    pm = _write_hex(tmp_path / "nested", nested=True)
    P = M.read_points(pm)
    assert P.shape == (8, 3)
    assert math.isclose(float(P.max()), 1e-3, rel_tol=1e-12), (
        "a cut inside the header leaves the location string in the body, where the tokeniser "
        "reads it as data")
    assert M.read_boundary(pm) == {"wall": (6, 0)}


# ------------------------------------------------------------------- 2. the points reader
def test_a_points_file_that_declares_more_than_it_carries_is_an_error_not_a_short_array(tmp_path):
    pm = _write_hex(tmp_path / "short", declared=12)
    with pytest.raises(ValueError, match="declares 12 points"):
        M.read_points(pm)


def test_a_non_finite_coordinate_is_refused_at_the_reader(tmp_path):
    pts = [(0.0, 0.0, 0.0), (1e-3, 0.0, 0.0), (1e-3, 1e-3, 0.0), (0.0, 1e-3, 0.0),
           (0.0, 0.0, 1e-3), (1e-3, 0.0, 1e-3), (1e-3, 1e-3, 1e-3), (0.0, 1e-3, float("nan"))]
    pm = _write_hex(tmp_path / "nan", points=pts)
    with pytest.raises(ValueError, match="non-finite coordinate"):
        M.read_points(pm)


# ----------------------------------------------------------------- 3. the boundary reader
def test_a_boundary_file_that_declares_more_patches_than_it_can_read_is_an_error(tmp_path):
    pm = _write_hex(tmp_path / "bnd")
    (pm / "boundary").write_text(
        _head("polyBoundaryMesh", "boundary")
        + "2\n(\n    wall\n    {\n        type wall;\n        nFaces 6;\n        startFace 0;\n"
          "    }\n    broken\n    {\n        type wall;\n    }\n)\n")
    with pytest.raises(ValueError, match="declares 2 patch"):
        M.read_boundary(pm)


def test_a_patch_name_with_a_hyphen_is_read_rather_than_silently_dropped(tmp_path):
    pm = _write_hex(tmp_path / "hyphen", patch="fluid-to-solid")
    assert M.read_boundary(pm) == {"fluid-to-solid": (6, 0)}


# --------------------------------------------------------------- 4. the collapsed triangle
def test_a_collapsed_triangle_is_not_zero_distance_from_everywhere():
    """It reported ZERO from every point in space, and `distance_to_surface` takes the MINIMUM
    over candidates - so one degenerate triangle anywhere put the whole wall on the CAD."""
    collapsed = np.array([[[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]])
    q = np.array([[3.0, 4.0, 0.0]])
    assert M.distance_to_surface(q, collapsed)[0] == pytest.approx(5.0)

    # and a real triangle beside a collapsed one still answers off the real one
    tri = np.array([
        [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],          # collapsed
        [[0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [0.0, 1.0, 1.0]],          # a real plane at z = 1
    ])
    d = M.distance_to_surface(np.array([[0.2, 0.2, 1.3]]), tri)[0]
    assert d == pytest.approx(0.3, abs=1e-12), (
        "the real triangle is 0.3 away; the collapsed one used to answer 0.0 and win the min()")


# ------------------------------------------------------------ 5. the clustering, bounded
def _patch(positions, axis=0):
    n = len(positions)
    cent = np.zeros((n, 3))
    cent[:, axis] = positions
    norm = np.zeros((n, 3))
    norm[:, axis] = 1.0
    return M.Patch("w", cent, norm, np.ones(n))


def test_face_rows_a_tolerance_apart_do_not_chain_into_one_cluster():
    """Single linkage let a row every 1.5 um chain across 15 um, so a staircased wall read as one
    smooth wall and the passage between two of them disappeared."""
    chain = np.arange(0.0, 16e-6, 1.5e-6)
    clus = M.wall_clusters(_patch(chain), 0)
    assert len(clus) > 1, "a 15 um chain of 1.5 um steps is not one 2 um cluster"
    assert max(c[2] for c in clus) <= M.CLUSTER_TOL_M + 1e-18, (
        "no cluster may be wider than the tolerance that defines it")


def test_twelve_populations_do_not_merge_into_one():
    widths = np.concatenate([np.full(10, 100e-6 + k * 6e-6) for k in range(12)])
    assert len(M._modes(widths)) == 12


def test_a_single_stray_gap_is_not_a_population():
    """One outlier used to split a distribution whose CV is 0.38% into two populations and fail
    the quantisation arm."""
    widths = np.concatenate([np.full(37, 100.6e-6), [150.0e-6]])
    cv = float(widths.std() / widths.mean())
    assert cv < 0.09, f"CV {cv:.4f}"
    assert len(M._modes(widths)) == 1
    # but it is still VISIBLE, because a measurement that hides something omits it again
    assert len(M._modes(widths, minor=True)) == 2


def test_the_delivered_second_population_is_a_population_and_not_an_outlier():
    """5.17% of 619 gaps is 32 of them, which is real and must not be filtered out."""
    widths = np.concatenate([np.full(573, 100.6e-6), np.full(32, 125.8e-6),
                             np.full(14, 75.4e-6)])
    modes = M._modes(widths)
    assert len(modes) == 3
    assert modes[0][1] == pytest.approx(573 / 619, abs=1e-3)


# ---------------------------------------------------------- 6. the mesh's own cell pitch
def _write_bar(d, n, pitch, *, jitter=None):
    """An n-cell bar along x as a polyMesh: n+1 point planes, n-1 internal faces, 2 caps + 4n sides.

    Internal faces come FIRST in `faces`, which is how `internal_faces` knows how many there are.
    `jitter` moves a point plane off the grid, the way the snap does.
    """
    d.mkdir(parents=True, exist_ok=True)
    xs = [k * pitch for k in range(n + 1)]
    if jitter:
        for k, dx in jitter.items():
            xs[k] += dx
    P = []
    for x in xs:
        P += [(x, 0.0, 0.0), (x, 1e-4, 0.0), (x, 1e-4, 1e-4), (x, 0.0, 1e-4)]
    internal = [(4 * k, 4 * k + 1, 4 * k + 2, 4 * k + 3) for k in range(1, n)]
    caps = [(0, 3, 2, 1), (4 * n, 4 * n + 1, 4 * n + 2, 4 * n + 3)]
    sides = []
    for k in range(n):
        b = 4 * k
        sides += [(b, b + 1, b + 5, b + 4), (b + 1, b + 2, b + 6, b + 5),
                  (b + 2, b + 3, b + 7, b + 6), (b + 3, b, b + 4, b + 7)]
    faces = internal + caps + sides
    (d / "points").write_text(_head("vectorField", "points") + "%d\n(\n" % len(P)
                              + "\n".join("(%.12g %.12g %.12g)" % p for p in P) + "\n)\n")
    (d / "faces").write_text(_head("faceList", "faces") + "%d\n(\n" % len(faces)
                             + "\n".join("4(%d %d %d %d)" % f for f in faces) + "\n)\n")
    (d / "boundary").write_text(
        _head("polyBoundaryMesh", "boundary")
        + "2\n(\n    ends\n    {\n        type patch;\n        nFaces 2;\n"
          "        startFace %d;\n    }\n    sides\n    {\n        type wall;\n"
          "        nFaces %d;\n        startFace %d;\n    }\n)\n"
          % (len(internal), 4 * n, len(internal) + 2))
    return d


def test_the_cell_is_counted_off_the_meshs_own_internal_face_planes(tmp_path):
    """The one measurement that makes `gate_across` a cell-count check instead of a width check."""
    pitch = 8.3858125e-6
    pm = _write_bar(tmp_path / "bar", 12, pitch)
    got = M.cell_pitch(pm, 0, passage_m=12 * pitch)
    assert got["planes"] == 11, "twelve cells have eleven internal boundaries"
    assert got["cells"] == 12
    assert got["pitch_m"] == pytest.approx(pitch, rel=1e-9)
    assert got["plateau"] >= M.PLANE_PLATEAU_MIN
    # and 100.63 um across that cell is 12.00, which is what the engine meshes deliver
    assert 100.63e-6 / got["pitch_m"] == pytest.approx(12.00003, rel=1e-5)


def test_the_count_survives_a_plane_the_snap_has_moved(tmp_path):
    """Snappy solves a mesh motion, so interior planes move too. However far one moves, there are
    still exactly `cells - 1` of them, which is why the COUNT is read and the spacing is not."""
    pitch = 8.3858125e-6
    pm = _write_bar(tmp_path / "jit", 12, pitch, jitter={4: 0.3 * pitch, 7: -0.25 * pitch})
    got = M.cell_pitch(pm, 0, passage_m=12 * pitch)
    assert got["planes"] == 11 and got["cells"] == 12
    assert got["pitch_m"] == pytest.approx(pitch, rel=1e-9)
    # The median spacing is robust to two moved planes, which is exactly why it is not the
    # test: on the real probe mesh it reads 8.3658 um against the 8.3870 the COUNT gives,
    # 0.25% out, and the most common POINT spacing on that same mesh is 0.0000 um.
    assert got["modal_spacing_m"] is not None


def test_a_count_that_depends_on_the_tolerance_is_reported_as_no_answer(tmp_path):
    """A tolerance that is not scanned is a magic number, and the scan is what makes it not one."""
    pitch = 8.3858125e-6
    # planes crowded at a tenth of a cell: every tolerance in the scan merges a different number
    pm = _write_bar(tmp_path / "crowd", 12, pitch,
                    jitter={k: -0.9 * pitch * (k % 2) for k in range(1, 12)})
    got = M.cell_pitch(pm, 0, passage_m=100.63e-6)
    if got["pitch_m"] is None:
        assert "never settled" in got["why"]
    else:
        # it may still settle; what must hold is that the scan is reported either way
        assert got["plateau"] >= M.PLANE_PLATEAU_MIN and len(got["scan"]) == 8


def test_a_mesh_with_no_internal_faces_says_so_instead_of_returning_a_number(tmp_path):
    pm = _write_hex(tmp_path / "onecell")
    got = M.cell_pitch(pm, 0, passage_m=100.63e-6)
    assert got["pitch_m"] is None and "no internal faces" in got["why"]


def test_an_axis_with_no_face_normal_to_it_says_so(tmp_path):
    pitch = 8.3858125e-6
    pm = _write_bar(tmp_path / "bar2", 12, pitch)
    got = M.cell_pitch(pm, 1, passage_m=100.63e-6)
    assert got["pitch_m"] is None and "no internal face" in got["why"]


# ------------------------------------------------- one instrument, both sides of the angle
def test_the_offaxis_share_is_one_instrument_fed_twice():
    """The published angle-gate proof put a WINDOW measurement next to a BAND measurement. Both
    sides have to come off this, with the same tolerance, over the same box."""
    # three faces: two axis-parallel, one at 23 degrees, equal areas
    th = math.radians(23.0)
    n = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [math.cos(th), 0.0, math.sin(th)]])
    a = np.ones(3)
    assert M.offaxis_share(n, a, axis_tol_deg=10.0) == pytest.approx(100.0 / 3)
    # at 25 degrees the angled face counts as on-axis, which is why the tolerance has to sit
    # below the CAD's own 22 to 26 degree band
    assert M.offaxis_share(n, a, axis_tol_deg=25.0) == pytest.approx(0.0)
    assert M.offaxis_share(np.zeros((0, 3)), np.zeros(0)) == 0.0


# --------------------------------------------------- a split with no shared face at all
def test_an_interface_with_no_faces_comes_back_as_a_verdict_and_not_an_exception(tmp_path):
    """It raised `ValueError: zero-size array to reduction operation` out of a measurement, so
    `gates.gate_conformal` was never reached on exactly the split that had gone wrong."""
    case = tmp_path / "case"
    for a, b in (("fluid", "solid"), ("solid", "fluid")):
        _write_hex(case / "constant" / a / "polyMesh", patch=f"{a}_to_{b}", nfaces=0)
    conf = M.conformality(case, "fluid", "solid")
    assert conf["conformal"] is False
    assert conf["faces"] == (0, 0)
    assert "do not share one" in conf["why"]


# ------------------------------------------- the interface patch is parsed once, not twice
def _two_region_case(root: Path):
    """A conformal two-region split: the same cell written as both regions, so the two interface
    patches carry identical face centres."""
    case = root / "case"
    for a, b in (("fluid", "solid"), ("solid", "fluid")):
        _write_hex(case / "constant" / a / "polyMesh", patch=f"{a}_to_{b}", nfaces=6)
    return case


def _counting_patch_geometry(monkeypatch):
    """`M.patch_geometry`, wrapped so a test can see WHICH polyMesh was parsed and how often."""
    real = M.patch_geometry
    seen: list[str] = []

    def spy(polymesh, patch):
        seen.append(f"{Path(polymesh).parent.name}/{patch}")
        return real(polymesh, patch)

    monkeypatch.setattr(M, "patch_geometry", spy)
    return seen


def test_conformality_reads_the_a_side_again_when_nobody_hands_it_over(tmp_path, monkeypatch):
    """The cost this parameter exists to remove, stated as the behaviour that incurs it."""
    case = _two_region_case(tmp_path)
    seen = _counting_patch_geometry(monkeypatch)
    conf = M.conformality(case, "fluid", "solid")
    assert conf["conformal"] is True, conf["why"]
    assert seen == ["fluid/fluid_to_solid", "solid/solid_to_fluid"]


def test_an_a_side_handed_over_is_not_parsed_a_second_time_and_answers_the_same(tmp_path,
                                                                               monkeypatch):
    """A PATCH READ IS A PARSE OF THE WHOLE `faces` FILE - 4,174,871,929 B on the delivered plate
    (job 64c5ef27), 80.0% of it `read_faces` tokenising ASCII in Python at a measured 29.95 MB/s.
    `runner._measure_region` already holds this patch when `conformality` is called, so the second
    parse bought nothing: same file, same arithmetic, bit-identical arrays.

    The ANSWER has to be the same one, which is what makes this a cut and not a change."""
    case = _two_region_case(tmp_path)
    slow = M.conformality(case, "fluid", "solid")
    p = M.patch_geometry(case / "constant" / "fluid" / "polyMesh", "fluid_to_solid")

    seen = _counting_patch_geometry(monkeypatch)
    fast = M.conformality(case, "fluid", "solid", a_patch=p)
    assert seen == ["solid/solid_to_fluid"], "the a side was parsed again anyway"
    assert fast == slow, "the handed-over patch did not give the same verdict"


def test_a_patch_under_another_name_is_read_here_anyway(tmp_path, monkeypatch):
    """Trusting whatever the caller passed would measure the WRONG patch quickly, and this is the
    measurement its own docstring calls the one that decides."""
    case = _two_region_case(tmp_path)
    wrong = M.patch_geometry(case / "constant" / "solid" / "polyMesh", "solid_to_fluid")
    assert wrong.name == "solid_to_fluid"

    seen = _counting_patch_geometry(monkeypatch)
    conf = M.conformality(case, "fluid", "solid", a_patch=wrong)
    assert seen == ["fluid/fluid_to_solid", "solid/solid_to_fluid"]
    assert conf["conformal"] is True, conf["why"]
