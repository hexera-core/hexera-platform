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
    fr, r = _result("bodyfit", WINDSOR_GROUNDED)
    assert fr._engine_line(r) == "Engine: CAD-fitted mesh (wall layers + tetrahedra; no cubes)"
    fr, r = _result("bodyfit", CAR)
    assert "few cubes" in fr._engine_line(r)
    fr, r = _result("bodyfit", SAENOTCH)
    assert fr._engine_line(r) == "Engine: CAD-fitted mesh (wall layers + cube core)"
    fr, r = _result("snappy", WINDSOR_GROUNDED)
    assert fr._engine_line(r) == "Engine: Cube mesh (cut and snapped to the wall)"
    fr, r = _result("bodyfit", None)
    assert fr._engine_line(r) == "Engine: CAD-fitted mesh (wall layers + cube core)"
