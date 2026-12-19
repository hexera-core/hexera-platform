"""INT-tmp16 on the staged wall's and the inside wrap's passages: when the fluid is separate spaces and none joins an
inlet to an outlet, the hex core steps aside at once with the shared words and the way back to the openings, rather
than meshing pieces no flow case can be made of. Synthetic records only."""
from __future__ import annotations

from meshpipeline.engines.bodyfit import internal as I
from meshpipeline.engines.bodyfit.region_sanity import REMARK_CHOICE

ROLES = {"inlet": "inlet", "outlet_1": "outlet", "outlet_2": "outlet"}


def rec(roles: dict = ROLES) -> dict:
    return {"roles": dict(roles)}


def test_an_inlet_and_its_outlets_in_separate_spaces_step_aside_with_the_way_back() -> None:
    # a scroll holding the inlet and a duct holding both outlets, parted by a blank flange
    fluid = {"spaces": [{"openings": ["inlet"]}, {"openings": ["outlet_1", "outlet_2"]}]}
    got = I.unfed_spaces(fluid, rec())
    assert got is not None and got["code"] == "two_fluids"
    assert "inlet does not reach outlet_1 or outlet_2" in got["words"]
    assert "2 separate spaces" in got["words"]
    assert got["problem"]["users_to_settle"] is True
    assert got["problem"]["not_reached"] == ["outlet_1", "outlet_2"]
    assert got["choices"] == [REMARK_CHOICE]
    # INT-tmp45: its way forward, carried to the step-aside's refusal record
    assert got["way_forward"] == I.STOP_WAYS["two_fluids"]
    assert got["way_forward"]["choices"] == [REMARK_CHOICE]


def test_the_step_aside_record_carries_the_way_forward(tmp_path) -> None:
    from meshpipeline.engines.preflight import read_refusal
    way = I.STOP_WAYS["two_fluids"]
    I.write_aside_record(tmp_path, "two_fluids", "Hex core stepped aside: the inlet does not reach the outlet.", way)
    ref = read_refusal(tmp_path)
    assert ref is not None and ref.facts["stepped_aside"] is True and ref.facts["way_forward"] == way
    I.write_aside_record(tmp_path, "not_cad", "Hex core stepped aside: no CAD.")
    assert "way_forward" not in read_refusal(tmp_path).facts             # type: ignore[union-attr]


def test_a_fed_space_is_meshed_and_one_space_is_never_judged() -> None:
    fed = {"spaces": [{"openings": ["inlet", "outlet_1"]}, {"openings": ["outlet_2"]}]}
    assert I.unfed_spaces(fed, rec()) is None                     # INT-tmp16 meshes the fed space, tells the rest
    assert I.unfed_spaces({"spaces": [{"openings": ["inlet"]}]}, rec()) is None
    assert I.unfed_spaces({}, rec()) is None


def test_the_step_aside_says_where_the_inlets_space_is_and_that_it_is_a_pocket() -> None:
    # b001_012: the inlet marked on a closed knob opens into a 2 cm3 pocket; the box holding the outlet is 900 cm3
    fluid = {"spaces": [{"openings": ["inlet"], "volume_m3": 2.0e-6, "point": [0.041, -0.072, 0.105]},
                        {"openings": ["outlet"], "volume_m3": 9.0e-4, "point": [0.1, -0.05, 0.02]}]}
    got = I.unfed_spaces(fluid, rec({"inlet": "inlet", "outlet": "outlet"}))
    assert got is not None
    assert "The space inlet opens into holds about 2 cm3 near (41, -72, 105) mm" in got["words"]
    assert "far less than the largest space inside your part (900 cm3)" in got["words"]
    assert got["words"].endswith(". The standard mesher builds this mesh instead.")
    assert got["problem"]["inlet_space_at_mm"] == [41.0, -72.0, 105.0]
    assert got["problem"]["largest_space_cm3"] == 900.0
    assert "The space inlet opens into" in got["problem"]["words"]
    # two spaces of a like size: where, but no pocket words
    even = {"spaces": [{"openings": ["inlet"], "volume_m3": 5.0e-4, "point": [0, 0, 0]},
                       {"openings": ["outlet"], "volume_m3": 6.0e-4, "point": [1, 0, 0]}]}
    got = I.unfed_spaces(even, rec({"inlet": "inlet", "outlet": "outlet"}))
    assert got is not None and "holds about 500 cm3 near (0, 0, 0) mm" in got["words"]
    assert "far less" not in got["words"] and "largest_space_cm3" not in got["problem"]
    # the stop said on the engineer's route: the extra sentence stays, no other mesher is promised
    said = I.plain_stop_words(got["words"])
    assert "holds about 500 cm3" in said and "standard mesher" not in said


def test_a_piece_with_no_opening_does_not_hide_the_split() -> None:
    fluid = {"spaces": [{"openings": ["inlet"]}, {"openings": []}, {"openings": ["outlet_1"]}]}
    got = I.unfed_spaces(fluid, rec({"inlet": "inlet", "outlet_1": "outlet"}))
    assert got is not None
    assert "no opening" in got["words"] and "3 separate spaces" in got["words"]
