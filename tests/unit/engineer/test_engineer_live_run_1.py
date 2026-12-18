# Responsibility: Verify the fixes from the first live run of the AI mesh engineer on dev (15 Dec): Proceed offered for a
# change plan after a delivered mesh; no rule estimate, rule verdict or canned stage words on the FEA solid path; the
# engineer's report kept in its own lines and marked as its own; a checklist miss with rebuilds left is fixed, not
# delivered; every build comes back with its picture and its grading as a line the checklist can hold; the worst
# element said from what it touches; the prompt's words for each.
# Boundaries: no model, no worker, no browser (tests/ui/test_engineer_live_run_1.py has the console's side); gmsh only
# where a part is built.
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

SID = "00000000-0000-0000-0000-000000000001"


def _session(**kw):
    from meshpipeline.agents.intake import approval as ap
    gate = {"approval": {"payload": {"x": 1}, "status": ap.AWAITING, "expires_at": time.time() + 600}}
    base = {"id": SID, "purpose": "structural", "dimensionality": "3D", "intake_patches": [], "intake_gate": gate,
            "user_notes": [], "job_id": "job-1", "messages": [], "request_txt": "", "geometry_source": None}
    return SimpleNamespace(**{**base, **kw})


def _brief_of(monkeypatch, session, *, offered: bool):
    from meshpipeline.api.v1 import chat
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.application import fea_check, part_matches, plan_cost
    monkeypatch.setattr(part_matches, "view", lambda s, owner_id="": None)
    monkeypatch.setattr(fea_check, "planned_sizes", lambda sid: {})
    monkeypatch.setattr(plan_cost, "shell_planned", lambda sid: None)
    # (as the real one: no card once a dispatch cleared the request text)
    monkeypatch.setattr(chat, "build_brief", lambda s, **k: {"purpose": "structural"} if s.request_txt else None)
    monkeypatch.setattr(EC, "applies", lambda s: True)
    monkeypatch.setattr(EC, "plan_of", lambda sid: "Holes 0.6 -> 1.2 mm, plate 2 -> 4 mm")
    monkeypatch.setattr(EC, "proceed_offered", lambda sid: offered)
    return asyncio.run(chat._brief(session, "u1"))


# ---------------------------------------------------------------------------------------- 2. Proceed after a change
def test_a_change_plan_on_a_delivered_mesh_offers_proceed(monkeypatch):
    got = _brief_of(monkeypatch, _session(), offered=True)
    assert got["proceed_ask"] and got["mesh_plan"] == {"engineer": True, "plan": "Holes 0.6 -> 1.2 mm, plate 2 -> 4 mm"}


def test_a_change_plan_offers_proceed_once_the_run_cleared_the_request(monkeypatch):
    # live run 2: after the first run request_txt is "" and build_brief has no card - Proceed never came back
    got = _brief_of(monkeypatch, _session(job_id=None), offered=True)
    assert got["proceed_ask"] and got["mesh_plan"]["engineer"]
    first = _brief_of(monkeypatch, _session(job_id=None, request_txt="mesh it"), offered=False)
    assert first["proceed_ask"]                                       # the first plan, before any run


def test_the_history_never_serves_the_old_card_on_the_engineers_session(monkeypatch):
    from meshpipeline.agents.intake import approval as ap
    from meshpipeline.api.v1 import chat
    from meshpipeline.application import engineer_chat as EC
    card = {"engine": "tetrahedral or shell mesh", "label": "UNIDENTIFIED_PRODUCT", "plan_line": "Plan"}
    gate = {"approval": {"payload": {"x": 1}, "status": ap.DISPATCHED, "card": card, "job_id": "job-1"}}
    monkeypatch.setattr(EC, "applies", lambda s: True)
    assert asyncio.run(chat._history_brief(_session(intake_gate=gate), "u1")) is None
    monkeypatch.setattr(EC, "applies", lambda s: False)
    assert asyncio.run(chat._history_brief(_session(intake_gate=gate), "u1"))["label"] == "UNIDENTIFIED_PRODUCT"


