# Responsibility: a checkMesh that failed, and a checkMesh that never judged, arrive home as
#                 different things - and neither arrives as a pass.
# Boundaries: foam_exec.parse_check_mesh -> conjugate.read_region -> native._as_dict. It runs no
#             subprocess and measures no mesh; every reading below is fed in as the parser's dict.
# Collaborates with: foam_exec's verdict keys, which are GREPPED here rather than assumed.
"""A set of bars can report a pass when nothing was measured.

WHAT WAS SHIPPED. The 279,286,964-cell conjugate mesh of a real customer cold plate delivered
2026-11-28 is honest about almost everything except this: `checkMesh` printed "Failed 5 mesh
checks." on BOTH of its regions, named the five on each, and nothing downstream carried either the
verdict or the names. `RegionReport` had one bit for all of it - `mesh_ok` - and that bit reads
False for three different outcomes:

    checkMesh judged the mesh and failed 5 of its checks     (the 2026-11-28 delivery)
    checkMesh died after its summary and before its verdict  (job b6762d5c, 326,631,400 cells)
    checkMesh was stopped by the stall watch or the timeout   (foam_exec.check_mesh's own except)

The last two are meshes nothing has judged, and the five extended counts are ABSENT from the
parser's dict on those paths - so `read_region`'s `or 0` published five zeros as measurements and
the panel drew them as the word "None", which a reader takes for "checkMesh looked and found
none".

THE LOG TEXT BELOW IS REAL: the five *** lines and the verdict are job f55ef23e's solid region,
the same text `test_the_conditioning_readings_reach_the_reader.py` was written against. The
no-verdict fixture is that text with its last line removed, which is exactly the shape b6762d5c's
two logs have - every number present, no verdict.
"""
from __future__ import annotations

from meshpipeline.engines.cfmesh_conjugate import conjugate as C
from meshpipeline.engines.cfmesh_conjugate import foam_exec as FE

#: Job f55ef23e, solid region, verbatim. Five checks failed and five lines naming them.
SOLID_LOG = """
    Mesh non-orthogonality Max: 70.8361 average: 3.43371
    Max skewness = 3.81809
    Max aspect ratio = 108.362
    Max cell openness = 2.37954e-16
 ***Error in face tets: 8 faces with low quality or negative volume decomposition tets.
    Cell determinant (wellposedness) : minimum: 0 average: 0.736294
 ***Cells with small determinant (< 0.001) found, number of cells: 16464
 ***Concave cells (using face planes) found, number of cells: 401
    Face interpolation weight : minimum: 0.0197908 average: 0.49306
 ***Faces with small interpolation weight (< 0.05) found, number of faces: 6
    Face volume ratio : minimum: 0.0018164 average: 0.972064
 ***Faces with small volume ratio (< 0.01) found, number of faces: 11
Failed 5 mesh checks.
"""

#: THE SAME MEASUREMENT WITH THE VERDICT LINE GONE, which is not a hypothetical: `checkMesh
#: -region fluid` asks the mapped interface for its sample mesh as its LAST act and takes a fatal
#: there, after the summary and before the verdict (foam_exec._MAPPED_ONLY_KEYS). Job b6762d5c's
#: two logs are this shape.
NO_VERDICT_LOG = SOLID_LOG.replace("Failed 5 mesh checks.\n", "")

#: And what `check_mesh` returns when the stall watch or the timeout stops it: the mesh stands,
#: nothing was measured, and NONE of the counts are in the dict.
STOPPED = {"mesh_ok": False, "checkmesh_verdict": "", "fatal": ["checkMesh did not finish"],
           "skew_faces": 0, "skew_fraction": 0.0, "unmeasured": True}

#: The names this reader looks up. Any OTHER key about the verdict coming out of the parser is a
#: spelling mismatch, which is the failure this test file exists to make loud.
CARRIED = {"checkmesh_verdict", "checkmesh_failed_count", "checkmesh_failed_checks",
           "checkmesh_errors", "unmeasured", "max_cell_openness"}


