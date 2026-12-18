# Responsibility: Verify the workspace's per-face measures (render/surface_extras): one value per drawn face, the y+
#   estimate is y_plus_height inverted at the wall, the CAD distance on a known cylinder is the exact gap within 2 %,
#   and today's heatmap arrays are byte for byte what they were.
from __future__ import annotations

import base64
import copy
import json
import math
from pathlib import Path

import numpy as np
import pytest
from tests.foam_fixtures import write_row_of_hexes

from meshpipeline.engines.cad_fidelity import Surface
from meshpipeline.render import face_quality as FQ
from meshpipeline.render import surface_extras as SX


def _f32(b64: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(b64), dtype=np.float32)


# ------------------------------------------------------------------------------------------------- y+ estimate ----
@pytest.mark.parametrize("y_plus", [0.3, 1.0, 2.5, 4.9, 5.0, 11.0, 30.0, 50.0, 120.0])
def test_the_y_plus_estimate_is_y_plus_height_inverted_at_the_wall(y_plus):
    from meshpipeline.engines.cfd_requirements import y_plus_height
    physics = {"velocity_ms": 40.0, "fluid": "air", "flow": "external", "length_m": 4.2}
    h, missing, info = y_plus_height(y_plus, physics)
    assert not missing and h
    got = SX.y_plus_of_height(np.array([h]), info["visc_m"])[0]
    assert got == pytest.approx(y_plus, rel=1e-9)


def test_a_first_cell_no_y_plus_maps_to_reads_five_and_nothing_negative_is_measured():
    visc = 1e-5
    got = SX.y_plus_of_height(np.array([7e-5, 0.0, -1.0, np.nan]), visc)
    assert got[0] == 5.0
    assert np.isnan(got[1:]).all()


# ------------------------------------------------------------------------------------------------ the CAD gap ----
R_M, LEN_M = 0.010, 0.020          # a 10 mm radius, 20 mm long cylinder


def _cylinder_faces(n_around: int, n_along: int, r: float = R_M) -> np.ndarray:
    """Quad faces' centres (fan-triangle centroid of each quad, the mesh's face centre) of a faceted cylinder whose
    corners lie on the radius."""
    th = np.linspace(0, 2 * np.pi, n_around + 1)
    z = np.linspace(0, LEN_M, n_along + 1)
    cs = []
    for i in range(n_around):
        for j in range(n_along):
            corners = np.array([[r * np.cos(th[a]), r * np.sin(th[a]), z[b]] for a, b in
                                ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1))])
            cs.append(corners.mean(axis=0))
    return np.asarray(cs)


def _fine_cylinder(n: int = 4000) -> Surface:
    th = np.linspace(0, 2 * np.pi, n, endpoint=False)
    ring = np.stack([R_M * np.cos(th), R_M * np.sin(th)], axis=1)
    P = np.concatenate([np.c_[ring, np.full(n, -0.01)], np.c_[ring, np.full(n, LEN_M + 0.01)]])
    T = []
    for i in range(n):
        j = (i + 1) % n
        T += [(i, j, n + j), (i, n + j, n + i)]
    return Surface(P, np.asarray(T, dtype=np.int64))


def test_the_gap_to_a_finely_drawn_cylinder_is_the_exact_gap_within_two_percent():
    c = _cylinder_faces(24, 4)
    exact_mm = (R_M - np.hypot(c[:, 0], c[:, 1])) * 1000.0
    got = SX.face_gaps_mm(c, _fine_cylinder())
    assert exact_mm.min() > 0.05
    assert np.max(np.abs(got - exact_mm) / exact_mm) < 0.02


def _write_cylinder_brep(ws: Path) -> None:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    shape = BRepPrimAPI_MakeCylinder(R_M, LEN_M).Shape()
    assert BRepTools.Write_s(shape, str(ws / "geometry.brep"))


