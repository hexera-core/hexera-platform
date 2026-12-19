# Responsibility: Verify the server fixes from integration's live walk of 19 Dec (fea_bracket.step): no OK to press is
#   ever told, the server confirms the measured check by itself (a second confirm a no-op), the app's marks never reach
#   Opus or a person, the Proceed reply in plain words, a change carries only what the user asked, a message sent while
#   Opus answers waits for that answer, a change's press names the mesh it changes, and the expected count comes from
#   the part and the sizes.
# Boundaries: the real modules; the object store, the database and the route's neighbours stood in for.
from __future__ import annotations

import inspect
import time
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

SID = uuid.UUID("ddddeeee-4444-4444-b444-dddddddddddd")


# ------------------------------------------------------------------------------------------- (1) no OK to press
def test_the_check_facts_never_tell_of_an_ok_to_press():
    from meshpipeline.agents.intake import reply_writer as RW
    from meshpipeline.application import plan_sizes as PS
    assert "OK" not in RW.CHECK_DONE and "waiting for the user" not in RW.CHECK_DONE
    assert "nothing for the user to press" in RW.CHECK_DONE
    src = inspect.getsource(RW.while_checking)
    assert "until they confirm" not in src and "nothing for the user to press or confirm" in src
    typed = inspect.getsource(PS)
    assert "once the part check is confirmed" not in typed and "once the part check is done" in typed


# -------------------------------------------------------------------- (2) the server confirms the check by itself
def _check(**fea):
    from meshpipeline.application import fea_check
    return {"route": fea_check.STAGE_FEA, "status": "ready",
            "proposal": {"part": "fea_bracket", "size_mm": [120.0, 40.0, 30.0], "unit": "mm", "scale_to_m": 0.001,
                         "up_axis": "+z", "openings": []},
            "fea": {"single_part_only": False, "waiting": False, **fea}}


def test_the_body_is_what_the_page_sends_and_nothing_while_something_holds_the_part():
    from meshpipeline.application import check_by_itself as CB
    assert CB.measured_body(_check()) == {"part": "fea_bracket", "size_mm": [120.0, 40.0, 30.0], "unit": "mm",
                                          "scale_to_m": 0.001, "up_axis": "+z"}
    assert CB.measured_body(_check(single_part_only=True)) is None      # (fea_form.feaHolds)
    assert CB.measured_body(_check(waiting=True)) is None
    assert CB.measured_body({**_check(), "confirmed": {"by": "page"}}) is None
    assert CB.measured_body({**_check(), "status": "pending"}) is None
    assert CB.measured_body({**_check(), "route": "flow"}) is None
    odd = _check()
    odd["proposal"]["unit"] = "furlong"
    assert CB.measured_body(odd)["unit"] == "mm"                          # (geometry_form.unitOf)


async def test_the_server_confirms_what_was_measured_in_its_own_name(monkeypatch):
    from meshpipeline.api.v1 import geometry as G
    from meshpipeline.application import check_by_itself as CB
    seen = {}

    async def confirm(sid, body, owner, org, *, go_on, by):
        seen.update(sid=sid, body=body, owner=owner, go_on=go_on, by=by)
        return {"ok": True, "next": {"engineer_reply": "k1"}}
    monkeypatch.setattr(G, "get_check", AsyncMock(return_value=_check()))
    monkeypatch.setattr(G, "confirm_measured", confirm)
    got = await CB.confirm_if_free(SID, "alice", "", go_on=True)
    assert got["next"]["engineer_reply"] == "k1"
    assert seen["by"] == G.BY_SERVER and seen["go_on"] is True and seen["owner"] == "alice"
    assert seen["body"].part == "fea_bracket" and seen["body"].up_axis == "+z" and not seen["body"].amend


