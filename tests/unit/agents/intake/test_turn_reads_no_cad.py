# Responsibility: Verify API-NO-CAD - no chat turn and no confirm reads, converts or measures the upload inside the API
# request, on any route (dev, 11 Dec, the yacht as external CFD: the confirm's turn fetched the 20 MB Rhino file,
# rebuilt it as exact CAD and measured it past the request's 300 s - 503, no plan).
# Boundaries: every reader of the upload is made to fail the test if called; the turn's engine ranking and the
# executor's file questions are run for each route's case.
from __future__ import annotations

import asyncio

import pytest

import meshpipeline.agents.intake.agent as intake
from meshpipeline.agents.intake import measured_choice as mc
from meshpipeline.agents.intake.executor import IntakeExecutionState, IntakeToolExecutor

#: each route's confirmed case: (purpose, input kind)
ROUTES = {
    "external CFD": ("external_cfd", "solid-body"),
    "internal CFD": ("internal_cfd", "body-surface"),
    "fluid volume": ("internal_cfd", "fluid-domain"),
    "FEA solid": ("structural", "solid-body"),
    "FEA shell": ("structural", "shell"),
    "FEA mixed": ("structural", "mixed"),
    "thermal model": ("conjugate_heat_transfer", "solid-assembly"),
    "words only": ("", ""),
}


@pytest.fixture
def no_cad(monkeypatch):
    """Every way a turn could reach the upload's bytes or measure them, wired to fail the test."""
    calls: list[str] = []

    def trap(name):
        def called(*a, **k):
            calls.append(name)
            raise AssertionError(f"a chat turn called {name}")
        return called

    from meshpipeline.application import geometry_materializer as GM
    from meshpipeline.cad import regions as R
    from meshpipeline.cad import shape_traits as ST
    from meshpipeline.cad.ingest import canonical as C
    monkeypatch.setattr(C, "canonicalise", trap("canonicalise"))
    monkeypatch.setattr(ST, "read_triangles", trap("read_triangles"))
    monkeypatch.setattr(ST, "measure_file", trap("measure_file"))
    monkeypatch.setattr(GM, "session_upload_path", trap("session_upload_path"))
    monkeypatch.setattr(R, "regions_of", trap("regions_of"))
    return calls


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_no_turn_on_any_route_fetches_or_measures_the_upload(route, no_cad):
    purpose, kind = ROUTES[route]
    state = {"session_id": f"sess-{route}", "purpose": purpose, "input_kind": kind,
             "intake_patches": [{"name": "inlet", "type": "inlet", "diameter_mm": 20.0}],
             "source_ref": {"original_filename": "Motor_Yacht.3dm", "suffix_hint": ".3dm"}}
    said = [{"role": "user", "content": "external CFD" if "CFD" in route else "FEA on this"}]
    rec = asyncio.run(intake._measured_recommendation(state, said))
    # nothing kept by the worker: ranked on what is known, and never said to be measured
    assert rec is None or not mc.measured(rec)
    if rec is not None:
        # (a shape the file's own kind says - "a multi-region fluid and solid assembly" - is no measurement)
        assert "NOT measured" in mc.prompt_block(rec, settled=False)
        assert not rec.shape or kind == "solid-assembly"
    st = IntakeExecutionState(session_id=state["session_id"], owner_id="u", revision="r1", user_msg_count=1,
                              latest_user_msg=said[0]["content"], user_texts=(said[0]["content"],))
    ex = IntakeToolExecutor(state=st, job_id="j", implemented_engines=["cfmesh", "snappy", "gmsh", "vmtk"],
                            search_tool=lambda *a, **k: "")
    assert ex._staged_upload() == ""
    ex._geometry_form()
    ex._geometry_facts()
    assert no_cad == []


def test_the_staged_upload_is_never_fetched(no_cad):
    assert mc.staged_upload("sess", {"original_filename": "big.3dm"}) == ""
    assert no_cad == []


def test_the_flow_naming_on_the_worker_keeps_the_traits(tmp_path, monkeypatch):
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from meshpipeline.application import geometry_check as GC
    w = STEPControl_Writer()
    w.Transfer(BRepPrimAPI_MakeBox(300.0, 80.0, 60.0).Shape(), STEPControl_AsIs)
    w.Write(str(tmp_path / "hull.step"))
    monkeypatch.setattr(GC, "_fetch", lambda ref, work: tmp_path / "hull.step")
    monkeypatch.setattr(GC, "_too_big", lambda path: None)
    stored = {"source": {"object_key": "u/hull.step", "sha256": "ab" * 32, "size_bytes": 1,
                         "original_filename": "hull.step", "owner_id": "u", "source_id": "s", "suffix_hint": ".step"}}
    GC._keep_shape_traits("sess-worker", stored, {"read_as": "cad"},
                          {"flow": "external", "input_kind": "solid-body", "openings": []})
    got = mc.kept_traits("sess-worker", "external", "solid-body")
    assert got is not None and mc.NOT_MEASURED not in tuple(got.notes or ())
    assert mc.kept_traits("sess-worker", "internal") is None
