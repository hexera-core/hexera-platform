# Responsibility: Verify a brief can REQUIRE a body-fitted wall, and that the requirement places
# an engine that declares a staircased one outside its own turf when the engine is chosen.
# Boundaries: the words reader, the brief's facts and the ranking; no geometry, no mesher, no model.
#
# WHY THIS FILE EXISTS. The first real customer's hard requirement on their cold plate was
# body-fitted walls with 12-15 cells across the channel. Measured on the branch before this:
# brief_facts carried five facts to the ranker - coolant_inside, layers_requested, ground,
# cell_budget, region_count - and not one of them was about how the cells meet the wall. WALL_FITS
# existed and every engine declared its delivered_mesh.walls, but the only code that read it was
# engine_fallback._changes, which refuses a silent DOWNGRADE after a run is already approved.
# Nothing read it where the engine is picked. So the customer's requirement selected nothing and
# cfmesh_conjugate - which declares walls='staircased' - won the tie-break on a multi-region plate
# regardless of what was asked for.
#
# The rule is read off each engine's OWN declaration rather than declared again as a TurfRow per
# engine: a row per engine would copy delivered_mesh.walls into eight specs and let them drift
# from the fit the engine actually ships.

import pytest

from meshpipeline.cad.shape_traits import ShapeTraits
from meshpipeline.engines.base import WALL_FITS
from meshpipeline.engines.capability import FLOW_MULTI_REGION
from meshpipeline.engines.fitness import brief_facts, recommend
from meshpipeline.engines.home_turf import TURF_FACTS
from meshpipeline.engines.registry import engine_names, get_spec
from meshpipeline.pipeline.engine_fallback import wall_fit_request

#: The three engines the shipped STEP path leaves able on a multi-region case. Passed explicitly
#: so these tests measure the RANKING and not the format filter.
ABLE = ("cfmesh_conjugate", "bodyfit", "snappy_multiregion")

#: The customer's own words, from the brief that drove the body-fitted work.
CUSTOMER = "body-fitted walls and 12-15 cells across the channel"


# #
# the words
# #

@pytest.mark.parametrize("said", [
    CUSTOMER,
    "the walls must follow the CAD, not staircase",
    "we need the cells to conform to the geometry",
    "no staircasing please",
    "not stair-stepped",
    "conformal walls",
    "snapped to the surface",
    "bodyfitted mesh",
    "body fitting on the channel walls",
    # a question AND a requirement is still a requirement: the same cut-and-re-ask shape
    # layer_request uses, so the question is removed and what is LEFT is asked again
    "is it body-fitted? we need body-fitted walls either way",
])
def test_a_brief_that_requires_a_body_fitted_wall_is_read_as_requiring_one(said):
    assert wall_fit_request(said) == "body-fitted"


@pytest.mark.parametrize("said", [
    # ASKING IS NOT REQUIRING. Reading a question as a specification is the mistake that was
    # measured on this customer's own words once already, for layers.
    "is the mesh body-fitted?",
    "how are the walls fitted - body-fitted or staircased?",
    "what wall fit did you use, body fitted?",
    # accepting a staircase is the absence of a requirement, not a requirement of its own
    "staircased is fine",
    "a staircase wall is acceptable for this one",
    "voxelised is good enough",
    # silence, and briefs about other things
    "",
    "please mesh the cold plate, 200M cells, 3 prism layers",
    "quality metrics to know if the mesh is of good quality, number of boundary layers",
    # describes the PART, requires nothing of the mesh
    "the geometry has a staircase pattern on the lid",
])
def test_a_brief_that_requires_nothing_about_the_wall_reads_as_no_requirement(said):
    assert wall_fit_request(said) == ""


def test_only_the_stronger_fit_is_ever_required():
    """Nobody asks for a staircase, they accept one. A reader that could return 'staircased' would
    put every body-fitted engine outside its turf on a brief that merely tolerated a staircase."""
    for said in ("staircased is fine", "a staircase is acceptable", "staircased walls please"):
        assert wall_fit_request(said) in ("", "body-fitted")


