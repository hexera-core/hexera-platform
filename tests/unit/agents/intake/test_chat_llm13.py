# Responsibility: Verify CHAT-llm13 stage 1 with a stubbed model: a face or body picked on a message after delivery
# puts that place's measured numbers (the delivered mesh's place index) into what the chat model reads that turn,
# verbatim; with no pick it reads the thinnest walls and worst faces place by place; a pick the index does not hold is
# said as not held with the nearest face it holds; and before a run a pick gets the PLANNED size there, marked as
# planned, from the check's plan and the card's rows - at the plan step's own reply writer.
# Boundaries: hand-made indexes and stubbed stores; the index itself is tests/unit/engines/test_place_index.py's.
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import mesh_lookup as ML
from meshpipeline.application import run_context as RC

Q = {"scaled_jacobian": {"label": "scaled Jacobian", "worst": 0.21, "typical": 0.66, "limit": 0.01, "low": True,
                         "past_limit": 0},
     "aspect_ratio": {"label": "aspect ratio", "worst": 4.2, "typical": 1.5, "limit": 20.0, "low": False,
                      "past_limit": 0}}
INDEX = {"version": 1, "rule": "CHAT-llm13", "unit": "mm", "elements": 105041, "base_mm": 4.0,
         "through_wall": {"min": 0.86, "needed": 2, "walls": 98},
         "faces": {
             "Face_1": {"tris": 231, "edge_mm": [1.27, 2.36, 2.96], "behind": 231, "behind_mm": [1.27, 2.44, 3.51],
                        "quality": Q, "centre_mm": [-6.8, 26.3, 13.3], "next_to": {"Face_2": 1.9},
                        "box_mm": [[-20.0, 13.0, 4.0], [5.0, 35.0, 23.0]],
                        "planned": [{"kind": "wall", "size_mm": 2.5, "rule": "PLAN-fea-3"}],
                        "wall_mm": 1.93, "through_wall": 0.82},
             "Face_2": {"tris": 80, "edge_mm": [1.1, 1.9, 2.2], "quality": Q, "radius_mm": 2.25,
                        "box_mm": [[0.0, 0.0, 0.0], [4.5, 4.5, 6.0]], "centre_mm": [2.25, 2.25, 3.0],
                        "planned": [{"kind": "hole", "size_mm": 1.0, "rule": "PLAN-fea-4"}],
                        "per_quarter_turn": 1.86, "elements_around": 7.4, "next_to": {"Face_1": 2.36},
                        "thin_spots": [{"at_mm": [1.0, 2.0, 3.0], "thickness_mm": 1.6, "size_mm": 1.86,
                                        "through_wall": 0.86}]},
             "Part_6_Face_6": {"tris": 40, "edge_mm": [4.0, 5.0, 6.0], "quality": Q},
             "Part_6_Face_7": {"tris": 60, "edge_mm": [4.5, 5.5, 7.0], "quality": {
                 "scaled_jacobian": {**Q["scaled_jacobian"], "worst": 0.05, "past_limit": 0}}},
         }}
# the viewer payload as application/viewer_payload stores it: the engine hook's response is its `surface`
VIEWER = {"engine": "gmsh", "surface": {"kind": "stl", "mesh_units": "m", "place_index": INDEX},
          "quality": {"cell_count": 105041}}


def _reader(viewer):
    async def read(_job):
        return SimpleNamespace(status=SimpleNamespace(value="succeeded"), final_result={}, completed_at=None,
                               updated_at="2026-12-11T10:00:00"), viewer
    return read


def _chip(i, label=""):
    return {"id": i, "label": label or i.replace("_", " ")}


# after delivery: case (a) a flange face's size, case (b) a hole's quality and count round it

def test_a_picked_face_brings_its_own_numbers_verbatim():
    got = asyncio.run(RC.for_chat("job-1", reader=_reader(VIEWER), picked=[_chip("Face_1", "Face 1 · flat 20 mm")]))
    at = got["at_the_place_they_picked"]
    assert at["faces"]["Face_1"]["edge_mm"] == [1.27, 2.36, 2.96]          # the index's numbers, nothing re-rounded
    assert at["faces"]["Face_1"]["label"] == "Face 1 · flat 20 mm"
    assert at["faces"]["Face_1"]["quality"] == Q and at["what_this_is"] == ML.BUILT_NOTE
    assert "edge_mm" in at["means"]
    # the chat's system text carries it (agents/intake/agent.py: the delivered-mesh block on every turn after a run)
    text = RC.block_text(got)
    assert '"edge_mm": [1.27, 2.36, 2.96]' in text


