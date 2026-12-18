# Responsibility: Verify NODE-4 - one valid FEA mesh with elements under the shape limit gets the same verdict, "delivered
# with a caveat", whichever route built it: the FEA plan's route, the Opus engineer's route, a study worker (which
# delivers through the engineer's own EngineerJob.deliver record) and the plain gmsh solid route. The engineer's valid
# 664,428-element mesh (job 0402ab09, 18 Dec) was refused for 24 such elements because the exemption read the plan's
# marker only.
from __future__ import annotations

import logging

import pytest

from meshpipeline.application import final_result as fr
from meshpipeline.contracts import decision_record as dr
from meshpipeline.contracts.mesh_purpose import is_fea_mesh
from meshpipeline.engines import verdict_limits as vl
from meshpipeline.engines.gmsh.gmsh_runner import quality_shortfalls
from meshpipeline.pipeline import executor as ex
from meshpipeline.settings import policy as polcfg

jlog = logging.getLogger(__name__)

#: the measured numbers of today's mesh: valid (nothing inverted, minSICN above 0), 24 elements past the shape limit
MEASURED = {"cells": 664_428, "element_order": 2, "min_sicn": 0.031, "fatal": [], "fea_inverted": 0,
            "quality_bar": "fea", "shape_limit": 0.1, "sicn_floor": 0.1, "elements_under_floor": 24,
            "max_non_ortho": 88.0,
            "fea_min_scaled_jacobian": 0.04, "fea_max_jacobian_ratio": 3.0, "fea_max_aspect_ratio": 9.0,
            "fea_min_dihedral_deg": 6.0, "fea_max_dihedral_deg": 168.0}

#: the same numbers, recorded as each route records them
ROUTES = {
    "fea plan route": {**MEASURED, "fea": {"plan": True, "through_wall_min": 2.4, "rules": {"short": []}},
                       "fea_rules_short": 0},
    "engineer route": {**MEASURED, "fea": {"made_by": "engineer", "quality": {}, "exports": [], "floor": {}}},
    # a study worker's build is delivered by EngineerJob().deliver (application/study_workers._fea_surface): the
    # engineer's record, written by the same code
    "study worker": {**MEASURED, "fea": {"made_by": "engineer", "quality": {}, "exports": [], "floor": {}}},
    "gmsh solid route": dict(MEASURED),
}


def _state(quality: dict) -> dict:
    return {"job_id": "p", "engine": "gmsh", "purpose": "structural", "flow_topology": "",
            "engine_source": "suggested_confirmed", "intake_patches": [], "request_txt": "FEA mesh of this part.",
            "review_brief_txt": "", "api_failure": "", "executor_success": True, "executor_failed_gate": "",
            "reviewer_verdict": "PASS", "retry_count": 0,
            "reviewer_axis_findings": [{"axis_key": "right_part", "passed": True}], "requirement_caveats": [],
            "user_dispute": {}, "engine_ladder": {}, "review_history": [],
            "mesh_manifest": {"quality": dict(quality)}}


@pytest.fixture(params=[True, False], ids=["limits decide", "review-led"])
def verdict_mode(request, monkeypatch):
    monkeypatch.setattr(polcfg, "VERDICT_BY_LIMITS", request.param)
    return request.param


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_every_route_reads_the_mesh_as_fea(route):
    assert is_fea_mesh(ROUTES[route])


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_the_delivery_gate_passes_a_valid_fea_mesh_on_every_route(route):
    assert quality_shortfalls(dict(ROUTES[route])) == []


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_no_quality_row_gates_an_fea_mesh_on_any_route(route):
    keys = {r["key"] for r in vl.gating_rows("gmsh", {"quality": ROUTES[route]})}
    assert not keys & set(vl.FEA_NOTE_ONLY)
    assert "fatal" in keys      # validity still gates


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_the_measured_verdict_is_delivered_with_a_caveat_on_every_route(route, monkeypatch):
    monkeypatch.setattr(polcfg, "VERDICT_BY_LIMITS", True)
    v = fr.measured_verdict(fr.RunOutcome.from_graph_state(_state(ROUTES[route])))
    assert v is not None and v["outcome"] == dr.OUTCOME_CONCERNS
    floor = [m for m in v["missed"] if m["key"] == "elements_under_floor"]
    assert floor and floor[0]["measured"] == 24          # the caveat says the count


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_the_job_is_delivered_on_every_route(route, verdict_mode):
    decision = fr.derive_terminal_status(fr.RunOutcome.from_graph_state(_state(ROUTES[route])), job_id="p", jlog=jlog)
    assert decision.succeeded, (route, decision)


def test_every_route_gets_the_same_verdict():
    seen = set()
    for q in ROUTES.values():
        inputs = vl.inputs_for(engine="gmsh", topology="", manifest={"quality": q}, valid=True)
        seen.add((dr.verdict(inputs)[0], tuple(sorted(m["key"] for m in dr.missed_limits(inputs)
                                                       if m["key"] in ("elements_under_floor",)))))
    assert seen == {(dr.OUTCOME_CONCERNS, ("elements_under_floor",))}


def test_an_fea_mesh_on_any_route_is_never_held_to_the_flow_line():
    for q in ROUTES.values():
        assert ex._cfd_past_limits({"quality": q}) is None


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_an_inverted_element_still_fails_on_every_route(route):
    q = {**ROUTES[route], "fea_inverted": 3}
    assert any(m["key"] == "fea_inverted" for m in quality_shortfalls(q))
    q = {**ROUTES[route], "fatal": ["3 inverted element(s)"]}
    rows = vl.gating_rows("gmsh", {"quality": q})
    assert any(r["key"] == "fatal" and dr.limit_met(r["measured"], r["op"], r["limit"]) is False for r in rows)


def test_a_flow_mesh_is_never_read_as_fea():
    assert not is_fea_mesh({"quality_bar": "cfd", "fea": {"made_by": "engineer"}})
    assert not is_fea_mesh({"max_non_ortho": 60.0})
    assert not is_fea_mesh(None)
    # and keeps its own gate: the flow floor is commit 2's (CFD caveats), unchanged here
    rows = vl.gating_rows("gmsh", {"quality": {"quality_bar": "cfd", "elements_under_floor": 3}})
    assert any(r["key"] == "elements_under_floor" for r in rows)


def test_an_engineer_fea_mesh_gets_no_unmeasured_plan_rows():
    keys = {r["key"] for r in vl.fea_limits(ROUTES["engineer route"])}
    assert "elements_under_floor" in keys
    assert not keys & {"through_wall_min", "fea_rules_short"}
