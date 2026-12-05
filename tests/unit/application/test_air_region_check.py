"""AIR-tmp1/4 on the part check: a file read as the air round a part is checked on the part, said in one line, asked
when the reading is not sure, and read as a flow around it; any other file is checked as before."""
from __future__ import annotations

import pytest

pytest.importorskip("OCP")

from tests import air_region_shapes as S  # noqa: E402

from meshpipeline.application import flow_kind as FK  # noqa: E402
from meshpipeline.application import geometry_check as GC  # noqa: E402
from meshpipeline.application import geometry_confirmation as GCF  # noqa: E402


def _air(shape, tmp_path, name="air.step"):
    p = tmp_path / name
    S.write_step(shape, p)
    return GC._air_region(p, tmp_path)


def test_a_box_round_a_sphere_is_checked_on_the_sphere_and_said(tmp_path):
    shape, _ = S.positives(1.0)["box_minus_sphere"]
    air = _air(shape, tmp_path)
    assert air is not None and air["closed"]
    facts: dict = {"notes": []}
    GC.fold_air_region(facts, air)
    rec = facts["air_region"]
    assert rec["found"] and rec["confidence"] >= 0.9
    # the part's size is the body's, the enclosure said apart
    assert max(rec["body_size_mm"]) < max(rec["enclosure_size_mm"]) / 3
    assert facts["notes"][0].startswith("Your file was read as the air around the part")
    prop = GC.air_region_proposal(facts)
    assert prop is not None and prop["question"] == "" and prop["answers"] == list(GC.AIR_ANSWERS)
    got = FK._geometry(facts)
    assert got.kind == FK.EXTERNAL and got.case == "air_region"


def test_an_unsure_reading_is_asked(tmp_path):
    facts: dict = {"air_region": {"found": True, "confidence": 0.6, "rule": "AIR-tmp1", "line": "x"}}
    prop = GC.air_region_proposal(facts)
    assert prop is not None and "looks like the air around a part" in prop["question"]


@pytest.mark.parametrize("name", ["hollow_casting", "pipe_tee", "box_with_through_hole"])
def test_a_part_is_never_read_as_air(tmp_path, name):
    shape = S.negatives(1.0)[name]
    assert _air(shape, tmp_path) is None
    assert GC.air_region_proposal({"notes": []}) is None


def test_the_line_is_carried_to_the_plan_only_while_the_user_keeps_it():
    class Body:
        flow = "external"
        air_region = None
    prop = {"air_region": {"line": "Your file was read as the air around the part."}}
    assert "air around the part" in GCF.check_said(Body(), prop)
    Body.air_region = False
    assert GCF.check_said(Body(), prop) == ""
