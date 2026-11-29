# Responsibility: checkMesh's verdict is THREE outcomes, and a log that never reached one is the
# third - not a mesh that failed, and above all not a mesh that passed.
# Boundaries: `engines/cfmesh_conjugate/foam_exec.parse_check_mesh` only. No subprocess, no mesher,
# no workspace - every fixture here is checkMesh's own output handed over as a string.
# Collaborates with: nothing. The chain this protects (read_region -> RegionReport.fatal ->
# finalize's roll-up -> gates._gate_manifest_valid) is named in the docstrings and not imported,
# so a failure here is about this parser and nothing else.
"""`mesh_ok = "Mesh OK" in out` had two answers for three outcomes.

checkMesh ends with exactly one of "Mesh OK." or "Failed N mesh checks.", printed off its own
`noFailedChecks`. A log with NEITHER in it is a third thing: the measurement did not reach its
verdict. The old reading collapsed that third state into the same False as a genuine failure, and
every count at the end of the parser defaulted to 0 as though the utility had looked and found
nothing.

MEASURED, JOB b6762d5c, 2026-11-13 - the first customer plate to go through the whole product, at
326,631,400 cells. A mapped-patch lookup killed `checkMesh -region` after the summary and before
the verdict on BOTH regions. The log carried every number the parser wants and no verdict, so:

  * `fatal` came back [], and `gates._gate_manifest_valid` - the ONE place this engine gates on
    `fatal` - reads [] as "no fatal defect was named";
  * `skew_faces`, `small_determinant_cells`, `concave_cells`, `low_weight_faces`,
    `low_vol_ratio_faces` and `low_quality_tet_faces` were all written as 0, and `skew_fraction`
    as 0.0, which `render/mesh_facts` carries to the customer's panel as quality figures.

A mesh nobody measured verdicted clean. The fix is a three-state `checkmesh_verdict`, the failed
checks kept in checkMesh's own words, a finding in `fatal` when the verdict never came, and those
defaults written only when there WAS a verdict to default against.

EVERY FIXTURE IS REAL TEXT. FAILED_SOLID and FAILED_FLUID are job 22ac7054's own
checkMesh_solid.log and checkMesh_fluid.log (the 279,281,786-cell Corintis cold plate); NO_VERDICT
is job b6762d5c's checkMesh_fluid.log cut off exactly where the fatal cut it; PASSED is the
8-rank 6,100,416-cell coupon build. A regex tested against a string written to match it is tested
against nothing.
"""
from __future__ import annotations

import pytest

from meshpipeline.engines.cfmesh_conjugate.foam_exec import NO_VERDICT, parse_check_mesh

#: Verbatim from checkMesh_solid.log of job 22ac7054. FIVE `***` lines and "Failed 5 mesh checks.",
#: which is the delivery this test file exists for: the customer was shown twelve layer
#: percentages and a hexahedra bar and none of these five sentences.
FAILED_SOLID = """\
Mesh stats
    points:           198745901
    faces:            576402811
    cells:            192087711

Checking topology...
    Number of regions: 1 (OK).

Checking geometry...
    Max aspect ratio = 15.2027 OK.
    Minimum face area = 4.9535e-10. Maximum face area = 8.44205e-07.  Face area magnitudes OK.
    Min volume = 1.41038e-14. Max volume = 3.12879e-10.  Total volume = 0.000223803.  Cell volumes OK.
    Mesh non-orthogonality Max: 70.8361 average: 3.43371
    Face pyramids OK.
 ***Error in face tets: 8 faces with low quality or negative volume decomposition tets.
    Max skewness = 3.81809 OK.
    Cell determinant (wellposedness) : minimum: 0 average: 0.736294
 ***Cells with small determinant (< 0.001) found, number of cells: 16464
    Face interpolation weight : minimum: 0.0197908 average: 0.49306
 ***Faces with small interpolation weight (< 0.05) found, number of faces: 6
    Face volume ratio : minimum: 0.0018164 average: 0.972064
 ***Faces with small volume ratio (< 0.01) found, number of faces: 11
 ***Concave cells (using face planes) found, number of cells: 401
Failed 5 mesh checks.

End
"""