def test_an_answer_with_no_plan_to_build_offers_no_proceed_after_a_run(monkeypatch):
    assert "proceed_ask" not in _brief_of(monkeypatch, _session(), offered=False)
    # a run going (the approval used) never offers it, whatever the reply said
    from meshpipeline.agents.intake import approval as ap
    going = _session(intake_gate={"approval": {"payload": {"x": 1}, "status": ap.DISPATCHED}})
    assert "proceed_ask" not in _brief_of(monkeypatch, going, offered=True)


def test_the_reply_slot_offers_proceed_only_once_answered_with_a_plan(monkeypatch):
    from meshpipeline.application import engineer_chat as EC
    monkeypatch.setattr(EC, "owed", lambda sid: {"status": "done", "proceed": True})
    assert EC.proceed_offered(SID)
    monkeypatch.setattr(EC, "owed", lambda sid: {"status": "thinking", "proceed": True})
    assert not EC.proceed_offered(SID)
    monkeypatch.setattr(EC, "owed", lambda sid: {"status": "done"})
    assert not EC.proceed_offered(SID)


def test_the_record_holds_a_plan_to_build_until_a_mesh_is_delivered(tmp_path):
    from meshpipeline.engineer import session as S
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    assert s.s["plan_to_build"] is False
    s.t = {"mode": "talk", "words": "make it twice as coarse", "phase": "talk", "messages": []}
    s._allowed_numbers = lambda *a, **k: set()
    out = S.TurnOutcome()
    s._t_reply({"message": "I'll double every size.", "plan": "Every size doubled"}, out)
    assert s.s["plan_to_build"] is True and s.s["card_plan"] == "Every size doubled"
    s._t_reply({"message": "It has the holes at their own size."}, out)     # a plain answer keeps the plan standing
    assert s.s["plan_to_build"] is True
    s.s["builds"]["b1"] = {"controls": [], "mesh_path": ""}
    s.t["best"] = "b1"
    s._mark_delivered(out)
    assert s.s["plan_to_build"] is False


def test_a_change_set_after_a_run_offers_proceed_without_the_plan_field(tmp_path):
    # live run 2: five change plans after a run said "Press Proceed to build", the model left `plan` out, no Proceed
    from meshpipeline.engineer import session as S
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    size = {"id": "c1", "op": "size", "where": {"all": True}, "max": 2.0}
    s.s["controls"] = [dict(size)]
    s.s["builds"]["b1"] = {"controls": [dict(size)], "mesh_path": "", "engine": s.s["engine"]}
    s.t = {"mode": "talk", "words": "", "phase": "talk", "messages": [], "best": "b1"}
    s._allowed_numbers = lambda *a, **k: set()
    out = S.TurnOutcome()
    s._mark_delivered(out)
    s._t_reply({"message": "It is the same size everywhere."}, out)       # a question answered: nothing to build
    assert s.s["plan_to_build"] is False
    s.s["controls"] = [dict(size, id="c2", max=4.0)]                         # the engineer set the change
    s._t_reply({"message": "I'll make it twice as coarse. Press Proceed to build."}, out)
    assert s.s["plan_to_build"] is True
    s.s["controls"] = [dict(size, id="c3")]                                  # taken back to what was delivered
    s._t_reply({"message": "Back to the delivered sizes."}, out)
    assert s.s["plan_to_build"] is False


# --------------------------------------------------------------------------------- 4. no rule text on the FEA solid
def test_the_model_panel_says_no_rule_verdict_on_the_engineers_path():
    from meshpipeline.application.model_spec import without_verdicts
    panel = {"status": "ready", "rows": [
        {"what": "Hole edges 0.8 mm", "status": "next_best", "why": "Hole edge faces can't be picked from the facts"},
        {"what": "Body", "status": "applied", "why": ""}],
        "said": [{"text": "a slot", "status": "not_possible", "why": "not a body or face of this model"}]}
    got = without_verdicts(panel)
    assert got["status"] == "ready"
    assert [r["status"] for r in got["rows"]] == ["", "applied"] and got["rows"][0]["why"] == ""
    assert got["said"][0]["status"] == "" and "picked" not in json.dumps(got)


