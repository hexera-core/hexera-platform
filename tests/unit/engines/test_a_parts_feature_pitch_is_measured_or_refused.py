"""A part's feature pitch is READ OFF THE CAD, and a part that has none is told so.

THE DEFECT THESE TESTS EXIST TO MAKE IMPOSSIBLE. `plan.py` sets the along-channel cell from the
channel WIDTH and nothing else, so the plate's mesh came out with a 100.603622 um z lattice against
the CAD's 100.000 um z-normal walls: a +0.603622 um beat per 100 um that walks half a cell in
8.33 mm and leaves a worst face 49.698342 um off the wall it is meant to be. The division count was
wrong by three, 497 where the part wants 500. `measure.surface_lattice` is how the engine can find
that 100.000 um for itself, and a hardcoded 100 um would be the kind of number this branch keeps
having to retract.

AND THE HARD PART IS THE REFUSAL, not the fit. Any plane set has a best uniform pitch, and on an
axis whose features are not on a lattice that number belongs to nothing. This part's own x axis is
the case: 1,184 planes whose strongest periodic component scores a phase concentration of 0.9539 -
higher than the whole-part z lattice that IS answered - and which accounts for 65.495% of the
x-normal area. So most of what is asserted below is about what the function will NOT say.

Every assertion here is a PROPERTY. The one place a measured number appears is the real part's z
pitch, and it is asserted as "100.000 um to within 0.1 nm" and "under 10 nm of residual", which are
the bars, not the digits that came out.
"""
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import measure as M

#: The customer part's own z pitch, which is the number the engine needs to stop guessing.
PITCH = 100.0e-6

#: The real files and the engine's own windows. `BAND` is `bodyfit_engine_three.BAND_LO/BAND_HI`
#: and `CULL` is the domain box grown 3 mm, which is the cull `distance_to_surface` quotes
#: (39,787 of 52,334 triangles).
FLUID = Path("/home/rehaan/corintis_fitted/fluid.stl")
BAND = (0.021610178, 0.023110000)
CULL = ((-8.927475e-3, 16.681658e-3, 13.909599e-3),
        (54.774386e-3, 26.110000e-3, 69.909596e-3))
_NO_CAD = pytest.mark.skipif(not FLUID.exists(),
                             reason=f"{FLUID} is not on this machine; the customer CAD lives on "
                                    f"the laptop and the mesh box only")


def _tris_at(axis: int, coords, *, side: float = 1.0e-3, origin=(0.0, 0.0, 0.0)):
    """One triangle per coordinate, normal to `axis` and lying in the plane `axis = coord`.

    A right triangle with legs `side` along the two other axes, so its area is `side ** 2 / 2` and
    its centroid sits exactly on the plane. `origin` places the right-angle corner in the other two
    axes, which is how a plane is put inside or outside a depth band.
    """
    a, b = [i for i in range(3) if i != axis]
    out = []
    for c in coords:
        v0 = list(origin)
        v0[axis] = float(c)
        v1, v2 = list(v0), list(v0)
        v1[a] += side
        v2[b] += side
        out.append((v0, v1, v2))
    return np.asarray(out, dtype=float)


def test_an_exact_lattice_is_recovered_at_the_precision_of_the_input():
    lines = [0, 1, 2, 5, 9, 14, 20, 21, 30, 31, 44, 50]
    coords = [9.6e-6 + k * PITCH for k in lines]
    r = M.surface_lattice(_tris_at(2, coords), 2)
    assert r["why"] == ""
    assert r["n_planes"] == len(lines)
    assert r["inlier_planes"] == len(lines)
    assert r["outlier_planes"] == 0
    assert r["pitch_m"] == pytest.approx(PITCH, rel=1e-12)
    assert r["phase_m"] == pytest.approx(9.6e-6, abs=1e-15)
    # a picometre on a 100 um pitch: there is no noise in the input and none in the answer
    assert r["residual_m"] < 1e-12
    assert r["residual_all_m"] < 1e-12
    assert r["area_share"] == pytest.approx(1.0)


