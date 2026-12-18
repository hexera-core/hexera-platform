# Responsibility: Review 1's five must-fix items, each proven: no second reviewer after the engineer delivers; a change
# starts from the delivered mesh's settings; no unchecked number ever reaches the user; under the floor goes out only
# with a fix tried (or a cap hit) and the spot named; the engineer answers during a run and at the plan step.
# Boundaries: real gmsh builds on synthetic parts where a build is needed; recorded model replies; fakes for the
# database and the queue.
# Collaborates with: meshpipeline.pipeline.graph, meshpipeline.agents.reviewer.visual, meshpipeline.engineer.*,
# meshpipeline.application.engineer_chat, meshpipeline.api.v1.chat, meshpipeline.agents.intake.message.
from __future__ import annotations

import asyncio
import contextlib
import json
import time
from types import SimpleNamespace

import pytest

from meshpipeline.engineer import numbers as NUM
from meshpipeline.engineer.ports import Recorded, reply

JOB = "00000000-0000-0000-0000-0000000000aa"
gmsh_needed = pytest.mark.skipif(not __import__("importlib").util.find_spec("gmsh"), reason="gmsh")


def _engineer_ws(tmp_path):
    (tmp_path / "quality.json").write_text(json.dumps({"fea": {"made_by": "engineer", "floor": {"met": True}}}))
    return str(tmp_path)


# ------------------------------------------------------------------------------- 1. no second reviewer
def test_an_engineer_mesh_never_meets_the_old_reviewer(tmp_path, monkeypatch):
    from meshpipeline.agents.reviewer import visual
    from meshpipeline.pipeline import graph
    state = {"executor_success": True, "openfoam_workspace": _engineer_ws(tmp_path), "retry_count": 0,
             "job_id": "j1", "requirement_caveats": [{"what": "a near miss"}]}
    # no ladder retry, no other engine, no better-earlier swap: straight to the step that records its verdict
    assert graph.route_after_executor(state) == "node_reviewer"

    def no_voice(*a, **k):
        raise AssertionError("the old reviewer spoke")
    monkeypatch.setattr(visual, "execution_publisher", no_voice)
    monkeypatch.setattr(visual, "run_unified_review", no_voice)
    got = asyncio.run(visual.node_reviewer(state))
    assert got["reviewer_verdict"] == "PASS" and got["reviewer_feedback"] == "" and not got["reviewer_rebuild_required"]
    assert got["reviewer_axis_findings"] == []
    # whatever else is set (a dispute asking for a rebuild, a failing verdict), the run ends on the engineer's review
    after = {**state, **got, "reviewer_verdict": "FAIL", "user_dispute": {"mode": "rebuild"}}
    assert graph.route_after_reviewer(after) == "__end__"
    # a mesh the engineer did not make is untouched by this
    assert not graph.engineer_delivered({**state, "openfoam_workspace": str(tmp_path / "other")})