# #
# the brief
# #

def test_the_fact_is_declared_and_says_where_it_comes_from():
    assert "walls_requested" in TURF_FACTS, (
        "the fact the ranking now turns on is not declared, so nothing says where it comes from")
    meta = TURF_FACTS["walls_requested"]
    assert meta.kind == "str" and meta.source and meta.words


def test_the_brief_carries_the_requirement_to_the_ranker():
    asked = brief_facts(request_txt=CUSTOMER, coolant_inside=True)
    assert asked.get("walls_requested") == "body-fitted"
    # and a brief that says nothing about the wall carries NOTHING, so no row and no rule about it
    # can hold on a case nobody stated it for
    quiet = brief_facts(request_txt="please mesh the cold plate", coolant_inside=True)
    assert "walls_requested" not in quiet


# #
# the ranking
# #

def _plate(said: str):
    """The cold plate as the confirm carries it - a solid assembly whose coolant was cut out of the
    metal - ranked over the three able engines."""
    traits = ShapeTraits(flow=FLOW_MULTI_REGION, input_kind="solid-assembly", form="cad")
    brief = brief_facts(request_txt=said, coolant_inside=True)
    return recommend(traits, list(ABLE), brief=brief)


def test_the_requirement_rules_out_the_engine_that_declares_a_staircased_wall():
    rec = _plate(CUSTOMER)
    fit = next(f for f in rec.fits if f.engine == "cfmesh_conjugate")
    assert fit.turf == "outside", (
        "the engine declares walls='staircased' and the brief requires body-fitted, so it cannot "
        "deliver what was asked for")
    assert fit.rule == "ENG-1"
    assert any("staircased" in w and "body-fitted" in w for w in fit.turf_words), fit.turf_words
    assert rec.engine != "cfmesh_conjugate"


def test_the_requirement_is_what_moves_it_and_not_the_ranking_itself():
    """The same case, the same engines, the requirement the only difference. Without it the
    measured record still decides, so this is not a back door that always picks the new engine."""
    quiet = _plate("please mesh this cold plate")
    asked = _plate(CUSTOMER)
    assert quiet.engine == "cfmesh_conjugate", (
        "with nothing required about the wall, the engine with the delivered meshes must still win")
    assert asked.engine != "cfmesh_conjugate"
    assert next(f for f in quiet.fits if f.engine == "cfmesh_conjugate").turf != "outside"


def test_an_engine_that_meets_the_requirement_is_not_ruled_out_by_it():
    """The rule only places an engine whose own declaration is short of what was required.

    THE ENGINE THIS USED TO NAME WAS bodyfit, which declared a body-fitted wall and does not
    deliver one - see `spec.delivered_mesh` and
    `test_the_body_fitted_loop_costs_the_customer_nothing.py`. With that corrected, no REGISTERED
    engine both declares the stronger fit and is able on a sealed-coolant plate, so the branch is
    exercised on a real spec with its declared fit changed and nothing else, the way
    `test_the_note_names_every_engine_the_requirement_cost` does below.
    """
    import dataclasses

    from meshpipeline.engines import fitness as fit

    real = get_spec("bodyfit")
    fitted = dataclasses.replace(
        real, delivered_mesh=dataclasses.replace(real.delivered_mesh, walls="body-fitted"))

    def _spec(engine: str):
        return fitted if engine == "bodyfit" else get_spec(engine)

    traits = ShapeTraits(flow=FLOW_MULTI_REGION, input_kind="solid-assembly", form="cad")
    brief = brief_facts(request_txt=CUSTOMER, coolant_inside=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fit, "_spec", _spec)
        rec = fit.recommend(traits, list(ABLE), brief=brief)
    row = next(f for f in rec.fits if f.engine == "bodyfit")
    assert not any("staircased wall" in w for w in row.turf_words), (
        "this spec declares a body-fitted wall, so the requirement says nothing about it")


