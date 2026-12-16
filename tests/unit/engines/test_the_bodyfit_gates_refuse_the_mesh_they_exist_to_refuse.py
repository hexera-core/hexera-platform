# Responsibility: The body-fitted gates pass a snapped mesh, refuse a quantised one, and decline to judge a window with nothing in it to judge.
# Owns: engines/bodyfit/gates.py's four decisions and the bars behind them.
# Boundaries: decisions only. The measurements they read are measure.py's tests' business.
"""The gate that was proposed first would have passed the mesh it exists to reject.

"How much of the wall area points along an axis" is inverted on this part. Measured in the fin
band: the delivered cut-cell wall is 100.0000% within half a degree of an axis and THE CAD ITSELF
is 90.17%, because the channel sidewalls genuinely are axis-parallel. So a perfect body-fitted mesh
scores about 90 and a pure staircase scores 100.

These tests feed the gates the two meshes that matter - the real snapped one and the real quantised
one, by their measured numbers - and hold them answering the right way round. Plus the third state
that is neither: a window where the CAD has no angled wall cannot test whether a mesh flattens
angles, and saying PASS there would be a lie of omission.
"""
from __future__ import annotations

from meshpipeline.engines.bodyfit import gates as G

UM = 1e-6

#: THE CELL PER AXIS IS WHAT THE POSITION BAR IS A FRACTION OF. `gate_position` takes it in the
#: shape `measure.cell_from_patch_areas` returns in its `cell_m` field: three lengths in metres in
#: axis order. The delivered plate's, measured: x 7.7390 um, y 107.1357, z 100.6036.
PLATE_CELL = (7.7390 * UM, 107.1357 * UM, 100.6036 * UM)


def _axis(mean_um, max_um, share):
    return {"faces": 1, "area_share": share, "mean_m": mean_um * UM, "max_m": max_um * UM}


#: The real snapped interface, from the engine's own run: 784 faces, area-weighted 0.000407 um.
#: `area_share_over` is the area share past each bar, which `gate_position` needs: the mean and
#: the p99 between them do not bound the tail, and a mesh with 1.9% of its area 50 um off the CAD
#: cleared both.
#:
#: `per_axis` IS SET BY THESE TESTS and the probe's own per-axis breakdown is not recorded: every
#: axis carries this run's recorded whole-wall mean and maximum, which reproduces the whole-wall
#: mean exactly whatever the shares are. The x cell is the probe's own measured 7.7408 um - its
#: widths divide by it to 13.0000 - and y and z are the delivered plate's measured cells, because
#: at 0.000407 um every axis clears a quarter of any of them by four orders.
SNAPPED_CELL = (7.7408 * UM, 107.1357 * UM, 100.6036 * UM)
SNAPPED_POSITION = {"faces": 784, "area_weighted_mean_m": 0.000407 * UM,
                    "median_m": 0.0, "p95_m": 0.000883 * UM, "p99_m": 0.023456 * UM,
                    "max_m": 0.070517 * UM,
                    "area_share_over": {1e-6: 0.0, 2e-6: 0.0, 5e-6: 0.0, 1e-5: 0.0, 5e-5: 0.0},
                    "per_axis": {"x": _axis(0.000407, 0.070517, 0.5),
                                 "y": _axis(0.000407, 0.070517, 0.3),
                                 "z": _axis(0.000407, 0.070517, 0.2)},
                    "why": ""}
#: A SYNTHETIC failing wall at 11 to 22 um, and NOT the delivered mesh: the delivered cut-cell
#: wall measures 0.323 um area-weighted by point-to-surface distance in the same window. 11 to 22
#: um was its channel WIDTH error restated as a position error, which is a different quantity.
QUANTISED_POSITION = {"faces": 16_619_777, "area_weighted_mean_m": 11.0 * UM,
                      "median_m": 11.0 * UM, "p95_m": 22.0 * UM, "p99_m": 22.0 * UM,
                      "max_m": 22.0 * UM,
                      "area_share_over": {1e-6: 1.0, 2e-6: 1.0, 5e-6: 1.0, 1e-5: 0.8, 5e-5: 0.0},
                      "per_axis": {"x": _axis(11.0, 22.0, 0.5), "y": _axis(11.0, 22.0, 0.3),
                                   "z": _axis(11.0, 22.0, 0.2)},
                      "why": ""}
#: THE TAIL THE MEAN AND THE p99 BOTH MISS. 1.9% of the area sits 50 um off the CAD, which moves
#: the area-weighted mean by under a micron and leaves the p99 below where the tail starts.
#: `per_axis` IS SET BY THESE TESTS to a mean well inside a quarter of the plate's finest cell
#: (1.9348 um), so the per-axis arm cannot be what fails this fixture and the tail arm is.
TAIL_POSITION = {"faces": 10_000, "area_weighted_mean_m": 0.95 * UM,
                 "median_m": 0.1 * UM, "p95_m": 0.3 * UM, "p99_m": 0.9 * UM,
                 "max_m": 50.0 * UM,
                 "area_share_over": {1e-6: 0.019, 2e-6: 0.019, 5e-6: 0.019, 1e-5: 0.019,
                                     5e-5: 0.0},
                 "per_axis": {"x": _axis(0.95, 50.0, 0.5), "y": _axis(0.95, 50.0, 0.3),
                              "z": _axis(0.95, 50.0, 0.2)},
                 "why": ""}

