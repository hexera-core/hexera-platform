# Responsibility: Verify VER-2 holds every flow engine's mesh to one non-orthogonality bar (70 degrees), with the row saying how many faces are past it and the worst angle, and past 85 that a solver cannot correct it - so no engine's mesh past 85 reads as a pass.
# Boundaries: pure over plain manifests; no mesher.
from __future__ import annotations

import pytest

from meshpipeline.contracts.decision_record import OUTCOME_CLEAN, OUTCOME_CONCERNS, OUTCOME_FAIL, verdict
from meshpipeline.engines import verdict_limits as VL

FLOW = ("snappy", "cfmesh", "snappy_multiregion", "netgen", "vmtk", "bodyfit", "snapgrid", "gmsh")


@pytest.mark.parametrize("engine", FLOW)
def test_every_flow_engine_is_held_to_70(engine):
    for topology in ("external", "internal"):
        assert VL.production_limit("max_non_ortho", engine, topology) == 70.0


def _row(engine, quality):
    got = VL.inputs_for(engine=engine, topology="external", manifest={"quality": quality}, valid=True)
    return got, next(r for r in got["limits"] if r["key"] == "max_non_ortho")


def test_a_cad_fitted_mesh_past_85_is_not_a_pass_and_says_why():
    # the combined-branch smoke (1 Dec): grounded 00061861, the CAD-fitted mesher, 86.6 degrees, 462 faces past 70 -
    # there was no row for this engine, so the measured verdict read a pass
    got, row = _row("bodyfit", {"max_non_ortho": 86.6, "severe_non_ortho_faces": 462})
    assert row["measured"] == 86.6 and row["limit"] == 70.0
    assert row["said"].startswith("Worst face non-orthogonality: measured 86.6, limit at most 70 (462 faces past it)")
    assert "past 85 degrees" in row["said"]
    # LAD-cfd-11 (amended 19 Dec): past 85 a flow mesh is solver-unsafe - the verdict fails it, never "concerns"
    assert verdict(got)[0] == OUTCOME_FAIL


def test_the_row_words_follow_the_number():
    _got, row = _row("vmtk", {"max_non_ortho": 74.0, "non_ortho_faces_over_70": 1})
    assert row["said"] == "Worst face non-orthogonality: measured 74.0, limit at most 70 (1 face past it)"
    _got, row = _row("snappy", {"max_non_ortho": 72.5})
    assert "said" not in row                                            # no count, under 85: the generic row says it
    _got, row = _row("cfmesh", {"max_non_ortho": 88.0})
    assert "(" not in row["said"] and "past 85 degrees" in row["said"]  # no count recorded: none made up
    got, row = _row("bodyfit", {"max_non_ortho": 64.0, "severe_non_ortho_faces": 0})
    assert "said" not in row and verdict(got)[0] == OUTCOME_CLEAN
    got, row = _row("gmsh", {"max_non_ortho": 80.0})                     # gmsh on a flow: 70, no longer 85
    assert verdict(got)[0] == OUTCOME_CONCERNS


def test_unmeasured_decides_nothing():
    got, row = _row("bodyfit", {})
    assert row["measured"] is None and "said" not in row and verdict(got)[0] == OUTCOME_CLEAN
