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
                        lambda sid, strict=False: (True, MARKS))
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)
    assert asyncio.run(approval._simplify_choice("s", logger=log)) is None      # the payload it always was
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    assert asyncio.run(approval._simplify_choice("s", logger=log)) == {"requested": True, "faces": MARKS}
    # unticked is carried too: a later tick on the same session must not reach this run
    monkeypatch.setattr("meshpipeline.application.geometry_confirmation.confirmed_simplify_choice",
                        lambda sid, strict=False: (False, {}))
    assert asyncio.run(approval._simplify_choice("s", logger=log)) == {"requested": False, "faces": {}}

    # a store that failed is not "not asked": nothing is carried, and the run reads the confirmation at start
    def _broken(sid, strict=False):
        raise RuntimeError("store down")
    monkeypatch.setattr("meshpipeline.application.geometry_confirmation.confirmed_simplify_choice", _broken)
    assert asyncio.run(approval._simplify_choice("s", logger=log)) is None


def test_a_strict_read_tells_no_confirmation_from_a_store_that_failed(monkeypatch):
    from meshpipeline.application import geometry_confirmation as conf
    from meshpipeline.contracts import object_storage

    class _Store:
        def __init__(self, exc):
            self.exc = exc

        def get_bytes(self, object_key):
            raise self.exc
    monkeypatch.setattr(object_storage, "get_object_store", lambda: _Store(object_storage.ObjectNotFound("none")))
    assert conf.confirmed_simplify_choice("s", strict=True) == (False, {})          # not confirmed: not asked
    monkeypatch.setattr(object_storage, "get_object_store", lambda: _Store(TimeoutError("store")))
    with pytest.raises(TimeoutError):
        conf.confirmed_simplify_choice("s", strict=True)
    assert conf.confirmed_simplify_choice("s") == (False, {})                      # the lenient read as before


def test_the_run_takes_the_dispatched_choice_not_the_sessions_current_one():
    # the source: the state is seeded from req.simplify, with the session read only when none was carried
    import meshpipeline.application.pipeline_run as pr
    body = inspect.getsource(pr)
    at = body.index("if req.simplify is not None:")
    assert body.index('initial_state["simplify_requested"] = bool(req.simplify["requested"])') > at
    assert body.index("confirmed_simplify_choice", at) > body.index("else:", at)
    # ...and not at all on a worker with simplification off: that run simplifies nothing whatever was ticked
    off = body.index("elif not _simplify_on() or not fea_review.is_fea(req.purpose):", at)   # nor a flow run's
    assert off < body.index("confirmed_simplify_choice", at)
    assert 'initial_state["simplify_requested"], initial_state["simplify_faces"] = False, {}' in body[off:off + 600]


def test_the_worker_switch_is_read_when_the_run_starts(monkeypatch):
    import meshpipeline.application.pipeline_run as pr
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)
    assert pr._simplify_on() is False
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    assert pr._simplify_on() is True


def test_only_a_structural_run_takes_the_tick():
    # the session's FEA form ticked it; a CFD or thermal run of that session, dispatched or read, never simplifies
    import meshpipeline.application.pipeline_run as pr
    body = inspect.getsource(pr)
    at = body.index("if req.simplify is not None:")
    gate = body.index('if initial_state["simplify_requested"] and not fea_review.is_fea(req.purpose):', at)
    assert gate > body.index("confirmed_simplify_choice", at)          # after every way the choice was seeded
    assert 'initial_state["simplify_requested"], initial_state["simplify_faces"] = False, {}' in body[gate:gate + 200]
    from meshpipeline.engines import fea_review
    assert fea_review.is_fea("structural") and not fea_review.is_fea("internal_cfd") and not fea_review.is_fea("")


NOTE_FACE = {"id": "Face_7", "label": "round", "sig": {"area_m2": 2e-5, "centroid_m": [0.08, 0.03, 0.005]}}


def test_faces_picked_with_a_note_ride_the_marks_so_their_features_are_kept(monkeypatch):
    # NOTE-17: "0.2 mm elements here" with a face picked - the simplification must not remove that face first
    import meshpipeline.application.pipeline_run as pr
    from meshpipeline.application import face_pick
    notes = [{"text": "0.2 mm elements here", "faces": [NOTE_FACE, NOTE_FACE]},
             {"text": "keep it fine", "faces": [{"id": "Face_8"}]}]                # no signature: cannot be placed
    got = pr._with_noted_faces(dict(MARKS), notes, "s")
    assert got["noted"] == [{"id": "Face_7", "sig": NOTE_FACE["sig"]}]             # once, without its label
    assert got["held"] == MARKS["held"] and got["diag_m"] == 0.2                   # the marks' own diagonal kept
    # no marks: the session's diagonal places them
    monkeypatch.setattr(face_pick, "part_diag_m", lambda sid: 0.3)
    assert pr._with_noted_faces({}, notes, "s") == {"noted": got["noted"], "diag_m": 0.3}
    # no note picked a face: the marks unchanged, and nothing read
    monkeypatch.setattr(face_pick, "part_diag_m", lambda sid: (_ for _ in ()).throw(AssertionError("read")))
    assert pr._with_noted_faces(dict(MARKS), [{"text": "fine mesh"}], "s") == MARKS


def test_noted_faces_with_no_diagonal_to_place_them_leave_the_marks_as_they_were(monkeypatch, caplog):
    import meshpipeline.application.pipeline_run as pr
    from meshpipeline.application import face_pick
    notes = [{"text": "fine here", "faces": [NOTE_FACE]}]
    monkeypatch.setattr(face_pick, "part_diag_m", lambda sid: 0.0)
    with caplog.at_level(logging.WARNING):
        assert pr._with_noted_faces({}, notes, "s") == {}
    def boom(sid):
        raise OSError("store")
    monkeypatch.setattr(face_pick, "part_diag_m", boom)
    assert pr._with_noted_faces({}, notes, "s") == {}
    assert "left out" in caplog.text


def test_the_noted_faces_are_added_after_every_gate_and_only_to_a_tick():
    import meshpipeline.application.pipeline_run as pr
    body = inspect.getsource(pr)
    gate = body.index('if initial_state["simplify_requested"] and not fea_review.is_fea(req.purpose):')
    added = body.index("_with_noted_faces, dict(initial_state", gate)
    assert 'if initial_state["simplify_requested"]:' in body[gate + 100:added]


def test_the_terminal_record_says_whether_the_run_delivered():
    # a dispute run inherits its parent's record only when it delivered (simplify_promote.simplify_lineage_record)
    import meshpipeline.application.pipeline_run as pr
    body = inspect.getsource(pr)
    assert "simplify_lineage=_simplify_lineage_record(final_state,\n" in body
    at = body.index("simplify_lineage=_simplify_lineage_record(final_state,")
    assert "delivered=final_status == JobStatus.succeeded)" in body[at:at + 200]


def test_the_section_is_told_whether_the_run_delivered():
    import meshpipeline.application.pipeline_run as pr
    body = inspect.getsource(pr)
    at = body.index("simplification=_simplification_section(final_state,")
    assert "delivered=final_status == JobStatus.succeeded)" in body[at:at + 200]
