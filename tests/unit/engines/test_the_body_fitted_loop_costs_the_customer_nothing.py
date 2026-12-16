# Responsibility: A customer asking for body-fitted walls is refused ONCE, before any mesher, and is never sent round the loop.
# Owns: the declared wall fit the ranker reads, preflight.refuse_for_angled_wall, and the two refusal sentences.
# Boundaries: what the engine DECLARES and what it REFUSES. What the baffle recipe builds is test_the_baffle_recipe_is_in_the_product.py's; the gate bars are test_the_bodyfit_gates_refuse_the_mesh_they_exist_to_refuse.py's.
"""The loop, driven end to end on 15 December 2026, and what each hop cost.

A loop needs three hops and this one had them. Driven as a customer through the product's own entry
points - `fitness.recommend`, `driver.recipe_for`, `geometry.compose`, `preflight.check_plan`,
`finalize.quality_of` and the registered `BODYFIT_GATES` - over the real customer coolant
(`/home/rehaan/cust/t1/constant/triSurface/fluid.stl`, 52,334 triangles) and the delivered plate's
own report (`/home/rehaan/harvest/result.json`, 69,313,632 cells, 8 ranks):

  hop 0  "body-fitted walls and 12-15 cells across the channel". `wall_fit_request` reads
         body-fitted, and `_wall_fit_short` put cfmesh_conjugate OUTSIDE on its declared staircase.
         THIS ENGINE WAS RECOMMENDED, on `spec.delivered_mesh.walls` alone.
  hop 1  `recipe_for` answered baffled=True; `preflight.check_plan` REFUSED it (mesh_quality), and
         the refusal offered "the mesh this engine does deliver - walls squared onto its own grid".
  hop 2  the customer accepts. `recipe_for` answers baffled=False, the plan composes the delivered
         plate CELL FOR CELL (69,704,256), and the pre-flight PASSED it to a mesher.
  hop 3  3.874139 h later, `quality_of` + `BODYFIT_GATES` over that delivery's own report refuse it
         at `wall_position`, both arms - 37.620% of the wall area beyond 5.0 um against the 0.100%
         tail allowance, and 0.0000% of the CAD's 17.7987% angled wall kept against a band of
         14.2389% to 26.6980% - with `staircase: true` in the facts. Whereupon
         `failure_cause._staircase` says "Tell me to use a body-fitted mesh for this part", which is
         hop 1.

So the refusal at hop 1 was worse than no refusal: it led to a mesh refused at hop 3. Three things
were wrong and this file holds all three closed.

THE DECLARATION. `delivered_mesh.walls` said "body-fitted" and nothing this engine builds is. One
static string is what routed the ask here (`fitness._wall_fit_short`, ENG-1, where the engine is
chosen), so the honest declaration is the staircase and the ranker then leaves this engine OUTSIDE
on a body-fitted ask exactly as it leaves the cut-cell one.

THE KEY THE REFUSAL TURNED ON. `refuse_for_wall_fit` fires on `plan.baffled`, which is set only
when the brief REQUIRED the fit. `gates.gate_angle` does not care what was asked: it refuses any
mesh that kept less than `ANGLE_RETENTION` of the angled wall the CAD has, and the shipped lattice
keeps 0.0000% of it. So a customer who said NOTHING, on the same part, got no refusal at all and
paid for hop 2 anyway - which is 14 December exactly.

AND NO BAR MOVED. `ANGLE_MEANINGFUL_PCT` and `ANGLE_RETENTION` are the gate's own two, read here
rather than restated, and the refusal is strictly MORE than before: every plan refused before this
is still refused, with its own words.
"""
from __future__ import annotations

import json

import pytest

import meshpipeline.engines.bodyfit.finalize as F
import meshpipeline.engines.bodyfit.gates as G
from meshpipeline.cad.shape_traits import ShapeTraits
from meshpipeline.contracts.failure_cause import FailureCause, describe, retry_can_help
from meshpipeline.engines.base import WALL_FITS
from meshpipeline.engines.bodyfit import driver as D
from meshpipeline.engines.bodyfit import preflight as PF
from meshpipeline.engines.bodyfit.plan import Box, plan_for_passages
from meshpipeline.engines.capability import FLOW_MULTI_REGION
from meshpipeline.engines.fitness import brief_facts, recommend
from meshpipeline.engines.gates import GateCtx, cause_of, facts_of, run_gates
from meshpipeline.engines.registry import get_spec
from meshpipeline.pipeline.engine_fallback import wall_fit_request

