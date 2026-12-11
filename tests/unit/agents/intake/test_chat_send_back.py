# Responsibility: Verify CHAT-llm13's chat-started change with a stubbed model: after delivery, with faces picked on the
# message, the model may call send_back_change (offered only then); the turn then ends saying nothing of its own and
# the route sends the change the send-back way (api/v1/simulation.send_change, one mark per picked face, from_chat) and
# answers with that path's reply and the run it started as `change_of`; a question is answered in words and starts
# nothing; a change that cannot be sent is said and starts nothing; the chat's reply is kept alone with the run's id;
# and a click on a shell's drawn mid-surface (Mid_k) resolves among that mid-face's CAD faces, not by distance.
# Boundaries: stubbed model, stores and dispute path; the dispute path itself is tests/unit/api's and application's.
from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import numpy as np
import pytest

from meshpipeline.application import change_request as CR
from meshpipeline.application import run_context as RC

FACES = [{"id": "Face_31", "label": "Face 31 · flat 76 × 25 mm",
          "sig": {"area_m2": 0.0019, "centroid_m": [0.012, -0.004, 0.031], "normal": [0.0, 0.0, 1.0]}},
         {"id": "Face_7", "label": "Face 7 · round Ø4.5 mm",
          "sig": {"area_m2": 0.00004, "centroid_m": [0.02, 0.0, 0.01], "normal": [1.0, 0.0, 0.0]}}]
VIEWER = {"engine": "gmsh", "surface": {"kind": "stl", "mesh_units": "m", "place_index": {
    "version": 1, "unit": "mm", "faces": {"Face_31": {"tris": 40, "edge_mm": [1.5, 1.85, 2.2]},
                                          "Face_7": {"tris": 20, "edge_mm": [0.9, 1.18, 1.3]}}}}}


def _reader(viewer):
    async def read(_job):
        return SimpleNamespace(status=SimpleNamespace(value="succeeded"), final_result={}, completed_at=None,
                               updated_at="2026-12-11T10:00:00"), viewer
    return read


def _turn(monkeypatch, last_user: dict, rounds_out: list, *, reply_rounds):
    """The real intake node on an after-run turn whose newest message is `last_user`; the model answers each round
    with reply_rounds[i] (a tool call, or words)."""
    import meshpipeline.adapters.model_inference.router as llm_router
    import meshpipeline.agents.intake.agent as intake

    async def _call(**kw):
        rounds_out.append(kw)
        return reply_rounds[min(len(rounds_out), len(reply_rounds)) - 1]
    monkeypatch.setattr(llm_router, "call_intake_model", _call)
    monkeypatch.setattr(RC, "_read", _reader(VIEWER))
    sid = str(uuid.uuid4())
    state = {"job_id": sid, "session_id": sid, "user_id": "alice", "request_txt": "", "engine": "gmsh",
             "purpose": "structural", "input_kind": "solid-body", "dimensionality": "3D", "engine_params": {},
             "intake_patches": [], "requested_mesh_fidelity": None, "intake_gate": {},
             "previous_run": {"job_id": "11111111-2222-4333-8444-555555555555", "status": "succeeded",
                              "cells": 18936, "purpose": "structural"},
             "messages": [{"role": "user", "content": "FEA please, static stress"},
                          {"role": "assistant", "content": "Your mesh is ready."}, last_user]}
    return asyncio.run(intake.node_intake(state))


def _tools(kw) -> set:
    return {t["function"]["name"] for t in kw.get("tools") or ()}


def _call(name, args):
    from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest
    return ModelRoundResult(tool_calls=(ToolCallRequest(id="c1", name=name, arguments=json.dumps(args)),),
                            assistant_text="", finish_reason="tool_calls")


def _words(text):
    from meshpipeline.contracts.model_inference import ModelRoundResult
    return ModelRoundResult(tool_calls=(), assistant_text=text, finish_reason="stop")


def test_a_change_asked_at_picked_faces_ends_the_turn_on_the_send_back(monkeypatch):
    rounds: list = []
    out = _turn(monkeypatch, {"role": "user", "content": "make it finer here", "faces": FACES[:1]}, rounds,
                reply_rounds=[_call("send_back_change", {"understood": "finer on Face 31"}),
                              _words("should never be said")])
    assert "send_back_change" in _tools(rounds[0])
    assert len(rounds) == 1                              # the turn ends on it: the route answers from that path
    got = out["send_back_change"]
    assert got["of_job"] == "11111111-2222-4333-8444-555555555555"
    assert got["words"] == "make it finer here" and got["faces"][0]["id"] == "Face_31"
    assert not out.get("messages")                       # nothing of its own said or stored


def test_a_question_at_picked_faces_is_answered_and_starts_nothing(monkeypatch):
    rounds: list = []
    out = _turn(monkeypatch, {"role": "user", "content": "yo what's the size here", "faces": FACES[:1]}, rounds,
                reply_rounds=[_words("About 1.85 mm there (median edge on Face 31).")])
    assert "send_back_change" in _tools(rounds[0])       # offered; the model decides, and a question is words
    assert "send_back_change" not in out
    assert out["messages"][-1]["content"].startswith("About 1.85 mm")


