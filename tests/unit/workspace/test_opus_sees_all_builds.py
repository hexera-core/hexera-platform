# Responsibility: Verify that Opus sees every build of the part the moment it exists, and that its number check takes any
#   figure from data Opus was given (live 18 Dec, "Shaft family v1": "how many cells did 4 and 5 come to" - Opus read
#   83,810 and 313,279 with look_build and the check refused both, because they were the family's builds, not the
#   chat's own job's). Inside the real engineer session (engineer/session.py through ws_registry): the family lead has
#   no build of its own; the part's builds, its family, its card and its check list come from the in-memory ledger and
#   stand-ins for the study engine and the card record.
# Boundaries: recorded model replies (no model); the synthetic plate part; no database, no object store.
from __future__ import annotations

import asyncio
import importlib
import json
import sys

import pytest
from tests.unit.workspace.test_chat_fakes import _b, install

from meshpipeline.engineer.ports import Recorded, reply

SID = "dde2526d-0000-4967-bf69-1e4f00cdd653"
PF = "meshpipeline.engineer.ws_tools.part_facts"
BUILDS_TOOLS = "meshpipeline.engineer.ws_tools.builds"
STUDY = "st_3659d320a16a45f1879fd366"


def _member(n, cells, *, rnd, base, smin, smax, summary):
    return _b(n, study_id=STUDY, round=rnd, version="Shaft family v1.0", status="notes", status_words="Passed with notes",
              engine="gmsh", worker_mode="as_set", parent=None, seconds=175.1, summary=summary, checks=[], fails=0,
              facts={"cells": cells, "growth": 1.3, "base_size_mm": base, "size_min_mm": smin, "size_max_mm": smax,
                     "worst_shape": 0.039})


#: the live family's three members, as the ledger held them on dev (their real numbers)
MEDIUM = _member(2, 160050, rnd=1, base=2.5, smin=0.30, smax=4.10, summary="Medium member: 160,050 cells.")
COARSE = _member(4, 83810, rnd=2, base=3.637193, smin=0.3994, smax=5.775,
                 summary="Coarse member built once as set: 83,810 cells against the ~72,849 aimed for.")
FINE = _member(5, 313279, rnd=2, base=1.737153, smin=0.2035, smax=2.984,
               summary="Fine member built once as set: 313,279 cells (cap 549,250).")
FAMILY = {"id": STUDY, "kind": "family", "name": "Shaft family v1", "status": "ended", "worker_mode": "as_set",
          "aim": None, "budget": {"builds": 3, "used": 3}, "card_numbers": ["cells", "worst_shape"],
          "rounds": [{"n": 1, "why": "the medium member", "workers": [{"build": 2, "state": "done", "doing": "x"}]},
                     {"n": 2, "why": "coarse and fine at 1.30", "workers": [{"build": 4, "state": "done"},
                                                                             {"build": 5, "state": "done"}]}]}
CARD = {"id": "c1", "revision": 4, "kind": "family", "title": "Mesh family · Shaft", "state": "approved",
        "rows": [["Members", "coarse, medium, fine"], ["Step", "1.30 per direction"]],
        "started": {"study_id": STUDY}}
QUESTION = "how many cells did 4 and 5 come to"
ANSWER = "#4 (coarse) came to 83,810 cells, against the 72,849 it was aimed at. #5 (fine) came to 313,279."


@pytest.fixture(autouse=True)
def talk_effort(monkeypatch):
    import meshpipeline.settings.providers as provcfg
    monkeypatch.setattr(provcfg, "ENGINEER_TALK_EFFORT", "medium")


@pytest.fixture
def family(monkeypatch):
    """The real registry with part_facts loaded fresh, the ledger holding the family, the family and its card."""
    reg, led, _screen = install(monkeypatch, builds=[MEDIUM, COARSE, FINE])
    for mod in (BUILDS_TOOLS, PF):          # (loaded fresh: their tools and hooks go into this test's registry)
        monkeypatch.delitem(sys.modules, mod, raising=False)
        importlib.import_module(mod)
    pf = sys.modules[PF]
    held = {"studies": [FAMILY], "card": CARD}
    monkeypatch.setattr(pf, "_studies", lambda sid: held["studies"])
    monkeypatch.setattr(pf, "_card", lambda sid: held["card"])
    return led, held


def _session(tmp_path, eng, role="lead"):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    s = session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())
    s.session_id = SID
    s.role = role
    return s