#: THE FOUR WINDOWS OF `docs/semiconductor/COMMENSURABILITY.md:13-34`, which are this route's own
#: runs and the only per-axis wall readings in the tree. Each row of that table is a single run of
#: the same recipe at a different window length, and the finding it records is that each axis's
#: wall is spoiled by that axis's own cell error and nothing else.
#:
#: The y cell is not recorded per window, so these carry the delivered plate's measured 107.1357 um
#: and the z cell each window measured. Each axis's MAXIMUM is the run's recorded whole-wall
#: maximum, because the table records one maximum and not three; the arm reports the maximum and
#: never gates it, so no verdict here turns on that. The area shares are SET BY THESE TESTS: they
#: enter only the coverage line the verdict prints, never a bar.
#:
#: k=4, commensurate on both axes to -0.0002%: x 0.7497 um on a 7.740750 um cell is 0.0969 of it,
#: z 0.6299 um on 100.629750 um is 0.0063. Mesh OK in all three regions, both interfaces
#: conformal, 0.000% of the area beyond 5 um.
K4_CELL = (7.740750 * UM, 107.1357 * UM, 100.629750 * UM)
K4_POSITION = {"faces": 211_328, "area_weighted_mean_m": 0.7184 * UM,
               "median_m": 0.0, "p95_m": 0.7184 * UM, "p99_m": 2.7436 * UM,
               "max_m": 2.7436 * UM,
               "area_share_over": {1e-6: 0.0, 2e-6: 0.0, 5e-6: 0.0, 1e-5: 0.0, 5e-5: 0.0},
               "per_axis": {"x": _axis(0.7497, 2.7436, 0.90), "y": _axis(0.0001, 2.7436, 0.03),
                            "z": _axis(0.6299, 2.7436, 0.07)},
               "why": ""}
#: k=5, whose x cell is +1.5622% out while its z cell is exact: x 2.0237 um on a 7.861699 um cell
#: is 0.2574 of it, over the 0.25 a uniformly phased lattice reads, and z is 0.0063. Its area
#: beyond 5 um is 0.000%, so the x arm is the only thing that can refuse it.
K5_CELL = (7.861699 * UM, 107.1357 * UM, 100.629750 * UM)
K5_POSITION = {"faces": 325_120, "area_weighted_mean_m": 1.9164 * UM,
               "median_m": 0.0, "p95_m": 1.9164 * UM, "p99_m": 3.8395 * UM,
               "max_m": 3.8395 * UM,
               "area_share_over": {1e-6: 0.0, 2e-6: 0.0, 5e-6: 0.0, 1e-5: 0.0, 5e-5: 0.0},
               "per_axis": {"x": _axis(2.0237, 3.8395, 0.90), "y": _axis(0.0001, 3.8395, 0.03),
                            "z": _axis(0.6299, 3.8395, 0.07)},
               "why": ""}
#: k=4.923, whose z cell is +0.9862% out while its x cell is exact: z 13.4530 um on a 101.622403 um
#: cell is 0.1324 of it, which CLEARS a quarter-cell bar, and 2.370% of its area sits beyond 5 um.
#: This is the fixture that shows what a fraction of the cell cannot see. 2.370% is the recorded
#: number and the 5 um entry is the only one `gate_position` reads.
K4923_CELL = (7.740769 * UM, 107.1357 * UM, 101.622403 * UM)
K4923_POSITION = {"faces": 316_992, "area_weighted_mean_m": 1.3331 * UM,
                  "median_m": 0.0, "p95_m": 13.4530 * UM, "p99_m": 16.3589 * UM,
                  "max_m": 16.3589 * UM,
                  "area_share_over": {1e-6: 0.0237, 2e-6: 0.0237, 5e-6: 0.0237, 1e-5: 0.0237,
                                      5e-5: 0.0},
                  "per_axis": {"x": _axis(1.0614, 16.3589, 0.90),
                               "y": _axis(0.0001, 16.3589, 0.03),
                               "z": _axis(13.4530, 16.3589, 0.07)},
                  "why": ""}
#: k=8, which `COMMENSURABILITY.md:122-129` records as "this route, commensurate, at scale" and as
#: this route's TARGET: area-weighted 1.80 um, max 3.87 um = half a fine cell, 13.0000 cells
#: across, Mesh OK, both interfaces conformal, 0.000% beyond 5 um. A COMPOSITE fixture: the
#: whole-wall numbers are k=8's own and the per-axis block is k=4's, which is the same cell and the
#: same recipe commensurate on both axes, because the k=8 row records per-axis walls as "-". Its
#: purpose is one assertion: a 1.8017 um area-weighted mean must not be refused by an absolute bar.
K8_POSITION = {"faces": 845_312, "area_weighted_mean_m": 1.8017 * UM,
               "median_m": 0.0, "p95_m": 1.8017 * UM, "p99_m": 3.8701 * UM,
               "max_m": 3.8701 * UM,
               "area_share_over": {1e-6: 0.0, 2e-6: 0.0, 5e-6: 0.0, 1e-5: 0.0, 5e-5: 0.0},
               "per_axis": K4_POSITION["per_axis"],
               "why": ""}

