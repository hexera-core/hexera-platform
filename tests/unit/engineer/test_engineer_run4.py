# Responsibility: Live run 4's fixes (16 Dec), one test each: the cached prefix stays byte-identical across a talk, a
# Proceed and a delivered mesh (live run 4: the first reply after every delivery read only the 12k system prompt
# back and wrote 21k-124k again); a graded ramp owns the faces it crosses (a propeller tip stepped 0.20 -> 0.12 mm in a
# straight line at a CAD face seam).
# Boundaries: recorded model replies on synthetic parts (gmsh reads them); the Anthropic request as it is built.
# Collaborates with: meshpipeline.engineer.session, meshpipeline.engineer.gmsh_sizes.
from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer.recorded import QUALITY, checker_passes, decide, derived, session, user  # noqa: E402
from tests.unit.engineer.test_engineer_speed import PNG, _anthropic, _claude, _grows, _Sent  # noqa: E402

from meshpipeline.engineer.ports import reply  # noqa: E402


@pytest.fixture(autouse=True)
def talk_effort(monkeypatch):
    import meshpipeline.settings.providers as provcfg
    monkeypatch.setattr(provcfg, "ENGINEER_TALK_EFFORT", "medium")
    monkeypatch.setattr(provcfg, "PLANNER_EFFORT", "high")


def _plan(size):
    return ("state_plan", {"message": f"Plate at {size:g} mm. Engine: gmsh.", "acceptance": [
        {"id": "A1", "says": f"plate about {size:g} mm", "kind": "asked",
         "measure": {"what": "element_size", "where": ["P1"]}, "target": size, "tolerance_pct": 40}, *QUALITY]})


def _build_turn(size, looks):
    # (a size the build turn derives - a quote must be in the user's words; with no change the build is refused)
    how = derived(f"finer than before: {size:g} mm, about a quarter of the smallest hole")
    return [reply(("set_size", {"where": ["all"], "size_mm": size, "sources": {"size_mm": how}}),
                  _plan(size)),
            reply(("build", {})),
            *[reply(("look_picture", {"show": "mesh", "label": f"look {i}"})) for i in range(looks)],
            reply(("look_views", {"show": ["iso"]}), decide("deliver")),
            reply(("report", {"message": f"Mesh at {size:g} mm."}))]


def test_the_cached_prefix_only_grows_across_talk_proceed_delivery_and_the_next_reply(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP

    script = [reply(("look_parts", {})),
              reply(("set_size", {"where": ["all"], "size_mm": 4.0, "sources": {"size_mm": user("4 mm")}})),
              reply(("reply", {"message": "I would mesh it at 4 mm."})),
              # Proceed: plan, build, many pictures (past the old put-away pile), deliver
              *_build_turn(4.0, 18),
              # the first reply after the delivery, and a second mesh after it
              reply(("look_parts", {})),
              reply(("reply", {"message": "Yes, it can be finer."})),
              *_build_turn(3.0, 3),
              reply(("reply", {"message": "Mesh 2 is the finer one."}))]
    eng = _Sent([_claude(r, i + 1) if not callable(r) else r for i, r in enumerate(script)])
    s = session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())
    asyncio.run(s.talk("what size would you use?", images=[{"name": "shot.png", "mime": "image/png", "data": PNG}]))
    one = asyncio.run(s.turn("Proceed"))
    assert one.delivered
    asyncio.run(s.talk("can it be finer?"))
    two = asyncio.run(s.turn("Proceed"))
    assert two.delivered and two.delivered != one.delivered
    asyncio.run(s.talk("which is finer?"))
    sent = [_anthropic(r) for r in eng.whole]
    assert len(sent) == len(script)
    # ...and as a model that takes per-message effort is sent it (the talk and build efforts as marks)
    with_marks = [_with_marks(r) for r in eng.whole]
    assert sum('"output_config"' in m for m in with_marks[-1][2]) >= 3
    for each in (sent, with_marks):
        for i, (a, b) in enumerate(zip(each, each[1:], strict=False)):
            try:
                _grows(a, b)
            except AssertionError as exc:
                raise AssertionError(f"request {i + 2} does not start with request {i + 1}") from exc


def _with_marks(request):
    from meshpipeline.adapters.model_inference.protocols.anthropic_request import build_messages
    messages, tools = request
    system, msgs = build_messages(messages, per_message_effort=True)
    return json.dumps(tools), json.dumps(system, sort_keys=True), [json.dumps(m, sort_keys=True) for m in msgs]


