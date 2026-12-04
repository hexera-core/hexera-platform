# Responsibility: Verify the external hex core's box patches (LAD-cfd-912): a body on the ground gets its own inlet,
# outlet, sides and top when the approved patches name them, a body in free air keeps one far-field patch and says why,
# the delivered mesh's far-field faces are put in their patches without a face moving; and whose reference length the
# far field is measured in is said by the flag the plan carries, else by the length itself.
from __future__ import annotations

import re

import numpy as np
from tests.unit.engines.test_layer_census import _write_column_mesh

from meshpipeline.engines.bodyfit import box_patches as BP
from meshpipeline.engines.bodyfit.driver import reference_length_words

FOUR = [{"name": "body", "type": "wall"}, {"name": "inlet", "type": "inlet"}, {"name": "outlet", "type": "outlet"},
        {"name": "sides", "type": "farfield"}, {"name": "top", "type": "farfield"}, {"name": "ground", "type": "wall"}]
GROUND = {"name": "ground", "axis": 2, "side": "min", "at_m": 0.0}


def test_the_four_are_read_off_the_approved_patches():
    assert BP.names_of(FOUR) == {"inlet": "inlet", "outlet": "outlet", "sides": "sides", "top": "top"}
    assert BP.names_of([{"name": "farfield", "type": "farfield"}]) == {}


def test_which_box_and_why():
    names, words = BP.box_choice(FOUR, GROUND)
    assert names and "its own inlet, outlet, sides and top" in words
    names, words = BP.box_choice([{"name": "farfield", "type": "farfield"}], GROUND)
    assert names == {} and "split them in your solver" in words
    names, words = BP.box_choice(FOUR, None)
    assert names == {} and words.startswith("The body is in free air, so the box is one far-field patch")


def test_each_box_face_goes_to_the_plane_it_lies_in():
    lo, hi = np.zeros(3), np.array([10.0, 4.0, 3.0])
    c = np.array([(0, 2, 1), (10, 2, 1), (5, 0, 1), (5, 4, 1), (5, 2, 3)], float)
    assert list(BP.face_keys(c, lo, hi, 0, 1, GROUND)) == ["inlet", "outlet", "sides", "sides", "top"]
    assert list(BP.face_keys(c, lo, hi, 0, -1, GROUND))[:2] == ["outlet", "inlet"]
    # Y up: the floor at y min, the top at y max, the sides across z
    y_up = {"axis": 1, "side": "min"}
    c2 = np.array([(5, 4, 1), (5, 2, 0), (5, 2, 3)], float)
    assert list(BP.face_keys(c2, lo, hi, 0, 1, y_up)) == ["top", "sides", "sides"]


def test_the_far_field_patch_is_split_in_the_mesh(tmp_path):
    pm = tmp_path / "polyMesh"
    _write_column_mesh(pm, [1.0, 1.0], nx=3)                      # 3 x 3 x 2: 'wall' at z = 0, 'side' the rest
    faces_before = sorted((pm / "faces").read_text().split("\n"))
    spec = {"far_name": "side", "flow_axis": 0, "flow_sign": 1, "ground": GROUND,
            "box_patches": {"inlet": "inlet", "outlet": "outlet", "sides": "sides", "top": "top"}}
    rec = BP.split_far_patch(pm, spec)
    assert rec["split"] and rec["faces"] == {"inlet": 6, "outlet": 6, "sides": 12, "top": 9}
    b = (pm / "boundary").read_text()
    assert "side\n" not in b.split("(", 1)[1].replace("sides", "") and re.search(r"^5\s*\n\(", b, re.M)
    assert sorted((pm / "faces").read_text().split("\n")) == faces_before        # the same faces, reordered
    from meshpipeline.engines.layer_census import _boundary
    bnd = _boundary(pm / "boundary")
    assert bnd["inlet"][1] == 6 and bnd["top"][0] == bnd["sides"][0] + 12


def test_no_split_named_leaves_the_mesh_alone(tmp_path):
    pm = tmp_path / "polyMesh"
    _write_column_mesh(pm, [1.0], nx=2)
    before = (pm / "boundary").read_text()
    assert BP.split_far_patch(pm, {"far_name": "side", "ground": GROUND})["split"] is False
    assert (pm / "boundary").read_text() == before


def test_the_case_contract_reads_the_split_box(tmp_path):
    import json

    from meshpipeline.engines.case_contract import _bodyfit_boundary
    spec = {"wall_name": "body", "far_name": "farfield", "ground": GROUND,
            "box_patches": {"inlet": "inlet", "outlet": "outlet", "sides": "sides", "top": "top"},
            "box_roles": {"inlet": "inlet", "outlet": "outlet", "sides": "farfield", "top": "farfield"}}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    assert _bodyfit_boundary(tmp_path).patches == {"body": "wall", "inlet": "inlet", "outlet": "outlet",
                                                   "sides": "farfield", "top": "farfield", "ground": "wall"}


BODY = ([0.0, 0.0, 0.0], [1.055, 0.39, 0.29])


def test_the_body_s_own_length_is_our_default_not_yours():
    assert reference_length_words({"reference_length_m": 1.055}, *BODY, 0) == (
        "the body's length along the flow (our default)")
    assert reference_length_words({"reference_length_m": 2.0}, *BODY, 0) == "your reference length"
    assert reference_length_words({}, *BODY, 0) == "the body's length along the flow"


def test_the_plan_s_flag_wins_over_the_length():
    assert reference_length_words({"reference_length_m": 1.055, "reference_length_typed": True}, *BODY, 0) == (
        "your reference length")
    assert reference_length_words({"reference_length_m": 2.0, "reference_length_proposed": True}, *BODY, 0) == (
        "the body's length along the flow (our default)")
