# Responsibility: Verify the external-flow set-up the geometry check proposes (SETUP-1..5): the
# user's words first (ground, direction, nose, up), then the measured shape by rule (a slender body
# flows along its length; the pictures' nose only gives the sign), one short question when unsure,
# the two plain card lines - and that the confirmed set-up reaches the plan: the declaration, the
# ground patch, the flow axis and the reference length the far field is sized on.
# Boundaries: pure functions over stored-facts dicts; no CAD, no model, no store.
from __future__ import annotations

import copy

import pytest

from meshpipeline.agents.intake.flow import cfd_case
from meshpipeline.api.v1.geometry import ConfirmIn
from meshpipeline.application import geometry_check as gc
from meshpipeline.application.geometry_confirmation import confirmation_message, setup_said

WINDSOR_WORDS = "External aero on this car body at 40 m/s, sitting on the ground."

#: The Windsor body of the 3 Dec run as the scout stored it: 1055 x 429 x 343 mm, drawn yawed 2.6
#: degrees (no mirror plane square to an axis), four pins under it, a flat roof read as a cut face.
WINDSOR = {
    "body_kind": "single_solid", "input_kind": "solid-body", "flow": "external",
    "size_mm": [1054.6, 428.8, 343.42], "scale_to_m": 0.001, "unit": "mm",
    "confidence": {"input_kind": 0.6, "openings": 0.0}, "notes": [], "openings": [],
    "up_evidence": {"axis": "+z", "confidence": 0.8, "reason": "it stands on 4 feet (wheels, struts or legs) at its -z end"},
    "flow_axis_reading": [{"rule": "across", "axes": ["z"], "confidence": 0.6,
                           "reason": "one flat face covers the +z end, like a half model's symmetry plane"}],
    "reading": {"read": True, "symmetry": {"mirror": [False, False, False]}},
}


def _facts(**over) -> dict:
    f = copy.deepcopy(WINDSOR)
    f.update(over)
    return f


def _nose(axis: str, words: str = "") -> dict:
    """The picture model's answer as it came on the run: a car body, its nose read along `axis`."""
    v = {"part": "car body", "flow": "external", "input_kind": "solid-body", "openings": [], "confidence": 0.8,
         "nose_axis": axis, "flow_axis": "unknown"}
    return gc._flow_from_nose(v, (), words)


def _lines(p: dict) -> dict:
    return {line["key"]: line for line in p["setup_lines"]}


# ------------------------------------------------------------------ the Windsor run, fixed ----
def test_the_windsor_message_puts_it_on_the_ground_and_the_flow_along_its_length():
    p = gc._proposal(_facts(), _nose("-y", WINDSOR_WORDS), words=WINDSOR_WORDS)
    assert p["grounded"] is True and p["grounded_by"] == "words"
    # the pictures' nose across the 429 mm width is set aside: a slender body flows along its length
    assert p["flow_axis"] == "+x"
    assert p["reference_length_mm"] == pytest.approx(1054.6)
    assert not p["flow_axis_check"] and not p["setup_question"]
    lines = _lines(p)
    assert lines["flow_axis"]["text"] == "Air flows along the 1.05 m length (+x)"
    assert lines["grounded"]["text"] == "On the ground" and lines["grounded"]["source"] == "from your words"


def test_with_nothing_said_the_length_is_proposed_and_asked_not_asserted():
    p = gc._proposal(_facts(), None, words="")
    assert p["flow_axis"] == "+x" and p["grounded"] is False
    assert p["flow_axis_check"] and p["flow_axis_guessed"]
    assert p["setup_question"].startswith("Which way does the air flow: along the 1.05 m length (x)")
    assert p["flow_axis_choices"] == ["+x", "+y"]
    assert _lines(p)["flow_axis"]["source"] == "a guess - please check"
    assert _lines(p)["grounded"]["text"] == "In free air"


