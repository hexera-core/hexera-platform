"""This route takes no boundary declaration, and says so before the build rather than after it.

THE SPEC ASKED INTAKE A QUESTION THE BUNDLE COULD NOT HONOUR. `intake_guidance` said to "ask what
to call the inlet and the outlet", and `conjugate_heat_transfer` allows the roles inlet, outlet,
opening, wall, external, symmetry and empty, so a user who answered arrived at the executor with
intake_patches=[inlet, outlet]. Nothing refused it: `boundary_limits` was empty, and for CHT
`topology_of` returns the EMPTY STRING rather than "multi-region", so `boundary_limits_for` had
nothing to look up either way.

The mesh then built for hours. The chain writes exactly one outer boundary name - `block_mesh`'s
`patch="domain_box"` for a single block, `defaultPatch` for the stack - and the only other patches
are the `<a>_to_<b>` pair `splitMeshRegions` makes. `_gate_patch_contract` strips exactly those
from the delivered table before comparing, leaving nothing, and the gate is blocking: the finished
mesh came back CONTRACT_MISMATCH with inlet and outlet listed as missing. That is the same loss as
the cut-cell route's 279,281,786-cell mesh refused over `wall` vs `wall_outer`, which this gate's
own docstring cites.

AND ONE DECLARED WALL SLIPPED EVERY CHECK. The limits loop skipped `role == "wall"` on the grounds
that the wall-arity rule knows the geometry too, but that rule sits behind `len(_walls) > 1`. So a
single `wall` passed admission on an engine that cannot build a wall boundary at all.
"""
from __future__ import annotations

import dataclasses
import inspect

from meshpipeline.engines.admission import AdmissionEvidence, PatchSummary
from meshpipeline.engines.purposes import topology_of
from meshpipeline.engines.registry import get_spec

CHT = "conjugate_heat_transfer"
#: What this bundle writes, and all it writes. Named here because the gate strips exactly these.
ENGINE_OWN = ("domain_box", "fluid_to_solid", "solid_to_fluid")


def _ev(patches, *, engine="bodyfit"):
    return AdmissionEvidence(
        engine=engine, purpose=CHT, input_kind="solid-assembly", dimensionality="3D",
        surface_analysis=None,
        patches=tuple(PatchSummary(n, t) for n, t in patches))


def _rejections(patches, spec=None):
    spec = spec or get_spec("bodyfit")
    return list(spec.admit(_ev(patches, engine=spec.name)))


def _about_patches(patches, spec=None):
    return [r for r in _rejections(patches, spec) if r.field == "patches"]


def test_the_topology_this_hangs_on_is_the_empty_string():
    """Stated because a row keyed "multi-region" would look right and never match."""
    assert topology_of(CHT) == ""
    assert get_spec("bodyfit").boundary_limits_for("") , (
        "bodyfit declares no limits for the one topology it serves")


def test_a_declared_inlet_and_outlet_are_refused_at_the_declared_phase():
    bad = _about_patches([("inlet", "inlet"), ("outlet", "outlet")])
    assert bad, "a declared inlet and outlet are still admitted, and still cost a full build"
    assert {r.phase for r in bad} == {"declared"}, [r.phase for r in bad]
    assert {r.code for r in bad} == {"boundary_count_unsupported"}, [r.code for r in bad]
    said = " ".join(r.message for r in bad)
    assert "inlet" in said and "outlet" in said and "bodyfit" in said, said


def test_a_single_declared_wall_is_refused_too():
    """THE HOLE. The arity rule is behind `len(_walls) > 1`, so one wall reached the gate."""
    bad = _about_patches([("plate", "wall")])
    assert bad, "one declared wall still passes admission on an engine that builds no wall patch"
    assert bad[0].phase == "declared"
    assert "plate" in bad[0].message


def test_declaring_nothing_is_admitted():
    """The control, and the whole point: the normal path is not touched."""
    assert _about_patches([]) == []


def test_the_refusal_reads_as_a_sentence():
    """`topology_of` returns "" here, and "cannot build a wall boundary in  flow" is not English."""
    for r in _about_patches([("inlet", "inlet")]):
        assert "  " not in r.message, repr(r.message)
        assert " in  flow" not in r.message, repr(r.message)
        assert r.message.endswith("."), repr(r.message)


def test_the_problem_is_reported_once_per_declaration():
    """Two walls match both the limits row and the arity rule. One declared thing, one answer."""
    bad = _about_patches([("top", "wall"), ("bottom", "wall")])
    assert bad, "two declared walls are admitted"
    assert len({r.code for r in bad}) == 1, [(r.code, r.message) for r in bad]