async def test_a_refused_or_held_confirm_is_none_and_never_raises(monkeypatch):
    from meshpipeline.api.v1 import geometry as G
    from meshpipeline.application import check_by_itself as CB
    monkeypatch.setattr(G, "get_check", AsyncMock(return_value=_check()))
    monkeypatch.setattr(G, "confirm_measured", AsyncMock(side_effect=HTTPException(409, "dispatched")))
    assert await CB.confirm_if_free(SID, "alice", go_on=False) is None
    monkeypatch.setattr(G, "get_check", AsyncMock(return_value=_check(waiting=True)))
    monkeypatch.setattr(G, "confirm_measured", AsyncMock(side_effect=AssertionError("confirmed while held")))
    assert await CB.confirm_if_free(SID, "alice", go_on=False) is None
    monkeypatch.setattr(G, "get_check", AsyncMock(side_effect=RuntimeError("store down")))
    assert await CB.confirm_if_free(SID, "alice", go_on=False) is None


async def test_the_page_s_confirm_after_the_server_s_is_answered_as_done(monkeypatch):
    from meshpipeline.api.v1 import geometry as G
    monkeypatch.setattr(G.gcfg, "GEOMETRY_CHECK_ENABLED", True)
    monkeypatch.setattr(G, "_owned_session", AsyncMock(return_value=SimpleNamespace(job_id=None,
                                                                                    geometry_source_id="src-1")))
    monkeypatch.setattr(G, "_read_json", lambda key: {"by": G.BY_SERVER, "source_id": "src-1",
                                                      "message": "GEOMETRY CHECK (confirmed by the user): x",
                                                      "patches": [{"p": 1}]})
    got = await G.confirm_check(SID, G.ConfirmIn(part="fea_bracket"), owner_id="alice", organization_id="")
    assert got["ok"] is True and got["already"] is True and got["next"] is None
    assert got["patches"] == [{"p": 1}]


@pytest.mark.parametrize("earlier", [{"by": "server", "source_id": "src-1", "message": "m"},      # another upload
                                     {"by": "page", "source_id": "src-2", "message": "m"},        # the page's own
                                     None])
async def test_only_the_server_s_confirm_of_this_upload_is_taken_as_done(monkeypatch, earlier):
    from meshpipeline.api.v1 import geometry as G
    from meshpipeline.application import geometry_confirmation as GCF
    monkeypatch.setattr(G.gcfg, "GEOMETRY_CHECK_ENABLED", True)
    monkeypatch.setattr(G, "_owned_session", AsyncMock(return_value=SimpleNamespace(job_id=None,
                                                                                    geometry_source_id="src-2")))
    monkeypatch.setattr(G, "_read_json", lambda key: earlier)

    class WentOn(Exception):
        pass

    def past(*a, **k):
        raise WentOn
    monkeypatch.setattr(GCF, "distinct_opening_names", past)     # (the route's next step: it went on to confirm)
    with pytest.raises(WentOn):
        await G.confirm_measured(SID, G.ConfirmIn(part="fea_bracket"), "alice", "")


def test_the_server_s_copy_says_who_confirmed_it_and_for_which_upload():
    from meshpipeline.api.v1 import geometry as G
    src = inspect.getsource(G.confirm_measured)
    assert '"by": by' in src and '"source_id"' in src
    assert "return await confirm_measured(session_id, body, owner_id, organization_id)" in inspect.getsource(
        G.confirm_check)