# ---------------------------------------------------------------- the verdict, three states
def test_a_failed_verdict_arrives_with_its_count_and_its_five_names():
    """THE DELIVERY'S OWN OUTCOME. Five failed checks, named, where there used to be one False
    bit - and the count is checkMesh's own arithmetic rather than len() of the lines."""
    r = C.read_region({"mesh_ok": False, "checkmesh_verdict": "failed",
                       "checkmesh_failed_count": 5,
                       "checkmesh_failed_checks": [
                           "***Error in face tets: 8 faces with low quality or negative volume"
                           " decomposition tets.",
                           "***Cells with small determinant (< 0.001) found, number of cells:"
                           " 16464",
                           "***Concave cells (using face planes) found, number of cells: 401",
                           "***Faces with small interpolation weight (< 0.05) found, number of"
                           " faces: 6",
                           "***Faces with small volume ratio (< 0.01) found, number of faces: 11",
                       ]}, "solid")
    assert r.checkmesh_verdict == C.CHECKMESH_FAILED
    assert r.checkmesh_failed_checks == 5
    assert r.checkmesh_errors is not None and len(r.checkmesh_errors) == 5
    assert "Concave cells" in r.checkmesh_errors[2]
    assert r.unmeasured is False, "this measurement finished; it failed, which is not the same"


def test_a_check_that_never_reached_a_verdict_is_not_a_failed_one():
    """THE b6762d5c OUTCOME, and the distinction the whole change is for. `mesh_ok` False with no
    verdict printed is a mesh NOTHING HAS JUDGED. Calling it failed would be as untrue as calling
    it clean, and both are claims this report is not entitled to make."""
    r = C.read_region({"mesh_ok": False}, "fluid")
    assert r.checkmesh_verdict is None
    assert r.checkmesh_verdict != C.CHECKMESH_FAILED
    assert r.checkmesh_verdict != C.CHECKMESH_OK
    assert r.checkmesh_failed_checks is None, "0 would read as 'it looked and nothing failed'"
    assert r.checkmesh_errors is None, "[] would read as 'it looked and marked nothing'"


def test_mesh_ok_is_a_printed_verdict_and_is_read_as_one():
    """The one-sided derivation. "Mesh OK" in the output IS the verdict line, so True on that bit
    is a verdict even with no `checkmesh_verdict` key beside it; False is only the absence of a
    string."""
    assert C.read_region({"mesh_ok": True, "cells": 10}, "fluid").checkmesh_verdict == C.CHECKMESH_OK
    assert C.read_region({"mesh_ok": False, "cells": 10}, "fluid").checkmesh_verdict is None


def test_a_stopped_measurement_is_marked_unmeasured_and_the_zeros_beside_it_are_not_readings():
    """THE FLAG NOTHING READ. `foam_exec.check_mesh` has set `unmeasured` on a timeout or a stall
    since the day a mesh stopped being thrown away over a measurement that did not finish, and no
    reader downstream looked at it.

    The five counts still read 0 here, and that is deliberate: checkMesh prints a count only when
    it finds some, so after a run that FINISHED the zero is honest, and three other test files
    already pin that. What makes the zero readable is this flag beside it. Published without it,
    `small_determinant_cells: 0` out of a stopped check is indistinguishable from the same 0 out
    of a clean mesh.
    """
    r = C.read_region(STOPPED, "solid")
    assert r.unmeasured is True
    assert r.checkmesh_verdict is None
    assert r.checkmesh_failed_checks is None and r.checkmesh_errors is None
    assert r.small_determinant_cells == 0 and r.concave_cells == 0
    assert (r.unmeasured, r.small_determinant_cells) == (True, 0), (
        "the pair is the reading: a 0 is only honest while the flag beside it says there was a "
        "run behind the silence")


def test_an_explicit_empty_verdict_does_not_become_a_verdict():
    """`parse_check_mesh` publishes `checkmesh_verdict: ""` on every path, including the two early
    returns, so that an absent key cannot be confused with a verdict of no verdict. "" has to come
    through as None and not as the word itself."""
    r = C.read_region({"mesh_ok": False, "checkmesh_verdict": ""}, "fluid")
    assert r.checkmesh_verdict is None


