# Responsibility: The addendum's proof C: the loop's stop rules (the same complaint with no gain, a fix already tried, the best kept only when better and no worse), the final code check inside the loop, every number said checked against the record, the record brought back on another worker, the strict delivery bar, the panel's numbers, and an FEA solid's chat and closing being the engineer's alone.
# Boundaries: real gmsh builds on synthetic parts where a build is needed; recorded model replies; a dict for the object store; no database.
# Collaborates with: meshpipeline.engineer.*, meshpipeline.engines.fea_engineer, meshpipeline.application.engineer_chat, meshpipeline.api.v1.chat, tests/unit/engineer/recorded.py.
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from meshpipeline.engineer import acceptance as ACC
from meshpipeline.engineer import numbers as NUM
from meshpipeline.engineer.ports import Recorded, reply


# ------------------------------------------------------------------------------------------------ pure rules
def test_a_worse_elsewhere_rebuild_never_replaces_the_best():
    best = {"A1": 0.4, "A2": 0.0, "floor": 0.0}
    assert not ACC.better({"A1": 0.1, "A2": 0.3, "floor": 0.0}, best)      # gained on A1, lost A2: no
    assert not ACC.better({"A1": 0.4, "A2": 0.0, "floor": 0.0}, best)      # no gain: no
    assert ACC.better({"A1": 0.1, "A2": 0.0, "floor": 0.0}, best)          # better on the failed line, no worse: yes


def test_numbers_are_read_as_written():
    got = [round(v, 3) for _raw, v, _tol in NUM.numbers_in("Done: 22,410 quadratic tets, median 1.56 mm, F12 and b3, "
                                                            "0.8k")]
    assert got == [22410.0, 1.56, 800.0]
    assert NUM.unknown("The mesh has 52,662 elements at 8.49 mm.", [16960.0, 2.0]) == ["52,662", "8.49"]
    assert NUM.unknown("16,960 elements, 3 holes.", [16960.0]) == []


# --------------------------------------------------------------------------------------------- the strict bar
def test_only_an_invalid_element_fails_an_engineer_mesh():
    # #1130 (16 Dec): elements past the shape limit are counted and said, never a refusal - whatever the loop's record
    # says; an invalid element (minSICN not above 0, or one the solver measure finds inverted) fails always
    from meshpipeline.engines.gmsh.gmsh_runner import quality_shortfalls
    low = {"min_sicn": 0.05, "quality_bar": "fea"}
    for floor in ({"checked_in_loop": True, "met": True}, {"checked_in_loop": True, "met": False, "note": ""},
                  {"checked_in_loop": True, "met": False, "note": "one spot at F28: 0.05",
                   "spent": "all 4 rebuilds used"}, {}):
        assert quality_shortfalls({**low, "fea": {"made_by": "engineer", "floor": floor}}) == []
    told = {"made_by": "engineer", "floor": {"checked_in_loop": True, "met": False, "note": "one spot at F28: 0.05",
                                             "spent": "all 4 rebuilds used"}}
    assert [m["key"] for m in quality_shortfalls({"min_sicn": 0.0, "quality_bar": "fea", "fea": told})] == ["min_sicn"]
    assert [m["key"] for m in quality_shortfalls({**low, "fea_inverted": 2, "fea": told})] == ["fea_inverted"]
    assert quality_shortfalls({"min_sicn": 0.2, "quality_bar": "fea", "fea": {"made_by": "engineer"}}) == []
    # a flow mesh keeps the CFD bar
    assert quality_shortfalls({"min_sicn": 0.001, "quality_bar": "cfd", "fea": {"made_by": "engineer"}})


def test_the_final_check_reads_the_shape_limit():
    # the build's shape figure (the corner scaled Jacobian): past the 0.1 limit is a catch for the engineer to try a
    # fix for; not above 0 or an inverted element is invalid
    from meshpipeline.engines.fea_engineer import final_check
    assert final_check({}, {"quality": {"min": 0.3, "inverted": 0}}) == []
    misses = final_check({}, {"quality": {"min": 0.0003, "inverted": 1}})
    assert [m["measured"] for m in misses] == [0.0003, 1]
    past = final_check({}, {"quality": {"min": 0.094, "inverted": 0}})
    assert [(m["floor"], m["op"]) for m in past] == [(0.1, ">=")] and "shape limit" in past[0]["what"]
    bad = final_check({}, {"quality": {"min": -0.2, "inverted": 0}})
    assert [(m["floor"], m["op"]) for m in bad] == [(0.0, ">")]
    assert final_check({}, {"quality": {}}) == []


