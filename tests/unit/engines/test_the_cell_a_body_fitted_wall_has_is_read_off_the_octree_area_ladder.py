"""A BODY-FITTED WALL IS NOT A LATTICE, AND THE PRODUCT COULD ONLY MEASURE A LATTICE.

`measure.cell_from_patch_areas` solves dx = sqrt(A_y*A_z/A_x) off ONE modal area per axis and
refuses unless `AREA_POP_FLOOR` (0.95) of that axis's faces sit within `AREA_SAME_REL` (1e-3) of it.
That precondition is exactly what a snap destroys: a face snapped onto the CAD is not an
axis-aligned rectangle, so its area is whatever the part is. Measured on the real arms, the share
per axis:

    arm   x        y        z        the lattice ruler's answer
    A     1.0000   1.0000   1.0000   7.5571 x 845.4286 x 99.9997 um   (a pure staircase)
    B4    0.4310   0.4091   0.3352   None
    C4h   0.6888   0.6949   0.7669   None       <- wall 0.0027 um from the CAD
    plate 0.8713   0.9896   0.3963   None       <- the 10 Dec delivery

SO THE GATE THAT EXISTS TO SAY A MESH IS BODY-FITTED HAD NO BAR TO JUDGE IT WITH PRECISELY WHEN IT
WAS. `gates.gate_position`'s per-axis arm is a fraction of each axis's own cell and came back
"no per-axis cell reached this gate" on every snapped arm, and `gate_chain._gate_across` returned
`refuse(UNDER_RESOLVED)` for a missing cell BEFORE `gates.gate_across` ever ran - a refusal dressed
as a measurement, on the one mesh the route was built to deliver.

`measure.cell_from_face_rungs` is the ruler that can read it. One octree level is a factor of four
in face AREA, so the areas on one axis sit on rungs of a 4**k ladder; the dominant rung's MEDIAN is
the lattice area, because the snap's two-sided smear moves the quartiles and leaves the median
where the lattice put it. `measure.delivered_cell` runs the lattice ruler first and this one when
that refuses, and `runner._measure_region` calls the resolver.

VERIFIED IN BOTH DIRECTIONS ON REAL ARMS, not on anything written here (16 December,
`/home/rehaan/snapexp_measure/rung_control.py`):
  - it AGREES where the old one works: arm A, the pure staircase, reads the same three lengths
    through both rulers.
  - it RETURNS A CELL where the old one returns null: nine arms, each agreeing with that arm's OWN
    blockMeshDict + snappyHexMeshDict control to between 0.0000% and 1.7523%, C4h to 0.0007%.
The real-arm tests below are skipped when the arms are not on the box; the synthetic ones model
the measured distribution and run everywhere.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from meshpipeline.engines.bodyfit import finalize as F  # noqa: E402
from meshpipeline.engines.bodyfit import gate_chain as GC  # noqa: E402
from meshpipeline.engines.bodyfit import gates as G  # noqa: E402
from meshpipeline.engines.bodyfit import measure as M  # noqa: E402
from meshpipeline.engines.bodyfit.measure import (  # noqa: E402
    Patch,
    cell_from_face_rungs,
    cell_from_patch_areas,
    delivered_cell,
)
from meshpipeline.engines.gates import GateCtx  # noqa: E402

#: C4h's own wall cell, which is also `plan_castellated`'s shape at levels=4.
DX, DY, DZ = 7.5571e-6, 13.2099e-6, 6.2499e-6

#: The arms, if this box still has them. `/home/rehaan/cust/snapexp` is where they were built.
ARMS = Path("/home/rehaan/cust/snapexp")


def _arm(name: str) -> Patch:
    pm = ARMS / name / "constant" / "fluid" / "polyMesh"
    if not (pm / "boundary").exists():
        pytest.skip(f"arm {name} is not on this box ({pm} absent), so the real-arm direction "
                    f"cannot be measured here")
    return M.patch_geometry(pm, "fluid_to_solid")


def lattice(nx=4000, ny=1200, nz=900, dx=DX, dy=DY, dz=DZ):
    """A patch whose faces are the three axis-normal quads of one box cell."""
    rows = []
    for axis, n, a in ((0, nx, dy * dz), (1, ny, dx * dz), (2, nz, dx * dy)):
        nvec = np.zeros((n, 3))
        nvec[:, axis] = 1.0
        rows.append((nvec, np.full(n, a)))
    normal = np.concatenate([r[0] for r in rows])
    area = np.concatenate([r[1] for r in rows])
    return Patch("fluid_to_solid", np.zeros((len(area), 3)), normal, area)


def snapped(seed=7, sigma=9.857e-4, **kw):
    """A lattice whose face areas carry the snap's smear, CALIBRATED TO C4h.

    68.88% of C4h's x-normal faces sit within `AREA_SAME_REL` (1e-3) of their median, so the smear
    is sized to put that same share inside that same window: P(|Z| <= 1.0145) = 0.689, hence
    sigma = 1e-3 / 1.0145. Nothing else about the patch changes.
    """
    base = lattice(**kw)
    rng = np.random.default_rng(seed)
    area = np.asarray(base.area) * (1.0 + rng.normal(0.0, sigma, len(base.area)))
    return Patch(base.name, base.centre, base.normal, area)


def graded(share_fine=0.97, seed=3, **kw):
    """One patch carrying two octree levels, the finer one dominant - which is GRADING, and the
    cell at the wall is the fine one. A real interface has this: C4h's x axis has three rungs."""
    base = lattice(**kw)
    rng = np.random.default_rng(seed)
    area = np.asarray(base.area).copy()
    coarse = rng.random(len(area)) > share_fine
    area[coarse] *= 4.0
    return Patch(base.name, base.centre, base.normal, area)


