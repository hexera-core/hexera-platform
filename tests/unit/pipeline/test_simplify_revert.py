"""pipeline/simplify_revert: a run about to end on a failure of the SIMPLIFIED part gets one more mesh on the geometry
the simplification replaced - and says so."""
from __future__ import annotations

import asyncio


def _geo(tmp_path, name):
    from tests._geometry_support import materialized
    sub = tmp_path / name
    sub.mkdir()
    return materialized(sub, marker=name)


def _failed_simplified_run(tmp_path):
    """A run meshing its simplified part, whose last attempt failed with no sound mesh to deliver."""
    upload, simplified = _geo(tmp_path, "upload"), _geo(tmp_path, "simplified")
    state = {"job_id": "j1", "geometry": simplified.to_state(), "simplify_requested": True,
             "simplify_lineage": {"original": upload.ref.identity(), "simplified": simplified.ref.identity(),
                                  "replaced_geometry": upload.to_state(),
                                  "simplified_geometry": simplified.to_state(), "features": ["hole0"]},
             "simplify_attempt": {"attempted": True, "status": "simplified", "outcome": "simplified",
                                  "verification": {"accepted": ["hole0"], "budget": 0.001, "spent": 0.0001,
                                                   "estimated_change": -0.0001}},
             "executor_success": False, "executor_failed_gate": "volume_mesh", "executor_failure_cause": "mesh_failed",
             "executor_failure_facts": {"x": 1}, "retry_count": 3}
    return state, upload, simplified


def test_a_failed_run_on_the_simplified_part_goes_back_to_the_geometry_it_replaced_once(tmp_path, monkeypatch):
    from meshpipeline.engines import resolution_policy as rp
    from meshpipeline.pipeline import graph
    monkeypatch.setattr(rp, "deliverable_sound", lambda state: None)
    state, upload, _ = _failed_simplified_run(tmp_path)
    assert graph._sound_or_end(state) == "node_simplify_revert"
    from meshpipeline.pipeline.simplify_revert import node_simplify_revert
    update = asyncio.run(node_simplify_revert(state))
    assert update["geometry"]["ref"]["sha256"] == upload.ref.sha256
    assert update["executor_failed_gate"] == "" and update["executor_failure_facts"] == {}
    assert update["simplify_lineage"]["reverted"] == {"done": True, "gate": "volume_mesh", "cause": "mesh_failed",
                                                      "unsuitable": "", "attempt": 3}
    # ...and a failure of the original ends the run as it always did: never a second revert
    after = {**state, **update}
    assert graph._sound_or_end(after) == graph._END


def test_an_earlier_sound_mesh_is_delivered_before_any_revert(tmp_path, monkeypatch):
    from meshpipeline.engines import resolution_policy as rp
    from meshpipeline.pipeline import graph
    monkeypatch.setattr(rp, "deliverable_sound", lambda state: {"attempt": 1})
    state, *_ = _failed_simplified_run(tmp_path)
    assert graph._sound_or_end(state) == "node_deliver_sound"


def test_no_revert_without_a_simplified_part_in_use_or_on_a_dispute(tmp_path, monkeypatch):
    from meshpipeline.pipeline.simplify_promote import revert_wanted
    state, upload, _ = _failed_simplified_run(tmp_path)
    assert revert_wanted({**state, "geometry": upload.to_state()})[0] is False      # a resume meshes the upload
    assert revert_wanted({**state, "user_dispute": True})[0] is False
    assert revert_wanted({"simplify_lineage": {}})[0] is False


def test_a_reverted_run_says_why_its_mesh_has_every_feature_and_hands_back_no_simplified_step(tmp_path):
    from meshpipeline.pipeline.simplify_promote import simplified_cad_is_meshed, simplify_lineage_record
    from meshpipeline.pipeline.simplify_result import REVERTED_UNDELIVERED_WORDS, REVERTED_WORDS, section
    from meshpipeline.pipeline.simplify_revert import node_simplify_revert
    state, *_ = _failed_simplified_run(tmp_path)
    state = {**state, **asyncio.run(node_simplify_revert(state))}
    assert section(state) == {"asked": True, "ran": False, "outcome": "reverted", "said": REVERTED_WORDS}
    assert section(state, delivered=False)["said"] == REVERTED_UNDELIVERED_WORDS
    record = simplify_lineage_record(state)
    assert record["reverted"] is True and record["meshed"] is False
    assert not simplified_cad_is_meshed(state)          # the simplified STEP is not delivered as the mesh's part


def test_the_graph_wires_the_revert_from_every_route_that_can_end_on_a_failure():
    """A route that can return a node the graph has no edge for is a runtime crash: pinned from the source, as the
    handback's wiring is (the hermetic tier stubs LangGraph's StateGraph)."""
    from pathlib import Path

    from meshpipeline.pipeline import graph as G
    src = Path(G.__file__).read_text(encoding="utf-8")
    assert 'b.add_node("node_simplify_revert"' in src
    assert 'b.add_edge("node_simplify_revert", "node_geometry_admission")' in src
    # route_after_executor's and route_after_handback's maps both name it: each can end through _sound_or_end
    assert src.count('"node_simplify_revert": "node_simplify_revert"') == 2