# ------------------------------------------------------------------------------------------------ the panel
def test_the_panel_numbers_come_from_the_record(tmp_path):
    from meshpipeline.engines.fea_engineer import engineer_results, panel_numbers
    build = {"build_id": "b4", "elements": 21860, "numbers": {
        "elements": 21860, "kinds": {"tetrahedra": 21860}, "order": 2, "quality": {"min": 0.094},
        "under_floor": 3, "floor": 0.1, "size_mm": {"min": 0.31, "median": 1.36, "max": 3.9}, "growth": {"max": 1.7},
        "worst_elements": [{"at_mm": [1, 2, 3], "touches": ["F28"], "part": "P1"}]}}
    panel = panel_numbers(build)
    q = {"cells": 21860, "element_order": 2, "min_sicn": 0.094, "fea_inverted": 0, "quality_bar": "fea",
         "sicn_floor": 0.1, "fea": {"made_by": "engineer", "floor": {"checked_in_loop": True, "met": False,
                                                                       "note": "3 elements under 0.1 at F28"}},
         "engineer": {"panel": panel}}
    (tmp_path / "quality.json").write_text(json.dumps(q))
    got = engineer_results(tmp_path)
    assert got["panel"]["elements"] == 21860 and got["panel"]["element_words"] == "quadratic tets"
    assert got["panel"]["worst_shape"] == 0.094 and got["panel"]["under_floor"] == 3
    assert (got["panel"]["size_min_mm"], got["panel"]["size_median_mm"], got["panel"]["size_max_mm"]) == \
        (0.31, 1.36, 3.9)
    assert got["panel"]["growth_max"] == 1.7 and got["check"]["outcome"] == "note"
    # #1130: the scaled Jacobian at the 0.1 limit, only an inverted element gating; no minSICN row
    rows = {r["key"]: r for r in got["check"]["rows"]}
    assert set(rows) == {"fea_inverted", "fea_min_scaled_jacobian"} and got["panel"]["floor"] == 0.1
    assert rows["fea_min_scaled_jacobian"]["limit"] == 0.1 and not rows["fea_min_scaled_jacobian"]["gating"]
    assert rows["fea_inverted"]["gating"]
    from meshpipeline.engines import fea_results
    assert fea_results.results(tmp_path)["panel"] == got["panel"]


# --------------------------------------------------------------------------------------------- the record
class _Store:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, content_type=None, metadata=None):
        self.objects[object_key] = Path(local_path).read_bytes()

    def download_file(self, *, object_key, destination):
        Path(destination).write_bytes(self.objects[object_key])

    def exists(self, *, object_key):
        return object_key in self.objects

    def get_bytes(self, *, object_key):
        return self.objects[object_key]


def test_the_record_comes_back_whole_on_another_worker(tmp_path):
    from meshpipeline.engineer import record as REC
    a = tmp_path / "workerA" / "engineer"
    (a / "builds" / "b1").mkdir(parents=True)
    (a / "scene").mkdir()
    (a / "pictures").mkdir()
    (a / "scene" / "scene.json").write_text(json.dumps({"faces": [], "edges": [], "parts": []}))
    (a / "builds" / "b1" / "mesh_facts.json").write_text(json.dumps({"elements": 10}))
    (a / "builds" / "b1" / "mesh.msh").write_text("big mesh, stays with its job")
    (a / "pictures" / "L1.png").write_bytes(b"\x89PNG")
    record = {"said": ["Mesh this for a stress analysis, solid elements."], "delivered": "b1",
              "chat": [{"role": "user", "text": "hi", "time": 1.0}], "card_plan": "1 mm everywhere",
              "builds": {"b1": {"ok": True, "elements": 10, "facts_path": str(a / "builds" / "b1" / "mesh_facts.json"),
                                "mesh_path": str(a / "builds" / "b1" / "mesh.msh")}}}
    (a / "session.json").write_text(json.dumps(record))
    store = _Store()
    assert REC.save(a, "S1", store=store)
    b = tmp_path / "workerB" / "engineer"
    assert REC.restore("S1", b, store=store)
    back = json.loads((b / "session.json").read_text())
    for k in ("said", "delivered", "chat", "card_plan"):
        assert back[k] == record[k]
    # every path points at this worker's copy; the mesh itself is not in the record (it stays with its job)
    assert back["builds"]["b1"]["facts_path"] == str(b / "builds" / "b1" / "mesh_facts.json")
    assert back["builds"]["b1"]["mesh_path"] == ""
    assert (b / "scene" / "scene.json").exists() and (b / "pictures" / "L1.png").exists()
    assert not REC.restore("nobody", tmp_path / "c", store=store)


