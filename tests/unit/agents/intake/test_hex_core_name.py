# Responsibility: Verify the bodyfit engine is "hex core" wherever a user reads it, and that every name a user may type for it - old or new - still finds it.
from __future__ import annotations

import pytest

from meshpipeline.agents.intake import vocabulary as V
from meshpipeline.engines.registry import engine_label


@pytest.mark.parametrize("typed", ["hex core", "Hex core", "hexcore", "HexCore", "hex-core", "CAD-fitted",
                                   "cad fitted", "bodyfit", "body-fitted", "Body fitted"])
def test_every_name_a_user_types_for_it_is_the_same_engine(typed):
    assert V.to_key(V.ENGINE, typed) == "bodyfit"


@pytest.mark.parametrize("text", ["use hex core", "Hex core please", "mesh it with hexcore", "go with CAD-fitted",
                                  "the cad fitted one", "bodyfit", "use body-fitted", "the body-fitted mesher"])
def test_a_typed_request_names_it(text):
    assert V.engines_named_in(text) == ["bodyfit"]


@pytest.mark.parametrize("text", ["I want a body-fitted mesh with layers", "body-fitted walls and 5 layers",
                                  "snappyHexMesh gives a body-fitted mesh",
                                  "a body-fitted internal fluid mesh with 8 prism layers"])
def test_body_fitted_describing_a_mesh_names_no_engine_of_its_own(text):
    assert "bodyfit" not in V.engines_named_in(text)


def test_other_engines_still_read_as_before():
    assert V.engines_named_in("use snappyHexMesh") == ["snappy"]
    assert V.engines_named_in("cfMesh or hex core?") == ["bodyfit", "cfmesh"]


def test_a_choice_in_any_of_its_names_is_a_choice_of_it():
    from meshpipeline.agents.intake.engine_selection import plain_assent, user_chose
    assert user_chose("bodyfit", ["use hex core"])
    assert user_chose("bodyfit", ["CAD-fitted"])
    assert plain_assent("bodyfit", "yes, hex core")


def test_the_name_the_user_reads():
    assert engine_label("bodyfit") == "hex core"
    assert engine_label("bodyfit", start=True) == "Hex core"
    # WORD-tmp9: every engine reads as what it builds, never a tool's name
    assert engine_label("snappy", start=True) == "Snapped cube mesh"
    assert engine_label("cfmesh", start=True) == "Even-layer cube mesh"
    assert V.humanize("bodyfit stepped aside") == "hex core stepped aside"


# WORD-tmp5: the result's and the run box's "Engine:" say what the engine builds (contracts/display_names.engine_builds)
@pytest.mark.parametrize("engine, shown", [("bodyfit", "Hex core (wall layers + cube core)"),
                                           ("snappy", "Cube mesh (cut and snapped to the wall)"), ("cfmesh", "Cube mesh (even layer along the wall)")])
def test_the_delivered_message_names_the_engine_as_the_user_reads_it(engine, shown):
    from meshpipeline.application import final_result as fr
    base = fr.build_final_result(
        job_id="j", owner_id="u", status=fr.TerminalStatus.succeeded, engine=engine,
        purpose="external_cfd", dimensionality="3D", approved_snapshot_id="", executor_success=True,
        reviewer_verdict="PASS", failed_gate="", api_failure="", attempts=1, attempts_max=3,
        required_ready=True, delivered_types=["mesh"], optional_warnings=[])
    msg = fr.render_message(base)
    assert f"\nEngine: {shown}\n" in msg and f"Engine: {engine}\n" not in msg.replace(f"Engine: {shown}", "")


def test_the_live_meshing_row_names_it_too():
    from meshpipeline import events
    assert events.meshing("builder", "bodyfit", 600).data["engine"] == "Hex core (wall layers + cube core)"
    assert events.meshing("builder", "snappy", 600).data["engine"] == "Cube mesh (cut and snapped to the wall)"


def test_every_engine_says_what_it_builds():
    from meshpipeline.contracts.display_names import MESH_ENGINE_BUILDS, MESH_ENGINES, engine_builds
    assert set(MESH_ENGINE_BUILDS) == set(MESH_ENGINES)
    # the first-choice engine is shown under its own name (founder, 2026-12-09); every other engine by what it builds
    assert all("hex core" not in w.lower() for k, w in MESH_ENGINE_BUILDS.items() if k != "bodyfit")
    assert MESH_ENGINE_BUILDS["bodyfit"].startswith("Hex core")
    assert engine_builds("some_new_engine") == "some_new_engine"


def test_a_fallback_sentence_opens_with_a_capital():
    from meshpipeline.pipeline.engine_fallback import engine_label as fb_label
    assert fb_label("bodyfit", start=True) == "Hex core"


def test_the_step_aside_words_say_hex_core():
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit import plan as P
    assert FS.aside_words("not_cad").startswith("Hex core stepped aside: ")
    assert "so hex core cannot wrap it" in P.not_closed_words(1, 2, user_named=False)
