# Responsibility: Verify ENG-12: the CAD-fitted mesher is the system's first pick for a clean, closed external CAD
# solid (grounded too), never for a file that is not one closed solid, a surface mesh or an unmeasured file; ENG-16:
# hex core is the first pick for flow through a CAD part with its openings confirmed, never for a fluid-domain upload;
# the record carries the rule; a user's own engine still wins; and a failed first pick falls back on the CAD.
# Boundaries: engines/fitness.recommend, engines/home_turf, contracts/decision_record and the fallback ladder; no mesher.
from __future__ import annotations

import pytest

from meshpipeline.cad.shape_traits import ShapeTraits
from meshpipeline.contracts import decision_record as dr
from meshpipeline.engines import fitness as F
from meshpipeline.engines.home_turf import first_pick_holds, row_problems
from meshpipeline.engines.registry import get_spec
from meshpipeline.pipeline import engine_fallback as lad

#: a clean external CAD solid: one closed skin, measured
CLEAN = {"flow": "external", "form": "cad", "input_kind": "body-surface", "n_triangles": 40_000,
         "closed": True, "genus": 0, "n_solids": 1, "thickness_ratio": 0.3, "sharp_edges": 4.0}
ENGINES = ["snappy", "cfmesh", "bodyfit", "gmsh"]


def _rec(traits, brief=None, engines=ENGINES):
    return F.recommend(ShapeTraits.from_dict(traits), engines, brief=brief)


def test_a_clean_external_cad_solid_goes_to_the_cad_fitted_mesher_first():
    rec = _rec(CLEAN)
    assert rec.engine == "bodyfit" and rec.ranking[0] == "bodyfit", [f.as_dict() for f in rec.fits]
    top = rec.fit_of("bodyfit")
    assert top.rule == F.RULE_FIRST_PICK == "ENG-12" and top.recommended
    assert "closed CAD solid" in rec.reason
    # the hex-dominant meshers stay next, in their own measured order, for the fallback on the CAD as drawn
    assert set(rec.ranking[1:3]) == {"snappy", "cfmesh"}


def test_a_thin_external_cad_solid_too():
    rec = _rec({**CLEAN, "thickness_ratio": 0.05, "thin_wall_fraction": 0.3})
    assert rec.engine == "bodyfit"


def test_a_body_on_the_ground_too():
    # it lays the ground as the box's floor (LAD-cfd-20)
    assert _rec(CLEAN, brief={"ground": True}).engine == "bodyfit"


@pytest.mark.parametrize("change", [
    # (closedness not measured on a CAD file: first either way, ENG-17 - tests/.../test_first_pick_either_way.py)
    {"form": "surface"},                     # a file of triangles has no CAD faces
    {"form": ""},
])
def test_no_first_pick_where_a_condition_is_not_measured_to_hold(change):
    rec = _rec({**CLEAN, **change})
    assert rec.fit_of("bodyfit").rule != "ENG-12"
    assert rec.engine != "bodyfit"


def test_an_open_external_file_is_the_first_pick_wrapped_first():
    # ENG-13 (rulebook 140): loose faces or open edges - CAD or triangles - are wrapped into one clean wall first
    for change in ({"closed": False}, {"closed": False, "form": "surface"}):
        rec = _rec({**CLEAN, **change})
        top = rec.fit_of("bodyfit")
        assert rec.engine == "bodyfit" and top.rule == F.RULE_FIRST_PICK_WRAP == "ENG-13", change
        assert "wrapped" in rec.reason
        assert set(rec.ranking[1:3]) == {"snappy", "cfmesh"}     # the fallback on the file as drawn (LAD-cfd-31)


def test_a_triangle_file_of_overlapping_shells_too_but_not_one_clean_shell():
    rec = _rec({**CLEAN, "form": "surface", "n_solids": 3})
    assert rec.engine == "bodyfit" and rec.fit_of("bodyfit").rule == "ENG-13"
    rec = _rec({**CLEAN, "form": "surface", "n_solids": 1})
    assert rec.engine != "bodyfit"


def test_a_users_engine_still_wins_over_the_wrap_pick():
    rec = _rec({**CLEAN, "closed": False})
    assert rec.engine == "bodyfit"
    spec = get_spec("bodyfit")
    assert spec.first_pick_also and row_problems(spec) == []


#: flow through a CAD part: the part's body, its openings confirmed (ENG-16)
PART = {"flow": "internal", "form": "cad", "input_kind": "body-surface", "n_triangles": 100,
        "closed": True, "genus": 0, "ports": 2, "gap_vs_port": 1.0, "slenderness": 9.0}
INTERNAL = ["snappy", "cfmesh", "vmtk", "bodyfit"]


def test_a_fluid_domain_upload_stays_on_todays_meshers():
    tube = {**PART, "input_kind": "fluid-domain"}
    rec = _rec(tube, engines=["snappy", "cfmesh", "bodyfit"])
    assert rec.engine != "bodyfit" and rec.fit_of("bodyfit").rule not in ("ENG-12", "ENG-16")
    assert not first_pick_holds(get_spec("bodyfit"), "internal", tube)


