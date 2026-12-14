# Responsibility: Verify the naming records giving up on a preview, the one give-up that reaches a
# customer and the one that said nothing - on the path the worker takes AND on the in-place fallback.
# Boundaries: application/geometry_check.run_geometry_naming and _wait_for_scout, and the
# determinism record they write; the store and the naming's own work stood in for.
"""GIVING UP ON A PREVIEW WAS THE ONE CASE THAT SAID NOTHING.

`_wait_for_scout` waits for the scout's full reading and, when its own limit runs out, names
whatever is stored. It recorded that only when the stored record was missing or still pending. The
case it did NOT record is the one that reaches a customer: a PREVIEW is stored, so the naming
builds the whole proposal from the quick drawing - `openings: []` and `confidence.input_kind: 0.0`
by construction (`preview_facts`) - and publishes it as ready.

MEASURED on the first customer assembly, 2026-10-30 (ColdPlateAssembly_CLEAN.step, 15,883,539
bytes, 6 solids, 9,226 faces), session fb5e5589:

    naming waited      1,016 s (its own soft limit 1,076 less a minute)
    the scout needed   1,303.9 s (reading 34.6, measuring 711.1, then the openings)
    so the naming      named the preview and stored it ready at 1,022.2 s
    the customer saw   a finished check, 0 openings, no reason, for 5 min 16 s

The scout's real reading - 3 openings, 52,144.56 mm3 of coolant - landed afterwards and
`merged_onto_full` put it under the naming, which is why the stored record is right now and was
wrong then. Nothing in the record said a clock had decided that, and `determinism` is the module
whose stated job is to record "every time a wall clock changed a decision".
"""
from __future__ import annotations

import time

import pytest

from meshpipeline.application import geometry_check as GC
from meshpipeline.engines import determinism as D


def _preview_record() -> dict:
    return {"status": GC.STATUS_SCOUTED, "preview": GC.PREVIEW_RUNNING,
            "facts": {"openings": [], "confidence": {"input_kind": 0.0}, "preview": True}}


def _full_record() -> dict:
    return {"status": GC.STATUS_SCOUTED,
            "facts": {"openings": [{"id": 1}, {"id": 2}, {"id": 3}],
                      "confidence": {"input_kind": 0.7}}}


@pytest.fixture
def notes(monkeypatch):
    """Every note_time_limit the call under test writes."""
    seen: list[tuple[str, str, dict]] = []

    def _note(where: str, decision: str, **facts):
        seen.append((where, decision, facts))

    monkeypatch.setattr(D, "note_time_limit", _note)
    monkeypatch.setattr("meshpipeline.engines.determinism.note_time_limit", _note)
    return seen


def _no_wait(monkeypatch):
    """The deadline is already gone, so the wait decides on its first look. The records below carry
    no `queued_at` and no `written_at`, which puts the SCOUT's own deadline at the epoch
    (`scout_deadline`); the naming's own limit is set past as well, for the record that is missing
    altogether and so has no scout deadline to read."""
    monkeypatch.setattr(GC, "naming_limits_for", lambda _sid: (0.0, 0.0))


def test_giving_up_on_a_preview_is_recorded(monkeypatch, notes):
    """The whole point. The proposal that goes out is built from the quick drawing, so the record
    has to say a clock chose that."""
    _no_wait(monkeypatch)
    monkeypatch.setattr(GC, "read_check", lambda _sid: _preview_record())
    got = GC._wait_for_scout("s1")
    assert GC.is_preview(got), "the preview should still be returned; the naming names it"
    assert notes, "the naming gave up on a preview and recorded nothing"
    where, decision, facts = notes[-1]
    assert where == "geometry_check.naming"
    assert "preview" in decision.lower(), decision
    assert "budget_s" in facts


def test_a_missing_or_pending_record_is_still_recorded(monkeypatch, notes):
    """The two cases that were already recorded stay recorded."""
    _no_wait(monkeypatch)
    monkeypatch.setattr(GC, "read_check", lambda _sid: None)
    GC._wait_for_scout("s2")
    assert notes, "a missing record stopped being recorded"

    notes.clear()
    monkeypatch.setattr(GC, "read_check", lambda _sid: {"status": GC.STATUS_PENDING})
    GC._wait_for_scout("s3")
    assert notes, "a pending record stopped being recorded"


def test_the_give_up_is_recorded_on_the_path_the_worker_takes_and_not_only_in_place(monkeypatch, notes):
    """THE LIVE PATH IS `run_geometry_naming`. The naming no longer waits inside `_wait_for_scout`
    unless the queue refuses to take the wait back: it takes one look and, when that look says the
    scout is never coming, gives up THERE - a second give-up branch, which the tests above do not
    reach. It must record the same thing, and `waited_s` must be the wait the USER saw across the
    whole chain of attempts and not the 3 ms this attempt spent."""
    _no_wait(monkeypatch)
    asked = time.time() - 215.4                   # the measured scout; the user asked that long ago
    monkeypatch.setattr(GC, "read_check", lambda _sid: _preview_record())
    monkeypatch.setattr(GC, "naming_requested", lambda _sid: {"requested_at": asked, "purpose_text": "a pipe"})
    handed_back: list[dict] = []
    monkeypatch.setattr(GC, "_hand_the_naming_back", lambda **kw: handed_back.append(kw) or True)
    named: list[dict] = []
    monkeypatch.setattr(GC, "_name", lambda **kw: named.append(kw) or {"status": GC.STATUS_READY, "named": True})

    out = GC.run_geometry_naming(session_id="s5", owner_id="o", purpose_text="a pipe", asked_at=asked)

    assert out == {"status": GC.STATUS_READY, "named": True}
    assert not handed_back, "it asked for itself again over a scout that is never coming back"
    assert GC.is_preview(named[0]["stored"]), "the preview is what it named, as the in-place wait did"
    assert notes, "the live path gave up on a preview and recorded nothing"
    where, decision, facts = notes[-1]
    assert where == "geometry_check.naming" and "preview" in decision.lower(), decision
    assert facts["waited_s"] == pytest.approx(215.4, abs=1.0), (
        f"the record says this attempt's own length, not the user's wait: {facts}")
    assert facts["ended_by"] == "the scout's own limit"


def test_the_full_reading_is_not_a_give_up(monkeypatch, notes):
    """When the scout's full reading is there, no clock changed anything and nothing is recorded."""
    _no_wait(monkeypatch)
    monkeypatch.setattr(GC, "read_check", lambda _sid: _full_record())
    got = GC._wait_for_scout("s4")
    assert not GC.is_preview(got)
    assert not notes, "a reading that arrived in time was recorded as a time limit"