# ---------------------------------------------------------------- by type, not by name
def test_the_count_and_the_lines_are_read_by_type_and_not_by_key_name():
    """THE GREP RULE, as a test. The writer publishes the COUNT under `checkmesh_failed_count` and
    the LIST under `checkmesh_failed_checks`; the name this reader was specified with for the list
    was `checkmesh_errors`, and `checkmesh_failed_checks` was its name for the COUNT. One key,
    opposite meanings on the two sides of the call.

    This codebase has already shipped that bug once - a reader looking up "gate" against a writer
    that set "failed_gate", so the guard silently never fired. Both shapes below have to read
    identically, because an int can only be the count and a list can only be the lines.
    """
    lines = ["***Concave cells (using face planes) found, number of cells: 401"]
    writers = C.read_region({"mesh_ok": False, "checkmesh_verdict": "failed",
                             "checkmesh_failed_count": 5,
                             "checkmesh_failed_checks": lines}, "solid")
    briefs = C.read_region({"mesh_ok": False, "checkmesh_verdict": "failed",
                            "checkmesh_failed_checks": 5,
                            "checkmesh_errors": lines}, "solid")
    assert writers.checkmesh_failed_checks == briefs.checkmesh_failed_checks == 5
    assert writers.checkmesh_errors == briefs.checkmesh_errors == tuple(lines)


def test_an_empty_list_of_named_checks_is_a_reading_and_an_absent_one_is_not():
    """`()` is "checkMesh reached its verdict and marked no check failed". None is "nothing judged
    this mesh". The writer publishes both deliberately and this is the boundary they cross."""
    marked_none = C.read_region({"mesh_ok": True, "checkmesh_verdict": "ok",
                                 "checkmesh_failed_checks": []}, "fluid")
    assert marked_none.checkmesh_errors == ()
    assert C.read_region({"mesh_ok": True}, "fluid").checkmesh_errors is None


def test_a_failed_count_alone_is_enough_to_say_failed():
    """The second one-sided derivation: checkMesh prints N only on the verdict line itself, so a
    count is a verdict even when the verdict key is missing."""
    r = C.read_region({"mesh_ok": False, "checkmesh_failed_count": 5}, "solid")
    assert r.checkmesh_verdict == C.CHECKMESH_FAILED and r.checkmesh_failed_checks == 5


# ---------------------------------------------------------------- the reading nobody carried
def test_max_cell_openness_comes_off_a_log_it_was_always_in():
    """`foam_exec._CM` has parsed it since the extended readings went in and `read_region` named
    nineteen fields and not this one, so it was measured on every run and dropped one function
    later. A cell whose faces do not close is a cell no finite-volume scheme is valid over."""
    q = FE.parse_check_mesh(SOLID_LOG)
    assert q["max_cell_openness"] == 2.37954e-16, "the premise: the parser already had it"
    assert C.read_region(q, "solid").max_cell_openness == 2.37954e-16
    assert C.read_region({"mesh_ok": True}, "solid").max_cell_openness is None, (
        "an openness nobody measured is not 0.0, which is the value of a perfect cell")


# ---------------------------------------------------------------- writer and reader agree
def test_no_verdict_key_the_parser_writes_is_one_this_reader_ignores():
    """THE SPELLING CHECK, and it runs whether or not the writer's half has landed.

    Any key the parser publishes about the verdict must be one of the names `read_region` looks
    up. A new spelling appearing here - `verdict`, `failed_checks`, `checkmesh_fatal` - means a
    reading is being measured and dropped, which is the exact shape of the bug this file is about,
    and it fails here instead of going quiet in a delivery.
    """
    q = FE.parse_check_mesh(SOLID_LOG)
    about_the_verdict = {k for k in q
                         if "verdict" in k or "failed" in k or "checkmesh" in k
                         or "unmeasured" in k or "openness" in k}
    assert about_the_verdict <= CARRIED, (
        f"the parser publishes {sorted(about_the_verdict - CARRIED)}, which read_region does not "
        "look up - see conjugate._FAILED_COUNT_KEYS")
    if about_the_verdict & CARRIED:
        # The writer's half is in: then the real log has to produce the real verdict end to end.
        r = C.read_region(q, "solid")
        assert r.checkmesh_verdict == C.CHECKMESH_FAILED
        assert r.checkmesh_failed_checks == 5, "checkMesh's own count off its own line"
        assert r.checkmesh_errors is not None and len(r.checkmesh_errors) == 5
        assert C.read_region(FE.parse_check_mesh(NO_VERDICT_LOG), "solid").checkmesh_verdict is None


