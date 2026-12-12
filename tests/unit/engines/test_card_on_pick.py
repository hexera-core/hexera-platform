# Responsibility: Verify NOTE-38, THE CARD PLACES WORDS SENT WITH A PICK ON THE PICK: Areen's message "on everything ive
# sslected here, mesh at 0.5mm" with 5 faces picked, and a reader answer that named the place in words with no ids
# ("selected curved faces"), is set on the 5 faces on "Your model" - applied, its group "The 5 faces you picked" -
# never "Not found yet ... click it on the model", and the chat's short way says the same; words that say the whole
# mesh, or a row about something other than a size, are left as read.
# Boundaries: plain data; the reader's answer stubbed (no model).
from __future__ import annotations

from meshpipeline.agents.intake import brief_reader as BR
from meshpipeline.agents.intake import plan_talk as PT
from meshpipeline.contracts import model_spec as MS

SAID = "on everything ive sslected here, mesh at 0.5mm"
IDS = ["Face_31", "Face_60", "Face_12", "Face_11", "Face_61"]
FACES = [{"id": f, "label": f"{f.replace('_', ' ')} · curved 13 × 6.54 mm",
          "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}} for f in IDS]
FACTS = {"bodies": [{"id": "Part_1", "name": "exercise jion"}]}
ITEMS = [{"text": "5 mm nominal element size"}, {"text": SAID, "faces": FACES}]
# the reader's answer as the console got it: the place in words, no ids, the next best "click it"
READ = {"about": {"kind": "face", "ids": [], "name": "selected curved faces"},
        "point": "Refine all selected faces to 0.5 mm mesh size.", "weight": "stated", "quote": SAID,
        "status": "next_best", "set": []}


def _card(rows):
    spec = MS.fold(rows, bodies=["Part_1"]) if hasattr(MS, "fold") else {"brief": rows}
    spec = {**spec, "brief": rows}
    return MS._brief_requirements(spec, parts=[{"id": "Part_1"}], names={}, edited=[], centres=None, boxes=None)


def test_a_size_sent_with_picked_faces_and_read_with_no_ids_is_set_on_those_faces():
    (row,), _counts = BR.checked_rows([dict(READ)], ITEMS, FACTS)
    assert row["about"]["kind"] == "face" and row["about"]["ids"] == IDS
    assert row["status"] == "applied" and [s["path"] for s in row["set"]] == [f"faces.{f}.size_mm" for f in IDS]
    assert all(s["value"] == 0.5 for s in row["set"])
    card = [r for r in _card([row]) if r.get("brief")]
    assert card[0]["target"]["name"] == "The 5 faces you picked" and card[0]["status"] == "applied"
    assert "Not found yet" not in card[0]["target"]["name"] and BR.CLICK_WHY not in card[0]["why"]
    # ...and the chat's short way says the same thing, from the same rule
    assert PT.plain_face_rows({"text": SAID, "faces": FACES})[0]["size"] == "0.5 mm"


def test_a_whole_model_size_read_from_the_picks_words_is_the_picks():
    raw = {**READ, "about": {"kind": "model"}, "status": "applied",
           "set": [{"path": "options.global_size_mm", "value": 0.5}]}
    (row,), _ = BR.checked_rows([raw], ITEMS, FACTS)
    assert row["about"]["ids"] == IDS and row["set"][0]["path"] == "faces.Face_31.size_mm"


def test_words_that_say_the_whole_mesh_or_ask_no_size_are_left_as_read():
    whole = {**READ, "quote": "2 mm overall", "point": "2 mm overall."}
    (row,), _ = BR.checked_rows([whole], [{"text": "2 mm overall", "faces": FACES}], FACTS)
    assert row["about"]["ids"] == []
    order = {**READ, "about": {"kind": "model"}, "quote": "use linear elements here", "point": "Linear elements.",
             "status": "applied", "set": [{"path": "options.element_order", "value": 1}]}
    (row,), _ = BR.checked_rows([order], [{"text": "use linear elements here", "faces": FACES}], FACTS)
    assert row["about"]["kind"] == "model"


def test_a_chat_turn_reads_what_the_card_actually_set():
    from meshpipeline.engines import promises as PK
    note = {"text": SAID, "faces": FACES}
    # before the card has read it: the run's own rule - set on the picked faces
    (got,) = PK.turn_outcome(note, None)
    assert got["status"] == PK.SET and got["where"].startswith("the 5 faces you picked")
    # the card's row, placed on the pick: set there
    (row,), _ = BR.checked_rows([dict(READ)], ITEMS, FACTS)
    (got,) = PK.turn_outcome(note, {"brief": [row]})
    assert got["status"] == PK.SET and got["where"] == "The 5 faces you picked" and "set on" in got["words"]
    # a row that set nothing is never told as set
    none = {**row, "status": "not_possible", "set": [], "why": "no setting for this in the model yet"}
    (got,) = PK.turn_outcome(note, {"brief": [none]})
    assert got["status"] == PK.NOT_PLACED and "not set" in got["words"]
