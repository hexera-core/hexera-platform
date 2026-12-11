# Responsibility: Verify NOTE-spec16 on the founder's conversation of 10 Dec (FEA, one curved face picked): "finer"
# with no number is a whole ask, so the model-spec panel's one question never asks for a size or a count, never names
# or asks to click a face the user picked, is never made of words sent with a click, and nothing is asked once Proceed
# was pressed. A place the words name and nobody clicked is still asked about, once.
# Boundaries: pure - the model, the store, the route and the measured facts are stood in for.
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import brief_reader as BR
from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.application import model_spec as SPEC
from meshpipeline.contracts import model_spec as MS

FACTS = {"bodies": [{"id": "Part_1", "name": "", "size_mm": [120.0, 80.0, 60.0]}], "neighbours": [], "up": "z"}
FACE = {"id": "Face_44", "label": "Face 44 · curved 60 × 60 mm"}
STEEL = "this is steel, I want the mesh to be like 200k cells"
FINER = "make this face finer then whats around it"
DECIDE = "idk u decide, js make it finer"
ITEMS = [{"text": STEEL}, {"text": FINER, "faces": [FACE]}, {"text": DECIDE, "faces": [FACE]}]


def _row(kind, ids, point, quote, *, status="applied", name=""):
    return {"about": {"kind": kind, "ids": list(ids), "name": name}, "point": point, "weight": "stated",
            "quote": quote, "source": 0, "status": status, "why": "", "set": []}


def _read(items, answer):
    async def ask(messages):
        return json.dumps(answer)
    return R.read_sync(items, FACTS, ask_fn=ask)


@pytest.mark.parametrize("question", [
    "Please click Face 44 and specify its target element size, plus the global size for roughly 200k cells.",
    "Please click Face 44 and provide its target mesh size.",
    "What element size do you want on the curved face?",
])
def test_the_founders_face_ask_is_never_a_size_question(question):
    answer = {"rows": [_row("model", [], "Steel", "this is steel", status="noted"),
                       _row("model", [], "About 200k elements", "I want the mesh to be like 200k cells"),
                       # the model did not find the picked face among its ids: the click placed it
                       _row("face", [], "Finer on the picked face", "make this face finer", name="this face"),
                       _row("face", [], "Finer, size left to us", "js make it finer", name="it")],
              "question": question}
    spec = _read(ITEMS, answer)
    assert spec["question"] == ""


def test_a_place_nobody_clicked_is_still_asked_once_by_where_it_is():
    answer = {"rows": [_row("part", [], "Rib 3 mm", "the rib at 3 mm", name="rib")],
              "question": "Which part is the rib? Click it on the model."}
    spec = _read([{"text": "mesh the rib at 3 mm"}], answer)
    assert spec["question"] == "Which part is the rib? Click it on the model."
    # a question for a number about it is not asked; the plain click question stands in
    answer["question"] = "What size should the rib be, and which part is it?"
    spec = _read([{"text": "mesh the rib at 3 mm"}], answer)
    assert spec["question"] == "Which part is “rib”? Click it on the model."


def test_the_kept_question_rules():
    unplaced = [{"about": {"kind": "part", "ids": [], "name": "rib"}}]
    assert BR.question_kept("Which part is “the 5 mm rib”? Click it.", unplaced, [{"text": "x"}]) != ""
    assert BR.question_kept("Click Face 44 and tell me the size.", unplaced, ITEMS) == ""
    assert BR.question_kept("Which part is the rib? Is it near Face 44?", unplaced, ITEMS) == ""
    assert BR.question_kept("Which part is the rib?", [], ITEMS) == ""                 # nothing unplaced: no question
    picked = [{"text": "x", "faces": [{"id": "Part_2_Face_7", "label": ""}]}]
    assert BR.question_kept("Did you mean Face 7?", unplaced, picked) == ""


@pytest.fixture
def kept(monkeypatch):
    box: dict = {"record": {}}
    monkeypatch.setattr(SPEC, "load", lambda sid: dict(box["record"]))
    monkeypatch.setattr(SPEC, "save", lambda sid, rec: box.__setitem__("record", dict(rec)))
    monkeypatch.setattr(SPEC, "_route", lambda session, check: SPEC.ROUTE_FEA)
    monkeypatch.setattr(SPEC, "_facts", lambda sid: FACTS)
    from meshpipeline.application import geometry_check
    monkeypatch.setattr(geometry_check, "read_check", lambda sid: {})

    def reader(words, facts, **kw):
        spec = MS.empty()
        spec["question"] = "Which part is “rib”? Click it on the model."
        return spec

    monkeypatch.setattr(R, "read_sync", reader)
    return box


def _session(gate=None, job_id=None, text="mesh the rib at 3 mm"):
    return SimpleNamespace(id="5e55-0044", owner_id="u1", user_notes=[], job_id=job_id, intake_gate=gate or {},
                           messages=[{"role": "user", "content": text}])


def test_before_proceed_the_question_is_asked(kept):
    gate = {"approval": {"status": "awaiting_confirmation"}}
    assert SPEC.read_now(_session(gate)).get("ask") == "Which part is “rib”? Click it on the model."


@pytest.mark.parametrize("gate,job_id,marked", [
    ({"approval": {"status": "approved"}}, None, False),
    ({"approval": {"status": "dispatched"}}, None, False),
    ({}, "job-1", False),
    ({}, None, True),                                   # the words were marked for the run at Proceed
])
def test_nothing_is_asked_after_proceed(kept, gate, job_id, marked):
    if marked:
        kept["record"] = {"for_run": {"key": "k", "words": [{"text": "mesh the rib at 3 mm"}]}}
    got = SPEC.read_now(_session(gate, job_id))
    assert "ask" not in got
