# Responsibility: A brief that requires a body-fitted wall ends in a refusal with a reason, not in a mesh two gates refuse.
# Owns: preflight.refuse_for_wall_fit, its wiring in preflight.check_plan, and contracts/failure_cause._wall_fit.
# Boundaries: the refusal and what the customer reads. What the baffle recipe BUILDS is test_the_baffle_recipe_is_in_the_product.py's.
"""The route built the mesh, the gates refused it, and the refusal told them to ask again.

WHAT SHIPPED ON 14 DECEMBER. A customer required a body-fitted wall. `fitness.recommend` flipped to
this engine on the turn they wrote the words, because `spec.delivered_mesh.walls` says this engine
delivers one. `driver.recipe_for` answered with the baffle recipe. The mesh that recipe builds is
refused by TWO of this engine's own gates, and the customer was told their cells were badly shaped -
with the advice "tell me to use a body-fitted mesh for this part", which is what they had just done.

EVERY ARM OF THAT RECIPE, THROUGH THE PRODUCT'S OWN TWO GATES, measured 15 December 2026 on the
delivered plate's own lattice in the 246,624-cell window, in the band `runner._measure_region` uses:

    arm                        recipe                            kept      checkMesh  skewness
    /home/rehaan/cust/rbz/ctl  the shipped ladder, no baffle       0.0000%  Mesh OK    2.9756
    /home/rehaan/cust/rbz/q025 baffled, maxBoundarySkewness 0.25  19.1074%  Mesh OK    2.9756
    /home/rehaan/cust/rbz/rser baffled, serial                    32.8323%  FAILED     4.0940
    /home/rehaan/cust/rbz/baf  baffled, 8 ranks - WHAT SHIPS      36.6623%  FAILED     5.7415
    /home/rehaan/cust/pB       baffled, both brakes kept          43.0476%  FAILED     9.3681

Monotone: every point of angled wall the recipe buys is paid for in interface skewness, and the
family tops out at 43.0476% where `gates.ANGLE_RETENTION` asks for 80%.

AND THE FLOOR IS NOT UNREACHABLE, which is why this is a refusal of the RECIPE and not of the gate.
snappy's own castellation reaches it on the same surface (/home/rehaan/cust/snapexp): D4 keeps
95.0101% and B4 keeps 88.4903% with `Mesh OK` on both regions and `Detected 0 illegal faces`.
Neither is deliverable either - D4 finishes with 1,908 illegal faces at 9.99236280998 skewness, and
B4's background puts 3.25 cells across the 98.2422 um passage against a floor of 12 - but no bar
here is one that nothing can clear.

THE DELIVERED PLATE IS REFUSED BY THAT GATE TODAY, from its own report: `harvest` carries
`offaxis.mesh_pct` 0.0 against `cad_pct` 17.798653623187864 over 5,156,085 faces, and driving
`finalize.quality_of` + `BODYFIT_GATES` over that report refuses the `wall_position` gate on both of
its arms. So nothing here is a gate that was never reached.
"""
from __future__ import annotations

import pytest

from meshpipeline.contracts.failure_cause import FailureCause, describe, retry_can_help
from meshpipeline.engines.bodyfit import driver as D
from meshpipeline.engines.bodyfit import gates as G
from meshpipeline.engines.bodyfit import preflight as PF
from meshpipeline.engines.bodyfit.plan import FLOOR_CELLS_ACROSS, Box, plan_for_passages

#: The plate's own domain and fin field, so the three refusals that come BEFORE the wall-fit one are
#: all silent and this file is about the fourth. Same boxes as
#: test_a_bodyfit_refusal_reaches_the_customer_with_numbers_in_it.py.
DOM = Box("plate", (0.0, 0.0201102, 0.0), (0.1775, 0.0619462, 0.101))
FINE = Box("fine", (0.0361, 0.0216102, 0.0286), (0.0938, 0.0231102, 0.0786))
ON_THE_PART: dict = {"coolant": ((0.0361, 0.0216102, 0.0286), (0.0938, 0.0231102, 0.0786))}
CHANNEL = 100.63e-6
BAND = 1.500e-3