#: Verbatim from checkMesh_fluid.log of the same job - THREE failed checks, and the one-asterisk
#: `   *Number of regions: 6` advisory that must not be mistaken for one of them (checkMesh does
#: not increment `noFailedChecks` for it, which is why the count says 3 and not 4).
FAILED_FLUID = """\
Mesh stats
    points:           94324547
    faces:            274600172
    cells:            87194075

Checking topology...
   *Number of regions: 6
    The mesh has multiple regions which are not connected by any face.
  <<Writing region 0 with 91226027 cells to cellSet region0

Checking geometry...
    Max aspect ratio = 108.362 OK.
    Min volume = 1.62477e-15. Max volume = 2.16054e-10.  Total volume = 5.2395e-05.  Cell volumes OK.
    Mesh non-orthogonality Max: 61.0276 average: 6.37189
    Face tets OK.
    Max skewness = 3.53913 OK.
    Cell determinant (wellposedness) : minimum: 0 average: 0.382067
 ***Cells with small determinant (< 0.001) found, number of cells: 71529
    Face interpolation weight : minimum: 0.0170438 average: 0.473058
 ***Faces with small interpolation weight (< 0.05) found, number of faces: 81703
    Face volume ratio : minimum: 0.0100117 average: 0.905281
    Face volume ratio check OK.
 ***Concave cells (using face planes) found, number of cells: 1340185
Failed 3 mesh checks.

End
"""

#: A mesh that passed: the 8-rank 6,100,416-cell coupon build, where `-writeSets vtk` wrote no
#: files at all because no cell had failed a check.
PASSED = """\
Mesh stats
    points:           6350401
    faces:            18581248
    cells:            6100416

Checking topology...
    Number of regions: 1 (OK).

Checking geometry...
    Max aspect ratio = 1.20951 OK.
    Mesh non-orthogonality Max: 16.8806 average: 2.1
    Max skewness = 0.696529 OK.
Mesh OK.

End
"""

#: Job b6762d5c's checkMesh_fluid.log, cut off exactly where the mapped-patch fatal cut it off:
#: every number and no verdict. NO `***` line either - it died before the extended checks that
#: print them, which is why the five counts the old parser defaulted to 0 were counts of nothing.
NO_VERDICT_LOG = """\
Mesh stats fluid
    points:           79934302
    faces:            212890962
    cells:            66624895

Checking geometry...
    Max aspect ratio = 3.79028 OK.
    Mesh non-orthogonality Max: 48.6248 average: 6.21686
    Max skewness = 1.66014 OK.

--> FOAM FATAL ERROR: (openfoam-2412 patch=260127)

    failed lookup of solid (objectRegistry cr_ws_p7bn1361)
"""

#: THE SAME FATAL ONE CHECK LATER. FAILED_SOLID's own text, truncated at the line the b6762d5c
#: fatal lands on - which is what that run's log would have held if the mapped lookup had happened
#: after the determinant check instead of before it. It is here for one reason: to prove the guard
#: suppresses INVENTED zeroes and not numbers checkMesh actually printed.
NO_VERDICT_BUT_NAMED = FAILED_SOLID.split(" ***Faces with small interpolation weight")[0] + """
--> FOAM FATAL ERROR: (openfoam-2412 patch=260127)

    failed lookup of fluid (objectRegistry cr_ws_p7bn1361)
"""


# -- the three states ----------------------------------------------------------------------

def test_a_mesh_that_passed_says_ok():
    assert parse_check_mesh(PASSED)["checkmesh_verdict"] == "ok"


def test_a_mesh_that_failed_says_failed():
    assert parse_check_mesh(FAILED_SOLID)["checkmesh_verdict"] == "failed"
    assert parse_check_mesh(FAILED_FLUID)["checkmesh_verdict"] == "failed"


def test_a_measurement_that_never_reached_a_verdict_says_neither():
    """THE WHOLE POINT. "" is not "failed": nothing judged this mesh."""
    assert parse_check_mesh(NO_VERDICT_LOG)["checkmesh_verdict"] == ""


def test_the_three_states_are_three_different_answers():
    got = [parse_check_mesh(t)["checkmesh_verdict"]
           for t in (PASSED, FAILED_SOLID, NO_VERDICT_LOG)]
    assert got == ["ok", "failed", ""], got
    assert len(set(got)) == 3, "two of the three outcomes are still reading the same"