def test_the_panel_route_strips_verdicts_only_on_the_solid_path(monkeypatch):
    from meshpipeline.api.v1 import geometry
    from meshpipeline.application import engineer_chat as EC
    panel = {"rows": [{"status": "next_best", "why": "x"}]}
    monkeypatch.setattr(EC, "solid_path", lambda s: True)
    assert asyncio.run(geometry._panel_for(_session(), panel))["rows"][0]["status"] == ""
    monkeypatch.setattr(EC, "solid_path", lambda s: False)
    assert asyncio.run(geometry._panel_for(_session(), panel))["rows"][0]["status"] == "next_best"


def test_the_solid_path_is_known_before_the_plan(monkeypatch):
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.application import shell_check
    monkeypatch.setattr(shell_check, "confirmed_choice", lambda sid, notes=None: ("solid", ""))
    before = _session(intake_gate={}, job_id=None)
    assert EC.solid_path(before) and not EC.applies(before)
    monkeypatch.setattr(shell_check, "confirmed_choice", lambda sid, notes=None: ("shell", ""))
    assert not EC.solid_path(before)


def test_the_hold_line_on_the_fea_solid_is_only_the_state():
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.application import purpose_map as pm
    reading = pm.PurposeReading(route=pm.ROUTE_FEA)
    said = [{"role": "user", "content": "Mesh this for a stress analysis, solid elements."}]
    assert pm.solid_fea(reading, said)
    line = gh.hold_reply(False, "", reading, solid=True)
    assert line == f"{gh.DRAWING_MARK} {pm.FEA_SOLID_HOLD}"
    assert "show on the right" not in line and "by itself" not in line
    assert "show on the right" not in gh.wait_reply(False, reading, solid=True)
    # a shell asked for is not the engineer's: its stage keeps its own line
    shell = [{"role": "user", "content": "a shell mesh of the mid-surface please"}]
    assert not pm.solid_fea(reading, shell)
    assert gh.hold_reply(False, "", reading) == f"{gh.DRAWING_MARK} {pm.FEA_HOLD}"


def test_the_engine_is_not_put_on_every_plan():
    from meshpipeline.engineer import prompts as P
    from meshpipeline.engineer import tools as T
    assert '"Engine: X"' not in P.ENGINEER and "just \"Engine: X\"" not in P.ENGINEER
    assert "never an \"Engine:\" line on every plan" in P.ENGINEER
    assert "the line 'Engine: X'" not in json.dumps([t["function"]["description"] for t in T.FLOW])


# ---------------------------------------------------------------------------------- 5. the report as its own lines
def test_the_engineers_report_keeps_its_lines(tmp_path):
    from meshpipeline.contracts.user_notes import read_remarks, record_remark
    report = ("The plate is meshed with 20,402 quadratic tetrahedra.\n"
              "- **Plate:**   median 1.67 mm.\n- **Holes:** 0.60 mm.\n\n\n\nOne change from the plan.")
    record_remark(tmp_path, report, by="mesh_engineer", whole=True, lines=True)
    assert read_remarks(tmp_path) == ["The plate is meshed with 20,402 quadratic tetrahedra.\n"
                                      "- **Plate:** median 1.67 mm.\n- **Holes:** 0.60 mm.\n\nOne change from the plan."]
    # any other step's remark is one line, as before
    record_remark(tmp_path, "a\nb", by="other")
    assert read_remarks(tmp_path)[-1] == "a b"


def test_the_result_says_whose_lead_it_is():
    from meshpipeline.application import final_result as FR
    # with_lead keeps who said it, and a round trip keeps it
    base = _a_result(FR)
    got = FR.with_lead(base, ["line one\n- a bullet"], "mesh_engineer")
    assert got.lead == ["line one\n- a bullet"] and got.lead_by == "mesh_engineer"
    again = FR.FinalResult.from_dict(got.to_dict())
    assert again.lead_by == "mesh_engineer" and again.lead == got.lead
    assert FR.with_lead(base, [], "mesh_engineer").lead_by == ""
    assert "line one\n- a bullet" in FR.render_message(got)


def _a_result(FR):
    return FR.FinalResult.from_dict({"schema_version": FR.FINAL_RESULT_SCHEMA_VERSION, "job_id": "j", "owner_id": "u",
                                     "status": "succeeded"})


