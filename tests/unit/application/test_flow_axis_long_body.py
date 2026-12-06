"""SETUP-tmp8: a long or flat body flows along its length, whichever axis it is drawn along, while nothing settled
which way is up; the user's words always win; a cube keeps its axis; the switch restores the old reading."""
from __future__ import annotations

import pytest

from meshpipeline.application import external_setup as ES
from meshpipeline.application.setup_words import read_setup_words
from meshpipeline.contracts import geometry_fields as GF

#: a streamlined hull-like body drawn along z (mm): 6.6 times longer than wide
HULL = [130.0, 110.0, 860.0]
#: a flat plate standing on its edge, its length along z (mm)
PLATE_STANDING = [10.0, 600.0, 1000.0]
PLATE_LYING = [1000.0, 600.0, 10.0]
CUBE = [500.0, 500.0, 500.0]


@pytest.fixture
def switch_off():
    GF.LONG_AXIS_ON[0] = False
    yield
    GF.LONG_AXIS_ON[0] = True


def _proposal(size, *, up_conf: float = 0.0) -> dict:
    up = {"up_axis": "+z", "up_axis_confidence": up_conf}
    settled = GF.up_settled_of(up)
    return {"size_mm": size, "flow": "external", **up,
            **GF.external_defaults({"size_mm": size}, None, "+z", up_settled=settled)}


def test_the_shape_rule():
    assert GF.long_axis(HULL) == ("z", "slender")
    assert GF.long_axis(PLATE_STANDING) == ("z", "flat")
    assert GF.long_axis(PLATE_LYING) == ("x", "flat")
    assert GF.long_axis(CUBE) is None
    assert GF.long_axis([500.0, 500.0, 900.0]) is None          # 1.8 x: squat, not long
    assert GF.long_axis([1000.0, 1000.0, 10.0]) is None         # a square plate has no length


def test_hull_drawn_along_z_flows_along_its_length():
    p = _proposal(HULL)
    assert p["flow_axis"] == "+z" and p["reference_length_mm"] == 860.0
    out = ES.settle(p, {}, read_setup_words(""))
    assert out["flow_axis"] == "+z" and out["reference_length_mm"] == 860.0
    # a guess: said, asked with one question, and the picks are along it or across it
    assert out["flow_axis_check"] is True and out["flow_axis_choices"] == ["+z", "+x"]
    assert out["setup_lines"][0]["text"].startswith("Air flows along the 86 cm length (+z)")


def test_hull_old_reading_with_the_switch_off(switch_off):
    p = _proposal(HULL)
    assert p["flow_axis"] == "+x" and p["reference_length_mm"] == 130.0


def test_a_settled_up_keeps_the_old_reading():
    p = _proposal(HULL, up_conf=0.9)
    assert p["flow_axis"] == "+x"
    assert GF.axis_of_longest_side(HULL, "+z", up_settled=True) == "+x"


def test_the_users_words_win():
    p = _proposal(HULL)
    out = ES.settle(p, {}, read_setup_words("flow along +y"))
    assert out["flow_axis"] == "+y" and out["flow_axis_by"] == "words"


def test_a_part_on_the_ground_never_flows_along_up():
    p = _proposal(HULL)
    out = ES.settle(p, {}, read_setup_words("it stands on the ground"))
    assert out["grounded"] is True and out["flow_axis"][1] != "z"


def test_flat_plate_standing_flows_along_its_length():
    p = _proposal(PLATE_STANDING)
    out = ES.settle(p, {}, read_setup_words(""))
    assert out["flow_axis"] == "+z" and out["reference_length_mm"] == 1000.0


def test_flat_plate_lying_unchanged():
    on = ES.settle(_proposal(PLATE_LYING), {}, read_setup_words(""))
    GF.LONG_AXIS_ON[0] = False
    try:
        off = ES.settle(_proposal(PLATE_LYING), {}, read_setup_words(""))
    finally:
        GF.LONG_AXIS_ON[0] = True
    assert on["flow_axis"] == off["flow_axis"] == "+x"


def test_cube_keeps_its_axis():
    on = ES.settle(_proposal(CUBE), {}, read_setup_words(""))
    GF.LONG_AXIS_ON[0] = False
    try:
        off = ES.settle(_proposal(CUBE), {}, read_setup_words(""))
    finally:
        GF.LONG_AXIS_ON[0] = True
    assert on["flow_axis"] == off["flow_axis"] == "+x"
    assert on["reference_length_mm"] == off["reference_length_mm"] == 500.0


def test_deterministic():
    a = ES.settle(_proposal(HULL), {}, read_setup_words(""))
    b = ES.settle(_proposal(HULL), {}, read_setup_words(""))
    assert a == b
