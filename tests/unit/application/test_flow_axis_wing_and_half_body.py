"""SETUP-tmp6/7: which way the air meets a wing. A half wing read out of a file with big reference sheets (4 Dec) came
out with the flow along its 1.53 m span, asked at 0.5, and its span proposed as the reference length - the air meets a
wing along its chord. A half body mirrored on its symmetry plane flows in that plane (measured, said); a thin flat part
much longer than wide meets the air along its width (a guess, asked)."""
from __future__ import annotations

import pytest

from meshpipeline.application import external_setup as ES
from meshpipeline.application.setup_words import read_setup_words

WING = [362.0, 1528.6, 32.4]          # chord x, span y, thickness z


def _settle(size, *, words="", facts=None, axis="+y", grounded=False):
    proposal = {"size_mm": size, "up_axis": "+z", "flow_axis": axis, "flow_axis_confidence": 0.5,
                "flow_axis_from": "the longest side", "grounded": grounded}
    return ES.settle(proposal, dict(facts or {}), read_setup_words(words))


def _half_model(normal=(0.0, 1.0, 0.0)):
    return {"air_region": {"found": True, "mirrored": True, "sheets": [
        {"face": 0, "kind": "plane", "role": "reference", "normal": [0.0, 0.0, 1.0]},
        {"face": 1, "kind": "plane", "role": "symmetry", "normal": list(normal)}]}}


def test_a_wing_meets_the_air_along_its_chord_and_is_still_asked():
    out = _settle(WING)
    assert out["flow_axis"][1] == "x"
    assert out["reference_length_mm"] == pytest.approx(362.0)
    assert out["flow_axis_check"] and out["flow_axis_question"]
    assert "along its width" in out["flow_axis_from"]


def test_a_half_wing_made_whole_flows_along_its_cut_face_said_not_asked():
    out = _settle(WING, facts=_half_model())
    assert out["flow_axis"][1] == "x" and out["reference_length_mm"] == pytest.approx(362.0)
    assert out["flow_axis_confidence"] >= ES.DIRECTION_SURE and not out["flow_axis_check"]
    assert not out.get("flow_axis_question")


def test_the_symmetry_plane_rules_out_its_own_axis_on_any_body():
    # a half car body cut lengthwise (normal y): the flow is along x even on a squat plan
    out = _settle([2000.0, 1900.0, 1400.0], facts=_half_model((0.0, 1.0, 0.0)), axis="+y")
    assert out["flow_axis"][1] == "x" and not out["flow_axis_check"]


def test_a_slanted_plane_names_no_axis():
    assert ES.symmetry_axis(_half_model((0.0, 0.7, 0.7))) is None
    assert ES.symmetry_axis({"air_region": {"found": True, "mirrored": False, "sheets": []}}) is None


@pytest.mark.parametrize("size,along", [
    ([4500.0, 1800.0, 1400.0], "x"),      # a car: slender, not flat - along its length
    ([1000.0, 1000.0, 40.0], None),       # a square plate: neither rule
    ([300.0, 1500.0, 400.0], "y"),        # a tall slender body: along its length
])
def test_bodies_that_are_not_wings_keep_their_rules(size, along):
    out = _settle(size, axis="+" + ("y" if size[1] > size[0] else "x"))
    if along:
        assert out["flow_axis"][1] == along
    assert not ES.wing_like(size, "+z")


def test_the_users_words_still_win():
    out = _settle(WING, words="the flow is along y")
    assert out["flow_axis"][1] == "y" and out["flow_axis_by"] == ES.BY_WORDS
    out = _settle(WING, words="the flow is along y", facts=_half_model())
    assert out["flow_axis"][1] == "y"


def test_a_wing_on_the_ground_is_not_turned():
    # a flat plank lying on the floor is no wing in free air: the ground rule set stays as it was
    out = _settle(WING, grounded=True)
    assert "along its width" not in out["flow_axis_from"]