def test_mesh_ok_is_the_identical_bool_every_existing_reader_was_handed():
    """`conjugate.read_region` -> `RegionReport.mesh_ok` -> `finalize._quality` and
    `render/mesh_facts._FLAG_METRICS` all read this key, and NONE of them changes behaviour here.
    The new verdict sits beside it; it does not replace it."""
    assert parse_check_mesh(PASSED)["mesh_ok"] is True
    assert parse_check_mesh(FAILED_SOLID)["mesh_ok"] is False
    assert parse_check_mesh(NO_VERDICT_LOG)["mesh_ok"] is False


# -- how many, and which ones --------------------------------------------------------------

def test_the_count_is_checkmeshs_own():
    assert parse_check_mesh(FAILED_SOLID)["checkmesh_failed_count"] == 5
    assert parse_check_mesh(FAILED_FLUID)["checkmesh_failed_count"] == 3


def test_a_passed_mesh_has_no_count_to_publish():
    """There is no "Failed N" line on a mesh that passed, so there is no number - and 0 would be a
    figure nothing printed."""
    assert "checkmesh_failed_count" not in parse_check_mesh(PASSED)
    assert "checkmesh_failed_count" not in parse_check_mesh(NO_VERDICT_LOG)


def test_the_failed_checks_are_kept_in_checkmeshs_own_words():
    """The delivery could say "5 checks failed" and not WHICH five. These five sentences are the
    answer, and they were in the log on every run since the engine was written."""
    assert parse_check_mesh(FAILED_SOLID)["checkmesh_failed_checks"] == [
        "***Error in face tets: 8 faces with low quality or negative volume decomposition tets.",
        "***Cells with small determinant (< 0.001) found, number of cells: 16464",
        "***Faces with small interpolation weight (< 0.05) found, number of faces: 6",
        "***Faces with small volume ratio (< 0.01) found, number of faces: 11",
        "***Concave cells (using face planes) found, number of cells: 401",
    ]


def test_the_named_checks_agree_with_the_count_on_both_regions_of_the_delivered_plate():
    """Two independent readings of the same report: checkMesh's arithmetic and the lines it
    printed. They are not derived from each other, which is what makes the agreement worth
    anything."""
    for text in (FAILED_SOLID, FAILED_FLUID):
        q = parse_check_mesh(text)
        assert len(q["checkmesh_failed_checks"]) == q["checkmesh_failed_count"]


def test_a_one_asterisk_advisory_is_not_a_failed_check():
    """`   *Number of regions: 6` is checkMesh warning, not failing - it does not increment
    `noFailedChecks`, and the fluid region's count says 3 with four asterisked lines in the log.
    Matching one asterisk instead of three would file disconnection as a failed check on every
    conjugate mesh this engine makes."""
    named = parse_check_mesh(FAILED_FLUID)["checkmesh_failed_checks"]
    assert len(named) == 3
    assert not any("Number of regions" in ln for ln in named), named


def test_a_mesh_that_passed_names_no_failed_check_and_says_so():
    """[] IS THE READING - "checkMesh reached its verdict and marked nothing" - and it has to
    survive, because an absent key is the other answer entirely."""
    q = parse_check_mesh(PASSED)
    assert q["checkmesh_failed_checks"] == []
    assert "checkmesh_failed_checks" in q, (
        "dropping the empty list makes a clean mesh indistinguishable from an unjudged one")


def test_a_log_that_named_nothing_and_reached_no_verdict_claims_nothing():
    assert "checkmesh_failed_checks" not in parse_check_mesh(NO_VERDICT_LOG)


# -- silence reaches the gate --------------------------------------------------------------

def test_no_verdict_files_a_finding_in_the_list_the_delivery_gates_on():
    """`fatal` is the only quality reading this engine GATES on: `gates._gate_manifest_valid`
    refuses the delivery when the manifest's list is non-empty, and the list is filled from this
    one (read_region -> RegionReport.fatal -> finalize's per-region roll-up). [] here is what let
    b6762d5c through."""
    assert parse_check_mesh(NO_VERDICT_LOG)["fatal"] == [NO_VERDICT]


def test_an_unreadable_log_is_an_unmeasured_mesh_too():
    """`_read_checkmesh_output` returns "" when the log cannot be read at all. That is the same
    state: nothing judged this mesh."""
    q = parse_check_mesh("")
    assert q["checkmesh_verdict"] == ""
    assert NO_VERDICT in q["fatal"]


def test_a_judged_mesh_files_no_such_finding():
    """The guard must not refuse meshes checkMesh actually judged - including the one it failed."""
    assert parse_check_mesh(PASSED)["fatal"] == []
    assert parse_check_mesh(FAILED_SOLID)["fatal"] == []
    assert parse_check_mesh(FAILED_FLUID)["fatal"] == []


