"""PLAN-cfd-new2: a body flat across the flow (a rotor disc, a plate facing it) is measured across it.

A three-blade propeller 1.4 m across and 0.11 m along its axis had its far field sized in the 0.11 m: the box's sides
stood under one diameter from the blade tips. With no reference length typed it is now sized in the diameter, with
open-rotor margins in diameters, and the plan says which length was used."""
from __future__ import annotations

from meshpipeline.engines import far_field as FF

ROTOR = ([-0.7, -0.7, 0.0], [0.7, 0.7, 0.11])          # flow along +z, the rotor's axis
CAR = ([0.0, -0.9, 0.0], [4.5, 0.9, 1.4])              # flow along +x, the car's length


def test_a_rotor_is_measured_in_its_diameter_and_says_so():
    ref, flat, words = FF.chosen_ruler(*ROTOR, "+z", {})
    assert flat and abs(ref - 1.4) < 1e-9
    assert words == ("the body's largest extent across the flow (1,400 mm), not its 110 mm along it "
                     f"({FF.RULE_FLAT})")
    margins = FF.margins_from(None, None, None, flat=flat)
    assert margins == FF.FLAT_MARGINS
    dmin, dmax = FF.far_field_box(*ROTOR, margins, flow_axis="+z", reference_length_m=ref)
    # 5 diameters out to the side, 5 upstream, 10 downstream
    assert abs((dmax[0] - ROTOR[1][0]) - 7.0) < 1e-9
    assert abs((ROTOR[0][2] - dmin[2]) - 7.0) < 1e-9 and abs((dmax[2] - ROTOR[1][2]) - 14.0) < 1e-9


def test_our_own_proposed_length_along_the_flow_gives_way_but_a_typed_one_stands():
    proposed = {"reference_length_m": 0.11, "reference_length_proposed": True}
    assert FF.chosen_ruler(*ROTOR, "+z", proposed)[:2] == (1.4, True)
    assert FF.chosen_ruler(*ROTOR, "+z", {"reference_length_m": 0.11})[:2] == (1.4, True)   # the body's own length
    typed = {"reference_length_m": 0.3, "reference_length_typed": True}
    ref, flat, words = FF.chosen_ruler(*ROTOR, "+z", typed)
    assert (ref, flat) == (0.3, False) and words.startswith("your reference length")


def test_a_body_long_along_the_flow_is_unchanged():
    assert FF.chosen_ruler(*CAR, "+x", {}) == (None, False, "the body's length along the flow (our default)")
    assert FF.margins_from(None, None, None) == FF.DEFAULT_MARGINS
    # the same rotor with the flow across its disc is not flat across the flow
    assert not FF.is_flat_across(*ROTOR, "+x")
    # a wing (chord along the flow, span and thickness across it) keeps its chord
    wing = ([0.0, -1.5, 0.0], [0.5, 1.5, 0.3])
    assert not FF.is_flat_across(*wing, "+x") and FF.chosen_ruler(*wing, "+x", {})[1] is False
