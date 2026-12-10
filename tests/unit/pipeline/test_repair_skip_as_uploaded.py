"""The per-run "Mesh my file as uploaded (skip CAD repair)" choice (`repair_goal: "off"`): the API
accepts and validates it, the run never repairs, and every place the run speaks says so plainly."""
from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from meshpipeline.api.v1.geometry import ConfirmIn
from meshpipeline.pipeline import repair_goal as rg
from meshpipeline.pipeline import repair_result, repair_words

SKIPPED = "Repair skipped at your request; meshing your file as uploaded"
OFF_STATE = {"job_id": "j-1", "repair_goal": {"goal": "off"}}


def test_the_wording_is_the_one_the_owner_asked_for():
    assert rg.SKIPPED_TEXT == SKIPPED


@pytest.mark.parametrize("goal", ["off", "meshing", "standalone", None])
def test_the_confirm_body_accepts_every_choice(goal):
    assert ConfirmIn(repair_goal=goal).repair_goal == goal


@pytest.mark.parametrize("junk", ["skip", "OFF", "none", True, 0])
def test_the_confirm_body_refuses_anything_else(junk):
    with pytest.raises(ValidationError):
        ConfirmIn(repair_goal=junk)


def test_the_confirm_body_defaults_to_repair_and_documents_skip_in_its_schema():
    assert ConfirmIn().repair_goal is None   # omitted: "meshing", today's run
    field = ConfirmIn.model_json_schema()["properties"]["repair_goal"]
    assert "as uploaded" in field["description"] and "off" in field["description"]


def test_a_skipped_run_never_reaches_the_repair_engine(monkeypatch):
    import meshpipeline.settings.cad_repair as rcfg
    from meshpipeline.pipeline import repair_attempt

    monkeypatch.setattr(rcfg, "CAD_REPAIR_ENABLED", True)

    def _boom(*_a, **_k):
        raise AssertionError("a run that skipped repair reached the repair engine")

    monkeypatch.setattr(repair_attempt, "_materialized", _boom, raising=False)
    # even with an inspection on the state, the backstop declines before anything is read
    out = asyncio.run(repair_attempt._attempt({**OFF_STATE, "repair_report": {"defects": [1]}}))
    record = out["repair_attempt"]
    assert record["attempted"] is False and record["outcome"] == rg.SKIPPED_OUTCOME
    assert record["reason"] == SKIPPED
    assert repair_words.repair_check_words(OFF_STATE, out) == SKIPPED


def test_the_admission_gate_says_and_records_the_skip_once(monkeypatch):
    from meshpipeline.pipeline import geometry_admission

    said: list[str] = []

    async def _open(_job):
        said.append("<open>")

    async def _say(_job, line):
        said.append(line)

    async def _admit(_state):
        return {"admitted": True}

    monkeypatch.setattr(repair_words, "aopen", _open)
    monkeypatch.setattr(repair_words, "asay", _say)
    monkeypatch.setattr(geometry_admission, "_admit", _admit)

    out = asyncio.run(geometry_admission.node_geometry_admission(dict(OFF_STATE)))
    assert said == ["<open>", SKIPPED]
    assert out["admitted"] is True
    assert out["repair_attempt"]["outcome"] == rg.SKIPPED_OUTCOME
    # a second pass through the gate (a resumed run) says nothing again
    said.clear()
    again = asyncio.run(geometry_admission.node_geometry_admission({**OFF_STATE, **out}))
    assert said == [] and again == {"admitted": True}
    # a normal run says nothing about skipping
    asyncio.run(geometry_admission.node_geometry_admission({"job_id": "j-2"}))
    assert said == []


def test_the_run_records_the_skip_in_its_repair_section_and_report():
    from meshpipeline.render.repair_report import key_rows

    sec = repair_result.section(OFF_STATE, choice=rg.choice_of(OFF_STATE))
    assert sec["choice"] == "off" and sec["ran"] is False
    assert sec["skipped_by_request"] is True and sec["summary"] == SKIPPED
    assert repair_result.summary_text(sec) == SKIPPED
    assert ("What you asked for", "Mesh my file as uploaded (skip CAD repair)") in key_rows(sec)