def test_the_gap_to_a_cylinder_b_rep_is_the_exact_gap_within_two_percent(tmp_path):
    pytest.importorskip("OCP")
    _write_cylinder_brep(tmp_path)
    c = _cylinder_faces(48, 4)                               # a finer mesh: a 0.021 mm gap at each face centre
    exact_mm = (R_M - np.hypot(c[:, 0], c[:, 1])) * 1000.0
    cell = 2 * np.pi * R_M / 48
    got, info = SX.cad_gaps(c, tmp_path, flow="", cell_m=cell)
    assert info["against"] == "the CAD solid"
    assert info["resolution_mm"] <= 0.02 * float(np.percentile(exact_mm, 90)) * 1.0001
    assert np.max(np.abs(got - exact_mm) / exact_mm) < 0.02


def test_no_cad_on_disk_measures_no_gap(tmp_path):
    got, info = SX.cad_gaps(np.zeros((3, 3)), tmp_path, flow="", cell_m=0.001)
    assert np.isnan(got).all() and info == {}


# ---------------------------------------------------------------------------- a flow mesh: today's arrays kept ----
def _resp(pm: Path) -> dict:
    from meshpipeline.engines.snappy.polymesh_surface import boundary_surface
    from meshpipeline.render.viewer_pack import polymesh_response
    raw, stats = boundary_surface(pm)
    return polymesh_response(raw, stats, {"wall": "wall", "inlet": "inlet", "outlet": "outlet"}, "m")


def _case(tmp_path: Path, *, visc: float | None = 0.01, layers: int = 3) -> Path:
    pm = tmp_path / "constant" / "polyMesh"
    write_row_of_hexes(pm)
    (tmp_path / "mesh_manifest.json").write_text(json.dumps({
        "mesh_units": "m", "flow_topology": "internal", "patch_types": {"wall": "wall", "inlet": "inlet",
                                                                         "outlet": "outlet"},
        "quality": {"layers_requested": layers, "passage_cells_across_local": {"min": 2.0, "p05": 2.0}}}))
    spec = {"layers": layers}
    if visc:
        spec["wall_visc_m"] = visc
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    return pm


def test_todays_heatmap_arrays_are_byte_identical_and_only_keys_are_added(tmp_path):
    pm = _case(tmp_path)
    before = FQ.quality_fields(pm, non_ortho_limit=70.0, patch_names=["wall", "inlet", "outlet"])
    resp = _resp(pm)
    FQ.attach_quality_fields(resp, pm, non_ortho_limit=70.0)
    after = resp["quality_fields"]
    for name, row in before["patches"].items():
        for key, val in row.items():
            assert after["patches"][name][key] == val, (name, key)
    # today's metrics - which the viewer, the chat's place index and the result read as checks - are exactly as before
    assert after["metrics"] == before["metrics"]
    assert after["hotspots"] == before["hotspots"]
    assert set(after[SX.WS_METRICS]) <= set(SX.NEW_FACE_METRICS)
    # ...and the workspace serves the contract's shape: every metric with its family, the new ones without a limit
    served = SX.for_workspace(resp)["quality_fields"]
    assert SX.WS_METRICS not in served and SX.WS_METRICS in resp["quality_fields"]       # the stored copy unchanged
    for m, md in before["metrics"].items():
        got = dict(served["metrics"][m])
        assert got.pop("family") == "shape" and got == md
    new = set(served["metrics"]) - set(before["metrics"])
    assert new and new <= set(SX.NEW_FACE_METRICS)
    for m in new:
        assert served["metrics"][m]["family"] == "size"
        assert "limit" not in served["metrics"][m]