def test_a_hole_brings_worst_and_typical_quality_with_the_limit_and_the_count_round_it():
    at = asyncio.run(RC.for_chat("job-1", reader=_reader(VIEWER), picked=[_chip("Face_2")]))["at_the_place_they_picked"]
    h = at["faces"]["Face_2"]
    assert h["quality"]["scaled_jacobian"] == {"label": "scaled Jacobian", "worst": 0.21, "typical": 0.66,
                                               "limit": 0.01, "low": True, "past_limit": 0}
    assert (h["per_quarter_turn"], h["elements_around"], h["radius_mm"]) == (1.86, 7.4, 2.25)


# case (c): no pick - the thinnest walls, where they are, and the result's own whole-mesh figure

def test_with_no_pick_the_thinnest_walls_and_worst_faces_are_there_place_by_place():
    got = asyncio.run(RC.for_chat("job-1", reader=_reader(VIEWER)))
    assert "at_the_place_they_picked" not in got
    seen = got["place_by_place"]
    first = seen["thinnest_walls"][0]
    assert (first["through_wall"], first["face"], first["at_mm"]) == (0.82, "Face_1", [-6.8, 26.3, 13.3])
    assert seen["thinnest_walls"][1]["through_wall"] == 0.86 and seen["thinnest_walls"][1]["at_mm"] == [1.0, 2.0, 3.0]
    # the result's whole-mesh figure carries its place in the same row, the face named (dev, 61b1cb74)
    assert seen["through_wall_whole_mesh"] == {"min": 0.86, "needed": 2, "walls": 98, "where": "a thin spot on Face_2",
                                               "face": "Face_2", "wall_mm": 1.6, "size_mm": 1.86,
                                               "at_mm": [1.0, 2.0, 3.0]}
    assert seen["worst_faces_by_measure"]["scaled_jacobian"][0] == {"face": "Part_6_Face_7", "worst": 0.05,
                                                                    "typical": 0.66, "limit": 0.01, "past_limit": 0}


# case (d) in stage 1 terms: a body picked is its faces together; two picks are each their own

def test_a_body_is_its_faces_together_and_two_picks_are_each_their_own():
    at = ML.built_at(INDEX, [_chip("Part_6", "Block")])
    body = at["bodies"]["Part_6"]
    assert (body["faces"], body["tris"], body["edge_mm_range"]) == (2, 100, [4.0, 7.0])
    assert body["worst_quality"]["scaled_jacobian"]["worst"] == 0.05 and body["label"] == "Block"
    two = ML.built_at(INDEX, [_chip("Face_1"), _chip("Part_6_Face_6")])
    assert two["faces"]["Face_1"]["edge_mm"][1] == 2.36 and two["faces"]["Part_6_Face_6"]["edge_mm"][1] == 5.0
    assert two["picked_faces_together"]["faces"] == 2


# truth: a place the index does not hold is said so, with the nearest it holds - never a guess

def test_a_pick_the_index_does_not_hold_is_said_with_the_nearest_it_holds():
    at = ML.built_at(INDEX, [_chip("Part_6_Face_9")])
    (miss,) = at["not_held"]
    assert miss["why"] == ML.NOT_HELD and miss["nearest_held"] == "Part_6_Face_7"
    assert miss["nearest_numbers"]["edge_mm"] == [4.5, 5.5, 7.0]
    # a run whose mesh carries no index: the pick is said as not held
    old = asyncio.run(RC.for_chat("job-1", reader=_reader({"kind": "stl"}), picked=[_chip("Face_1")]))
    assert old["at_the_place_they_picked"] == {"not_held": RC.NO_INDEX,
                                               "picked": [{"face": "Face_1", "label": "Face 1"}]}


def test_a_lookup_is_a_dictionary_read_on_a_big_index():
    big = {"faces": {f"Face_{i}": {"tris": 2000, "edge_mm": [1.0, 2.0, 3.0], "quality": Q, "through_wall": 2.0 + i}
                     for i in range(1, 6001)}}
    t0 = time.perf_counter()
    for _ in range(20):
        ML.built_at(big, [_chip("Face_4000"), _chip("Face_17")])
    assert (time.perf_counter() - t0) / 20 < 0.05
    t0 = time.perf_counter()
    ML.overview(big)
    assert time.perf_counter() - t0 < 2.0


