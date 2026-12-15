# Responsibility: The castellated body-fitted recipe is reachable from the product, cannot be rendered as a staircase, and a staircase refusal says the cause it already measured.
# Owns: geometry.compose(surface_levels>0), driver.surface_levels_for, the castellate contradiction in dicts.snappy and native.stages, Plan.coverage, and the staircase facts in gate_chain._gate_position / failure_cause._quality.
# Boundaries: arithmetic, dictionary text and the refusal sentence. Running OpenFOAM is the experiment's job.
"""On 14 December 2026 a customer asked for a body-fitted wall and was given a staircase, twice.

TWO DEFECTS, both reproduced before anything here was written.

ONE: THE CASTELLATED RECIPE COULD NOT BE REACHED. `geometry.compose` has taken a `surface_levels`
argument since the route was written. `driver.py` never passed it, so `plan.castellated` was False
on every job the product could run and `payload["castellate"]` was a constant False under a comment
saying the value "comes from the plan" - it did, and the plan could not say anything else. Worse,
any value above 0 RAISED: `plan_for_passages` keeps its `refineMesh` ladder, and
`Plan.__post_init__` refuses a plan that asks for castellation and a ladder at once. So the one
argument that reached the body-fitted recipe was a ValueError for every value except the staircase.

TWO: THE STAIRCASE SHAPE WAS STILL RENDERABLE, AND THE REFUSAL DID NOT SAY SO.
`refinementSurfaces fluid { level (4 4); }` inside a dict whose `castellatedMesh` is false is the
exact dictionary that shipped a mesh called body-fitted whose wall was 100.0000% axis-aligned, and
both `dicts.snappy` and `native.stages` would still write it - the refusal lived in
`runner._run_bodyfit_local`, hours later and only against a payload key. Then when the wall gate
refused the result, the customer was told "its cells are too badly shaped to trust" and offered "a
finer mesh near sharp edges": wrong in both halves, because every cell of a staircase is a perfect
hexahedron and no refinement moves a wall onto a surface it is not snapped to. The gate's own
sentence, "A staircase keeps 0%", reached nobody: `pipeline/executor` logs the first line of the
feedback truncated to 200 characters and the angled-wall arm is appended after the wall-position
arm on that same line.

MEASURED, 14 Dec 2026, on the real customer coolant surface, every dictionary rendered by the
product and run in the delivered mesh image:

    arm   recipe                                      off-axis   wall vs CAD
    A     SHIPPED: refineMesh (6,0,2) + level (0 0)    0.0000%     10.903432 um
    B4    castellation level (4 4), NO refineMesh     16.3004%      0.227195 um

against the same CAD's 18.4205% in the same box - 47.99x closer to the customer's own geometry.
"""
from __future__ import annotations

import logging
import struct
from pathlib import Path

import pytest

from meshpipeline.contracts import failure_cause as FC
from meshpipeline.contracts.failure_cause import FailureCause
from meshpipeline.engines.bodyfit import dicts, native
from meshpipeline.engines.bodyfit import driver as D
from meshpipeline.engines.bodyfit import gate_chain as GC
from meshpipeline.engines.bodyfit import geometry as GEO
from meshpipeline.engines.bodyfit import plan as P
from meshpipeline.engines.gates import GateCtx, cause_of, facts_of

# #
# a surface the product can read: channel walls normal to x, a floor and a ceiling normal to y
# #
PITCH = 100e-6                 # the passage, and the wall spacing - choose_axes checks they agree
N_WALLS = 12
Y0, Y1 = 0.0, 300e-6
Z0, Z1 = 0.0, 2.0e-3
X1 = N_WALLS * PITCH


def _quad(a, b, c, d):
    return [(a, b, c), (a, c, d)]


def _binary_stl(tris) -> bytes:
    out = bytearray(b"\0" * 80) + struct.pack("<I", len(tris))
    for t in tris:
        # NULL FACET NORMALS ON PURPOSE: the customer's own fluid.stl stores all 52,334 of its
        # normals as exactly (0, 0, 0), so a reader that trusts the file reads no orientation.
        out += struct.pack("<3f", 0.0, 0.0, 0.0)
        for v in t:
            out += struct.pack("<3f", *v)
        out += b"\0\0"
    return bytes(out)