#: The customer's own words, from the brief that drove all of this.
CUSTOMER = "body-fitted walls and 12-15 cells across the channel"

#: The three engines the shipped STEP path leaves able on a multi-region case, passed explicitly so
#: these tests measure the RANKING and not the format filter.
ABLE = ("cfmesh_conjugate", "bodyfit", "snappy_multiregion")

#: The plate's own boxes, so the three refusals that come BEFORE the wall-fit one are all silent
#: and this file is about the last two.
DOM = Box("plate", (0.0, 0.0201102, 0.0), (0.1775, 0.0619462, 0.101))
FINE = Box("fine", (0.0361, 0.0216102, 0.0286), (0.0938, 0.0231102, 0.0786))
ON_THE_PART: dict = {"coolant": ((0.0361, 0.0216102, 0.0286), (0.0938, 0.0231102, 0.0786))}
CHANNEL = 100.63e-6
BAND = 1.500e-3

#: What `measure.surface_offaxis_share` reads off the real customer coolant, whole surface:
#: 16.7026%. `driver.offaxis_pct_of` returns this on every attempt and it is what reaches the
#: pre-flight. (The same instrument reads 17.1442% inside the fine band and 7.7783% inside the fine
#: box; every window of it is more than sixteen times `ANGLE_MEANINGFUL_PCT`, so which window is
#: read moves the figure and not the verdict - see `driver.OFFAXIS_FLOOR_PCT`.)
PART_OFFAXIS_PCT = 16.7026

#: THE DELIVERED PLATE'S OWN TWO READINGS, from `harvest/result.json`, region fluid. `offaxis` is
#: `measure.offaxis_pair` at the 10 degree test in the band `runner._measure_region` uses, over
#: 5,156,085 wall faces; `position` is `measure.wall_position_error` over the same patch. These are
#: the numbers hop 3 refuses on, and they are a measurement, so they do not move when the recipe
#: changes - they move when a BAR moves, which is the thing that must not be done to get a pass.
DELIVERED_OFFAXIS = {"faces": 5_156_085, "axis_tol_deg": 10.0, "why": "",
                     "mesh_pct": 0.0, "cad_pct": 17.798653623187864, "cad_tris": 37_384}
DELIVERED_POSITION = {
    "faces": 5_156_085, "area_weighted_mean_m": 3.447064806938223e-05,
    "median_m": 3.841718609898237e-14, "p95_m": 4.6893074300790773e-05,
    "p99_m": 0.00010102058252489665, "max_m": 0.0002392186801110338,
    "area_share": [0.5203299369911699, 0.16086132475281698, 0.31880873825601164],
    # a STRING key, because that is what comes back through the manifest's json
    "area_share_over": {"1e-06": 0.6844765386335359, "2e-06": 0.5555783179517622,
                        "5e-06": 0.37620271142689676, "1e-05": 0.3569742771254054,
                        "5e-05": 0.2221166276475451},
    "per_axis": {"x": {"faces": 285_631, "area_share": 0.5203299369911699,
                       "mean_m": 1.117334250814488e-05,
                       "mean_area_weighted_m": 2.9498608709572325e-05,
                       "max_m": 0.0002392186801110338}},
    "depth_axis": 1, "why": ""}

#: `measure.cell_from_patch_areas` on the delivered interface patch, so `gate_position`'s per-axis
#: arm has a bar to judge against. The delivery itself carried `cell_m: None` with its own reason
#: ("patch 'fluid_to_solid' is not one area per axis"), which is a SECOND refusal of the same
#: delivery; it is given here so this file tests the wall's POSITION and not a missing cell.
DELIVERED_CELL = {"cell_m": [7.557093e-06, 0.000845428556, 9.9999724e-05],
                  "why": "from the patch face areas"}


def _plan(baffled: bool):
    return plan_for_passages(DOM, FINE, CHANNEL, BAND, baffled=baffled)


def _refusal(baffled: bool, *, offaxis_pct=PART_OFFAXIS_PCT):
    return PF.check_plan(_plan(baffled), passage_m=CHANNEL, available_bytes=1e15,
                         surface_bounds=ON_THE_PART, offaxis_pct=offaxis_pct)


def _plate(said: str):
    traits = ShapeTraits(flow=FLOW_MULTI_REGION, input_kind="solid-assembly", form="cad")
    return recommend(traits, list(ABLE),
                     brief=brief_facts(request_txt=said, coolant_inside=True))


# #
# hop 0 - the declaration the ranker reads
# #