def test_a_flow_mesh_carries_one_value_per_drawn_face_and_its_wall_measures(tmp_path):
    pm = _case(tmp_path, visc=0.01)
    resp = _resp(pm)
    FQ.attach_quality_fields(resp, pm, non_ortho_limit=70.0)
    qf = resp["quality_fields"]
    for p in resp["patches"]:
        row = qf["patches"][p["name"]]
        assert len(_f32(row["size_b64"])) == p["face_count"] == row["count"]
        assert np.allclose(_f32(row["size_b64"]), 1.0)                 # unit faces, metres
    wall = qf["patches"]["wall"]
    h = _f32(wall["first_layer_mm_b64"])
    assert len(h) == wall["count"] and np.allclose(h, 1000.0)            # a unit cell, 1 m above each side face
    yp = _f32(wall["y_plus_est_b64"])
    assert np.allclose(yp, SX.y_plus_of_height(1.0, 0.01))               # 1 m / 0.01 m = 100 -> centre y+ 50
    assert yp[0] == pytest.approx(50.0)
    lay = _f32(wall["layers_b64"])
    assert len(lay) == wall["count"] and np.all(lay == 0)               # a cube is no layer cell
    for opening in ("inlet", "outlet"):
        assert "first_layer_mm_b64" not in qf["patches"][opening]
    assert qf[SX.WS_METRICS]["size"]["unit"] == "m"
    assert qf[SX.WS_METRICS]["y_plus_est"]["label"] == "y+ estimate"
    s = qf["summary"]
    assert s["size_min_mm"] == s["size_max_mm"] == 1000.0
    assert s["y_plus_est_max"] == pytest.approx(50.0)
    assert s["cells_across_min"] == 2.0
    assert "first_layer_mm" not in s                                     # no layer was built: no first layer


def test_a_ground_plane_is_the_domains_side_not_the_parts(tmp_path):
    """A hex core's ground is a wall in the solver's words, but no part of the CAD (a real car case read a 1,279 mm
    'distance to CAD' and a y+ estimate of 4,330 there). The run's own spec names it."""
    pm = _case(tmp_path, visc=0.01)
    spec = json.loads((tmp_path / "bodyfit_spec.json").read_text())
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps({**spec, "ground": {"name": "wall"}}))
    resp = _resp(pm)
    FQ.attach_quality_fields(resp, pm, non_ortho_limit=70.0)
    qf = resp["quality_fields"]
    for key in ("first_layer_mm_b64", "y_plus_est_b64", "layers_b64", "cad_gap_mm_b64"):
        assert key not in qf["patches"]["wall"]
    assert "size_b64" in qf["patches"]["wall"]
    assert "y_plus_est_max" not in qf["summary"] and "cad_gap_max_mm" not in qf["summary"]
    surf = {"patches": [{"name": "ground", "type": "wall"}, {"name": "car", "type": "wall"}]}
    assert SX.regions_of(surf) == [{"name": "car", "kind": "part", "patches": ["car"]}]


def test_no_viscous_length_held_means_no_y_plus_estimate(tmp_path):
    pm = _case(tmp_path, visc=None)
    resp = _resp(pm)
    FQ.attach_quality_fields(resp, pm, non_ortho_limit=70.0)
    qf = resp["quality_fields"]
    assert "y_plus_est" not in qf[SX.WS_METRICS] and "y_plus_est" not in qf["metrics"]
    assert "y_plus_est_b64" not in qf["patches"]["wall"]
    assert "y_plus_est_max" not in qf["summary"]


def test_a_failing_measure_never_costs_the_heatmap(tmp_path, monkeypatch):
    pm = _case(tmp_path)
    resp = _resp(pm)

    def boom(*_a, **_k):
        raise RuntimeError("bad")
    monkeypatch.setattr(SX, "first_cells", boom)
    FQ.attach_quality_fields(resp, pm, non_ortho_limit=70.0)
    qf = resp["quality_fields"]
    assert "non_ortho_b64" in qf["patches"]["wall"]
    assert SX.for_workspace(resp)["quality_fields"]["metrics"]["non_ortho"]["family"] == "shape"


