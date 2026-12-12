# Responsibility: Verify the result says what a hex core mesh is made of (CFDREQ-908): the census by cell kind, its one
# plain line, the cubes named only when they are a real share, a failed cube fill never silent, and the engine line.
from __future__ import annotations

import pytest

from meshpipeline.engines import cell_census as CC
from meshpipeline.engines.bodyfit import hexcore as HX

WINDSOR_GROUNDED = {"cells": 1_596_189, "hexahedra": 0, "prisms": 788_517, "tetrahedra": 798_094, "polyhedra": 9_578}
CAR = {"cells": 2_577_621, "hexahedra": 123_726, "prisms": 1_961_570, "tetrahedra": 471_705, "polyhedra": 20_620}
SAENOTCH = {"cells": 581_453, "hexahedra": 96_521, "prisms": 198_857, "tetrahedra": 267_468, "polyhedra": 18_607}


def test_the_census_has_a_count_and_share_per_kind():
    c = CC.census(WINDSOR_GROUNDED)
    assert c["prisms"] == {"count": 788_517, "pct": 49.4}
    assert c["tetrahedra"]["pct"] == 50.0 and c["hexahedra"]["count"] == 0
    assert CC.census({}) == {} and CC.census(None) == {}


def test_the_total_is_the_sum_when_the_record_has_no_cell_count():
    c = CC.census({"prisms": 3, "tetrahedra": 1})
    assert c["prisms"]["pct"] == 75.0


@pytest.mark.parametrize("q, cubes", [(WINDSOR_GROUNDED, "no cubes"), (CAR, "only 5% cubes"),
                                      (SAENOTCH, "17% cubes")])
def test_the_line_names_cubes_only_as_they_are(q, cubes):
    line = CC.line(CC.census(q), layered=True)
    assert line.startswith("Wall layers: ") and line.endswith(cubes + ".")


def test_the_windsor_line_reads_as_the_brief_says():
    assert CC.line(CC.census(WINDSOR_GROUNDED), layered=True) == (
        "Wall layers: 49% of cells are prisms. Fill: 50% tetrahedra, no cubes.")


def test_another_engine_reads_its_shares():
    assert CC.line(CC.census({"cells": 100, "hexahedra": 93, "polyhedra": 7})) == "Cells: 93% hexahedra, 7% polyhedra."
    assert CC.line({}) == ""


def test_cubes_are_a_real_share_from_ten_percent():
    assert CC.CUBES_SHARE_MIN == 10.0
    assert not CC.has_cubes(CC.census(CAR)) and CC.has_cubes(CC.census(SAENOTCH))


def test_cubes_far_from_the_body_are_not_said_to_fill_the_air():
    words = HX.filler_words({"why": HX.WHY_CUBES, "cells": 2_577_621,
                             "cell_types": {"hexahedra": 123_726, "prisms": 1_961_570, "tetrahedra": 471_705}})
    assert words.startswith("Cubes fill only the air far from the body (5% of the cells)")
    real = HX.filler_words({"why": HX.WHY_CUBES, "cell_types": {"hexahedra": 30, "tetrahedra": 70}})
    assert real.startswith("The air away from the body is filled with cubes")


def test_a_failed_cube_fill_is_never_silent():
    words = HX.filler_words({"why": HX.WHY_STOP, "words": "the cut stayed pinched after 30 rounds (92 faces), "
                                                          "so plain tetrahedra fill the air"})
    assert words == ("The cube fill could not be built this time (the cut stayed pinched after 30 rounds (92 faces)), "
                     "so tetrahedra fill the air: this mesh has no cubes.")
    assert "could not be built" in HX.filler_words({"why": HX.WHY_STOP})


def _result(engine: str, quality: dict | None):
    from meshpipeline.application import final_result as fr
    base = fr.build_final_result(
        job_id="j", owner_id="u", status=fr.TerminalStatus.succeeded, engine=engine,
        purpose="external_cfd", dimensionality="3D", approved_snapshot_id="", executor_success=True,
        reviewer_verdict="PASS", failed_gate="", api_failure="", attempts=1, attempts_max=3,
        required_ready=True, delivered_types=["mesh"], optional_warnings=[])
    if quality is not None:
        import dataclasses
        # the hex core's runner marks its census layered (prisms = wall layers, cubes = fill); other engines do not
        base = dataclasses.replace(base, mesh_size={"cells": quality["cells"], "cell_census": CC.census(quality),
                                                    **({"cell_census_layered": True} if engine == "bodyfit" else {})})
    return fr, base


