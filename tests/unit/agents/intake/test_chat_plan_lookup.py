# Responsibility: Verify CHAT-llm13's lookup at the plan step: before any run, look_up_mesh answers from the check's plan
# for the next run at the place asked - a face, a body by the name the user sees, a point, a kind of place (the
# thinnest wall, the holes), or nothing (the thinnest walls and tightest round places) - with the planned size and the
# plan's own count there, said as planned; the plan-step writer's model may call it (its tool loop) and its words alone
# are the reply; the intake loop's look_up_mesh answers the same before a run.
# Boundaries: the model, the stores and the face map stubbed; the plan's own sizing is engines/fea_plan's tests.
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import mesh_lookup as ML

PLAN = {"base_size_m": 0.004, "zones": [
    {"id": "W3", "kind": "wall", "faces": ["Face_3", "Face_5"], "size_m": 0.0006, "thickness_m": 0.0012,
     "rule": "PLAN-fea-3", "why": "at least 2 elements through the wall"},
    {"id": "H13", "kind": "hole", "faces": ["Face_13"], "size_m": 0.0008, "radius_m": 0.00225, "rule": "PLAN-fea-4"},
    {"id": "P2", "kind": "part", "faces": ["Part_2_Face_1", "Part_2_Face_4"], "size_m": 0.003}]}


def test_the_plan_is_read_at_a_wall_a_hole_a_body_a_point_and_overall():
    wall = ML.planned_look(PLAN, {"kind": "thinnest wall"})["by_kind"]["places"][0]
    assert wall["faces"] == ["Face_3", "Face_5"] and wall["planned_size_mm"] == 0.6
    assert wall["wall_mm"] == 1.2 and wall["planned_through_wall"] == 2.0 and wall["needed"] == 2.0
    hole = ML.planned_look(PLAN, {"faces": ["Face_13"]})
    assert hole["at_faces"]["Face_13"]["planned_size_mm"] == 0.8
    # CHAT-N5: the zone that sets the face's size carries its count; every zone's counts only when asked
    assert hole["at_faces"]["Face_13"]["set_by"]["planned_per_quarter_turn"] == round(1.5707963 * 2.25 / 0.8, 2)
    assert "counts_there" not in hole
    every = ML.planned_look(PLAN, {"faces": ["Face_13"], "all_zones": True})
    assert every["counts_there"][0]["planned_per_quarter_turn"] == round(1.5707963 * 2.25 / 0.8, 2)
    body = ML.planned_look(PLAN, {"body": "Clamp"}, names={"Part_2": "Clamp"})
    assert body["at_faces"]["Part_2"]["planned_size_mm"] == 3.0
    at = ML.planned_look(PLAN, {"point_mm": [1, 2, 3]}, face_at_mm=lambda p: "Face_13" if p == [1, 2, 3] else None)
    assert at["at_point"] == {"face": "Face_13"} and at["at_faces"]["Face_13"]["planned_size_mm"] == 0.8
    seen = ML.planned_look(PLAN, {})
    assert seen["planned_base_size_mm"] == 4.0 and seen["overview"]["finest_planned_size_mm"] == 0.6
    assert seen["overview"]["thinnest_walls"][0]["planned_through_wall"] == 2.0
    assert "PLANNED" in seen["what_this_is"]
    elsewhere = ML.planned_look(PLAN, {"faces": ["Face_40"]})["at_faces"]["Face_40"]
    assert elsewhere["planned_size_mm"] == 4.0 and "overall" in elsewhere["planned_from"]
    assert ML.planned_look({}, {"kind": "hole"}) == {"not_held": ML.NO_PLAN}
    assert "not_held" in ML.planned_look(PLAN, {"kind": "notch"})["by_kind"]