# case (g): before a run - the planned size at the pick, said as planned

PLAN = {"base_size_m": 0.004, "zones": [
    {"id": "W11", "kind": "wall", "faces": ["Face_11"], "size_m": 0.001, "rule": "PLAN-fea-3",
     "why": "a 2 mm wall under Face_11: 2 elements through it"}]}
ROW = {"target": {"kind": "face", "ids": ["Face_12"], "name": "Face 12"}, "what": "0.5 mm elements",
       "status": "applied", "quote": "0.5 mm here"}


def test_planned_sizes_at_picked_faces_are_marked_planned_with_the_rule_and_the_users_requirement():
    got = ML.planned_at(PLAN, [_chip("Face_11"), _chip("Face_12"), _chip("Face_13")], [ROW])
    assert got["what_this_is"] == ML.PLANNED_NOTE and "never as built" in got["what_this_is"]
    f11, f12, f13 = (got["faces"][k] for k in ("Face_11", "Face_12", "Face_13"))
    assert f11["planned_size_mm"] == 1.0 and f11["set_by"]["rule"] == "PLAN-fea-3"     # CHAT-N5: what sets it, once
    assert f12["planned_size_mm"] == 4.0 and "overall" in f12["planned_from"]
    assert f12["your_requirements_here"] == [{"what": "0.5 mm elements", "status": "applied"}]
    assert f13["planned_size_mm"] == 4.0


@pytest.fixture
def plan_question(monkeypatch):
    """The plan step's reply with the stores stubbed: the card holds ROW, the check kept PLAN."""
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application import fea_check
    monkeypatch.setattr(RW, "part_facts", lambda _sid: {"body_count": 1})
    monkeypatch.setattr(fea_check, "planned_sizes", lambda _sid, facts=None: {"coarsest_mm": 4.0})
    monkeypatch.setattr(PR, "cost_state", lambda _s, _v: PR.COST_CURRENT)
    monkeypatch.setattr(RW, "reader_question", lambda _sid: "")
    monkeypatch.setattr(RW, "parts_as_set", lambda _sid: None)
    monkeypatch.setattr(RW, "part_names", lambda _sid: {})
    monkeypatch.setattr(RW, "_has_pictures", lambda _sid: False)
    monkeypatch.setattr(PT, "fixed_reply", lambda _n, _v: "")
    monkeypatch.setattr(RW, "card_view", lambda _s: {"status": "ready", "rows": [ROW]})
    monkeypatch.setattr(ML, "kept_plan", lambda _sid: dict(PLAN))
    seen = {}

    async def delivered(job_id, *, reader=None):
        seen["job"] = job_id
        return INDEX if job_id else None
    monkeypatch.setattr(ML, "delivered_index", delivered)

    def run(words, faces, *, job_id=None):
        sent = []

        async def ask(messages, *, job_id="", user_id=""):
            sent.append(messages)
            return "ok"
        session = SimpleNamespace(id="s-1", messages=[{"role": "user", "content": words, "faces": faces}],
                                  user_notes=[], intake_gate={}, job_id=job_id)
        asyncio.run(PR.say(session, words=words, did=[RW.item(words, RW.NOTHING)], plain="x", owner_id="u",
                           where="plan_question", faces=faces, ask_fn=ask))
        return json.loads(sent[0][-1]["content"].split("\n", 1)[1]), seen
    return run


def test_before_a_run_the_reply_reads_the_planned_size_at_the_pick_as_planned(plan_question):
    note, seen = plan_question("what will the size be here?", [_chip("Face_11", "Face 11 · flat 30 mm")])
    here = note["facts"]["at_the_faces_they_picked"]
    assert "in_the_mesh_delivered_last" not in here and "job" not in seen
    planned = here["planned_for_the_next_run"]
    assert planned["what_this_is"] == ML.PLANNED_NOTE
    assert planned["faces"]["Face_11"]["planned_size_mm"] == 1.0
    assert planned["faces"]["Face_11"]["label"] == "Face 11 · flat 30 mm"