def test_the_rule_reads_each_engines_own_declaration():
    """No engine is placed by a hand-written row about its wall fit: the rule compares the
    requirement with spec.delivered_mesh.walls, so a spec that changes its declared fit changes
    where it is placed, with nothing to keep in step."""
    from meshpipeline.engines.fitness import _wall_fit_short
    seen = {}
    for name in engine_names():
        spec = get_spec(name)
        dm = getattr(spec, "delivered_mesh", None)
        have = str(getattr(dm, "walls", "") or "")
        if not have:
            continue
        seen[name] = have
        short = _wall_fit_short(spec, "body-fitted")
        assert bool(short) is (WALL_FITS.index(have) < WALL_FITS.index("body-fitted")), (
            f"{name} declares walls={have!r} and the rule said {short!r}")
        # nothing required places nobody
        assert _wall_fit_short(spec, "") == ""
    assert len(seen) >= 4, f"only {len(seen)} engines declare a wall fit, so this proves little"
    assert set(seen.values()) == set(WALL_FITS), (
        "both wall fits must be declared by some engine or this test cannot tell the two branches "
        f"apart: {seen}")


# #
# and the recommendation SAYS the requirement decided it
# #
#
# Measured on the real customer file through the intake's own entry point, with the requirement
# already wired and before these tests:
#
#   said:        "body-fitted walls and 12-15 cells across the channel"
#   RECOMMENDED: bodyfit
#   reason:      "no lab results yet for shapes like this; no reliable near-wall layers"
#
# True, and not why. The thing that moved the answer appeared only in the ruled-out engine's own
# row, which a customer reading the recommendation does not have to open. The module already
# explains an ENG-2 and an ENG-3 placement in that sentence, so this is the missing member of
# that set rather than a new idea.


def test_the_recommendation_says_the_requirement_is_what_ruled_the_others_out():
    """The note lives on the RECOMMENDED engine's reason, so it needs a recommendation to sit on.

    On the registry as it stands a body-fitted ask on this case recommends NOTHING - every able
    engine declares a wall short of it - and that dead end is said by
    `measured_choice.prompt_block` and by each engine's own row instead
    (`test_the_body_fitted_loop_costs_the_customer_nothing.py`). This keeps the note's own branch
    covered: one engine that meets the requirement, so there is a top for the note to explain.
    """
    import dataclasses

    from meshpipeline.engines import fitness as fit

    real = get_spec("bodyfit")
    fitted = dataclasses.replace(
        real, delivered_mesh=dataclasses.replace(real.delivered_mesh, walls="body-fitted"))

    def _spec(engine: str):
        return fitted if engine == "bodyfit" else get_spec(engine)

    traits = ShapeTraits(flow=FLOW_MULTI_REGION, input_kind="solid-assembly", form="cad")
    brief = brief_facts(request_txt=CUSTOMER, coolant_inside=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fit, "_spec", _spec)
        rec = fit.recommend(traits, list(ABLE), brief=brief)
    assert rec is not None and rec.engine == "bodyfit"
    reason = (rec.reason or "").lower()
    assert "requires a body-fitted wall" in reason, rec.reason
    # and it names WHICH engine that cost, by its customer-facing label rather than its key
    assert "conjugate" in reason, rec.reason
    assert "cfmesh_conjugate" not in reason, (
        f"the reason should name the engine as a customer sees it, not by key: {rec.reason}")
    # ...and in the ruled-out engine's own declared terms
    assert "staircased" in reason, rec.reason