@pytest.fixture
def channels(tmp_path) -> Path:
    tris: list = []
    for k in range(N_WALLS + 1):
        x = k * PITCH
        tris += _quad((x, Y0, Z0), (x, Y1, Z0), (x, Y1, Z1), (x, Y0, Z1))
    for y in (Y0, Y1):
        tris += _quad((0.0, y, Z0), (X1, y, Z0), (X1, y, Z1), (0.0, y, Z1))
    p = tmp_path / "fluid.stl"
    p.write_bytes(_binary_stl(tris))
    return p


REC = {"narrowest_m": PITCH,
       "scales": {"fine": {"lo": [0.0, Y0, Z0], "hi": [X1, Y1, Z1], "width_m": PITCH}},
       "domain": {"bbox_min_m": [-200e-6, -100e-6, -200e-6],
                  "bbox_max_m": [X1 + 200e-6, Y1 + 100e-6, Z1 + 200e-6]}}


# --------------------------------------------------------------- 1. the recipe is reachable
def test_a_surface_level_builds_a_plan_instead_of_raising(channels):
    """`compose(surface_levels=3)` used to be a ValueError, for every level above zero.

    It asked `plan_for_passages` for castellation AND a `refineMesh` ladder, which
    `Plan.__post_init__` refuses outright ("castellation and the ladder cannot both run"). So the
    product's only route to a body-fitted wall could not be taken at all.
    """
    composed = GEO.compose(REC, channels, cells_across=8, surface_levels=3)
    assert composed.plan.castellated, (
        "compose was given 3 surface levels and produced a plan that is not castellated, so the "
        "levels went nowhere")
    assert all(a.halvings == 0 for a in composed.plan.axes), (
        "a castellated plan must emit no refineMesh ladder - the ladder is what leaves the "
        "transition cells danglingCellRefine aborts on")


def test_the_castellated_plan_targets_the_same_wall_cell_as_the_ladder(channels):
    """The levels are a COST knob, not a resolution knob: the wall cell is the ladder's own.

    This is the whole mechanism. hexRef8 halves all three axes at every level, so a background
    sized at `wall_cell * 2 ** levels` reaches an ANISOTROPIC target with snappy's own ISOTROPIC
    castellation - measured on the real surface at 13.0000 cells across a 98.2422 um passage from a
    64-cell background.
    """
    ladder = GEO.compose(REC, channels, cells_across=8).plan
    cast = GEO.compose(REC, channels, cells_across=8, surface_levels=3).plan
    for i in range(3):
        assert cast.wall_cell_m[i] == pytest.approx(ladder.wall_cell_m[i], rel=1e-9), (
            f"axis {i}: the castellated plan's wall cell {cast.wall_cell_m[i]} is not the cell the "
            f"ladder delivers, {ladder.wall_cell_m[i]}")
    assert cast.cells_across(PITCH) == pytest.approx(ladder.cells_across(PITCH), rel=1e-9)
    # and the background it gets there from is 2**levels coarser, per axis
    for i in range(3):
        assert cast.delivered_background_m[i] == pytest.approx(cast.wall_cell_m[i] * 8, rel=1e-9)


def test_the_castellated_plan_is_priced_by_wetted_area_and_not_by_its_background(channels):
    """A castellated plan priced at its background is priced at nothing.

    `Plan.castellated_cells` needs `measure.wetted_area_by_band`'s rows, and nothing in `src/`
    called that function outside `runner`'s serialise/deserialise pair - so the plate priced at
    515,328 cells against a measured 205 million. `compose` is the only pass that has the CAD, so
    it reads the area there.
    """
    cast = GEO.compose(REC, channels, cells_across=8, surface_levels=3).plan
    assert cast.wetted_area_by_band_m2, (
        "the plan carries no wetted area, so castellated_cells prices the levels at zero")
    assert cast.castellated_cells() > 0
    assert cast.total_cells() > cast.stack_cells(), (
        "the castellation costs nothing in this plan's own price, which is the error that let a "
        "205-million-cell mesh be priced at half a million")
    # the price has to be the shell, not the background: the background is tiny by construction
    assert cast.castellated_cells() > 10 * cast.stack_cells()