# ---------------------------------------------------------------- across the container boundary
def test_every_new_reading_crosses_the_container_boundary():
    """`native._as_dict` is what finalize reads on the other side: a field not named there does
    not exist however faithfully the dataclass carries it. Read off the real call, because a key
    spelled in an unreachable dict literal would satisfy a grep."""
    from meshpipeline.engines.cfmesh_conjugate import native as N
    from meshpipeline.engines.cfmesh_conjugate import plan as PL

    fluid = C.read_region(FE.parse_check_mesh(SOLID_LOG), C.FLUID_REGION)
    solid = C.read_region(STOPPED, C.SOLID_REGION)
    body = N._as_dict(C.ConjugateReport(fluid=fluid, solid=solid),
                      PL.ConjugatePlan(background_cell_m=4.025248e-4, levels=1,
                                       expect_fluid_volume_m3=5.3661786893e-05,
                                       expect_fluid_pieces=2, volume_tol=0.05,
                                       narrowest_m=2.112337225e-3))
    for key in ("checkmesh_verdict", "checkmesh_failed_checks", "checkmesh_errors",
                "unmeasured", "max_cell_openness"):
        assert key in body["regions"][C.FLUID_REGION], f"{key} does not cross the boundary"
        assert key in body["regions"][C.SOLID_REGION], f"{key} does not cross the boundary"
    measured = body["regions"][C.FLUID_REGION]
    assert measured["max_cell_openness"] == 2.37954e-16
    assert measured["unmeasured"] is False
    stopped = body["regions"][C.SOLID_REGION]
    assert stopped["unmeasured"] is True
    # NONE SURVIVES THE TRIP. A 0 and an [] here are what a PASSING mesh looks like, so a default
    # applied at this boundary would be the panel's whole defect re-created one file later.
    assert stopped["checkmesh_verdict"] is None
    assert stopped["checkmesh_failed_checks"] is None
    assert stopped["checkmesh_errors"] is None
    assert stopped["max_cell_openness"] is None


# ---------------------------------------------------------------- and the report says which
def test_the_report_says_which_of_the_three_happened():
    """One sentence per region either way - no gate's arithmetic moves - but it now says what
    happened instead of "checkMesh did not report Mesh OK" for all three."""
    failed = C.read_region(FE.parse_check_mesh(SOLID_LOG), "solid")
    said = C.checkmesh_said(failed)
    assert "failed 5 of its own mesh checks" in said
    assert "Concave cells" in said, "the *** lines are the evidence and travel with the count"

    nothing = C.read_region({"mesh_ok": False}, "fluid")
    assert "no verdict" in C.checkmesh_said(nothing)
    assert "checkMesh failed" not in C.checkmesh_said(nothing), (
        "a check that printed nothing must not be reported as a failed check")

    stopped = C.read_region(STOPPED, "solid")
    assert "UNMEASURED" in C.checkmesh_said(stopped)


def test_the_sentence_reaches_the_customers_problem_list():
    """`verify` is where `problems` is filled, and `problems` is what ships in
    conjugate_report.json. The wording is no use if it stops at the helper."""
    fluid = C.read_region(FE.parse_check_mesh(SOLID_LOG), C.FLUID_REGION)
    solid = C.read_region(STOPPED, C.SOLID_REGION)
    rep = C.verify(C.ConjugateReport(fluid=fluid, solid=solid,
                                     interface_faces_fluid=7, interface_faces_solid=7))
    lines = [p for p in rep.problems if p.startswith(("fluid:", "solid:"))]
    assert any("failed 5 of its own mesh checks" in p for p in lines)
    assert any("UNMEASURED" in p for p in lines)
    assert not any("checkMesh did not report Mesh OK" == p.split(": ", 1)[1] for p in lines), (
        "the one sentence that could not tell the three outcomes apart")