# ------------------------------------------------------------------------------- a ramp owns the faces it crosses
def _bar(gmsh):
    """A 20 x 2 x 1 mm bar: its end face at x=20, its long top face, and the scene the engineer would see."""
    gmsh.model.add("bar")
    gmsh.model.occ.addBox(0, 0, 0, 20, 2, 1)
    gmsh.model.occ.synchronize()
    faces = {}
    for _d, t in gmsh.model.getEntities(2):
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(2, t)
        faces[t] = (x0, y0, z0, x1, y1, z1)
    end = next(t for t, b in faces.items() if b[0] > 19.9)
    top = next(t for t, b in faces.items() if b[2] > 0.9)
    scene = {"parts": [{"tag": 1, "faces": [f"F{t}" for t in faces]}],
             "faces": [{"tag": t, "parts": ["P1"], "kind": "Plane", "thickness_mm": 1.0 if t in (top,) else None}
                       for t in faces],
             "edges": [{"tag": t, "parts": ["P1"]} for _d, t in gmsh.model.getEntities(1)], "diag_mm": 20.2}
    return scene, end, top


def _sizer(controls):
    import gmsh

    from meshpipeline.engineer.gmsh_sizes import Sizer
    gmsh.initialize()
    gmsh.option.setNumber("General.Verbosity", 0)
    try:
        scene, end, top = _bar(gmsh)
        s = Sizer(gmsh, scene)
        s.run([{**c, **({"from": [f"F{end}"]} if c.get("from") == "END" else {}),
                **({"where": [f"F{top}"]} if c.get("where") == "TOP" else {})} for c in controls])
        fields = [(gmsh.model.mesh.field.getType(f), f) for f in gmsh.model.mesh.field.list()]
        on_top = []
        for kind, f in fields:
            if kind == "Distance":
                try:
                    if top in [int(v) for v in gmsh.model.mesh.field.getNumbers(f, "SurfacesList")]:
                        on_top.append(f)
                except Exception:      # noqa: BLE001 - an older gmsh without getNumbers
                    pass
        return s.applied, top, on_top
    finally:
        gmsh.finalize()


RAMP = {"id": "R1", "op": "graded_size", "from": "END", "near_mm": 0.1, "far_mm": 1.0, "over_mm": 15}


def test_a_faces_own_size_inside_a_ramp_is_left_to_the_ramp_and_said():
    applied, top, on_top = _sizer([{"id": "C1", "op": "size", "where": ["all"], "size_mm": 1.0}, RAMP,
                                   {"id": "T1", "op": "size", "where": "TOP", "size_mm": 0.3}])
    t1 = next(a for a in applied if a["id"] == "T1")
    assert t1["done"] and f"F{top} at 0.3 mm left to the ramp from" in t1["note"]
    auto = [a for a in applied if a["id"] == "automatic"]
    assert any("left off" in a["note"] and f"F{top}" in a["note"] for a in auto)   # its half-wall size too
    assert on_top == []                                                               # nothing flat on the face


def test_a_faces_size_finer_than_the_ramp_everywhere_stays():
    # a hole the user wants finer than anything the ramp gives there keeps its own size
    applied, top, on_top = _sizer([{"id": "C1", "op": "size", "where": ["all"], "size_mm": 1.0}, RAMP,
                                   {"id": "T1", "op": "size", "where": "TOP", "size_mm": 0.05}])
    t1 = next(a for a in applied if a["id"] == "T1")
    assert "left to the ramp" not in t1["note"] and on_top


def test_a_ramp_started_from_a_whole_long_face_is_said_to_be_flat_there():
    import gmsh

    from meshpipeline.engineer.gmsh_sizes import Sizer
    gmsh.initialize()
    gmsh.option.setNumber("General.Verbosity", 0)
    try:
        scene, _end, top = _bar(gmsh)
        s = Sizer(gmsh, scene)
        s.run([{"id": "C1", "op": "size", "where": ["all"], "size_mm": 1.0},
               {"id": "R2", "op": "graded_size", "from": [f"F{top}"], "near_mm": 0.2, "far_mm": 1.0, "over_mm": 10}])
        r2 = next(a for a in s.applied if a["id"] == "R2")
        assert f"flat at 0.2 mm across F{top}" in r2["note"] and "grade from that end" in r2["note"]
    finally:
        gmsh.finalize()


