# Responsibility: Verify the fixed reading of what the user's words state about an external-flow
# set-up (SETUP-1): the ground or free air, a signed axis, an axis without a sign, a nose or a "from"
# turned round, "from the front" and crosswinds, the up axis, a yaw angle - and that two statements
# that disagree settle nothing and are named as a conflict. A question states nothing.
# Boundaries: pure text rules; no model, no geometry.
from __future__ import annotations

import pytest

from meshpipeline.application.geometry_check import user_stated_flow_axes
from meshpipeline.application.setup_words import read_setup_words

#: (words, grounded, flow_axis, flow_line, along_length, across, up_axis, yaw_deg, conflict)
CASES = [
    # the Windsor run's first message (3 Dec): ground stated, direction not
    ("External aero on this car body at 40 m/s, sitting on the ground.", True, None, None, False, False, None, None, False),
    ("External aero at 40 m/s.", None, None, None, False, False, None, None, False),
    ("Car sitting on its wheels, drag at 30 m/s", True, None, None, False, False, None, None, False),
    ("grounded, flow along +x", True, "+x", None, False, False, None, None, False),
    ("flow along +x, +z up, on the road", True, "+x", None, False, False, "+z", None, False),
    ("drag at 40 m/s with a moving ground", True, None, None, False, False, None, None, False),
    ("a freestream velocity of 40 m/s, on the road", True, None, None, False, False, None, None, False),
    # free air
    ("in free air, nose towards -x", False, "+x", None, False, False, None, None, False),
    ("aircraft in free flight, wind from +y", False, "-y", None, False, False, None, None, False),
    ("not on the ground, 60 m/s", False, None, None, False, False, None, None, False),
    ("no ground plane please", False, None, None, False, False, None, None, False),
    ("out of ground effect, 10° yaw", False, None, None, False, False, None, 10.0, False),
    # directions
    ("flow along x, z up", None, None, "x", False, False, "+z", None, False),
    ("x-direction flow at 30 m/s", None, None, "x", False, False, None, None, False),
    ("the leading edge faces -y", None, "+y", None, False, False, None, None, False),
    ("40 m/s from the front", None, None, None, True, False, None, None, False),
    ("crosswind case, grounded", True, None, None, False, True, None, None, False),
    ("a 1.05 m long body, flow -y.", None, "-y", None, False, False, None, None, False),
    ("yawed 10 degrees, on the ground", True, None, None, False, False, None, 10.0, False),
    ("Y up please", None, None, None, False, False, "+y", None, False),
    # sizes are not axes; a question states nothing
    ("it is 1055 x 429 x 343 mm", None, None, None, False, False, None, None, False),
    ("Is it on the ground?", None, None, None, False, False, None, None, False),
    # contradictions: nothing settled, the conflict named
    ("on the ground. in free air", None, None, None, False, False, None, None, True),
    ("flow along +x and nose at +x", None, None, None, False, False, None, None, True),
    ("from the front, crosswind", None, None, None, False, False, None, None, True),
    ("flow along +y, nose at -x", None, None, None, False, False, None, None, True),
]


@pytest.mark.parametrize("words,grounded,axis,line,along,across,up,yaw,conflict", CASES)
def test_the_words_are_read_by_rule(words, grounded, axis, line, along, across, up, yaw, conflict):
    w = read_setup_words(words)
    assert w.grounded is grounded
    assert w.flow_axis == axis
    assert w.flow_line == line
    assert w.along_length is along
    assert w.across is across
    assert w.up_axis == up
    assert w.yaw_deg == yaw
    assert bool(w.conflicts) is conflict


def test_what_said_it_is_kept_word_for_word():
    w = read_setup_words("External aero on this car body at 40 m/s, sitting on the ground.")
    assert w.ground_said == "on the ground"
    assert read_setup_words("in free air, nose towards -x").flow_said == "nose towards -x"


def test_a_nose_is_the_flow_turned_round_for_the_picture_models_check_too():
    # the model's flow_axis counts as the user's words only when it is what the words state
    assert user_stated_flow_axes("nose towards -x") == {"+x"}
    assert user_stated_flow_axes("flow along -X, +z up") == {"-x"}
    assert user_stated_flow_axes("External aero on this car body at 40 m/s, sitting on the ground.") == set()