#: Each arm's (mesh off-axis %, CAD off-axis % in the same box), as `measure.offaxis_pair` read them
#: off the delivered interface patch. The CAD figure differs between arms because the box is the
#: MESH's own bounding box and the snap moves it - that is `offaxis_pair`'s own instruction.
BAFFLE_LADDER = {
    "ctl 0 ranks, no baffle": (0.0, 30.432976484282715),
    "q025 maxBoundarySkewness 0.25": (5.8149374703551615, 30.432976484282715),
    "rser serial": (10.240412473279187, 31.19005348074857),
    "baf 8 ranks, what ships": (11.434998167700499, 31.19005348074857),
    "pB both brakes kept": (13.100671888306318, 30.432976484282715),
}

#: The castellated arms, same instrument, same surface, their own window.
CASTELLATED = {
    "B4 level 4 on a 896-cell background": (16.300395855981726, 18.420535380355577),
    "B6 level 6": (15.219731540605176, 18.420535380355577),
    "D3 level 3 at the delivered wall cell": (17.389153700676058, 18.420535380355577),
    "D4 level 4 at the delivered wall cell": (17.50136960654512, 18.420535380355577),
}

#: What the delivered plate's own report carries (harvest/ex/bodyfit_report.json, region fluid).
DELIVERED_PLATE = (0.0, 17.798653623187864)


def _plan(baffled: bool):
    return plan_for_passages(DOM, FINE, CHANNEL, BAND, baffled=baffled)


def _refusal(baffled: bool = True):
    return PF.check_plan(_plan(baffled), passage_m=CHANNEL, available_bytes=1e15,
                         surface_bounds=ON_THE_PART)


def test_a_body_fitted_ask_is_refused_before_a_mesher_starts():
    """The whole point: 5.00 h of plate meshing per attempt, deterministic, is not spent."""
    r = _refusal()
    assert r is not None, (
        "a plan built with the baffle recipe would build a mesh gate_angle and checkMesh both "
        "refuse, so it must not reach a mesher")
    assert r.cause == FailureCause.MESH_QUALITY.value, (
        f"nothing here is a machine we did not provision and nothing is a fault in the file: "
        f"{r.cause}")
    assert retry_can_help(r.cause, r.facts) is False, (
        "the same brief composes the same plan and earns the same refusal, so a retry is another "
        "five hours for the same answer")


def test_the_refusal_names_both_gates_and_by_how_much():
    r = _refusal()
    said = r.builder_text
    assert "gates.gate_angle" in said and "gates.gate_interface_skew" in said
    assert "36.66%" in said and "80%" in said, f"the retention gap is not in the refusal: {said}"
    assert "5.74151" in said and "against the 4 " in said, f"the skew gap is not there: {said}"
    assert r.facts["kept_pct"] == pytest.approx(36.6623, abs=5e-4)
    assert r.facts["kept_clean_pct"] == pytest.approx(19.1074, abs=5e-4)
    assert r.facts["retention_floor_pct"] == pytest.approx(G.ANGLE_RETENTION * 100)
    assert r.facts["skew_bar"] == G.INTERFACE_SKEW_BAR
    assert r.facts["ours_not_theirs"] is True, "the customer's file is sound; our recipe is not"


def test_the_shipped_ladder_is_not_refused_by_THIS_arm():
    """A plan that is not baffled is not this ask, so `refuse_for_wall_fit` is silent on it.

    IT IS NOT UNREFUSED, and that is the 15 December correction to this test's own claim. It used
    to say "refusing it here would refuse every delivery this engine has", which was true of THIS
    arm and false of the engine: `gates.gate_angle` refuses the mesh the ladder builds whenever the
    part has an angled wall, whatever the brief said. The refusal for that is
    `preflight.refuse_for_angled_wall`, keyed on the part's own measured share and NOT on the
    words, and it is tested in `test_the_body_fitted_loop_costs_the_customer_nothing.py`. No share
    is passed here, which is what makes this arm the only one under test.
    """
    assert _refusal(baffled=False) is None, (
        "this arm answers 'the recipe you asked for cannot reach the fit', and an unbaffled plan "
        "did not ask for it")


def test_the_ask_and_the_refusal_are_wired_to_each_other():
    """`recipe_for` answers a body-fitted brief with the baffle recipe; that recipe is refused."""
    levels, baffled, _why = D.recipe_for({"request_txt": "the walls must be body-fitted to the CAD"})
    assert (levels, baffled) == (D.DEFAULT_SURFACE_LEVELS, True)
    assert PF.check_plan(_plan(baffled), passage_m=CHANNEL, available_bytes=1e15,
                         surface_bounds=ON_THE_PART) is not None, (
        "the recipe a body-fitted brief reaches and the plan the pre-flight refuses have to be the "
        "same thing, or the refusal is about something no customer can ask for")


