# Responsibility: Verify that the number check accepts every build's counts from every round of a family - round 1's
#   quoted after round 2, a level rebuilt in place, a level replaced and gone from the Builds list - and still refuses
#   a figure in no data (fam-modes' real-Opus block family, 19 Dec: after round 2 Opus quoted round 1's 2,104 / 3,828 /
#   6,712 and the check refused them as not in the record). Inside the real engineer session through ws_registry; the
#   lead's record is brought back for each turn, as each wake of the lead makes it.
# Boundaries: recorded model replies (no model); the synthetic plate part; the in-memory ledger; no database.
from __future__ import annotations

import asyncio
import importlib
import json
import sys

import pytest
from tests.unit.workspace.test_chat_fakes import _b, install

from meshpipeline.engineer.ports import Recorded, reply

SID = "0a0a0a0a-0000-4000-8000-0000000000fa"
PF = "meshpipeline.engineer.ws_tools.part_facts"
BUILDS_TOOLS = "meshpipeline.engineer.ws_tools.builds"
STUDY = "st_block_family_r2"


def _level(n, cells, *, rnd, level, base, worst):
    return _b(n, study_id=STUDY, round=rnd, version=None, status="passed", status_words="Passed", engine="gmsh",
              worker_mode="fix", parent=None, seconds=41.0, summary=f"{level} level, round {rnd}: {cells:,} cells.",
              checks=[], fails=0, facts={"cells": cells, "base_size_mm": base, "worst_shape": worst, "under_floor": 0})


#: round 1, the block family's first tries as fam-modes' run had them
R1 = [_level(1, 2104, rnd=1, level="coarse", base=4.55, worst=0.212),
      _level(2, 3828, rnd=1, level="medium", base=3.5, worst=0.186),
      _level(3, 6712, rnd=1, level="fine", base=2.69, worst=0.094)]
#: round 2: the same fix on every level
R2 = [_level(4, 2395, rnd=2, level="coarse", base=4.55, worst=0.237),
      _level(5, 4120, rnd=2, level="medium", base=3.5, worst=0.201),
      _level(6, 7301, rnd=2, level="fine", base=2.69, worst=0.135)]


def _family(rounds):
    return {"id": STUDY, "kind": "family", "name": "Block family", "status": "running", "worker_mode": "fix",
            "budget": {"builds": 6, "used": 3 * rounds},
            "rounds": [{"n": r, "why": "first tries" if r == 1 else "the same fix on every level",
                        "workers": [{"build": 3 * (r - 1) + k, "state": "done"} for k in (1, 2, 3)]}
                       for r in range(1, rounds + 1)]}


ROUND1_WAKE = "The family's round 1 is done: 3 builds."
ROUND2_WAKE = "The family's round 2 is done: the same fix on every level."
QUOTE = ("Round 1 came to 2,104, 3,828 and 6,712 cells. With the same fix on every level, round 2 came to 2,395, "
         "4,120 and 7,301. Medium to fine was 1.75 in round 1 (#2 to #3) and 1.77 now.")


@pytest.fixture(autouse=True)
def talk_effort(monkeypatch):
    import meshpipeline.settings.providers as provcfg
    monkeypatch.setattr(provcfg, "ENGINEER_TALK_EFFORT", "medium")


@pytest.fixture
def block(monkeypatch):
    reg, led, _screen = install(monkeypatch, builds=list(R1))
    for mod in (BUILDS_TOOLS, PF):
        monkeypatch.delitem(sys.modules, mod, raising=False)
        importlib.import_module(mod)
    pf = sys.modules[PF]
    held = {"studies": [_family(1)], "card": None}
    monkeypatch.setattr(pf, "_studies", lambda sid: held["studies"])
    monkeypatch.setattr(pf, "_card", lambda sid: held["card"])
    return led, held


def _session(tmp_path, eng):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    s = session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())
    s.session_id = SID
    s.role = "lead"
    return s


