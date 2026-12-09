"""The angled-wall measurement reaches the gate that judges it.

`measure.offaxis_share` and `gates.gate_angle` were written together, tested together, and
`grep -rn offaxis_share src/` showed the share had NO caller in the product. So the one failure
`wall_position` cannot see was judged by nothing: a snap that followed the axis-parallel walls and
flattened the angled segments. An area-weighted distance is a scalar over the whole patch, and a
flattened minority of angled wall moves it by less than the axis-parallel majority's own scatter -
which is exactly the mesh this route exists to beat.

`measure.offaxis_pair` is the instrument, and it is ONE instrument in ONE box, because that is what
the old published pair got wrong: mesh 97.71% against CAD 12.51% was a window of mesh against a
whole band of CAD, and `gate_angle` read it as keeping 781% of the angled wall.

The CAD side takes its normals from the WINDING. Every one of the 52,334 facets of the first
customer STL stores (0, 0, 0) as its normal, so a reader that trusted the file would report 0.0000%
off-axis for every part on earth - and `gate_angle` answers N/A to that, which is a silent pass.
`test_a_file_full_of_null_normals_is_still_measured` is that case.
"""
from __future__ import annotations

import json

import numpy as np
import pytest

import meshpipeline.engines.bodyfit.finalize as F
import meshpipeline.engines.bodyfit.gate_chain as GC
import meshpipeline.engines.bodyfit.gates as G
import meshpipeline.engines.bodyfit.measure as MS
from meshpipeline.engines.gates import GateCtx

#: Centroids spanning the unit cube, so a patch's own bounding box contains the CAD below. A
#: single-face patch has a box of zero volume and would exclude every triangle, which is correct
#: behaviour and a useless fixture.
SPAN = [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]]


def _patch(normals, areas, centres=None):
    n = np.asarray(normals, dtype=float)
    n = n / np.linalg.norm(n, axis=1)[:, None]
    a = np.asarray(areas, dtype=float)
    if centres is None:
        c = np.asarray([SPAN[i % 2] for i in range(len(a))], dtype=float)
    else:
        c = np.asarray(centres, dtype=float)
    return MS.Patch("fluid_to_solid", c, n, a)


def _tri_axis(x=0.0):
    """A unit square in the plane x = const, as two triangles, so its normal is +-x."""
    return np.asarray([[[x, 0, 0], [x, 1, 0], [x, 0, 1]],
                       [[x, 1, 0], [x, 1, 1], [x, 0, 1]]], dtype=float)


def _tri_angled(x=0.0):
    """The same square tilted 45 degrees, well outside the 10 degree window."""
    return np.asarray([[[x, 0, 0], [x + 1, 1, 0], [x, 0, 1]],
                       [[x + 1, 1, 0], [x + 1, 1, 1], [x, 0, 1]]], dtype=float)


# ------------------------------------------------------------------ the instrument


def test_an_axis_parallel_patch_measures_nought_off_axis():
    p = _patch([[1, 0, 0], [0, 1, 0]], [1.0, 1.0])
    assert MS.offaxis_pair(p, _tri_axis())["mesh_pct"] == pytest.approx(0.0, abs=1e-9)


def test_a_patch_of_angled_faces_measures_all_of_its_area_off_axis():
    p = _patch([[1, 1, 0], [1, 0, 1]], [1.0, 1.0])
    assert MS.offaxis_pair(p, _tri_axis())["mesh_pct"] == pytest.approx(100.0, abs=1e-6)


def test_the_share_is_weighted_by_area_and_not_by_face_count():
    """One big axis-parallel face and three small angled ones: by count 75% angled, by area 9.1%.
    A conjugate case feels the area."""
    p = _patch([[1, 0, 0], [1, 1, 0], [1, 1, 0], [1, 1, 0]], [10.0, 1 / 3, 1 / 3, 1 / 3])
    got = MS.offaxis_pair(p, _tri_axis())["mesh_pct"]
    assert got == pytest.approx(100.0 / 11.0, rel=1e-6), got


def test_the_cad_side_is_measured_the_same_way():
    p = _patch([[1, 0, 0], [1, 0, 0]], [1.0, 1.0])
    assert MS.offaxis_pair(p, _tri_axis())["cad_pct"] == pytest.approx(0.0, abs=1e-9)
    assert MS.offaxis_pair(p, _tri_angled())["cad_pct"] == pytest.approx(100.0, abs=1e-6)


def test_a_file_full_of_null_normals_is_still_measured():
    """The trap this route would otherwise have walked into. `_stl_triangles` returns VERTICES, and
    the normals here come from the cross product of two edges, so a file whose every stored normal
    is (0, 0, 0) measures correctly. A reader that trusted the file would answer 0.0000% for any
    part, and `gate_angle` answers N/A to that - a silent pass on every delivery."""
    p = _patch([[1, 1, 0], [1, 1, 0]], [1.0, 1.0])
    got = MS.offaxis_pair(p, _tri_angled())["cad_pct"]
    assert got == pytest.approx(100.0, abs=1e-6), (
        "the CAD read as axis-parallel, which is what happens when stored normals are trusted")