def test_a_limit_above_zero_still_defers_to_the_arity_rule():
    """The base change is narrow: a limit of 0 is an impossibility and binds in the loop, a limit
    of 1 or more is an arity and still goes to the rule that knows the geometry."""
    one = dataclasses.replace(get_spec("bodyfit"),
                              boundary_limits=(("", (("wall", 1),)),))
    assert _about_patches([("plate", "wall")], one) == [], (
        "a limit of 1 refused a single wall in the loop, which is the arity rule's job")
    assert _about_patches([("top", "wall"), ("bottom", "wall")], one), (
        "two walls against a limit of 1 are not refused at all")


def test_the_engine_no_longer_claims_it_delivers_several_named_walls():
    spec = get_spec("bodyfit")
    assert spec.supports_multiple_wall_patches is False
    assert spec.single_wall_patch_reason, (
        "the field's contract says the reason is required when the flag is False")


def test_the_guidance_no_longer_asks_for_names_this_route_cannot_write():
    g = get_spec("bodyfit").intake_guidance
    guidance = g if isinstance(g, str) else " ".join(g)
    assert "what to call the inlet" not in guidance, guidance
    assert "DECLARE NO BOUNDARIES" in guidance, guidance
    # and it has to say what DOES happen, or the refusal above has no answer beside it
    assert "cuts the inlet and the outlet out" in guidance, guidance


def test_the_gate_still_stands_behind_it():
    """Moving the refusal forward must not retire the proof. The gate passes vacuously now (an
    empty declaration contracts nothing), so it stays as the backstop for the day port naming is
    wired - which is the only version in which several named patches become a true claim."""
    spec = get_spec("bodyfit")
    assert spec.user_contract_gate_key == "patch_contract"
    assert not spec.user_contract_optout_reason, (
        "the engine opted out of proving the contract instead of refusing the declaration")


def test_the_bundle_still_writes_no_port_naming_stage():
    """The reason all of the above is the honest answer rather than a workaround."""
    import meshpipeline.engines.bodyfit.dicts as D
    import meshpipeline.engines.bodyfit.native as NA
    for mod in (D, NA):
        src = inspect.getsource(mod)
        for forbidden in ("renameBoundary", "createPatch"):
            assert forbidden not in src, (
                f"{mod.__name__} runs {forbidden}, so this route may be able to name a port now - "
                "if so, teach _gate_patch_contract that those names are the user's and let the "
                "declaration back in")


def test_no_boundary_at_all_is_read_off_the_limits_and_not_a_list_of_engines():
    """Three states, and only one of them is "builds no boundary".

    An engine with NO limits row has not been asked the question - cfmesh before anyone wrote its
    farfield cap looked exactly like that - and must not be mistaken for one that answers zero to
    every role. Derived from the row rather than from a list of engine names so the next engine of
    this shape is covered the day it is registered, which is the whole point of putting it on the
    spec.
    """
    spec = get_spec("bodyfit")
    assert spec.takes_no_boundary_declaration(CHT), (
        "bodyfit caps every role at 0 for the one purpose it serves")

    one_role = dataclasses.replace(
        spec, boundary_limits=(("", (("inlet", 0), ("outlet", 0), ("wall", 1))),))
    assert not one_role.takes_no_boundary_declaration(CHT), (
        "a route that still builds a wall is refusing roles, not refusing to be told any")

    unasked = dataclasses.replace(spec, boundary_limits=())
    assert not unasked.takes_no_boundary_declaration(CHT), (
        "an engine with no limits row has not answered the question and must not be read as 0")


def test_the_refusal_says_where_the_opening_went_and_offers_no_other_engine():
    """"Drop it, or use an engine that builds one" has no second half on this route.

    Measured 2026-12-09 by driving the product on the real plate: the geometry check proposed two
    openings, the customer confirmed them on the drawing, the product chose this route, and the
    refusal told them to drop the two patches with no account of what became of their openings.
    They are not lost - snappy writes the whole outer boundary as ONE patch and the mouths are cut
    out of it when the case is set up, which is where their names get decided. The refusal has to
    say that, because here there is no "other engine that builds one" to move to.
    """
    bad = _about_patches([("mouth_1", "opening"), ("mouth_2", "opening")])
    assert bad, "two declared openings are still admitted on a route that builds none"
    said = " ".join(r.message for r in bad)

    assert "use an engine that builds one" not in said, (
        "every role is capped at 0 here, so this names no engine the customer could move to: "
        + said)
    assert "one patch" in said, "say that the outer boundary is delivered as a single patch: " + said
    assert "kept" in said, "say the openings are kept, not deleted: " + said
    assert "mouth_1" in said and "mouth_2" in said, said

    #: And the way on stays machine-readable, which is what intake reads rather than the prose.
    assert {r.fix_hint for r in bad} == {"declare no patches on this route"}, [
        r.fix_hint for r in bad]