#: THE DELIVERED PLATE, measured: area-weighted 2.6813 um, worst face 49.698342 um, x carrying
#: 0.896718 of the area at 1.9141 um. Its cause is measured and it is not resolution: the mesh's z
#: pitch is 100.603622 um over 497 divisions where the CAD's z-normal coolant walls are an exact
#: 100.000 um grid, so the lattice walks half a cell in 8.33 mm of z and the predicted worst face
#: of 49.6992 um lands 0.9 nanometres from the measured one.
#:
#: Its x maximum is SET BY THESE TESTS to half the x cell, which is the measured wall maximum of
#: every slipping run on this cell (3.84 to 3.87 um, `COMMENSURABILITY.md:60-61`); the plate's own
#: x maximum is not separately recorded. Its area beyond 5 um is SET BY THESE TESTS to 0.000%, so
#: the tail arm cannot be what decides and the per-axis arm is what is being read.
PLATE_POSITION = {"faces": 4_434_103, "area_weighted_mean_m": 2.6813 * UM,
                  "median_m": 1.8120 * UM, "p95_m": 24.5460 * UM, "p99_m": 25.7560 * UM,
                  "max_m": 49.698342 * UM,
                  "area_share_over": {1e-6: 0.0, 2e-6: 0.0, 5e-6: 0.0, 1e-5: 0.0, 5e-5: 0.0},
                  "per_axis": {"x": _axis(1.9141, 3.8695, 0.896718),
                               "y": _axis(0.0001, 3.8695, 0.033952),
                               "z": _axis(13.9174, 49.698342, 0.069330)},
                  "why": ""}

#: THE DELIVERED cfMESH PLATE, the cut-cell staircase this engine exists to beat, measured with the
#: same instrument in the same window: 0.323 um area-weighted on a 25.1578 um cell, which is 0.0128
#: of it. Its lattice is commensurate - 100.63 / 25.1578 = 4.0000 exactly - so its walls sit ON the
#: CAD planes and it PASSES the position gate. What refuses it is the width gate: three
#: populations. Its per-axis block and its tail are SET BY THESE TESTS from that one recorded mean.
CFMESH_CELL = (25.1578 * UM, 25.1578 * UM, 25.1578 * UM)
CFMESH_POSITION = {"faces": 21_708_529, "area_weighted_mean_m": 0.323 * UM,
                   "median_m": 0.323 * UM, "p95_m": 0.323 * UM, "p99_m": 0.323 * UM,
                   "max_m": 0.323 * UM,
                   "area_share_over": {1e-6: 0.0, 2e-6: 0.0, 5e-6: 0.0, 1e-5: 0.0, 5e-5: 0.0},
                   "per_axis": {"x": _axis(0.323, 0.323, 0.5), "y": _axis(0.323, 0.323, 0.2),
                                "z": _axis(0.323, 0.323, 0.3)},
                   "why": ""}

#: The real snapped widths: 7 walls, median 100.6401 um, CV 0.5739%, one population.
SNAPPED_ACROSS = {"walls": 7, "median_m": 100.6401 * UM, "cv": 0.005739,
                  "modes": [(100.6401 * UM, 1.0)], "why": ""}
#: A trimodal distribution one cell apart, as the 22.0035 um mesh measured: 88.014 (36.1%),
#: 110.017 (52.7%), 132.021 (6.4%). NOT the delivered mesh, which was built at 25.1578 um and
#: measures 92.57% at 100.6 um with 5.17% at 125.8 and 2.26% at 75.4.
QUANTISED_ACROSS = {"walls": 3000, "median_m": 110.017 * UM, "cv": 0.175,
                    "modes": [(88.014 * UM, 0.361), (110.017 * UM, 0.527),
                              (132.021 * UM, 0.064)], "why": ""}
#: The DELIVERED distribution, by its own measurement over 619 gaps in the fin field.
DELIVERED_ACROSS = {"walls": 620, "median_m": 100.6 * UM, "cv": 0.0673,
                    "modes": [(100.6 * UM, 0.9257), (125.8 * UM, 0.0517),
                              (75.4 * UM, 0.0226)], "why": ""}
ACROSS_CELL = 7.7408 * UM

#: The real split, measured: 784 faces each side, areas equal to 1.203e-15, and the worst face
#: centre 9.813e-18 m from its neighbour against a 1.722e-15 m tolerance - one or two ulps.
CONFORMAL = {"faces": (784, 784), "count_match": True, "area_m2": (1.0, 1.0),
             "area_rel_diff": 1.203e-15, "diag_m": 1.722e-3, "tol_m": 1.722e-15,
             "worst_centre_distance_m": 9.813e-18, "position_match": True, "conformal": True}