def test_only_the_cad_inside_the_patchs_own_box_is_measured():
    """`offaxis_share`'s own instruction, and the reason the published pair was nonsense: a window
    of mesh against a whole band of CAD read as keeping 781% of the angled wall."""
    p = _patch([[1, 0, 0], [1, 0, 0]], [1.0, 1.0])
    tri = np.concatenate([_tri_axis(x=0.0), _tri_angled(x=50.0)])
    out = MS.offaxis_pair(p, tri)
    assert out["cad_tris"] == 2, out
    assert out["cad_pct"] == pytest.approx(0.0, abs=1e-9), (
        "a triangle outside the patch's bounding box was measured, so the two sides are not the "
        "same geometry")
    assert out["box"] == [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]], out["box"]


def test_cad_entirely_outside_the_box_says_so_rather_than_answering_nought():
    p = _patch([[1, 0, 0], [1, 0, 0]], [1.0, 1.0])
    out = MS.offaxis_pair(p, _tri_angled(x=50.0))
    assert out["cad_tris"] == 0
    assert out.get("cad_pct") is None
    assert "bounding box" in out["why"], out


def test_a_band_takes_only_the_faces_inside_it():
    p = _patch([[1, 1, 0], [1, 0, 0]], [1.0, 1.0],
               centres=[[0.0, 0.0, 0.0], [0.0, 9.0, 0.0]])
    inside = MS.offaxis_pair(p, _tri_axis(), band=(-1.0, 1.0), depth_axis=1)
    assert inside["faces"] == 1, inside
    assert inside["mesh_pct"] == pytest.approx(100.0, abs=1e-6), inside


def test_nothing_in_the_band_says_so_rather_than_answering_nought():
    p = _patch([[1, 0, 0]], [1.0], centres=[[0.0, 9.0, 0.0]])
    out = MS.offaxis_pair(p, _tri_axis(), band=(-1.0, 1.0), depth_axis=1)
    assert out["faces"] == 0
    assert out.get("mesh_pct") is None
    assert "no faces in the band" in out["why"]


def test_an_unreadable_cad_leaves_the_mesh_share_standing_alone():
    out = MS.offaxis_pair(_patch([[1, 1, 0], [1, 1, 0]], [1.0, 1.0]), None)
    assert out["mesh_pct"] == pytest.approx(100.0, abs=1e-6)
    assert out.get("cad_pct") is None
    assert "not readable" in out["why"], out


def test_the_tolerance_the_measurement_used_is_reported():
    """So the gate compares at the same window. Both constants read 10.0 today; carrying the value
    is what stops them drifting apart in silence."""
    out = MS.offaxis_pair(_patch([[1, 0, 0], [1, 0, 0]], [1.0, 1.0]), _tri_axis())
    assert out["axis_tol_deg"] == pytest.approx(MS.AXIS_TOL_DEG)
    assert MS.AXIS_TOL_DEG == pytest.approx(G.ANGLE_AXIS_TOL_DEG), (
        "the measurement and the gate no longer share a window")


# ------------------------------------------------------------------ the gate wiring

#: `measure.wall_position_error`'s report for the delivered plate: flawless by distance.
POS = {"faces": 2_749_185, "area_weighted_mean_m": 4.07e-10, "median_m": 2.3e-9,
       "p95_m": 8.0e-9, "p99_m": 1.2e-8, "max_m": 4.9e-8,
       "area_share": [0.0208, 0.0116, 0.9676], "area_share_over": {"5e-06": 0.0},
       # `gate_position` has a per-axis arm that cannot be CLEARED without this block, so a
       # fixture missing it refuses for a reason that has nothing to do with the angle.
       "per_axis": {"x": {"faces": 100, "area_share": 1.0, "mean_m": 1.9141e-6,
                          "mean_area_weighted_m": 1.9141e-6, "max_m": 2.0e-6}},
       "depth_axis": 1, "workers": 8, "parallel_fallback": None, "why": ""}
CELL = [1.2e-05, 1.2e-05, 1.2e-05]


def _ctx(tmp_path, offaxis, pos=None):
    # `_fluid_row` keys on "type", and `manifest_or_load` reads mesh_manifest.json.
    row = {"name": "fluid", "type": "fluid", "cell_m": CELL,
           "wall_position": dict(pos or POS), "offaxis": dict(offaxis)}
    (tmp_path / "mesh_manifest.json").write_text(json.dumps(
        {"quality": {"regions": [row], "plan": {"across_axis": 0, "depth_axis": 1}}}),
        encoding="utf-8")
    return GateCtx(workspace=tmp_path, engine="bodyfit")


def test_a_staircase_inside_a_flawless_wall_is_refused(tmp_path):
    """THE WHOLE POINT. The distance is 0.000407 um area-weighted - flawless - and the mesh kept
    none of the angled wall the CAD has here. Before this was wired, that delivery passed."""
    ok, why = GC._gate_position(_ctx(tmp_path, {"mesh_pct": 0.0, "cad_pct": 12.51,
                                                "axis_tol_deg": 10.0, "why": ""}))
    assert not ok, "a mesh that flattened every angled face passed the geometry gate"
    assert "angled wall" in why, why
    assert "kept 0.0%" in why, why