def test_the_engine_line_says_when_a_hex_core_mesh_has_no_cubes():
    # LAD-cfd-tmp3: a layered mesh is called a hex core only when it has a cube core; otherwise by what it is
    fr, r = _result("bodyfit", WINDSOR_GROUNDED)
    assert fr._engine_line(r) == "Engine: wall-layer prisms and tetrahedra (no cube core in this mesh)"
    fr, r = _result("bodyfit", CAR)
    assert fr._engine_line(r) == "Engine: wall-layer prisms and tetrahedra (no cube core in this mesh)"
    fr, r = _result("bodyfit", SAENOTCH)
    assert fr._engine_line(r) == "Engine: Hex core (wall layers + cube core)"
    fr, r = _result("snappy", WINDSOR_GROUNDED)
    assert fr._engine_line(r) == "Engine: Cube mesh (cut and snapped to the wall)"
    fr, r = _result("bodyfit", None)
    # the delivered line says what the hex core built (WORD-tmp5 build name) when its cube core is there
    assert fr._engine_line(r) == "Engine: Hex core (wall layers + cube core)"


def test_a_pipe_meshed_by_the_hex_core_is_never_shown_as_a_cube_core(tmp_path):
    """c07 (10 Dec): a pipe elbow's 66% prisms and 34% tetrahedra were shown "Engine: Hex core (wall layers + cube
    core)". With no census the internal flow's line says what it builds; with no cubes planned the census still goes."""
    import dataclasses

    from meshpipeline.engines.bodyfit import internal as BI
    from meshpipeline.engines.bodyfit import internal_run as IR
    fr, r = _result("bodyfit", None)
    r = dataclasses.replace(r, purpose="internal_cfd")
    assert fr._engine_line(r) == f"Engine: {CC.NO_CORE_WORDS}"
    got = IR.cube_share(tmp_path, WINDSOR_GROUNDED, {}, None)
    assert got["cell_census_layered"] is True and got["cell_census"]
    r = dataclasses.replace(r, mesh_size={"cells": 1, **got})
    assert fr._engine_line(r) == "Engine: wall-layer prisms and tetrahedra (no cube core in this mesh)"
    assert "cube core" in BI.NO_CUBES_INSIDE and "hex core" in BI.NO_CUBES_INSIDE


def test_the_cube_core_is_judged_on_the_cells_outside_the_layers():
    # LAD-cfd-tmp3: prisms are the wall's triangles times the layers, so the core is the cubes' share of the rest
    assert CC.FILL_CUBES_MIN == 25.0
    assert CC.fill_cubes_pct(CC.census(SAENOTCH)) == pytest.approx(25.2, abs=0.1)
    assert CC.fill_cubes_pct(CC.census(CAR)) == pytest.approx(20.1, abs=0.1)
    assert CC.has_cube_core(CC.census(SAENOTCH)) and not CC.has_cube_core(CC.census(CAR))
    assert not CC.has_cube_core(CC.census(WINDSOR_GROUNDED)) and CC.fill_cubes_pct({}) is None
    # a mesh that is all prisms has no fill and so no core
    assert not CC.has_cube_core(CC.census({"prisms": 10}))


def test_the_engine_words_are_the_one_place_for_the_name():
    assert CC.engine_words("hex core", CC.census(SAENOTCH), layered=True) == "hex core"
    assert CC.engine_words("hex core", {}, layered=True) == "hex core"
    assert CC.engine_words("snappy", CC.census(WINDSOR_GROUNDED), layered=False) == "snappy"
    words = CC.engine_words("hex core", CC.census(WINDSOR_GROUNDED), layered=True)
    assert "hex core" not in words and words.startswith(CC.NO_CORE_WORDS)


def test_the_plan_card_says_hex_core_only_when_cubes_are_planned():
    assert CC.plan_lead(True) == "Hex core plan"
    assert CC.plan_lead(False) == "Plan, wall-layer prisms and tetrahedra"
    assert CC.plan_lead(False, inside=True) == "Plan (inside), wall-layer prisms and tetrahedra"
    # the external plan card follows the cube choice (LAD-cfd-24): cells that barely grow get no cubes
    grows = {"wall_m": 0.001, "far_m": 0.064}
    flat = {"wall_m": 0.001, "far_m": 0.001}
    assert CC.plan_lead(HX.choose(grows)[0]) == "Hex core plan"
    assert CC.plan_lead(HX.choose(flat)[0]).startswith("Plan, ")


def test_the_plan_cards_engine_line_names_no_cube_core_inside():
    assert CC.planned_engine_words("bodyfit", "internal_cfd", "Hex core") == CC.NO_CORE_WORDS
    assert CC.planned_engine_words("bodyfit", "external_cfd", "Hex core") == "Hex core"
    assert CC.planned_engine_words("snappy", "internal_cfd", "snappyHexMesh") == "snappyHexMesh"