def test_the_requirement_is_not_mentioned_when_it_decided_nothing():
    """A brief that says nothing about the wall must not grow the note, and neither must one whose
    requirement every able engine already meets - there is nothing to explain in either case."""
    quiet = _plate("please mesh this cold plate for a conjugate run")
    assert quiet is not None
    assert "requires a body-fitted wall" not in (quiet.reason or "")

    import dataclasses

    from meshpipeline.engines import fitness as fit

    real = get_spec("bodyfit")
    fitted = dataclasses.replace(
        real, delivered_mesh=dataclasses.replace(real.delivered_mesh, walls="body-fitted"))
    traits = ShapeTraits(flow=FLOW_MULTI_REGION, input_kind="solid-assembly", form="cad")
    brief = brief_facts(request_txt=CUSTOMER, coolant_inside=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fit, "_spec",
                   lambda e: fitted if e == "bodyfit" else get_spec(e))
        met = fit.recommend(traits, ["bodyfit", "snappy_multiregion"], brief=brief)
    assert met is not None, "both of these declare a body-fitted wall"
    assert "requires a body-fitted wall" not in (met.reason or ""), met.reason


def test_the_note_names_every_engine_the_requirement_cost():
    """With more than one engine short of the requirement the note names them all: a customer
    reading one name would take the others to have been passed over for some other reason.

    TWO registered engines declare a staircased wall now that bodyfit's declaration matches the
    wall it builds, so the case is nearly buildable from the registry - what it still needs is a
    TOP for the note to sit on, which is bodyfit with the fit it used to claim. Both substitutions
    are real specs with their declared wall fit changed and nothing else, so the ranking they go
    through is the shipped one."""
    import dataclasses

    from meshpipeline.engines import fitness as fit

    real = get_spec("snappy_multiregion")
    staircased = dataclasses.replace(
        real, delivered_mesh=dataclasses.replace(real.delivered_mesh, walls="staircased"))
    assert staircased.delivered_mesh.walls == "staircased"
    bf = get_spec("bodyfit")
    fitted = dataclasses.replace(
        bf, delivered_mesh=dataclasses.replace(bf.delivered_mesh, walls="body-fitted"))

    def _spec(engine: str):
        if engine == "snappy_multiregion":
            return staircased
        return fitted if engine == "bodyfit" else get_spec(engine)

    traits = ShapeTraits(flow=FLOW_MULTI_REGION, input_kind="solid-assembly", form="cad")
    brief = brief_facts(request_txt=CUSTOMER, coolant_inside=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fit, "_spec", _spec)
        rec = fit.recommend(traits, list(ABLE), brief=brief)
    assert rec is not None and rec.engine == "bodyfit"
    reason = (rec.reason or "").lower()
    for name in ("cfmesh_conjugate", "snappy_multiregion"):
        label = fit._label(name).lower()
        assert label in reason, (
            f"{name} was ruled out by the requirement and the reason does not say so: {rec.reason}")


# #
# and a customer who says NOTHING is told what they are getting
# #
#
# The note above only fires when the brief required a fit, so on its own the disclosure reached
# exactly the customers who already knew the word "staircased". Measured on the real plate: a
# quiet brief answered cfmesh_conjugate with "no lab results yet for shapes like this; no
# reliable near-wall layers", and nothing in it said the cells would meet the wall in steps. On a
# microchannel cold plate that is the most consequential property of the mesh.


def test_a_quiet_brief_is_told_the_walls_will_be_staircased():
    rec = _plate("please mesh this cold plate for a conjugate run")
    assert rec is not None and rec.engine == "cfmesh_conjugate"
    reason = (rec.reason or "").lower()
    assert "staircased" in reason, rec.reason
    # in words that do not assume the term
    assert "steps" in reason and "cad" in reason, rec.reason
    # and it says the customer can ask for the other thing
    assert "say so if you need" in reason, rec.reason


def test_the_disclosure_is_not_made_when_the_engine_meets_the_better_fit():
    """An engine that declares the best fit any engine declares has nothing to disclose. A note on
    every recommendation would be noise and would train customers to skip the reason.

    bodyfit used to be that engine and is not: it declares the staircase it builds, so on a quiet
    brief it now DOES carry the note (`test_a_quiet_brief_is_told_the_walls_will_be_staircased`
    above, and the same note on bodyfit when it leads). The branch is covered on the spec with the
    stronger fit, which is what the rule is about."""
    import dataclasses

    from meshpipeline.engines import fitness as fit

    bf = get_spec("bodyfit")
    fitted = dataclasses.replace(
        bf, delivered_mesh=dataclasses.replace(bf.delivered_mesh, walls="body-fitted"))
    traits = ShapeTraits(flow=FLOW_MULTI_REGION, input_kind="solid-assembly", form="cad")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fit, "_spec", lambda e: fitted if e == "bodyfit" else get_spec(e))
        rec = fit.recommend(traits, ["bodyfit", "snappy_multiregion"],
                            brief=brief_facts(request_txt="please mesh this cold plate",
                                              coolant_inside=True))
    assert rec is not None
    assert "meet the wall in steps" not in (rec.reason or ""), rec.reason


