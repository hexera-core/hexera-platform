# Responsibility: Verify CHAT-llm13 on the real path after delivery (dev, 11 Dec, session db73348c: a chip on "what's the
# element size on this face?" was answered "Which face do you mean? Click it on the model"): the browser's own request
# (POST /api/v1/chat/message, {session_id, content, faces: [{id, label}]}) goes through the real route, the real message
# authority (the face kept on the stored message) and the real intake node, and the model's own copy of the turn names
# the picked face after the words - with the delivered mesh's numbers for that face in the system text; and the whole
# mesh's thinnest-wall figure is placed by the checks' own row for it.
# Boundaries: the model, the database, the job store and the face map stubbed; the face check is test_chat_face_verify's.
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from meshpipeline.application import mesh_lookup as ML
from meshpipeline.application import run_context as RC

SID = uuid.UUID("db73348c-8f3a-490d-8122-026882901f39")
JOB = uuid.UUID("c3584468-0639-442a-b3e9-3406b08d2995")
LABEL = "Face 31 · curved 76 × 25 mm"
SIG = {"area_m2": 0.0012931, "centroid_m": [-0.03, 0.03, 0.0], "normal": [1.0, 0.0, 0.0]}
INDEX = {"version": 1, "unit": "mm", "faces": {
    "Face_31": {"tris": 950, "edge_mm": [0.8637, 1.8501, 2.9168], "measured_size_mm": 1.85},
    "Face_13": {"tris": 70, "edge_mm": [0.81, 1.06, 1.58], "measured_size_mm": 1.06, "centre_mm": [-27.5, 30.0, 31.6],
                "walls_short": [{"thickness_mm": 0.9, "elements": 0.86, "needed": 1.8, "ok": False, "spot": True}]}},
    "through_wall": {"min": 0.86, "needed": 1.8, "walls": 3}}


class _Repo:
    def __init__(self, session):
        self.s = session

    async def get_for_update(self, db, sid):
        return self.s

    async def get_for_owner(self, db, sid, owner, organization_id=""):
        return self.s

    async def append_message(self, db, sid, role, content, extra=None):
        self.s.messages.append({"role": role, "content": content, **(extra or {})})

    async def release_job(self, db, sid):
        self.s.job_id = None

    async def set_intake_gate(self, db, sid, gate):
        self.s.intake_gate = gate

    def __getattr__(self, name):
        # every other write of the turn (events, the kept reply's bookkeeping): accepted, nothing to read back
        async def accepted(*a, **k):
            return None
        return accepted


class _Db:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def commit(self):
        return None


@pytest.fixture
def after_run(monkeypatch):
    import meshpipeline.adapters.model_inference.router as llm_router
    from meshpipeline.agents.intake import message as msg
    from meshpipeline.api.v1 import chat as C
    from meshpipeline.application import face_pick
    session = SimpleNamespace(
        id=SID, owner_id="u", job_id=None, request_txt="", review_brief_txt="", domain="fea", mesh_engine="gmsh",
        engine_params={}, intake_patches=[], dimensionality="3d", purpose="fea", input_kind="", user_notes=[],
        requested_mesh_fidelity=None, geometry_source=None,
        intake_gate={"approval": {"job_id": str(JOB), "status": "dispatched"}},
        messages=[{"role": "user", "content": "FEA please, static stress, 2 mm on the whole part"},
                  {"role": "assistant", "content": "Here's the plan. Tell me any mesh requirements here, then say go."},
                  {"role": "user", "content": "Proceed", "job_id": str(JOB)}])
    repo = _Repo(session)
    monkeypatch.setattr("meshpipeline.persistence.repositories.session_repository.SessionRepository", lambda: repo)
    monkeypatch.setattr(C, "get_db", lambda: _Db())

    class _Jobs:
        async def get_internal(self, db, job_id):
            return SimpleNamespace(status="succeeded", final_result={}, started_at="2026-12-11T19:55:55")
    monkeypatch.setattr("meshpipeline.persistence.repositories.job_repository.JobRepository", _Jobs)
    # the face map's own label and signature, as face_pick.verify keeps them
    monkeypatch.setattr(face_pick, "verify", lambda sid, faces: ([{**f, "sig": SIG} for f in faces], []))

    async def settle(inbound, db, **k):
        return msg.MessageOutcome(status=msg.MessageStatus.proceed)
    monkeypatch.setattr(msg, "_settle", settle)

    async def size(_job):
        return 18936
    monkeypatch.setattr("meshpipeline.application.run_facts.read_delivered_size", size)

    async def read(_job):
        return (SimpleNamespace(status="succeeded", final_result={}, completed_at=None, updated_at=None,
                                created_at=None),
                {"engine": "gmsh", "surface": {"kind": "stl", "mesh_units": "m", "place_index": INDEX}})
    monkeypatch.setattr(RC, "_read", read)

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(C, "_read_kept_notes", nothing)
    monkeypatch.setattr(C, "_brief", nothing)
    sent = []

    async def model(**kw):
        from meshpipeline.contracts.model_inference import ModelRoundResult
        sent.append(kw["messages"])
        return ModelRoundResult(tool_calls=(), assistant_text="Face 31: about 1.85 mm (0.86-2.92 mm).",
                                finish_reason="stop")
    monkeypatch.setattr(llm_router, "call_intake_model", model)

    def post(content, faces):
        body = C.ChatMessageIn(session_id=SID, content=content, faces=faces)
        out = asyncio.run(C.chat_message(body, owner_id="u", organization_id=""))
        return out, sent[-1], session
    return post


def test_a_face_picked_on_the_delivered_mesh_reaches_the_model_with_the_words(after_run):
    out, messages, session = after_run("what's the element size on this face?", [{"id": "Face_31", "label": LABEL}])
    kept = session.messages[3]
    assert kept["content"] == "what's the element size on this face?" and kept["faces"][0]["id"] == "Face_31"
    users = [m for m in messages if m["role"] == "user"]
    said = users[-1]["content"] if isinstance(users[-1]["content"], str) else str(users[-1]["content"])
    assert said.startswith("what's the element size on this face?")
    assert LABEL in said and "(Face_31)" in said and "at_the_place_they_picked" in said
    system = messages[0]["content"]
    assert "at_the_place_they_picked" in system and '"Face_31"' in system and "2.9168" in system
    # an older turn without a pick is said as it was typed; the reply is the model's
    assert users[0]["content"] == "FEA please, static stress, 2 mm on the whole part"
    assert out.reply.startswith("Face 31")


def test_an_older_pick_is_named_on_its_own_turn_and_only_the_newest_points_at_the_numbers(after_run):
    after_run("yo what's the size here", [{"id": "Face_31", "label": LABEL}])
    _out, messages, _s = after_run("how many elements through the thin wall?", [])
    users = [m for m in messages if m["role"] == "user"]
    assert "[Picked on the model with this message: " + LABEL in users[-2]["content"]
    assert "at_the_place_they_picked" not in users[-2]["content"]
    assert users[-1]["content"] == "how many elements through the thin wall?"


def test_the_thinnest_wall_figure_is_placed_by_the_checks_own_row():
    whole = ML.overview(INDEX)["through_wall_whole_mesh"]
    assert whole["min"] == 0.86 and whole["face"] == "Face_13" and whole["where"] == "a thin spot on Face_13"
    assert whole["at_mm"] == [-27.5, 30.0, 31.6]
    bare = ML.overview({**INDEX, "faces": {"Face_31": INDEX["faces"]["Face_31"]}})["through_wall_whole_mesh"]
    assert bare["where"] == ML.WALL_NOT_PLACED