def test_ids_are_matched_when_the_part_is_read_again():
    from meshpipeline.engineer import record as REC
    old = {"diag_mm": 100, "faces": [{"id": "F3", "kind": "Cylinder", "area_mm2": 69.1, "centre_mm": [15, 2, 15]}],
           "edges": [{"id": "E7", "kind": "Circle", "length_mm": 17.3, "middle_mm": [15, 0, 15]}], "parts": []}
    new = {"diag_mm": 100, "faces": [{"id": "F9", "kind": "Plane", "area_mm2": 69.1, "centre_mm": [15, 2, 15]},
                                     {"id": "F4", "kind": "Cylinder", "area_mm2": 69.1, "centre_mm": [15, 2, 15]}],
           "edges": [{"id": "E2", "kind": "Circle", "length_mm": 17.3, "middle_mm": [15, 0, 15]}], "parts": []}
    ids = REC.match_ids(old, new)
    assert ids == {"F3": "F4", "E7": "E2"}
    assert REC.rename({"op": "size", "where": ["F3", "E7", "all"]}, ids) == {"op": "size", "where": ["F4", "E2", "all"]}


# ------------------------------------------------------------------------------------------- the chat route
def _session(**kw):
    gate = {"approval": {"payload": {"x": 1}, "status": "dispatched"}}
    return SimpleNamespace(id="00000000-0000-0000-0000-000000000001", purpose="structural", dimensionality="3D",
                           intake_patches=[], intake_gate=gate, user_notes=[], job_id=None, messages=[],
                           request_txt="mesh it", geometry_source=None, **kw)


def test_an_fea_solid_is_the_engineers_and_a_shell_is_not(monkeypatch):
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.application import shell_check
    monkeypatch.setattr(shell_check, "confirmed_choice", lambda sid, notes=None: ("solid", ""))
    assert EC.applies(_session())
    monkeypatch.setattr(shell_check, "confirmed_choice", lambda sid, notes=None: ("shell", ""))
    assert not EC.applies(_session())
    monkeypatch.setattr(shell_check, "confirmed_choice", lambda sid, notes=None: ("solid", ""))
    assert not EC.applies(SimpleNamespace(**{**vars(_session()), "purpose": "external aerodynamics"}))
    assert not EC.applies(SimpleNamespace(**{**vars(_session()), "intake_gate": {}}))      # no plan yet


