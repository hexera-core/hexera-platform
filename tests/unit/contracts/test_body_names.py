# Responsibility: Verify NOTE-52 - a body is said to the user by the name the Parts list shows (the file's own name when
# it reads as one, else "part k"), alike in the result's rows, the chat's turn, the plan's lines, the assembly notes and
# a face chip. Dev, 11 Dec (H02): "Mesh part 6 as a solid", "Part_6 tied to the shells", "You asked for 3 mm elements
# on Part_2, Part_6" and "recorded for part 6", on a file whose bodies are Block, Bottom_Plate and Y_Panel.
# Boundaries: pure - the specs, plans and records are built here; no store, no CAD.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.application import model_spec as SPEC
from meshpipeline.cad import face_map as FM
from meshpipeline.cad.fea_assembly import _said_parts
from meshpipeline.contracts import body_names as BN
from meshpipeline.engines import fea_plan as FP
from meshpipeline.engines import promises as PR

NAMES = {"Part_1": "Bottom_Plate", "Part_2": "Y_Panel", "Part_6": "Block", "Part_7": "Body1"}


@pytest.mark.parametrize(("bid", "names", "one", "want"), [
    ("Part_6", NAMES, False, "Block"),
    ("Part_7", NAMES, False, "part 7"),          # an exporter's generic name says nothing
    ("Part_3", NAMES, False, "part 3"),
    ("Part_1", {}, True, "your part"),
    ("Feature_3", {}, False, "Feature_3"),
])
def test_one_name_for_a_body(bid, names, one, want):
    assert BN.said(bid, names, one=one) == want


def test_several_bodies_in_one_phrase():
    assert BN.listed(["Part_6", "Part_2", "Part_3"], NAMES) == "Block, Y_Panel and part 3"
    assert BN.is_id_said("Part_6") and BN.is_id_said("part 6") and BN.is_id_said("")
    assert not BN.is_id_said("Block")


def test_the_result_rows_name_the_body_as_the_parts_list_does():
    rec = {"parts": [{"id": "Part_6", "name": "Block", "cad_name": True}]}
    assert PR._body_name({"bodies": {"Part_6": {"name": "Part_6"}}}, "Part_6", rec) == "Block"
    assert PR._body_name({"bodies": {"Part_6": {"name": "Block"}}}, "Part_6") == "Block"
    assert PR._body_name({}, "Part_6") == "part 6"


def test_the_spec_carries_the_files_names():
    facts = {"bodies": [{"id": "Part_6", "name": "Block"}, {"id": "Part_7", "name": "Body1"}]}
    spec = {"bodies": {"Part_6": {"name": "Part_6", "treatment": "solid"}, "Part_7": {"treatment": "shell"}},
            "brief": [{"about": {"kind": "part", "ids": ["Part_6"], "name": "Part_6"}, "point": "solid",
                       "quote": "keep this solid"}]}
    out = SPEC.with_body_names(spec, facts)
    assert out["bodies"]["Part_6"]["name"] == "Block"
    assert not out["bodies"]["Part_7"].get("name")                        # Body1 says nothing
    assert out["brief"][0]["about"]["name"] == "Block"
    assert spec["bodies"]["Part_6"]["name"] == "Part_6"                   # the input is left as it was


def test_the_chats_turn_says_where_by_name():
    spec = {"bodies": {"Part_6": {"name": "Block"}},
            "brief": [{"about": {"kind": "part", "ids": ["Part_6"], "name": "Part_6"}, "point": "Mesh it as a solid",
                       "quote": "make the block a solid", "status": "applied",
                       "set": [{"path": "bodies.Part_6.treatment", "value": "solid"}]}]}
    got = PR.turn_outcome({"text": "make the block a solid"}, spec)
    assert got and got[0]["where"] == "Block" and "Part_6" not in got[0]["words"]


def test_the_plans_lines_name_the_parts():
    plan = {"user_sizes": {"Part_2": {"min_m": 0.003, "max_m": 0.003, "name": "Part_2"},
                           "Part_6": {"min_m": 0.003, "max_m": 0.003}},
            "zones": [], "assembly": {"parts": 3},
            "part_sizes": {"parts": [{"id": "Part_2", "name": "Y_Panel"}, {"id": "Part_6", "name": "Block"}]}}
    lines = " ".join(FP.user_words(plan))
    assert "Y_Panel" in lines and "Block" in lines
    assert "Part_2" not in lines and "Part_6" not in lines


def test_the_assembly_notes_name_the_parts():
    assert _said_parts(["Part_6", "Part_3"], NAMES) == "Block and part 3"
    assert _said_parts(["Part_1", "Part_2"], {}) == "Part 1 and part 2"


