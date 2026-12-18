# Responsibility: Verify package 02 inside the real engineer session (engineer/session.py through ws_registry): Opus's
#   show_card puts one build card from the record in the chat and in this turn's history; the message's context reaches
#   the turn's input; the chat's Stop ends the turn between Opus calls, said in one word.
# Boundaries: recorded model replies (no model), the in-memory object store and ledger; the synthetic plate part.
from __future__ import annotations

import asyncio

import pytest
from tests.unit.workspace.test_chat_fakes import install

from meshpipeline.engineer.ports import Recorded, reply

SID = "6b0f3c55-1a2b-4c3d-8e9f-000000000202"


@pytest.fixture(autouse=True)
def talk_effort(monkeypatch):
    import meshpipeline.settings.providers as provcfg
    monkeypatch.setattr(provcfg, "ENGINEER_TALK_EFFORT", "medium")


@pytest.fixture
def CX():
    from meshpipeline.application import chat_extras
    yield chat_extras
    chat_extras._turns.clear()


def _session(tmp_path, eng):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    s = session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())
    s.session_id = SID
    return s


def test_opus_shows_the_worst_build_inside_a_real_turn(tmp_path, monkeypatch, CX):
    reg, _, _ = install(monkeypatch)
    eng = Recorded([reply(("show_card", {"kind": "build", "ref": 6, "rows": ["worst_shape", "cells"]}),
                          ("show", {"window": "viewer", "builds": [6], "colour_by": "scaled_jacobian"})),
                    reply(("reply", {"message": "Build #6 is the worst: its worst shape fails the check."}))])
    s = _session(tmp_path, eng)
    CX.begin_turn(SID, "k1", {"build": 6})
    asyncio.run(s.talk("show me the worst build", context={"build": 6}))
    CX.end_turn(SID, "k1")
    assert len(reg.cards) == 1
    card = reg.cards[0][1]
    assert card["title"] == "Build #6 · Notes"
    assert card["rows"] == [["Worst shape", "0.08 (limit 0.10)", "failed"], ["Cells", "8.1 M"]]
    assert [v["builds"] for _sid, v in reg.views] == [[6]]
    assert CX.for_reply(SID, "k1")["cards"] == [reg.cards[0][1]]
    # the context reached the turn's input (the turn_context hook's line is in what Opus was sent)
    assert "build #6" in eng.sent[0] and "show_card" in eng.requests[0][1]


def test_stop_ends_the_real_turn_between_opus_calls(tmp_path, monkeypatch, CX):
    from meshpipeline.application import engineer_chat as EC
    install(monkeypatch)
    calls = []

    def first(messages):
        calls.append(1)
        assert CX.request_stop(SID)                        # the user pressed Stop while Opus was looking
        return reply(("show", {"window": "builds"}))
    eng = Recorded([first, reply(("reply", {"message": "never sent"}))])
    s = _session(tmp_path, eng)
    EC._write_owed(SID, {"key": "k1", "status": "thinking", "since": 0})
    CX.begin_turn(SID, "k1")
    out = asyncio.run(s.talk("show me the builds"))
    CX.end_turn(SID, "k1")
    assert calls == [1] and len(eng.requests) == 1          # no second Opus call
    assert out.messages[-1] == "Stopped." and s.t["stopped_by"] == "stop"
    assert CX.turn_record(SID, "k1")["stopped"] is True
