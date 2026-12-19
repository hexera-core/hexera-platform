# Responsibility: Verify the plan card carries every requirement the user gave, a row each in their own words (18 Dec:
#   the card is the only place the list shows): Opus's commands whose numbers the user said, labelled by the place (a
#   named group, the whole part) or by what they set; the notes the user typed, under the faces picked with them; the
#   part's unit. A note an Opus row already quotes is not listed twice.
from __future__ import annotations

from types import SimpleNamespace

from meshpipeline.application import card_press as CP
from meshpipeline.application import engineer_chat as EC


def _user(quote: str) -> dict:
    return {"from": "user", "quote": quote}


def test_each_command_the_user_said_is_a_row_in_their_words():
    controls = [
        {"op": "group", "name": "holes", "faces": ["F3", "F4"]},
        {"op": "size", "where": ["F3", "F4"], "size_mm": 0.5, "sources": {"size_mm": _user("12 elements around each")}},
        {"op": "size", "where": ["all"], "size_mm": 4, "sources": {"size_mm": {"from": "derived", "how": "a tenth"}}},
        {"op": "count_target", "elements": 30000, "sources": {"elements": _user("under 30,000 cells")}},
        {"op": "layers", "where": ["wall"], "count": 3, "sources": {"count": _user("3 layers")}},
        {"op": "layers", "where": ["wall"], "count": 5, "sources": {"count": _user("make it 5 layers")}},
    ]
    assert EC.requirement_rows(controls) == [["Holes", "12 elements around each"],
                                             ["Cell limit", "under 30,000 cells"],
                                             ["Wall", "make it 5 layers"]]


def test_no_user_words_no_rows():
    assert EC.requirement_rows([{"op": "growth", "rate": 1.2, "sources": {"rate": {"from": "measured", "look": "L1"}}},
                                "junk", None]) == []


def test_the_notes_and_the_unit_are_rows_the_card_does_not_have_already(monkeypatch):
    from meshpipeline.application import engineer_part
    monkeypatch.setattr(engineer_part, "bound_unit", lambda sid: {"unit": "mm", "scale_to_metres": 0.001})
    session = SimpleNamespace(id="s1", geometry_interpretation_id="i1", user_notes=[
        {"text": "12 elements around each", "source": "chat", "faces": [{"id": "F3", "label": "Hole 1"}]},
        {"text": "keep the fillets smooth", "source": "chat", "faces": [{"id": "F7", "label": "fillet"}]},
        {"text": "no tets please", "source": "chat"},
        {"text": "team rule", "source": "team_settings"},
    ])
    rows = [["Plan", "2 mm tets"], ["Holes", "12 elements around each"]]
    assert CP.said_rows(session, rows) == [["Fillet", "keep the fillets smooth"], ["Your note", "no tets please"],
                                           ["Unit", "millimetres"]]


def test_no_unit_bound_no_unit_row(monkeypatch):
    session = SimpleNamespace(id="s1", geometry_interpretation_id=None, user_notes=[])
    assert CP.said_rows(session, []) == []
