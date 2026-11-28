# Responsibility: every conditioning reading checkMesh makes survives to the customer's panel.
# Boundaries: foam_exec.parse_check_mesh -> conjugate.read_region -> native._as_dict ->
#             finalize._carry_mesh_wide -> render.mesh_facts -> the two criteria.
# Collaborates with: openfoam_criteria.MIN_FACE_WEIGHT / MIN_VOL_RATIO.
"""Eight readings were parsed on every run and published on none.

`foam_exec._CM` has regexes for all eight; `conjugate.read_region` named nineteen fields and not
one of them, so the chain paid for the measurement and dropped it one function later. Two of the
eight are the metrics OpenFOAM's own `meshQualityControls` draws `minFaceWeight 0.02` and
`minVolRatio 0.01` on, which means this engine was measuring two of the three bars its customer's
solver cares about and stating neither.

THE NUMBERS BELOW ARE JOB f55ef23e'S OWN, read out of the two checkMesh logs in its workspace
(`checkMesh_fluid.log`, `checkMesh_solid.log`), so the reduction is tested against the mesh that
exposed the gap rather than against a shape I invented:

    fluid   Face interpolation weight : minimum: 0.0166905 average: 0.473056
            Faces with small interpolation weight (< 0.05) found, number of faces: 82041
            Face volume ratio : minimum: 0.00551243 average: 0.905281
            Faces with small volume ratio (< 0.01) found, number of faces: 3
            Cell determinant (wellposedness) : minimum: 0 average: 0.382037
    solid   Face interpolation weight : minimum: 0.0197908 average: 0.49306
            Faces with small interpolation weight (< 0.05) found, number of faces: 6
            Face volume ratio : minimum: 0.0018164 average: 0.972064
            Faces with small volume ratio (< 0.01) found, number of faces: 11
            Cell determinant (wellposedness) : minimum: 0 average: 0.736294
"""
from __future__ import annotations

from meshpipeline.engines import openfoam_criteria as OC
from meshpipeline.engines.cfmesh_conjugate import conjugate as C
from meshpipeline.engines.cfmesh_conjugate import criteria as CRIT
from meshpipeline.engines.cfmesh_conjugate import finalize as FIN
from meshpipeline.engines.cfmesh_conjugate import foam_exec as FE
from meshpipeline.render import mesh_facts as MF

#: The eight readings, as the parser names them.
EIGHT = ("low_weight_faces", "low_vol_ratio_faces",
         "face_weight_min", "face_weight_avg",
         "face_vol_ratio_min", "face_vol_ratio_avg",
         "determinant_min", "determinant_avg")

FLUID_LOG = """
    Mesh non-orthogonality Max: 61.0276 average: 6.37199
 ***Error in face tets: 2 faces with low quality or negative volume decomposition tets.
    Cell determinant (wellposedness) : minimum: 0 average: 0.382037
 ***Cells with small determinant (< 0.001) found, number of cells: 71529
 ***Concave cells (using face planes) found, number of cells: 1339130
    Face interpolation weight : minimum: 0.0166905 average: 0.473056
 ***Faces with small interpolation weight (< 0.05) found, number of faces: 82041
    Face volume ratio : minimum: 0.00551243 average: 0.905281
 ***Faces with small volume ratio (< 0.01) found, number of faces: 3
Failed 5 mesh checks.
"""