def test_the_default_path_asks_for_no_level_and_says_why():
    """Unreachable-by-default, deliberately, and stated - it used to be an accident.

    Zero is still the answer because of what castellation COSTS on this part, not because it
    cannot run. The reason travels with the number so a run that castellated and a run that did
    not are distinguishable in the log afterwards.
    """
    levels, why = D.surface_levels_for({})
    assert levels == D.DEFAULT_SURFACE_LEVELS == 0
    assert "ladder" in why and "axis-aligned" in why


@pytest.mark.parametrize("said", [
    "I need a body-fitted mesh, the walls have to follow the channel surface",
    "the walls must be body fitted, not staircased",
])
def test_a_brief_that_requires_a_body_fitted_wall_gets_castellation(said):
    """The engine declares `delivered_mesh.walls = "body-fitted"`, and `fitness.recommend` reads
    that one static string to pick this route. A default recipe whose wall is 100.0000%
    axis-aligned makes that declaration false, and 14 December is what the false declaration cost:
    the recommendation flipped to this engine on the turn the customer wrote the words."""
    from meshpipeline.pipeline.engine_fallback import wall_fit_request
    assert wall_fit_request(said) == "body-fitted", "the reader does not see this as a request"
    levels, why = D.surface_levels_for({"request_txt": said})
    assert levels == D.BODY_FITTED_SURFACE_LEVELS > 0, (
        "the brief required a body-fitted wall and the plan still takes the staircase ladder")
    assert "castellation" in why


def test_the_review_brief_can_ask_for_it_too():
    levels, _ = D.surface_levels_for(
        {"review_brief_txt": "the walls need to be body-fitted this time"})
    assert levels == D.BODY_FITTED_SURFACE_LEVELS


def test_the_workspace_files_are_read_when_the_state_carries_nothing(tmp_path):
    """`attempt._context_files` regenerates request.txt from state on every attempt, and state is
    authoritative - but a driver handed a bare state must still see what the customer wrote."""
    (tmp_path / "request.txt").write_text("the channel walls must be body-fitted")
    assert D.surface_levels_for({}, tmp_path)[0] == D.BODY_FITTED_SURFACE_LEVELS
    assert D.surface_levels_for({}, tmp_path / "nowhere")[0] == D.DEFAULT_SURFACE_LEVELS
    # state wins where it says something
    (tmp_path / "request.txt").write_text("a staircase is fine")
    assert D.surface_levels_for({"request_txt": "walls must follow the CAD"},
                                tmp_path)[0] == D.BODY_FITTED_SURFACE_LEVELS


# --------------------------------------------------- 2. the staircase shape cannot be rendered
def _cast_plan() -> P.Plan:
    win = P.Box("domain", (0.0, 0.0, 0.0), (1.6e-3, 3.2e-3, 1.6e-3))
    return P.plan_castellated(win, wall_cell_m=(1e-5, 2e-4, 1e-4), levels=4)


def _ladder_plan() -> P.Plan:
    win = P.Box("domain", (0.0, 0.0, 0.0), (1.6e-3, 3.2e-3, 1.6e-3))
    return P.Plan(domain=win, axes=(P.Axis("x", 1e-5, 6), P.Axis("y", 2e-4, 0),
                                    P.Axis("z", 1e-4, 2)), fine=win)


def test_a_dict_cannot_turn_castellation_off_under_a_surface_level():
    """`refinementSurfaces { level (4 4); }` with `castellatedMesh false` is the staircase.

    snappy reads the level, does not castellate, and the level is a line of text. The refusal used
    to live in `runner._run_bodyfit_local` and only against a payload key, so every caller that
    rendered the dict directly could still write it - `native.stages` included, which passed its
    own `castellate` kwarg straight through.
    """
    p = _cast_plan()
    with pytest.raises(ValueError) as e:
        dicts.snappy(p, inside_solid=(0.0, 0.0, 0.0), surface="fluid.stl", zone="fluid",
                     castellate=False)
    assert "staircase" in str(e.value)
    # and the honest shape still renders
    text = dicts.snappy(p, inside_solid=(0.0, 0.0, 0.0), surface="fluid.stl", zone="fluid",
                        castellate=True)
    assert "castellatedMesh true;" in text and "level (4 4);" in text


