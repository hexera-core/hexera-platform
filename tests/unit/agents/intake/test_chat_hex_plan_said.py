# Responsibility: Verify CHAT-F5 (dev, 11 Dec, session e1289dce, l_bracket, "FEA, static stress, hex mesh, 4 mm on the
# whole part"): the card said "Engine: hex mesh (bricks where the part sweeps)" and "Base size 4 mm: from you", and the
# chat's "what will the mesh be?" said "Second-order 10-node tetrahedral elements". Three ways the tetrahedra reached
# the model: the part check's own "a solid (tetrahedra)" for an FEA part, the notes' "Not applied: hex mesh" (no setting
# of the notes' reading matches it - the user's model does), and the turn before the first reading of the words is held
# (plan_kinds empty: the stage's tetrahedral plan said as the plan). Through the real plan-step writer.
# Boundaries: the model spec, the card read, the checklist's view and the stores stubbed; nothing calls a model.
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import card_read
from meshpipeline.application import model_spec as SPEC

TET = "10-node (quadratic) tetrahedra"
WORDS = "FEA, static stress, hex mesh, 4 mm on the whole part"
# the stage's record of the confirmed part check, as dev kept it for the bracket
CHECK = ("GEOMETRY CHECK (confirmed by the user): a solid part for structural analysis (FEA) (l bracket), input_kind "
         "solid-body: the part itself is meshed, with no fluid around it. One body. Clean check: The geometry is clean. "
         "Part size: 80 x 50 x 60 mm.")
# the checklist's view as dev held it: the costing with the typed 4 mm, and "hex mesh" matched to no setting of its own
VIEW = {"status": "done", "rows": [],
        "cost": {"after": {"elements": 18414, "plan": {"base_mm": 4.0, "element": TET, "from_you": ["sizes"],
                                                       "not_applied": ["hex mesh"]}}},
        "asks": [{"what": "global element size 4 mm", "quote": "4 mm on the whole part", "how": "set",
                  "field": "global", "mm": 4.0},
                 {"what": "hex mesh", "quote": "hex mesh", "how": "no_setting",
                  "why": "no mesh setting of ours matches it, so the mesh is built without it"}]}


@pytest.fixture
def stores(monkeypatch):
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application import fea_check
    monkeypatch.setattr(RW, "part_facts", lambda _sid: {"body_count": 1})
    monkeypatch.setattr(fea_check, "planned_sizes", lambda _sid, facts=None: {
        "coarsest_mm": 6.1, "elements": 9100, "element_order": 2})
    monkeypatch.setattr(PR, "cost_state", lambda _s, _v: PR.COST_CURRENT)
    monkeypatch.setattr(RW, "reader_question", lambda _sid: "")
    monkeypatch.setattr(RW, "parts_as_set", lambda _sid: None)       # one body: no per-part rows on dev
    monkeypatch.setattr(RW, "part_names", lambda _sid: {})
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: False)
    monkeypatch.setattr(PT, "fixed_reply", lambda _n, _v: "")
    monkeypatch.setattr(RW, "card_view", lambda _s: {"status": "ready", "rows": []})
    monkeypatch.setattr(SPEC, "plan_sizes", lambda _s: {})


def _session():
    return SimpleNamespace(id="s-f5", user_notes=[], intake_gate={}, job_id=None,
                           messages=[{"role": "user", "content": WORDS}, {"role": "assistant", "content": CHECK},
                                     {"role": "user", "content": "what will the mesh be?"}])


def _note(session) -> dict:
    sent = []

    async def ask(messages, *, job_id="", user_id=""):
        sent.append(messages)
        return "ok"
    asyncio.run(PR.say(session, words="what will the mesh be?", did=[RW.item("what will the mesh be?", RW.NOTHING)],
                       plain="x", owner_id="u", where="plan_question", view=VIEW, ask_fn=ask))
    return json.loads(sent[0][-1]["content"].split("\n", 1)[1])


def test_a_hex_model_is_told_as_bricks_with_hex_mesh_applied_and_the_part_a_solid_of_the_plans_elements(stores,
                                                                                                       monkeypatch):
    monkeypatch.setattr(SPEC, "plan_kinds", lambda _s: ["solid_hex"])
    note = _note(_session())
    plan = note["plan"]
    assert plan["engine"] == SPEC.PLAN_HEX_ENGINE and plan["element"] == SPEC.PLAN_HEX_ELEMENTS
    assert plan["size_mm"] == 4.0
    # "hex mesh" is applied - by the user's model - never "not matched by any setting"
    assert "not_matched_by_any_setting" not in plan
    assert plan["applied_by_your_model"]["quotes"] == ["hex mesh"] and "ARE applied" in plan[
        "applied_by_your_model"]["what_this_is"]
    # the part check's "a solid (tetrahedra)" is not told beside a plan of bricks
    assert note["part"]["part_check"]["meshed_as"] == RW.ONE_SOLID
    outside = json.dumps({k: v for k, v in note.items() if k != "plan"})
    assert "(tetrahedra)" not in outside
    assert TET not in json.dumps({k: v for k, v in plan.items() if k != "tetrahedral_costing_not_this_plan"})


def test_before_the_first_reading_is_held_no_element_is_said_as_the_plan(stores, monkeypatch):
    monkeypatch.setattr(SPEC, "plan_kinds", lambda _s: [])
    monkeypatch.setattr(card_read, "first_read_pending", lambda _s: True)
    note = _note(_session())
    plan = note["plan"]
    assert plan["engine_and_elements"] == RW.ENGINE_BEING_READ
    assert "element" not in plan and "elements" not in plan
    assert plan["tetrahedral_costing_not_this_plan"]["element"] == TET
    assert note["part"]["part_check"]["meshed_as"] == RW.ONE_SOLID
    assert "being read" in RW.model_engine_block({"reading": True})


def test_a_tetrahedral_part_keeps_its_words(stores, monkeypatch):
    monkeypatch.setattr(SPEC, "plan_kinds", lambda _s: [])
    monkeypatch.setattr(card_read, "first_read_pending", lambda _s: False)
    assert RW.model_plan(SimpleNamespace(id="s-f5", messages=[], user_notes=[]), VIEW) == {}
    told = RW.one_story({"part": {"part_check": {"meshed_as": "a solid (tetrahedra)"}},
                         "plan": {"element": TET, "planned": "x"}})
    assert told["part"]["part_check"]["meshed_as"] == "a solid (tetrahedra)"
    plan = {"size_mm": 5.0, "element": TET, "not_matched_by_any_setting": ["hex mesh"], "planned": "x"}
    assert RW.with_model_engine(plan, {}) == plan
    # a shell-and-solid model takes the shell words, leaves another unmatched quote standing
    mix = RW.with_model_engine({"element": TET, "not_matched_by_any_setting": ["mid-surface shell", "curvy"]},
                               {"kinds": ["shell", "solid"]})
    assert mix["applied_by_your_model"]["quotes"] == ["mid-surface shell"]
    assert mix["not_matched_by_any_setting"] == ["curvy"]