def test_at_the_plan_step_after_a_run_the_pick_reads_both_planned_and_delivered(plan_question):
    note, seen = plan_question("what's the size here now and next run?", [_chip("Face_1")], job_id="job-9")
    here = note["facts"]["at_the_faces_they_picked"]
    assert seen["job"] == "job-9"
    assert here["in_the_mesh_delivered_last"]["faces"]["Face_1"]["edge_mm"] == [1.27, 2.36, 2.96]
    assert here["planned_for_the_next_run"]["faces"]["Face_1"]["planned_size_mm"] == 4.0


def test_no_pick_no_lookup(plan_question):
    note, seen = plan_question("what will the size be?", [])
    assert "at_the_faces_they_picked" not in (note.get("facts") or {}) and not seen


# the after-run chat itself (agents/intake/agent.py): the pick on the newest message reaches the model's system text,
# and the model's number for the place comes back as it wrote it

def test_the_after_run_turn_hands_the_picked_place_to_the_model_and_keeps_its_number(monkeypatch):
    import uuid

    import meshpipeline.adapters.model_inference.router as llm_router
    import meshpipeline.agents.intake.agent as intake
    from meshpipeline.contracts.model_inference import ModelRoundResult
    said = "Face 1 is meshed at about 2.36 mm (median edge, 1.27 to 2.96 mm); worst scaled Jacobian there is 0.21."
    seen: list = []

    async def _call(**kw):
        seen.append(kw["messages"][0]["content"])
        return ModelRoundResult(tool_calls=(), assistant_text=said, finish_reason="stop")
    monkeypatch.setattr(llm_router, "call_intake_model", _call)
    monkeypatch.setattr(RC, "_read", _reader(VIEWER))
    sid = str(uuid.uuid4())
    state = {"job_id": sid, "session_id": sid, "user_id": "alice", "request_txt": "", "engine": "gmsh",
             "purpose": "structural", "input_kind": "solid-body", "dimensionality": "3D", "engine_params": {},
             "intake_patches": [], "requested_mesh_fidelity": None, "intake_gate": {},
             "previous_run": {"job_id": str(uuid.uuid4()), "status": "succeeded", "cells": 105041,
                              "purpose": "structural"},
             "messages": [{"role": "user", "content": "This is for FEA, static stress."},
                          {"role": "assistant", "content": "Your mesh is ready."},
                          {"role": "user", "content": "yo what's the size here",
                           "faces": [_chip("Face_1", "Face 1 · flat 20 mm")]}]}
    out = asyncio.run(intake.node_intake(state))
    system = seen[-1]
    assert '"at_the_place_they_picked"' in system and '"edge_mm": [1.27, 2.36, 2.96]' in system
    assert out["messages"][-1]["content"] == said


def _after_run_system(monkeypatch, viewer, last_user: dict) -> str:
    """The intake loop's system text on an after-run turn whose newest message is `last_user` (the real node)."""
    import uuid

    import meshpipeline.adapters.model_inference.router as llm_router
    import meshpipeline.agents.intake.agent as intake
    from meshpipeline.contracts.model_inference import ModelRoundResult
    seen: list = []

    async def _call(**kw):
        seen.append(kw["messages"][0]["content"])
        return ModelRoundResult(tool_calls=(), assistant_text="ok", finish_reason="stop")
    monkeypatch.setattr(llm_router, "call_intake_model", _call)
    monkeypatch.setattr(RC, "_read", _reader(viewer))
    sid = str(uuid.uuid4())
    state = {"job_id": sid, "session_id": sid, "user_id": "alice", "request_txt": "", "engine": "gmsh",
             "purpose": "structural", "input_kind": "solid-body", "dimensionality": "3D", "engine_params": {},
             "intake_patches": [], "requested_mesh_fidelity": None, "intake_gate": {},
             "previous_run": {"job_id": str(uuid.uuid4()), "status": "succeeded", "cells": 18936,
                              "purpose": "structural"},
             "messages": [{"role": "user", "content": "FEA please, static stress, 2 mm on the whole part"},
                          {"role": "assistant", "content": "Your mesh is ready, with notes."}, last_user]}
    asyncio.run(intake.node_intake(state))
    return seen[-1]


def _delivered(system: str) -> dict:
    head = "## THE DELIVERED MESH"
    line = system[system.index(head):].split("\n", 2)[1]
    return json.loads(line)


# the dev session on c8a2fcda9 (12:51): a pick question answered with whole-mesh numbers as if they were the face's