def test_the_engine_does_not_declare_a_wall_it_cannot_fit():
    """The one static string that routed the ask here. Read off the registry, not off this file."""
    walls = get_spec("bodyfit").delivered_mesh.walls
    assert walls in WALL_FITS, walls
    assert walls == "staircased", (
        "this engine delivers a wall on the cell lattice - 0.0000% of the delivered plate's "
        "17.7987% angled wall kept - so declaring the stronger fit makes the ranker route every "
        "body-fitted ask to an engine that has nothing to answer it with")


def test_a_body_fitted_ask_now_leaves_no_engine_standing_and_each_says_why():
    """The dead end, said out loud. Better than a recommendation that cannot be delivered."""
    assert wall_fit_request(CUSTOMER) == "body-fitted"
    rec = _plate(CUSTOMER)
    assert rec.engine == "", (
        f"an engine was recommended for a wall fit none of them delivers: {rec.engine}")
    for f in rec.fits:
        assert f.turf == "outside" and f.rule == "ENG-1", (f.engine, f.turf, f.rule)
    # and the two that are out on the WALL FIT say so in their own declared terms
    said = {f.engine: " ".join(f.turf_words) for f in rec.fits}
    for name in ("bodyfit", "cfmesh_conjugate"):
        assert "staircased wall" in said[name] and "body-fitted" in said[name], said[name]


def test_the_model_is_told_there_is_no_engine_rather_than_left_to_guess():
    """`measured_choice.prompt_block` is the only thing the intake reads the ranking through, so an
    empty recommendation has to carry a sentence there or the dead end is silent."""
    from meshpipeline.agents.intake import measured_choice as MC

    block = MC.prompt_block(_plate(CUSTOMER), settled=False)
    assert "No engine here is suited by its own declaration" in block, block[-400:]
    # every engine still listed, with its own reason, so the user can name one
    for name in ABLE:
        assert MC._display(name) in block, name


def test_a_quiet_brief_still_gets_the_engine_with_the_delivered_meshes():
    """The declaration must not cost the route its place on a brief that required nothing: this is
    the test that says the change above is a correction and not a demotion."""
    rec = _plate("please mesh this cold plate for a conjugate run")
    assert rec.engine == "cfmesh_conjugate"
    assert next(f for f in rec.fits if f.engine == "bodyfit").turf != "outside", (
        "nothing was required about the wall, so the requirement must place nobody")


# #
# hop 1 and hop 2 - the refusal happens ONCE and costs nothing
# #

def test_the_squared_grid_is_refused_before_the_mesher_and_not_after_it():
    """Hop 2, closed. This is the plan that used to pass the pre-flight and be refused at hop 3."""
    r = _refusal(baffled=False)
    assert r is not None, (
        "the shipped lattice keeps 0.0000% of this part's angled wall, so gate_angle refuses the "
        "mesh it builds - and paying 3.874139 h to be told that is the defect")
    assert r.cause == FailureCause.MESH_QUALITY.value
    assert r.facts["asked"] is False and r.facts["wall_fit"] is True
    assert r.facts["kept_pct"] == pytest.approx(PF.LADDER_KEPT * 100)
    assert r.facts["retention_floor_pct"] == pytest.approx(G.ANGLE_RETENTION * 100)
    assert retry_can_help(r.cause, r.facts) is False


def test_a_part_whose_walls_are_already_on_the_lattice_is_untouched():
    """Most of the corpus. Under `gate_angle`'s own N/A bar there is no angled wall to flatten, the
    ladder puts the mesh ON the walls, and refusing there would refuse every delivery this engine
    has. The trigger is the gate's bar and not a new one."""
    assert _refusal(baffled=False, offaxis_pct=G.ANGLE_MEANINGFUL_PCT - 0.01) is None
    assert _refusal(baffled=False, offaxis_pct=0.0) is None
    # AND AN UNMEASURED SHARE REFUSES NOTHING: a reading this route could not take is not evidence
    # of an angled wall, and it must not become one by omission.
    assert _refusal(baffled=False, offaxis_pct=None) is None
    assert _refusal(baffled=False, offaxis_pct=float("nan")) is None


def test_the_body_fitted_refusal_no_longer_offers_a_mesh_this_engine_refuses():
    """Hop 1, corrected. The offer was the first half of the loop."""
    r = _refusal(baffled=True)
    assert r is not None and r.facts["asked"] is True
    assert r.facts["staircase_refused_too"] is True, (
        "this part's angled wall makes the squared grid undeliverable here too, and the refusal "
        "has to know that before it offers it")
    what, nxt = describe(r.cause, r.facts)
    both = f"{what} {nxt}".lower()
    assert "i can build the mesh this engine does deliver" not in both, (
        "offering a mesh the gate chain refuses is what sent the customer round the loop")
    assert "not an alternative for this part" in what.lower(), what
    # and the loop's other end stays shut: the advice that started all this must not come back
    assert "tell me to use a body-fitted mesh" not in both
    assert "run it again" not in both