def test_the_internal_plan_card_is_never_called_a_hex_core():
    from meshpipeline.engines.bodyfit import internal_plan as IP
    words = IP.plan_words({"cells_across": 13, "h_narrow_m": 0.001, "h_max_m": 0.004, "layer_words": "5 layers",
                           "estimated_cells": 100_000})
    assert words.startswith("Plan (inside), wall-layer prisms and tetrahedra: about 13 cells across")
    assert "Hex core" not in words


def test_the_cubes_share_of_the_volume_is_said_first():
    # LAD-cfd-tmp23: by count the band's many small cells hide the core; by volume the cubes fill most of the air
    line = CC.line(CC.census(SAENOTCH), layered=True, volume={"hexahedra": 78.4, "prisms": 2.0, "tetrahedra": 19.6})
    assert line.startswith("Cubes fill 78% of the mesh's volume (17% of its cells). Wall layers: ")
    assert CC.line(CC.census(WINDSOR_GROUNDED), layered=True, volume={"prisms": 3.0, "tetrahedra": 97.0}) == (
        "Wall layers: 49% of cells are prisms. Fill: 50% tetrahedra, no cubes.")


def test_a_hex_core_run_with_no_cubes_says_so_in_the_result_with_why(tmp_path):
    # LAD-cfd-tmp23: never a silent pass - the record and the size line carry "No cube core: <why>"
    from meshpipeline.application.final_result import RunOutcome, mesh_size_record
    q = {**WINDSOR_GROUNDED, "cell_census_layered": True, "cell_census_volume_pct": {"prisms": 3.0, "tetrahedra": 97.0},
         "bodyfit": {"filler": {"filler": HX.TETS, "why": HX.WHY_STOP,
                                "words": "the part is in pieces too far apart for one band of tetrahedra round them"}}}
    rec = mesh_size_record(RunOutcome(executor_success=True, quality=q), str(tmp_path))
    assert rec["no_cube_core"] == "the part is in pieces too far apart for one band of tetrahedra round them"
    assert rec["cell_census_volume_pct"]["tetrahedra"] == 97.0
    fr, r = _result("bodyfit", WINDSOR_GROUNDED)
    import dataclasses
    r = dataclasses.replace(r, mesh_size={**r.mesh_size, "no_cube_core": rec["no_cube_core"]})
    assert "\nNo cube core: the part is in pieces too far apart" in fr._mesh_size_line(r)
    # a run whose cubes were built says nothing of the kind
    q2 = {**SAENOTCH, "cell_census_layered": True, "bodyfit": {"filler": {"filler": HX.CUBES, "why": HX.WHY_CUBES}}}
    assert "no_cube_core" not in mesh_size_record(RunOutcome(executor_success=True, quality=q2), str(tmp_path))
    assert CC.no_core_reason({"why": HX.WHY_WORSE}).startswith("the mesh with cubes missed a check")


def test_the_fillers_line_says_the_cubes_share_of_the_volume_first():
    words = HX.filler_words({"why": HX.WHY_CUBES, "cells": 2_104_025,
                             "cell_types": {"hexahedra": 345_000, "prisms": 240_000, "tetrahedra": 1_400_000},
                             "volume_pct": {"hexahedra": 76.7, "polyhedra": 23.3}})
    assert words.startswith("Cubes fill 77% of the mesh's volume (17% of its cells)")


def test_a_cube_core_is_judged_by_the_volume_it_fills_and_every_line_agrees():
    """LAD-cfd-tmp3: a wrapped propeller with 11 layers had cubes filling 77% of its volume and 5% of its cells. The
    engine line said "no cube core" under a cells line saying the cubes filled 77%; by volume both now say the core."""
    counts = {"prisms": 5_200_000, "hexahedra": 325_000, "polyhedra": 68_000, "tetrahedra": 1_420_000, "pyramids": 0}
    cen = CC.census(counts)
    by_volume = {"prisms": 0.0, "hexahedra": 76.9, "polyhedra": 23.1, "tetrahedra": 0.0}
    assert CC.has_cube_core(cen, by_volume) and not CC.has_cube_core(cen)
    assert CC.engine_words("hex core", cen, layered=True, volume=by_volume) == "hex core"
    said = CC.line(cen, layered=True, volume=by_volume)
    assert said.startswith("Cubes fill 77% of the mesh's volume (5% of its cells).") and "only" not in said
    # cubes in a thin shell of the volume are no core, whatever their count; no cubes at all never are
    assert not CC.has_cube_core(cen, {"hexahedra": 20.0, "prisms": 30.0, "tetrahedra": 50.0})
    assert "no cube core" in CC.engine_words("hex core", cen, layered=True, volume={"hexahedra": 20.0})
    assert not CC.has_cube_core(CC.census({"prisms": 10, "tetrahedra": 5}), {"hexahedra": 90.0})
