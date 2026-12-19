"""A fact is said once: Opus's own "no inverted elements" line beside the product floor's same line was said twice
("Met: no inverted elements (0); no inverted elements (0)", lab of 18 Dec)."""
from __future__ import annotations

from meshpipeline.engineer import session as SE
from meshpipeline.engineer.session import EngineerSession

FLOOR = [{"id": "valid", "says": "no inverted elements", "measure": {"what": "inverted"}, "at_most": 0,
          "kind": "quality", "product_floor": True}]
OPUS_SAME = {"id": "Q1", "says": "no inverted elements", "measure": {"what": "inverted"}, "at_most": 0}


def _session(lines: list) -> EngineerSession:
    s = EngineerSession.__new__(EngineerSession)
    s.purpose = "fea"
    s.s = {"builds": {"b1": {"engine": "gmsh", "elements": 244026, "measured": {"Q1": 0, "valid": 0},
                             "verdicts": {"Q1": True, "valid": True}}}}
    s.t = {"lines": lines, "best": "b1"}
    return s


def test_the_delivered_words_say_no_inverted_elements_once():
    words = _session([OPUS_SAME, *FLOOR])._fallback_words("stopped")
    assert words.count("no inverted elements (0)") == 1, words


def test_the_checklist_keeps_the_floor_line_for_a_line_that_measures_the_same_to_the_same_bar():
    lines = SE.with_floor([OPUS_SAME, {"id": "Q2", "says": "growth at most 1.7"}], FLOOR)
    assert [ln["id"] for ln in lines] == ["Q2", "valid"]


def test_a_line_with_another_bar_or_no_measure_is_kept():
    stricter = {"id": "Q3", "says": "worst shape at least 0.3", "measure": {"what": "min_quality"}, "at_least": 0.3}
    plain = {"id": "Q4", "says": "rows along the fillets"}
    floor = [*FLOOR, {"id": "words", "says": "said in plain words"}]
    assert [ln["id"] for ln in SE.with_floor([stricter, plain], floor)] == ["Q3", "Q4", "valid", "words"]
