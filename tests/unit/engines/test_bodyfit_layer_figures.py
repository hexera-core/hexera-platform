"""CFDREQ-905: the layer stack is told by two figures, both by wall area, from one function."""
from __future__ import annotations

import pytest

from meshpipeline.engines import layer_census as LC


def _per():
    # a body whose fillets are half its faces and 1% of its area: there the stack is cut, elsewhere it is whole
    return {"body": {"faces": 1000, "area_m2": 0.99, "area_with_any_layer": 1.0, "area_with_full_layers": 1.0,
                     "area_full_at_plan": 1.0, "coverage_pct": 100.0},
            "fillets": {"faces": 1000, "area_m2": 0.01, "area_with_any_layer": 1.0, "area_with_full_layers": 0.0,
                        "area_full_at_plan": 0.0, "coverage_pct": 20.0}}


def test_the_figures_are_by_area_not_by_faces():
    f = LC.layer_figures(_per())
    assert f["full_stack_area_pct"] == pytest.approx(99.0)
    assert f["any_layer_area_pct"] == pytest.approx(100.0)
    assert f["full_stack_basis"] == "at_plan"
    assert "area" in f["full_stack_words"] and "area" in f["any_layer_words"]
    # the old face count read the same wall as 60%
    faces = sum(v["coverage_pct"] * v["faces"] for v in _per().values()) / 2000
    assert faces == pytest.approx(60.0)


def test_without_a_plan_the_full_stack_is_read_by_shape():
    per = _per()
    for v in per.values():
        v.pop("area_full_at_plan")
    f = LC.layer_figures(per)
    assert f["full_stack_basis"] == "shape" and f["full_stack_area_pct"] == pytest.approx(99.0)
    assert LC.layer_figures({}) == {}


def test_the_stack_words_do_not_send_the_user_to_another_engine():
    from meshpipeline.pipeline.engine_fallback import deliverable_refusal
    c = deliverable_refusal("layer_stack", {}, {"coverage_pct": 62.0, "layers": 10})
    assert c is not None
    # RESULT-3 (168099657): the one figure the check judges, said with its bar
    assert "stands on 62% of the wall; the check needs 80%" in c["words"]
    assert "cfMesh" not in c["way_on"] and "engine" not in c["way_on"]
    assert "fewer layers" not in c["way_on"]