#: The failure equal counts cannot see: same number of faces on each side, different geometry. A
#: micron of drift is four orders past anything floating point explains.
MATCHED_NOT_SHARED = {"faces": (784, 784), "count_match": True, "area_m2": (1.0, 1.0),
                      "area_rel_diff": 1e-12, "diag_m": 1.722e-3, "tol_m": 1.722e-15,
                      "worst_centre_distance_m": 1e-6, "position_match": False,
                      "conformal": False}
#: THE CASE THE HASH GOT WRONG. A mesh splitMeshRegions cut from one block, so conformal by
#: construction, whose centre distance is 8.5e-18 m - and whose rounded-triple sets differed in 32
#: of 1,928 entries because a value sat on a rounding boundary. The hash FAILED this mesh.
ULP_NOISE = {"faces": (1928, 1928), "count_match": True, "area_m2": (1.0, 1.0),
             "area_rel_diff": 3.228e-16, "diag_m": 1.827e-3, "tol_m": 1.827e-15,
             "worst_centre_distance_m": 8.498e-18, "position_match": True, "conformal": True}


def test_the_snapped_wall_passes_on_position():
    v = G.gate_position(SNAPPED_POSITION, SNAPPED_CELL)
    assert v.passed is True
    assert "area-weighted 0.0004 um" in v.why
    assert "reported and not gated" in v.why, (
        "the raw max must be reported alongside, because gating on it fails a mesh over slivers")


def test_a_tail_the_mean_and_the_p99_both_clear_still_fails():
    """1.9% of the wall area 50 um off the CAD passed both the area-weighted mean and the p99, and
    real 46 um faces hid inside a mesh the roster called clean."""
    v = G.gate_position(TAIL_POSITION, PLATE_CELL)
    for ax, rec in TAIL_POSITION["per_axis"].items():
        bar = G.POSITION_MEAN_CELL_FRAC * PLATE_CELL["xyz".index(ax)]
        assert rec["mean_m"] < bar, (
            "the fixture must clear the per-axis arm on every axis, or this test is not testing "
            "what it says")
    assert v.passed is False
    assert "beyond 5.0 um" in v.why


def test_a_report_with_no_tail_measurement_cannot_clear_the_tail():
    """A gate that silently switches an arm off on a report missing a key is the same defect as a
    gate that passes on NaN."""
    no_tail = {k: v for k, v in SNAPPED_POSITION.items() if k != "area_share_over"}
    v = G.gate_position(no_tail, SNAPPED_CELL)
    assert v.passed is False
    assert "tail is unmeasured" in v.why


def test_a_non_finite_measurement_is_refused_by_every_gate_that_reads_one():
    """Every bar here is `>` or `<`, and both are False for NaN, so one non-finite value used to
    clear every bar it was tested against - a mesh failing by 16.8 um read as a PASS."""
    nan = float("nan")
    bad_pos = {**SNAPPED_POSITION, "area_weighted_mean_m": nan}
    assert G.gate_position(bad_pos, SNAPPED_CELL).passed is False
    assert "not a finite measurement" in G.gate_position(bad_pos, SNAPPED_CELL).why
    assert G.gate_across({**SNAPPED_ACROSS, "cv": nan}, ACROSS_CELL).passed is False
    assert G.gate_across(SNAPPED_ACROSS, nan).passed is False
    assert G.gate_angle(nan, 12.5).passed is False
    assert G.gate_conformal({**CONFORMAL, "area_rel_diff": nan}).passed is False


def test_the_quantised_wall_fails_on_position():
    v = G.gate_position(QUANTISED_POSITION, PLATE_CELL)
    assert v.passed is False
    assert "11.0000 um" in v.why


def test_a_patch_with_no_faces_is_not_judged():
    v = G.gate_position({"faces": 0, "why": "no faces in the band"}, PLATE_CELL)
    assert v.passed is None and "no faces" in v.why


def test_the_commensurate_window_passes_per_axis_on_its_own_cells():
    """k=4, both axes commensurate to -0.0002%: x 0.7497 um on a 7.740750 um cell and z 0.6299 um
    on a 100.629750 um cell, which are 0.0969 and 0.0063 of their own cells. A lattice that landed
    on the part reads a twentieth to a hundred and sixtieth of its cell, not a quarter of it."""
    v = G.gate_position(K4_POSITION, K4_CELL)
    assert v.passed is True, v.why
    assert "x 0.7497 um = 0.0969 of its 7.7408 um cell" in v.why, v.why
    assert "z 0.6299 um = 0.0063 of its 100.6298 um cell" in v.why, v.why