# ------------------------------------------------------------------------------------------- per-message effort
def _request(model, conversation, role="planner"):
    import meshpipeline.adapters.model_inference.call_kwargs as ck
    from meshpipeline.adapters.model_inference.protocols import anthropic_request as areq
    from meshpipeline.contracts.model_routing import RouteTarget
    target = RouteTarget(provider="anthropic", model=model, account="default", circuit_group="planner")
    return areq.build_request(target, conversation, tools=None, tool_choice="auto", spec=ck.spec_for(role),
                              parallel_tool_calls=None)[0]


def _talk_then_build():
    from meshpipeline.contracts.model_inference import effort_mark
    return [{"role": "system", "content": "You mesh."},
            {"role": "user", "content": "what size?"}, effort_mark("medium"),
            {"role": "assistant", "content": "4 mm."},
            {"role": "user", "content": "Proceed"}, effort_mark("high"),
            {"role": "assistant", "content": "Built."},
            {"role": "user", "content": "finer?"}, effort_mark("medium")]


def test_the_effort_is_said_in_the_conversation_and_the_top_level_never_changes():
    conv = _talk_then_build()
    a = _request("claude-opus-5-5", conv[:3])
    b = _request("claude-opus-5-5", conv)
    assert a["output_config"] == b["output_config"] == {"effort": "medium"}       # the first mark's, for good
    marks = [m for m in b["messages"] if m["role"] == "system" and m.get("output_config")]
    assert [m["output_config"]["effort"] for m in marks] == ["medium", "high", "medium"]
    assert all(m["content"] == [] for m in marks)
    assert "mid-conversation-output-config-2026-07-01" in b["betas"]
    # what was sent before stays byte for byte at the front of what is sent after
    assert json.dumps(b["messages"][:len(a["messages"])], sort_keys=True) == json.dumps(a["messages"], sort_keys=True)


def test_a_model_without_per_message_effort_is_sent_no_mark():
    b = _request("claude-opus-4-8", _talk_then_build())
    assert not any(m["role"] == "system" for m in b["messages"])
    assert "mid-conversation-output-config-2026-07-01" not in b["betas"]


def test_other_protocols_leave_the_mark_out():
    from meshpipeline.adapters.model_inference.messages import to_provider_messages
    sent = to_provider_messages(_talk_then_build())
    assert not any(m.get("effort_mark") for m in sent) and sum(m["role"] == "system" for m in sent) == 1


def test_a_talk_a_build_and_a_talk_mark_only_the_changes(tmp_path, monkeypatch):
    from tests.unit.engineer import synthetic_parts as SP

    import meshpipeline.settings.providers as provcfg
    monkeypatch.setattr(provcfg, "PLANNER_EFFORT", "high")
    script = [reply(("reply", {"message": "4 mm."})), reply(("reply", {"message": "Still 4 mm."})),
              *_build_turn(4.0, 0), reply(("reply", {"message": "Mesh 1 is at 4 mm."}))]
    eng = _Sent([_claude(r, i + 1) for i, r in enumerate(script)])
    s = session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())
    asyncio.run(s.talk("what size?"))
    asyncio.run(s.talk("and now?"))
    asyncio.run(s.turn("Proceed"))
    asyncio.run(s.talk("which mesh?"))
    marks = [m["effort_mark"] for m in s.live if m.get("effort_mark")]
    assert marks == ["medium", "high", "medium"]


# ------------------------------------------------------------- 7. a message during a run: kept first, said plainly
def test_where_a_message_goes_is_settled_once_and_both_sides_read_the_same(monkeypatch):
    from tests.unit.engineer.test_engineer_review_3 import _Store

    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.engineer import record as REC
    store = _Store()
    monkeypatch.setattr(REC, "_store", lambda s=None: store)
    sid = "00000000-0000-0000-0000-0000000000c4"
    # before the run marks its first build: this mesh (the run reads it before building)
    assert EC._where_it_goes(sid, "m1", "jobA") == "this"
    REC.mark_building(sid, "jobA")
    # after it: the next run - and the run's own claim for this mesh, coming later, reads that back
    assert EC._where_it_goes(sid, "m2", "jobA") == "next"
    assert REC.decide_midrun(sid, "m2", "this", "jobA") == "next"
    # a message the run claimed first stays the run's, whatever the talk asks after
    assert REC.decide_midrun(sid, "m3", "this", "jobA") == "this"
    assert REC.decide_midrun(sid, "m3", "next", "jobA") == "this"
    REC.mark_run_over(sid, "jobA")
    assert EC._where_it_goes(sid, "m4", "jobA") == "next"
    assert EC._where_it_goes(sid, "m5", "") == ""


