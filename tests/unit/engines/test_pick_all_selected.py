# Responsibility: Verify NOTE-31 / NOTE-32 on the readings of a real run (dev, 11 Dec, exercise_jion.igs): "5 mm nominal
# element size", then "on everything ive sslected here, mesh at 0.5mm" sent with 5 faces picked. The run sized the
# whole part at 0.5 mm (606,418 elements). The size is the picked faces', the whole mesh keeps its 5 mm, the parts
# reader's whole-part entry for those words is never applied, and the model spec keeps a one-part file's face ids.
# Boundaries: the readings are the run's own (its fea_plan.json), verbatim; no model is called and nothing is meshed.
from __future__ import annotations

import copy

import pytest

from meshpipeline.agents.intake import brief_reader as BR
from meshpipeline.engines import fea_part_sizes as PS
from meshpipeline.engines import mesh_requirements as MR

SAID = "on everything ive sslected here, mesh at 0.5mm"
FACES = [{"id": f, "label": f"{f.replace('_', ' ')} · curved 13 × 6.54 mm", "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}}
         for f in ("Face_31", "Face_60", "Face_12", "Face_11", "Face_61")]
NOTES = [{"text": "5 mm nominal element size"}, {"text": SAID, "faces": FACES}]


def _req() -> dict:
    # the requirements reading as the run kept it
    return {"sizes": {"global_mm": 5.0, "growth": None, "max_edge_mm": None, "min_edge_mm": None},
            "local": [{"id": "r2", "mm": 0.5, "quote": SAID, "what": "size", "where": "everything ive sslected here"}],
            "rows": [{"asked": "global element size 5 mm", "field": "global", "id": "r1", "quote": "5 mm nominal element size"},
                     {"asked": "elements of 0.5 mm at everything ive sslected here", "field": "local", "id": "r2",
                      "quote": SAID}]}


def _parts_reading() -> dict:
    # the parts reader's answer as the run kept it: the whole part, for the words sent with the pick
    return {"status": "used", "features": {"Feature_14": ["Face_31", "Face_32"]}, "dropped": [], "words": [],
            "entries": [{"ask": "size", "min_mm": 0.5, "max_mm": 0.5, "parts": ["Part_1"], "quote": SAID,
                         "everything_else": False, "confidence": 1.0}]}


@pytest.mark.parametrize("words", [SAID, "all the faces I picked at 1 mm", "all of these 2 mm", "everything here at 1 mm",
                                   "0.5 mm on the whole selection", "everything i selected, 0.5 mm"])
def test_a_whole_word_that_only_counts_the_pick_is_the_pick(words):
    assert MR.says_whole_mesh(words) is False


@pytest.mark.parametrize("words", ["2 mm overall", "5 mm everywhere", "entire mesh 2 mm", "make everything 2 mm",
                                   "the whole part at 5 mm and these at 1 mm", "5 mm on the rest of the part"])
def test_whole_mesh_words_stay_the_whole_mesh(words):
    assert MR.says_whole_mesh(words) is True


def test_the_size_goes_to_the_five_picked_faces_and_the_whole_mesh_keeps_its_five_mm():
    req = MR.bind_picks(_req(), NOTES)
    assert req["sizes"]["global_mm"] == 5.0
    (e,) = req["local"]
    assert e["faces"] == [f["id"] for f in FACES] and e["mm"] == 0.5 and e["rule"] == MR.RULE_PICKED
    assert "5 faces you picked" in e["where"]


def test_the_parts_readers_whole_part_entry_for_those_words_is_never_applied():
    req = MR.bind_picks(_req(), NOTES)
    ps = PS.without_picked_words(_parts_reading(), NOTES, req)
    assert ps["entries"] == [] and ps["dropped"] == []          # held by the pick: nothing to tell
    assert PS.sizes_of(ps) == {}                                 # no size for Part_1
    # ... and with no pick entry at all (a reading that made none) it is still not the part's, and that is told
    lone = PS.without_picked_words(_parts_reading(), NOTES, {"local": []})
    assert lone["entries"] == [] and PS.NOT_ON_PICK_WORDS in lone["dropped"][0]


def test_a_part_named_in_words_with_no_pick_is_left_as_the_reader_tied_it():
    ps = _parts_reading()
    assert PS.without_picked_words(ps, [{"text": SAID}], {}) is ps            # nothing picked: the reader's own
    other = copy.deepcopy(ps)
    other["entries"][0]["quote"] = "2 mm on the flange"
    assert PS.without_picked_words(other, NOTES, {}) is other               # other words than the pick's


def test_one_plain_size_with_a_pick_is_placed_even_when_the_reading_made_no_entry():
    req = {"sizes": {"global_mm": 5.0}, "local": [],
           "rows": [{"asked": "global element size 5 mm", "field": "global", "id": "r1", "quote": "5 mm nominal element size"}]}
    req = MR.bind_picks(req, NOTES)
    (e,) = req["local"]
    assert e["mm"] == 0.5 and e["faces"] == [f["id"] for f in FACES] and req["sizes"]["global_mm"] == 5.0
    assert any(r["id"] == e["id"] and r["field"] == "local" and "0.5 mm" in r["asked"] for r in req["rows"])


def test_a_range_or_two_sizes_with_a_pick_is_left_to_the_reading():
    req = MR.bind_picks({"sizes": {}, "local": [], "rows": []}, [{"text": "3-4 mm here", "faces": FACES}])
    assert req["local"] == []


def test_the_model_spec_keeps_the_faces_of_a_one_part_file():
    facts = {"bodies": [{"id": "Part_1", "name": "exercise jion"}]}
    items = [{"text": "5 mm nominal element size"}, {"text": SAID, "faces": FACES}]
    raw = [{"about": {"kind": "face", "ids": [f["id"] for f in FACES], "name": "selected curved faces"},
            "point": "Refine all selected faces to 0.5 mm mesh size.", "weight": "stated", "quote": SAID, "status": "applied",
            "set": [{"path": f"faces.{f['id']}.size_mm", "value": 0.5} for f in FACES]}]
    rows, counts = BR.checked_rows(raw, items, facts)
    assert counts["dropped_ids"] == 0 and counts["dropped_sets"] == 0
    assert [s["path"] for s in rows[0]["set"]] == [f"faces.{f['id']}.size_mm" for f in FACES]


def test_a_row_whose_every_setting_was_dropped_is_never_said_as_applied():
    facts = {"bodies": [{"id": "Part_1", "name": "exercise jion"}]}
    raw = [{"about": {"kind": "face", "ids": ["Face_999"], "name": "a face"}, "point": "0.5 mm there.", "weight": "stated",
            "quote": SAID, "status": "applied", "set": [{"path": "faces.Face_999.size_mm", "value": 0.5}]}]
    rows, counts = BR.checked_rows(raw, [{"text": SAID}], facts)
    assert counts["dropped_sets"] == 1 and rows[0]["status"] == "not_possible" and rows[0]["set"] == []
