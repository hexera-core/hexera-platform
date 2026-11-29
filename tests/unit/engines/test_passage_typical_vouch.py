# Responsibility: Verify CFDREQ-39: a hollow part's passage reading is vouched for by its typical passage, so its narrow spots reach the gap plan.
# Boundaries: engines/passage.typical_passage_vouched / choose_passage_radius on the readings the CFD board measured (28-29 Nov); nothing is meshed.
from __future__ import annotations

from meshpipeline.engines import passage as P


def _ports(lo: float, hi: float) -> dict:
    return {"min": lo, "p05": lo, "median": hi, "max": hi, "source": "ports"}


def test_a_bore_with_narrow_spots_is_vouched_by_its_typical_passage():
    # abc 00136432 (snappy staging): p05 1.0 mm, median 6.3 mm, ports 15.8-16.7 mm - refused on its narrow tail
    reading, ports = {"p05": 0.000997, "median": 0.006339}, _ports(0.015831, 0.016691)
    assert not P.vouched_by_ports(reading, ports)
    assert P.typical_passage_vouched(reading, ports)
    # abc 00123852 and 00186786
    assert P.typical_passage_vouched({"p05": 0.001882, "median": 0.008642}, _ports(0.02745, 0.097012))
    assert P.typical_passage_vouched({"p05": 0.000765, "median": 0.002996}, _ports(0.00484, 0.013585))
    # the same reading on cfMesh's hollow-wall test (plausible_radius held it to the smallest port's band)
    reading, ports = {"p05": 0.000997, "median": 0.006339}, _ports(0.015831, 0.016691)
    assert not P.plausible_radius(reading, ports)
    assert P.choose_passage_radius(reading, ports)["source"] == "chord"


def test_a_reading_off_the_metal_or_the_outer_skin_stays_refused():
    # the typical passage is the wall thickness (uniform, far under every port): abc 00120717, 00140625, 00172106,
    # and a uniform reading inside the ports' band (00131564: 1.03 / 1.37 mm behind a 3.7 mm port; a tube bank)
    for reading, ports in (({"p05": 0.001028, "median": 0.001372}, _ports(0.003745, 0.040597)),
                           ({"p05": 0.0074, "median": 0.0093}, _ports(0.03, 0.03)),
                           ({"p05": 0.003174, "median": 0.003174}, _ports(0.018899, 0.020295)),
                           ({"p05": 0.001171, "median": 0.001191}, _ports(0.007835, 0.023104)),
                           ({"p05": 0.001187, "median": 0.002975}, _ports(0.015855, 0.019819))):
        assert not P.typical_passage_vouched(reading, ports)
        assert P.choose_passage_radius(reading, ports) == ports
    # straight_reducer_015's outer skin and 006's wall gap, as before
    ports = _ports(0.05, 0.10)
    assert not P.typical_passage_vouched({"p05": 0.21, "median": 0.336}, ports)
    assert not P.typical_passage_vouched({"p05": 0.0043, "median": 0.0043}, ports)
    # a narrow tail at the field's clip floor is a failed read, not a passage
    assert not P.typical_passage_vouched({"p05": 1e-6, "median": 0.07}, ports)
    assert P.TYPICAL_VOUCH_RULE == "CFDREQ-39"


def test_the_fluid_boundary_test_is_unchanged():
    # a fluid boundary keeps its own range test (vouched_by_ports at FLUID_BOUNDARY_LOW): abc 00168920's 0.96 mm
    # tail behind a 37.5 mm port is still refused there
    reading, ports = {"p05": 0.000963, "median": 0.016819}, _ports(0.037461, 0.037461)
    assert P.choose_passage_radius(reading, ports, fluid_boundary=True)["source"] == "ports"
