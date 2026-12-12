# Responsibility: Verify a part check that did not finish is never passed over: a worker that went away reruns it once with a calm line, a second stop is said with Check again, and an engine is ranked on what is known when the user goes on without it.
# Boundaries: the message authority's settle step, the check's own store records (in memory) and the queue seam
# (contracts/geometry_check) - the real geometry_check / geometry_hold / geometry_progress code in between.
from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import meshpipeline.agents.intake.message as msg
from meshpipeline.application import geometry_check as gc
from meshpipeline.application import geometry_hold as gh
from meshpipeline.application import geometry_progress as gp

SID = uuid.UUID("c620e59a-a63a-46e2-8f1c-bb8342e7d6ce")
WORDS = "CFD mesh for external flow around this tail plane, air at 50 m/s"


class _Store:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, **_):
        self.objects[object_key] = local_path.read_bytes()

    def get_bytes(self, *, object_key):
        from meshpipeline.contracts.object_storage import ObjectNotFound
        if object_key not in self.objects:
            raise ObjectNotFound(object_key)
        return self.objects[object_key]

    def delete_object(self, *, object_key):
        self.objects.pop(object_key, None)

    def put(self, name: str, payload: dict) -> None:
        self.objects[gc.check_object_key(str(SID), name)] = json.dumps(payload).encode()

    def get(self, name: str) -> dict:
        return json.loads(self.objects[gc.check_object_key(str(SID), name)])


@pytest.fixture
def world(monkeypatch):
    """The tail plane at 05:56:41: measured (scouted, proposal kept), its naming picked up and its worker gone -
    the last heartbeat more than BEAT_STALE_S ago."""
    import meshpipeline.settings.geometry_check as gcfg
    from meshpipeline.contracts import geometry_check as contract
    from meshpipeline.contracts import object_storage

    store = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(gcfg, "GEOMETRY_CHECK_ENABLED", True)
    queued: list[dict] = []
    contract.set_naming_enqueuer(lambda **kw: queued.append(kw))
    contract.set_scout_enqueuer(lambda **kw: queued.append({"scout": True, **kw}))
    now = time.time()
    asked = now - 330.0
    store.put("scout.json", {"status": gc.STATUS_SCOUTED, "session_id": str(SID), "written_at": asked + 14,
                             "named": False, "facts": {"closed": True}, "proposal": {"unit": "mm"}})
    store.put("naming.json", {"session_id": str(SID), "purpose_text": WORDS, "requested_at": asked,
                              "naming_soft_limit_s": 603, "naming_hard_limit_s": 903})
    store.put("progress.json", {"naming": {"picked_at": asked + 0.2, "steps": {"naming": {"at": asked + 15}},
                                           "current": "naming", "work": {}, "beat_at": asked + 15}})
    yield SimpleNamespace(store=store, queued=queued)
    contract.set_naming_enqueuer(None)
    contract.set_scout_enqueuer(None)


def _locked(messages):
    return SimpleNamespace(id=SID, owner_id="alice", job_id=None, geometry_source_id=None,
                           geometry_interpretation_id=None, intake_gate={}, messages=messages)


async def _say(text: str, history: list[dict]):
    messages = [*history, {"role": "user", "content": text}]
    repo = MagicMock(); repo.append_message = AsyncMock(); repo.set_intake_gate = AsyncMock()
    inbound = msg.InboundMessage(session_id=SID, owner_id="alice", content=text, organization_id="org-1")
    outcome = await msg._settle(inbound, AsyncMock(), gate={}, locked=_locked(messages), messages=messages,
                                revision="r1", session_repo=repo, logger=MagicMock())
    return outcome, [*messages, *([{"role": "assistant", "content": outcome.reply}] if outcome.reply else [])]


def _lose_the_worker_again(store: _Store) -> None:
    asked = store.get("naming.json")["requested_at"]
    store.put("naming.json", {**store.get("naming.json"), "requested_at": asked - 400})
    store.put("progress.json", {"naming": {"picked_at": asked - 399, "steps": {}, "current": "naming",
                                           "work": {}, "beat_at": asked - 390}})