def test_the_pitch_is_fitted_over_the_planes_and_not_taken_off_one_gap():
    # Every plane carries 1 nm of noise, a hundred-thousandth of the pitch. A pitch read off any
    # ONE gap carries that noise divided by that gap's own line count, 3 to 6 here; a least-squares
    # fit over the whole set carries it divided by the spread of the line indices, which is 68. Two
    # orders of magnitude, and it is the whole reason this is a fit and not a histogram.
    #
    # The line indices are coprime deliberately. On lines that share a factor - 0, 3, 6, 9 ... -
    # the planes really are on a 300 um lattice as well as a 100 um one, and the coarsest that fits
    # is the answer, which is a different test (see the submultiple one below).
    rng = np.random.default_rng(7)
    lines = np.array([0, 3, 7, 10, 14, 19, 23, 28, 31, 37, 42, 48, 53, 57])
    noise = rng.uniform(-1.0e-9, 1.0e-9, len(lines))
    coords = 9.6e-6 + lines * PITCH + noise
    r = M.surface_lattice(_tris_at(2, coords), 2)
    assert r["why"] == ""
    assert abs(r["pitch_m"] - PITCH) < 1.0e-10
    # and the noise is REPORTED rather than fitted away: the residual is the noise's own size
    assert 1.0e-10 < r["residual_m"] < 3.0e-9
    gaps = np.diff(coords) / np.diff(lines)
    assert abs(r["pitch_m"] - PITCH) < np.median(np.abs(gaps - PITCH))


def test_planes_at_random_positions_are_refused_and_the_best_fit_is_not_returned():
    # 40 planes uniform over 40 mm, which is this part's own z span and about its own plane count.
    # The closest two land 7.58 um apart, so the clustering merges none of them and the count is
    # the input count.
    rng = np.random.default_rng(11)
    coords = np.sort(rng.uniform(0.0, 40.0e-3, 40))
    assert np.diff(coords).min() > M.LATTICE_CLUSTER_TOL_M
    r = M.surface_lattice(_tris_at(2, coords), 2)
    assert r["pitch_m"] is None
    assert r["phase_m"] is None
    assert r["residual_m"] is None
    assert r["area_share"] is None
    assert r["n_planes"] == 40
    assert "not on a uniform lattice" in r["why"]
    # the refusal carries numbers, and the best fit comes back only under `rejected`
    assert "um" in r["why"] and "%" in r["why"]
    assert r["rejected"]["pitch_m"] > 0.0
    assert r["rejected"]["area_share"] < M.LATTICE_AREA_FLOOR


def test_two_planes_cannot_define_a_pitch():
    r = M.surface_lattice(_tris_at(2, [0.0, 7.0e-6]), 2)
    assert r["n_planes"] == 2
    assert r["pitch_m"] is None
    assert "two planes" in r["why"]
    assert "7.000000 um" in r["why"]


def test_a_lattice_resting_on_two_planes_is_refused_however_much_area_it_carries():
    # THE SHAPE OF THE REAL PART'S y AXIS. Two planes carry almost all the area and their gap
    # divides, so a lattice through just those two scores a zero residual and a 99% area share -
    # on any input at all, because a uniform pitch through two planes fits them exactly whatever
    # their spacing. The area floor alone would pass this.
    tris = np.concatenate([_tris_at(1, [0.0, 800.0e-6], side=2.0e-3),
                           _tris_at(1, [1234.5e-6], side=0.2e-3)])
    r = M.surface_lattice(tris, 1)
    assert r["n_planes"] == 3
    assert r["pitch_m"] is None
    assert r["inlier_planes"] == 2
    assert r["rejected"]["area_share"] > M.LATTICE_AREA_FLOOR
    assert r["rejected"]["residual_m"] < 1e-12
    assert "rests on 2 of them" in r["why"]