def _face_map(names):
    n = len(names)
    return FM.FaceMap(xyz=np.zeros((3, 3), np.float32), tris=np.zeros((1, 3), np.int32), label=np.zeros(1, np.int32),
                      names=list(names), kind=["plane"] * n, radius_mm=np.full(n, np.nan), area_m2=np.ones(n),
                      centroid_m=np.zeros((n, 3)), normal=np.zeros((n, 3)), extent_mm=np.full((n, 2), 40.0),
                      flat=np.ones(n, bool), scale_to_m=0.001, basis="cad")


def test_a_face_chip_says_the_parts_name():
    fm = _face_map(["Part_6_Face_5", "Part_3_Face_2"])
    assert FM.label(fm, 0, NAMES).startswith("Block face 5 ·")
    assert FM.label(fm, 1, NAMES).startswith("Part 3 face 2 ·")
    assert FM.label(fm, 0).startswith("Part 6 face 5 ·")                  # no names known: as before


# NOTE-56: a whole-mesh size said after a body's size replaces it (latest said = applied)

def _row(quote, *sets, weight="stated"):
    return {"about": {"kind": "model", "ids": [], "name": ""}, "point": quote, "quote": quote, "weight": weight,
            "status": "applied", "why": "", "set": [{"path": p, "value": v} for p, v in sets]}


def test_a_later_whole_size_replaces_a_body_size_said_before():
    from meshpipeline.contracts import model_spec as MS
    rows = MS.latest_whole_size([_row("3 mm on the bracket", ("bodies.Part_1.size_mm", 3.0)),
                                 _row("use 2 mm on the whole part", ("options.global_size_mm", 2.0))])
    spec = MS.fold(MS.brief_rows(rows), bodies=["Part_1"])
    assert (spec["bodies"].get("Part_1") or {}).get("size_mm") is None
    assert spec["options"]["global_size_mm"] == 2.0
    assert rows[0]["status"] == "noted" and "later" in rows[0]["why"] and "2 mm" in rows[0]["why"]


def test_a_body_size_said_after_the_whole_size_and_words_for_the_rest_stand():
    from meshpipeline.contracts import model_spec as MS
    after = MS.latest_whole_size([_row("use 2 mm overall", ("options.global_size_mm", 2.0)),
                                  _row("3 mm on the bracket", ("bodies.Part_1.size_mm", 3.0))])
    assert MS.fold(MS.brief_rows(after), bodies=["Part_1"])["bodies"]["Part_1"]["size_mm"] == 3.0
    rest = MS.latest_whole_size([_row("3 mm on the bracket", ("bodies.Part_1.size_mm", 3.0)),
                                 _row("5 mm everywhere else", ("options.global_size_mm", 5.0))])
    assert MS.fold(MS.brief_rows(rest), bodies=["Part_1"])["bodies"]["Part_1"]["size_mm"] == 3.0
    assert rest[0]["status"] == "applied"
    # a row with more than the size keeps the rest of its settings, still applied
    mixed = MS.latest_whole_size([_row("bracket solid at 3 mm", ("bodies.Part_1.size_mm", 3.0),
                                       ("bodies.Part_1.treatment", "solid")),
                                  _row("use 2 mm on the whole part", ("options.global_size_mm", 2.0))])
    assert mixed[0]["set"] == [{"path": "bodies.Part_1.treatment", "value": "solid"}]
    assert mixed[0]["status"] == "applied"


def test_a_body_id_the_facts_give_as_a_bare_number_is_said_part_k():
    """The facts' and the model spec's body ids are bare numbers ("9"): an unnamed one is "part 9", never "9" (the plan
    card's "Shell: 1; solid: 9", 11 Dec)."""
    assert BN.said("9") == "part 9" and BN.listed(["1", "9"], {"1": ""}) == "part 1 and part 9"
    assert BN.said("9", {"9": "Block"}) == "Block"


def test_a_name_kept_under_the_bare_number_names_part_k():
    """H02 (dev, 11 Dec): the spec keeps "Block" under "6"; the result asked for Part_6 and said "Mesh part 6 as a
    solid" and "Part_6 tied to the shells"."""
    spec = {"bodies": {"6": {"name": "Block", "treatment": "solid"}}}
    assert BN.said("Part_6", BN.of_spec(spec)) == "Block"
    assert PR._body_name(spec, "Part_6") == "Block"
    from meshpipeline.engines import body_treatment as BT
    assert BT.said_names(["Part_6"], spec) == {"Part_6": "Block"}