@pytest.mark.parametrize("status", ["requirement", "plan_question", "after_a_run"])
def test_an_fea_solid_message_goes_to_the_engineer_never_the_old_replies(monkeypatch, status):
    import contextlib

    from meshpipeline.agents.intake import message as msg
    from meshpipeline.api.v1 import chat
    from meshpipeline.application import engineer_chat as EC

    held = _session()

    class _Repo:
        async def get_for_owner(self, db, sid, owner, organization_id=None):
            return held

        async def get_for_update(self, db, sid):
            return held

        async def append_message(self, db, sid, role, content, extra=None):
            held.messages.append({"role": role, "content": content})

        async def set_intake_gate(self, db, sid, gate):
            held.intake_gate = gate

    @contextlib.asynccontextmanager
    async def _db():
        async def commit():
            return None
        yield SimpleNamespace(commit=commit)

    async def _never(*a, **k):
        raise AssertionError("the old reply path was taken")

    kind = {"requirement": msg.MessageStatus.requirement, "plan_question": msg.MessageStatus.plan_question,
            "after_a_run": msg.MessageStatus.proceed}[status]

    async def _accept(inbound, **k):
        return SimpleNamespace(status=kind, session=held, answered=False, write_reply="", previous_run=None,
                               reply="", awaiting_confirmation=True)

    async def _brief(session, owner):
        return {"mesh_plan": {"engineer": True, "plan": ""}}

    asked = []
    monkeypatch.setattr(msg, "accept", _accept)
    monkeypatch.setattr(chat, "get_db", _db)
    monkeypatch.setattr(chat, "_brief", _brief)
    monkeypatch.setattr(chat, "_requirement_reply", _never)
    monkeypatch.setattr(chat, "_question_reply", _never)
    monkeypatch.setattr(EC, "applies", lambda s: True)
    monkeypatch.setattr(EC, "ask", lambda s, **k: asked.append(k) or "key1")
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "key0"})

    async def _card(session):          # (the plan's card waits for its Proceed: awaiting_confirmation follows it)
        return {"kind": "plan", "state": "waiting", "can_approve": True}
    monkeypatch.setattr(chat, "_live_card", _card)
    import meshpipeline.agents.intake.agent as intake_agent
    monkeypatch.setattr(intake_agent, "node_intake", _never)
    from meshpipeline.persistence.repositories import session_repository
    monkeypatch.setattr(session_repository, "SessionRepository", _Repo)
    body = SimpleNamespace(session_id=held.id, content="make the holes finer", faces=None, attachments=None)
    before = dict(held.intake_gate.get("approval") or {})
    got = asyncio.run(chat.chat_message(body, owner_id="u1", organization_id="o1", plan="free"))
    assert got.engineer_reply == "key1" and got.reply_later and got.awaiting_confirmation
    assert asked == [{"owner_id": "u1", "text": "make the holes finer", "faces": [], "images": [], "running": False}]
    # CLEAN-OUT F18 (18 Dec): the plan is NOT re-armed when the message is sent - only once Opus's reply leaves a plan
    # to build (api/v1/chat._plan_put_up), so a Proceed builds what Opus last offered
    assert dict(held.intake_gate.get("approval") or {}) == before


def test_the_old_intake_reply_on_the_plan_turn_is_taken_back():
    """The turn that makes an FEA solid's plan is the engineer's alone: the old intake's stored reply (with its
    planner numbers) comes out; earlier turns and the user's words stay."""
    import contextlib

    from meshpipeline.agents.intake import message as msg
    held = SimpleNamespace(messages=[
        {"role": "assistant", "content": "Uploaded."},
        {"role": "user", "content": "Mesh this for a stress analysis, solid elements."},
        {"role": "assistant", "content": "Base size 8.49 mm (our default), about 111k elements. Proceed?"}])

    class _Repo:
        async def get_for_update(self, db, sid):
            return held

        async def set_messages(self, db, sid, messages):
            held.messages = list(messages)

    @contextlib.asynccontextmanager
    async def _db():
        async def commit():
            return None
        yield SimpleNamespace(commit=commit)

    said = "Base size 8.49 mm (our default), about 111k elements. Proceed?"
    gone = asyncio.run(msg.take_back_turn_reply("s1", (said, None), session_repo=_Repo(), db_factory=_db))
    assert gone == 1
    assert [m["content"] for m in held.messages] == ["Uploaded.", "Mesh this for a stress analysis, solid elements."]
    # an earlier assistant message with the same words, before the user's last message, is never touched
    held.messages = [{"role": "assistant", "content": said}, {"role": "user", "content": "go"}]
    assert asyncio.run(msg.take_back_turn_reply("s1", (said,), session_repo=_Repo(), db_factory=_db)) == 0


def test_the_closing_is_the_engineers_report_with_no_notes_lines(tmp_path):
    from meshpipeline.application import pipeline_run as PR
    from meshpipeline.contracts import mesh_design
    from meshpipeline.contracts.user_notes import record_remark
    record_remark(tmp_path, "Done: 22,410 quadratic tets, worst shape 0.290.", by="mesh_engineer", whole=True)
    (tmp_path / "user_notes.txt").write_text("fine on the holes")
    state = {"openfoam_workspace": str(tmp_path), "user_notes": [{"text": "fine on the holes"}]}
    assert PR._engineer_said(state) == ["Done: 22,410 quadratic tets, worst shape 0.290."]
    assert PR._notes_remarks(state) == []
    assert mesh_design._notes_rows(tmp_path) == []


# ------------------------------------------------------------------------------- the loop, with real builds
gmsh_needed = pytest.mark.skipif(not __import__("importlib").util.find_spec("gmsh"), reason="gmsh")