def test_the_axis_whose_cell_missed_the_lattice_is_the_axis_the_verdict_names():
    """k=5 is the single-variable experiment: its z cell is exact and its x cell is +1.5622% out,
    and `COMMENSURABILITY.md:45-53` records that each axis's wall is spoiled by that axis's own
    error and nothing else. So the verdict has to name x and clear z, which one absolute number
    cannot do: both axes are inside the same 1.9164 um area-weighted mean."""
    v = G.gate_position(K5_POSITION, K5_CELL)
    assert v.passed is False, v.why
    assert "x sits 2.0237 um off the CAD, which is 0.2574 of its own 7.8617 um cell" in v.why, \
        v.why
    assert "z sits" not in v.why, "z is exact in this run and the verdict must not accuse it"
    assert K5_POSITION["area_share_over"][5e-6] <= G.POSITION_TAIL_SHARE, (
        "k=5 has 0.000% of its area beyond 5 um, so the tail arm cannot be what fails it and the "
        "per-axis arm is what is being tested")


def test_a_coarse_axis_inside_a_quarter_cell_clears_the_fraction_and_the_tail_refuses_it():
    """WHAT A FRACTION OF THE CELL CANNOT SEE, stated as a test so nobody overclaims the per-axis
    arm. k=4.923's z cell is 0.9862% out and its z wall sits 13.4530 um off the CAD, which is a
    real defect - and 13.4530 of a 101.622403 um cell is 0.1324, well inside a quarter. The error
    of a lattice that missed a plane the part has is bounded by half that axis's cell exactly like
    the error of a lattice at uniform phase, so the ABSOLUTE tail arm is what refuses it: 2.370%
    of the area beyond 5 um against a 0.100% allowance."""
    v = G.gate_position(K4923_POSITION, K4923_CELL)
    assert v.passed is False, v.why
    assert "z 13.4530 um = 0.1324 of its 101.6224 um cell" in v.why, v.why
    assert "z sits" not in v.why, (
        "the per-axis arm must NOT be what fails this, or the test is not recording what the "
        "fraction cannot see")
    assert "2.370% of the wall area sits beyond 5.0 um" in v.why, v.why


def test_this_routes_own_recorded_target_is_not_refused_by_an_absolute():
    """THE MEASUREMENT THAT RETIRED `POSITION_BAR_M = 1.0e-6`. k=8 is what
    `COMMENSURABILITY.md:122-129` records as "this route, commensurate, at scale" and as the bar
    that matters: 1.80 um area-weighted, 3.87 um max = half a fine cell, 13.0000 cells across,
    Mesh OK in all three regions, both interfaces conformal. A 1.0 um absolute refuses it, so the
    gate refused the mesh the route exists to produce."""
    v = G.gate_position(K8_POSITION, K4_CELL)
    assert v.passed is True, v.why
    assert K8_POSITION["area_weighted_mean_m"] > 1.0 * UM, (
        "the fixture must be over the absolute bar that used to be here, or this test is not "
        "testing what it says")


def test_the_plate_clears_the_per_axis_fraction_which_is_the_fractions_own_limit():
    """THE DELIVERED PLATE, and this test says out loud that the per-axis arm does NOT refuse it.
    Measured: x 1.9141 um on a 7.7390 um cell is 0.2473 and z 13.9174 um on a 100.6036 um cell is
    0.1383, so both clear a quarter. x cannot do better - the best possible uniform 7.7390 um
    lattice over this CAD leaves 1.8530 um, which is 0.2394 - and z's beat against the CAD's exact
    100.000 um grid is a SIZING defect in the division count, 497 where it wants 500.

    With the tail set to 0.000% by this fixture, nothing in this gate refuses the plate. What does
    refuse the real run is the tail arm, because the z-normal population's distances are 1.2080,
    1.8100, 1.8120, 24.5460, 24.5480, 25.7530, 25.7560 and 49.6980 um and five of those eight are
    beyond 5 um; that share is not recorded, so it is not asserted here.
    """
    v = G.gate_position(PLATE_POSITION, PLATE_CELL)
    assert v.passed is True, v.why
    assert "x 1.9141 um = 0.2473 of its 7.7390 um cell" in v.why, v.why
    assert "z 13.9174 um = 0.1383 of its 100.6036 um cell" in v.why, v.why
    assert "worst face 49.6983 um = 0.494 of it" in v.why, (
        "the worst face is reported against half the cell of the axis that carries it, which is "
        "where 49.698342 um on a 100.6036 um lattice comes from")


def test_a_report_with_no_per_axis_cell_cannot_clear_the_per_axis_arm():
    """The same decision as the tail arm: an arm with no bar is unjudged, and unjudged is not
    cleared. `POSITION_MEAN_CELL_FRAC` is a fraction, so without the cell there is no bar."""
    v = G.gate_position(SNAPPED_POSITION)
    assert v.passed is False
    assert "no per-axis cell reached this gate" in v.why
    # WHAT TO HAND IT IS NOW THE RESOLVER AND NOT THE LATTICE RULER. `cell_from_patch_areas` alone
    # returns None on every wall this route snaps onto the CAD - measured, shares 0.6888 / 0.6949 /
    # 0.7669 on C4h against a 0.95 floor - so naming it here told the reader to pass a field that
    # cannot exist on a body-fitted mesh. `measure.delivered_cell` reads the cell off the octree
    # area ladder when the lattice ruler refuses, and this arm is unjudged only when BOTH refuse.
    assert "delivered_cell" in v.why, "the verdict must name what to hand it"
    assert "Both of its rulers have to refuse" in v.why, (
        "an absent cell_m now means two refusals and the verdict has to say so, or a reader "
        "takes it for the one the lattice ruler gives on every snapped wall")


