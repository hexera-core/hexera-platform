# ruff: noqa: F811 - the fixtures `live` and `route` are imported from the harness
# Responsibility: Verify GET /chat/card's part_reading (18 Dec): where the part's reading stands beside the card -
#   running with the seconds since it began, done with how long it took, failed with why, null when none was begun.
# Boundaries: the harness is test_study_lead_proceed_route's; the reading's marker is given by the test.
from __future__ import annotations

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.application import card_press as CP  # noqa: E402

from .test_live_card_rule import _up, live  # noqa: E402,F401
from .test_study_lead_proceed_route import route  # noqa: E402,F401


@pytest.mark.parametrize(("marker", "want"), [
    (None, None),
    ({"state": "off", "since": 100.0}, None),
    ({"state": "queued", "since": 100.0}, {"state": "running", "why": "", "seconds": 30.0}),
    ({"state": "reading", "since": 100.0, "beat": 120.0}, {"state": "running", "why": "", "seconds": 30.0}),
    ({"state": "waits_check", "since": 100.0}, {"state": "running", "why": "", "seconds": 30.0}),
    ({"state": "done", "since": 100.0, "seconds": 41.26}, {"state": "done", "why": "", "seconds": 41.3}),
    ({"state": "failed", "since": 100.0, "why": "the file is empty"},
     {"state": "failed", "why": "the file is empty", "seconds": None}),
])
def test_the_reading_as_the_page_is_told_it(monkeypatch, marker, want):
    monkeypatch.setattr(CP, "_reading_marker", lambda sid: marker)
    assert CP.part_reading("s1", now=130.0) == want


def test_a_store_that_cannot_be_read_says_nothing(monkeypatch):
    def broken(sid):
        raise OSError("store out")
    monkeypatch.setattr(CP, "_reading_marker", broken)
    assert CP.part_reading("s1") is None


async def test_the_card_route_carries_the_reading(live, monkeypatch):
    from meshpipeline.api.v1 import chat_card

    from .test_study_lead_proceed_route import SID
    monkeypatch.setattr(CP, "_reading_marker", lambda sid: {"state": "failed", "why": "no solid in the file"})
    await _up(live, "plan")
    got = (await chat_card.read_card(SID, owner_id="alice", organization_id="")).model_dump(mode="json")
    assert got["card"]["kind"] == "plan"
    assert got["part_reading"] == {"state": "failed", "why": "no solid in the file", "seconds": None}


async def test_no_reading_is_null_beside_no_card(live, monkeypatch):
    from meshpipeline.api.v1 import chat_card

    from .test_study_lead_proceed_route import SID
    monkeypatch.setattr(CP, "_reading_marker", lambda sid: None)
    got = (await chat_card.read_card(SID, owner_id="alice", organization_id="")).model_dump(mode="json")
    assert got == {"card": None, "part_reading": None}
