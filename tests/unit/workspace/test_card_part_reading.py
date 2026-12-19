# ruff: noqa: F811 - the fixtures `live` and `route` are imported from the harness
# Responsibility: Verify GET /chat/card's part_reading (18 Dec): where the part's reading stands beside the card -
#   running with the seconds since it began, done with how long it took, failed with why, null when none was begun -
#   and reply_key: the engineer_reply key of Opus's turn the reading's end woke, in the same answer that first says
#   done or failed (the reading stays "running" until that turn is known, 30 s at most), kept after.
# Boundaries: the harness is test_study_lead_proceed_route's; the reading's marker is given by the test.
from __future__ import annotations

import pytest

pytest.importorskip("meshpipeline.application.study_service")

from meshpipeline.application import card_press as CP  # noqa: E402
from meshpipeline.application import engineer_chat as EC  # noqa: E402

from .test_live_card_rule import _up, live  # noqa: E402,F401
from .test_study_lead_proceed_route import route  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _store(monkeypatch):
    """The store's own marks, by name: the wake turn's and the asked mark (none unless a test puts one)."""
    kept: dict[str, dict] = {}
    monkeypatch.setattr(CP, "_store_json", lambda key: kept.get(key.rsplit("/", 1)[-1]))
    return kept


@pytest.mark.parametrize(("marker", "want"), [
    (None, None),
    ({"state": "off", "since": 100.0}, None),
    ({"state": "queued", "since": 100.0}, {"state": "running", "why": "", "seconds": 30.0, "reply_key": None}),
    ({"state": "reading", "since": 100.0, "beat": 120.0}, {"state": "running", "why": "", "seconds": 30.0, "reply_key": None}),
    ({"state": "waits_check", "since": 100.0}, {"state": "running", "why": "", "seconds": 30.0, "reply_key": None}),
    ({"state": "done", "since": 100.0, "seconds": 41.26}, {"state": "done", "why": "", "seconds": 41.3, "reply_key": None}),
    ({"state": "failed", "since": 100.0, "why": "the file is empty"},
     {"state": "failed", "why": "the file is empty", "seconds": None, "reply_key": None}),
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
    assert got["part_reading"] == {"state": "failed", "why": "no solid in the file", "seconds": None, "reply_key": None}


async def test_no_reading_is_null_beside_no_card(live, monkeypatch):
    from meshpipeline.api.v1 import chat_card

    from .test_study_lead_proceed_route import SID
    monkeypatch.setattr(CP, "_reading_marker", lambda sid: None)
    got = (await chat_card.read_card(SID, owner_id="alice", organization_id="")).model_dump(mode="json")
    assert got == {"card": None, "part_reading": None}


DONE = {"state": "done", "sha": "abc", "since": 100.0, "seconds": 20.0}       # (ended at 120)


def test_asked_during_the_reading_it_stays_running_until_the_woken_turn_is_known(monkeypatch, _store):
    monkeypatch.setattr(CP, "_reading_marker", lambda sid: DONE)
    _store["preread-asked.json"] = {"sha": "abc", "woken": 120.5}
    assert CP.part_reading("s1", now=125.0)["state"] == "running"
    # the turn is queued: the first answer that says done carries its key, and every later one keeps it
    _store[EC.WAKE] = {"key": "k-wake", "at": 121.0}
    first = CP.part_reading("s1", now=126.0)
    assert first == {"state": "done", "why": "", "seconds": 20.0, "reply_key": "k-wake"}
    assert CP.part_reading("s1", now=900.0) == first


def test_a_failed_reading_carries_its_turn_too(monkeypatch, _store):
    monkeypatch.setattr(CP, "_reading_marker", lambda sid: {**DONE, "state": "failed", "why": "no solid"})
    _store["preread-asked.json"] = {"sha": "abc"}
    _store[EC.WAKE] = {"key": "k-fail", "at": 121.0}
    assert CP.part_reading("s1", now=126.0)["reply_key"] == "k-fail"


def test_nobody_asked_or_no_turn_came_is_done_with_no_key(monkeypatch, _store):
    monkeypatch.setattr(CP, "_reading_marker", lambda sid: DONE)
    assert CP.part_reading("s1", now=121.0) == {"state": "done", "why": "", "seconds": 20.0, "reply_key": None}
    # asked, but the woken turn could not be started: its mark says so, no key
    _store["preread-asked.json"] = {"sha": "abc"}
    _store[EC.WAKE] = {"key": None, "at": 121.0}
    assert CP.part_reading("s1", now=122.0)["reply_key"] is None and CP.part_reading("s1", now=122.0)["state"] == "done"
    # asked, and no mark ever came: done after the wait, no key
    del _store[EC.WAKE]
    assert CP.part_reading("s1", now=149.0)["state"] == "running"
    assert CP.part_reading("s1", now=151.0) == {"state": "done", "why": "", "seconds": 20.0, "reply_key": None}


def test_an_earlier_readings_turn_is_not_this_ones(monkeypatch, _store):
    monkeypatch.setattr(CP, "_reading_marker", lambda sid: DONE)
    _store["preread-asked.json"] = {"sha": "abc"}
    _store[EC.WAKE] = {"key": "k-old", "at": 50.0}
    assert CP.part_reading("s1", now=125.0)["state"] == "running"


def test_the_woken_turn_keeps_its_key_and_tells_the_page(monkeypatch):
    kept, pushed = [], []

    class Store:
        def upload_file(self, *, local_path, object_key, content_type):
            import json
            kept.append((object_key, json.loads(open(local_path).read())))
    from meshpipeline.application import card_rule as CR
    from meshpipeline.contracts import object_storage
    monkeypatch.setattr(object_storage, "get_object_store", lambda: Store())
    monkeypatch.setattr(CR, "push_changed", lambda sid: pushed.append(sid))
    from meshpipeline.application import engineer_part
    monkeypatch.setattr(engineer_part, "_in_own_loop", lambda f: (type("R", (), {"owner_id": "alice"})(), False))
    monkeypatch.setattr(EC, "applies", lambda row: True)
    monkeypatch.setattr(EC, "ask", lambda row, **kw: "k-wake")
    monkeypatch.setattr(EC, "_went_on", lambda row: "")          # (the check not confirmed by the server now)
    assert EC.wake_reading("s1", "done") is True
    assert kept[-1][0].endswith(EC.WAKE) and kept[-1][1]["key"] == "k-wake" and pushed == ["s1"]
    # the server confirmed the check: the turn that followed it is the woken one, and no second turn is asked
    monkeypatch.setattr(EC, "_went_on", lambda row: "k-went-on")
    monkeypatch.setattr(EC, "ask", lambda row, **kw: (_ for _ in ()).throw(AssertionError("asked twice")))
    assert EC.wake_reading("s1", "done") is True
    assert kept[-1][1]["key"] == "k-went-on"
    # no turn (a run going): the mark says none, so the page stops waiting
    monkeypatch.setattr(engineer_part, "_in_own_loop", lambda f: (type("R", (), {"owner_id": "alice"})(), True))
    assert EC.wake_reading("s1", "done") is False
    assert kept[-1][1]["key"] is None