def _round_two(led, held, *, rebuild_1=True, replace_3=True):
    """Round 2 lands: three new levels; #1 rebuilt in place (its count changes); #3 replaced and gone from the list."""
    for b in R2:
        n = led.reserve_build(led.PART, parent=None, study_id=STUDY, round=2, started_by="study", worker_mode="fix",
                              engine="gmsh")
        assert n == b["number"]
        led.finish_build(led.PART, n, status="passed", status_words="Passed", facts=b["facts"], summary=b["summary"])
    if rebuild_1:
        led.finish_build(led.PART, 1, status="passed", facts={**R1[0]["facts"], "cells": 2250}, summary="Rebuilt.")
    if replace_3:
        rows = led.rows[led.PART] if hasattr(led, "rows") and led.PART in led.rows else None
        if rows is not None:
            rows.pop(3, None)
        else:                                               # (a ledger with its own list)
            led.builds = [b for b in led.builds if getattr(b, "number", None) != 3]
    held["studies"] = [_family(2)]


def _two_rounds(tmp_path, block, final):
    led, held = block
    eng = Recorded([reply(("reply", {"message": "Round 1 is in: 2,104, 3,828 and 6,712 cells.",
                                     "about_run": "question"})),
                    *final])
    s1 = _session(tmp_path, eng)
    out = asyncio.run(s1.talk(ROUND1_WAKE))
    assert out.messages[-1] == "Round 1 is in: 2,104, 3,828 and 6,712 cells."
    assert s1.t["number_refusals"] == 0
    s1.save()
    _round_two(led, held)
    assert 3 not in [b.number if hasattr(b, "number") else b["number"] for b in led.list_builds(led.PART)]
    s2 = _session(tmp_path, eng)                            # the next wake: the lead's record brought back
    return s2, asyncio.run(s2.talk(ROUND2_WAKE)), eng


def test_round_one_counts_quoted_after_round_two_are_accepted(tmp_path, block):
    s2, out, _eng = _two_rounds(tmp_path, block, [reply(("reply", {"message": QUOTE, "about_run": "question"}))])
    assert out.messages[-1] == QUOTE                        # said as Opus wrote it
    assert s2.t["number_refusals"] == 0 and not s2.t.get("unchecked_numbers")


def test_round_one_counts_stay_when_the_conversation_does_not(tmp_path, block):
    """The record's own memory, not the conversation: with round 1's turn gone from the messages, its counts (and #3,
    replaced since) still pass, and the ratio against the replaced level too."""
    led, held = block
    eng = Recorded([reply(("reply", {"message": "Round 1 is in.", "about_run": "question"})),
                    reply(("reply", {"message": QUOTE, "about_run": "question"}))])
    s1 = _session(tmp_path, eng)
    asyncio.run(s1.talk(ROUND1_WAKE))
    s1.save()
    rec = json.loads(s1.path.read_text(encoding="utf-8"))
    assert {2104.0, 3828.0, 6712.0} <= set(rec["facts_seen"]["numbers"])
    rec["messages"] = []                                    # a new thread (a purpose change starts one)
    s1.path.write_text(json.dumps(rec), encoding="utf-8")
    _round_two(led, held)
    s2 = _session(tmp_path, eng)
    out = asyncio.run(s2.talk(ROUND2_WAKE))
    assert out.messages[-1] == QUOTE
    assert s2.t["number_refusals"] == 0
    assert 3 in s2.t["part_builds"]                         # the replaced level is still a build of the part


def test_a_replaced_level_by_its_number_is_not_refused_as_missing(tmp_path, block):
    said = "Mesh 3, the fine level of round 1, came to 6,712 cells; it was replaced by #6 at 7,301."
    s2, out, _eng = _two_rounds(tmp_path, block, [reply(("reply", {"message": said, "about_run": "question"}))])
    assert out.messages[-1] == said
    assert s2.t["number_refusals"] == 0


def test_a_rebuilt_level_keeps_both_its_counts(tmp_path, block):
    said = "#1 was rebuilt in place: 2,104 cells before, 2,250 now."
    s2, out, _eng = _two_rounds(tmp_path, block, [reply(("reply", {"message": said, "about_run": "question"}))])
    assert out.messages[-1] == said
    assert s2.t["number_refusals"] == 0


def test_after_two_rounds_a_figure_in_no_data_is_still_refused(tmp_path, block):
    wrong = "Round 1 came to 2,104, 3,828 and 9,931 cells."
    s2, out, _eng = _two_rounds(tmp_path, block, [
        reply(("reply", {"message": wrong, "about_run": "question"})),
        reply(("reply", {"message": QUOTE, "about_run": "question"}))])
    refused = [json.loads(m["content"]) for m in s2.live if m.get("role") == "tool" and m.get("name") == "reply"]
    assert refused[-2].get("numbers_not_found") == ["9,931"]
    assert out.messages[-1] == QUOTE