def test_the_answer_kept_after_the_message_is_read_with_it(tmp_path, monkeypatch):
    from tests.unit.engineer.test_engineer_review_3 import _Store

    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.engineer import record as REC
    store = _Store()
    monkeypatch.setattr(REC, "_store", lambda s=None: store)
    sid = "00000000-0000-0000-0000-0000000000c5"
    note = EC._early_note(tmp_path, "make the holes finer", [], [{"mime": "image/png", "data": PNG}])
    assert note["answer"] == "" and note["chat"][0]["text"] == "make the holes finer" and len(note["pictures"]) == 1
    assert REC.add_midrun(tmp_path, sid, note)
    # the run reads it at once, words and picture, before any answer
    got = REC.read_midrun(sid, tmp_path / "run")
    assert [n["words"] for n in got] == ["make the holes finer"] and got[0]["answer"] == ""
    assert (tmp_path / "run" / "pictures" / note["pictures"][0]).read_bytes() == PNG
    # the answer joins it; read again (a later reader) it comes with the answer and the whole chat
    chat = [*note["chat"], {"role": "assistant", "text": "Kept: it goes into the mesh being built now.", "time": 9.0}]
    assert REC.add_answer(tmp_path, sid, note["id"], "Kept: it goes into the mesh being built now.", chat)
    again = REC.leftovers(sid)
    assert again[0]["answer"].startswith("Kept:") and len(again[0]["chat"]) == 2
    assert again[0]["pictures"] == note["pictures"]