def test_the_customer_is_not_told_to_ask_for_what_they_already_asked_for():
    """`_staircase`'s advice, said to someone who took it, is the sentence that must not come back.

    It reads "Tell me to use a body-fitted mesh for this part and I will plan one". That is the
    right advice for a customer whose walls came out on the lattice without asking. It is the wrong
    advice - and a loop - for the customer this refusal is for.
    """
    r = _refusal()
    what, nxt = describe(r.cause, r.facts)
    both = f"{what} {nxt}".lower()
    assert "tell me to use a body-fitted mesh" not in both
    assert "run it again" not in both, "another run of the same plan earns the same refusal"
    assert "no mesh was built" in what.lower(), (
        "what the customer is NOT being charged for comes first: nothing was spent on a mesh")
    assert "37%" in what and "80%" in what, f"the numbers did not reach the customer: {what}"
    assert "19%" in what, "the clean arm's figure is the other half of the answer"
    assert "cells are too badly shaped" not in both, (
        "every cell of this mesh is a well-formed hexahedron; the walls are in the wrong place")


def test_no_arm_of_the_baffle_recipe_clears_the_retention_floor():
    """The product's own gate over every arm that exists. Reverting the floor is what this catches.

    Each pair is a measurement, so this does not move when the recipe changes - it moves when the
    BAR moves, which is the thing that must not be done to make this route pass.
    """
    for name, (mesh, cad) in BAFFLE_LADDER.items():
        v = G.gate_angle(mesh, cad)
        assert v.passed is False, f"{name} is not a body-fitted wall: {v.why}"
    best = max(m / c for m, c in BAFFLE_LADDER.values())
    assert best == pytest.approx(0.430476, abs=1e-5), (
        "the family's ceiling is the brakes-kept arm at 43.05%, which is the number that says no "
        "setting of this recipe reaches the floor")
    assert PF.BAFFLED_KEPT_BEST == pytest.approx(
        BAFFLE_LADDER["baf 8 ranks, what ships"][0] / BAFFLE_LADDER["baf 8 ranks, what ships"][1],
        abs=1e-5), "the refusal must quote the arm the product actually builds"
    assert PF.BAFFLED_KEPT_CLEAN == pytest.approx(
        BAFFLE_LADDER["q025 maxBoundarySkewness 0.25"][0]
        / BAFFLE_LADDER["q025 maxBoundarySkewness 0.25"][1], abs=1e-5)


def test_the_retention_floor_is_one_a_real_mesh_has_cleared():
    """A floor nothing can reach is a route that always refuses, and this is not one.

    If this ever fails, the honest fix is to the gate and not to the recipe - and the evidence that
    it is reachable has to be re-measured first.
    """
    for name, (mesh, cad) in CASTELLATED.items():
        v = G.gate_angle(mesh, cad)
        assert v.passed is True, f"castellation reaches this wall: {name} - {v.why}"
    assert G.gate_angle(*CASTELLATED["B4 level 4 on a 896-cell background"]).passed is True


def test_the_arms_that_clear_the_floor_are_refused_by_something_else():
    """Why castellation is not simply wired in its place: each one fails a different gate.

    Not a gate run here - these are the arms' own checkMesh and their own cell - but the bars they
    are measured against are the product's, so a bar that moves moves this test with it.
    """
    assert 9.99236280998 > G.INTERFACE_SKEW_BAR, (
        "D4 keeps 95.0101% of the angled wall and finishes with 1,908 illegal faces at this "
        "skewness, so it is refused by checkMesh and by gate_interface_skew")
    assert 98.242214e-6 / 30.2284e-6 < FLOOR_CELLS_ACROSS, (
        "B4 is clean and keeps 88.4903%, on a wall cell that puts 3.25 cells across the passage "
        "where the product requires 12")


def test_the_delivered_staircase_is_refused_by_the_angle_gate_on_its_own_numbers():
    """Answer to "is this gate reached in production": it is, and it fires on the delivery."""
    v = G.gate_angle(*DELIVERED_PLATE)
    assert v.passed is False
    assert "kept 0.0%" in v.why, v.why
