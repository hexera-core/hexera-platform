# Responsibility: Verify what the check tells the user about a part the fluid flows through (CHECK-1..3) - a doubt
# about what they called it, the one question when the way the fluid goes is a guess that matters, what a fitting's
# flow region leaves out - and that the doubt and the fitting line reach the plan card through the declaration.
# Boundaries: pure functions over plain dicts; no CAD, no model, no store.
from __future__ import annotations

import pytest

from meshpipeline.api.v1.geometry import ConfirmIn, ConfirmedOpening
from meshpipeline.application import part_understanding as pu
from meshpipeline.application.geometry_confirmation import check_said, check_said_of, confirmation_message


def _o(i, d, c, n, role="outlet"):
    return {"id": i, "name": f"opening_{i}", "role": role, "shape": "circle", "diameter_mm": d, "centroid_mm": c,
            "normal": n, "confidence": 0.85}


#: s10's "reducer": a straight 96 mm pipe, 1 m long
PIPE = [_o(1, 96.0, [0, 0, 0], [-1, 0, 0], "inlet"), _o(2, 96.0, [1000, 0, 0], [1, 0, 0])]
#: s09's 32 mm PVC tee: a run along x, a branch along y; the bore steps down behind every socket
TEE = [_o(1, 32.0, [0, 0, 0], [-1, 0, 0], "inlet"), _o(2, 32.0, [100, 0, 0], [1, 0, 0]),
       _o(3, 32.0, [50, 50, 0], [0, 1, 0])]
#: the profiles cad/flow_reading measured behind the s09 tee's three mouths (the bore over the mouth's radius)
SOCKETS = {"reading": {"roles": {"profiles": {"1": [1.0, 1.0, 0.87, 0.87, 0.87, 0.87, 0.87, 1.0, 1.0, 1.0],
                                              "2": [1.0, 1.0, 0.87, 0.87, 0.87, 0.87, 0.87, 1.0, 1.0, 1.0],
                                              "3": [1.0, 1.0, 0.81, 0.81, 0.81, 0.87, 0.72]}}}}
#: a bend's wall coming closer bit by bit, and one jump with no straight bore after it: no socket
NO_SOCKETS = {"reading": {"roles": {"profiles": {"1": [1.0, 0.95, 0.9, 0.85, 0.8, 0.75], "2": [1.0, 0.85, 1.0, 1.0]}}}}


def _read(openings, words, facts=None):
    f = {"flow": "internal", "size_mm": [1000, 100, 100], **(facts or {})}
    und = pu.understand(f, openings, flow="internal", words=words)
    return und, pu.assign(openings, und, f), f


def test_a_reducer_with_two_equal_ends_is_doubted_in_one_plain_line():
    und, ops, _ = _read(PIPE, "Water flow through this reducer, I need the pressure drop")
    said = pu.doubt(und, ops)
    assert said == ("You called it a reducer, but both ends are 96 mm across, so this file has no change of size. "
                    "It will be meshed as it is; upload the reducer if that is the part you meant.")
    # a real reducer is not doubted; nor is a pipe called a pipe
    real = [_o(1, 96.0, [0, 0, 0], [-1, 0, 0], "inlet"), _o(2, 60.0, [1000, 0, 0], [1, 0, 0])]
    und, ops, _ = _read(real, "flow through this reducer")
    assert pu.doubt(und, ops) == ""
    und, ops, _ = _read(PIPE, "water through this pipe")
    assert pu.doubt(und, ops) == ""


def test_a_tee_with_two_openings_is_doubted():
    und, ops, _ = _read(PIPE, "water through this tee")
    assert pu.doubt(und, ops).startswith("You called it a tee, but this file has 2 openings.")


def test_a_tee_asks_which_way_the_fluid_goes_with_the_guess_in_names():
    und, ops, _ = _read(TEE, "Water through this tee, I need the pressure drop")
    q = pu.roles_question(und, ops)
    assert q.startswith("Which way does the fluid go? We guessed in at inlet, out at outlet_1 and outlet_2")
    assert "(the flow splitting)" in q and q.endswith("Change the roles below if it runs another way.")


def test_two_like_ends_ask_nothing_and_settled_roles_ask_nothing():
    und, ops, _ = _read(PIPE, "water through this pipe")
    assert pu.roles_question(und, ops) == ""
    und, ops, _ = _read(TEE, "a dividing tee")         # the words say splitting; which run end feeds is still asked
    assert "(the flow splitting)" in pu.roles_question(und, ops)
    settled = [{**o, "role_reason": {**o["role_reason"], "guess": False}} for o in ops]
    assert pu.roles_question(und, settled) == ""


def test_a_fitting_is_told_its_sockets_and_missing_straight_pipe():
    und, ops, f = _read(TEE, "Water through this tee", SOCKETS)
    assert pu.fitting_note(und, f, ops) == ("The flow region includes the sockets at each end and no straight pipe "
                                            "before or after; add pipe lengths in CAD if you want the fitting's own "
                                            "loss.")
    for facts in (None, NO_SOCKETS):
        und, ops, f = _read(TEE, "Water through this tee", facts)
        assert pu.fitting_note(und, f, ops).startswith("The flow region has no straight pipe before or after")
    und, ops, f = _read(PIPE, "water through this pipe")
    assert pu.fitting_note(und, f, ops) == ""          # a pipe is no fitting


def _body(ops, proposal=None, **over) -> ConfirmIn:
    body = ConfirmIn(input_kind="fluid-domain", flow="internal", part="pipe", size_mm=[1000.0, 96.0, 96.0], unit="mm",
                     openings=[ConfirmedOpening(**{k: o[k] for k in ("id", "name", "role", "diameter_mm", "centroid_mm")})
                               for o in ops], **over)
    return body.model_copy(update={"check_said": check_said(body, proposal)}) if proposal is not None else body


def test_the_doubt_and_the_fitting_line_reach_the_plan_card():
    und, ops, f = _read(PIPE, "Water flow through this reducer")
    proposal = {"part_doubt": pu.doubt(und, ops), "fitting_note": pu.fitting_note(und, f, ops)}
    message = confirmation_message(_body(ops, proposal))
    assert 'The check told the user: "You called it a reducer, but both ends are 96 mm across' in message
    lines = check_said_of([{"role": "assistant", "content": message}])
    assert lines == [proposal["part_doubt"]]
    und, ops, f = _read(TEE, "Water through this tee", SOCKETS)
    proposal = {"part_doubt": "", "fitting_note": pu.fitting_note(und, f, ops)}
    lines = check_said_of([{"role": "assistant", "content": confirmation_message(_body(ops, proposal))}])
    assert lines == [proposal["fitting_note"]]


@pytest.mark.parametrize("proposal", [None, {}, {"part_doubt": "", "fitting_note": ""}])
def test_nothing_told_carries_nothing(proposal):
    message = confirmation_message(_body(PIPE, proposal))
    assert "The check told the user" not in message
    assert check_said_of([{"role": "assistant", "content": message}]) == []


def test_the_brief_shows_what_the_check_told(monkeypatch):
    from types import SimpleNamespace

    from meshpipeline.application.intake_brief import build_brief
    und, ops, f = _read(PIPE, "Water flow through this reducer")
    message = confirmation_message(_body(ops, {"part_doubt": pu.doubt(und, ops)}))
    session = SimpleNamespace(request_txt="Internal flow through the pipe.", messages=[{"role": "assistant",
                                                                                         "content": message}])
    brief = build_brief(session)
    assert brief["check_said"] == [pu.doubt(und, ops)]
