# Responsibility: Verify that the words said up to "go" are read at the run's start with no clock (NOTE-spec10) and
# that a flow job's brief is read too, the run taking only its mesh asks (NOTE-spec9): the approval only keeps the
# words (no model call, no wait); the run reads them when no reading of them landed since; a reading that fails is
# "failed" for the run to say; words already read are not read again; a flow reading hands the run its sizes and
# layers and never an FEA row.
# Boundaries: pure - the store, the route, the measured facts and the reader are stood in for.
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.application import model_spec as SPEC
from meshpipeline.contracts import model_spec as MS

SID = "5e55-8008"
FACTS = {"bodies": [{"id": "Part_1", "name": "", "size_mm": [400.0, 300.0, 2.0]}], "neighbours": [], "up": "z"}


def _session(*texts: str) -> SimpleNamespace:
    return SimpleNamespace(id=SID, owner_id="u1", user_notes=[],
                           messages=[{"role": "user", "content": t} for t in texts])


@pytest.fixture
def kept(monkeypatch):
    """The spec record as kept, the route and the facts as given, and every reading made."""
    box: dict = {"record": {}, "route": SPEC.ROUTE_FEA, "reads": []}
    monkeypatch.setattr(SPEC, "load", lambda sid: dict(box["record"]))
    monkeypatch.setattr(SPEC, "save", lambda sid, rec: box.__setitem__("record", dict(rec)))
    monkeypatch.setattr(SPEC, "_route", lambda session, check: box["route"])
    monkeypatch.setattr(SPEC, "_facts", lambda sid: FACTS)
    from meshpipeline.application import geometry_check
    monkeypatch.setattr(geometry_check, "read_check", lambda sid: {})

    def reader(words, facts, **kw):
        box["reads"].append([w["text"] for w in words])
        spec = MS.empty()
        spec["options"] = {"global_size_mm": 6.0, "layers": 5}
        spec["bodies"] = {"Part_1": {"treatment": "shell"}}
        return spec

    monkeypatch.setattr(R, "read_sync", reader)
    return box


def test_the_approval_keeps_the_words_and_reads_nothing(kept):
    assert SPEC.mark_for_run(_session("shell every panel"), owner_id="u1") == "marked"
    assert kept["reads"] == []
    assert kept["record"]["for_run"]["words"] == [{"text": "shell every panel"}]


def test_the_run_reads_the_kept_words_once(kept):
    SPEC.mark_for_run(_session("shell every panel"))
    assert SPEC.read_for_run(SID, use_model=False) == "read"
    assert kept["reads"] == [["shell every panel"]]
    assert "for_run" not in kept["record"] and kept["record"]["route"] == SPEC.ROUTE_FEA
    # nothing kept: nothing to read
    assert SPEC.read_for_run(SID, use_model=False) == ""
    # the same words again: already read, nothing marked
    assert SPEC.mark_for_run(_session("shell every panel")) == "current"
    assert kept["reads"] == [["shell every panel"]]


def test_a_reading_that_cannot_be_made_is_failed_for_the_run_to_say(kept, monkeypatch):
    SPEC.mark_for_run(_session("shell every panel"))
    monkeypatch.setattr(R, "read_sync", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert SPEC.read_for_run(SID) == "failed"
    assert SPEC.UNREAD_WORDS and "could not be read" in SPEC.UNREAD_WORDS


def test_nothing_to_read_off_a_route_or_before_the_parts_are_measured(kept, monkeypatch):
    kept["route"] = ""
    assert SPEC.mark_for_run(_session("shell")) == ""
    kept["route"] = SPEC.ROUTE_FEA
    monkeypatch.setattr(SPEC, "_facts", lambda sid: None)
    assert SPEC.mark_for_run(_session("shell")) == ""


def test_a_flow_brief_is_read_and_the_run_takes_only_its_mesh_asks(kept):
    kept["route"] = SPEC.ROUTE_FLOW
    assert SPEC.mark_for_run(_session("5 boundary layers, 6 mm cells")) == "marked"
    assert SPEC.read_for_run(SID, use_model=False) == "read"
    spec = SPEC.for_run(SID)
    assert spec["options"] == {"global_size_mm": 6.0, "layers": 5}
    assert MS.treatments(spec) == {} and not spec["constraints"] and not spec["loads"]
    assert SPEC.for_flow_run(MS.empty()) is None


def test_the_flow_card_stays_an_fea_card(kept):
    kept["route"] = SPEC.ROUTE_FLOW
    assert SPEC.view(_session("5 boundary layers")) == {"status": "none"}
    assert SPEC.read_now(_session("5 boundary layers"), use_model=False)["status"] == "ready"


def test_the_cards_press_marks_the_words_and_never_waits_on_a_reading(monkeypatch):
    from meshpipeline.agents.intake import message as msg
    from meshpipeline.application import card_press as CP

    calls: list[str] = []
    monkeypatch.setattr(SPEC, "mark_for_run", lambda session, owner_id="": calls.append("mark") or "marked")
    monkeypatch.setattr(SPEC, "read_now", lambda *a, **k: calls.append("read") or {})
    monkeypatch.setattr(msg, "typed_at_plan", lambda s: False)
    asyncio.run(CP._read_notes_first(_session("go"), "u1"))
    assert calls == ["mark"]
