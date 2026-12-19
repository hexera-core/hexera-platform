# Responsibility: Verify the chat history route on a part whose run ended and whose next message got no answer (dev,
#   18 Dec, session 4605dd21): job_id is released at the first message after a run ends, so the history also names the
#   conversation's latest run (last_job_id) for the page; a reply Opus wrote to a typed message the page never fetched
#   is kept in the conversation on the next history read, once; while Opus still works its key comes back for the page
#   to poll; and while a study card waits, the history still carries the plan card, without its Proceed.
#   The real history route, the real engineer_chat.collect and message.keep_reply_once; the session row in memory.
from __future__ import annotations

import time

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.api.v1 import chat  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402

from .test_study_lead_proceed_route import SID, _study, route  # noqa: E402,F401

START_GATE = True        # (the real gate: tests/unit/conftest)

RUN = "61ebc2f9-1142-4ad6-91a6-fd96833b7136"
ASK = "good its fine now, but now i want the holes to be finer, the fillet as well"
ANSWER = "I'll make the holes and the fillet finer. Here is the plan."


@pytest.fixture
def part(route):  # noqa: F811 - the imported fixture, taken by name
    """The session after its run: the run marked in the conversation, its link released by the next message."""
    route.repo.row.messages += [{"role": "assistant", "content": "Mesh generation accepted and queued.",
                                 "job_id": RUN},
                                {"role": "user", "content": ASK}]
    route.repo.row.job_id = None
    return route


async def _history():
    return await chat.get_chat_history(SID, owner_id="alice", organization_id="")


async def test_the_history_names_the_conversations_latest_run_after_its_link_was_released(part):
    got = await _history()
    assert got["job_id"] is None and got["last_job_id"] == RUN


async def test_a_reply_the_page_never_fetched_is_kept_on_the_next_read_once(part, monkeypatch):
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k9", "status": "done", "reply": ANSWER,
                                                 "since": time.time() - 30, "plan": ""})
    first = await _history()
    again = await _history()
    said = [m for m in part.repo.row.messages if m.get("content") == ANSWER]
    assert len(said) == 1 and said[0].get("reply_key") == "k9"
    assert first["messages"][-1]["content"] == ANSWER and again["engineer_reply"] is None


async def test_while_opus_still_works_the_key_comes_back_for_the_page_to_poll(part, monkeypatch):
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k9", "status": "thinking", "since": time.time()})
    got = await _history()
    assert got["engineer_reply"] == "k9"
    assert not any(m.get("content") == ANSWER for m in part.repo.row.messages)


async def test_while_a_study_card_waits_the_history_sends_the_plan_card_without_its_proceed(part):
    _study(part)
    got = await _history()
    assert got["brief"] is not None and "proceed_ask" not in got["brief"]
    assert got["brief"]["mesh_plan"]["state"] == "replaced" and got["awaiting_confirmation"] is False
