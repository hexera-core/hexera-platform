# Responsibility: Verify each review picture gets a short plain caption from the tool and arguments that drew it.
# Boundaries: pure - agents/reviewer/picture_words only.
from __future__ import annotations

import pytest

from meshpipeline.agents.reviewer.cad_views import VIEW_EDGE, VIEW_THIN
from meshpipeline.agents.reviewer.picture_words import (
    MAX_CHARS,
    Captioner,
    cad_caption,
    caption_for,
    opening_caption,
    region_words,
)


@pytest.mark.parametrize(("tool", "args", "words"), [
    ("set_camera_preset", {"preset": "iso"}, "Mesh, angled view"),
    ("set_camera_preset", {"preset": "bottom"}, "Mesh, underneath"),
    ("go_to_coordinates", {"patch_name": "car_wall", "preset": "front"}, "Car wall, front"),
    ("go_to_coordinates", {"patch_name": "Airfoil"}, "Airfoil, close-up"),
    ("toggle_patch", {"patch_name": "Part_1_Face_3", "visible": True}, "A face shown"),
    ("go_to_coordinates", {"patch_name": "Mid_7"}, "Shell surface, close-up"),
    ("toggle_patch", {"patch_name": "ID_1", "visible": True}, "Your part shown"),
    ("toggle_patch", {"patch_name": "farField", "visible": False}, "Without far field"),
    ("inspect_region", {"region_name": "slice_x_centre"}, "Middle slice, x"),
    ("inspect_region", {"region_name": "nearwall_z"}, "Layers at the wall, z"),
    ("zoom", {"factor": 0.5}, "Zoomed out"),
    ("zoom", {"factor": 3}, "Zoomed in"),
    ("reset_view", {}, "Whole mesh"),
])
def test_a_viewer_tools_picture_reads_as_a_person_says_it(tool, args, words):
    assert caption_for(tool, args) == words


def test_the_previews_own_group_names_never_reach_a_caption():
    """10 Dec (real console): "Free, angled view" and "Without free" - "free" is the FEA preview's one outer-surface
    group, a word the customer never gave."""
    assert caption_for("go_to_coordinates", {"patch_name": "free", "preset": "iso"}) == "Outer surface, angled view"
    assert caption_for("toggle_patch", {"patch_name": "free", "visible": True}) == "Outer surface shown"
    say = Captioner()
    say("go_to_coordinates", {"patch_name": "free", "preset": "iso"})
    assert "free" not in say("zoom", {"factor": 2}).lower()


def test_a_tool_that_draws_nothing_has_no_caption_and_no_caption_names_a_tool():
    assert caption_for("submit_findings", {}) == ""
    for tool in ("zoom_to_region", "move_camera", "rotate_camera", "inspect_region", "toggle_patch"):
        assert "_" not in caption_for(tool, {"region_name": "slice_y", "patch_name": "wall"})


def test_a_long_name_is_cut_not_wrapped():
    words = caption_for("toggle_patch", {"patch_name": "a_very_long_boundary_name_from_the_cad_file_export"})
    assert len(words) <= MAX_CHARS and words.endswith("…")


def test_a_move_from_where_the_camera_is_says_what_it_is_looking_at():
    # four bare "Zoomed out" in a row told the reader nothing
    say = Captioner()
    assert [say("set_camera_preset", {"preset": "front"}), say("zoom", {"factor": 0.5}),
            say("inspect_region", {"region_name": "slice_y"}), say("zoom", {"factor": 2}),
            say("toggle_patch", {"patch_name": "inlet"}), say("rotate_camera", {})] == [
        "Mesh, front", "Mesh, front, zoomed out", "Middle slice, y", "Mesh, front, zoomed in", "Inlet shown",
        "Inlet shown, turned"]


def test_the_opening_and_cad_views_have_their_own_words():
    assert opening_caption(False) == "Whole mesh" and opening_caption(True) == "CAD vs mesh, whole body"
    assert cad_caption(VIEW_THIN) == "CAD vs mesh, thin part" and cad_caption(VIEW_EDGE) == "CAD vs mesh, sharp edge"
    assert cad_caption("unknown") == "CAD vs mesh"
    assert region_words("blade_gap") == "Slice: blade gap"


def test_an_analysis_models_own_group_is_said_as_the_part_and_a_repeat_is_numbered():
    """NOTE-spec31 (dev, 11 Dec, hex round 2): four pictures read "Model part 1 solid, angled view". The group's name
    is ours (engines/model_route: "Model_<body>_solid"); the caption says the part, and a caption said before in the
    same review carries its count."""
    args = {"patch_name": "Model_Part_1_solid", "preset": "iso"}
    assert caption_for("go_to_coordinates", args) == "Your part, angled view"
    assert caption_for("go_to_coordinates", {"patch_name": "Model_Part_2"}) == "Your part, close-up"
    assert caption_for("toggle_patch", {"patch_name": "Model_Base_Plate_solid"}) == "Base plate shown"
    cap = Captioner()
    got = [cap("go_to_coordinates", args) for _ in range(4)]
    assert got == ["Your part, angled view", "Your part, angled view (2)", "Your part, angled view (3)",
                   "Your part, angled view (4)"]
    assert all(len(c) <= MAX_CHARS for c in got)
    # a long caption keeps its count inside the room it has
    long = {"patch_name": "a_very_long_boundary_name_that_is_cut_short", "preset": "front"}
    two = [cap("go_to_coordinates", long) for _ in range(2)]
    assert two[1].endswith(" (2)") and len(two[1]) <= MAX_CHARS and two[0] != two[1]
