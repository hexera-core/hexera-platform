# Responsibility: Verify that the server writes a limit the way every workspace screen does (ui/js/workspace/plot/
#   format.num): "limit 0.10", never "0.1"; "20 M", never "20000000"; and never rounds a limit it was given.
from __future__ import annotations

import pytest

from meshpipeline.engines import verdict_limits as VL


@pytest.mark.parametrize("value,text", [
    (0.1, "0.10"), (0.05, "0.05"), (0.2, "0.20"), (0.707, "0.707"), (0.012, "0.012"), (0, "0"),
    (1.8, "1.8"), (5, "5"), (70, "70"), (30.0, "30"), (135, "135"), (1000, "1,000"),
    (20_000_000, "20 M"), (2_500_000, "2.5 M"), (30_000, "30 k"), (12_500, "12.5 k"), ("none", "none")])
def test_a_limit_reads_as_the_screens_write_it(value, text):
    assert VL.limit_num(value) == text


def test_the_fea_shape_limit_row_says_0_10():
    rows = VL.fea_limits({"fea": {"plan": {"x": 1}}, "shape_limit": 0.1, "elements_under_floor": 3})
    row = next(r for r in rows if r["key"] == "elements_under_floor")
    assert row["label"] == "Elements past the shape limit (scaled Jacobian 0.10)"


def test_a_missed_limit_sentence_writes_its_limit_the_same_way():
    said = VL.words({"label": "Worst scaled Jacobian", "op": ">=", "limit": 0.1, "measured": 0.08})
    assert said == "Worst scaled Jacobian: measured 0.08, limit at least 0.10"
    said = VL.words({"label": "Cells", "op": "<=", "limit": 20_000_000, "measured": 21_400_000})
    assert said.endswith("limit at most 20 M")
    said = VL.words({"label": "Worst face non-orthogonality", "op": "<=", "limit": 70, "measured": 74.2})
    assert said == "Worst face non-orthogonality: measured 74.2, limit at most 70"