def test_the_unmeasured_flag_is_the_one_the_stall_path_already_publishes():
    """`check_mesh`'s own timeout/stall return carries `unmeasured: True`. A verdict that never
    printed is the same state arriving by a different road, so it reads the same."""
    assert parse_check_mesh(NO_VERDICT_LOG)["unmeasured"] is True
    assert "unmeasured" not in parse_check_mesh(PASSED)
    assert "unmeasured" not in parse_check_mesh(FAILED_SOLID)


# -- the invented zeroes -------------------------------------------------------------------

#: Every count whose "absent means none" convention is only true of a report that FINISHED.
_DEFAULTED = ("skew_faces", "small_determinant_cells", "concave_cells", "low_weight_faces",
              "low_vol_ratio_faces", "low_quality_tet_faces")


@pytest.mark.parametrize("key", _DEFAULTED)
def test_nothing_measured_publishes_no_count(key):
    """0 means "checkMesh looked and found none". On this log it looked at none of them: the
    extended geometry checks that print these counts are the LAST thing it runs and it died
    before them. 0 concave cells on the plate whose coolant has 1,340,185 of them."""
    assert key not in parse_check_mesh(NO_VERDICT_LOG), (
        f"{key} was published as a measurement of a mesh nothing measured")


@pytest.mark.parametrize("key", _DEFAULTED)
def test_a_judged_mesh_keeps_the_absent_means_none_convention(key):
    """The guard narrows WHEN the default applies and must not remove it. PASSED prints none of
    these counts because nothing failed, and 0 is the honest reading of that."""
    assert parse_check_mesh(PASSED)[key] == 0


def test_the_skew_fraction_goes_with_the_count_and_not_on_its_own():
    """0.0 is not "unknown" here - `render/mesh_facts` carries this to the customer's panel and
    `application/viewer_payload` into the viewer's summary, both as a quality figure."""
    assert "skew_fraction" not in parse_check_mesh(NO_VERDICT_LOG)
    assert parse_check_mesh(PASSED)["skew_fraction"] == 0.0


def test_a_count_checkmesh_printed_survives_the_guard():
    """THE GUARD SUPPRESSES INVENTED ZEROES, NOT MEASUREMENTS. This log reached the determinant
    check and reported 16,464 cells under the floor before it died, so that number is a reading
    and is kept - while the three checks it never ran stay absent."""
    q = parse_check_mesh(NO_VERDICT_BUT_NAMED)
    assert q["checkmesh_verdict"] == ""
    assert q["small_determinant_cells"] == 16464
    assert q["checkmesh_failed_checks"] == [
        "***Error in face tets: 8 faces with low quality or negative volume decomposition tets.",
        "***Cells with small determinant (< 0.001) found, number of cells: 16464",
    ]
    for key in ("concave_cells", "low_weight_faces", "low_vol_ratio_faces"):
        assert key not in q, key
    assert NO_VERDICT in q["fatal"]


# -- and everything that was already read is still read ------------------------------------

def test_the_numbers_printed_before_the_fatal_are_still_kept():
    """The reason the b6762d5c logs were worth parsing at all: the measurement had happened, only
    the verdict was missing."""
    q = parse_check_mesh(NO_VERDICT_LOG)
    assert q["cells"] == 66624895
    assert q["max_non_ortho"] == pytest.approx(48.6248)
    assert q["max_skewness"] == pytest.approx(1.66014)
    assert q["max_aspect_ratio"] == pytest.approx(3.79028)


def test_the_delivered_plates_own_figures_are_untouched():
    """A regression guard on the readings the manifest already ships."""
    solid = parse_check_mesh(FAILED_SOLID)
    assert solid["cells"] == 192087711
    assert solid["max_non_ortho"] == pytest.approx(70.8361)
    assert solid["max_skewness"] == pytest.approx(3.81809)
    assert solid["max_aspect_ratio"] == pytest.approx(15.2027)
    assert solid["small_determinant_cells"] == 16464
    assert solid["concave_cells"] == 401
    assert solid["low_quality_tet_faces"] == 8
    assert solid["low_weight_faces"] == 6
    assert solid["low_vol_ratio_faces"] == 11
    assert solid["total_volume"] == pytest.approx(0.000223803)