def test_one_plane_off_the_lattice_shows_up_without_moving_the_fit():
    lines = [0, 1, 2, 5, 9, 14, 20, 21, 30, 31]
    coords = [9.6e-6 + k * PITCH for k in lines]
    clean = M.surface_lattice(_tris_at(2, coords), 2)
    stray = 9.6e-6 + 4 * PITCH + 0.37 * PITCH
    r = M.surface_lattice(np.concatenate([_tris_at(2, coords),
                                          _tris_at(2, [stray], side=0.4e-3)]), 2)
    assert r["why"] == ""
    assert r["n_planes"] == len(lines) + 1
    assert r["pitch_m"] == pytest.approx(clean["pitch_m"], rel=1e-12)
    assert r["phase_m"] == pytest.approx(clean["phase_m"], abs=1e-12)
    # the lattice is untouched, and the stray plane is in the OTHER residual and in the share
    assert r["residual_m"] < 1e-12
    assert r["residual_all_m"] == pytest.approx(0.37 * PITCH, rel=1e-9)
    assert M.LATTICE_AREA_FLOOR < r["area_share"] < 1.0
    assert r["outlier_planes"] == 1
    assert r["outliers"][0][0] == pytest.approx(stray)
    assert r["outliers"][0][2] == pytest.approx(0.37 * PITCH, rel=1e-9)


def test_the_phase_is_inside_the_pitch_and_a_shift_leaves_the_pitch_alone():
    lines = [0, 1, 2, 5, 9, 14, 20, 21]
    base = [9.6e-6 + k * PITCH for k in lines]
    a = M.surface_lattice(_tris_at(2, base), 2)
    assert 0.0 <= a["phase_m"] < a["pitch_m"]
    for shift in (3 * PITCH, 0.25 * PITCH, -7.5 * PITCH, 1.0e-3, -1.0e-3):
        b = M.surface_lattice(_tris_at(2, [c + shift for c in base]), 2)
        assert b["why"] == ""
        assert b["pitch_m"] == pytest.approx(a["pitch_m"], rel=1e-12)
        assert 0.0 <= b["phase_m"] < b["pitch_m"]
        assert b["phase_m"] == pytest.approx((a["phase_m"] + shift) % a["pitch_m"], abs=1e-12)


def test_a_part_at_negative_coordinates_still_reports_a_phase_inside_its_pitch():
    # NOT hypothetical: this part's own z runs to -6.590430 mm, and its y to nothing of the sort,
    # so an engine that reads a lattice off a surface reads negative coordinates. A phase is a
    # position modulo a pitch, the circular mean of a phase past half a pitch comes back NEGATIVE
    # from `arctan2`, and 90.4 um of a 100 um pitch is past half of it.
    lines = [0, 1, 2, 5, 9, 14, 20]
    coords = [-3.0e-3 + 90.4e-6 + k * PITCH for k in lines]
    assert max(coords) < 0.0
    r = M.surface_lattice(_tris_at(2, coords), 2)
    assert r["why"] == ""
    assert r["pitch_m"] == pytest.approx(PITCH, rel=1e-12)
    assert 0.0 <= r["phase_m"] < r["pitch_m"]
    assert r["phase_m"] == pytest.approx(90.4e-6, abs=1e-15)
    assert r["residual_m"] < 1e-12


def test_the_pitch_is_the_coarsest_one_that_fits_and_never_a_submultiple():
    # Half a pitch fits everything a pitch fits, and so does a quarter and an eighth, all three at
    # the identical area share. The part has the coarsest of them.
    lines = [0, 1, 2, 3, 5, 8, 13, 21]
    coords = [9.6e-6 + k * PITCH for k in lines]
    r = M.surface_lattice(_tris_at(2, coords), 2)
    assert r["pitch_m"] == pytest.approx(PITCH, rel=1e-12)


def test_a_lattice_no_two_of_whose_planes_are_neighbours_is_still_found():
    # Not one gap here is a single pitch: they are 5, 5, 3, 8 and 8 lines. The pitch is found
    # because the candidates are the gaps over 1..LATTICE_DIV_MAX, and that is also the one thing
    # this search cannot do without - see the constant.
    lines = [0, 5, 10, 13, 21, 29]
    coords = [9.6e-6 + k * PITCH for k in lines]
    r = M.surface_lattice(_tris_at(2, coords), 2)
    assert r["why"] == ""
    assert min(np.diff(coords)) > 2.5 * PITCH
    assert r["pitch_m"] == pytest.approx(PITCH, rel=1e-12)