def test_a_pick_on_a_mesh_with_no_index_is_told_plainly_with_the_face_named(monkeypatch):
    bare = {"engine": "gmsh", "surface": {"kind": "stl", "mesh_units": "m"}, "quality": {"cell_count": 18936}}
    block = _delivered(_after_run_system(monkeypatch, bare, {
        "role": "user", "content": "yo what's the size here", "faces": [_chip("Face_31", "Face 31 · curved 76 × 25 mm")]}))
    at = block["at_the_place_they_picked"]
    assert at["not_held"] == ML.NO_INDEX
    assert at["picked"] == [{"face": "Face_31", "label": "Face 31 · curved 76 × 25 mm"}]
    assert block["place_by_place"] == {"not_held": ML.NO_INDEX}
    assert "place_on_this_message" not in block


def test_a_message_with_no_pick_after_a_run_says_no_place_came_with_it(monkeypatch):
    # on the dev result screen the message reached the server with no face on it (no chip): "here" has no place
    block = _delivered(_after_run_system(monkeypatch, VIEWER, {"role": "user", "content": "yo what's the size here"}))
    assert block["place_on_this_message"] == ML.NO_PLACE
    assert "at_the_place_they_picked" not in block and block["place_by_place"]["thinnest_walls"]
    picked = _delivered(_after_run_system(monkeypatch, VIEWER, {
        "role": "user", "content": "and here?", "faces": [_chip("Face_1")]}))
    assert "place_on_this_message" not in picked and picked["at_the_place_they_picked"]


def test_the_after_run_turn_is_told_what_the_console_can_act_on(monkeypatch):
    # asked the weather after delivery, the loop asked back for a location: it now reads what this console can do
    from meshpipeline.agents.intake import agent as intake
    system = _after_run_system(monkeypatch, VIEWER, {"role": "user", "content": "what's the weather like?"})
    assert intake.APP_REACH in system and "the weather" in intake.APP_REACH


# STAGE 2: the model calls the lookup itself; marks; places by kind, by point, by worst

def test_the_lookup_answers_a_place_by_point_kind_and_worst_from_the_index():
    at = ML.look(INDEX, {"point_mm": [2.0, 2.0, 3.0], "radius_mm": 1.0})["at_point"]
    assert list(at["faces_there"]) == ["Face_2"] and at["faces_there"]["Face_2"]["per_quarter_turn"] == 1.86
    assert at["thin_walls_there"][0]["through_wall"] == 0.86
    far = ML.look(INDEX, {"point_mm": [500, 500, 500], "radius_mm": 1})["at_point"]
    assert far["not_held"] and far["nearest_held"] in INDEX["faces"]
    holes = ML.look(INDEX, {"kind": "holes"})["by_kind"]
    assert list(holes["faces"]) == ["Face_2"] and holes["kind"] == "hole"
    assert ML.look(INDEX, {"kind": "fillet"})["by_kind"]["not_held"]
    worst = ML.look(INDEX, {"worst_by": "scaled Jacobian", "n": 1})["worst"]
    assert worst == {"measure": "scaled_jacobian", "worst_faces": [
        {"face": "Part_6_Face_7", "worst": 0.05, "typical": 0.66, "limit": 0.01, "past_limit": 0}]}
    assert ML.look(INDEX, {"faces": ["Face 1"]})["at_faces"]["faces"]["Face_1"]["edge_mm"][1] == 2.36
    assert ML.look(INDEX, {})["overview"]["thinnest_walls"][0]["through_wall"] == 0.82
    assert ML.look(None, {"faces": ["Face_1"]}) == {"not_held": ML.NO_INDEX}