# #
# the two directions the task set: agree where the old one works, answer where it does not
# #
def test_the_two_rulers_return_the_same_cell_on_a_lattice():
    old = cell_from_patch_areas(lattice())
    new = cell_from_face_rungs(lattice())
    assert old["why"] == "" and new["why"] == "", (old["why"], new["why"])
    for got, want in zip(new["cell_m"], old["cell_m"]):
        assert got == pytest.approx(want, rel=1e-12)


def test_the_two_rulers_return_the_same_cell_on_the_real_staircase_arm():
    """Arm A: every axis one rung, share 1.0000, interquartile spread exactly 0. It is also the
    construction the 10 Dec plate was delivered on, and it reads that plate's own plan figures."""
    p = _arm("A")
    old = cell_from_patch_areas(p)
    new = cell_from_face_rungs(p)
    assert old["cell_m"] is not None, old["why"]
    assert new["cell_m"] is not None, new["why"]
    for got, want in zip(new["cell_m"], old["cell_m"]):
        assert got == pytest.approx(want, rel=1e-12), (new["cell_m"], old["cell_m"])
    # and it is the plate's own delivered cell, to five digits
    assert new["cell_m"][0] == pytest.approx(7.5571e-6, rel=1e-4)
    assert new["cell_m"][1] == pytest.approx(845.4286e-6, rel=1e-4)
    assert new["cell_m"][2] == pytest.approx(99.9997e-6, rel=1e-4)


def test_it_returns_a_cell_on_a_real_arm_the_lattice_ruler_refuses():
    """Arm B4, a castellated snap: shares 0.4310 / 0.4091 / 0.3352 against a 0.95 floor, so the
    lattice ruler is null. The ladder answers 30.2284 x 52.8431 x 25.0091 um, which is that arm's
    OWN blockMeshDict background over 2**4 to 0.0366% - a control this module never reads."""
    p = _arm("B4")
    old = cell_from_patch_areas(p)
    assert old["cell_m"] is None, "arm B4 is supposed to be unreadable by the lattice ruler"
    assert "not one area per axis" in old["why"]
    new = cell_from_face_rungs(p)
    assert new["cell_m"] is not None, new["why"]
    # the arm's own control, read off its blockMeshDict and snappyHexMeshDict and nothing else
    assert new["cell_m"][0] == pytest.approx(30.2284e-6, rel=4e-4)
    assert new["cell_m"][1] == pytest.approx(52.8393e-6, rel=4e-4)
    assert new["cell_m"][2] == pytest.approx(24.9999e-6, rel=4e-4)


