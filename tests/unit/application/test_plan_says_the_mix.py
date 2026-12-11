"""NOTE-spec17: the plan card says a mix of shell and solid parts the user asked for."""
from __future__ import annotations

from meshpipeline.application import intake_brief
from meshpipeline.application import model_spec as SPEC
from meshpipeline.application.shell_check import CARD_LABELS

FACTS = {"bodies": [{"id": "1", "name": "Bottom_Plate"}, {"id": "2", "name": "Y_Panel"}, {"id": "3", "name": "mY_Panel"},
                    {"id": "4", "name": "Z_Panel"}, {"id": "5", "name": "mZ_Panel"}, {"id": "6", "name": "Block"}]}


def _spec(**kinds):
    return {"bodies": {k: {"treatment": v} for k, v in kinds.items()}}


def test_one_part_solid_and_the_rest_shell_is_said_by_name_and_count():
    spec = _spec(**{"1": "shell", "2": "shell", "3": "shell", "4": "solid", "5": "shell", "6": "shell"})
    assert SPEC.mix_words(spec, FACTS) == "Shell: 5 parts; solid: Z_Panel"


def test_only_one_part_a_shell_names_it():
    assert SPEC.mix_words(_spec(**{"4": "shell", "1": "solid", "2": "solid"}), FACTS) == (
        "Shell: Z_Panel; solid: Bottom_Plate and Y_Panel")


def test_hex_and_left_out_parts_are_said_too():
    spec = _spec(**{"1": "shell", "4": "solid_hex", "6": "leave_out"})
    assert SPEC.mix_words(spec, FACTS) == "Shell: Bottom_Plate; solid (hex): Z_Panel; left out: Block"


def test_one_kind_for_every_part_is_not_a_mix():
    assert SPEC.mix_words(_spec(**{"1": "shell", "2": "shell"}), FACTS) == ""
    assert SPEC.mix_words(_spec(**{"1": "solid", "2": "solid_hex"}), FACTS) == ""
    assert SPEC.mix_words(None, FACTS) == ""


def test_a_part_the_file_does_not_name_is_said_by_number():
    assert SPEC.mix_words(_spec(**{"1": "shell", "9": "solid"}), {"bodies": [{"id": "1", "name": ""}]}) == (
        "Shell: part 1; solid: part 9")


def test_the_plan_cards_element_row_follows_the_mix():
    brief = {"purpose": "structural", "mesh_as": "Shell: 5 parts; solid: Z_Panel"}
    assert intake_brief.mesh_plan_of(brief) == {
        "elements": "4-node quads, a few triangles on the shell parts; tets on the solid parts", "noun": "elements"}
    left = {"purpose": "structural", "mesh_as": "Shell: Bottom_Plate; left out: Block"}
    assert intake_brief.mesh_plan_of(left)["elements"] == "4-node quads, a few triangles on the shell parts"


def test_the_stages_own_rows_read_as_before():
    for label in CARD_LABELS.values():
        got = intake_brief.mesh_plan_of({"purpose": "structural", "mesh_as": label})
        assert "on the shell parts" not in got["elements"]


def test_the_plan_mix_never_raises_without_a_session():
    assert SPEC.plan_mix(None) == ""
    assert SPEC.plan_mix(object()) == ""