def test_a_report_with_no_per_axis_block_cannot_clear_the_per_axis_arm():
    """`measure.wall_position_error` always returns `per_axis` on a patch with faces, so a report
    without it is a hand-built or a stale one, and the arm that reads it must not switch off - that
    is defect 4 in this module's own list, in the across gate, reproduced on this one."""
    no_axes = {k: v for k, v in SNAPPED_POSITION.items() if k != "per_axis"}
    v = G.gate_position(no_axes, SNAPPED_CELL)
    assert v.passed is False
    assert "no per-axis wall error" in v.why


def test_a_per_axis_cell_that_is_not_a_length_is_refused():
    for cell in ((7.7390 * UM, 0.0, 100.6036 * UM), (7.7390 * UM, float("nan"), 100.6036 * UM),
                 (7.7390 * UM, 100.6036 * UM), 7.7390 * UM):
        v = G.gate_position(SNAPPED_POSITION, cell)
        assert v.passed is False, cell
        assert "per-axis cell" in v.why, (cell, v.why)


def test_the_cut_cell_staircase_passes_position_and_is_the_width_gate_that_refuses_it():
    """WHICH GATE DOES THE SEPARATING, measured, so the position gate is not credited with it. The
    delivered cfMesh plate's lattice is commensurate - 100.63 / 25.1578 = 4.0000 exactly - so its
    walls sit on the CAD planes and its wall position is 0.323 um, which is 0.0128 of its own cell
    and passes. It is refused by the WIDTH gate, on three populations and on 3.9988 cells across
    against the customer's 12."""
    pos = G.gate_position(CFMESH_POSITION, CFMESH_CELL)
    assert pos.passed is True, pos.why
    across = G.gate_across(DELIVERED_ACROSS, CFMESH_CELL[0])
    assert across.passed is False
    assert "3 width populations" in across.why, across.why
    assert "outside 12 to 15" in across.why, across.why
    ok, lines = G.judge(pos, across)
    assert ok is False, "the staircase must not reach a roster PASS on a clean position gate alone"
    assert sum(line.startswith("FAIL") for line in lines) == 1
    # AND THE BODY-FITTED MESH IS THE OTHER WAY ROUND on the same two gates: k=8 is commensurate,
    # 13.0000 across, and its 1.8017 um wall is 2.3x the staircase's. Resolution is what this
    # route buys and wall position is what it gives up, which is COMMENSURABILITY.md:131-135.
    assert G.gate_position(K8_POSITION, K4_CELL).passed is True
    assert G.gate_across(SNAPPED_ACROSS, ACROSS_CELL).passed is True


def test_the_delivered_distribution_reads_as_whole_cells_of_its_own_cell():
    """The populations the across gate used to print as literals, now printed against a cell. On
    the cfMesh plate's own 25.1578 um cell they are 3.9988, 5.0004 and 2.9971 cells - 4, 5 and 3,
    which is what "one cell either side" means and what a grid can build. The same three widths
    against this route's 7.7408 um cell are 12.9961, 16.2516 and 9.7406, which is no whole number
    of cells at all: the sentence was arithmetically impossible on the mesh it was printed on."""
    own = G.gate_across(DELIVERED_ACROSS, CFMESH_CELL[0])
    assert "92.57% at 100.6000 um (3.9988 cells)" in own.why, own.why
    assert "5.17% at 125.8000 um (5.0004 cells)" in own.why, own.why
    assert "2.26% at 75.4000 um (2.9971 cells)" in own.why, own.why
    foreign = G.gate_across(DELIVERED_ACROSS, ACROSS_CELL)
    assert "92.57% at 100.6000 um (12.9961 cells)" in foreign.why, foreign.why
    assert "5.17% at 125.8000 um (16.2516 cells)" in foreign.why, foreign.why


def test_a_width_population_that_is_not_a_pair_cannot_clear_the_quantisation_arm():
    """`measure.cells_across` returns (width, share) pairs. Anything else is a report this gate
    cannot read, and every bar here is a comparison that an unreadable value clears silently."""
    for modes in ([(100.6401 * UM,)], [100.6401 * UM], [(100.6401 * UM, float("nan"))],
                  [(float("inf"), 1.0)]):
        v = G.gate_across({**SNAPPED_ACROSS, "modes": modes}, ACROSS_CELL)
        assert v.passed is False, modes
        assert "width population 0" in v.why, (modes, v.why)


def test_the_snapped_widths_pass_across():
    v = G.gate_across(SNAPPED_ACROSS, ACROSS_CELL)
    assert v.passed is True
    assert "13.0" in v.why, v.why


