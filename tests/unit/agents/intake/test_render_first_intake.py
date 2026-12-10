# Responsibility: Verify RENDER FIRST (Areen, 10 Dec): the upload asks nothing; words that build a structural model
#       ("this solid, everything else a shell") say FEA by themselves; words that say nothing about the simulation get no
#       question until a go that cannot start without one; an FEA part's analysis is static unless said, never asked;
#       a picked face + "solid here, rest shell" becomes the mixed model (several bodies: the picked one solid, the rest
#       shells; one body: a shell keeping its thick regions solid, told as the next best).
# Boundaries: pure over messages and measured facts; no model, no store.
from __future__ import annotations

import pytest

from meshpipeline.agents.intake import flow
from meshpipeline.agents.intake import message as M
from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.api.v1.upload import EARLIER_UPLOAD_ACKNOWLEDGEMENTS, UPLOAD_ACKNOWLEDGEMENT
from meshpipeline.application import purpose_map as pm
from meshpipeline.application.geometry_confirmation import CONFIRMED_MARK, FEA_LEAD

FEA_DECLARATION = (f"{CONFIRMED_MARK} {FEA_LEAD}, input_kind solid-body: the part itself is meshed, "
                   "unit millimetres.")


def _plate(pid: str, z0: float) -> dict:
    return {"id": pid, "name": "", "size_mm": [400, 400, 10], "box_mm": [[0, 0, z0], [400, 400, z0 + 10]],
            "thin_axis": "z", "thickness_mm": 10, "holes": []}


def test_the_upload_asks_nothing_and_both_greetings_are_the_same_step():
    assert "?" not in UPLOAD_ACKNOWLEDGEMENT
    assert "click" in UPLOAD_ACKNOWLEDGEMENT.lower()
    for greeting in (UPLOAD_ACKNOWLEDGEMENT, *EARLIER_UPLOAD_ACKNOWLEDGEMENTS):
        assert flow.step_of(greeting) == (flow.PURPOSE,)


@pytest.mark.parametrize("words", [
    "I want this to be solid, everything else a shell",
    "solid here, rest shell",
    "keep this plate as hex, the others as shells",
    "bolts as springs and fixed at the base",
])
def test_words_that_build_a_structural_model_say_fea_by_themselves(words):
    reading = pm.read_purpose(words)
    assert reading.settled and reading.route == pm.ROUTE_FEA, reading.why


@pytest.mark.parametrize("words", ["make it nice and fine", "what is this part?"])
def test_words_that_say_nothing_of_the_simulation_ask_nothing(words):
    msgs = [{"role": "assistant", "content": UPLOAD_ACKNOWLEDGEMENT}, {"role": "user", "content": words}]
    assert not pm.read_purpose(words).settled
    # no purpose question closes the intake's answer: the part is on screen, the user goes on in their own time
    assert flow.return_line(msgs, approval_live=False) == ""


@pytest.mark.parametrize("go,yes", [("go", True), ("Mesh it", True), ("ok, start", True), ("proceed.", True),
                                    ("mesh it as a shell", False), ("make the bracket solid", False)])
def test_only_a_bare_go_is_the_moment_the_route_is_truly_missing(go, yes):
    assert M.go_without_route(go) is yes


def test_an_fea_part_is_static_unless_the_words_say_another_and_is_never_asked():
    plain = [{"role": "assistant", "content": UPLOAD_ACKNOWLEDGEMENT},
             {"role": "user", "content": "mesh this for stress"},
             {"role": "assistant", "content": FEA_DECLARATION}]
    assert flow.analysis_said(plain) == flow.DEFAULT_ANALYSIS
    assert not M.analysis_question_due(plain)
    assert flow.return_line(plain, approval_live=False) == ""
    modal = plain[:1] + [{"role": "user", "content": "a modal analysis please"}] + plain[2:]
    assert flow.analysis_said(modal) == "modal"
    # before the part is confirmed nothing is taken
    assert flow.analysis_said([plain[0], {"role": "user", "content": "FEA"}]) == ""