def test_a_lost_worker_is_a_failed_check_that_reruns_by_itself_once(world):
    stored = gc.read_check(str(SID))
    reported = gc.time_boxed(stored, gc.naming_requested(str(SID)), progress=gp.read_progress(str(SID)))
    assert reported["status"] == gc.STATUS_FAILED and reported["reason"] == gc.NAMING_STOPPED
    assert gc.rerun_due(reported, stored) == gc.RETRY_NAMING
    assert gc.run_again(str(SID), "alice", gc.RETRY_NAMING, source=None, interpretation=None,
                        purpose_text=WORDS, auto=True)
    assert len(world.queued) == 1 and world.queued[0]["purpose_text"] == WORDS
    # served as the running check it now is, with the calm line - not as a failure
    stored = gc.read_check(str(SID))
    requested = gc.naming_requested(str(SID))
    reported = gc.time_boxed(stored, requested, progress=gp.read_progress(str(SID)))
    assert reported["status"] == gc.STATUS_SCOUTED and stored.get("auto_rerun")
    view = gp.progress_view(reported, requested, gp.read_progress(str(SID)), scout_limit_s=900, naming_limit_s=600)
    assert view["note"] == gp.RERUN_NOTE and view["state"] != "failed"
    # ...and only once: a second stop is a failure the user is told about
    _lose_the_worker_again(world.store)
    stored = gc.read_check(str(SID))
    reported = gc.time_boxed(stored, gc.naming_requested(str(SID)), progress=gp.read_progress(str(SID)))
    assert reported["status"] == gc.STATUS_FAILED and gc.rerun_due(reported, stored) is None


def test_a_failure_that_is_the_parts_own_is_not_rerun_by_itself():
    reported = {"status": gc.STATUS_FAILED, "reason": "RuntimeError: the file has no solid", "retry": "scout"}
    assert gc.rerun_due(reported, {"status": gc.STATUS_PENDING}) is None


@pytest.mark.asyncio
async def test_the_chat_reruns_the_check_says_so_calmly_then_says_a_second_stop_plainly(world):
    history = [{"role": "user", "content": WORDS}]
    # the user writes while the naming's worker is gone: the check runs again, the turn is held on it
    outcome, history = await _say("air at 50 m/s", history)
    assert outcome.status is msg.MessageStatus.geometry_hold and outcome.reply.startswith(gh.DRAWING_MARK)
    assert len(world.queued) == 1
    # it stops again: said plainly, with the two buttons - no flow question, no engine
    _lose_the_worker_again(world.store)
    outcome, history = await _say("any news?", history)
    assert outcome.status is msg.MessageStatus.geometry_hold and outcome.reply == gh.CHECK_FAILED_LINE
    from meshpipeline.application.purpose_map import choices_for
    assert [c["label"] for c in choices_for(outcome.reply)] == ["Check again", "Carry on without it"]
    assert len(world.queued) == 1
    # "Check again" runs it again
    outcome, history = await _say(gh.CHECK_AGAIN, history)
    assert outcome.status is msg.MessageStatus.geometry_hold and outcome.reply.startswith(gh.DRAWING_MARK)
    assert len(world.queued) == 2


@pytest.mark.asyncio
async def test_carrying_on_without_the_check_goes_to_the_intake(world):
    world.store.put("scout.json", {**world.store.get("scout.json"), "auto_rerun": time.time() - 600})
    history = [{"role": "user", "content": WORDS}, {"role": "assistant", "content": gh.CHECK_FAILED_LINE}]
    outcome, _ = await _say(gh.CARRY_ON, history)
    assert outcome.status is msg.MessageStatus.proceed and world.queued == []


@pytest.mark.parametrize("said", ["Check again", "check it again please", "retry", "try the check again"])
def test_check_again_in_the_users_words(said):
    assert gh.asks_check_again(said)


@pytest.mark.parametrize("said", ["air at 50 m/s", "carry on", "Carry on without the part check"])
def test_other_words_are_not_check_again(said):
    assert not gh.asks_check_again(said)


@pytest.mark.asyncio
async def test_with_no_stage_confirmed_the_engine_is_ranked_on_the_words_and_the_file(monkeypatch):
    # the incident: no stage confirmed, so nothing was ranked and the model's cfMesh was confirmed
    from meshpipeline.agents.intake import agent
    from meshpipeline.agents.intake import measured_choice as mc

    # API-NO-CAD: the turn ranks on the traits the geometry worker kept (read, never measured here)
    ranked: dict = {}
    kept = SimpleNamespace(flow="external")

    def _rank(**kw):
        ranked.update(kw)
        return SimpleNamespace(engine="bodyfit")
    monkeypatch.setattr(mc, "kept_traits", lambda sid, flow, kind: kept if (sid, flow) == (str(SID), "external")
                        else None)
    monkeypatch.setattr(mc, "upload_form", lambda staged, ref, sid="": "cad")
    monkeypatch.setattr(mc, "rank", _rank)
    state = {"session_id": str(SID), "messages": [{"role": "user", "content": WORDS}]}
    rec = await agent._measured_recommendation(state, state["messages"])
    assert rec.engine == "bodyfit"
    assert ranked["purpose"] == "external_cfd" and ranked["input_kind"] == "body-surface"
    assert ranked["traits"] is kept and ranked["measure"] is False and ranked["path"] == ""


def test_words_that_settle_no_flow_rank_nothing():
    from meshpipeline.agents.intake import agent
    assert agent._case_from_words([{"role": "user", "content": "mesh this"}]) == ("", "")
    assert agent._case_from_words([{"role": "user", "content": "water flowing through this pipe bend"}]) == (
        "internal_cfd", "body-surface")