@gmsh_needed
def test_the_same_complaint_twice_with_no_gain_gets_no_third_try(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_always_fails, decide, derived, session
    cad = SP.two_blocks(tmp_path)
    line = {"id": "A1", "says": "blocks about 3 mm", "kind": "asked",
            "measure": {"what": "element_size", "where": ["all"]}, "target": 3.0, "tolerance_pct": 10}

    def size(mm):
        return ("set_size", {"where": ["all"], "size_mm": mm, "sources": {"size_mm": derived(f"try {mm} mm")}})
    eng = Recorded([
        reply(size(6.0), ("state_plan", {"message": "Blocks at about 3 mm.", "acceptance": [line]}), ("build", {})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")),                                                   # the review fails A1
        reply(("look_views", {"show": ["iso"]}), decide("rebuild", "A1 failed"), size(6.0), ("build", {})),            # the same fix again: refused
        reply(size(6.5), ("build", {})),                                            # no gain: once
        reply(("look_views", {"show": ["iso"]}), decide("rebuild", "A1 still off"), size(7.0), ("build", {})),        # no gain: twice
        reply(("look_views", {"show": ["iso"]}), decide("rebuild", "try once more")),                                  # no third try: refused
        reply(("look_views", {"show": ["iso"]}), decide("deliver")),
    ], when_empty=reply(("report", {"message": "Delivered the best mesh; A1 is not met: see the note."})))
    s = session(tmp_path, cad, eng, checker_always_fails(), rebuilds=6, checker_sendbacks=6)
    out = asyncio.run(s.turn("blocks about 3 mm"))
    t = s.s["turns"][-1]
    said = json.dumps([m for r in eng.requests for m in r[0] if m.get("role") == "tool"])
    assert "already built as b1" in said
    assert "the same complaint came back with no gain" in said
    assert t["builds"] == ["b1", "b2", "b3"]                     # b1, then two no-gain tries, then no more
    assert out.delivered == "b1"                                 # the best one: none of the tries was better
    assert t["unmet"] and t["decisions"]


@gmsh_needed
def test_the_final_check_catch_goes_back_to_the_engineer_and_never_ends_the_job(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, decide, derived, session
    cad = SP.two_blocks(tmp_path)
    caught = {"n": 0}

    def strict(rec, facts):
        # the product's check: it catches the first build (as a worst element of 0.0003 at F3 would be caught)
        caught["n"] += 1
        return [{"what": "element quality (SICN)", "measured": 0.0003, "floor": 0.1, "op": ">="}] \
            if caught["n"] == 1 else []
    line = {"id": "A1", "says": "about 5 mm", "kind": "asked",
            "measure": {"what": "element_size", "where": ["all"]}, "target": 5.0, "tolerance_pct": 40}
    eng = Recorded([
        reply(("set_size", {"where": ["all"], "size_mm": 5.0, "sources": {"size_mm": derived("20 mm / 4")}}),
              ("state_plan", {"message": "5 mm everywhere.", "acceptance": [line]}), ("build", {})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")),                                         # the final check catches it: back to us
        reply(("look_views", {"show": ["iso"]}), decide("rebuild", "the product's check caught the worst element"),
              ("set_optimise", {"method": "netgen", "passes": 2}), ("build", {})),
        reply(("look_views", {"show": ["iso"]}), decide("deliver")),
        reply(("report", {"message": "Done."})),
    ])
    s = session(tmp_path, cad, eng, checker_passes())
    s.final_check = strict
    out = asyncio.run(s.turn("5 mm"))
    said = json.dumps([m for r in eng.requests for m in r[0] if m.get("role") == "tool"])
    assert "0.0003" in said                                      # the catch reached the engineer with its number
    assert out.delivered == "b2" and s.s["builds"]["b1"]["final_check"] and not s.s["builds"]["b2"]["final_check"]


@gmsh_needed
def test_a_reply_with_a_number_not_in_the_record_is_refused(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    cad = SP.two_blocks(tmp_path)
    eng = Recorded([
        reply(("reply", {"message": "About 111,000 elements at 8.49 mm, our default."})),     # invented: refused
        reply(("reply", {"message": "Your blocks are 20 mm; I'll know the count after the build."})),
    ])
    s = session(tmp_path, cad, eng, checker_passes())
    out = asyncio.run(s.talk("how many elements will it be?"))
    tool = [m for m in eng.requests[1][0] if m.get("role") == "tool"][-1]
    assert "111000" in tool["content"] or "111,000" in tool["content"]
    assert out.messages == ["Your blocks are 20 mm; I'll know the count after the build."]
    assert not s.s["builds"]                                     # talk never builds