def test_the_trimodal_widths_fail_across_on_their_populations_not_their_median():
    """110.017 / 7.7408 is 14.21 cells across, which is INSIDE 12 to 15. A mesh can hit the count
    and still be quantised, so the populations and the CV are part of the gate."""
    n = QUANTISED_ACROSS["median_m"] / ACROSS_CELL
    assert G.ACROSS_FLOOR <= n <= G.ACROSS_CEILING, (
        "the fixture must pass the COUNT, or this test is not testing what it says")
    v = G.gate_across(QUANTISED_ACROSS, ACROSS_CELL)
    assert v.passed is False
    assert "width populations" in v.why
    # THIS ASSERTION REPLACES ONE THAT PINNED ANOTHER MESH'S NUMBERS. It used to require the
    # message to quote "92.57% at 100.6 um", which is the delivered cfMESH plate's distribution:
    # the gate interpolated only the population count and emitted those percentages as literals on
    # whatever mesh it was gating, and they were read up the chain as that mesh's measurement. The
    # message must now quote the populations the report in front of it carries.
    assert "52.70% at 110.0170 um (14.2126 cells)" in v.why, v.why
    assert "36.10% at 88.0140 um (11.3701 cells)" in v.why, v.why
    assert "6.40% at 132.0210 um (17.0552 cells)" in v.why, v.why
    assert "92.57%" not in v.why and "25.16 um cell either side" not in v.why, (
        "the verdict must carry no number belonging to another mesh")
    # AND IN CELLS THE CLAIM IS SELF-CHECKING. These three sit 2.8425 cells apart on a 7.7408 um
    # lattice, because this mesh was built at 22.0035 um and the gate is dividing by the cell of
    # the mesh it is gating. A grid cannot put two populations a fractional cell apart, which is
    # the giveaway that this report and this cell belong to different meshes.


def test_a_count_outside_the_range_fails_across():
    four = dict(SNAPPED_ACROSS, median_m=4.0 * ACROSS_CELL)
    v = G.gate_across(four, ACROSS_CELL)
    assert v.passed is False and "outside 12 to 15" in v.why


def test_an_unmeasured_passage_is_not_judged():
    v = G.gate_across({"median_m": None, "why": "nothing to span"}, ACROSS_CELL)
    assert v.passed is None and "nothing to span" in v.why


def test_the_angle_gate_declines_a_window_with_no_angled_wall():
    """The reference window: the CAD there is 0.0000% off-axis, so the gate cannot judge."""
    v = G.gate_angle(mesh_offaxis_pct=0.0, cad_offaxis_pct=0.0)
    assert v.passed is None
    assert "cannot judge" in v.why


def test_the_angle_gate_passes_a_snap_that_followed_the_angled_wall():
    """The real angled window, RE-MEASURED with one instrument inside one box - bf/ang_aniso,
    patch `coolant`, 1,542 mesh faces against 34 CAD triangles: mesh 84.15% off-axis, CAD 76.47%,
    so the snap kept 110.0% of the angled wall."""
    v = G.gate_angle(mesh_offaxis_pct=84.1516, cad_offaxis_pct=76.4683)
    assert v.passed is True
    assert "kept 110.0%" in v.why and "staircase keeps 0%" in v.why
    assert "10 degrees off axis" in v.why, "the tolerance both sides were measured at is recorded"


def test_the_angle_gate_fails_a_staircase():
    v = G.gate_angle(mesh_offaxis_pct=0.0, cad_offaxis_pct=76.4683)
    assert v.passed is False


def test_the_angle_gate_fails_a_mesh_with_far_more_angled_wall_than_the_cad():
    """The published pair put a WINDOW measurement (mesh 97.71%) next to a BAND measurement (CAD
    12.51%) and the gate passed the ratio as keeping 781% of the angled wall. Five times the
    angled area the CAD has is a mismatched window or a rotated wall, not a better snap."""
    v = G.gate_angle(mesh_offaxis_pct=97.7051, cad_offaxis_pct=12.5060)
    assert v.passed is False
    assert "more angled wall than the CAD has" in v.why


def test_the_inverted_metric_is_not_what_the_angle_gate_measures():
    """The refuted gate would have passed the delivered cut-cell mesh, which reads 100.0000% within
    half a degree of an axis against the CAD's 90.17%. Referenced to the CAD, the same mesh has
    0.0000% off-axis against the CAD's 9.83% and fails."""
    v = G.gate_angle(mesh_offaxis_pct=0.0, cad_offaxis_pct=9.83)
    assert v.passed is False, (
        "the cut-cell mesh must FAIL the angle gate; under the axis-referenced metric it scored "
        "100% and would have passed")


def test_conformality_passes_a_real_split():
    v = G.gate_conformal(CONFORMAL)
    assert v.passed is True
    assert "worst face-centre distance" in v.why


def test_conformality_fails_faces_that_are_matched_rather_than_shared():
    """The failure equal counts cannot see. Matching two separately built meshes was measured at
    +34% / -40% local flux error over 21,708,529 faces."""
    v = G.gate_conformal(MATCHED_NOT_SHARED)
    assert v.passed is False
    assert "matched" in v.why and "equal counts do not prove otherwise" in v.why