# --------------------------------------------------------------------------------- 6. the engineer's own judgement
def _deciding(tmp_path, *, rebuilds=0, stuck=0, measured=1.52):
    from meshpipeline.engineer import session as S
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    line = {"id": "L1", "says": "twice as coarse overall", "kind": "asked",
            "measure": {"what": "element_size", "where": ["all"]}, "target": 2.0, "tolerance_pct": 10}
    s.t = {"builds": ["b1"], "decisions": [], "best": "b1", "rebuilds": rebuilds, "sendbacks": 0, "lines": [line],
           "stuck": {"L1": stuck} if stuck else {}, "started": s.clock(),
           "checks": [{"build": "b1", "verdicts": {"L1": False, "Q1": True}, "measured": {"L1": measured},
                       "notes": {"L1": "1.52x coarser, not 2x"}, "broken": [], "summary": "L1 missed"}]}
    s.s["builds"]["b1"] = {"final_check": [], "controls": [], "elements": 5071, "measured": {"L1": measured}}
    return s, S


def test_a_missed_line_with_rebuilds_left_is_a_note_opus_weighs(tmp_path):
    # (integration, 18 Dec: no longer refused - the note says what is off and that delivering now is Opus's call)
    s, S = _deciding(tmp_path)
    got = asyncio.run(s._t_decide({"action": "deliver", "why": "close enough; noted"}, S.TurnOutcome()))
    assert "refused" not in got and got["review"] == "failed" and [r["id"] for r in got["failed"]] == ["L1"]
    assert "L1" in got["weigh"][0] and f"{s.caps.rebuilds} rebuild(s) left" in got["weigh"][0]
    assert not s.t.get("rebuild_decided")


def test_a_missed_line_goes_out_with_a_note_once_stuck_or_out_of_rebuilds(tmp_path):
    from meshpipeline.engineer.session import STUCK_STOP
    s, S = _deciding(tmp_path / "a", stuck=STUCK_STOP)
    got = asyncio.run(s._t_decide({"action": "deliver"}, S.TurnOutcome()))
    assert "fixed, not delivered" not in str(got.get("refused", ""))
    s, S = _deciding(tmp_path / "b")
    s.t["rebuilds"] = s.caps.rebuilds
    got = asyncio.run(s._t_decide({"action": "deliver"}, S.TurnOutcome()))
    assert "fixed, not delivered" not in str(got.get("refused", ""))


def test_only_a_measured_miss_holds_the_delivery(tmp_path):
    # the reviewer failed L1, but the build measures it inside its bar: the reviewer's send-back handles it
    s, S = _deciding(tmp_path, measured=2.05)
    got = asyncio.run(s._t_decide({"action": "deliver"}, S.TurnOutcome()))
    assert "fixed, not delivered" not in str(got.get("refused", "")) and got.get("review") == "failed"


def test_grading_is_a_line_the_checklist_can_hold():
    from meshpipeline.engineer import acceptance as ACC
    mesh = SimpleNamespace(facts={"growth": {"max": 1.99, "p99": 1.41}})
    line = {"id": "N1", "says": "smooth grading", "kind": "needed", "measure": {"what": "growth", "stat": "max"},
            "at_most": 1.7}
    assert ACC.check_line(line, lambda r: True) == ""
    assert ACC.measure(line, mesh, "gmsh") == 1.99 and ACC.within(line, 1.99) is False
    assert ACC.measure({**line, "measure": {"what": "growth", "stat": "p99"}}, mesh, "gmsh") == 1.41


def test_the_worst_element_says_what_it_touches(tmp_path):
    from meshpipeline.engineer import scene as SC
    from meshpipeline.engineer import session as S
    sc = object.__new__(SC.Scene)
    sc.facts = {"faces": [{"id": "F15", "kind": "Cylinder", "radius_mm": 1.5, "area_mm2": 28.3, "box_mm": [0] * 6,
                           "parts": ["P1"], "neighbours": ["F2"]},
                          {"id": "F2", "kind": "Plane", "area_mm2": 900.0, "box_mm": [0] * 6, "parts": ["P1"]}],
                "edges": [{"id": "E40", "kind": "Circle", "radius_mm": 1.5, "length_mm": 9.4, "box_mm": [0] * 6,
                           "parts": ["P1"]}]}
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    s._ensure_scene = lambda: sc
    row = s._placed({"rank": 1, "shape": 0.114, "touches": ["E40", "F15", "V3"]})
    assert [w["id"] for w in row["touches_what"]] == ["E40", "F15"]
    assert row["touches_what"][1]["kind"] == "Cylinder" and row["touches_what"][1]["radius_mm"] == 1.5
    inside = s._placed({"rank": 2, "touches": [], "inside": {"nearest_face": "F2", "depth_mm": 0.4}})
    assert inside["touches_what"][0]["kind"] == "Plane"