SOLID_LOG = """
    Mesh non-orthogonality Max: 70.8361 average: 3.43371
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


# ------------------------------------------------------------------ the parser already knew
def test_the_parser_reads_all_eight_off_the_real_log():
    """THE PREMISE OF THE WHOLE FIX: nothing new is measured here, it was all already in the
    text. If this fails, the gap was never where this change puts it."""
    q = FE.parse_check_mesh(FLUID_LOG)
    assert q["low_weight_faces"] == 82041
    assert q["low_vol_ratio_faces"] == 3
    assert q["face_weight_min"] == 0.0166905
    assert q["face_weight_avg"] == 0.473056
    assert q["face_vol_ratio_min"] == 0.00551243
    assert q["face_vol_ratio_avg"] == 0.905281
    assert q["determinant_min"] == 0
    assert q["determinant_avg"] == 0.382037


# ------------------------------------------------------------------ the region report
def test_the_region_report_carries_every_one_of_them():
    """THE REGRESSION. `read_region` named nineteen fields and none of these eight."""
    r = C.read_region(FE.parse_check_mesh(FLUID_LOG), "fluid")
    assert r.low_weight_faces == 82041
    assert r.low_vol_ratio_faces == 3
    assert r.face_weight_min == 0.0166905
    assert r.face_weight_avg == 0.473056
    assert r.face_vol_ratio_min == 0.00551243
    assert r.face_vol_ratio_avg == 0.905281
    assert r.determinant_min == 0
    assert r.determinant_avg == 0.382037


def test_a_scale_nobody_measured_stays_absent_rather_than_becoming_zero():
    """A WEIGHT OF 0.0 IS A FOLDED MESH AND AN UNMEASURED WEIGHT IS A QUESTION NOBODY ASKED, and
    a floor drawn on 0.0 refuses a perfect mesh. The two COUNTS are different: checkMesh prints a
    count only when it finds some, so silence there really is none."""
    r = C.read_region({"mesh_ok": True, "cells": 10}, "fluid")
    assert r.face_weight_min is None
    assert r.face_vol_ratio_min is None
    assert r.determinant_min is None
    assert r.determinant_avg is None
    assert r.low_weight_faces == 0
    assert r.low_vol_ratio_faces == 0


# ------------------------------------------------------------------ across the container boundary
def test_they_survive_the_trip_out_of_the_mesher():
    """`native._as_dict` is what finalize reads across the container boundary: a field not named
    there does not exist on the other side, however well the dataclass carries it.

    Read off the real call and not off the module's source: a key spelled in a dict literal that
    is never reached would satisfy a grep, which is the trap the test beside this one records.
    """
    from meshpipeline.engines.cfmesh_conjugate import native as N
    from meshpipeline.engines.cfmesh_conjugate import plan as PL

    fluid = C.read_region(FE.parse_check_mesh(FLUID_LOG), C.FLUID_REGION)
    solid = C.read_region(FE.parse_check_mesh(SOLID_LOG), C.SOLID_REGION)
    body = N._as_dict(
        C.ConjugateReport(fluid=fluid, solid=solid),
        PL.ConjugatePlan(background_cell_m=4.025248e-4, levels=1,
                         expect_fluid_volume_m3=5.3661786893e-05, expect_fluid_pieces=2,
                         volume_tol=0.05, narrowest_m=2.112337225e-3))
    row = body["regions"][C.FLUID_REGION]
    for k in EIGHT:
        assert k in row, f"{k} does not cross the boundary"
    assert row["low_weight_faces"] == 82041
    assert row["face_weight_min"] == 0.0166905
    assert body["regions"][C.SOLID_REGION]["face_vol_ratio_min"] == 0.0018164


# ------------------------------------------------------------------ the whole mesh
def _rows():
    fluid = FE.parse_check_mesh(FLUID_LOG)
    solid = FE.parse_check_mesh(SOLID_LOG)
    return [{"name": "fluid", "faces": 271_661_378, **{k: fluid[k] for k in EIGHT}},
            {"name": "solid", "faces": 480_615_931, **{k: solid[k] for k in EIGHT}}]


def test_the_counts_add_and_the_scales_do_not():
    """A mesh's worst interpolation weight is the WORSE of its two regions' worst, not their sum,
    and for all six of these scales LOWER IS WORSE - the opposite direction from `avg_non_ortho`,
    which takes the max for exactly the same reason."""
    q: dict = {}
    FIN._carry_mesh_wide(q, _rows())
    assert q["low_weight_faces"] == 82_047, "82,041 in the coolant and 6 in the metal"
    assert q["low_vol_ratio_faces"] == 14, "3 and 11"
    assert q["face_weight_min"] == 0.0166905, "the coolant's, the worse of the two"
    assert q["face_vol_ratio_min"] == 0.0018164, "the METAL's here, which is the worse one"
    assert q["face_weight_avg"] == 0.473056
    assert q["face_vol_ratio_avg"] == 0.905281
    assert q["determinant_avg"] == 0.382037


def test_a_whole_mesh_reading_is_absent_when_no_region_supplied_one():
    q: dict = {}
    FIN._carry_mesh_wide(q, [{"name": "fluid", "cells": 10}, {"name": "solid", "cells": 20}])
    for k in ("face_weight_min", "face_vol_ratio_min", "determinant_min", "determinant_avg"):
        assert k not in q, f"{k} was invented for a mesh nobody measured"


# ------------------------------------------------------------------ the bars
def test_the_two_bars_are_openfoams_own_numbers():
    assert OC.MIN_FACE_WEIGHT.key == "face_weight_min"
    assert OC.MIN_FACE_WEIGHT.op == ">=" and OC.MIN_FACE_WEIGHT.threshold == 0.02
    assert OC.MIN_VOL_RATIO.key == "face_vol_ratio_min"
    assert OC.MIN_VOL_RATIO.op == ">=" and OC.MIN_VOL_RATIO.threshold == 0.01
    # ADVISORY, exactly like maxNonOrtho: a solver runs on a mesh that misses these, at first
    # order locally. The hard bar is FATAL_TOPOLOGY, which is what it cannot integrate over.
    assert OC.MIN_FACE_WEIGHT.gating is False
    assert OC.MIN_VOL_RATIO.gating is False
    assert OC.MAX_NON_ORTHO.gating is False


def test_a_floor_includes_its_own_value_and_misses_below_it():
    assert OC.MIN_FACE_WEIGHT.evaluate({"face_weight_min": 0.02}) is True
    assert OC.MIN_FACE_WEIGHT.evaluate({"face_weight_min": 0.5}) is True
    assert OC.MIN_FACE_WEIGHT.evaluate({"face_weight_min": 0.0166905}) is False
    assert OC.MIN_VOL_RATIO.evaluate({"face_vol_ratio_min": 0.0018164}) is False
    # unmeasured is never a pass
    assert OC.MIN_FACE_WEIGHT.evaluate({}) is None
    assert OC.MIN_FACE_WEIGHT.evaluate({"face_weight_min": None}) is None


def test_both_bars_miss_on_the_mesh_that_exposed_the_gap():
    """THE POINT OF ADDING THEM, said out loud. Both of f55ef23e's regions sit under OpenFOAM's
    own floors, and the report was silent about it. A new bar that nothing fails would be
    decoration; this one reports a real miss on the first mesh it sees."""
    q: dict = {}
    FIN._carry_mesh_wide(q, _rows())
    assert OC.MIN_FACE_WEIGHT.evaluate(q) is False
    assert OC.MIN_VOL_RATIO.evaluate(q) is False


def test_the_engine_declares_them():
    keys = [c.key for c in CRIT.CRITERIA_ROWS]
    assert "face_weight_min" in keys
    assert "face_vol_ratio_min" in keys
    # AND NOT THE DETERMINANT, deliberately: `cellDeterminant` sums over coupled faces only and
    # the conjugate interface is a `mappedWall` that does not report itself coupled, so every
    # cell touching it loses its largest face from the metric by construction. Both regions of
    # every conjugate mesh this engine has built read exactly 0 - the metal included, which has
    # no layers at all. A bar that fails every mesh it will ever see is not a bar.
    assert "determinant_min" not in keys


# ------------------------------------------------------------------ the panel
def test_the_panel_will_draw_all_eight():
    """A key not on `mesh_facts`' allowlist renders in the catch-all Other group under its raw
    name, which is where five of the layer figures nearly shipped."""
    allowed = set(MF._INT_METRICS) | set(MF._FLOAT_METRICS)
    for k in EIGHT:
        assert k in allowed, f"{k} is published with nowhere to draw"
    assert {"low_weight_faces", "low_vol_ratio_faces"} <= set(MF._INT_METRICS)
    assert "face_weight_min" in MF._FLOAT_METRICS
