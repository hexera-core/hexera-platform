# Responsibility: Verify the customer's CAD simplification choice travels approval -> dispatch payload -> request ->
#                 state, so a queued, redelivered or resumed run keeps the choice it was submitted with - never a
#                 later re-confirmation of the same session - and that a payload without it is read as before.
from __future__ import annotations

import asyncio
import inspect
import logging

import pytest

import meshpipeline.settings.cad_simplify as scfg
from meshpipeline.application import dispatch_contract
from meshpipeline.application.pipeline_run import JobRequest, run_pipeline
from meshpipeline.pipeline import data_contract as dc

MARKS = {"held": [{"id": "Face_1", "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}}], "loaded": [], "diag_m": 0.2}


def test_the_choice_is_a_registered_dispatch_field():
    assert "simplify" in dc.dispatch_kwargs() and "simplify" in dispatch_contract.accepted_keys()
    assert "simplify" in JobRequest.__slots__
    assert inspect.signature(run_pipeline).parameters["simplify"].default is None


def test_the_request_keeps_the_choice_it_was_dispatched_with():
    assert JobRequest(job_id="j").simplify is None                       # none carried: read as before
    assert JobRequest(job_id="j", simplify={"requested": True, "faces": MARKS}).simplify == {
        "requested": True, "faces": MARKS}
    # marks ride only a tick; anything but True is not asked
    assert JobRequest(job_id="j", simplify={"requested": False, "faces": MARKS}).simplify == {
        "requested": False, "faces": {}}
    assert JobRequest(job_id="j", simplify={"requested": "yes"}).simplify == {"requested": False, "faces": {}}


@pytest.mark.parametrize("bad", [True, {"requested": "yes"}, {"requested": True, "faces": []}, {}])
def test_a_malformed_choice_is_refused_by_the_producer(bad):
    with pytest.raises(dispatch_contract.DispatchContractError, match="simplify"):
        dispatch_contract._check_simplify({"simplify": bad}, "test")
    dispatch_contract._check_simplify({}, "test")                                   # none: fine
    dispatch_contract._check_simplify({"simplify": None}, "test")                   # a requeue's rebuilt payload
    dispatch_contract._check_simplify({"simplify": {"requested": False, "faces": {}}}, "test")


def test_approval_reads_the_choice_once_and_only_where_simplification_is_on(monkeypatch):
    from meshpipeline.agents.intake import approval
    log = logging.getLogger("t")
    monkeypatch.setattr("meshpipeline.application.geometry_confirmation.confirmed_simplify_choice",
                        lambda sid: (True, MARKS))
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)
    assert asyncio.run(approval._simplify_choice("s", logger=log)) is None      # the payload it always was
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    assert asyncio.run(approval._simplify_choice("s", logger=log)) == {"requested": True, "faces": MARKS}
    # unticked is carried too: a later tick on the same session must not reach this run
    monkeypatch.setattr("meshpipeline.application.geometry_confirmation.confirmed_simplify_choice",
                        lambda sid: (False, {}))
    assert asyncio.run(approval._simplify_choice("s", logger=log)) == {"requested": False, "faces": {}}

    def _broken(sid):
        raise RuntimeError("store down")
    monkeypatch.setattr("meshpipeline.application.geometry_confirmation.confirmed_simplify_choice", _broken)
    assert asyncio.run(approval._simplify_choice("s", logger=log)) == {"requested": False, "faces": {}}


def test_the_run_takes_the_dispatched_choice_not_the_sessions_current_one():
    # the source: the state is seeded from req.simplify, with the session read only when none was carried
    import meshpipeline.application.pipeline_run as pr
    body = inspect.getsource(pr)
    at = body.index("if req.simplify is not None:")
    assert body.index('initial_state["simplify_requested"] = bool(req.simplify["requested"])') > at
    assert body.index("confirmed_simplify_choice", at) > body.index("else:", at)