def test_the_disclosure_reads_the_declarations_rather_than_naming_a_fit():
    """_weaker_wall_fit returns a fit only when some engine declares a better one, taken from
    WALL_FITS order. A third fit added later orders itself."""
    from meshpipeline.engines.fitness import _weaker_wall_fit
    best = WALL_FITS[-1]
    seen = {}
    for name in engine_names():
        spec = get_spec(name)
        have = str(getattr(getattr(spec, "delivered_mesh", None), "walls", "") or "")
        if not have:
            continue
        seen[name] = have
        assert _weaker_wall_fit(spec) == ("" if have == best else have), (
            f"{name} declares {have!r} and the rule said {_weaker_wall_fit(spec)!r}")
    assert set(seen.values()) == set(WALL_FITS), seen


#: MEASURED 2026-12-10, driving the product as a customer on the real plate. The brief said "with
#: the channel walls following the CAD rather than staircased" and the reader returned "". So the
#: ranking never learned the requirement, recommended the staircased route, and then asked the
#: customer "say so if you need the walls to follow the CAD" - one turn after they had said it.
#: The explicit refusal in the executor could not help: it is deliberately behind `recd is None`,
#: because when a measurement DOES arrive the requirement is carried by the ranking alone.
#:
#: These are the phrasings that were missed. "the wall must follow the CAD" is the plainest way
#: anyone states it, and it was missed because only "that" and "to" were allowed between the noun
#: and the verb.
REQUIRES_A_BODY_FIT = (
    "The channel walls have to follow the CAD, not staircase.",
    "with the channel walls following the CAD rather than staircased",
    "the walls following the CAD instead of staircased",
    "I need body-fitted walls.",
    "walls that follow the geometry please",
    "cells conform to the surface",
    "no staircasing on the channel walls",
    "the wall must follow the CAD",
    "walls snapped to the CAD",
    "channel walls should follow the CAD surface, not be staircased",
)

#: The docstring on wall_fit_request prices a false positive at a WORSE MESH, not a question,
#: because a requirement read into a brief that has none puts every staircased engine outside its
#: turf - and on a multi-region case that is the only engine with delivered meshes. So this list
#: is the real constraint on widening the reader, and it is checked in the same test.
REQUIRES_NOTHING = (
    "Is the mesh body-fitted?",
    "are the walls staircased or body-fitted?",
    "staircased walls are fine for this one",
    "a staircase is acceptable",
    "voxelised is ok",
    "I want a conjugate heat transfer mesh of the coolant and the metal.",
    "12 to 15 cells across the channel",
    "water at about 1 litre a minute",
)


@pytest.mark.parametrize("said", REQUIRES_A_BODY_FIT)
def test_a_body_fit_stated_in_ordinary_words_is_read_as_required(said):
    from meshpipeline.pipeline.engine_fallback import wall_fit_request
    assert wall_fit_request(said) == "body-fitted", (
        "the ranking never learns this requirement, so it can recommend the opposite: " + said)


@pytest.mark.parametrize("said", REQUIRES_NOTHING)
def test_what_states_no_requirement_still_states_none(said):
    """The guard on widening the reader. A false yes here costs a worse mesh, not a question."""
    from meshpipeline.pipeline.engine_fallback import wall_fit_request
    assert wall_fit_request(said) == "", (
        "a requirement was read into a brief that has none, which puts every staircased engine "
        "outside its turf: " + said)