def test_conformality_passes_a_split_whose_centroids_differ_by_a_couple_of_ulps():
    """THE CORRECTION. The first version hashed rounded coordinates and FAILED this mesh, which
    splitMeshRegions cut from one block and which is therefore conformal by construction.

    The two sides' centroids come from the same vertices in opposite WINDING, so their
    floating-point means differ in the last bit, and 32 of 1,928 rounded triples landed on the
    wrong side of a rounding boundary. Coarsening the grid made it worse, not better: the
    symmetric difference went 32 at 1e-11, 4 at 1e-10 and 288 at 1e-9. Every fixed grid has
    boundaries for some value to sit on, so the test has to be a distance.
    """
    v = G.gate_conformal(ULP_NOISE)
    assert v.passed is True, (
        "a mesh cut from one block must read conformal; 8.5e-18 m on coordinates of order 0.02 m "
        "is one or two ulps, not drift")


def test_the_tolerance_leaves_orders_of_head_room_both_ways():
    """It has to be loose enough for ulps and tight enough to catch real drift. The measured
    distance is 8.5e-18 against a 1.8e-15 tolerance, and a micron of drift is 9 orders over."""
    assert ULP_NOISE["worst_centre_distance_m"] * 100 < ULP_NOISE["tol_m"], (
        "two orders of head-room over floating-point noise")
    assert MATCHED_NOT_SHARED["worst_centre_distance_m"] > MATCHED_NOT_SHARED["tol_m"] * 1e6, (
        "and real drift is orders over the bar")


def test_the_roster_reports_an_na_as_an_na_and_does_not_count_it_as_a_pass():
    ok, lines = G.judge(
        G.gate_position(SNAPPED_POSITION, SNAPPED_CELL),
        G.gate_across(SNAPPED_ACROSS, ACROSS_CELL),
        G.gate_angle(0.0, 0.0),
        G.gate_conformal(CONFORMAL),
    )
    assert ok is True, "an N/A beside a real PASS must not fail the roster"
    assert any(line.startswith("N/A") for line in lines), (
        "and it must be visible as an N/A, so a run cannot read as having cleared a gate it never "
        "reached")


def test_a_roster_of_nothing_but_na_is_not_a_pass():
    """This returned True, and the CLI printed ROSTER PASS and exited 0. A mesh so wrong that
    every gate declined to judge it scored exactly what a good mesh scores."""
    ok, lines = G.judge(
        G.gate_position({"faces": 0, "why": "no faces in the band"}, PLATE_CELL),
        G.gate_across({"median_m": None, "why": "nothing to span"}, ACROSS_CELL),
        G.gate_angle(0.0, 0.0),
    )
    assert ok is False
    assert any("all 3 gate(s) answered N/A" in line for line in lines)


def test_an_empty_roster_is_not_a_pass():
    ok, lines = G.judge()
    assert ok is False
    assert "no gate was run at all" in lines[0]


def test_a_report_with_no_width_populations_cannot_clear_the_quantisation_arm():
    """`len(across.get("modes") or [])` is 0, which is never over the ceiling, so the arm switched
    itself off on any report that did not carry the key."""
    no_modes = {k: v for k, v in SNAPPED_ACROSS.items() if k != "modes"}
    v = G.gate_across(no_modes, ACROSS_CELL)
    assert v.passed is False
    assert "no width populations" in v.why


def test_a_mesh_whose_every_gap_is_wrong_fails_rather_than_declining_to_be_judged():
    """`measure.cells_across` filters gaps to +-30% of the declared passage BEFORE it reports, so
    a mesh that fused most of its channels into metal had nothing left in the window and came back
    median_m None - which read as "nothing here to judge" and scored like a good mesh."""
    v = G.gate_across({"walls": 9, "median_m": None, "cv": None, "modes": None,
                       "all_gaps_off": True,
                       "why": "no gap within 30% of the declared 100.63 um, out of 8 measured"},
                      ACROSS_CELL)
    assert v.passed is False
    assert "none is the passage" in v.why


def test_an_interface_with_no_faces_is_a_failed_split_and_not_an_unmeasurable_one():
    """`measure.conformality` raised an unhandled ValueError on a zero-face patch, so this gate was
    never reached at all on exactly the split that had gone wrong."""
    v = G.gate_conformal({"faces": (0, 0), "count_match": True, "area_m2": (0.0, 0.0),
                          "area_rel_diff": float("nan"), "diag_m": float("nan"),
                          "tol_m": float("nan"),
                          "worst_centre_distance_m": float("nan"), "position_match": False,
                          "conformal": False,
                          "why": "the interface has 0 faces on the fluid side"})
    assert v.passed is False


def test_one_failure_fails_the_roster():
    ok, lines = G.judge(
        G.gate_position(QUANTISED_POSITION, PLATE_CELL),
        G.gate_across(SNAPPED_ACROSS, ACROSS_CELL),
    )
    assert ok is False
    assert sum(line.startswith("FAIL") for line in lines) == 1