def test_the_offer_is_still_made_when_the_squared_grid_is_deliverable():
    """The offer is not deleted, it is conditioned. On a part whose walls are on the lattice the
    squared grid IS what this engine delivers and refusing to offer it would be the opposite error.
    """
    r = _refusal(baffled=True, offaxis_pct=0.0)
    assert r is not None and r.facts["staircase_refused_too"] is False
    _what, nxt = describe(r.cause, r.facts)
    assert "walls squared onto its own grid" in nxt, nxt


def test_the_customer_who_never_asked_is_not_told_they_asked():
    """`_angled_wall` and `_wall_fit` are two sentences because they answer two different people."""
    what, nxt = describe(FailureCause.MESH_QUALITY.value, _refusal(baffled=False).facts)
    assert "you asked for" not in what.lower(), what
    assert "no mesh was built" in what.lower(), (
        "what the customer is NOT being charged for comes first")
    assert "16.7%" in what, f"the part's own measurement did not reach them: {what}"
    assert "not a fault in your file" in nxt.lower(), nxt
    assert "cells are too badly shaped" not in f"{what} {nxt}".lower(), (
        "every cell of this mesh is a well-formed hexahedron; the walls are in the wrong place")


def test_the_driver_measures_the_share_the_refusal_needs(tmp_path):
    """A refusal nothing reaches is not a refusal. `drive` is what passes `offaxis_pct`, and
    `offaxis_pct_of` is the one reader - an unreadable surface says nothing rather than zero."""
    assert D.offaxis_pct_of(None) is None
    assert D.offaxis_pct_of(tmp_path / "not_a_surface.stl") is None
    src = __import__("inspect").getsource(D.drive)
    assert "offaxis_pct=offaxis_pct_of(fluid_stl)" in src, (
        "the pre-flight's angled-wall arm has no caller on the real path")


# #
# hop 3 - the gate chain over the delivery, so the refusal above is the gate's and not a new bar
# #

def _delivered_report() -> dict:
    """The delivered plate as `runner` wrote it, with the two measurements hop 3 refuses on."""
    return {
        "plan": {"across_axis": 0, "depth_axis": 1, "facts": {"across_axis": 0}},
        "stages": [{"name": "blockMesh", "argv": ["blockMesh"], "rc": 0},
                   {"name": "snappyHexMesh", "argv": ["snappyHexMesh", "-overwrite"], "rc": 0},
                   {"name": "splitMeshRegions", "argv": ["splitMeshRegions"], "rc": 0},
                   {"name": "checkMesh.fluid", "argv": ["checkMesh", "-region", "fluid"], "rc": 0},
                   {"name": "checkMesh.solid", "argv": ["checkMesh", "-region", "solid"], "rc": 0}],
        "exits": {"blockMesh": 0, "snappyHexMesh": 0, "splitMeshRegions": 0},
        # the delivery's own caption and its own per-check breakdown, which sums to it exactly
        "snap": {"finished": True, "illegal": 4_378_620, "snapped_cells": 69_313_632,
                 "layer_cells": None, "baffles": 0, "illegal_before_snap": 4_378_620,
                 "faces_in_error": {"interpolation_weights": 8_304, "volume_ratio": 4_370_316},
                 "faces_in_error_unnamed": {}, "faces_in_error_sum": 4_378_620,
                 "faces_in_error_why": "", "why": ""},
        "split": {"regions": 2, "why": ""},
        "zones": {"fluid": 35_253_389, "solid": 34_060_243},
        "conformal": {"faces": [7_928_859, 7_928_859], "count_match": True,
                      "area_m2": [0.06296027366123733, 0.06296027366123733],
                      "area_rel_diff": 0.0, "diag_m": 0.19878267866849184,
                      "tol_m": 1.9878267866849184e-13,
                      "worst_centre_distance_m": 1.962615573354719e-17,
                      "position_match": True, "conformal": True, "why": ""},
        "coupled": {"regions": ["fluid", "solid"],
                    "groups": {"fluid": ["fluid"], "solid": ["solid"]},
                    "mapped_patches": ["fluid:fluid_to_solid", "solid:solid_to_fluid"]},
        "regions": {
            "fluid": {"type": "fluid", "checkmesh_ok": True,
                      "checkmesh_why": "Mesh OK: cells: 35253389",
                      "patches": {"domain_box": 954_508, "fluid_to_solid": 7_928_859},
                      "wall_patch": "fluid_to_solid", "wall_faces": 7_928_859,
                      "cell": DELIVERED_CELL,
                      "across": {"walls": 5_154, "median_m": 9.824221399999927e-05,
                                 "cv": 0.06601159012249486, "all_gaps_off": False, "why": "",
                                 "modes": [(9.824221399285939e-05, 0.4666666666666667)],
                                 "across": 9.824221399999927e-05 / DELIVERED_CELL["cell_m"][0]},
                      "position": DELIVERED_POSITION, "offaxis": DELIVERED_OFFAXIS},
            "solid": {"type": "solid", "checkmesh_ok": True,
                      "checkmesh_why": "Mesh OK: cells: 34060243",
                      "patches": {"domain_box": 3_357_490, "solid_to_fluid": 7_928_859}},
        },
        "regions_found": ["fluid", "solid"], "regions_expected": ["fluid", "solid"],
        "mesh_ok": True,
    }