def _build_after_a_late_message(size_first, size_then):
    lines = [{"id": "A1", "says": f"about {size_then:g} mm", "kind": "asked",
              "measure": {"what": "element_size", "where": ["all"]}, "target": size_then, "tolerance_pct": 40},
             *QUALITY]
    first = [{"id": "A1", "says": f"about {size_first:g} mm", "kind": "asked",
              "measure": {"what": "element_size", "where": ["all"]}, "target": size_first, "tolerance_pct": 40},
             *QUALITY]
    return [reply(("set_size", {"where": ["all"], "size_mm": size_first, "sources": {"size_mm": user("4 mm")}}),
                  ("state_plan", {"message": f"{size_first:g} mm everywhere.", "acceptance": first}), ("build", {})),
            reply(("set_size", {"where": ["all"], "size_mm": size_then, "sources": {"size_mm": user("8 mm")}}),
                  ("state_plan", {"message": f"{size_then:g} mm everywhere.", "acceptance": lines}), ("build", {})),
            reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": f"Done: {size_then:g} mm everywhere."}))]


@pytest.mark.skipif(not __import__("importlib").util.find_spec("gmsh"), reason="gmsh")
def test_a_message_sent_just_before_the_first_build_goes_into_this_mesh(tmp_path):
    # live run 4: a message sent 6 s after Proceed, before the first build, went to a follow-up run. The run now marks
    # its first build, reads its messages once more, and claims each for this mesh.
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.test_engineer_review_2 import _note

    from meshpipeline.engineer.ports import Recorded
    eng = Recorded(_build_after_a_late_message(4.0, 8.0))
    s = session(tmp_path, SP.two_blocks(tmp_path), eng, checker_passes())
    s.s["said"] = ["Mesh it at 4 mm everywhere."]
    order = []
    box = [[], [_note("make it 8 mm instead")]]      # nothing at the turn's start; the message comes as it plans

    def inbox():
        order.append("read")
        return box.pop(0) if box else []
    s.inbox = inbox
    s.on_lock = lambda: order.append("marked")
    s.claim_this = lambda nid: order.append(f"claimed {nid}") or True
    out = asyncio.run(s.turn("Mesh it at 4 mm everywhere."))
    # marked, then read once more, then claimed - all before the first build
    assert order[:4] == ["read", "marked", "read", "claimed m9"]
    # (the later command wins: the 8 mm the message asks is what was built)
    assert s.s["builds"][out.delivered]["controls"][-1]["size_mm"] == 8.0
    assert len(s.s["builds"]) == 1                                         # no 4 mm mesh was built
    assert s.s["midrun"][0]["applied"] == "this build"


@pytest.mark.parametrize("about", ["changes_plan", "question", ""])
def test_a_message_that_changes_the_approved_plan_never_touches_the_running_build(tmp_path, about):
    # Areen, 18 Dec: only a press changes what is built. The run leaves it, unclaimed, for the card at its end
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.test_engineer_review_2 import _note

    from meshpipeline.engineer.ports import Recorded
    s = session(tmp_path, SP.two_blocks(tmp_path), Recorded([]), checker_passes())
    s.t = {"mode": "build", "locked": "", "phase": "working", "builds": [], "lines": []}
    claimed = []
    s.inbox = lambda: [{**_note("make it 8 mm instead"), "about": about}]
    s.claim_this = lambda nid: claimed.append(nid) or True
    assert asyncio.run(s._take_inbox()) == 0 and not s.s.get("midrun") and claimed == []


def test_a_message_the_talk_sent_to_the_next_run_is_not_taken_into_this_one(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.test_engineer_review_2 import _note

    from meshpipeline.engineer.ports import Recorded
    eng = Recorded([])
    s = session(tmp_path, SP.two_blocks(tmp_path), eng, checker_passes())
    s.t = {"mode": "build", "locked": "", "phase": "working", "builds": [], "lines": []}
    s.inbox = lambda: [_note("make it 8 mm instead")]
    s.claim_this = lambda nid: False
    assert asyncio.run(s._take_inbox()) == 0 and not s.s.get("midrun")


def test_a_talk_during_a_run_says_plainly_which_of_the_two_happens(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.engineer.ports import Recorded
    for into, said in (("this", "the run reads it before its first build"),
                       ("next", "it goes on the card when this run ends")):
        eng = Recorded([reply(("reply", {"message": "Kept."}))])
        (tmp_path / into).mkdir()
        s = session(tmp_path / into, SP.two_blocks(tmp_path / into), eng, checker_passes())
        asyncio.run(s.talk("make it 8 mm instead", running=True, into=into))
        text = json.dumps(eng.requests[0][0])
        assert said in text and "no 'if'" in text
        assert "if its first build has not started yet" not in text


def test_a_run_status_line_has_no_check_labels_and_rounds_as_the_panel_does():
    from meshpipeline.engines.size_claims import plain_status
    lines = [{"id": "A3", "says": "plate kept"}, {"id": "N1", "says": "growth"}]
    assert plain_status("“plate kept” A3: the largest element is 2.019 mm against a limit of 2.0 mm", lines) == \
        "“plate kept” the largest element is 2.02 mm against a limit of 2.0 mm"
    assert plain_status("A3: the largest element is 2.019 mm against a limit of 2.0 mm", lines) == \
        "the largest element is 2.02 mm against a limit of 2.0 mm"
    assert plain_status("the check line N1 misses: growth 1.934 (N1)", lines) == "a check misses: growth 1.93"


# ------------------------------------------------------------------- 6. the checked reply is shown the moment it passes
def test_the_checked_reply_is_handed_on_the_moment_reply_accepts_it(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.engineer.ports import Recorded
    eng = Recorded([reply(("reply", {"message": "Yes: 4 mm everywhere is a sound start for this part."}))])
    s = session(tmp_path, SP.two_blocks(tmp_path), eng, checker_passes())
    got = []
    s.on_reply = got.append
    out = asyncio.run(s.talk("Is 4 mm everywhere a good start?"))
    assert got == ["Yes: 4 mm everywhere is a sound start for this part."] == out.messages


def test_the_chat_writes_and_pushes_the_reply_before_the_record_is_stored(tmp_path, monkeypatch):
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.contracts import chat_push
    from meshpipeline.engineer import record as REC
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path / "jobs"))
    order = []
    monkeypatch.setattr(REC, "restore", lambda sid, here: None)
    monkeypatch.setattr(REC, "save", lambda here, sid: order.append("record stored"))
    monkeypatch.setattr(EC, "_write_owed", lambda sid, row: order.append(("written", row["status"], row["reply"])))
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k1"})
    monkeypatch.setattr(chat_push, "publish", lambda sid, key, status, doing="": order.append(("pushed", status, doing)))

    async def _talk(here, **k):
        k["on_reply"]("Yes, 4 mm.", "4 mm everywhere", True)
        order.append("turn over")
        return "Yes, 4 mm.", "4 mm everywhere", None, True
    monkeypatch.setattr(EC, "_talk", _talk)
    assert EC.run_talk(session_id="s1", owner_id="u1", key="k1", text="Is 4 mm fine?") == {"status": "done"}
    # a status line first; the reply written and pushed before the turn's end and the record's store
    assert order[0] == ("pushed", "thinking", "Reading your message…")
    assert order[1:4] == [("written", "done", "Yes, 4 mm."), ("pushed", "done", ""), "turn over"]
    assert order.index("record stored") > order.index("turn over")


# --------------------------------------------------------------- 4. a part checked before it was FEA gets its walls
def test_a_check_named_before_the_part_was_fea_is_measured_once_and_kept(monkeypatch):
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.cad.fea_measure import FACT_KEY
    check = {"status": GC.STATUS_READY, "session_id": "s1", "source": {"sha256": "abc", "id": "g1"},
             "facts": {"scale_to_m": 0.001, "solids": 1}}
    written, asked = [], []
    monkeypatch.setattr(GC, "read_check", lambda sid: json.loads(json.dumps(check)))
    monkeypatch.setattr(GC, "write_status", lambda sid, status, **f: written.append((status, f)))

    def measured(stored, facts, interpretation, early=None, owner_id=""):
        asked.append(interpretation)
        return {"measured": True, "thickness": {"min_mm": 3.17, "tapered": {"min_mm": 0.31, "face": "Face_28"}}}
    monkeypatch.setattr(GC, "fea_measurements", measured)
    assert GC.measure_if_missing("s1", "u1")
    status, fields = written[0]
    assert status == GC.STATUS_READY and fields["facts"][FACT_KEY]["measured"]
    # read in the unit the facts are in
    assert asked[0]["unit"] == "mm" and asked[0]["scale_to_metres"] == 0.001
    # the panel's row: the blade's wall, not the hub's
    from meshpipeline.application.fea_check import measure_view
    assert measure_view(fields["facts"])["thickness_min_mm"] == 0.31
    # a check that has its measurement is left alone
    check["facts"][FACT_KEY] = {"measured": True}
    assert not GC.measure_if_missing("s1", "u1") and len(written) == 1


# ---------------------------------------------- 5. the element order read right; no face ids or checker bugs said
def test_quadratic_tets_read_as_order_2_however_the_kind_is_written():
    from types import SimpleNamespace

    from meshpipeline.engineer.acceptance import kind_asked, measure, within
    mesh = SimpleNamespace(facts={"kinds": {"tetrahedra": 1000}, "order": 2, "elements": 1000})
    for kind in ("tet10", "C3D10", "quadratic tetrahedra", "Quadratic tets", "tetrahedra", "10-node tet"):
        line = {"measure": {"what": "kind_share", "kind": kind}, "at_least": 99}
        assert within(line, measure(line, mesh, "gmsh")), kind
    assert kind_asked("linear tets") == ("tetrahedra", 1)
    line = {"measure": {"what": "kind_share", "kind": "tet4"}, "at_least": 99}
    assert not within(line, measure(line, mesh, "gmsh"))          # a quadratic mesh is not tet4
    line = {"measure": {"what": "element_order"}, "equals": 2}
    assert within(line, measure(line, mesh, "gmsh"))


def test_a_reply_naming_faces_by_id_goes_back_then_says_them_as_faces(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.engineer.ports import Recorded
    said = "The edges on F23 and F24 get finer."
    eng = Recorded([reply(("reply", {"message": said})),
                    reply(("reply", {"message": "The two tip-side blade edges get finer."}))])
    s = session(tmp_path, SP.two_blocks(tmp_path), eng, checker_passes())
    out = asyncio.run(s.talk("What do the edges get?"))
    assert out.messages == ["The two tip-side blade edges get finer."]
    told = json.dumps(eng.requests[1][0])
    assert "never sees face, edge or part ids (F23, F24)" in told
    from meshpipeline.engines.size_claims import without_place_ids
    assert without_place_ids(said) == "The edges on face 23 and face 24 get finer."
