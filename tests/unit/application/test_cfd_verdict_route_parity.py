# Responsibility: Verify NODE-1 for flow meshes: one valid CFD mesh past our non-orthogonality bar, with its y+ off the
# wall function, gets the same verdict - "delivered with notes" - on the job route (the executor's refusal and the
# measured verdict), the AI engineer's hex core route and a study worker. A flow mesh used to gate on rows an FEA mesh
# only noted (gmsh's shape floor, VMTK's sliver floor, the multi-region skew share).
from __future__ import annotations

import logging

import pytest

from meshpipeline.application import final_result as fr
from meshpipeline.contracts import decision_record as dr
from meshpipeline.engines import cfd_engineer as ce
from meshpipeline.engines import verdict_limits as vl
from meshpipeline.pipeline import engine_fallback as lad

jlog = logging.getLogger(__name__)

#: a valid hex core mesh (checkMesh: no fatal fault) past the 70-degree bar, its first cell off the wall function's y+
MEASURED = {"cells": 242_319, "fatal": [], "mesh_ok": True, "inverted": 0, "quality_bar": "cfd",
            "max_non_ortho": 76.5, "max_skewness": 2.5, "skew_fraction": 0.0, "regions": 1,
            "y_plus_band_area_pct": 41.0}

ROUTES = {
    "job route (bodyfit)": ("bodyfit", dict(MEASURED)),
    "engineer route": ("bodyfit", {**MEASURED, ce.MARK_KEY: {"made_by": "engineer", "build": "b1"}}),
    # a study worker's hex core is laid in by cfd_engineer.deliver_case: the engineer's record, the same code
    "study worker": ("bodyfit", {**MEASURED, ce.MARK_KEY: {"made_by": "engineer", "build": "b1"}}),
    "job route (gmsh flow)": ("gmsh", {**MEASURED, "min_sicn": 0.004, "elements_under_floor": 31}),
}


def _state(engine: str, quality: dict) -> dict:
    return {"job_id": "c", "engine": engine, "purpose": "external aerodynamics", "flow_topology": "external",
            "engine_source": "suggested_confirmed", "intake_patches": [], "request_txt": "CFD mesh of this body.",
            "review_brief_txt": "", "api_failure": "", "executor_success": True, "executor_failed_gate": "",
            "reviewer_verdict": "PASS", "retry_count": 0,
            "reviewer_axis_findings": [{"axis_key": "right_part", "passed": True}], "requirement_caveats": [],
            "user_dispute": {}, "engine_ladder": {}, "review_history": [],
            "mesh_manifest": {"quality": dict(quality)}}


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_no_quality_row_gates_a_flow_mesh(route):
    engine, q = ROUTES[route]
    rows = vl.gating_rows(engine, {"quality": q})
    assert not [r for r in rows if dr.limit_met(r["measured"], r["op"], r["limit"]) is False], rows
    assert "fatal" in {r["key"] for r in rows}             # validity still gates


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_the_measured_verdict_is_delivered_with_notes(route):
    engine, q = ROUTES[route]
    inputs = vl.inputs_for(engine=engine, topology="external", manifest={"quality": q}, valid=True)
    assert dr.verdict(inputs)[0] == dr.OUTCOME_CONCERNS
    assert any(m["key"] == "max_non_ortho" for m in dr.missed_limits(inputs))


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_the_job_is_delivered(route):
    engine, q = ROUTES[route]
    decision = fr.derive_terminal_status(fr.RunOutcome.from_graph_state(_state(engine, q)), job_id="c", jlog=jlog)
    assert decision.succeeded, (route, decision)


def test_the_engineer_loop_and_the_executor_agree():
    # the engineer's own final check gates validity only; the executor's quality refusal of the same mesh is a concern
    assert ce.final_check({}, {"quality": MEASURED}) == []
    facts = {"checks": [{"key": "max_non_ortho", "label": "non-orthogonality", "measured": 76.5, "op": "<=",
                         "threshold": 70.0}]}
    assert lad.deliverable_refusal("quality_floor", MEASURED, facts) is not None


def test_gmsh_flow_shape_rows_are_notes_and_say_their_numbers():
    q = ROUTES["job route (gmsh flow)"][1]
    notes = {r["key"]: r for r in vl.demoted_rows("gmsh", {"quality": q})}
    assert notes["elements_under_floor"]["measured"] == 31
    assert "max_non_ortho" in notes


def test_an_inverted_flow_mesh_still_fails():
    q = {**MEASURED, "fatal": ["12 negative-volume cells"]}
    inputs = vl.inputs_for(engine="bodyfit", topology="external", manifest={"quality": q}, valid=True)
    assert dr.verdict(inputs)[0] == dr.OUTCOME_FAIL
    rows = vl.gating_rows("vmtk", {"quality": {**MEASURED, "min_quality": -0.01}})
    assert any(r["key"] == "min_quality" and dr.limit_met(r["measured"], r["op"], r["limit"]) is False for r in rows)
