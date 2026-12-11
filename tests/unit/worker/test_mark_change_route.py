"""VER-mark1/mark2/mark6: a change sent back with marks - each mark's own ask, on its own place, in a new run that
starts on the engine that delivered; marks that only ask for a look keep the second look, carrying each mark's ask."""
from __future__ import annotations

from tests.unit.worker.test_dispute_flow import _client, _no_model, _succeeded_job

from meshpipeline.contracts import user_notes as UN


def _post(client, parent, body):
    return client.post(f"/api/v1/simulation/{parent.id}/dispute", headers={"X-User-Id": "user-1"}, json=body)


def test_two_marks_with_two_asks_are_two_notes_on_a_change_run(monkeypatch):
    parent = _succeeded_job()
    client, dispatched, _ = _client(monkeypatch, parent)
    monkeypatch.setattr("meshpipeline.agents.intake.plan_reply._ask", _no_model)
    r = _post(client, parent, {"comment": "", "flags": [
        {"x": 0.01, "y": 0.0, "z": 0.0, "span": 0.02, "note": "make it coarser here", "normal": [0, 0, 1]},
        {"x": 0.05, "y": 0.0, "z": 0.0, "span": 0.02, "ask": "finer"}]})
    assert r.status_code == 202, r.text
    assert r.json()["kind"] == "change"
    assert "user_dispute" not in dispatched
    marks = [UN.mark_of(n) for n in dispatched["user_notes"] if UN.mark_of(n)]
    assert [m["ask"]["kind"] for m in marks] == ["coarser", "finer"]
    assert [m["ordinal"] for m in marks] == [1, 2]
    assert marks[0]["normal"] == [0.0, 0.0, 1.0] and marks[0]["center_m"] == [0.01, 0.0, 0.0]


def test_a_mark_that_only_doubts_keeps_the_second_look_with_its_ask(monkeypatch):
    parent = _succeeded_job()
    client, dispatched, _ = _client(monkeypatch, parent)
    r = _post(client, parent, {"comment": "", "flags": [{"x": 0.0, "y": 0.0, "z": 0.0, "note": "this looks bad"}]})
    assert r.status_code == 202, r.text
    assert r.json()["kind"] == "review"
    assert dispatched["user_dispute"]["asks"][0]["kind"] == "look"


def _reading():
    import json
    return json.dumps({"stated_unit": "none", "sizes": [], "counts": [], "layers": [], "local": [], "physics": [],
                       "element_kind": [], "limits": [], "other": [], "controls": [], "strictness": [],
                       "applies_to": {"whole": [], "lines": []}})


def test_end_to_end_flow_a_marks_look_reaches_the_result(monkeypatch, tmp_path):
    """Flow route, model stubbed: the dispute -> the run's notes -> the requirements -> the asks kept beside the case
    -> the step after the mesher (measured on the built cells) -> one row in the result."""
    from tests.unit.engines.test_mark_rework import _box

    from meshpipeline.application import mark_results as MRS
    from meshpipeline.engines import mark_rework as MRW
    from meshpipeline.engines import mesh_requirements as MR

    parent = _succeeded_job()
    client, dispatched, _ = _client(monkeypatch, parent)
    monkeypatch.setattr("meshpipeline.agents.intake.plan_reply._ask", _no_model)
    r = _post(client, parent, {"comment": "", "flags": [
        {"x": 1.5, "y": 1.5, "z": 1.5, "span": 2.0, "note": "the cells here are clumped, spread them out"}]})
    assert r.status_code == 202 and r.json()["kind"] == "change"
    notes = dispatched["user_notes"]
    # VER-any7, as the run does before a route reads its requirements (application/pipeline_run): "even" with no
    # delivered mesh to measure round the mark is made as better shapes there, the tool the flow route has
    from meshpipeline.application import mark_intent as MI
    assert MI.resolve(tmp_path, {"user_notes": notes}, route="flow") == 1
    req, _d, _n = MR.check(_reading(), "\n".join(n["text"] for n in notes), MR.FLOW)
    req = MR.bind_picks(req, notes, cells=True)
    _box(tmp_path)
    assert len(MRW.write_asks(tmp_path, notes, None, req)) == 1
    (tmp_path / "bashrc").write_text("")
    MRW.rework(tmp_path, bashrc=str(tmp_path / "bashrc"))
    rows = MRS.rows({"user_notes": UN.clean(notes), "openfoam_workspace": str(tmp_path)})
    assert len(rows) == 1 and rows[0]["asked"]["kind"] == "quality"    # (asked as "even": made as better shapes here)
    assert rows[0]["status"] in ("done", "partly", "not_done") and rows[0]["said"]
    assert rows[0]["measured"], "a quality ask is answered with the numbers at the mark"


def test_end_to_end_solid_a_finer_mark_is_a_size_on_its_faces(monkeypatch):
    """Solid and shell routes, model stubbed: the mark's finer ask becomes a place entry on its own faces, and the
    result row reads the run's own remark on that face."""
    from types import SimpleNamespace

    from meshpipeline.application import face_pick
    from meshpipeline.application import mark_results as MRS
    from meshpipeline.cad import face_map as FM
    from meshpipeline.engines import mesh_requirements as MR

    # the upload's face map, as the session keeps it: one face the mark picked
    fm = SimpleNamespace(names=["Face_7"])
    monkeypatch.setattr(face_pick, "current", lambda _sid: (fm, 1.0))
    monkeypatch.setattr(FM, "label", lambda _fm, k: "Face 7")
    monkeypatch.setattr(FM, "signature", lambda _fm, k, scale=1.0: {"area_m2": 1e-4})
    parent = _succeeded_job()
    client, dispatched, _ = _client(monkeypatch, parent)
    monkeypatch.setattr("meshpipeline.agents.intake.plan_reply._ask", _no_model)
    r = _post(client, parent, {"comment": "", "flags": [
        {"x": 0.0, "y": 0.0, "z": 0.0, "ask": "finer", "faces": [{"id": "Face_7", "label": "Face 7"}]}]})
    assert r.status_code == 202 and r.json()["kind"] == "change"
    notes = dispatched["user_notes"]
    assert [f["id"] for f in notes[0]["faces"]] == ["Face_7"]
    for route in ("solid", "shell"):
        req, _d, _n = MR.check(_reading(), "\n".join(n["text"] for n in notes), route)
        req = MR.bind_picks(req, notes, cells=False)
        e = next(x for x in req["local"] if x.get("mark") == 1)
        assert e["what"] == "finer" and "Face_7" in (e.get("faces") or [])
    rows = MRS.rows({"user_notes": UN.clean(notes)},
                    remarks=["You asked for finer elements at Face 7: the last mesh had about 4 mm there; this one has "
                             "about 2 mm."])
    assert rows[0]["status"] == "done" and "Face 7" in rows[0]["said"]


def test_a_picked_face_and_a_button_ride_with_the_mark(monkeypatch):
    parent = _succeeded_job()
    client, dispatched, _ = _client(monkeypatch, parent)
    monkeypatch.setattr("meshpipeline.agents.intake.plan_reply._ask", _no_model)
    r = _post(client, parent, {"comment": "", "flags": [
        {"x": 0.0, "y": 0.0, "z": 0.0, "ask": "size", "size_mm": 2.0, "faces": [{"id": "Face_3", "label": "Face 3"}]}]})
    assert r.status_code == 202, r.text
    m = next(UN.mark_of(n) for n in dispatched["user_notes"] if UN.mark_of(n))
    assert m["ask"]["kind"] == "size" and m["ask"]["size_mm"] == 2.0 and m["picked"] is True