# ------------------------------------------------------------------------------------------------- an FEA mesh ----
def _box_mesh(n: int = 6, size: float = 0.02):
    """A box's surface as read_msh's by-face form (metres): one patch per side, triangles."""
    pts, patches = [], []
    g = np.linspace(0, size, n + 1)
    for axis in range(3):
        for side in (0.0, size):
            base = len(pts)
            for a in g:
                for b in g:
                    p = [0.0, 0.0, 0.0]
                    p[axis], p[(axis + 1) % 3], p[(axis + 2) % 3] = side, a, b
                    pts.append(p)
            tris = []
            for i in range(n):
                for j in range(n):
                    k = base + i * (n + 1) + j
                    tris += [[k, k + n + 1, k + 1], [k + 1, k + n + 1, k + n + 2]]
            patches.append((f"Face_{len(patches) + 1}", tris))
    return {"points": np.asarray(pts), "patches": patches}


def test_an_fea_solid_gets_its_size_metadata_and_a_cad_distance_on_every_face(tmp_path):
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepTools import BRepTools
    assert BRepTools.Write_s(BRepPrimAPI_MakeBox(0.02, 0.02, 0.02).Shape(), str(tmp_path / "geometry.brep"))
    mesh = _box_mesh()
    fields = {"metrics": {"scaled_jacobian": {"label": "scaled Jacobian", "limit": 0.1, "low": True}},
              "patches": {}}
    for name, tris in mesh["patches"]:
        fields["patches"][name] = {"count": len(tris), "size_b64": SX.b64f32(np.full(len(tris), 0.004)),
                                   "scaled_jacobian_b64": SX.b64f32(np.full(len(tris), 0.8))}
    before = copy.deepcopy(fields["patches"])
    SX.fea(fields, mesh, tmp_path, shell=False, unit="m", element_sizes=np.array([0.003, 0.004, 0.005]))
    for name, row in before.items():
        for k, v in row.items():
            assert fields["patches"][name][k] == v
    assert fields["metrics"] == {"scaled_jacobian": {"label": "scaled Jacobian", "limit": 0.1, "low": True}}
    assert fields[SX.WS_METRICS]["size"] == {"label": "cell size", "unit": "m", "family": "size",
                                             "min": pytest.approx(0.004), "max": pytest.approx(0.004), "n_faces": 432}
    served = SX.for_workspace({"quality_fields": fields})["quality_fields"]["metrics"]
    assert served["scaled_jacobian"]["family"] == "shape" and served["cad_gap_mm"]["family"] == "size"
    for name, tris in mesh["patches"]:
        gap = _f32(fields["patches"][name]["cad_gap_mm_b64"])
        assert len(gap) == len(tris) and np.all(gap < 1e-3)              # a flat box mesh lies on its CAD
    assert fields["summary"]["size_median_mm"] == 4.0
    assert fields["summary"]["size_min_mm"] == 3.0 and fields["summary"]["size_max_mm"] == 5.0
    assert fields["summary"]["cad_gap_max_mm"] < 1e-3


def test_a_thinned_fea_view_carries_the_cad_distance_by_its_worst():
    from meshpipeline.engines.fea_view_quality import remap
    mesh = _box_mesh(n=2)
    fields = {"metrics": {"scaled_jacobian": {"label": "sj", "limit": 0.1, "low": True}},
              SX.WS_METRICS: {"cad_gap_mm": {"label": "distance to CAD", "unit": "mm", "family": "size"}},
              "patches": {n: {"count": len(t), "scaled_jacobian_b64": SX.b64f32(np.full(len(t), 0.7)),
                              "cad_gap_mm_b64": SX.b64f32(np.arange(len(t), dtype=float))}
                          for n, t in mesh["patches"]}}
    shown = {"points": mesh["points"], "patches": [(n, t[:1]) for n, t in mesh["patches"]]}
    got = remap(fields, mesh, shown)
    assert got["metrics"] == fields["metrics"]
    for n, t in mesh["patches"]:
        assert _f32(got["patches"][n]["cad_gap_mm_b64"])[0] == len(t) - 1         # the worst near the drawn face
        assert np.allclose(_f32(got["patches"][n]["scaled_jacobian_b64"]), 0.7)