@pytest.fixture
def plan_step(monkeypatch):
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application import fea_check
    monkeypatch.setattr(RW, "part_facts", lambda _sid: {"body_count": 1})
    monkeypatch.setattr(fea_check, "planned_sizes", lambda _sid, facts=None: {"coarsest_mm": 4.0})
    monkeypatch.setattr(PR, "cost_state", lambda _s, _v: PR.COST_CURRENT)
    monkeypatch.setattr(RW, "reader_question", lambda _sid: "")
    monkeypatch.setattr(RW, "parts_as_set", lambda _sid: None)
    monkeypatch.setattr(RW, "part_names", lambda _sid: {})
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: False)
    monkeypatch.setattr(RW, "model_plan", lambda _s, _v=None: {})
    monkeypatch.setattr(PT, "fixed_reply", lambda _n, _v: "")
    monkeypatch.setattr(RW, "card_view", lambda _s: {"status": "ready", "rows": []})
    monkeypatch.setattr(ML, "kept_plan", lambda _sid: dict(PLAN))


def _round(script, seen):
    from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest

    async def one(messages, *, tools, job_id, user_id):
        seen.append({"messages": list(messages), "tools": [t["function"]["name"] for t in tools or ()]})
        step = script[len(seen) - 1]
        if isinstance(step, dict):
            return ModelRoundResult(tool_calls=(ToolCallRequest(id=f"c{len(seen)}", name="look_up_mesh",
                                                                arguments=json.dumps(step)),),
                                    assistant_text="", finish_reason="tool_calls")
        return ModelRoundResult(tool_calls=(), assistant_text=step, finish_reason="stop")
    return one


def test_the_plan_step_writer_looks_up_the_thinnest_wall_and_answers_in_its_own_words(plan_step, monkeypatch):
    seen = []
    monkeypatch.setattr(RW, "_round", _round([{"kind": "wall"}, "Planned: 0.6 mm there, 2 elements through it."],
                                             seen))
    session = SimpleNamespace(id="s-1", messages=[{"role": "user", "content": "how many through the thinnest wall?"}],
                              user_notes=[], intake_gate={}, job_id=None)
    said = asyncio.run(PR.say(session, words="how many through the thinnest wall?",
                              did=[RW.item("how many through the thinnest wall?", RW.NOTHING)], plain="x",
                              owner_id="u", where="plan_question"))
    assert said["text"] == "Planned: 0.6 mm there, 2 elements through it." and said["source"] == "model"
    assert seen[0]["tools"] == ["look_up_mesh"]
    answer = json.loads(seen[1]["messages"][-1]["content"])
    assert seen[1]["messages"][-1]["role"] == "tool" and seen[1]["messages"][-2]["tool_calls"][0]["id"] == "c1"
    place = answer["by_kind"]["places"][0]
    assert place["planned_through_wall"] == 2.0 and place["faces"] == ["Face_3", "Face_5"]


def test_the_lookups_one_reply_may_make_are_bounded(plan_step, monkeypatch):
    seen = []
    monkeypatch.setattr(RW, "_round", _round([{"faces": ["Face_13"]}] * RW.MAX_LOOKUPS + ["From what I have."], seen))
    ask = RW.asker_with_lookup(lambda a: ML.plan_step_look("s-1", a))
    assert asyncio.run(ask([{"role": "user", "content": "x"}])) == "From what I have."
    assert len(seen) == RW.MAX_LOOKUPS + 1 and seen[-1]["tools"] == []


def test_the_intake_loops_lookup_before_a_run_reads_the_plan(monkeypatch):
    from meshpipeline.agents.intake.executor import IntakeExecutionState, IntakeToolExecutor
    monkeypatch.setattr(ML, "kept_plan", lambda _sid: dict(PLAN))
    ex = IntakeToolExecutor.__new__(IntakeToolExecutor)
    ex.state = IntakeExecutionState(session_id="s-1")
    ex._job_id = "j"
    got = asyncio.run(ex._do_look_up_mesh({"kind": "hole"}))
    body = json.loads(got.content)
    assert got.accepted and body["by_kind"]["places"][0]["faces"] == ["Face_13"]
    assert "PLANNED" in body["what_this_is"]
