# Responsibility: Verify the customer's CAD simplification choice travels approval -> dispatch payload -> request ->
#                 state, so a queued, redelivered or resumed run keeps the choice it was submitted with - never a
#                 later re-confirmation of the same session - and that a payload without it is not asked.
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
    assert JobRequest(job_id="j").simplify is None                       # none carried: not asked
    assert JobRequest(job_id="j", simplify={"requested": True, "faces": MARKS}).simplify == {
        "requested": True, "faces": MARKS}
    # marks ride only a tick; anything but True is not asked
    assert JobRequest(job_id="j", simplify={"requested": False, "faces": MARKS}).simplify == {
        "requested": False, "faces": {}}
    assert JobRequest(job_id="j", simplify={"requested": "yes"}).simplify == {"requested": False, "faces": {}}
    # a choice the approval could not read stays marked so: the run reads it at start
    assert JobRequest(job_id="j", simplify={"requested": False, "faces": {}, "unread": True}).simplify == {
        "requested": False, "faces": {}, "unread": True}


@pytest.mark.parametrize("bad", [True, {"requested": "yes"}, {"requested": True, "faces": []}, {},
                                 {"requested": False, "faces": {}, "unread": "yes"}])
def test_a_malformed_choice_is_refused_by_the_producer(bad):
    with pytest.raises(dispatch_contract.DispatchContractError, match="simplify"):
        dispatch_contract._check_simplify({"simplify": bad}, "test")
    dispatch_contract._check_simplify({}, "test")                                   # none: fine
    dispatch_contract._check_simplify({"simplify": None}, "test")                   # a requeue's rebuilt payload
    dispatch_contract._check_simplify({"simplify": {"requested": False, "faces": {}}}, "test")
    dispatch_contract._check_simplify({"simplify": {"requested": False, "faces": {}, "unread": True}}, "test")


def test_approval_reads_the_choice_once_and_only_where_simplification_is_on(monkeypatch):
    from meshpipeline.agents.intake import approval
    log = logging.getLogger("t")
    monkeypatch.setattr("meshpipeline.application.geometry_confirmation.confirmed_simplify_choice",
                        lambda sid, strict=False: (True, MARKS))
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)
    assert asyncio.run(approval._simplify_choice("s", logger=log)) is None      # the payload it always was
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    assert asyncio.run(approval._simplify_choice("s", logger=log)) == {"requested": True, "faces": MARKS}
    # unticked carries no key, and the run never reads the session for it: a later tick cannot reach this run
    monkeypatch.setattr("meshpipeline.application.geometry_confirmation.confirmed_simplify_choice",
                        lambda sid, strict=False: (False, {}))
    # not ticked: no key at all - the payload it always was, which a fleet from before the key still runs
    assert asyncio.run(approval._simplify_choice("s", logger=log)) is None

    # a store that failed is not "not asked": carried as unread, and the run reads the confirmation at start (None
    # would now mean the API's switch is off - not asked, for good)
    def _broken(sid, strict=False):
        raise RuntimeError("store down")
    monkeypatch.setattr("meshpipeline.application.geometry_confirmation.confirmed_simplify_choice", _broken)
    assert asyncio.run(approval._simplify_choice("s", logger=log)) == {"requested": False, "faces": {}, "unread": True}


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

    class _List:
        def get_bytes(self, object_key):
            return b'[1, 2]'
    monkeypatch.setattr(object_storage, "get_object_store", lambda: _List())
    with pytest.raises(conf.NotARecord):                                              # never "not asked" for it
        conf.confirmed_simplify_choice("s", strict=True)
    assert conf.confirmed_simplify_choice("s") == (False, {})