@pytest.fixture()
def delivered(tmp_path):
    """The delivered plate's manifest, ON DISK, the way `GateCtx` reads one."""
    (tmp_path / "constant").mkdir(parents=True, exist_ok=True)
    (tmp_path / "constant" / "regionProperties").write_text(
        "regions ( fluid (fluid) solid (solid) );\n", encoding="utf-8")
    (tmp_path / "log.blockMesh").write_text("Create time\nEnd\n", encoding="utf-8")
    for r in ("fluid", "solid"):
        (tmp_path / f"log.checkMesh.{r}").write_text("Mesh OK.\n", encoding="utf-8")
    q = F.quality_of(tmp_path, _delivered_report())
    (tmp_path / "mesh_manifest.json").write_text(
        json.dumps({"quality": q, "patch_types": {}}), encoding="utf-8")
    return tmp_path


def test_the_gate_chain_refuses_the_plate_that_was_delivered(delivered):
    """THE answer to "did these gates ever run on the delivery": run them on its own report.

    Not two literals compared in this file - `finalize.quality_of` builds the manifest, it goes to
    disk, and the engine's REGISTERED gate chain reads it back, which is the path the executor
    takes.
    """
    ok, key, feedback = run_gates(get_spec("bodyfit").gates,
                                  GateCtx(workspace=delivered, engine="bodyfit"))
    assert ok is False and key == "wall_position", f"{key}: {feedback}"
    assert cause_of(feedback) == FailureCause.MESH_QUALITY.value
    facts = facts_of(feedback)
    assert facts["staircase"] is True, facts
    assert facts["offaxis_mesh_pct"] == pytest.approx(0.0)
    assert facts["offaxis_cad_pct"] == pytest.approx(DELIVERED_OFFAXIS["cad_pct"])
    # both arms, and the tail arm is the one that does not need an angle at all
    assert "37.620% of the wall area" in feedback, feedback
    assert "kept 0.0% of the angled wall" in feedback, feedback


def test_the_pre_flight_reaches_the_same_verdict_without_building_the_mesh(delivered):
    """The whole claim of this change, in one assertion: the gate's answer, one hop earlier.

    `wall_position` refuses the delivered plate off its own report. `check_plan` refuses the plan
    that builds it, from the part's angled-wall share alone, before a mesher starts.
    """
    ok, key, _feedback = run_gates(get_spec("bodyfit").gates,
                                   GateCtx(workspace=delivered, engine="bodyfit"))
    assert (ok, key) == (False, "wall_position")
    r = _refusal(baffled=False)
    assert r is not None and r.cause == FailureCause.MESH_QUALITY.value
    assert r.facts["ours_not_theirs"] is True, "their file is sound; our recipe is not"


def test_the_delivered_staircase_fails_the_angle_gate_on_its_own_numbers():
    """And the gate itself, on the delivery's two readings, so a moved bar fails here too."""
    v = G.gate_angle(DELIVERED_OFFAXIS["mesh_pct"], DELIVERED_OFFAXIS["cad_pct"],
                     axis_tol_deg=DELIVERED_OFFAXIS["axis_tol_deg"])
    assert v.passed is False
    assert "kept 0.0%" in v.why, v.why
    # the band the refusal quotes, derived from the gate's own two constants
    assert f"{G.ANGLE_RETENTION * DELIVERED_OFFAXIS['cad_pct']:.4f}%" in v.why, v.why