async def test_a_message_once_the_part_is_read_confirms_before_opus_answers(monkeypatch):
    from meshpipeline.agents.intake import reply_writer as RW
    from meshpipeline.api.v1 import chat
    from meshpipeline.application import card_press as CP
    from meshpipeline.application import check_by_itself as CB
    from meshpipeline.application import engineer_chat as EC
    row = SimpleNamespace(id=SID, owner_id="alice")
    repo = SimpleNamespace(get_for_owner=AsyncMock(return_value=row))

    @asynccontextmanager
    async def db():
        yield AsyncMock()
    monkeypatch.setattr(chat, "get_db", db)
    monkeypatch.setattr(RW, "check_confirmed", lambda sid, *a: False)
    monkeypatch.setattr(CP, "part_reading", lambda sid: {"state": "done"})
    monkeypatch.setattr(EC, "solid_path", lambda s: True)
    went = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(CB, "confirm_if_free", went)
    assert await chat._go_on_by_itself(SID, "alice", "", repo) is True
    assert went.await_args.kwargs["go_on"] is False       # (this message is the turn)
    went.reset_mock()
    monkeypatch.setattr(CP, "part_reading", lambda sid: {"state": "running"})
    assert await chat._go_on_by_itself(SID, "alice", "", repo) is False and not went.await_count
    monkeypatch.setattr(CP, "part_reading", lambda sid: {"state": "done"})
    monkeypatch.setattr(RW, "check_confirmed", lambda sid, *a: True)
    assert await chat._go_on_by_itself(SID, "alice", "", repo) is False and not went.await_count
    monkeypatch.setattr(RW, "check_confirmed", lambda sid, *a: False)
    monkeypatch.setattr(EC, "solid_path", lambda s: False)
    assert await chat._go_on_by_itself(SID, "alice", "", repo) is False and not went.await_count


def test_the_reading_s_end_confirms_and_its_turn_is_opus_s_answer(monkeypatch):
    from meshpipeline.application import check_by_itself as CB
    from meshpipeline.application import engineer_chat as EC
    seen = {}

    async def confirm(sid, owner, org, *, go_on):
        seen.update(sid=sid, go_on=go_on)
        return {"ok": True, "next": {"engineer_reply": "k-went-on"}}
    monkeypatch.setattr(CB, "confirm_if_free", confirm)
    assert EC._went_on(SimpleNamespace(id=SID, owner_id="alice", organization_id=None)) == "k-went-on"
    assert seen["go_on"] is True
    monkeypatch.setattr(CB, "confirm_if_free", AsyncMock(return_value=None))
    assert EC._went_on(SimpleNamespace(id=SID, owner_id="alice", organization_id=None)) == ""
    src = inspect.getsource(EC.wake_reading)
    assert "_went_on(row)" in src and "key or str(ask(" in src


# ------------------------------------------------------------------------------------ (3) the app's marks stripped
def test_the_app_s_leads_come_off_and_other_words_stay():
    from meshpipeline.contracts.user_notes import SYSTEM_LEADS, for_browser, without_lead
    drawing, confirmed = SYSTEM_LEADS[1], SYSTEM_LEADS[0]
    assert without_lead(f"{drawing} the part is still being drawn.") == "The part is still being drawn."
    assert without_lead(f"  {confirmed} {drawing} ok") == "Ok"
    assert without_lead("Finer at the holes, about 0.8 mm.") == "Finer at the holes, about 0.8 mm."
    assert without_lead("") == "" and without_lead(None) == ""
    shown = for_browser({"role": "assistant", "content": f"{drawing} it is being drawn."})
    assert shown["content"] == "It is being drawn."
    mine = {"role": "user", "content": f"{confirmed} a solid"}
    assert for_browser(mine) is mine         # (a user turn the app wrote is left out of the history elsewhere)


def test_opus_reads_and_says_no_mark_and_the_chat_answer_carries_none():
    from meshpipeline.api.v1 import chat
    from meshpipeline.application import engineer_chat as EC
    talk = inspect.getsource(EC._talk)
    assert "words = without_lead(text).strip() or FIRST_ASK" in talk
    assert "reply = without_lead(" in talk and "on_reply(without_lead(text)" in talk
    assert "out.reply = without_lead(out.reply)" in inspect.getsource(chat.chat_message)


# --------------------------------------------------------------------------------- (4) the Proceed reply, plainly
def test_the_proceed_reply_is_plain_words_with_no_job_id():
    from meshpipeline.agents.intake import approval as ap
    said = ap.accepted_line("fea_bracket.step", "0aa9fea5-129e-4654-8fe4-bbfc2cd28d68", None)
    assert said == "Started the mesh of fea_bracket.step."
    assert "Job ID" not in said and "queued" not in said and "0aa9" not in said