def _results(s, name):
    return [json.loads(m["content"]) for m in s.live if m.get("role") == "tool" and m.get("name") == name]


def _inputs(eng, i):
    """The code-written user turns of request i (the turn's input and any note between calls)."""
    msgs = eng.requests[i][0]
    return "\n".join(m["content"] if isinstance(m.get("content"), str) else
                     " ".join(p.get("text", "") for p in m["content"] if isinstance(p, dict))
                     for m in msgs if m.get("role") == "user")


# ------------------------------------------------------------------------------------------- the live question, fixed
def test_family_how_many_cells_did_4_and_5_come_to_gets_the_real_counts(tmp_path, family):
    eng = Recorded([reply(("reply", {"message": ANSWER, "about_run": "question"}))])
    s = _session(tmp_path, eng)
    assert s.s["builds"] == {}                                  # the family's lead built nothing itself
    out = asyncio.run(s.talk(QUESTION))
    assert out.messages[-1] == ANSWER                           # said as Opus wrote it, the real counts
    assert s.t["number_refusals"] == 0 and not s.t.get("unchecked_numbers")
    said = _inputs(eng, 0)
    # every member of the family was in the turn's input, with its measured numbers, before Opus answered
    for n, cells in ((2, 160050), (4, 83810), (5, 313279)):
        assert f"#{n} · Passed with notes" in said and f'"cells": {cells}' in said
    assert "FAMILY “Shaft family v1”" in said and "coarse and fine at 1.30" in said
    assert "THE CARD: “Mesh family · Shaft” (revision 4, approved with its Proceed button" in said
    assert "Step: 1.30 per direction" in said


def test_numbers_read_with_look_build_are_accepted_even_without_the_turn_facts(tmp_path, family, monkeypatch):
    """The live path exactly: Opus reads #4 and #5 with look_build, then says their counts, rounded or not - and in a
    later turn too (the record keeps what Opus was given)."""
    from meshpipeline.engineer import ws_registry as WR
    monkeypatch.setitem(WR._hooks, "turn_facts", [])
    eng = Recorded([reply(("look_build", {"number": 4}), ("look_build", {"number": 5})),
                    reply(("reply", {"message": "#4 came to 83.8 k cells and #5 to 313 k.", "about_run": "question"})),
                    reply(("reply", {"message": "Exactly: #4 has 83810 and #5 has 313279.", "about_run": "question"}))])
    s = _session(tmp_path, eng)
    out = asyncio.run(s.talk(QUESTION))
    assert out.messages[-1] == "#4 came to 83.8 k cells and #5 to 313 k."
    assert s.t["number_refusals"] == 0
    s2 = _session(tmp_path, eng)                                # the next message: the record brought back
    out = asyncio.run(s2.talk("u cant read them?"))
    assert out.messages[-1] == "Exactly: #4 has 83810 and #5 has 313279."
    assert s2.t["number_refusals"] == 0


# ------------------------------------------------------------------------------------------------- still a real check
def test_a_number_in_no_data_is_still_refused_and_a_refusal_never_makes_it_allowed(tmp_path, family):
    eng = Recorded([reply(("reply", {"message": "#4 came to 91,000 cells.", "about_run": "question"})),
                    reply(("reply", {"message": "#4 came to 91,000 cells, as I said.", "about_run": "question"})),
                    reply(("reply", {"message": ANSWER, "about_run": "question"}))])
    s = _session(tmp_path, eng)
    out = asyncio.run(s.talk(QUESTION))
    refusals = _results(s, "reply")[:2]
    assert all(r.get("numbers_not_found") == ["91,000"] for r in refusals)
    assert "nor in anything a tool or this turn's input gave you" in refusals[0]["refused"]
    assert out.messages[-1] == ANSWER


def test_a_ratio_between_two_family_members_is_accepted(tmp_path, family):
    msg = "#5 has about 3.74 times the cells of #4, and #2 sits between them at 160,050."
    eng = Recorded([reply(("reply", {"message": msg, "about_run": "question"}))])
    s = _session(tmp_path, eng)
    assert asyncio.run(s.talk("how do they step")).messages[-1] == msg


def test_a_member_said_as_mesh_5_is_not_refused_as_a_mesh_the_user_never_had(tmp_path, family):
    msg = "Mesh 5 is the fine member, with 313,279 cells."
    eng = Recorded([reply(("reply", {"message": msg, "about_run": "question"}))])
    s = _session(tmp_path, eng)
    assert asyncio.run(s.talk("which is the fine one")).messages[-1] == msg
    assert s.t["number_refusals"] == 0


