# Responsibility: Verify a flow the user stated in words is never silently replaced on Proceed (FLOW-said): "around the part" from the stage's unmeasured preview is held with one plain line; a part said inside with its ends unknown is held with the way on; a solid bend said inside is its own fluid volume and a hollow pipe a wall round a passage.
# Boundaries: pure - the stored check, the confirmed form and the conversation are plain dicts; no API, no storage.
from __future__ import annotations

from meshpipeline.application import flow_kind as FK
from meshpipeline.application import geometry_confirmation as GC

SAID = [{"role": "assistant", "content": "Geometry received. What are you meshing this for?"},
        {"role": "user", "content": "CFD mesh of the flow inside this pipe elbow, hex core with wall layers."}]
PREVIEW = {"status": "scouted", "preview": "running", "facts": {"preview": True, "openings": []}}
MEASURED = {"status": "scouted", "facts": {"inside": {"mapped": True, "has_inside": True}, "openings": [{}, {}]}}
ENDS = [{"role": "inlet"}, {"role": "outlet"}]


def test_proceed_on_the_preview_never_turns_a_said_inside_flow_into_flow_around_it():
    """dev, 10 Dec, case 6: "flow inside this pipe elbow", Proceed pressed while the part was measured -> an
    outside-flow mesh, nothing said."""
    assert GC.said_flow_held("external", [], PREVIEW, SAID) == GC.SAID_INSIDE_STILL_MEASURING


def test_once_measured_the_users_own_flip_to_around_is_theirs():
    assert GC.said_flow_held("external", [], MEASURED, SAID) == ""


def test_a_preview_left_standing_holds_nothing_and_words_that_say_nothing_hold_nothing():
    kept = dict(PREVIEW, preview="kept")
    assert GC.said_flow_held("external", [], kept, SAID) == ""
    plain = [{"role": "user", "content": "CFD mesh please"}]
    assert GC.said_flow_held("external", [], PREVIEW, plain) == ""
    taken_back = SAID + [{"role": "user", "content": "actually the flow around it"}]
    assert GC.said_flow_held("external", [], PREVIEW, taken_back) == ""


def test_a_hollow_pipe_said_inside_with_its_ends_unknown_asks_for_them_plainly():
    assert GC.said_flow_held("internal", [], MEASURED, SAID) == GC.SAID_INSIDE_NO_ENDS
    assert GC.said_flow_held("internal", ENDS, MEASURED, SAID) == ""
    assert "goes in and out" in GC.SAID_INSIDE_NO_ENDS and "around the part" in GC.SAID_INSIDE_NO_ENDS
    assert "Proceed" not in GC.SAID_INSIDE_NO_ENDS


def _facts(has_inside: bool) -> dict:
    return {"input_kind": "solid-body", "flow": "external", "size_mm": [1449.0, 1233.0, 539.0],
            "openings": [{"id": 1, "role": "inlet", "kind": "ring" if has_inside else "flat"},
                         {"id": 2, "role": "outlet", "kind": "ring" if has_inside else "flat"}],
            "inside": {"mapped": True, "has_inside": has_inside, "enclosed_mm3": 0.0 if has_inside else 1e8}}


def test_a_solid_bend_said_inside_is_its_own_fluid_volume():
    rec = FK.decide(_facts(False), words="CFD of the flow inside this pipe elbow")
    assert rec["flow"] == FK.INTERNAL and rec["input_kind"] == "fluid-domain"


def test_a_hollow_pipe_said_inside_is_a_wall_round_its_passage():
    rec = FK.decide(_facts(True), words="the flow inside this pipe")
    assert rec["flow"] == FK.INTERNAL and rec["input_kind"] == "body-surface"