def test_a_plan_with_no_level_can_still_turn_castellation_off():
    """The ladder recipe is untouched: `level (0 0)` under `castellatedMesh false` refines nothing
    and claims nothing, which is what every mesh shipped before 14 Dec 2026 was built from."""
    text = dicts.snappy(_ladder_plan(), inside_solid=(0.0, 0.0, 0.0), surface="fluid.stl",
                        zone="fluid", castellate=False)
    assert "castellatedMesh false;" in text and "level (0 0);" in text


def test_the_stage_list_takes_the_castellate_decision_from_the_plan():
    """It used to default to a literal False beside a `surface_levels` that could say the
    opposite, and the kwarg silently overrode the plan."""
    p = _cast_plan()
    st = native.stages(p, solid_zone="solid", inside_solid=(0.0, 0.0, 0.0),
                       surface="fluid.stl", fluid_zone="fluid")
    snap = next(s for s in st if s.name == "snappyHexMesh")
    assert "castellatedMesh true;" in snap.dict_text
    assert not [s for s in st if s.name.startswith("refine")], (
        "a castellated plan must emit no refineMesh stage at all")


def test_the_stage_list_refuses_a_castellate_that_would_render_the_staircase():
    with pytest.raises(ValueError) as e:
        native.stages(_cast_plan(), solid_zone="solid", inside_solid=(0.0, 0.0, 0.0),
                      surface="fluid.stl", fluid_zone="fluid", castellate=False)
    assert "staircase" in str(e.value)


def test_castellation_can_still_be_asked_for_on_a_ladder_plan():
    """The other direction stays renderable on purpose: it is the only way to exercise the branch
    that decides where the cellZones come from, and nothing on the product path can reach it -
    `runner` passes `plan.castellated` and refuses a payload that disagrees."""
    st = native.stages(_ladder_plan(), solid_zone="solid", inside_solid=(0.0, 0.0, 0.0),
                       surface="fluid.stl", fluid_zone="fluid", castellate=True)
    snap = next(s for s in st if s.name == "snappyHexMesh")
    assert "castellatedMesh true;" in snap.dict_text


# ------------------------------------------------------------- 3. the refusal says the cause
#: The 14 December reading: the mesh kept NONE of the angled wall the CAD has in the same box.
STAIRCASE_OFFAXIS = {"mesh_pct": 0.0, "cad_pct": 17.7987, "axis_tol_deg": 10.0}

#: A wall position report that passes its own arms, so the angled-wall arm is what refuses.
GOOD_POSITION = {
    "faces": 784, "area_weighted_mean_m": 2.3e-9, "p99_m": 8.0e-9, "max_m": 4.2e-8,
    "area_share_over": {5e-06: 0.0}, "area_share": [0.4, 0.3, 0.3], "depth_axis": 1,
    "per_axis": {"x": {"mean_area_weighted_m": 1.9e-9, "max_m": 1.2e-8, "area_share": 0.4},
                 "y": {"mean_area_weighted_m": 1.0e-9, "max_m": 9.0e-9, "area_share": 0.3},
                 "z": {"mean_area_weighted_m": 2.0e-9, "max_m": 1.1e-8, "area_share": 0.3}},
    "cell_m": [7.5571e-06, 8.454286e-04, 9.99997e-05],
}


def _ctx(tmp_path, *, offaxis) -> GateCtx:
    import json
    row = {"type": "fluid", "name": "fluid", "wall_position": GOOD_POSITION,
           "offaxis": offaxis, "cell_m": GOOD_POSITION["cell_m"]}
    (tmp_path / "mesh_manifest.json").write_text(
        json.dumps({"quality": {"regions": [row]}}))
    return GateCtx(workspace=tmp_path, engine="bodyfit")


def test_the_wall_gate_carries_the_offaxis_measurement_into_its_facts(tmp_path):
    """`refuse` takes **facts and this call passed none, so `failure_cause` had nothing to render
    from - even though the measurement had already read mesh 0.0% against CAD 17.7987%."""
    ok, fb = GC._gate_position(_ctx(tmp_path, offaxis=STAIRCASE_OFFAXIS))
    assert ok is False
    f = facts_of(fb)
    assert f.get("staircase") is True
    assert f["offaxis_mesh_pct"] == 0.0
    assert f["offaxis_cad_pct"] == pytest.approx(17.7987)
    assert f["axis_tol_deg"] == 10.0
    assert cause_of(fb) == FailureCause.MESH_QUALITY.value