def test_the_run_takes_the_dispatched_choice_not_the_sessions_current_one():
    # the source: the state is seeded from req.simplify; none carried is not asked (the approving API had the switch
    # off - never the stored tick read behind it), and the session is read only when the approval could not read it
    import meshpipeline.application.pipeline_run as pr
    body = inspect.getsource(pr)
    at = body.index("if req.simplify is None:")
    assert body[at:at + 200].count('initial_state["simplify_requested"], initial_state["simplify_faces"] = False, {}') == 1
    unread = body.index('elif not req.simplify.get("unread"):', at)
    assert body.index('initial_state["simplify_requested"] = bool(req.simplify["requested"])') > unread
    assert body.index("_read_simplify_choice", at) > body.index("else:", unread)
    # ...and not at all on a flow or thermal run. A worker with simplification off DOES read it: its tick declines as
    # `off` and the card says so, as a dispatch carrying the tick does - never a ticked run with a silent card
    off = body.index("elif not fea_review.is_fea(req.purpose):", at)
    assert off < body.index("_read_simplify_choice", at)
    assert 'initial_state["simplify_requested"], initial_state["simplify_faces"] = False, {}' in body[off:off + 700]
    assert "elif not _simplify_on()" not in body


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
    at = body.index("if req.simplify is None:")
    gate = body.index('if initial_state["simplify_requested"] and not fea_review.is_fea(req.purpose):', at)
    assert gate > body.index("_read_simplify_choice", at)          # after every way the choice was seeded
    assert 'initial_state["simplify_requested"], initial_state["simplify_faces"] = False, {}' in body[gate:gate + 200]
    from meshpipeline.engines import fea_review
    assert fea_review.is_fea("structural") and not fea_review.is_fea("internal_cfd") and not fea_review.is_fea("")


NOTE_FACE = {"id": "Face_7", "sig": {"area_m2": 2e-5, "centroid_m": [0.08, 0.03, 0.005]}}


def test_faces_picked_with_a_note_ride_the_marks_with_their_own_diagonal(monkeypatch):
    # NOTE-17: "0.2 mm elements here" with a face picked - the simplification must not remove that face first
    import meshpipeline.application.pipeline_run as pr
    from meshpipeline.application import face_pick
    notes = [{"text": "0.2 mm elements here", "faces": [NOTE_FACE]}]
    monkeypatch.setattr(face_pick, "noted_faces", lambda sid, n: ([NOTE_FACE], 0.3, 0) if sid == "s" and n == notes else 0)
    got = pr._with_noted_faces(dict(MARKS), notes, "s")
    # the marks' own diagonal untouched: each set is scaled by the one it was measured with
    assert got == {**MARKS, "noted": [NOTE_FACE], "noted_diag_m": 0.3}
    assert pr._with_noted_faces({}, notes, "s") == {"noted": [NOTE_FACE], "noted_diag_m": 0.3}


def test_a_noted_face_that_cannot_be_placed_refuses_the_simplification(monkeypatch, caplog):
    # a face asked to be meshed finely is never removed first: one that cannot be placed would leave its features
    # unprotected, so the attempt is told to refuse (`noted_lost`, read by simplify_step_file) - never run without it
    import meshpipeline.application.pipeline_run as pr
    from meshpipeline.application import face_pick
    notes = [{"text": "fine here", "faces": [NOTE_FACE]}]
    monkeypatch.setattr(face_pick, "noted_faces", lambda sid, n: ([], 0.0, 1))           # no longer on the part
    assert pr._with_noted_faces(dict(MARKS), notes, "s") == {**MARKS, "noted_lost": True}
    # one placed and one lost: the placed one rides along, and the attempt still refuses
    monkeypatch.setattr(face_pick, "noted_faces", lambda sid, n: ([NOTE_FACE], 0.3, 1))
    assert pr._with_noted_faces({}, notes, "s") == {"noted": [NOTE_FACE], "noted_diag_m": 0.3, "noted_lost": True}
    # none picked: the marks as they were
    monkeypatch.setattr(face_pick, "noted_faces", lambda sid, n: ([], 0.0, 0))
    assert pr._with_noted_faces(dict(MARKS), [{"text": "fine"}], "s") == MARKS
    # a face found on a map with no size to place it by protects nothing: lost, as one not found is
    monkeypatch.setattr(face_pick, "noted_faces", lambda sid, n: ([NOTE_FACE], 0.0, 0))
    assert pr._with_noted_faces(dict(MARKS), notes, "s") == {**MARKS, "noted_lost": True}

    def boom(sid, n):
        raise OSError("store")
    monkeypatch.setattr(face_pick, "noted_faces", boom)
    slept: list = []
    monkeypatch.setattr("time.sleep", slept.append)
    with caplog.at_level(logging.WARNING):
        # read again on each wait, then still unread: refused and said as unread - never as a face not found
        assert pr._with_noted_faces(dict(MARKS), notes, "s") == {**MARKS, "noted_lost": True, "noted_unread": True}
    assert slept == list(pr.SIMPLIFY_CHOICE_RETRY_S)
    assert "could not be read" in caplog.text and "not simplified" in caplog.text


