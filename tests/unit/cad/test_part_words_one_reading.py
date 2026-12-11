# Responsibility: Verify NOTE-48 / NOTE-48b in the parts reading (cad/part_words.check): a size asked at a place the model's rows do not have ("1 mm on the threads") is never the whole part's - nothing set, the words wait for a click, as the card says - and "the whole part" / "everywhere" / "overall" sizes the whole model even when the reading tied it to one body.
# Boundaries: answers written here, no model.
from __future__ import annotations

import json

from meshpipeline.cad import part_words as PW

ONE = [{"id": "Part_1", "name": "", "diag_mm": 120.0},
       {"id": "Feature_1", "feature": True, "kind": "hole group", "name": "5 holes, 11 mm across"}]
SIX = [{"id": f"Part_{k}", "name": n, "diag_mm": 400.0}
       for k, n in enumerate(("Bottom_Plate", "Y_Panel", "mY_Panel", "Z_Panel", "mZ_Panel", "Block"), start=1)]


def _check(table, quote, parts, mm, extent="portion", words=""):
    phrase = {"parts": parts, "everything_else": False, "ask": "size", "min": mm, "max": mm, "unit": "mm",
              "quote": quote, "why": "read", "confidence": 0.9, "extent": extent, "extent_words": words}
    unsure: list = []
    entries, dropped, _w = PW.check(json.dumps({"phrases": [phrase], "words": []}), table, quote, unsure=unsure)
    return entries, dropped, unsure


def test_a_size_on_threads_the_part_does_not_have_sets_nothing_and_waits_for_a_click():
    entries, dropped, unsure = _check(ONE, "put 1 mm elements on the threads", ["Part_1"], 1)
    assert entries == []
    assert dropped and "no threads were found" in dropped[0]
    assert unsure[0]["none_of"] == "thread" and unsure[0]["rule"] == PW.RULE_PLACE_NOT_WHOLE


def test_the_part_named_by_its_own_word_is_still_the_whole_part():
    entries, _d, unsure = _check(ONE, "3 mm on the bracket", ["Part_1"], 3, extent="whole", words="the bracket")
    assert [e["parts"] for e in entries] == [["Part_1"]] and unsure == []


def test_a_piece_of_one_body_of_several_stands_as_that_body():
    entries, _d, unsure = _check(SIX, "2 mm on the edge of the block", ["Part_6"], 2)
    assert [e["parts"] for e in entries] == [["Part_6"]] and entries[0].get("piece") and unsure == []


def test_the_whole_part_sizes_every_body_even_when_tied_to_the_picked_one():
    entries, _d, _u = _check(SIX, "use 5 mm on the whole part", ["Part_6"], 5, extent="whole", words="the whole part")
    assert sorted(entries[0]["parts"]) == sorted(r["id"] for r in SIX)
    assert "whole model" in entries[0]["why"] and not entries[0].get("piece")


def test_this_whole_part_and_a_named_body_stay_that_body():
    entries, _d, _u = _check(SIX, "this whole part at 5 mm", ["Part_6"], 5, extent="whole", words="this whole part")
    assert entries[0]["parts"] == ["Part_6"]
    entries, _d, _u = _check(SIX, "the whole Block at 5 mm", ["Part_6"], 5, extent="whole", words="the whole Block")
    assert entries[0]["parts"] == ["Part_6"]


def test_a_piece_of_the_parts_own_shape_is_still_the_nearest_there_is():
    """NOTE-4 (m483 round 13): "1.5 mm elements on the vertical leg" of a one-body bracket is the whole part, told as the
    nearest there is - a piece of its shape, never a kind of place not found."""
    entries, dropped, unsure = _check(ONE, "1.5 mm elements on the vertical leg", ["Part_1"], 1.5)
    assert [e["parts"] for e in entries] == [["Part_1"]] and entries[0]["piece"] and dropped == [] and unsure == []