# ------------------------------------------------------------------- (5) a change carries only what the user asked
def _talk_after_delivery(mode="talk", delivered="b1"):
    return SimpleNamespace(t={"mode": mode}, s={"delivered": delivered})


@pytest.mark.parametrize(("control", "unasked"), [
    ({"op": "size", "where": ["rib_edges"], "size_mm": 1.2,
      "sources": {"size_mm": {"from": "derived", "how": "a third of the wall"}}}, True),
    ({"op": "size", "where": ["hole_rings"], "size_mm": 0.8,
      "sources": {"size_mm": {"from": "user", "quote": "about 0.8 mm"}}}, False),
    ({"op": "graded_size", "from": ["hole_rings"], "near_mm": 0.8, "far_mm": 3.0, "over_mm": 6.0,
      "sources": {"near_mm": {"from": "user", "quote": "about 0.8 mm"}, "far_mm": {"from": "measured", "look": "L2"},
                  "over_mm": {"from": "derived", "how": "x"}}}, False),
    ({"op": "growth", "rate": 1.2, "sources": {"from": "measured", "look": "L1"}}, True),
    ({"op": "group", "name": "rib_edges", "faces": ["F3"]}, False),
])
def test_after_a_delivery_a_command_none_of_the_user_s_words_backs_is_not_set(control, unasked):
    from meshpipeline.engineer.session import EngineerSession
    assert EngineerSession._unasked_change(_talk_after_delivery(), control) is unasked


def test_the_first_plan_and_a_build_turn_keep_the_engineer_s_own_choices():
    from meshpipeline.engineer.session import EngineerSession
    own = {"op": "size", "where": ["rib_edges"], "size_mm": 1.2, "sources": {"size_mm": {"from": "derived", "how": "x"}}}
    assert EngineerSession._unasked_change(_talk_after_delivery(delivered=None), own) is False
    assert EngineerSession._unasked_change(_talk_after_delivery(mode="build"), own) is False


def test_the_refusal_tells_opus_to_suggest_it_in_words():
    from meshpipeline.engineer import session as S
    assert "Suggest it in your reply" in S.UNASKED_CHANGE and "only once they agree" in S.UNASKED_CHANGE
    assert "if self._unasked_change(control):" in inspect.getsource(S.EngineerSession._add)


# -------------------------------------------------------------- (6) a message sent while Opus answers waits for it
def test_opus_is_answering_while_its_slot_thinks(monkeypatch):
    from meshpipeline.application import engineer_chat as EC
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k1", "status": "thinking", "since": time.time()})
    assert EC.answering(str(SID)) is True
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k1", "status": "thinking", "since": 1.0})
    assert EC.answering(str(SID)) is False              # (overdue: the next message is asked at once)
    monkeypatch.setattr(EC, "owed", lambda sid: {"key": "k1", "status": "done"})
    assert EC.answering(str(SID)) is False
    monkeypatch.setattr(EC, "owed", lambda sid: (_ for _ in ()).throw(RuntimeError("store")))
    assert EC.answering(str(SID)) is False