def test_the_prompt_asks_for_the_judgement_live_run_1_missed():
    from meshpipeline.engineer import prompts as P
    text = " ".join(P.ENGINEER.split())
    assert "A MISSED LINE WITH REBUILDS LEFT IS FIXED, NOT DELIVERED" in text            # (a)
    assert "LOOK AT THE MESH LIKE AN ENGINEER" in text and "measure growth" in text     # (b)
    assert "touches_what" in text and "never a feature named from a picture" in text    # (c)
    assert "COUNTS OF FEATURES" in text and "list exactly that many" in text            # (d)
    assert "rounded half up" in text                                                    # 7


@pytest.mark.skipif(not __import__("importlib").util.find_spec("gmsh"), reason="gmsh")
def test_every_build_is_looked_at_before_it_is_decided(tmp_path):
    """A (16 Dec): the build asks the engineer to look; the pictures come back from the close-ups it chooses."""
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import QUALITY, checker_passes, decide, session

    from meshpipeline.engineer.ports import Recorded, reply
    cad = SP.two_blocks(tmp_path)
    eng = Recorded([
        reply(("state_plan", {"message": "Default sizes.", "acceptance": QUALITY})),
        reply(("build", {})),
        reply(("look_views", {"show": ["iso"]})),
        reply(decide()),
        reply(("report", {"message": "Built it."})),
    ])
    s = session(tmp_path, cad, eng, checker_passes())
    asyncio.run(s.turn("mesh it"))
    tool = [m for m in eng.requests[2][0] if m.get("role") == "tool"][-1]
    assert "judge by eye" in str(tool["content"]) and "look_views" in str(tool["content"])
    after_look = eng.requests[3][0]
    pictures = [c for m in after_look for c in (m.get("content") if isinstance(m.get("content"), list) else [])
                if isinstance(c, dict) and c.get("type") == "image_url"]
    assert pictures, "the views the engineer chose were not shown to it"


# ------------------------------------------------- C. the part's shape: the engineer sees it, the run end says it in solid words
def test_the_mesh_volume_is_measured_against_the_cads_and_a_line_can_hold_it(tmp_path):
    import numpy as np

    from meshpipeline.engineer import acceptance as ACC
    from meshpipeline.engineer import gmsh_facts as GF
    from meshpipeline.engineer import session as S
    X = np.array([[0, 0, 0], [6, 0, 0], [0, 6, 0], [0, 0, 6], [6, 6, 6]], float)
    blocks = [{"kind": "tetrahedra", "v": 1, "conn": np.array([[0, 1, 2, 3], [1, 2, 3, 4]])}]
    vol = GF.mesh_volume(X, blocks)
    assert vol["mesh_mm3"] == pytest.approx(36.0 + 72.0) and vol["by_part_mm3"] == {"P1": vol["mesh_mm3"]}
    assert GF.mesh_volume(X, [{**blocks[0], "kind": "hexahedra"}]) is None
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    s._ensure_scene = lambda: SimpleNamespace(facts={"parts": [{"id": "P1", "volume_mm3": 96.4}]})
    facts = {"volume": dict(vol)}
    s._volume_vs_cad(facts)
    assert facts["volume"]["cad_mm3"] == 96.4 and facts["volume"]["off_pct"] == 12.03
    line = {"id": "N2", "says": "the mesh follows the part", "kind": "needed", "measure": {"what": "volume_off"},
            "at_most": 2}
    assert ACC.check_line(line, lambda r: True) == ""
    got = ACC.measure(line, SimpleNamespace(facts=facts), "gmsh")
    assert got == 12.03 and ACC.within(line, got) is False