def test_a_store_that_fails_once_still_places_the_noted_faces(monkeypatch):
    # a blip reading the face map must not cancel the simplification: read again, and the picks ride along
    import meshpipeline.application.pipeline_run as pr
    from meshpipeline.application import face_pick
    notes = [{"text": "fine here", "faces": [NOTE_FACE]}]
    calls: list = []

    def flaky(sid, n):
        calls.append(sid)
        if len(calls) == 1:
            raise OSError("store")
        return [NOTE_FACE], 0.3, 0
    monkeypatch.setattr(face_pick, "noted_faces", flaky)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert pr._with_noted_faces(dict(MARKS), notes, "s") == {**MARKS, "noted": [NOTE_FACE], "noted_diag_m": 0.3}
    assert len(calls) == 2


def test_the_noted_faces_are_added_after_every_gate_and_only_to_a_tick():
    import meshpipeline.application.pipeline_run as pr
    body = inspect.getsource(pr)
    gate = body.index('if initial_state["simplify_requested"] and not fea_review.is_fea(req.purpose):')
    added = body.index("_with_noted_faces, dict(initial_state", gate)
    # ...and only where the worker can simplify: one with the switch off declines the attempt as `off`
    assert 'if initial_state["simplify_requested"] and _simplify_on() and not req.user_dispute:' in body[gate + 100:added]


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


def test_the_run_start_read_is_strict_tried_again_and_said_when_it_never_reads(monkeypatch):
    # a store error at run start never reads as "not asked": read again, and still unread, the faces say so
    import asyncio

    import meshpipeline.application.geometry_confirmation as conf
    import meshpipeline.application.pipeline_run as pr
    monkeypatch.setattr(pr, "SIMPLIFY_CHOICE_RETRY_S", (0.0, 0.0, 0.0))
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    calls: list = []

    def flaky(sid, *, strict=False):
        calls.append(strict)
        if len(calls) < 3:
            raise OSError("store down")
        return True, {"held": [1]}
    monkeypatch.setattr(conf, "confirmed_simplify_choice", flaky)
    assert asyncio.run(pr._read_simplify_choice("s")) == (True, {"held": [1]}) and calls == [True, True, True]

    def down(sid, *, strict=False):
        raise OSError("store down")
    monkeypatch.setattr(conf, "confirmed_simplify_choice", down)
    assert asyncio.run(pr._read_simplify_choice("s")) == (False, {"choice_unread": True})
    # read but not a record (a partial write): the same bytes every time - said as unread at once, never read again
    calls.clear()

    def torn(sid, *, strict=False):
        calls.append(strict)
        import json
        raise json.JSONDecodeError("Expecting value", '{"simplify": tr', 15)
    monkeypatch.setattr(conf, "confirmed_simplify_choice", torn)
    assert asyncio.run(pr._read_simplify_choice("s")) == (False, {"choice_unread": True}) and calls == [True]
    # not UTF-8, or JSON that is no record: the same every time - said at once
    for torn_err in (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
                     conf.NotARecord("a list")):
        calls.clear()

        def again(sid, *, strict=False, err=torn_err):
            calls.append(strict)
            raise err
        monkeypatch.setattr(conf, "confirmed_simplify_choice", again)
        assert asyncio.run(pr._read_simplify_choice("s")) == (False, {"choice_unread": True}) and calls == [True]
    # any other ValueError (a store client's own) is a read that failed: read again
    calls.clear()

    def client(sid, *, strict=False):
        calls.append(strict)
        raise ValueError("a transient client error")
    monkeypatch.setattr(conf, "confirmed_simplify_choice", client)
    assert asyncio.run(pr._read_simplify_choice("s")) == (False, {"choice_unread": True}) and len(calls) == 4


