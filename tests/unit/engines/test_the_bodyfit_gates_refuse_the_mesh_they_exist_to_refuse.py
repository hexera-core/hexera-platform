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
SNAPPED_POSITION = {"faces": 784, "area_weighted_mean_m": 0.000407 * UM,
                    "median_m": 0.0, "p95_m": 0.000883 * UM, "p99_m": 0.023456 * UM,
                    "max_m": 0.070517 * UM, "why": ""}
#: The delivered cut-cell wall, by its measured quantisation of 11 to 22 um.
QUANTISED_POSITION = {"faces": 16_619_777, "area_weighted_mean_m": 11.0 * UM,
                      "median_m": 11.0 * UM, "p95_m": 22.0 * UM, "p99_m": 22.0 * UM,
                      "max_m": 22.0 * UM, "why": ""}

#: The real snapped widths: 7 walls, median 100.6401 um, CV 0.5739%, one population.
SNAPPED_ACROSS = {"walls": 7, "median_m": 100.6401 * UM, "cv": 0.005739,
                  "modes": [(100.6401 * UM, 1.0)], "why": ""}
#: The delivered trimodal distribution: 88.014 (36.1%), 110.017 (52.7%), 132.021 (6.4%).
QUANTISED_ACROSS = {"walls": 3000, "median_m": 110.017 * UM, "cv": 0.175,
                    "modes": [(88.014 * UM, 0.361), (110.017 * UM, 0.527),
                              (132.021 * UM, 0.064)], "why": ""}
ACROSS_CELL = 7.7408 * UM

CONFORMAL = {"faces": (784, 784), "count_match": True, "area_m2": (1.0, 1.0),
             "area_rel_diff": 1.203e-15, "hash": ("abc", "abc"), "hash_match": True,
             "conformal": True}
#: The failure equal counts cannot see: same number of faces on each side, different geometry.
MATCHED_NOT_SHARED = {"faces": (784, 784), "count_match": True, "area_m2": (1.0, 1.0),
                      "area_rel_diff": 1e-12, "hash": ("abc", "def"), "hash_match": False,
                      "conformal": False}


def test_the_snapped_wall_passes_on_position():
    v = G.gate_position(SNAPPED_POSITION)
    assert v.passed is True
    assert "area-weighted 0.0004 um" in v.why
    assert "reported and not gated" in v.why, (
        "the raw max must be reported alongside, because gating on it fails a mesh over slivers")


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
    assert "88 / 110 / 132" in v.why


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
    """The real angled window: CAD 12.51% off-axis, mesh 97.71%."""
    v = G.gate_angle(mesh_offaxis_pct=97.7051, cad_offaxis_pct=12.5060)
    assert v.passed is True
    assert "kept" in v.why and "staircase keeps 0%" in v.why


def test_the_angle_gate_fails_a_staircase():
    v = G.gate_angle(mesh_offaxis_pct=0.0, cad_offaxis_pct=12.5060)
    assert v.passed is False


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
    assert v.passed is True and "identical" in v.why


def test_conformality_fails_faces_that_are_matched_rather_than_shared():
    """The failure equal counts cannot see. Matching two separately built meshes was measured at
    +34% / -40% local flux error over 21,708,529 faces."""
    v = G.gate_conformal(MATCHED_NOT_SHARED)
    assert v.passed is False
    assert "matched" in v.why and "equal counts do not prove otherwise" in v.why


def test_the_roster_reports_an_na_as_an_na_and_does_not_count_it_as_a_pass():
    ok, lines = G.judge(
        G.gate_position(SNAPPED_POSITION),
        G.gate_across(SNAPPED_ACROSS, ACROSS_CELL),
        G.gate_angle(0.0, 0.0),
        G.gate_conformal(CONFORMAL),
    )
    assert ok is True, "an N/A must not fail the roster"
    assert any(line.startswith("N/A") for line in lines), (
        "and it must be visible as an N/A, so a run cannot read as having cleared a gate it never "
        "reached")


def test_one_failure_fails_the_roster():
    ok, lines = G.judge(
        G.gate_position(QUANTISED_POSITION),
        G.gate_across(SNAPPED_ACROSS, ACROSS_CELL),
    )
    assert ok is False
    assert sum(line.startswith("FAIL") for line in lines) == 1