@pytest.mark.parametrize("answering", [True, False])
async def test_the_second_message_on_a_delivered_mesh_waits_for_the_first_answer(monkeypatch, answering):
    from meshpipeline.api.v1 import chat
    from meshpipeline.application import chat_attachments as ca
    from meshpipeline.application import engineer_chat as EC
    row = SimpleNamespace(id=SID, owner_id="alice", job_id=None, messages=[])
    repo = SimpleNamespace(get_for_owner=AsyncMock(return_value=row), append_message=AsyncMock())

    @asynccontextmanager
    async def db():
        yield AsyncMock()
    monkeypatch.setattr(chat, "get_db", db)
    monkeypatch.setattr(EC, "applies", lambda s: True)
    monkeypatch.setattr(EC, "mark_early", lambda *a: None)
    monkeypatch.setattr(chat, "_send_waiting", AsyncMock())
    monkeypatch.setattr(chat, "_no_card_yet", AsyncMock(return_value=False))
    monkeypatch.setattr(chat, "_brief", AsyncMock(return_value=None))
    monkeypatch.setattr(ca, "resolve", lambda s, a: [])
    monkeypatch.setattr(EC, "answering", lambda sid: answering)
    monkeypatch.setattr(EC, "hold", lambda sid, **k: "k-held")
    monkeypatch.setattr(EC, "ask", lambda s, **k: "k-asked")
    got = await chat._engineer_reply(repo, "alice", SID, "", text="make the ring finer still, about 0.8 mm")
    assert got.reply_later is True and got.engineer_reply == ("k-held" if answering else "k-asked")


def test_the_waiting_line_fits_any_answer_not_only_the_first():
    from meshpipeline.application import engineer_chat as EC
    assert "first" not in EC.WAITING_WORDS


# -------------------------------------------------------------------- (7) a change's press names the mesh it changes
@pytest.mark.parametrize(("data", "want"), [({"of_delivered": True}, "old-job"), ({}, None)])
async def test_the_press_on_a_change_card_carries_the_run_it_changes(monkeypatch, data, want):
    from meshpipeline.agents.intake import approval as ap
    from meshpipeline.agents.intake import message as msg
    from meshpipeline.application import card_press as CP
    from meshpipeline.application import card_rule as CR
    assert CR.OF_DELIVERED == "of_delivered"
    session = SimpleNamespace(id=SID, owner_id="alice", job_id="old-job")
    monkeypatch.setattr(msg, "arm_for_press", AsyncMock(return_value=("", session)))
    monkeypatch.setattr(CP, "_engineer", lambda s: True)
    monkeypatch.setattr(ap, "confirm_pending_approval",
                        AsyncMock(return_value=SimpleNamespace(ok=True, job_id="new-job", message="Started.")))
    ask = CP._Ask(session_id=SID, owner_id="alice", organization_id="", plan="", session_repo=None,
                  db_factory=None, send_change=None)
    got = await CP._start_plan(ask, session, {"kind": "plan", "data": data})
    assert got["job_id"] == "new-job" and got.get("change_of") == want


def test_the_change_card_is_marked_as_a_change_of_the_delivered_mesh():
    from meshpipeline.application import engineer_chat as EC
    src = inspect.getsource(EC._plan_card)
    assert '{"data": {CR.OF_DELIVERED: True}} if s.get("delivered")' in src


# ---------------------------------------------------- (8) the expected count from the part's volume and the sizes
FACTS = {"diag_mm": 112.0, "parts": [{"id": "P1", "volume_mm3": 50000.0, "faces": ["F1", "F2", "F3"]}],
         "faces": [{"id": "F1", "kind": "Plane", "area_mm2": 5000.0, "parts": ["P1"], "thickness_mm": 10.0},
                   {"id": "F2", "kind": "Cylinder", "radius_mm": 4.0, "area_mm2": 251.0, "parts": ["P1"]},
                   {"id": "F3", "kind": "Cylinder", "radius_mm": 4.0, "area_mm2": 251.0, "parts": ["P1"]}],
         "edges": [{"id": "E1", "length_mm": 25.0, "parts": ["P1"], "faces": ["F2"]}]}
FIRST = [{"op": "size", "where": ["all"], "size_mm": 3.0},
         {"op": "group", "name": "hole_rings", "faces": ["F2", "F3"]},
         {"op": "size", "where": ["hole_rings"], "size_mm": 1.2}]
CHANGE = [*FIRST, {"op": "size", "where": ["hole_rings"], "size_mm": 0.8}]