def test_a_worker_with_simplification_off_reads_once_and_says_nothing_of_a_store_error(monkeypatch):
    # production has the feature off: a store error at run start must not show a card for an option never offered,
    # nor wait through the retries; a read that works still carries a tick, which declines as `off`
    import meshpipeline.application.geometry_confirmation as conf
    import meshpipeline.application.pipeline_run as pr
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)
    calls: list = []

    def down(sid, *, strict=False):
        calls.append(strict)
        raise OSError("store down")
    monkeypatch.setattr(conf, "confirmed_simplify_choice", down)
    assert asyncio.run(pr._read_simplify_choice("s")) == (False, {}) and calls == [True]
    monkeypatch.setattr(conf, "confirmed_simplify_choice", lambda sid, *, strict=False: (True, {"held": [1]}))
    assert asyncio.run(pr._read_simplify_choice("s")) == (True, {"held": [1]})


def test_a_dispute_reads_the_choice_once_and_says_nothing_of_a_store_error(monkeypatch):
    # a dispute never passes the simplify nodes: no retries held against its start, and no "could not be read" card -
    # "meshed as uploaded" would be false of a mesh it redelivers or rebuilds
    import meshpipeline.application.geometry_confirmation as conf
    import meshpipeline.application.pipeline_run as pr
    from meshpipeline.pipeline.simplify_result import section
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    calls: list = []

    def down(sid, *, strict=False):
        calls.append(strict)
        raise OSError("store down")
    monkeypatch.setattr(conf, "confirmed_simplify_choice", down)
    assert asyncio.run(pr._read_simplify_choice("s", dispute=True)) == (False, {}) and calls == [True]
    body = inspect.getsource(pr)
    assert "dispute=bool(req.user_dispute))" in body
    # and the card, should a dispute's state carry the flag, says nothing of it
    disputed = section({"simplify_requested": False, "simplify_faces": {"choice_unread": True},
                        "user_dispute": {"flags": [1]}})
    assert not disputed or disputed.get("outcome") != "choice_unread"


def test_a_choice_that_could_not_be_read_is_carried_only_on_an_fea_run(monkeypatch):
    # a flow or thermal run never simplifies and reads no choice at start: the unread key would only make a fleet from
    # before it refuse the run. An FEA run carries it (the worker reads the stored choice at start); a tick, always
    from types import SimpleNamespace

    import meshpipeline.application.dispatch_contract as dc
    from meshpipeline.agents.intake import approval as ap
    from meshpipeline.engines.fea_review import FEA_PURPOSE

    captured: dict = {}
    monkeypatch.setattr(dc, "build", lambda **f: captured.setdefault("f", f))
    ref = SimpleNamespace(to_payload=lambda: {})
    session = SimpleNamespace(llm_metadata=[], user_notes=None)
    unread = {"requested": False, "faces": {}, "unread": True}

    def built(purpose, simplify):
        captured.clear()
        snapshot = {"id": "a1", "payload": {"patches": [], "purpose": purpose}}
        ap._build_dispatch_payload(job_id="j", owner_id="u", session_id="s", session=session, snapshot=snapshot,
                                   source_ref=ref, interp_ref=ref, simplify=simplify)
        return captured["f"]
    assert "simplify" not in built("cfd_external", unread)
    assert built(FEA_PURPOSE, unread)["simplify"] == unread
    assert built("cfd_external", {"requested": True, "faces": {}})["simplify"] == {"requested": True, "faces": {}}