def test_the_engineers_delivery_is_judged_and_said_as_a_solid(tmp_path):
    from meshpipeline.engines import cad_fidelity as CF
    (tmp_path / "quality.json").write_text(json.dumps({"fea": {"made_by": "engineer"}}))
    assert CF.is_solid_part(tmp_path, {})
    assert not CF.is_solid_part(tmp_path / "nothing", {})
    rec = {"verdicts": {"volume": CF.CONCERN, "mesh_to_cad": CF.CONCERN},
           "volume": {"what": "solid", "error": 0.121},
           "surface": {"mesh_to_cad": {"wall_off_share": 0.056, "max_cells": 2.4}}}
    said = " ".join(CF.concerns(rec))
    assert "The mesh's volume is 12.1% larger than your CAD's." in said
    assert "fluid" not in said and "cell" not in said and "wall" not in said
    assert "more than one element away" in said
    # a fluid's mesh keeps its own words
    fluid = " ".join(CF.concerns({**rec, "volume": {"what": "fluid", "error": 0.121}}))
    assert "fluid volume" in fluid and "one cell away" in fluid


def test_the_prompt_asks_for_the_parts_shape_line():
    from meshpipeline.engineer import prompts as P
    text = " ".join(P.ENGINEER.split())
    assert "measure volume_off" in text and "thin blade" in text and "volume.off_pct" in text


# --------------------------------------------- B. a picture can be attached after a run, and during the engineer's run
def _png() -> bytes:
    import io

    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (8, 8), (40, 90, 140)).save(b, "PNG")
    return b.getvalue()


def _attach(monkeypatch, *, job_id, status=None, engineer=False):
    import contextlib

    from meshpipeline.application import chat_attachments as ca
    from meshpipeline.application import engineer_chat as EC
    monkeypatch.setattr(ca, "_put", lambda *a, **k: None)
    monkeypatch.setattr(ca, "_drop", lambda *a, **k: None)
    monkeypatch.setattr(EC, "applies", lambda s: engineer)
    session = SimpleNamespace(id=SID, job_id=job_id, attachments={})

    class Repo:
        async def get_for_owner(self, db, sid, owner, organization_id=""):
            return session

        async def add_attachment(self, db, sid, owner, aid, entry, *, most, with_run=False):
            return "running" if session.job_id and not with_run else "added"

    class Db:
        async def get(self, model, key):
            return SimpleNamespace(status=status) if status else None

        async def commit(self):
            return None

    @contextlib.asynccontextmanager
    async def db_factory():
        yield Db()
    return asyncio.run(ca.accept(SID, "u1", name="shot.png", data=_png(), session_repo=Repo(), db_factory=db_factory))


def test_a_picture_is_kept_after_the_run_ended(monkeypatch):
    got = _attach(monkeypatch, job_id="11111111-1111-4111-8111-111111111111", status="succeeded")
    assert got["kind"] == "image"


def test_a_picture_is_kept_while_the_engineers_run_goes(monkeypatch):
    got = _attach(monkeypatch, job_id="11111111-1111-4111-8111-111111111111", status="running", engineer=True)
    assert got["kind"] == "image"


def test_another_routes_running_job_still_cannot_take_a_file(monkeypatch):
    from meshpipeline.application import chat_attachments as ca
    with pytest.raises(ca.Refused) as e:
        _attach(monkeypatch, job_id="11111111-1111-4111-8111-111111111111", status="running")
    assert e.value.line == ca.RUN_STARTED and e.value.status == 409


def test_the_run_box_hears_each_step_and_why_a_mesh_is_built_again(tmp_path):
    # live run 2: a propeller showed "Still designing the mesh" for 26 of its 29 minutes
    from meshpipeline.engineer import session as S
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    heard: list[str] = []

    async def on_tool(words):
        heard.append(words)
    s.on_tool = on_tool
    s.t = {"mode": "turn", "phase": "build", "messages": [], "builds": [], "running": False, "effort": "",
           "rebuilds": 0, "best": None}
    asyncio.run(s._call("look_parts", {}, S.TurnOutcome()))
    assert heard == [S.DOING["look_parts"]]
    s.t.update(builds=["b1"], rebuild_why=S._short_why("The grading is 1.82 at the tip of b1, against 1.7. Then more."))
    n = s.s.get("next_build", 1)
    assert s.doing_words("build") == f"Building mesh {n} again: the grading is 1.82 at the tip of mesh 1, against 1.7"