def test_the_send_back_is_not_offered_without_a_picked_face_and_refused_if_called(monkeypatch):
    rounds: list = []
    _turn(monkeypatch, {"role": "user", "content": "make it finer"}, rounds,
          reply_rounds=[_words("Pick the place on the mesh and say the change.")])
    assert "send_back_change" not in _tools(rounds[0])
    from meshpipeline.agents.intake.executor import IntakeExecutionState, IntakeToolExecutor, category_of
    st = IntakeExecutionState(session_id="s", owner_id="u", delivered_job="job-7")
    got = asyncio.run(IntakeToolExecutor(state=st, job_id="j", implemented_engines=["gmsh"], search_tool=None)
                      .run("send_back_change", {"understood": "finer"}))
    assert not got.accepted and "carries no picked face" in got.content and st.send_back is None
    assert category_of("send_back_change") == "change"


def test_one_mark_per_picked_face_as_the_changes_box_sends_it():
    flags = CR.flags_of_picked(FACES, span_factor=2.5)
    assert [f["faces"] for f in flags] == [[{"id": "Face_31", "label": "Face 31 · flat 76 × 25 mm"}],
                                           [{"id": "Face_7", "label": "Face 7 · round Ø4.5 mm"}]]
    assert flags[0]["x"] == 0.012 and flags[0]["z"] == 0.031 and flags[0]["normal"] == [0.0, 0.0, 1.0]
    assert flags[0]["span"] == pytest.approx((0.0019 / np.pi) ** 0.5 * 2.5)
    assert CR.flags_of_picked([{"id": "Face_2"}], span_factor=2.5) == [
        {"x": 0.0, "y": 0.0, "z": 0.0, "faces": [{"id": "Face_2", "label": ""}]}]
    from meshpipeline.api.schemas.job import DisputeFlag
    assert all(DisputeFlag(**f) for f in flags)


def _route(monkeypatch, *, send_change):
    """chat_message with its authority, intake node and stores stubbed: the node asks for the send-back."""
    import meshpipeline.agents.intake.agent as intake
    from meshpipeline.agents.intake import message as msg
    from meshpipeline.api.v1 import chat as C
    from meshpipeline.api.v1 import simulation as SIM

    async def picked(sid, faces, owner, org):
        return [dict(f) for f in FACES[:1]]
    monkeypatch.setattr(C, "_picked_faces", picked)

    async def accept(inbound, **kw):
        return SimpleNamespace(status=None, write_reply="", answered=False, previous_run=None,
                               session=SimpleNamespace(request_txt=""))
    monkeypatch.setattr(msg, "accept", accept)
    monkeypatch.setattr(C, "_build_intake_state", lambda session, owner, previous_run=None: {})

    async def node(state):
        return {"send_back_change": {"of_job": "11111111-2222-4333-8444-555555555555", "faces": FACES[:1],
                                     "words": "make it finer here", "understood": "finer"}}
    monkeypatch.setattr(intake, "node_intake", node)

    async def persist(*a, **k):
        return None
    monkeypatch.setattr(msg, "persist_turn", persist)
    monkeypatch.setattr(SIM, "send_change", send_change)
    from meshpipeline.api.schemas.chat import ChatMessageIn
    sid = uuid.uuid4()
    return asyncio.run(C.chat_message(ChatMessageIn(session_id=sid, content="make it finer here",
                                                    faces=[{"id": "Face_31", "label": "Face 31"}]),
                                      owner_id="alice", organization_id="", plan="pro"))


def test_the_route_sends_it_the_send_back_way_and_answers_with_the_run_as_a_change(monkeypatch):
    from meshpipeline.api.schemas.job import DisputeFace, DisputeOut
    sent: dict = {}
    new = uuid.uuid4()

    async def send_change(job_id, body, *, owner_id, plan, organization_id, from_chat=False):
        sent.update(job=str(job_id), body=body, plan=plan, from_chat=from_chat)
        return DisputeOut(job_id=new, dispute_of=job_id, flags=len(body.flags), kind="change",
                          reply="Finer on Face 31; starting a new run.", faces=[DisputeFace(id="Face_31")])
    out = _route(monkeypatch, send_change=send_change)
    assert sent["job"] == "11111111-2222-4333-8444-555555555555" and sent["from_chat"] is True
    assert sent["plan"] == "pro" and sent["body"].comment == "make it finer here"
    assert [f.faces[0].id for f in sent["body"].flags] == ["Face_31"]
    assert out.job_id == new and str(out.change_of) == sent["job"] and out.change_faces == ["Face_31"]
    assert out.reply == "Finer on Face 31; starting a new run." and not out.done