def test_a_mesh_that_kept_its_angles_is_not_called_a_staircase(tmp_path):
    """The flag is the angled-wall arm's own verdict and not "the wall gate said no". A mesh
    refused with MORE angled wall than the CAD has is a mismatched window, not a staircase."""
    ok, fb = GC._gate_position(
        _ctx(tmp_path, offaxis={"mesh_pct": 103.4, "cad_pct": 17.7987, "axis_tol_deg": 10.0}))
    assert ok is False
    assert facts_of(fb).get("staircase") is False


def test_the_cause_reaches_the_worker_log_in_full(tmp_path, caplog):
    """`pipeline/executor` logs `_gate_feedback.splitlines()[0][:200]`, and the angled-wall arm is
    appended AFTER the wall-position arm on that one line - so "A staircase keeps 0%" fell off the
    end of every log it was ever in. It is logged here, where the verdict is made."""
    with caplog.at_level(logging.WARNING, logger=GC.__name__):
        GC._gate_position(_ctx(tmp_path, offaxis=STAIRCASE_OFFAXIS))
    said = "\n".join(r.getMessage() for r in caplog.records)
    assert "A staircase keeps 0%" in said, said
    assert "17.7987" in said


def test_the_customer_is_told_the_wall_is_in_the_wrong_place_and_not_offered_refinement():
    """The sentence a real customer read: "its cells are too badly shaped to trust: its cells
    failed a quality bar this engine requires", then "a finer mesh near sharp edges". Every cell of
    a staircase is a perfect hexahedron, and halving a cell that is not snapped to the surface
    gives two cells that are not snapped to the surface."""
    what, nxt = FC.describe(FailureCause.MESH_QUALITY,
                            {"staircase": True, "offaxis_mesh_pct": 0.0,
                             "offaxis_cad_pct": 17.7987, "axis_tol_deg": 10.0},
                            engine="bodyfit")
    assert "badly shaped" not in what, what
    assert "wrong place" in what
    assert "17.8%" in what and "0%" in what
    assert "sharp edges" not in nxt, nxt
    assert "finer mesh fixes" in nxt or "not something a finer mesh" in nxt
    assert "body-fitted" in nxt, "the advice has to name the one thing that would fix it"


def test_a_badly_shaped_cell_is_still_told_as_one():
    """The generic branch is untouched for the defect it was written for."""
    what, nxt = FC.describe(FailureCause.MESH_QUALITY,
                            {"fatal": ["negative volume cells"]}, engine="bodyfit")
    assert "too badly shaped to trust" in what
    assert "negative volume cells" in what
    assert "sharp edges" in nxt


# ---------------------------------------------- 4. the coverage reading has a caller at last
def test_the_domain_coverage_is_read_on_every_run(channels):
    """`plan.window_inside` and `plan.surface_held` had no caller in `src/` at all - only the
    devtools window harness - so nothing the product ran ever read them. `Plan.coverage` is the
    product's caller, and `compose` puts it in the facts that ride in `bodyfit_plan.json` on every
    run. It reads and does not refuse: `plan.refuse_for_surface_coverage`'s 0.50 floor is about an
    operator's typed window, and the delivered plate's own domain scores 18.80% against it."""
    facts = GEO.compose(REC, channels, cells_across=8).facts
    assert "coverage" in facts
    assert facts["coverage"]["window_inside"]["fine"] == pytest.approx(0.5, abs=1e-6)
    assert facts["coverage"]["surface_held"]["fine"] == pytest.approx(1.0, abs=1e-6)


def test_a_castellated_plan_reports_no_coverage_rather_than_a_tautology(channels):
    """`plan_castellated` sets `fine = domain` because castellation IS its local refinement. A
    domain scored against itself reads 1.0, and 1.0 here reads as "the domain is on the part" when
    it says nothing."""
    facts = GEO.compose(REC, channels, cells_across=8, surface_levels=3).facts
    assert facts["coverage"] == {"window_inside": {}, "surface_held": {}}
