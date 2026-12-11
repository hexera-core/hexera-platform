# Responsibility: Verify CHAT-new1..5 - what the chat says at the plan step is true: every ask in a message is answered
#       in the one reply (set, or not possible with why), never "I'll keep that in mind", the tray counts and shows
#       every ask in the user's whole words, the waiting line promises nothing it does not do, and a yes waits only for
#       requirements typed once the plan stood.
# Boundaries: pure over data (notes, readings and views as dicts); no model, no database, no worker.
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from meshpipeline.agents.intake import message as M
from meshpipeline.agents.intake import plan_reply as PR
from meshpipeline.agents.intake import plan_talk as PT
from meshpipeline.application import geometry_progress as GP
from meshpipeline.application import part_matches as PM
from meshpipeline.contracts import user_notes as UN
from meshpipeline.engines import mesh_requirements as MR

S10 = "around 500k cells, 5 boundary layers, first layer 0.05 mm"


def test_the_rule_ids_are_cited():
    assert PT.ASKS_RULE == "CHAT-new1" and PT.CHAT_TRUE_RULE == "CHAT-new2" and M.READ_FIRST_RULE == "CHAT-new5"


def _flow_view(text):
    notes = UN.clean([UN.make(text, source=UN.SOURCE_CHAT, turn=3)])
    rows = [{"field": "layers:wall", "asked": "5 boundary layers", "quote": "5 boundary layers", "from": "notes"},
            {"field": "near_wall", "asked": "first layer 0.05 mm", "quote": "first layer 0.05 mm", "from": "notes"}]
    sec = MR.section("used", requirements={**MR.empty(), "rows": rows})
    asks = PM.with_note_ids(PM.reader_asks(sec, route=PM.ROUTE_CFD), notes)
    view = PM.with_counts({"status": "done", "rows": [], "unsure": []}, notes, flow=True)
    return notes, {**view, "flow": True, "asks": asks}


def test_three_asks_in_one_message_are_all_said_in_the_one_reply():
    """3 Dec (S10-07): "around 500k cells, 5 boundary layers, first layer 0.05 mm" was answered only "I'll aim for
    about 500k cells"."""
    notes, view = _flow_view(S10)
    nid = notes[0]["id"]
    assert [a["how"] for a in view["asks"]] == ["set", "set"] and {a["note"] for a in view["asks"]} == {nid}
    got = PT.reply_for(notes[0], view, note_id=nid)
    assert "500k" in got and "5 boundary layers" in got and "first layer 0.05 mm" in got, got
    assert "in mind" not in got
    f = PR.facts(notes[0], view, note_id=nid)
    assert [a["what"] for a in f["asks_in_this_message"]] == ["5 boundary layers", "first layer 0.05 mm"]
    assert PR.check(got, f) == ""
    # the guard refuses the reply that named only the count
    assert PR.check("I'll aim for about 500k cells.", f).startswith("an ask left out")


def test_an_ask_this_mesh_cannot_take_is_said_at_once_with_why_never_promised():
    """3 Dec (S04-4, S06-10): "5 mm quads, two rows of elements around every hole" got "Noted. I'll keep ... in mind",
    then "Not applied" one line later."""
    text = "5 mm quads, two rows of elements around every hole"
    sec = MR.section("used", requirements=MR.empty(), not_applied=["two rows of elements around every hole"])
    view = {"status": "done", "rows": [], "unsure": [], "lines": [], "asks": PM.reader_asks(sec, route="fea")}
    got = PT.reply_for({"text": text}, view)
    assert got.startswith("I can't set “two rows of elements around every hole”: no mesh setting of ours matches")
    f = PR.facts({"text": text}, view)
    assert PR.check("Noted. I'll keep two rows around every hole in mind.", f).startswith("filler")
    assert PR.check("I'll put two rows of elements around every hole.", f).startswith(
        "an ask that is not applied, not said as such")
    assert PR.check("I can't put two rows of elements around every hole: no setting of ours does that.", f) == ""


def test_a_layer_ask_on_a_solid_mesh_is_said_not_used_here():
    rows = [{"field": "layers:wall", "asked": "5 boundary layers", "quote": "5 boundary layers", "from": "notes"}]
    asks = PM.reader_asks(MR.section("used", requirements={**MR.empty(), "rows": rows}), route="fea")
    assert asks[0]["how"] == PM.ASK_NOT_HERE and asks[0]["why"]
    assert PT.ask_said(asks[0]).startswith("“5 boundary layers” isn't used on this mesh: ")


def test_only_the_users_own_asks_count_never_a_proposed_or_team_row():
    rows = [{"field": "global", "asked": "global size 3 mm", "quote": "3 mm", "from": "notes", "proposed": True},
            {"field": "global", "asked": "global size 4 mm", "quote": "", "from": "standard"}]
    assert PM.reader_asks(MR.section("used", requirements={**MR.empty(), "rows": rows}), route="fea") == []
    assert PM.reader_asks({"status": "skipped"}, route="fea") == []


def test_an_ask_a_parts_row_already_says_is_not_said_twice():
    ask = {"what": "1 mm on the bore", "quote": "1 mm on the bore", "field": "local", "how": "set"}
    assert PM.covered(ask, [{"quote": "1 mm on the bore", "size": "1 mm"}])
    assert not PM.covered(ask, [{"quote": "3 mm on the flange", "size": "3 mm"}])
    assert PM.covered({**ask, "field": "cells:target"}, [{"count": {"value": 500_000}}])


