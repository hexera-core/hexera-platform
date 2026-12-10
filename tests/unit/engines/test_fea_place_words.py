# Responsibility: Verify that places named by their shape in FEA notes (thin edges, roots) are found among the plan's measured zones or said not found, and never turn into a whole part made finer.
"""NOTE-30."""
from __future__ import annotations

from meshpipeline.engines import fea_part_sizes as PS
from meshpipeline.engines import fea_place_words as FW

ASK = ("Structural FEA mesh of this part for Nastran. Fine elements at the leading and trailing edges and the "
       "blade roots")


def test_the_places_are_read_from_the_ask():
    assert FW.places_in(ASK) == ["thin_edges", "roots"]
    assert FW.places_in("The trailing edge is where it was cut.") == []          # no ask for finer
    assert FW.places_in("refine the neck") == ["roots"]
    assert FW.places_in("") == []


def test_found_places_say_their_size_and_missing_ones_say_so():
    zones = [{"kind": "wall_spot", "size_m": 0.00055}, {"kind": "wall_spot", "size_m": 0.0006},
             {"kind": "junction", "size_m": 0.0015}, {"kind": "part", "size_m": 0.03}]
    rows = FW.placed(ASK, zones)
    assert [r["zones"] for r in rows] == [2, 1]
    said = FW.words(rows)
    assert "found in 2 place(s)" in said[0] and "0.55 mm to 0.6 mm" in said[0]
    assert "1.5 mm" in said[1]
    none = FW.words(FW.placed(ASK, [{"kind": "part", "size_m": 0.03}]))
    assert all("none found" in w for w in none)


def test_the_parts_reader_never_makes_whole_parts_finer_for_these_words():
    ps = {"status": "used", "features": {}, "parts": [],
          "entries": [{"ask": "refine", "parts": ["Part_1", "Part_2"], "quote": ASK}]}
    assert PS.sizes_of(ps) == {}
    plain = {**ps, "entries": [{"ask": "refine", "parts": ["Part_1"], "quote": "make Part_1 finer"}]}
    assert PS.sizes_of(plain)["Part_1"]["scale"] == 0.5