def test_a_mesh_number_no_build_has_is_still_refused(tmp_path, family):
    eng = Recorded([reply(("reply", {"message": "Mesh 9 is the finest.", "about_run": "question"})),
                    reply(("reply", {"message": "#5 is the finest.", "about_run": "question"}))])
    s = _session(tmp_path, eng)
    assert asyncio.run(s.talk("which is finest")).messages[-1] == "#5 is the finest."
    assert "Builds list has no #9" in _results(s, "reply")[0]["refused"]


def test_size_bounds_are_held_to_the_member_the_reply_names(tmp_path, family):
    # (2.5 is a number of the part - the medium member's base size - so only the bound check can catch it)
    eng = Recorded([reply(("reply", {"message": "#5's largest elements are 2.5 mm.", "about_run": "question"})),
                    reply(("reply", {"message": "#5's largest elements are 2.98 mm.", "about_run": "question"}))])
    s = _session(tmp_path, eng)
    out = asyncio.run(s.talk("how big are the elements in 5"))
    assert "largest element measures 2.984 mm" in _results(s, "reply")[0]["refused"]
    assert out.messages[-1] == "#5's largest elements are 2.98 mm."


# --------------------------------------------------------------------------------- said once, again when it changes
def test_each_fact_is_said_once_and_again_when_it_changes(tmp_path, family):
    led, held = family
    eng = Recorded([reply(("reply", {"message": "Fine.", "about_run": "question"}))] * 3)
    asyncio.run(_session(tmp_path, eng).talk("hi"))
    asyncio.run(_session(tmp_path, eng).talk("hi again"))
    second = eng.requests[1][0][-1]["content"]
    assert "THE PART'S FACTS" not in second                     # nothing changed: nothing said again
    led.finish_build(led.PART, 5, status="passed", facts={**FINE["facts"], "worst_shape": 0.11},
                     summary="Fine member, reworked: 313,279 cells.")
    held["card"] = None
    asyncio.run(_session(tmp_path, eng).talk("and now"))
    third = eng.requests[2][0][-1]["content"]
    assert "#5 · Passed" in third and '"worst_shape": 0.11' in third
    assert "#4 ·" not in third and "FAMILY" not in third       # unchanged ones are not said again


def test_a_build_that_appears_while_opus_works_is_said_before_its_next_call(tmp_path, family):
    led, _held = family

    def first(messages):
        n = led.reserve_build(led.PART, parent=5, study_id=None, round=None, started_by="user", worker_mode=None,
                              engine="gmsh")
        led.finish_build(led.PART, n, status="passed", facts={"cells": 401234}, summary="A rebuild of #5.")
        return reply(("look_builds", {}))

    eng = Recorded([first, reply(("reply", {"message": "#6 came to 401,234 cells.", "about_run": "question"}))])
    s = _session(tmp_path, eng)
    out = asyncio.run(s.talk("anything new"))
    note = eng.requests[1][0][-1]
    assert note["role"] == "user" and "new or changed while you worked" in note["content"]
    assert '#6 · Passed' in note["content"] and "#4 ·" not in note["content"]
    assert out.messages[-1] == "#6 came to 401,234 cells."


def test_a_study_worker_sees_the_part_facts_too(tmp_path, family):
    s = _session(tmp_path, Recorded([]), role="worker")
    s.t = {}
    said = asyncio.run(s._part_news())
    assert "#2 ·" in said and "#4 ·" in said and "#5 ·" in said and "FAMILY “Shaft family v1”" in said
    assert s.t["part_builds"] == [2, 4, 5] and sorted(s.t["part_counts"]) == [83810.0, 160050.0, 313279.0]


def test_a_part_with_no_session_id_says_no_part_facts(tmp_path, family):
    s = _session(tmp_path, Recorded([]))
    s.session_id = ""
    s.t = {}
    assert asyncio.run(s._part_news()) == "" and s.t["part_builds"] == []


def test_a_source_that_cannot_be_read_leaves_the_rest(tmp_path, family, monkeypatch):
    pf = sys.modules[PF]

    def broken(sid):
        raise RuntimeError("study engine down")
    monkeypatch.setattr(pf, "_studies", broken)
    s = _session(tmp_path, Recorded([]))
    s.t = {}
    said = asyncio.run(s._part_news())
    assert "#4 ·" in said and "FAMILY" not in said and "THE CARD" in said