def test_the_intake_model_can_call_look_up_mesh_and_gets_the_index_numbers(monkeypatch):
    from meshpipeline.agents.intake import flow
    from meshpipeline.agents.intake.agent import INTAKE_TOOLS
    from meshpipeline.agents.intake.executor import IntakeExecutionState, IntakeToolExecutor, category_of
    assert "look_up_mesh" in {t["function"]["name"] for t in INTAKE_TOOLS}
    assert "look_up_mesh" in flow.READ_ONLY_TOOLS and category_of("look_up_mesh") == "research"

    async def delivered(job_id, *, reader=None):
        return INDEX if job_id == "job-7" else None
    monkeypatch.setattr(ML, "delivered_index", delivered)
    st = IntakeExecutionState(session_id="s", owner_id="u", delivered_job="job-7")
    ex = IntakeToolExecutor(state=st, job_id="j", implemented_engines=["gmsh"], search_tool=None)
    got = asyncio.run(ex.run("look_up_mesh", {"kind": "hole"}))
    assert got.accepted and not got.advanced
    assert json.loads(got.content)["by_kind"]["faces"]["Face_2"]["elements_around"] == 7.4
    # before any run: the plan for the next run is read there (test_chat_plan_lookup); with no plan held, said so
    monkeypatch.setattr(ML, "kept_plan", lambda _sid: {})
    st2 = IntakeExecutionState(session_id="s", owner_id="u")
    none = asyncio.run(IntakeToolExecutor(state=st2, job_id="j", implemented_engines=["gmsh"], search_tool=None)
                       .run("look_up_mesh", {"faces": ["Face_1"]}))
    assert json.loads(none.content)["not_held"] == ML.NO_PLAN


def test_a_follow_up_in_words_is_answered_through_the_tool_in_the_after_run_turn(monkeypatch):
    import uuid

    import meshpipeline.adapters.model_inference.router as llm_router
    import meshpipeline.agents.intake.agent as intake
    from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest
    rounds: list = []

    async def _call(**kw):
        rounds.append(kw)
        if len(rounds) == 1:
            return ModelRoundResult(tool_calls=(ToolCallRequest(id="c1", name="look_up_mesh", arguments=json.dumps({"kind": "hole"})),),
                                    assistant_text="", finish_reason="tool_calls")
        return ModelRoundResult(tool_calls=(), assistant_text="The hole has about 7.4 elements round it.",
                                finish_reason="stop")
    monkeypatch.setattr(llm_router, "call_intake_model", _call)
    monkeypatch.setattr(RC, "_read", _reader(VIEWER))
    sid = str(uuid.uuid4())
    state = {"job_id": sid, "session_id": sid, "user_id": "alice", "request_txt": "", "engine": "gmsh",
             "purpose": "structural", "input_kind": "solid-body", "dimensionality": "3D", "engine_params": {},
             "intake_patches": [], "requested_mesh_fidelity": None, "intake_gate": {},
             "previous_run": {"job_id": str(uuid.uuid4()), "status": "succeeded", "cells": 105041,
                              "purpose": "structural"},
             "messages": [{"role": "user", "content": "This is for FEA, static stress."},
                          {"role": "assistant", "content": "Your mesh is ready."},
                          {"role": "user", "content": "and how many elements round the bolt hole?"}]}
    out = asyncio.run(intake.node_intake(state))
    tool_msgs = [m for m in rounds[-1]["messages"] if m.get("role") == "tool"]
    assert tool_msgs and json.loads(tool_msgs[0]["content"])["by_kind"]["faces"]["Face_2"]["elements_around"] == 7.4
    assert out["messages"][-1]["content"] == "The hole has about 7.4 elements round it."


def test_a_message_made_at_a_mark_brings_the_faces_at_the_mark():
    mark = {"ordinal": 2, "center_m": [0.002, 0.002, 0.003], "radius_m": 0.001}
    got = asyncio.run(RC.for_chat("job-1", reader=_reader(VIEWER), mark=mark))["at_the_mark_they_made"]
    assert got["mark"] == 2 and list(got["faces_there"]) == ["Face_2"]
    assert got["faces_there"]["Face_2"]["quality"] == Q
    import meshpipeline.agents.intake.agent as intake
    state = {"user_notes": [{"text": "what's the size here", "mark": mark}, {"text": "other"}]}
    assert intake._mark_of_turn(state, {"content": "what's the size here"}) == mark
    assert intake._mark_of_turn(state, {"content": "something else"}) is None


def test_the_browser_is_never_served_the_place_index(monkeypatch):
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "api"))
    import test_viewer_endpoints as TV
    payload = {**TV._PAYLOAD, "surface": {**TV._PAYLOAD["surface"], "place_index": INDEX}}
    store = TV._Store({"jobs/x/viewer_data.json": json.dumps(payload).encode()})
    client, _ = TV._client(monkeypatch, store=store)
    got = client.get(f"/api/v1/simulation/{TV.JOB}/surface").json()
    assert got["kind"] == "stl" and "place_index" not in got
