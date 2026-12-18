# Responsibility: Prove the seam-2 additions (package 00): the talk entry keeps what the user has open as
#   session.t["context"] ({} when none came), so other packages read it from the turn; the contract additions
#   (ViewShow.plot, Card.pictures) are checked by tests/contract/test_workspace_contract.py.
from __future__ import annotations

import asyncio

import pytest

from meshpipeline.engineer.ports import Recorded, reply


@pytest.fixture(autouse=True)
def talk_effort(monkeypatch):
    import meshpipeline.settings.providers as provcfg
    monkeypatch.setattr(provcfg, "ENGINEER_TALK_EFFORT", "medium")


def _session(tmp_path, eng):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    return session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())


def test_the_talk_entry_keeps_the_context_for_the_turn(tmp_path, registry_snapshot):
    seen: list = []

    @registry_snapshot.hook("turn_context")
    def ctx(session):
        seen.append(dict(session.t["context"]))

    s = _session(tmp_path, Recorded([reply(("reply", {"message": "Build 3 is fine."}))]))
    asyncio.run(s.talk("how is it?", context={"build": 3, "version": "v2"}))
    assert seen == [{"build": 3, "version": "v2"}]
    assert s.t["context"] == {"build": 3, "version": "v2"}


def test_no_context_is_an_empty_dict(tmp_path):
    s = _session(tmp_path, Recorded([reply(("reply", {"message": "Fine."}))]))
    asyncio.run(s.talk("how is it?"))
    assert s.t["context"] == {}