def test_a_squat_body_keeps_the_pictures_nose_but_only_as_a_guess():
    p = gc._proposal(_facts(size_mm=[500.0, 480.0, 300.0]), _nose("-y"), words="")
    assert p["flow_axis"] == "+y" and p["flow_axis_by"] == "pictures"
    assert p["flow_axis_check"] and p["setup_question"]


# --------------------------------------------------------------------- the words win ----
@pytest.mark.parametrize("words,axis,ref", [
    ("flow along +y please", "+y", 428.8),            # stated: never overridden, even across the length
    ("nose towards +x, on the ground", "-x", 1054.6),  # the air meets the nose
    ("wind from -x", "+x", 1054.6),
    ("40 m/s from the front, grounded", "+x", 1054.6),
    ("crosswind, on the ground", "+y", 428.8),
    ("flow along x", "+x", 1054.6),
])
def test_a_stated_direction_is_applied_as_said(words, axis, ref):
    p = gc._proposal(_facts(), _nose("-y", words), words=words)
    assert p["flow_axis"] == axis and p["flow_axis_by"] == "words"
    assert p["reference_length_mm"] == pytest.approx(ref)
    assert not p["flow_axis_check"]
    assert _lines(p)["flow_axis"]["source"] == "from your words"


def test_the_nose_in_the_words_reads_front_to_back():
    p = gc._proposal(_facts(), None, words="nose towards -x")
    assert _lines(p)["flow_axis"]["text"] == "Air flows front to back, along the 1.05 m length (+x)"


def test_free_air_in_the_words_takes_a_measured_ground_away():
    p = gc._proposal(_facts(grounded=True, grounded_from="it lies flat"), None, words="in free air please")
    assert p["grounded"] is False and p["grounded_by"] == "words"


def test_words_that_disagree_are_asked_about():
    p = gc._proposal(_facts(), None, words="on the ground. in free air")
    assert p["setup_question"].startswith("Your words disagree")
    assert p["grounded"] is False and p["grounded_by"] != "words"


def test_the_ground_from_words_stands_on_a_file_drawn_y_up():
    facts = _facts(size_mm=[1054.6, 343.42, 428.8],
                   up_evidence={"axis": "+y", "confidence": 0.8, "reason": "it stands on 4 feet at its -y end"})
    p = gc._proposal(facts, None, words=WINDSOR_WORDS)
    assert p["up_axis"] == "+y" and p["grounded"] is True
    assert p["flow_axis"] == "+x"           # along the ground, never into it


def test_up_from_the_words_turns_the_part():
    p = gc._proposal(_facts(), None, words="z up, on the ground")
    assert p["up_axis"] == "+z" and p["up_axis_from"] == "you said \"z up\""


def test_a_flow_into_the_ground_is_asked_about():
    p = gc._proposal(_facts(), None, words="flow along -z, on the ground")
    assert p["flow_axis"] == "-z" and p["flow_axis_check"]
    assert "into the ground" in p["setup_question"]


def test_a_yaw_angle_is_said_with_what_it_does():
    p = gc._proposal(_facts(), None, words="yawed 10 degrees, on the ground")
    assert p["yaw_deg"] == 10.0
    assert "turn the inflow 10°" in _lines(p)["yaw_deg"]["source"]


# ------------------------------------------------------------- the chain to the plan ----
def _confirm(p: dict, **over) -> ConfirmIn:
    body = ConfirmIn(input_kind="solid-body", flow="external", part="car body", size_mm=p["size_mm"],
                     flow_axis=p["flow_axis"], reference_length_mm=p["reference_length_mm"], extents=p["extents"],
                     grounded=p["grounded"], up_axis=p["up_axis"], unit="mm", **over)
    return body.model_copy(update={"setup_said": setup_said(body, p)})