def test_a_planes_position_is_where_its_area_is():
    # A plane is a cluster and a cluster is as wide as the clustering tolerance, so what sits
    # inside one decides where the plane IS. One sliver 1.5 um off a wall, inside the tolerance and
    # carrying a four-hundredth of that wall's area, may move the plane by its share of 1.5 um and
    # not by half of it: at the area's mean that is 3.7 nm, at the triangles' mean it is 750.
    lines = [0, 1, 2, 5, 9, 14]
    coords = [9.6e-6 + k * PITCH for k in lines]
    tris = np.concatenate([_tris_at(2, coords),
                           _tris_at(2, [coords[3] + 1.5e-6], side=5.0e-5)])
    r = M.surface_lattice(tris, 2)
    assert r["why"] == ""
    assert r["n_planes"] == len(lines)          # the sliver joined a plane, it did not make one
    assert r["residual_m"] < 2.0e-8
    assert r["pitch_m"] == pytest.approx(PITCH, abs=1.0e-10)


def test_an_axis_the_part_has_no_walls_normal_to_is_not_a_pitch_it_missed():
    r = M.surface_lattice(_tris_at(2, [0.0, PITCH, 2 * PITCH]), 0)
    assert r["pitch_m"] is None
    assert r["axis_triangles"] == 0
    assert "no triangle" in r["why"]
    assert "degrees of axis 0" in r["why"]


def test_the_band_and_the_cull_decide_which_planes_are_in_the_answer():
    # Three z-normal walls, two of them down in a band on axis 1 and the third 5 mm above it. The
    # band and the cull are the caller's windows and they have to be the ones that apply, or every
    # number this function returns belongs to a different part of the part.
    low = _tris_at(2, [0.0, PITCH, 2 * PITCH], origin=(0.0, 0.0, 0.0))
    high = _tris_at(2, [3 * PITCH], origin=(0.0, 5.0e-3, 0.0))
    tris = np.concatenate([low, high])
    assert M.surface_lattice(tris, 2)["n_planes"] == 4
    assert M.surface_lattice(tris, 2, band=(0.0, 1.5e-3))["n_planes"] == 3
    assert M.surface_lattice(tris, 2, band=(4.5e-3, 6.5e-3))["n_planes"] == 1
    assert M.surface_lattice(tris, 2, cull_box=((-1.0, -1.0, -1.0),
                                                (1.0, 1.0e-3, 1.0)))["n_planes"] == 3
    r = M.surface_lattice(tris, 2, band=(20.0e-3, 21.0e-3))
    assert r["pitch_m"] is None
    assert r["kept_triangles"] == 0
    assert "no triangle left after the band" in r["why"]


@_NO_CAD
def test_the_real_parts_z_walls_are_on_a_hundred_micron_grid():
    r = M.surface_lattice(FLUID, 2, band=BAND, cull_box=CULL, angle_deg=1.0, scan=False)
    assert r["why"] == ""
    assert r["pitch_m"] == pytest.approx(100.0e-6, abs=1.0e-10)
    assert r["residual_m"] < 10.0e-9
    assert r["area_share"] == pytest.approx(1.0)
    assert 0.0 <= r["phase_m"] < r["pitch_m"]
    assert r["inlier_planes"] == r["n_planes"] >= M.LATTICE_MIN_PLANES


@_NO_CAD
def test_the_real_parts_x_walls_are_refused_despite_being_periodic():
    r = M.surface_lattice(FLUID, 0, band=BAND, cull_box=CULL, angle_deg=1.0, scan=False)
    assert r["pitch_m"] is None
    assert "not on a uniform lattice" in r["why"]
    # NOT for want of a periodic component. x has one, at the channel pitch, and it is stronger
    # than the whole-part z lattice that this same function answers.
    assert r["rejected"]["phase_concentration"] > 0.9
    assert r["rejected"]["area_share"] < M.LATTICE_AREA_FLOOR
    assert r["rejected"]["residual_all_m"] > 10.0e-6
