# Responsibility: Verify ENG-17 (CHAT-N9): for flow around a CAD upload, hex core is the first pick whether the part is
# closed (ENG-12) or not (ENG-13), so when the plan step has not measured `closed` (no kept traits, or kept without it:
# the yacht, a clean part whose traits were not kept) it is still the first pick - said in words that claim neither -
# instead of the plan naming another engine and the run switching it. Declared by the engine's own first-pick groups:
# only a yes/no fact is tried both ways, every known fact must hold, and a turf that marks either case weak or outside
# makes no pick. Triangle files, internal flow and a user's typed engine are unchanged.
# Boundaries: engines/fitness.recommend, engines/home_turf, contracts/decision_record; no mesher, no store.
from __future__ import annotations

from types import SimpleNamespace

import pytest

from meshpipeline.cad.shape_traits import ShapeTraits
from meshpipeline.contracts import decision_record as dr
from meshpipeline.engines import fitness as F
from meshpipeline.engines.base import TurfRow
from meshpipeline.engines.home_turf import first_pick_either_way
from meshpipeline.engines.registry import get_spec

#: a CAD part for flow around it as the plan step knows it: the file's form and the route, `closed` not measured
UNMEASURED = {"flow": "external", "form": "cad", "input_kind": "body-surface", "n_triangles": 40_000,
              "genus": 0, "n_solids": 1, "thickness_ratio": 0.3, "sharp_edges": 4.0}
ENGINES = ["snappy", "cfmesh", "bodyfit", "gmsh"]
NEUTRAL = ("first for a CAD part in flow around it; whether it is wrapped first is decided when the part is measured "
           "at the start of the run")


def _rec(traits, brief=None, engines=ENGINES):
    return F.recommend(ShapeTraits.from_dict(traits), engines, brief=brief)


@pytest.mark.parametrize("unknown", [{}, {"closed": None}])
def test_a_cad_part_in_flow_around_it_with_closed_unmeasured_is_hex_core_first_in_neutral_words(unknown):
    rec = _rec({**UNMEASURED, **unknown})
    top = rec.fit_of("bodyfit")
    assert rec.engine == "bodyfit" and rec.ranking[0] == "bodyfit", [f.as_dict() for f in rec.fits]
    assert top.rule == F.RULE_FIRST_PICK_EITHER == "ENG-17" and top.recommended
    assert NEUTRAL in rec.reason
    # nothing claimed that was not measured: neither "closed CAD solid" nor "wrapped into one clean wall"
    assert "closed CAD solid" not in rec.reason and "not one clean closed solid" not in rec.reason
    assert "ENG-" not in rec.reason
    # the other meshers follow in their own order, as for ENG-12
    assert set(rec.ranking[1:3]) == {"snappy", "cfmesh"}


def test_measured_closed_is_eng_12_and_measured_open_is_eng_13_as_today():
    closed = _rec({**UNMEASURED, "closed": True})
    assert closed.engine == "bodyfit" and closed.fit_of("bodyfit").rule == "ENG-12"
    assert "closed CAD solid" in closed.reason and NEUTRAL not in closed.reason
    loose = _rec({**UNMEASURED, "closed": False})
    assert loose.engine == "bodyfit" and loose.fit_of("bodyfit").rule == "ENG-13"
    assert "not one clean closed solid" in loose.reason and NEUTRAL not in loose.reason


def test_a_triangle_file_in_flow_around_it_with_closed_unmeasured_is_as_today():
    # closed it would be no first pick (no CAD faces); open it would be ENG-13 - not the same either way
    rec = _rec({**UNMEASURED, "form": "surface"})
    assert rec.fit_of("bodyfit").rule not in ("ENG-12", "ENG-13", "ENG-17")
    assert rec.engine != "bodyfit"


def test_internal_flow_with_its_openings_unmeasured_is_as_today():
    part = {"flow": "internal", "form": "cad", "input_kind": "body-surface", "n_triangles": 40_000, "closed": True,
            "genus": 0, "n_solids": 1, "passage": 0.004, "neck": 0.5, "slenderness": 8.0}
    rec = _rec({**part, "ports": None}, engines=["snappy", "cfmesh", "bodyfit"])
    assert rec.fit_of("bodyfit").rule not in ("ENG-16", "ENG-17") and rec.engine != "bodyfit"


def test_only_a_yes_no_fact_is_tried_and_every_known_fact_must_hold():
    spec = get_spec("bodyfit")
    assert first_pick_either_way(spec, "external", {"form": "cad"}) == "closed"
    assert first_pick_either_way(spec, "external", {"form": "cad", "closed": True}) == ""   # it holds as measured
    assert first_pick_either_way(spec, "external", {"form": "surface"}) == ""
    assert first_pick_either_way(spec, "external", {}) == ""                               # the form unknown too
    assert first_pick_either_way(spec, "internal", {"form": "cad", "input_kind": "body-surface"}) == ""  # a count
    assert first_pick_either_way(spec, "", {"form": "cad"}) == ""


def test_a_turf_that_marks_either_case_weak_or_outside_makes_no_pick():
    groups = {"first_pick": (TurfRow("form", "==", "cad", "home", "CAD.", flow="external"),
                             TurfRow("closed", "is", True, "home", "Closed.", flow="external")),
              "first_pick_also": ((TurfRow("closed", "is", False, "home", "Open.", flow="external"),),)}
    home = SimpleNamespace(name="x", home_turf=(), **groups)
    assert first_pick_either_way(home, "external", {"form": "cad"}) == "closed"
    weak = SimpleNamespace(name="x", home_turf=(TurfRow("closed", "is", False, "weak", "Open files go badly.",
                                                        flow="external"),), **groups)
    assert first_pick_either_way(weak, "external", {"form": "cad"}) == ""


def test_the_pick_is_recorded_as_its_own_rule_and_a_users_engine_still_wins():
    base = {"approved": "bodyfit", "recommended": "bodyfit", "recommended_rule": "ENG-17",
            "measured": True, "own_format": []}
    assert dr.engine_pick({**base, "engine_source": "suggested_confirmed"}) == ("bodyfit", "ENG-17")
    assert dr.engine_pick({**base, "engine_source": "user_direct", "approved": "snappy"}) == ("snappy", "ENG-6")
    run = {"engine_source": "suggested_confirmed", "pinned": "snappy", "recommended": "bodyfit",
           "recommended_rule": "ENG-17", "measured": True, "able": True, "wrap_on": False}
    assert dr.first_pick(run) == ("bodyfit", "ENG-17")
    assert dr.first_pick({**run, "engine_source": "user_direct"}) == ("snappy", "ENG-6")