def test_the_confirmed_setup_reaches_the_plan_with_its_ground_axis_and_length():
    p = gc._proposal(_facts(), _nose("-y", WINDSOR_WORDS), words=WINDSOR_WORDS)
    message = confirmation_message(_confirm(p))
    assert "The fluid travels along +x." in message
    assert "Reference length: 1055 mm along the flow." in message
    assert "The part stands on the ground." in message
    assert "The user's own words set this: on the ground (\"on the ground\")." in message
    case = cfd_case([{"role": "assistant", "content": message}], [])
    assert case is not None
    assert {"name": "ground", "type": "wall"} in case["patches"]
    assert case["extra"]["flow_axis"] == "+x"
    assert case["extra"]["reference_length_m"] == pytest.approx(1.055)


def test_the_default_reference_length_is_never_called_the_users():
    # the Windsor run's "Re 1.132e+06 on your reference length": 40 m/s on its 429 mm width, a length nobody typed
    p = gc._proposal(_facts(), None, words=WINDSOR_WORDS)
    message = confirmation_message(_confirm(p))
    assert "That is the part's length along the flow: our default, not a length the user gave." in message
    typed = confirmation_message(_confirm(p).model_copy(update={"reference_length_mm": 500.0,
                                                                "reference_length_typed": True}))
    assert "The user typed that reference length." in typed and "our default" not in typed


def test_the_far_field_is_said_with_its_numbers_as_our_default():
    p = gc._proposal(_facts(), None, words=WINDSOR_WORDS)
    far = _lines(p)["extents"]
    assert far["text"] == "Far field: 5 lengths ahead, 10 behind, 5 to each side, 5 above"
    assert far["source"].startswith("our default")
    free = _lines(gc._proposal(_facts(), None, words="in free air"))["extents"]
    assert free["text"].endswith("5 above and below")


class _Shot:
    def __init__(self, name, direction, up=(0.0, 0.0, 1.0)):
        self.name, self.direction, self.up = name, direction, up


def test_two_readings_of_the_nose_that_disagree_are_neither_used():
    # the Windsor run, as its notes tell it: the model said the nose is at -X, and named the left of
    # the "side" picture - a camera looking along x - which reads -y: flow along +y, across the car
    answer = {"part": "car body", "flow": "external", "input_kind": "solid-body", "openings": [],
              "confidence": 0.8, "nose_axis": "-x", "nose_view": "side", "nose_side": "left", "flow_axis": "unknown"}
    seen = gc._flow_from_nose(dict(answer), [_Shot("side", (-1.0, 0.0, 0.0))], "")
    assert seen["nose_axis"] == "unknown" and seen["flow_axis"] == "unknown"
    assert seen["nose_from"].startswith("not used")
    p = gc._proposal(_facts(), seen, words=WINDSOR_WORDS)
    assert p["flow_axis"] == "+x" and "+y" not in " ".join(p["notes"])
    # one reading alone still gives the sign along the length
    agree = gc._flow_from_nose({**answer, "nose_view": "front", "nose_side": "left"},
                               [_Shot("front", (0.0, 1.0, 0.0))], "")
    assert agree["nose_axis"] == "-x" and agree["flow_axis"] == "+x"


def test_a_ground_the_user_unticked_is_not_said_to_be_theirs():
    p = gc._proposal(_facts(), None, words=WINDSOR_WORDS)
    body = ConfirmIn(input_kind="solid-body", flow="external", flow_axis="+x", reference_length_mm=1054.6,
                     grounded=False, unit="mm")
    assert setup_said(body, p) == ""
    assert "free in the flow" in confirmation_message(body)


def test_a_part_drawn_in_metres_is_said_at_its_real_length():
    # the 0.182 x 0.182 x 0.0254 m plate of 5 Dec: size_mm is already real millimetres under the file unit, and
    # the words said "the 182 m length" and "the 182 m width" by scaling it a second time
    from meshpipeline.application.external_setup import direction_line, direction_question

    p = {"size_mm": [182.1, 182.0, 25.4], "scale_to_m": 1.0, "unit": "m", "flow_axis": "+x", "up_axis": "+z"}
    assert direction_line(p) == "Air flows along the 18.2 cm length (+x)"
    q = direction_question(p["size_mm"], "+z", "+x")
    assert "18.2 cm length" in q and "18.2 cm width" in q and " m length" not in q
