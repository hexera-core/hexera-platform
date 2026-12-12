# Responsibility: Verify the part's understanding from pictures (CHAT-llm9) with a stubbed vision call: stored beside
# the check after the scout, reused for the same bytes with no call, never made from a preview or without pictures,
# never fatal (a failed, slow or empty call leaves none and the scout still lands), and said to the chat as an
# impression from pictures.
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from meshpipeline.application import part_seen as PS
from meshpipeline.contracts import object_storage as OS

PNG = b"\x89PNG\r\n\x1a\nfake"


class DictStore:
    def __init__(self):
        self.blobs: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, content_type=None, metadata=None):
        self.blobs[object_key] = Path(local_path).read_bytes()

    def download_file(self, *, object_key, destination):
        if object_key not in self.blobs:
            raise OS.ObjectNotFound(object_key)
        Path(destination).write_bytes(self.blobs[object_key])

    def get_bytes(self, *, object_key):
        if object_key not in self.blobs:
            raise OS.ObjectNotFound(object_key)
        return self.blobs[object_key]


@pytest.fixture
def store(monkeypatch):
    s = DictStore()
    OS.set_object_store(s)
    monkeypatch.setattr(PS, "_bodies", lambda _sid: [{"name": "elbow", "size_mm": [76, 74, 42],
                                                      "holes": [{"diameter_mm": 6, "count": 8}]}])
    yield s
    OS.set_object_store(None)


def _record(session_id="s-1", sha="abc123", names=("overview", "iso", "top", "front", "side")):
    snaps = [{"name": n, "object_key": f"sessions/{session_id}/geometry_check/{n}.png"} for n in names]
    return {"status": "scouted", "facts": {"size_mm": [76.0, 74.0, 42.0], "part_name": "exercise jion",
                                           "openings": [{"id": 1}, {"id": 2}]},
            "snapshots": snaps, "source": {"sha256": sha}}


def _put_pictures(store, record):
    for s in record["snapshots"]:
        store.blobs[s["object_key"]] = PNG


class Vision:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.sent: list = []

    async def __call__(self, messages, *, session_id="", owner_id=""):
        self.sent.append(messages)
        got = self.answers.pop(0)
        if isinstance(got, BaseException):
            raise got
        return got


ANSWER = {"summary": "a 90-degree pipe elbow with a bolted flange at each end",
          "features": ["two flanges, 4 bolt holes each", "one bore through the bend", "walls about 3 mm", "one body"],
          "likely_use": ["internal flow (pressure drop through the bend)", "static stress on the flanges"],
          "confidence": 0.8}


def test_the_understanding_is_stored_beside_the_check_from_four_views(store):
    rec = _record()
    _put_pictures(store, rec)
    vision = Vision(ANSWER)
    got = PS.after_scout("s-1", "owner-1", rec, ask_fn=vision)
    assert got["summary"] == ANSWER["summary"] and got["from"] == PS.FROM and got["version"] == PS.VERSION
    assert got["views_used"] == ["iso", "front", "side", "top"]          # plain views first, the overview left out
    stored = json.loads(store.blobs["sessions/s-1/geometry_check/part_understanding.json"])
    assert stored["features"] == ANSWER["features"] and stored["likely_use"] == ANSWER["likely_use"]
    # what the call was given: the measured facts and the four pictures
    user = vision.sent[0][1]["content"]
    assert "76 x 74 x 42 mm" in user[0]["text"] and "8 hole(s) of 6 mm" in user[0]["text"]
    assert [p["type"] for p in user[1:]] == ["image_url"] * 4
    assert PS.load("s-1")["summary"] == ANSWER["summary"]


def test_the_same_bytes_again_reuse_it_with_no_call(store):
    rec = _record()
    _put_pictures(store, rec)
    PS.after_scout("s-1", "owner-1", rec, ask_fn=Vision(ANSWER))
    again = Vision(RuntimeError("never asked"))
    got = PS.after_scout("s-2", "owner-1", _record("s-2"), ask_fn=again)
    assert got["summary"] == ANSWER["summary"] and got["reused"] is True and again.sent == []
    assert PS.load("s-2")["summary"] == ANSWER["summary"]
    # another owner's upload of the same bytes is never answered from it
    other = Vision(ANSWER)
    rec3 = _record("s-3")
    _put_pictures(store, rec3)
    PS.after_scout("s-3", "owner-2", rec3, ask_fn=other)
    assert len(other.sent) == 1


@pytest.mark.parametrize("answer", [RuntimeError("provider down"), {"summary": ""}, None, "not json"])
def test_a_failed_or_empty_call_leaves_none_and_never_raises(store, answer):
    rec = _record()
    _put_pictures(store, rec)
    assert PS.after_scout("s-1", "owner-1", rec, ask_fn=Vision(answer)) is None
    assert PS.load("s-1") is None


def test_a_slow_call_leaves_none(store):
    rec = _record()
    _put_pictures(store, rec)

    async def slow(messages, **_kw):
        await asyncio.sleep(1)
        return ANSWER
    assert PS.after_scout("s-1", "owner-1", rec, ask_fn=slow, timeout_s=0.05) is None


def test_no_pictures_or_a_preview_makes_none(store):
    asked = Vision(RuntimeError("never asked"))
    assert PS.after_scout("s-1", "owner-1", {**_record(), "snapshots": []}, ask_fn=asked) is None
    assert PS.after_scout("s-1", "owner-1", {**_record(), "preview": "running"}, ask_fn=asked) is None
    assert PS.after_scout("s-1", "owner-1", _record(), ask_fn=asked) is None          # pictures named, not stored
    assert asked.sent == []


def test_the_scout_still_lands_when_the_look_fails(monkeypatch, store):
    from meshpipeline.application import geometry_check as gc

    monkeypatch.setattr(PS, "_ask", Vision(RuntimeError("down")))
    rec = _record()
    _put_pictures(store, rec)
    monkeypatch.setattr(gc, "_scout", lambda **_kw: dict(rec))
    monkeypatch.setattr(gc, "keep_early_face_map", lambda *a, **k: False)
    monkeypatch.setattr(gc, "store_status", lambda sid, status, step, **f: {"status": status, **f})

    class Tracker:
        def finish(self, ok): self.ok = ok
    got = gc._run_scout("s-1", "owner-1", {"sha256": "abc123"}, None, Tracker(), 0.0)
    assert got["status"] == gc.STATUS_SCOUTED and PS.load("s-1") is None


def test_the_chat_is_told_it_is_an_impression_from_pictures():
    said = PS.for_chat({**ANSWER, "views_used": ["iso", "front"], "from": PS.FROM})
    assert said["summary"] == ANSWER["summary"] and "from pictures" in said["how_it_was_got"]
    assert "not read from the CAD" in said["how_it_was_got"]
    assert PS.for_chat(None) is None


def test_the_views_are_picked_iso_first():
    snaps = _record()["snapshots"]
    assert [v["name"] for v in PS.pick_views(snaps)] == ["iso", "front", "side", "top"]
    assert [v["name"] for v in PS.pick_views(snaps[:1])] == ["overview"]          # the named overview when alone
    assert PS.sanitized({"summary": " a bracket ", "features": "x", "confidence": 7}) == {
        "summary": "a bracket", "features": [], "likely_use": [], "confidence": 1.0}