def test_a_snapped_patch_is_unreadable_to_one_ruler_and_readable_to_the_other():
    p = snapped()
    old = cell_from_patch_areas(p)
    assert old["cell_m"] is None, "the calibrated smear must break the lattice precondition"
    # and it breaks it the way the real arms do: the modal share lands near C4h's measured 0.6888
    assert old["axes"][0]["share"] == pytest.approx(0.689, abs=0.02), old["axes"][0]["share"]
    new = cell_from_face_rungs(p)
    assert new["why"] == "", new["why"]
    for got, want in zip(new["cell_m"], (DX, DY, DZ)):
        assert got == pytest.approx(want, rel=1e-3)


# #
# the preconditions, which are the point: it must refuse rather than average
# #
def test_a_graded_patch_reads_the_cell_at_the_wall_and_not_an_average():
    p = graded()
    new = cell_from_face_rungs(p)
    assert new["why"] == "", new["why"]
    for got, want in zip(new["cell_m"], (DX, DY, DZ)):
        assert got == pytest.approx(want, rel=1e-6)
    assert [a["rungs"] for a in new["axes"]] == [2, 2, 2]
    assert all(a["dominant_rung"] == 0 for a in new["axes"])


def test_two_levels_with_neither_dominant_are_refused_not_averaged():
    p = graded(share_fine=0.55)
    new = cell_from_face_rungs(p)
    assert new["cell_m"] is None
    assert "holds 0.95 of the faces" in new["why"], new["why"]
    # the measured share travels in the reason, per axis
    assert all(0.5 < a["share"] < 0.6 for a in new["axes"]), [a["share"] for a in new["axes"]]