# ----------------------------------------------------------------- 2. the delivered mesh's settings stay set
@gmsh_needed
def test_the_next_change_starts_from_the_delivered_mesh_not_a_worse_try(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, decide, derived, session
    cad = SP.two_blocks(tmp_path)
    line = {"id": "A1", "says": "about 6 mm", "kind": "asked",
            "measure": {"what": "element_size", "where": ["all"]}, "target": 6.0, "tolerance_pct": 10}

    def size(mm):
        return ("set_size", {"where": ["all"], "size_mm": mm, "sources": {"size_mm": derived(f"try {mm} mm")}})
    eng = Recorded([
        reply(size(6.0), ("state_plan", {"message": "Blocks at about 6 mm.", "acceptance": [line]}), ("build", {})),
        reply(("look_views", {"show": ["iso"]})),
        reply(decide("rebuild", "try a little coarser"), size(7.0), ("build", {})),     # worse on A1: not the best
        reply(("look_views", {"show": ["iso"]})),
        reply(decide("deliver")),
        reply(("report", {"message": "Done."})),
    ])
    s = session(tmp_path, cad, eng, checker_passes())
    out = asyncio.run(s.turn("about 6 mm"))
    assert out.delivered == "b1" and s.s["builds"]["b2"]["controls"] != s.s["builds"]["b1"]["controls"]
    # the commands left set are the delivered mesh's, so the next change starts from what the user has
    assert s.s["controls"] == s.s["builds"]["b1"]["controls"]
    assert [c["size_mm"] for c in s.s["controls"] if c.get("op") == "size"] == [6.0]


# ---------------------------------------------------------------------------------- 3. numbers are honest
def test_small_whole_sizes_and_scale_words_are_checked():
    assert NUM.unknown("Body 8 mm, holes 4 mm, 5 holes, 2 elements through.", [4.0]) == ["8"]
    assert NUM.unknown("About 30% fewer, 2x coarser.", [4.0]) == ["30", "2"]
    # "0.1 million" is a hundred thousand, never the 0.1 floor
    assert NUM.unknown("From about 63,000 to about 0.1 million elements.", [0.1, 63000.0, 67184.0]) == ["0.1 million"]
    assert NUM.unknown("About 67 thousand elements.", [67184.0]) == []


@gmsh_needed
def test_the_part_facts_pool_holds_sizes_a_person_quotes_never_coordinates(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    s = session(tmp_path, SP.two_blocks(tmp_path), Recorded([]), checker_passes())
    sizes = s._part_sizes()
    assert 20.0 in sizes                                          # a block's size
    assert 400.0 not in sizes and 40.0 not in sizes               # a face's area, a box corner's coordinate
    assert NUM.unknown("The blocks are 20 mm; holes 2.37 mm.", s._allowed_numbers("reply")) == ["2.37"]


def _delivered_and_a_try(s):
    """A record with one delivered mesh (b1) and a later try nobody was given (b2)."""
    s.s["builds"] = {"b1": {"elements": 22398, "controls": [], "turn": 1},
                     "b2": {"elements": 31007, "controls": [], "turn": 1}}
    s.s["delivered"] = "b1"
    s.s["turns"] = [{"delivered": "b1", "builds": ["b1", "b2"]}]


@gmsh_needed
def test_a_reply_quotes_only_meshes_the_user_was_given(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    eng = Recorded([
        reply(("reply", {"message": "The last try had 31,007 elements."})),            # a try: refused
        reply(("reply", {"message": "The mesh you have has 22,398 elements."})),
    ])
    s = session(tmp_path, SP.two_blocks(tmp_path), eng, checker_passes())
    _delivered_and_a_try(s)
    out = asyncio.run(s.talk("how many elements?"))
    tool = [m for m in eng.requests[1][0] if m.get("role") == "tool"][-1]
    assert "31,007" in tool["content"]
    assert out.messages == ["The mesh you have has 22,398 elements."]


@gmsh_needed
def test_after_two_refusals_the_invented_numbers_never_reach_the_user(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    bad = reply(("reply", {"message": "About 111,000 elements at 8.49 mm, our default.",
                           "plan": "8.49 mm everywhere, about 111k elements."}))
    eng = Recorded([bad, bad, bad])
    s = session(tmp_path, SP.two_blocks(tmp_path), eng, checker_passes())
    _delivered_and_a_try(s)
    out = asyncio.run(s.talk("how many elements will it be?"))
    said = " ".join(out.messages)
    assert "111" not in said and "8.49" not in said, said
    assert "22,398" in said                                       # the record-only reply
    assert not s.s.get("card_plan")
    kept = s.s["turns"][-1]["unchecked_numbers"][-1]
    assert kept["numbers"] and kept["sent"] == said


# ------------------------------------------------------------------------- 4. under the floor: a fix first
def test_the_gate_never_refuses_a_valid_engineer_mesh_past_the_shape_limit():
    # #1130 (16 Dec): the fix-first rule lives in the engineer's loop (the next test); the delivery gate fails only an
    # invalid element
    from meshpipeline.engines.gmsh.gmsh_runner import quality_shortfalls
    low = {"min_sicn": 0.05, "quality_bar": "fea"}
    told = {"checked_in_loop": True, "met": False, "note": "one spot at F28: 0.05"}
    assert quality_shortfalls({**low, "fea": {"made_by": "engineer", "floor": told}}) == []      # nothing spent
    spent = {**told, "spent": "a fix for the quality floor was tried"}
    assert quality_shortfalls({**low, "fea": {"made_by": "engineer", "floor": spent}}) == []
    assert quality_shortfalls({**low, "min_sicn": -0.01, "fea": {"made_by": "engineer", "floor": spent}})


@gmsh_needed
def test_an_under_floor_mesh_goes_out_when_opus_decides_with_a_note_to_weigh_and_its_spot_named(tmp_path):
    # (integration, 18 Dec: elements past the shape limit with rebuilds left are a note Opus weighs, not a refusal;
    # the rebuild cap is the rail)
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, decide, derived, session
    cad = SP.two_blocks(tmp_path)

    def strict(rec, facts):
        # the product's check catches every build (as a worst element of 0.0003 at F3 would be caught)
        return [{"what": "element quality (SICN)", "measured": 0.0003, "floor": 0.1, "op": ">=",
                 "where": {"touches": ["F3"]}, "under_floor": 2}]
    line = {"id": "A1", "says": "about 5 mm", "kind": "asked",
            "measure": {"what": "element_size", "where": ["all"]}, "target": 5.0, "tolerance_pct": 40}
    eng = Recorded([
        reply(("set_size", {"where": ["all"], "size_mm": 5.0, "sources": {"size_mm": derived("20 mm / 4")}}),
              ("state_plan", {"message": "5 mm everywhere.", "acceptance": [line]}), ("build", {})),
        reply(decide("deliver")),                                  # look at it first
        reply(decide("deliver")),                                  # the review's send-back, with the note
        reply(decide("deliver")),                                  # delivered
    ], when_empty=reply(("report", {"message": "Done: 5 mm everywhere."})))
    s = session(tmp_path, cad, eng, checker_passes(), rounds=6)
    s.final_check = strict
    out = asyncio.run(s.turn("5 mm"))
    said = json.dumps([m for r in eng.requests for m in r[0] if m.get("role") == "tool"])
    assert "no fix was tried at those spots yet" in said and "0.0003" in said and "your call" in said
    assert "Try a fix there first" not in said
    t = s.s["turns"][-1]
    assert {d["action"] for d in t["decisions"]} == {"deliver"} and t["rebuilds"] == 0
    assert not t.get("stopped_by")
    report = out.messages[-1]
    assert report.startswith("Done: 5 mm everywhere.") and "0.0003" in report and "F3" in report


# ------------------------------------------------------------------------------------------ 5. one voice
def _session(**kw):
    gate = {"approval": {"payload": {"mesh_engine": "gmsh"}, "status": "awaiting_confirmation", "expires_at": time.time() + 600}}
    return SimpleNamespace(id="00000000-0000-0000-0000-000000000001", purpose="structural", dimensionality="3D",
                           intake_patches=[], intake_gate=gate, user_notes=[], job_id=None, messages=[],
                           request_txt="mesh it", geometry_source=None, owner_id="u1", **kw)


class _Repo:
    def __init__(self, held):
        self.held = held

    async def get_for_owner(self, db, sid, owner, organization_id=None):
        return self.held

    async def get_for_update(self, db, sid):
        return self.held

    async def append_message(self, db, sid, role, content, extra=None):
        self.held.messages.append({"role": role, "content": content})

    async def set_intake_gate(self, db, sid, gate):
        self.held.intake_gate = gate


@contextlib.asynccontextmanager
async def _db():
    async def commit():
        return None
    yield SimpleNamespace(commit=commit)


def test_a_message_while_the_run_is_going_is_the_engineers_and_writes_no_record(monkeypatch):
    from meshpipeline.agents.intake import message as msg
    from meshpipeline.agents.intake import reply_writer as RW
    from meshpipeline.api.v1 import chat
    from meshpipeline.application import engineer_chat as EC

    held = _session()

    async def _accept(inbound, **k):
        return SimpleNamespace(status=msg.MessageStatus.already_dispatched, session=held, answered=False,
                               write_reply="", previous_run=None, reply="The run is going.", job_id=JOB,
                               awaiting_confirmation=False)

    async def _never(*a, **k):
        raise AssertionError("the old reply writer answered")

    asked = []
    monkeypatch.setattr(msg, "accept", _accept)
    monkeypatch.setattr(chat, "get_db", _db)
    monkeypatch.setattr(RW, "while_running", _never)
    monkeypatch.setattr(EC, "applies", lambda s: True)
    monkeypatch.setattr(EC, "ask", lambda s, **k: asked.append(k) or "key9")
    from meshpipeline.persistence.repositories import session_repository
    monkeypatch.setattr(session_repository, "SessionRepository", lambda: _Repo(held))
    body = SimpleNamespace(session_id=held.id, content="how is it going?", faces=None, attachments=None)
    got = asyncio.run(chat.chat_message(body, owner_id="u1", organization_id="o1", plan="free"))
    assert got.engineer_reply == "key9" and got.reply_later and got.done and str(got.job_id) == JOB
    assert asked and asked[0]["running"] is True

    # the worker answers from the record as it stands and never writes it back (the run owns it): the message is kept
    # beside the record instead (review 2: test_engineer_review_2.py follows it into the record)
    from meshpipeline.engineer import record as REC
    saved, seen, kept = [], {}, []
    monkeypatch.setattr(REC, "restore", lambda sid, here: None)
    monkeypatch.setattr(REC, "save", lambda here, sid: saved.append(sid))
    monkeypatch.setattr(REC, "add_midrun", lambda here, sid, note, **k: kept.append(note) or True)
    answers = []
    monkeypatch.setattr(REC, "add_answer", lambda here, sid, nid, answer, chat, pictures=None, **k:
                        answers.append((nid, answer)) or True)

    async def _talk(here, **k):
        seen.update(k)
        return "It is still going: 2 of 4 steps done.", "a plan", {"id": "m1", "words": "how is it going?"}, False
    monkeypatch.setattr(EC, "_talk", _talk)
    monkeypatch.setattr(EC, "_write_owed", lambda sid, row: seen.setdefault("owed", row))
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "key9"})
    assert EC.run_talk(session_id="s1", owner_id="u1", key="key9", text="how is it going?", running=True) == \
        {"status": "done"}
    assert seen["running"] is True and saved == [] and seen["owed"]["plan"] == ""
    # kept the moment it was sent, before the answer (live run 4); the answer joins it after
    assert len(kept) == 1 and kept[0]["words"] == "how is it going?" and kept[0]["answer"] == ""
    assert seen["owed"]["note"] == kept[0]["id"] and answers == [(kept[0]["id"], "")]


def test_running_talk_offers_only_looks_and_a_reply():
    from meshpipeline.engineer import tools as TL
    names = {t["function"]["name"] for t in TL.TALK_RUNNING}
    assert "reply" in names and not any(n.startswith("set_") or n in ("build", "state_plan", "ask_user")
                                        for n in names)


@pytest.mark.parametrize("words", ["wait", "maybe", "can we proceed?"])
def test_at_the_plan_step_the_engineer_answers_what_had_fixed_lines(monkeypatch, words):
    import logging

    from meshpipeline.agents.intake import message as msg
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application import engineer_chat as EC
    monkeypatch.setattr(EC, "applies", lambda s: True)

    async def no_model(*a, **k):
        return None
    from meshpipeline.agents.intake import plan_go as PG
    monkeypatch.setattr(PG, "_ask", no_model)
    held = _session()
    held.messages = [{"role": "assistant", "content": "Here is the plan."}, {"role": "user", "content": words}]
    inbound = msg.InboundMessage(session_id=held.id, owner_id="u1", content=words, organization_id="o1")
    got = asyncio.run(msg._settle(inbound, None, gate=dict(held.intake_gate), locked=held,
                                  messages=list(held.messages), revision="r1", session_repo=_Repo(held),
                                  logger=logging.getLogger("t")))
    lines = [m["content"] for m in held.messages if m["role"] == "assistant"][1:]
    assert got.status is msg.MessageStatus.plan_question and not got.reply, (words, got)
    assert not lines and PT.ASK_LINE not in lines and PT.HOLD_LINE not in lines
