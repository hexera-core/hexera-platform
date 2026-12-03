# Responsibility: Verify the repair view's "original" is the customer's own part: after a repair that declined, the
# run's geometry - unless a simplification was promoted after it, when the original is the geometry it replaced.
from __future__ import annotations

from tests._geometry_support import geometry_state

from meshpipeline.application.repair_viewer import paths_of


def _declined(**state):
    return {"repair_attempt": {"attempted": True, "outcome": "declined"}, **state}


def test_a_declined_repair_draws_the_runs_geometry(tmp_path):
    upload = geometry_state(tmp_path / "u", filename="part.step")
    original, repaired = paths_of(_declined(geometry=upload))
    assert str(original) == upload["local_path"] and repaired is None


def test_after_a_simplification_the_original_is_the_part_it_replaced(tmp_path):
    upload = geometry_state(tmp_path / "u", filename="part.step")
    simplified = geometry_state(tmp_path / "s", filename="part-simplified.step", marker="simplified")
    state = _declined(geometry=simplified, simplify_lineage={"replaced_geometry": upload})
    original, _ = paths_of(state)
    assert str(original) == upload["local_path"] != simplified["local_path"]


def test_a_repair_that_was_promoted_is_not_drawn_from_the_geometry(tmp_path):
    simplified = geometry_state(tmp_path / "s", filename="part-simplified.step")
    original, _ = paths_of(_declined(geometry=simplified, repair_lineage={"x": 1}))
    assert original is None