def test_a_picked_body_kept_solid_and_the_rest_shells_on_an_assembly():
    facts = {"bodies": [_plate("Part_1", 0), _plate("Part_2", 100), _plate("Part_3", 200)], "neighbours": [],
             "up": "z"}
    spec = R.rules_read([{"text": "I want this to be solid, everything else a shell",
                          "faces": [{"id": "Part_2_Face_4", "label": "Face 4"}]}], facts)
    got = {pid: b.get("treatment") for pid, b in spec["bodies"].items()}
    assert got == {"Part_1": "shell", "Part_2": "solid", "Part_3": "shell"}


@pytest.mark.parametrize("words,shell", [
    ("FEA on this, but only make this part a shell", {"Part_2"}),
    ("make everything else but this a shell", {"Part_1", "Part_3"}),
])
def test_region_asks_with_picks_set_the_shell_exactly_where_said(words, shell):
    # the founder's two asks (10 Dec): the shell only on the pick, or everywhere but the pick - the rest solid
    facts = {"bodies": [_plate("Part_1", 0), _plate("Part_2", 100), _plate("Part_3", 200)], "neighbours": [],
             "up": "z"}
    spec = R.rules_read([{"text": words, "faces": [{"id": "Part_2_Face_4", "label": "Face 4"}]}], facts)
    got = {pid: b.get("treatment") for pid, b in spec["bodies"].items()}
    assert got == {pid: ("shell" if pid in shell else "solid") for pid in ("Part_1", "Part_2", "Part_3")}, spec["said"]
    assert pm.read_purpose(words).route == pm.ROUTE_FEA


@pytest.mark.parametrize("answer,route", [("stress", pm.ROUTE_FEA), ("FEA", pm.ROUTE_FEA), ("CFD", pm.ROUTE_FLOW),
                                          ("air flowing around it", pm.ROUTE_FLOW)])
def test_the_go_question_is_one_plain_sentence_answered_in_the_users_own_words(answer, route):
    # RENDER FIRST (10 Dec): asked only at a go with no route, as a sentence - no buttons - and any plain answer settles it
    assert pm.choices_for(pm.DOMAIN_QUESTION) == []
    said = [{"role": "user", "content": "mesh it"}, {"role": "assistant", "content": pm.DOMAIN_QUESTION},
            {"role": "user", "content": answer}]
    assert pm.reading_for(said).route == route


@pytest.mark.parametrize("answer,kind", [("through it", "internal"), ("around it", "external"),
                                         ("it flows through the inside", "internal"), ("around", "external"),
                                         ("Inside.", "internal"), ("outside", "external")])
def test_through_or_around_is_a_sentence_answered_in_plain_words(answer, kind):
    # "CFD" alone: the one question is a sentence with no buttons, and the user's own words answer it
    from meshpipeline.agents.intake import flow
    from meshpipeline.application import flow_kind as fk
    assert pm.choices_for(flow.FLOW_KIND_QUESTION) == []
    got = fk.answer_reading(answer)
    assert got.tier == "said" and got.kind == kind, got
    # the short answer reads as one only beside the question: alone, "around" says nothing about a flow
    if answer in ("around", "outside", "Inside."):
        assert fk.words_reading(answer).tier != "said"


@pytest.mark.parametrize("words,route,kind", [("FEA on this", pm.ROUTE_FEA, ""),
                                              ("internal CFD", pm.ROUTE_FLOW, "internal"),
                                              ("external CFD", pm.ROUTE_FLOW, "external")])
def test_the_words_choose_the_route_and_its_screen(words, route, kind):
    reading = pm.read_purpose(words)
    assert reading.route == route
    if kind:
        assert reading.topology == kind, reading


def test_a_picked_face_on_a_one_piece_part_is_the_mixed_shell_told_as_the_next_best():
    facts = {"bodies": [_plate("Part_1", 0)], "neighbours": [], "up": "z"}
    spec = R.rules_read([{"text": "solid here, everything else a shell",
                          "faces": [{"id": "Part_1_Face_9", "label": "Face 9"}]}], facts)
    assert spec["bodies"]["Part_1"]["treatment"] == "shell"
    said = spec["said"][-1]
    assert said["status"] == "next_best" and R.KEPT_THICK_WORDS in said["applied_as"]
    assert said["why"] == R.PICKED_REGION_WHY