def test_two_cell_sizes_inside_one_rung_are_refused_by_the_spread_bar():
    """The one way a 4**k ladder can lie. Two sizes a factor 1.34 apart in LENGTH are a factor 1.8
    apart in area, which `round(log4(...))` puts on the SAME rung, so the share floor passes them
    and the rung's median sits between two cells - a number belonging to neither. An octree cannot
    build that (its levels are a factor of 4 in area); a graded block can."""
    base = lattice(nx=4000, ny=1200, nz=900)
    area = np.asarray(base.area).copy()
    xs = np.flatnonzero(np.abs(np.asarray(base.normal)[:, 0]) > 0.5)
    area[xs[: len(xs) // 2]] *= 1.8
    p = Patch(base.name, base.centre, base.normal, area)
    new = cell_from_face_rungs(p)
    assert new["cell_m"] is None, new["cell_m"]
    assert "interquartile spread is over the" in new["why"], new["why"]
    assert new["axes"][0]["rungs"] == 1, "the two sizes have to be in ONE rung for this to be the "\
                                         "failure it is named for"
    assert new["axes"][0]["share"] == 1.0
    assert new["axes"][0]["iqr_rel"] > M.RUNG_SPREAD_BAR


def test_one_rogue_tiny_face_cannot_move_the_answer():
    """The ladder is anchored at the axis's SMALLEST face, so a rogue face shifts every face by the
    same whole number of rungs and leaves the dominant rung's membership alone."""
    base = snapped()
    clean = cell_from_face_rungs(base)
    area = np.asarray(base.area).copy()
    area[0] = area[0] / 1000.0
    p = Patch(base.name, base.centre, base.normal, area)
    dirty = cell_from_face_rungs(p)
    assert dirty["cell_m"] is not None, dirty["why"]
    # 4.3e-7 relative, which is the dominant rung's median moving by ONE element out of 4,000
    # because the rogue face left that rung. Not the ladder re-anchoring.
    for got, want in zip(dirty["cell_m"], clean["cell_m"]):
        assert got == pytest.approx(want, rel=1e-5)
    # the rogue face is on its own rung, below the anchor's, and it is visible as one
    assert dirty["axes"][0]["dominant_rung"] > clean["axes"][0]["dominant_rung"]


def test_no_planned_or_requested_number_enters_the_ladder():
    odd = (3.1e-6, 55.5e-6, 71.7e-6)
    r = cell_from_face_rungs(snapped(dx=odd[0], dy=odd[1], dz=odd[2]))
    assert r["why"] == "", r["why"]
    for got, want in zip(r["cell_m"], odd):
        assert got == pytest.approx(want, rel=1e-3)


@pytest.mark.parametrize("scale", [1e-3, 1.0, 1e3])
def test_the_ladder_is_scale_free(scale):
    r = cell_from_face_rungs(lattice(dx=DX * scale, dy=DY * scale, dz=DZ * scale))
    assert r["why"] == "", r["why"]
    assert r["cell_m"][0] == pytest.approx(DX * scale, rel=1e-10)


def test_a_patch_with_no_face_on_an_axis_is_refused_with_the_counts():
    base = lattice(nz=0)
    r = cell_from_face_rungs(base)
    assert r["cell_m"] is None
    assert "no faces normal to axis/axes [2]" in r["why"], r["why"]


def test_an_empty_patch_is_refused_and_does_not_raise():
    r = cell_from_face_rungs(Patch("fluid_to_solid", np.zeros((0, 3)), np.zeros((0, 3)),
                                   np.zeros(0)))
    assert r["cell_m"] is None and "no faces" in r["why"]


# #
# the resolver, which is what the product calls
# #
def test_the_resolver_prefers_the_lattice_ruler_where_it_can_read():
    r = delivered_cell(lattice())
    assert r["instrument"] == "modal_area"
    assert r["cell_m"][0] == pytest.approx(DX, rel=1e-12)
    assert r["lattice_why"] == "" and r["rungs"] is None


def test_the_resolver_falls_back_to_the_ladder_and_says_the_lattice_ruler_refused():
    r = delivered_cell(snapped())
    assert r["instrument"] == "rung_median"
    assert r["cell_m"][0] == pytest.approx(DX, rel=1e-3)
    # the lattice ruler's refusal is not lost: it is the evidence that these walls are not quantised
    assert "not one area per axis" in r["lattice_why"]
    assert r["why"] == "", "a cell was read, so the resolver has nothing to refuse"


def test_when_both_rulers_refuse_both_reasons_travel():
    r = delivered_cell(graded(share_fine=0.55))
    assert r["cell_m"] is None
    assert r["instrument"] == ""
    assert "lattice ruler says" in r["why"] and "octree-ladder ruler says" in r["why"]
    assert "not one area per axis" in r["why"]
    assert "holds 0.95 of the faces" in r["why"]


def test_the_resolver_keeps_every_key_the_old_report_published():
    """`report.regions.<r>.cell` is read by `finalize.quality_of`, by the reviewer and by the arm
    measurements. `axes` stays the LATTICE evidence on purpose: the per-axis modal-area share is
    the figure that says whether these walls are grid-quantised, and it must not vanish when the
    ladder answers."""
    old = cell_from_patch_areas(snapped())
    new = delivered_cell(snapped())
    for key in ("cell_m", "axes", "faces", "why"):
        assert key in new, key
    assert new["axes"] == old["axes"]
    assert new["faces"] == old["faces"]


# #
# the wiring, because an instrument nothing calls is not a fix
# #
def test_the_only_delivered_cell_in_the_product_comes_from_the_resolver():
    """An instrument nothing calls is not a fix. `runner._measure_region` is the ONE place in src/
    that produces a delivered cell, and it has to ask the resolver and publish which ruler
    answered - a direct `cell_from_patch_areas` there puts the null back on every snapped arm."""
    src = (ROOT / "src" / "meshpipeline" / "engines" / "bodyfit" / "runner.py").read_text()
    assert "MS.delivered_cell(p)" in src
    assert 'out["cell_instrument"] = cell.get("instrument")' in src
    body = src.split("def _measure_region", 1)[1].split("\ndef ", 1)[0]
    assert "cell_from_patch_areas" not in body, (
        "the runner reads the lattice ruler directly again, which returns None on every "
        "body-fitted wall")


def test_the_runner_measures_a_real_arm_through_the_resolver():
    """End to end on a real arm and the real CAD: `runner._measure_region` reads the patch and
    publishes which ruler answered."""
    from meshpipeline.engines.bodyfit import runner as R
    case = ARMS / "B4"
    cad = Path("/home/rehaan/corintis_fitted/fluid.stl")
    if not (case / "constant" / "fluid" / "polyMesh" / "boundary").exists() or not cad.exists():
        pytest.skip("arm B4 or the customer CAD is not on this box, so the shipped measurement "
                    "path cannot be driven end to end here")
    out = R._measure_region(case, "fluid", plan=None,
                            fluid_tri=M._stl_triangles(cad),
                            across_passage_m=98.2422e-6,
                            band=(0.021610178053, 0.033446177837), depth_axis=1,
                            across_axis=0, other="solid")
    assert out["cell"]["instrument"] == "rung_median", out["cell"].get("why")
    assert out["cell"]["cell_m"] is not None
    assert out["cell_instrument"] == "rung_median"
    # and the count the manifest publishes is now filled, which a null cell left as None
    assert out["across"]["across"] is not None


def test_the_manifest_says_which_ruler_read_the_cell():
    report = {
        "regions": {"fluid": {"type": "fluid", "checkmesh_ok": True,
                              "cell": delivered_cell(snapped()),
                              "across": {}, "position": {}}},
        "zones": {"fluid": 1},
    }
    q = F.quality_of(Path("."), report)
    row = next(r for r in q["regions"] if r["type"] == "fluid")
    assert row["cell_instrument"] == "rung_median"
    assert "not one area per axis" in row["cell_lattice_why"]
    assert row["cell_m"] is not None
    # and it survives the json round trip the gate chain reads it back through
    assert json.loads(json.dumps(row))["cell_instrument"] == "rung_median"


def test_the_across_gate_reaches_its_own_logic_on_a_body_fitted_row(tmp_path):
    """THE DEFECT, AS A GUARD. `gate_chain._gate_across` returned `refuse(UNDER_RESOLVED)` for a
    missing `cell_m` before `gates.gate_across` ran, and `cell_m` was missing on every body-fitted
    arm. With the resolver wired the gate reaches its own arms: this row still FAILS, but on the
    width CV and the mode count that `gates.gate_across` itself measured, not on a precondition.
    """
    cell = delivered_cell(snapped())
    assert cell["cell_m"] is not None
    across = M.cells_across.__wrapped__ if hasattr(M.cells_across, "__wrapped__") else None
    assert across is None  # the chord scan is not wrapped; the report below is its shape
    report = {
        "plan": {"across_axis": 0, "depth_axis": 1},
        "regions": {"fluid": {
            "type": "fluid", "checkmesh_ok": True, "cell": cell,
            # C4h's own chord scan, which is what the gate judges beside the cell
            "across": {"walls": 20, "median_m": 105.7412e-6, "cv": 0.1128268,
                       "modes": [(105.3644e-6, 1 / 3), (86.2723e-6, 0.2), (90.9438e-6, 2 / 15),
                                 (110.2883e-6, 2 / 15), (115.8955e-6, 2 / 15),
                                 (123.0525e-6, 1 / 15)],
                       "all_gaps_off": False, "across": None, "why": ""},
            "position": {}}},
        "zones": {"fluid": 3_627_084},
    }
    q = F.quality_of(tmp_path, report)
    (tmp_path / "mesh_manifest.json").write_text(
        json.dumps({"quality": q, "patch_types": {}}), encoding="utf-8")
    ok, why = GC._gate_across(GateCtx(workspace=tmp_path, engine="bodyfit"))
    assert not ok, "this row is supposed to be refused - on the CV and the modes"
    assert "the cells across the channel were not measured" not in why, (
        "the precondition fired again, so the gate never reached its own logic: " + why)
    assert "width CV" in why and "width populations" in why, why
    # and the count arm, which is the one the customer's 12-to-15 bar lives in, PASSES
    v = G.gate_across(report["regions"]["fluid"]["across"], cell["cell_m"][0])
    assert "across is outside" not in v.why, v.why
