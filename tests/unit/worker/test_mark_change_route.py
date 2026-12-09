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


def test_a_picked_face_and_a_button_ride_with_the_mark(monkeypatch):
    parent = _succeeded_job()
    client, dispatched, _ = _client(monkeypatch, parent)
    monkeypatch.setattr("meshpipeline.agents.intake.plan_reply._ask", _no_model)
    r = _post(client, parent, {"comment": "", "flags": [
        {"x": 0.0, "y": 0.0, "z": 0.0, "ask": "size", "size_mm": 2.0, "faces": [{"id": "Face_3", "label": "Face 3"}]}]})
    assert r.status_code == 202, r.text
    m = next(UN.mark_of(n) for n in dispatched["user_notes"] if UN.mark_of(n))
    assert m["ask"]["kind"] == "size" and m["ask"]["size_mm"] == 2.0 and m["picked"] is True