def test_finer_sizes_ask_for_more_elements_and_a_bigger_base_for_fewer():
    from meshpipeline.engineer import count_estimate as CE
    first, change = CE.density(FACTS, FIRST), CE.density(FACTS, CHANGE)
    assert 0 < first < change
    coarse = CE.density(FACTS, [{"op": "size", "where": ["all"], "size_mm": 6.0}])
    assert coarse < first
    assert CE.density(FACTS, [*FIRST, {"op": "size", "where": ["E1"], "size_mm": 0.5}]) > first
    assert CE.density(FACTS, [*FIRST, {"op": "graded_size", "from": ["F1"], "near_mm": 1.0, "far_mm": 3.0,
                                       "over_mm": 10.0}]) > first


def test_a_built_mesh_of_the_part_sets_the_scale():
    from meshpipeline.engineer import count_estimate as CE
    # (the walk: mesh 1 measured 32,138; the change, finer at the rings, came out at 46,605)
    lo, hi = CE.expected(FACTS, CHANGE, [(32138, FIRST)])
    mid = 32138 * CE.density(FACTS, CHANGE) / CE.density(FACTS, FIRST)
    assert lo <= mid <= hi and hi / lo < CE.RANGE_CALIBRATED[1] / CE.RANGE_CALIBRATED[0] + 0.05
    assert lo > 32138                                 # (finer than mesh 1: never fewer than it had)
    same = CE.expected(FACTS, FIRST, [(32138, FIRST)])
    assert same[0] <= 32138 <= same[1]


def test_with_no_build_yet_the_part_and_the_sizes_say_it_and_without_facts_nothing():
    from meshpipeline.engineer import count_estimate as CE
    lo, hi = CE.expected(FACTS, FIRST)
    mid = CE.TETS_PER_CUBE * CE.density(FACTS, FIRST)
    assert lo <= mid <= hi
    assert CE.expected({"parts": []}, FIRST) is None
    assert CE.expected({"parts": [{"id": "P1", "volume_mm3": 0}]}, FIRST) is None
    assert CE.expected(None, FIRST) is None            # type: ignore[arg-type]
    # (a build of another kind - its scale far off a tetrahedral mesh's - sets nothing)
    assert CE.expected(FACTS, FIRST, [(10, FIRST)]) == [lo, hi]


def test_counts_are_said_as_a_person_says_them():
    from meshpipeline.engineer import count_estimate as CE
    assert CE._round(32138) == 32000 and CE._round(46605) == 47000 and CE._round(987) == 990 and CE._round(7) == 7


def _session(engine="gmsh", builds=None, controls=CHANGE):
    from meshpipeline.engineer.session import EngineerSession
    me = SimpleNamespace(s={"engine": engine, "builds": builds or {}, "controls": controls},
                         _ensure_scene=lambda: SimpleNamespace(facts=FACTS))
    return EngineerSession._measured_expect(me)


def test_the_session_s_estimate_uses_its_measured_builds_and_only_on_the_tetrahedral_route():
    from meshpipeline.engineer import count_estimate as CE
    built = {"b1": {"ok": True, "elements": 32138, "controls": FIRST, "engine": "gmsh"},
             "b0": {"ok": False, "elements": 999, "controls": FIRST}}
    assert _session(builds=built) == CE.expected(FACTS, CHANGE, [(32138, FIRST)])
    assert _session() == CE.expected(FACTS, CHANGE)
    assert _session(engine="shell") is None and _session(engine="snappy") is None


def test_opus_is_given_the_count_and_the_card_keeps_it():
    from meshpipeline.engineer import prompts, session, tools
    assert 'got["expect_elements_now"] = expect' in inspect.getsource(session.EngineerSession._add)
    for name in ("_t_reply", "_t_state_plan"):
        assert "self._measured_expect() or own" in inspect.getsource(getattr(session.EngineerSession, name))
    assert "expect_elements_now" in inspect.getsource(prompts)
    assert "your own estimate of the element count" not in inspect.getsource(tools)
