"""CHAT-N1 (dev, 12 Dec): chblock4, "hex mesh, 4 mm": right after Proceed the chat said "That takes it from about
60,000 to about 12,000 elements. That is 10-node (quadratic) tetrahedra..." - the plan was hexahedra and 1,944
hexahedra were delivered. In another session the same line came after a QUESTION ("how many elements through the
thinnest wall?"), where the user changed nothing. The count line is said only right after the user's own message
that set it, the plan still waiting for Proceed, and never when the costing is not the plan (a hex model)."""
from __future__ import annotations

import asyncio

from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import reply_writer as RW
from meshpipeline.application import part_matches as PM
from meshpipeline.contracts import user_notes as UN

LINE = "That takes it from about 0.7 million to about 2.9 million elements."


def _cost():
    return {"rule": "NOTE-26", "before": {"elements": 700_000, "standard": True},
            "after": {"elements": 2_900_000, "standard": True}, "factor": 4.1, "bigger_machine": False}


class _Session:
    def __init__(self, notes, messages, status="awaiting_confirmation"):
        self.id, self.user_notes, self.messages, self.job_id = "s1", notes, messages, None
        self.intake_gate = {"approval": {"status": status}}


class _Repo:
    def __init__(self, session):
        self.session, self.appended = session, []

    async def get_for_owner(self, db, sid, owner, organization_id=""):
        return self.session

    async def append_message(self, db, sid, role, text):
        self.appended.append((role, text))


class _Db:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def commit(self):
        pass


def _setup(monkeypatch, *, messages, status="awaiting_confirmation", model=None):
    notes = UN.clean([UN.make("4 mm at the holes", source=UN.SOURCE_CHAT, turn=1)])
    nid = str(UN.own_notes(notes)[-1]["id"])
    row = {"note": nid, "quote": "4 mm at the holes", "words": "4 mm at the holes", "size": "4 mm",
           "parts": ["Face_3"], "parts_text": "the holes"}
    view = PM.with_cost({"status": "done", "rows": [row], "unsure": []}, _cost())
    said: list = []
    monkeypatch.setattr(PM, "count_owed", lambda s: {"key": "k1", "cost": view["cost"]})
    monkeypatch.setattr(PM, "view", lambda s, owner_id="": view)
    monkeypatch.setattr(PM, "count_said", lambda sid, key: said.append(key))
    monkeypatch.setattr(PR, "owed_note", lambda s: None)
    monkeypatch.setattr(RW, "card_sets_nothing", lambda s, words: False)
    monkeypatch.setattr(RW, "model_plan", lambda s, v=None: dict(model or {}))
    session = _Session(notes, messages, status)
    repo = _Repo(session)
    got = asyncio.run(PR.count_owed(session, owner_id="u1", session_repo=repo, db_factory=_Db))
    return got, repo.appended, said


SET = [{"role": "user", "content": "4 mm at the holes"}, {"role": "assistant", "content": "Set: 4 mm at the holes."}]


def test_said_right_after_the_message_that_set_it(monkeypatch):
    got, appended, said = _setup(monkeypatch, messages=list(SET))
    assert got == LINE and appended == [("assistant", LINE)] and said == ["k1"]


def test_never_after_a_question(monkeypatch):
    got, appended, said = _setup(monkeypatch, messages=SET + [
        {"role": "user", "content": "how many elements through the thinnest wall?"},
        {"role": "assistant", "content": "About three through the 2 mm wall."}])
    assert got == "" and appended == [] and said == ["k1"]          # never asked again


def test_never_after_proceed(monkeypatch):
    for status in ("approved", "dispatched", "invalidated"):
        got, appended, _ = _setup(monkeypatch, messages=list(SET), status=status)
        assert got == "" and appended == [], status


def test_never_on_a_hex_plan(monkeypatch):
    got, appended, said = _setup(monkeypatch, messages=list(SET), model={"kinds": ["solid_hex"], "sizes": {}})
    assert got == "" and appended == [] and said == ["k1"]


def test_never_while_the_models_engine_is_read(monkeypatch):
    got, appended, _ = _setup(monkeypatch, messages=list(SET), model={"reading": True})
    assert got == "" and appended == []


def test_the_costing_is_the_plan_only_on_the_stages_own_plan(monkeypatch):
    monkeypatch.setattr(RW, "model_plan", lambda s, v=None: {"kinds": ["solid_hex"]})
    assert PR.costing_not_the_plan(object(), None)
    monkeypatch.setattr(RW, "model_plan", lambda s, v=None: {})
    assert not PR.costing_not_the_plan(object(), None)
