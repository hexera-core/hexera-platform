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

#: The real snapped interface, from the engine's own run: 784 faces, area-weighted 0.000407 um.
#: `area_share_over` is the area share past each bar, which `gate_position` needs: the mean and
#: the p99 between them do not bound the tail, and a mesh with 1.9% of its area 50 um off the CAD
#: cleared both.
SNAPPED_POSITION = {"faces": 784, "area_weighted_mean_m": 0.000407 * UM,
                    "median_m": 0.0, "p95_m": 0.000883 * UM, "p99_m": 0.023456 * UM,
                    "max_m": 0.070517 * UM,
                    "area_share_over": {1e-6: 0.0, 2e-6: 0.0, 5e-6: 0.0, 1e-5: 0.0, 5e-5: 0.0},
                    "why": ""}
#: A SYNTHETIC failing wall at 11 to 22 um, and NOT the delivered mesh: the delivered cut-cell
#: wall measures 0.323 um area-weighted by point-to-surface distance in the same window. 11 to 22
#: um was its channel WIDTH error restated as a position error, which is a different quantity.
QUANTISED_POSITION = {"faces": 16_619_777, "area_weighted_mean_m": 11.0 * UM,
                      "median_m": 11.0 * UM, "p95_m": 22.0 * UM, "p99_m": 22.0 * UM,
                      "max_m": 22.0 * UM,
                      "area_share_over": {1e-6: 1.0, 2e-6: 1.0, 5e-6: 1.0, 1e-5: 0.8, 5e-5: 0.0},
                      "why": ""}
#: THE TAIL THE MEAN AND THE p99 BOTH MISS. 1.9% of the area sits 50 um off the CAD, which moves
#: the area-weighted mean by under a micron and leaves the p99 below where the tail starts.
TAIL_POSITION = {"faces": 10_000, "area_weighted_mean_m": 0.95 * UM,
                 "median_m": 0.1 * UM, "p95_m": 0.3 * UM, "p99_m": 0.9 * UM,
                 "max_m": 50.0 * UM,
                 "area_share_over": {1e-6: 0.019, 2e-6: 0.019, 5e-6: 0.019, 1e-5: 0.019,
                                     5e-5: 0.0},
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
    v = G.gate_position(SNAPPED_POSITION)
    assert v.passed is True
    assert "area-weighted 0.0004 um" in v.why
    assert "reported and not gated" in v.why, (
        "the raw max must be reported alongside, because gating on it fails a mesh over slivers")


def test_a_tail_the_mean_and_the_p99_both_clear_still_fails():
    """1.9% of the wall area 50 um off the CAD passed both the area-weighted mean and the p99, and
    real 46 um faces hid inside a mesh the roster called clean."""
    v = G.gate_position(TAIL_POSITION)
    assert TAIL_POSITION["area_weighted_mean_m"] < G.POSITION_BAR_M
    assert TAIL_POSITION["p99_m"] < G.POSITION_BAR_M, (
        "the fixture must clear both, or this test is not testing what it says")
    assert v.passed is False
    assert "beyond 5.0 um" in v.why


def test_a_report_with_no_tail_measurement_cannot_clear_the_tail():
    """A gate that silently switches an arm off on a report missing a key is the same defect as a
    gate that passes on NaN."""
    no_tail = {k: v for k, v in SNAPPED_POSITION.items() if k != "area_share_over"}
    v = G.gate_position(no_tail)
    assert v.passed is False
    assert "tail is unmeasured" in v.why


def test_a_non_finite_measurement_is_refused_by_every_gate_that_reads_one():
    """Every bar here is `>` or `<`, and both are False for NaN, so one non-finite value used to
    clear every bar it was tested against - a mesh failing by 16.8 um read as a PASS."""
    nan = float("nan")
    bad_pos = {**SNAPPED_POSITION, "area_weighted_mean_m": nan}
    assert G.gate_position(bad_pos).passed is False
    assert "not a finite measurement" in G.gate_position(bad_pos).why
    assert G.gate_across({**SNAPPED_ACROSS, "cv": nan}, ACROSS_CELL).passed is False
    assert G.gate_across(SNAPPED_ACROSS, nan).passed is False
    assert G.gate_angle(nan, 12.5).passed is False
    assert G.gate_conformal({**CONFORMAL, "area_rel_diff": nan}).passed is False


def test_the_quantised_wall_fails_on_position():
    v = G.gate_position(QUANTISED_POSITION)
    assert v.passed is False
    assert "11.0000 um" in v.why


def test_a_patch_with_no_faces_is_not_judged():
    v = G.gate_position({"faces": 0, "why": "no faces in the band"})
    assert v.passed is None and "no faces" in v.why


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
    assert "92.57% at 100.6 um" in v.why, (
        "the message must quote the DELIVERED distribution; 88 / 110 / 132 um is the before "
        "column of a fix this repo already recorded, on a mesh built at 22.0035 um")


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
        G.gate_position(SNAPPED_POSITION),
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
        G.gate_position({"faces": 0, "why": "no faces in the band"}),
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
        G.gate_position(QUANTISED_POSITION),
        G.gate_across(SNAPPED_ACROSS, ACROSS_CELL),
    )
    assert ok is False
    assert sum(line.startswith("FAIL") for line in lines) == 1