def test_a_shell_gets_sizes_and_no_cad_distance(tmp_path):
    mesh = _box_mesh(n=2)
    fields = {"metrics": {"warp": {"label": "warp", "limit": 10.0}},
              "patches": {name: {"count": len(t)} for name, t in mesh["patches"]}}
    SX.fea(fields, mesh, tmp_path, shell=True, unit="m")
    assert "cad_gap_mm" not in fields[SX.WS_METRICS] and set(fields["metrics"]) == {"warp"}
    row = fields["patches"]["Face_1"]
    edge = 0.01 * (2 + math.sqrt(2)) / 3                                  # a right triangle of 10 mm legs
    assert np.allclose(_f32(row["size_b64"]), edge, rtol=1e-6)
    assert fields["summary"]["size_min_mm"] == pytest.approx(edge * 1000, rel=1e-3)


# ------------------------------------------------------------------------------------------------- regions ----
def test_regions_group_the_openings_the_walls_and_the_zones_only_of_drawn_patches():
    surf = {"patches": [{"name": "inlet", "type": "inlet"}, {"name": "outlet", "type": "outlet"},
                        {"name": "wing", "type": "wall"}, {"name": "box", "type": "farfield"},
                        {"name": "skin", "type": "wall", "encloses_domain": True}],
            "parts": [{"kind": "region", "label": "Air", "metadata": {"patches": ["wing", "inlet", "gone"]}}]}
    got = SX.regions_of(surf)
    assert {"name": "inlet", "kind": "opening", "patches": ["inlet"]} in got
    assert {"name": "wing", "kind": "part", "patches": ["wing"]} in got
    assert {"name": "Air", "kind": "zone", "patches": ["wing", "inlet"]} in got
    assert not [r for r in got if r["name"] in ("box", "skin")]
    assert SX.regions_of({}) == []


def test_an_fea_solids_untyped_faces_are_one_part():
    surf = {"patches": [{"name": "Face_1", "type": ""}, {"name": "Face_2"}],
            "parts": [{"kind": "named_faces", "label": "fixed", "metadata": {"patches": ["Face_2"]}}]}
    got = SX.regions_of(surf)
    assert got[0] == {"name": "part", "kind": "part", "patches": ["Face_1", "Face_2"]}
    assert {"name": "fixed", "kind": "named_faces", "patches": ["Face_2"]} in got


def test_a_tiny_part_is_still_drawn_never_at_opencascades_confusion(tmp_path, monkeypatch):
    """A 2 mm cylinder with 0.01 mm cells asks a 0.05 µm chord: OpenCASCADE refuses chords at 1e-7 m and under."""
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    assert BRepTools.Write_s(BRepPrimAPI_MakeCylinder(0.001, 0.002).Shape(), str(tmp_path / "geometry.brep"))
    asked: list[float] = []
    real = SX._drawn_solid
    monkeypatch.setattr(SX, "_drawn_solid", lambda p, d: asked.append(d) or real(p, d))
    th = np.linspace(0, 2 * np.pi, 60, endpoint=False)
    c = np.c_[0.00099 * np.cos(th), 0.00099 * np.sin(th), np.full(60, 0.001)]
    got, info = SX.cad_gaps(c, tmp_path, flow="", cell_m=1e-5)
    assert min(asked) >= SX.GAP_FLOOR_M
    assert info["against"] == "the CAD solid"
    assert np.allclose(got, 0.01, atol=0.002)


def test_summary_facts_take_only_numbers_that_were_measured():
    surf = {"quality_fields": {"summary": {"size_min_mm": 0.4, "y_plus_est_max": float("nan"), "other": 3}}}
    assert SX.summary_facts(surf) == {"size_min_mm": 0.4}
    assert SX.summary_facts(None) == {}
