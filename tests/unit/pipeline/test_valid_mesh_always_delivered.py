# Responsibility: Verify NODE-1 (clean-out batch 1, commit 2): a valid mesh is always delivered - an executor refusal
# drops a mesh only on a validity rail; every other refusal, by any gate old or new, is a concern on a delivered mesh.
# Boundaries: pure functions of pipeline/engine_fallback and pipeline/executor; no mesher runs.
from __future__ import annotations

import json

import pytest

from meshpipeline.pipeline import engine_fallback as lad
from meshpipeline.pipeline import executor as ex

SOUND = {"fatal": [], "cells": 120_000, "max_non_ortho": 62.0}


@pytest.mark.parametrize("gate", sorted(lad.VALIDITY_GATES))
def test_a_validity_rail_still_refuses(gate):
    assert lad.deliverable_refusal(gate, SOUND, {}) is None


def test_broken_cells_still_refuse_on_any_gate():
    assert lad.deliverable_refusal("boundary_types", {**SOUND, "fatal": ["3 negative-volume cells"]}, {}) is None
    assert lad.deliverable_refusal("quality_floor", SOUND, {"fatal": ["wrong oriented faces"]}) is None


@pytest.mark.parametrize("key, measured", [("min_sicn", 0.0), ("min_sicn", -0.2), ("min_quality", 0.0),
                                           ("min_quality", None), ("fea_inverted", 3), ("wall_faces", 0)])
def test_an_inverted_or_empty_mesh_still_refuses(key, measured):
    facts = {"checks": [{"key": key, "label": key, "measured": measured, "op": ">", "threshold": 0.01}]}
    assert lad.deliverable_refusal("quality_floor", SOUND, facts) is None
    assert lad.deliverable_refusal("sicn_floor", SOUND, facts) is None


def test_a_gmsh_flow_mesh_under_the_sicn_floor_is_delivered_with_its_number():
    facts = {"checks": [{"key": "min_sicn", "label": "element quality (SICN)", "measured": 0.004, "op": ">=",
                         "threshold": 0.01}]}
    c = lad.deliverable_refusal("sicn_floor", {**SOUND, "quality_bar": "cfd"}, facts)
    assert c is not None and c["kind"] == lad.GATE_CONCERN and c["rule"] == lad.RULE_VALID_IS_DELIVERED
    assert "0.004" in c["words"] and "0.01" in c["words"] and c["way_on"]


def test_vmtk_slivers_are_a_caveat_not_a_drop():
    """Inventory A10/A12: a positive-volume sliver is valid; VMTK's min_quality used to drop the mesh."""
    facts = {"checks": [{"key": "min_quality", "label": "tetrahedron quality", "measured": 0.003, "op": ">=",
                         "threshold": 0.01}]}
    c = lad.deliverable_refusal("quality_floor", SOUND, facts)
    assert c is not None and "tetrahedron quality 0.003" in c["words"]


def test_a_multiregion_skew_share_with_no_non_ortho_measured_is_a_caveat():
    facts = {"checks": [{"key": "skew_fraction", "label": "skewed faces (share)", "measured": 0.002, "op": "<=",
                         "threshold": 0.0005}]}
    c = lad.deliverable_refusal("quality_floor", {"fatal": [], "cells": 5_000}, facts)
    assert c is not None and "0.002" in c["words"]


def test_the_old_shape_words_still_lead_when_non_ortho_was_measured():
    facts = {"checks": [{"key": "max_non_ortho", "label": "non-orthogonality", "measured": 78.0, "op": "<=",
                         "threshold": 70.0}]}
    c = lad.deliverable_refusal("quality_floor", {**SOUND, "max_non_ortho": 78.0}, facts)
    assert c is not None and "78 degrees" in c["words"]


def test_a_flow_mesh_past_the_hard_non_ortho_bar_is_refused_on_any_row():
    # LAD-cfd-11: solver-unsafe is not valid for flow, whatever row the gate refused on
    facts = {"checks": [{"key": "min_quality", "label": "tetrahedron quality", "measured": 0.003, "op": ">=",
                         "threshold": 0.01}]}
    assert lad.deliverable_refusal("quality_floor", {**SOUND, "max_non_ortho": 88.0}, facts) is None


def test_a_boundary_type_refusal_is_said_in_what_the_check_proves():
    c = lad.deliverable_refusal("boundary_types", SOUND, {},
                                proves="Every boundary has the type its role needs")
    assert c is not None and "every boundary has the type its role needs" in c["words"]


def test_a_new_gate_nobody_listed_is_a_caveat_by_default():
    """The allow-list is gone: a gate added tomorrow never drops a valid mesh by default."""
    c = lad.deliverable_refusal("some_gate_added_later", SOUND, {})
    assert c is not None and c["gate"] == "some_gate_added_later"


def test_a_missing_confirmed_group_is_still_the_wrong_problem():
    assert lad.deliverable_refusal("patch_contract", SOUND, {"missing": ["inlet"], "extra": [], "mistyped": []}) is None


def test_a_retyped_or_extra_group_is_said_beside_the_mesh():
    c = lad.deliverable_refusal("patch_contract", SOUND, {
        "missing": [], "extra": ["defaultFaces"],
        "mistyped": [{"name": "outlet", "declared": "patch", "got": "wall"}]})
    assert c is not None
    assert "'outlet' came out as wall, not the patch you confirmed" in c["words"]
    assert "defaultFaces" in c["words"]


def test_an_unmeasured_plain_row_is_a_caveat_only_when_validity_was_measured():
    facts = {"unmeasured": ["size smoothness"], "unmeasured_keys": ["size_smoothness"]}
    assert lad.deliverable_refusal("quality_floor", SOUND, facts) is not None
    assert lad.deliverable_refusal("quality_floor", {"cells": 9}, facts) is None          # fatal never measured
    bad = {"unmeasured": ["wall"], "unmeasured_keys": ["wall_faces"]}
    assert lad.deliverable_refusal("quality_floor", SOUND, bad) is None


def test_a_cad_match_with_nothing_measured_still_refuses():
    assert lad.deliverable_refusal("cad_fidelity", SOUND, {}) is None


def test_the_engineer_built_marker_is_read_from_the_case(tmp_path):
    from meshpipeline.engines.cfd_engineer import MARK_KEY
    assert not ex._engineer_built(tmp_path)
    (tmp_path / "mesh_quality.json").write_text(json.dumps({MARK_KEY: {"made_by": "engineer"}}))
    assert ex._engineer_built(tmp_path)
    assert not ex._engineer_built(tmp_path / "missing")


def test_a_group_check_that_does_not_list_what_is_missing_still_refuses():
    assert lad.deliverable_refusal("patch_contract", SOUND, {}) is None
