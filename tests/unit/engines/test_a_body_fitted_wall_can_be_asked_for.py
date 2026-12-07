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
    assert asked.engine == "bodyfit"
    assert next(f for f in quiet.fits if f.engine == "cfmesh_conjugate").turf != "outside"


def test_an_engine_that_meets_the_requirement_is_not_ruled_out_by_it():
    rec = _plate(CUSTOMER)
    for name in ("bodyfit",):
        fit = next(f for f in rec.fits if f.engine == name)
        assert not any("staircased wall" in w for w in fit.turf_words), (
            f"{name} declares a body-fitted wall, so the requirement says nothing about it")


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