def test_flow_through_a_cad_part_goes_to_hex_core_first_and_todays_meshers_follow():
    # ENG-16 (rulebook 143): the founder's call - hex core first for internal flow on a CAD upload
    rec = _rec(PART, engines=INTERNAL)
    top = rec.fit_of("bodyfit")
    assert rec.engine == "bodyfit" and rec.ranking[0] == "bodyfit", [f.as_dict() for f in rec.fits]
    assert top.rule == F.RULE_FIRST_PICK_INTERNAL == "ENG-16" and top.recommended
    assert "flow through a CAD part" in rec.reason
    assert "bodyfit" not in rec.reason and "CAD-fitted" not in rec.reason
    # the fallback ladder: today's meshers, in their own measured order without hex core
    without = _rec(PART, engines=[e for e in INTERNAL if e != "bodyfit"])
    assert rec.ranking[1:] == without.ranking
    # a tee with three openings too
    assert _rec({**PART, "ports": 3}, engines=INTERNAL).engine == "bodyfit"


@pytest.mark.parametrize("change", [
    {"input_kind": "fluid-domain"},          # hex core does not take a fluid-domain upload yet
    {"form": "surface"},                     # a triangle file: no CAD faces to build the fluid from
    {"ports": 1},                            # no way through
    {"ports": None},                         # the openings are not known: no first pick on a guess
    {"input_kind": ""},
])
def test_no_internal_first_pick_where_a_condition_is_not_measured_to_hold(change):
    rec = _rec({**PART, **change}, engines=INTERNAL)
    assert rec.fit_of("bodyfit").rule != "ENG-16"
    assert rec.engine != "bodyfit"


def test_the_internal_pick_is_recorded_and_a_users_engine_still_wins():
    base = {"approved": "bodyfit", "recommended": "bodyfit", "recommended_rule": "ENG-16",
            "measured": True, "own_format": []}
    assert dr.engine_pick({**base, "engine_source": "suggested_confirmed"}) == ("bodyfit", "ENG-16")
    assert dr.engine_pick({**base, "engine_source": "user_direct", "approved": "snappy"}) == ("snappy", "ENG-6")


def test_the_declaration_is_well_formed_and_only_the_cad_fitted_mesher_makes_it():
    spec = get_spec("bodyfit")
    assert spec.first_pick and {r.flow for r in spec.first_pick} == {"external", "internal"}
    assert row_problems(spec) == []
    from meshpipeline.engines.registry import engine_names
    assert [n for n in engine_names() if get_spec(n).first_pick] == ["bodyfit"]


def test_a_row_without_its_flow_is_a_problem():
    from dataclasses import replace

    from meshpipeline.engines.base import TurfRow
    spec = replace(get_spec("bodyfit"), first_pick=(TurfRow("closed", "is", True, "home", "x"),))
    assert any("names its flow" in p for p in row_problems(spec))


def test_the_record_names_the_rule_and_a_users_engine_still_wins():
    base = {"approved": "bodyfit", "recommended": "bodyfit", "recommended_rule": "ENG-12",
            "measured": True, "own_format": []}
    assert dr.engine_pick({**base, "engine_source": "suggested_confirmed"}) == ("bodyfit", "ENG-12")
    assert dr.engine_pick({**base, "engine_source": "user_direct", "approved": "snappy"}) == ("snappy", "ENG-6")


def test_the_wrap_pick_is_recorded_as_its_own_rule():
    # ENG-13 was replayed as ENG-4 (the replay's list held only ENG-2/3/12)
    base = {"approved": "bodyfit", "recommended": "bodyfit", "recommended_rule": "ENG-13",
            "measured": True, "own_format": []}
    assert dr.engine_pick({**base, "engine_source": "suggested_confirmed"}) == ("bodyfit", "ENG-13")
    from meshpipeline.application.why_record import _PICK_WORDS
    assert {"ENG-12", "ENG-13", "ENG-16"} <= set(_PICK_WORDS)


def test_a_failed_first_pick_moves_to_the_hex_dominant_meshers_on_the_cad_as_drawn():
    # the system's own pick made no mesh: SW-16 moves the run to the next ranked engine, another kind of cells only
    st = {"job_id": "j", "engine": "bodyfit", "engine_source": lad.SOURCE_SUGGESTED, "purpose": "external_cfd",
          "input_kind": "body-surface", "dimensionality": "3D",
          "intake_patches": [{"name": "body", "type": "wall"}, {"name": "farfield", "type": "farfield"}],
          "engine_params": {}, "request_txt": "External flow around a body at 40 m/s.", "review_brief_txt": "",
          "retry_count": 1, "executor_success": False, "executor_failed_gate": "finalize",
          "executor_failure_cause": "not_built", "builder_deadline_epoch": 0.0, "pipeline_deadline_epoch": 0.0,
          "engine_ladder": {"approved": "bodyfit", "source": lad.SOURCE_SUGGESTED,
                            "order": ["bodyfit", "snappy", "cfmesh", "gmsh"],
                            "attempts": [{"attempt": 1, "engine": "bodyfit", "kind": "engine"}]}}
    rungs = {r.engine: r for r in lad.ladder(st)}
    assert rungs["snappy"].kind_only and rungs["cfmesh"].kind_only
    d = lad.decide(st, record=st["engine_ladder"])
    assert d.switch_to == "snappy", d.why
    # a user who named the CAD-fitted mesher keeps it: never switched on its own
    named = {**st, "engine_source": lad.SOURCE_USER,
             "engine_ladder": {**st["engine_ladder"], "source": lad.SOURCE_USER}}
    assert not lad.decide(named, record=named["engine_ladder"]).switch_to