def test_the_tray_lines_hold_every_ask_in_the_users_whole_words():
    long = "a very long sentence about the inlet, " * 4
    asks = [{"what": "5 boundary layers", "how": "set"},
            {"what": long.strip(), "how": "no_setting", "why": PM.NO_SETTING_WHY}]
    lines = PM.ask_lines(asks)
    assert lines[0] == "From your notes: 5 boundary layers." and long.strip() in lines[1]
    assert not any("…" in ln for ln in lines)


def test_the_waiting_line_promises_nothing_it_does_not_do():
    """3 Dec (S06-02): "Picture ready - answer in the chat and I'll name what I see", and nothing was named."""
    assert GP.WAITING_PICTURE == "Your part is ready - click on it or tell me what you need"
    assert "I'll name" not in GP.WAITING_PICTURE and "answer" not in GP.WAITING_PICTURE


def _locked(notes, *, users_then):
    msgs = [{"role": "user", "content": "mesh this bracket for stress"}, {"role": "assistant", "content": "plan"},
            {"role": "user", "content": "1 mm on the bore"}]
    return SimpleNamespace(messages=msgs, user_notes=notes,
                           intake_gate={"approval": {"proposal_msg_count": users_then}})


def test_a_yes_on_the_first_answer_alone_starts_the_run_at_once():
    """3 Dec (R-18): "Reading your notes first, then I'll start the run." on a run with no notes, and a second
    Proceed in the conversation."""
    first = UN.make("mesh this bracket for stress", source=UN.SOURCE_CHAT, turn=1)
    assert not M.typed_at_plan(_locked([first], users_then=1))
    assert asyncio.run(M.notes_unread(SimpleNamespace(content="Proceed"), _locked([first], users_then=1))) is False


def test_a_requirement_typed_once_the_plan_stood_still_holds_the_yes():
    first = UN.make("mesh this bracket for stress", source=UN.SOURCE_CHAT, turn=1)
    later = UN.make("1 mm on the bore", source=UN.SOURCE_CHAT, turn=2)
    assert M.typed_at_plan(_locked([first, later], users_then=1))
    box = UN.make("finer at the fillets", source=UN.SOURCE_CONSOLE, turn=1)
    assert M.typed_at_plan(_locked([first, box], users_then=1))
    assert "notes first" not in M.READING_FIRST_REPLY


# CHAT-new6 / CHAT-new7 and the wider sweep: no line says what did not happen

def test_a_typed_fluid_or_speed_is_never_said_as_assumed():
    """C-20: "For the flow around it, I've assumed air at 20 °C at 40 m/s" after the user typed 40 m/s."""
    from meshpipeline.agents.intake import flow
    typed = [{"role": "user", "content": "external aero over this car at 40 m/s"}]
    assert flow.conditions_question(typed).startswith(flow.EXTERNAL_TAKEN + " air at 20 °C at 40 m/s")
    assert flow.conditions_question([]).startswith(flow.EXTERNAL_LEAD)
    assert flow.is_conditions_question(flow.conditions_question(typed))


def test_a_shell_asked_is_said_back_and_a_shell_not_asked_never_is():
    """S05-12 / S06-01: "FEA shell mesh, static" was said back "Okay, an FEA mesh for a static stress analysis"."""
    from meshpipeline.agents.intake import step_ack as SA
    f = SA.facts(SA.PURPOSE, words="FEA shell mesh for static stress", route="fea", analysis="static",
                 analysis_label="Static stress")
    assert f["plain_version_that_is_exactly_right"] == "Okay, an FEA shell mesh for a static stress analysis."
    assert SA.check("Okay, an FEA mesh for a static stress analysis.", f) == "the shell mesh asked for not said"
    solid = SA.facts(SA.PURPOSE, words="static stress analysis of this bracket", route="fea", analysis="static",
                     analysis_label="Static stress")
    assert SA.check("Okay, an FEA shell mesh for a static stress analysis.", solid).startswith("a shell mesh said")
    assert SA.check("Got it, an FEA mesh for a static stress analysis.", solid).startswith("filler")


def test_the_change_and_unit_lines_carry_no_filler():
    from meshpipeline.agents.intake import unit_clarification as UC
    from meshpipeline.application import change_request as CR
    from meshpipeline.contracts.geometry_units import LengthUnit
    assert UC.noted(LengthUnit.metre) == "The file is in metres."
    plain = CR.plain_reply(CR.ChangeFacts(kind=CR.KIND_CHANGE, words="make it nicer"))
    assert not plain.startswith(("Noted", "Got it")) and "kept that as a requirement" in plain


def test_the_hex_core_layer_words_round_the_growth(monkeypatch):
    """S09-19: "5 layers growing 1.2203, the first ..." in the hex core plan."""
    from meshpipeline.engines.bodyfit import plan as BP
    monkeypatch.setattr(BP, "default_stack", lambda wall_m: (5, 0.0005, 1.2203))
    assert "5 layers growing 1.22, the first" in BP.layer_plan(None, 0.01, 0.01, "rule")["words"]
