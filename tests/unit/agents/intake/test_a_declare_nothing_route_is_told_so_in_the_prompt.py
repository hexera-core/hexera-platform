"""A route that builds no boundary is TOLD so, on the turn it is proposed.

Two blocks of the intake prompt said opposite things. The cooled-solid block says, of every
conjugate case, "THE PATCHES ARE THE PORTS AND THE PART'S OUTSIDE. Carry exactly what the message
declares"; bodyfit's own `intake_guidance` says "DECLARE NO BOUNDARIES". Both land in one composed
prompt, and the more specific one won: measured 2026-12-09 driving the real Corintis plate, the
model declared mouth_1, mouth_2 and an inferred wall, and the patch contract refused exactly those
three. The customer had confirmed those two openings on a drawing one turn earlier and was asked
to drop them again.

Nothing here loosens the refusal: the engine still refuses a declaration, which is the backstop
for an API caller that never passes through intake. This stops the declaration being MADE.
"""
from __future__ import annotations

import dataclasses
import inspect

from meshpipeline.agents.intake import agent as intake_agent
from meshpipeline.engines.registry import get_spec

CHT = "conjugate_heat_transfer"


def test_the_route_that_builds_no_boundary_is_told_to_send_none():
    said = intake_agent._declare_nothing_block("bodyfit", CHT)
    assert said, "the one route that builds no boundary of any role is told nothing"
    assert "patches: []" in said, said
    assert "OVERRIDES" in said, (
        "it has to name the instruction it beats, or it is one more voice in the same argument")
    #: and it must not quietly lose what the user confirmed on a picture
    assert "request_txt" in said and "NOT LOST" in said, said


def test_every_other_route_is_told_nothing_at_all():
    """A ruling that fires on a route which DOES build boundaries would delete real patches."""
    for engine in ("cfmesh_conjugate", "snappy_multiregion", "cfmesh", "vmtk"):
        try:
            get_spec(engine)
        except Exception:
            continue
        assert intake_agent._declare_nothing_block(engine, CHT) == "", engine
    assert intake_agent._declare_nothing_block("", CHT) == ""
    assert intake_agent._declare_nothing_block("not_an_engine", CHT) == ""


def test_it_is_read_off_the_limits_and_not_a_list_of_engine_names():
    """The next route of this shape has to be covered the day it is registered, not the day
    someone remembers to add it here."""
    spec = get_spec("bodyfit")
    assert spec.takes_no_boundary_declaration(CHT)
    kept = dataclasses.replace(
        spec, boundary_limits=(("", (("inlet", 0), ("outlet", 0), ("wall", 1))),))
    assert not kept.takes_no_boundary_declaration(CHT), (
        "a route that still builds a wall is refusing roles, not refusing to be told any")


def test_the_ruling_is_appended_on_the_turn_the_engine_is_proposed():
    """SOURCE SHAPE, deliberately. The engine is settled part-way through the same turn, so a
    ruling keyed only on the committed engine would miss the one turn that matters. It has to sit
    with the recommendation, which is known before the model is called."""
    src = inspect.getsource(intake_agent)
    assert "_declare_nothing_block(" in src
    rec = src.index("system += measured_choice.prompt_block(_recommendation, settled=False)")
    use = src.index("system += _declare_nothing_block(")
    assert use > rec, "the ruling has to be appended after the ranking it refers to"
    tail = src[use:use + 400]
    assert "_recommendation.engine" in tail, (
        "keyed on the committed engine alone, this never fires on the turn that declares")
    assert 'state.get("engine")' in tail, "and a later settled turn still has to get it"