def test_a_change_that_cannot_be_sent_is_said_and_starts_nothing(monkeypatch):
    from fastapi import HTTPException

    from meshpipeline.agents.intake import reply_writer as RW
    from meshpipeline.api.v1 import chat as C

    async def send_change(*a, **k):
        raise HTTPException(409, "The file this mesh was made from is no longer kept.")
    told: dict = {}

    async def write(b, *, fallback, **k):
        told.update(b=b, fallback=fallback)
        return {"text": "I couldn't start that: the file is gone.", "source": "model", "why": ""}
    monkeypatch.setattr(RW, "write", write)
    kept: list = []

    class _Repo:
        async def append_message(self, db, sid, role, content, extra=None):
            kept.append((role, content))

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def commit(self):
            return None
    monkeypatch.setattr(C, "get_db", lambda: _Db())
    monkeypatch.setattr("meshpipeline.persistence.repositories.session_repository.SessionRepository", lambda: _Repo())
    out = _route(monkeypatch, send_change=send_change)
    assert out.job_id is None and out.change_of is None
    assert out.reply == "I couldn't start that: the file is gone."
    assert "no longer kept" in json.dumps(told["b"]) and kept == [("assistant", out.reply)]


def test_a_reply_to_a_change_asked_in_the_chat_is_kept_alone_with_the_run_id():
    from meshpipeline.agents.intake import message as msg
    rows: list = []

    class _Repo:
        async def get_for_update(self, db, sid):
            return SimpleNamespace(owner_id="alice", messages=[{"role": "user", "content": "make it finer here"}])

        async def append_message(self, db, sid, role, content, extra=None):
            rows.append({"role": role, "content": content, **(extra or {})})

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def commit(self):
            return None
    ok = asyncio.run(msg.keep_change_request(uuid.uuid4(), "alice", said="", reply="Starting a new run.", job_id="j9",
                                             session_repo=_Repo(), db_factory=lambda: _Db()))
    assert ok and rows == [{"role": "assistant", "content": "Starting a new run.", "job_id": "j9"}]


# a shell's drawn mid-surface: the click is Mid_k's, resolved among its CAD faces

def _thick_plate():
    """A 100 x 100 mm plate 20 mm thick: its top (Face_1, z = 0) and bottom (Face_2, z = -20 mm) faces."""
    from meshpipeline.cad.face_map import FaceMap
    mm = 0.001
    xyz = np.array([[0, 0, 0], [100, 0, 0], [100, 100, 0], [0, 100, 0],
                    [0, 0, -20], [100, 0, -20], [100, 100, -20], [0, 100, -20]], dtype=np.float32) * mm
    tris = np.array([[0, 1, 2], [0, 2, 3], [4, 6, 5], [4, 7, 6]], dtype=np.int32)
    return FaceMap(xyz=xyz, tris=tris, label=np.array([0, 0, 1, 1], dtype=np.int32), names=["Face_1", "Face_2"],
                   kind=["plane", "plane"], radius_mm=np.array([np.nan, np.nan]), area_m2=np.array([0.01, 0.01]),
                   centroid_m=np.array([[0.05, 0.05, 0], [0.05, 0.05, -0.02]]),
                   normal=np.array([[0, 0, 1], [0, 0, -1]], dtype=float), extent_mm=np.array([[100, 100], [100, 100]]),
                   flat=np.array([True, True]), scale_to_m=mm, basis="cad")


def test_a_click_on_a_mid_surface_is_its_mid_face_not_the_nearest_cad_face(monkeypatch):
    from meshpipeline.application import face_pick as FP
    from meshpipeline.api.v1 import simulation as SIM
    monkeypatch.setattr(FP, "current", lambda sid: (_thick_plate(), 1.0))
    on_mid = [0.05, 0.05, -0.009]                        # on the mid-surface, 9 mm under the top face
    assert FP.face_at("s", on_mid) == {"id": None}       # by distance: nothing within the pick's reach
    got = FP.face_among("s", on_mid, ["Face_1", "Face_2"])
    assert got["id"] == "Face_1" and got["sig"]["centroid_m"] == [0.05, 0.05, 0.0] and got["highlight"]["tris_b64"]
    assert FP.face_among("s", on_mid, ["Face_9"]) == {"id": None}
    assert SIM._MID_PATCH.match("Mid_3") and not SIM._MID_PATCH.match("Face_3")
    # the shell's mid-faces read from the delivered run's place index, once per run
    index = {"kind": "shell", "faces": {"Mid_1": {"elements": 400}},
             "mid_faces": {"Mid_1": {"body": "Part_1", "faces": ["Face_1", "Face_2"], "thickness_mm": 20.0}}}
    reads: list = []

    async def read(job):
        reads.append(job)
        return None, {"engine": "gmsh", "surface": {"kind": "polygon", "place_index": index}}
    monkeypatch.setattr(RC, "_read", read)
    SIM._MIDS_SEEN.clear()
    job = uuid.uuid4()
    assert asyncio.run(SIM._mid_faces(job))["Mid_1"]["faces"] == ["Face_1", "Face_2"]
    asyncio.run(SIM._mid_faces(job))
    assert len(reads) == 1