def test_the_same_wall_with_the_angle_kept_passes(tmp_path):
    ok, why = GC._gate_position(_ctx(tmp_path, {"mesh_pct": 12.0, "cad_pct": 12.51,
                                                "axis_tol_deg": 10.0, "why": ""}))
    assert ok, why


def test_an_axis_parallel_window_is_not_judged_on_its_angle(tmp_path):
    """`gate_angle` answers N/A when the CAD here has no angled wall, and `judge` is what handles
    an N/A. This is why the angle is an arm of the position gate and not a GateSpec of its own: a
    lone gate whose only verdict is N/A is refused by `judge`, so every axis-parallel part would
    fail."""
    ok, why = GC._gate_position(_ctx(tmp_path, {"mesh_pct": 0.0, "cad_pct": 0.2,
                                                "axis_tol_deg": 10.0, "why": ""}))
    assert ok, why


def test_far_more_angled_wall_than_the_cad_has_is_also_refused(tmp_path):
    """A mismatched window, not a better snap. A mesh at 5.8x the CAD once PASSED while printing
    "kept 580.9%"."""
    ok, why = GC._gate_position(_ctx(tmp_path, {"mesh_pct": 97.71, "cad_pct": 12.51,
                                                "axis_tol_deg": 10.0, "why": ""}))
    assert not ok, why


def test_a_delivery_with_no_angle_measurement_gates_exactly_as_before(tmp_path):
    """Backward compatible on purpose. Feeding an absent share to `gate_angle` lands in
    `_unreadable`, which REFUSES - so a CAD this route could not read would become a failed
    delivery on a path no run has exercised. The measurement's refusal is carried into the
    feedback instead, which is visible without being fatal."""
    ok, why = GC._gate_position(_ctx(tmp_path, {}))
    assert ok, why


def test_a_refused_wall_with_no_angle_measurement_says_the_angle_was_not_judged(tmp_path):
    """REFUSED THROUGH THE PER-AXIS ARM, which is the bar that actually gates. `gate_position`
    reports `area_weighted_mean_m` in its sentence and does not compare it: 500 um over the whole
    patch PASSES, because what it judges is each axis's own mean against 0.25 of that axis's cell
    and the share of area beyond the tail bar. So this fixture moves the x axis to 6 um against a
    12 um cell - 0.50 of it, over the 0.25 allowance."""
    bad = dict(POS)
    bad["per_axis"] = {"x": dict(POS["per_axis"]["x"], mean_area_weighted_m=6.0e-6,
                                 mean_m=6.0e-6, max_m=6.0e-6)}
    ok, why = GC._gate_position(_ctx(tmp_path, {}, pos=bad))
    assert not ok, why
    assert "the angled wall was not measured here" in why, why


def test_the_gate_compares_at_the_window_the_measurement_used(tmp_path):
    """A measurement taken at a different tolerance is compared at THAT tolerance, so the verdict
    says the window it was judged in rather than a constant's current value."""
    ok, why = GC._gate_position(_ctx(tmp_path, {"mesh_pct": 0.0, "cad_pct": 12.51,
                                                "axis_tol_deg": 3.0, "why": ""}))
    assert not ok
    assert "3 degrees off axis" in why, why


# ------------------------------------------------------------------ the carry


def test_finalize_carries_the_angle_into_the_manifest(tmp_path):
    """The boundary that broke `wall_position` twice: `measure.*` returns one set of keys and
    `finalize.quality_of` copies a whitelist of them. A measurement the manifest drops is a
    measurement the gate never sees."""
    off = {"mesh_pct": 12.0, "cad_pct": 12.51, "axis_tol_deg": 10.0,
           "faces": 2_749_185, "cad_tris": 40_112, "box": [[0, 0, 0], [1, 1, 1]], "why": ""}
    (tmp_path / "constant").mkdir(parents=True, exist_ok=True)
    (tmp_path / "constant" / "regionProperties").write_text(
        "regions ( fluid (fluid) solid (solid) );\n", encoding="utf-8")
    # keyed by region NAME: `quality_of` iterates `sorted(regions)` and indexes it
    q = F.quality_of(tmp_path, {"regions": {"fluid": {"region": "fluid", "offaxis": off}}})
    row = next((r for r in (q.get("regions") or []) if r.get("name") == "fluid"), {})
    assert row.get("offaxis"), f"the angle was dropped at the manifest boundary: {row}"
    # and it survives json, which is how the gate actually reads it
    back = json.loads(json.dumps(q))
    got = next(r for r in back["regions"] if r["name"] == "fluid")["offaxis"]
    assert got["mesh_pct"] == pytest.approx(12.0)
    assert got["cad_pct"] == pytest.approx(12.51)
    assert got["axis_tol_deg"] == pytest.approx(10.0)
