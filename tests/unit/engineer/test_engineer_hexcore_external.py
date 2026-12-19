# Responsibility: The hex core's external-flow settings the engineer can command: the far-field box (each side, in mm or body lengths, the far cells, its own inlet and outlet), the ground under the body, the y+ first layer, several refinement regions (box, sphere, cylinder, cone) measured in the air, layer growth per face group, and the sharp-edge / thin-edge refinement switched off.
# Boundaries: the real hex core planner on a staged synthetic wing (no meshing); pure mapping and drawing elsewhere.
# Collaborates with: meshpipeline.engineer.routes.hexcore, meshpipeline.engines.bodyfit (driver, hexcore, hexcore_block, edge_sizing), meshpipeline.engineer.mesh_facts.
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import synthetic_parts as SP  # noqa: E402
from tests.unit.engineer.test_engineer_cfd import _surface_in_metres  # noqa: E402

from meshpipeline.engineer.routes import hexcore as HC  # noqa: E402
from meshpipeline.engines.bodyfit.staging import CAD_RECORD  # noqa: E402

D = {"from": "derived", "how": "the test's own numbers"}


def _plan(tmp_path: Path, controls: list[dict], state: dict | None = None) -> tuple[dict, dict]:
    """The wing (100 mm chord along x, 200 mm span along y) planned by the hex core with these commands."""
    base = tmp_path / "base"
    if not base.exists():
        base.mkdir()
        wing = SP.wing(tmp_path, chord=100, span=200)
        (base / "bodyfit_input.brep").write_bytes(wing.read_bytes())
        (base / CAD_RECORD).write_text(json.dumps({"file": "bodyfit_input.brep", "to_metres": 0.001}))
        _surface_in_metres(wing, base / "input.stl")
        (base / "far_field_request.json").write_text("{}")
    route = HC.HexCore(base / "bodyfit_input.brep", 1.0, base=base,
                       state=state or {"flow_topology": "external", "up_axis": "+z"})
    run = tmp_path / "run"
    if not (run / "scene" / "scene.json").exists():
        route.scene(run)
    out = run / "builds" / f"b{len(list((run / 'builds').glob('b*'))) + 1 if (run / 'builds').exists() else 1}"
    HC.write_json(out / "job.json", {"cad": route.cad, "unit_to_mm": 1.0, "out": str(out), "controls": controls,
                                     "scene": str(run / "scene" / "scene.json"), "base": str(base),
                                     "state": route.state})
    assert HC.main(["hexcore", "plan", str(out / "job.json")]) == 0
    res = json.loads((out / "result.json").read_text())
    assert res["planned"], res
    return json.loads((out / "plan.json").read_text()), {r["id"]: r for r in res["applied"]}


FLOW = {"id": "C0", "op": "flow", "direction": "+x", "sources": {"direction": D}}


def test_the_far_field_box_takes_each_side_and_the_far_cells_asked(tmp_path):
    plan, rows = _plan(tmp_path, [FLOW, {"id": "C1", "op": "domain", "unit": "mm", "upstream": 300, "downstream": 1000,
                                          "sides": 250, "top": 250, "far_cell_mm": 40, "sources": {}}])
    bmin, bmax = np.array(plan["body_min"]) * 1e3, np.array(plan["body_max"]) * 1e3
    dmin, dmax = np.array(plan["domain_min"]) * 1e3, np.array(plan["domain_max"]) * 1e3
    assert abs((bmin[0] - dmin[0]) - 300) < 1 and abs((dmax[0] - bmax[0]) - 1000) < 1
    assert min(bmin[1] - dmin[1], dmax[1] - bmax[1]) >= 249 and abs((dmax[2] - bmax[2]) - 250) < 1
    assert abs(plan["far_m"] - 0.040) < 1e-9
    assert rows["C1"]["done"] and "300 mm upstream, 1000 mm downstream" in rows["C1"]["note"]


def test_a_box_in_body_lengths_is_kept_in_the_length_along_the_flow(tmp_path):
    plan, rows = _plan(tmp_path, [FLOW, {"id": "C1", "op": "domain", "unit": "lengths", "upstream": 3, "sources": {}}])
    assert abs((plan["body_min"][0] - plan["domain_min"][0]) * 1e3 - 3 * plan["ruler_m"] * 1e3) < 1


def test_a_ground_lays_the_floor_under_the_body_and_splits_the_box_when_asked(tmp_path):
    plan, rows = _plan(tmp_path, [FLOW, {"id": "C1", "op": "ground", "up": "+z", "on": True, "sources": {"up": D}},
                                  {"id": "C2", "op": "domain", "split_box": True, "sources": {}}])
    assert plan["ground"]["axis"] == 2 and plan["ground"]["side"] == "min"
    assert abs(plan["domain_min"][2] - plan["ground"]["at_m"]) < 1e-9
    assert plan.get("inlet_name") == "inlet" and plan.get("outlet_name") == "outlet" and plan.get("box_patches")
    assert rows["C1"]["done"] and "stands on the ground" in rows["C1"]["note"]


def test_a_ground_the_flow_runs_into_is_dropped_and_said_never_fatal(tmp_path):
    plan, rows = _plan(tmp_path, [{"id": "C0", "op": "flow", "direction": "+z", "sources": {"direction": D}},
                                  {"id": "C1", "op": "ground", "up": "+z", "on": True, "sources": {"up": D}}])
    assert not plan.get("ground")
    assert not rows["C1"]["done"] and "into the ground" in rows["C1"]["note"]


def test_the_y_plus_look_uses_the_platforms_flat_plate_estimate():
    from meshpipeline.engineer.session import EngineerSession
    fake = SimpleNamespace(_look_id=lambda name, a: "L9")
    got = EngineerSession._t_look_y_plus(fake, {"y_plus": 1, "speed_m_s": 30, "length_mm": 1000, "fluid": "air"},
                                         None)
    assert got["look"] == "L9" and 0.005 < got["first_layer_mm"] < 0.05 and "flat plate" in got["how"]
    pipe = EngineerSession._t_look_y_plus(fake, {"y_plus": 30, "speed_m_s": 2, "length_mm": 50, "fluid": "water",
                                                "flow": "internal"}, None)
    assert "smooth pipe" in pipe["how"]
    assert "refused" in EngineerSession._t_look_y_plus(fake, {"y_plus": 1, "length_mm": 1000}, None)


def test_several_regions_each_refine_the_cubes_and_the_tetrahedra():
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import hexcore_block as HB
    applied: list = []
    scene = {"parts": [{"id": "P1"}], "faces": [{"id": "F1", "parts": ["P1"]}], "edges": []}
    plan = HC.plan_overrides({"wall_m": 0.002, "far_m": 0.128, "min_m": 1e-4, "layers": 0, "first_m": 0.0},
                             [{"id": "C1", "op": "size", "size_mm": 8.0, "where": [
                                 {"box": [0, 0, 0, 100, 50, 20]}, {"sphere": [50, 0, 0, 30]},
                                 {"cylinder": [0, 0, 0, 200, 0, 0, 15]}, {"point": [10, 10, 10], "radius_mm": 5}]}],
                             scene, applied)
    assert [list(r)[0] for r in plan["regions"]] == ["box", "sphere", "cylinder", "sphere"]
    assert all(abs(r["m"] - 0.008) < 1e-12 for r in plan["regions"]) and applied[0]["done"]
    spec = {**plan, "domain_min": [-1, -1, -1], "domain_max": [2, 1, 1], "growth_rate": 0.3}
    core = HX.plan_core(spec)
    assert core["region_levels"] == [4, 4, 4, 4]                           # 128 mm cubes halved 4 times: 8 mm
    text = HB.castellate_dict(spec, core)
    assert "searchableSphere" in text and "searchableCylinder" in text and text.count("engineer_region_") == 8
    gmsh = pytest.importorskip("gmsh")
    from meshpipeline.engines.bodyfit.bodyfit_mesh import region_fields
    gmsh.initialize()
    try:
        ids = region_fields(gmsh.model.mesh.field, spec, 128.0)
        assert len(ids) == 4 and gmsh.model.mesh.field.getType(ids[2]) == "Cylinder"
    finally:
        gmsh.finalize()


def test_a_region_is_measured_in_the_air_cells_when_the_route_gave_them(tmp_path):
    from meshpipeline.engineer.mesh_facts import MeshFacts
    (tmp_path / "f.json").write_text(json.dumps({"elements": 4}))
    np.savez(tmp_path / "f.npz", C=np.zeros((1, 3)), H=np.array([0.5]), O=np.array([1]),
             VC=np.array([[0, 0, 0], [5, 0, 0], [50, 0, 0], [100, 0, 0]], float), VH=np.array([1.0, 2.0, 8.0, 9.0]))
    mf = MeshFacts(tmp_path / "f.json")
    assert mf.size_of({"cylinder": [-1, 0, 0, 10, 0, 0, 2]})["median"] == 1.5
    assert mf.size_of({"box": [40, -1, -1, 110, 1, 1]})["count"] == 2


def test_each_layer_group_keeps_its_own_growth(tmp_path):
    scene = {"parts": [{"id": "P1"}], "faces": [{"id": "F1", "parts": ["P1"]}, {"id": "F2", "parts": ["P1"]}],
             "edges": []}
    applied: list = []
    plan = HC.plan_overrides({"wall_m": 0.006, "far_m": 0.2, "min_m": 1e-4, "layers": 0, "first_m": 0.0,
                              "layer_growth": 1.2},
                             [{"id": "C1", "op": "layers", "where": ["F1"], "count": 5, "first_mm": 0.1, "growth": 1.1},
                              {"id": "C2", "op": "layers", "where": ["F2"], "count": 3, "first_mm": 0.2,
                               "growth": 1.3}], scene, applied)
    assert plan["layer_growth"] == 1.3                                     # the stack holds the fastest asked
    assert [g["growth"] for g in plan["layer_groups"]] == [1.1, 1.3]
    assert all(r["done"] for r in applied) and not any("one rate" in r["note"] for r in applied)


def test_sharp_edge_and_thin_refinement_switch_off():
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    rows = [{"curve": 1, "deg": 90, "width": 0.6}]
    assert ES.switched(rows, {"sharp_edges": False}) == []
    assert ES.switched(rows, {"thin_edges": False})[0]["width"] is None
    assert ES.switched(rows, {}) == rows
    applied: list = []
    plan = HC.plan_overrides({"wall_m": 0.006, "far_m": 0.2, "min_m": 1e-4}, [
        {"id": "C1", "op": "auto_refinement", "on": False, "what": ["sharp_edges", "thin"]}],
        {"parts": [], "faces": [], "edges": []}, applied)
    assert plan["sharp_edges"] is False and plan["thin_edges"] is False and "curvature_points" not in plan
    assert applied[0]["done"] and "sharp edges, thin edges" in applied[0]["note"]


def test_a_group_growing_gentler_than_the_stack_keeps_its_own_first_layer_and_growth():
    from meshpipeline.engines.bodyfit import prism_layers as PL
    H = PL.stack_heights(0.1, 1.3, 5)                                     # the stack: the fastest group's growth
    own_top = float(PL.stack_heights(0.1, 1.1, 5)[-1])                    # the gentle group's own stack
    col = H[None, :] * (own_top / float(H[-1]))                           # scaled down to its top
    got = PL.respaced(col, np.array([0.1 / float(col[0, 1])]))[0]        # its first layer thicker than scaled
    dz = np.diff(got)
    assert abs(dz[0] - 0.1) < 1e-6 and abs(got[-1] - own_top) < 1e-6
    assert np.allclose(dz[1:] / dz[:-1], 1.1, atol=2e-3)
    thin = PL.respaced(H[None, :], np.array([0.25]))[0]                   # a thinner first layer still as before
    assert abs(np.diff(thin)[0] - 0.025) < 1e-9 and thin[-1] <= H[-1] + 1e-9


def test_a_cone_region_refines_the_cubes_and_the_tetrahedra_inside_it():
    """A cone round a nose or a jet: the command check takes [x1, y1, z1, x2, y2, z2, r1, r2]; the hex core makes it a
    region (snappyHexMesh's searchableCone for the cubes, cylinder slices for the tetrahedra); its volume, its words,
    how deep a point is in it and which cells it holds are the cone's."""
    from meshpipeline.engineer.controls import _region_problem
    from meshpipeline.engineer.mesh_facts import MeshFacts
    from meshpipeline.engineer.routes.hexcore import _depth_inside, cone_volume, region_cells
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import hexcore_block as HB

    assert _region_problem({"cone": [0, 0, 0, 100, 0, 0, 20, 0]}) == ""
    assert "a cone is" in _region_problem({"cone": [0, 0, 0, 100, 0, 0, 0, 0]})
    assert "a cone is" in _region_problem({"cone": [5, 5, 5, 5, 5, 5, 2, 1]})
    assert "a cone is" in _region_problem({"cone": [0, 0, 0, 100, 0, 0, 20]})
    applied: list = []
    scene = {"parts": [{"id": "P1"}], "faces": [{"id": "F1", "parts": ["P1"]}], "edges": []}
    plan = HC.plan_overrides({"wall_m": 0.002, "far_m": 0.128, "min_m": 1e-4, "layers": 0, "first_m": 0.0},
                             [{"id": "C1", "op": "size", "size_mm": 8.0,
                               "where": [{"cone": [0, 0, 0, 200, 0, 0, 30, 5]}]}], scene, applied)
    assert [list(r)[0] for r in plan["regions"]] == ["cone"] and applied[0]["done"]
    assert "the cone from 30 mm radius" in applied[0]["note"] and "to 5 mm" in applied[0]["note"]
    assert plan["regions"][0]["cone"] == pytest.approx([0, 0, 0, 0.2, 0, 0, 0.03, 0.005])
    # pi L (r1^2 + r1 r2 + r2^2) / 3
    assert cone_volume([0, 0, 0, 200, 0, 0, 30, 5]) == pytest.approx(3.141592653589793 * 200 * 1075 / 3)
    assert cone_volume([0, 0, 0, 10, 0, 0, 2, 2]) == pytest.approx(3.141592653589793 * 4 * 10)
    assert abs(region_cells(plan["regions"]) - cone_volume([0, 0, 0, 0.2, 0, 0, 0.03, 0.005]) / 0.008 ** 3) <= 1
    spec = {**plan, "domain_min": [-1, -1, -1], "domain_max": [2, 1, 1], "growth_rate": 0.3}
    core = HX.plan_core(spec)
    assert core["region_levels"] == [4]
    text = HB.castellate_dict(spec, core)
    assert ("type searchableCone; point1 (0 0 0); radius1 0.03; innerRadius1 0; point2 (0.2 0 0); radius2 0.005; "
            "innerRadius2 0;") in text and "engineer_region_0 { mode inside; levels ((1e15 4)); }" in text
    # depth inside (mm): on the axis at the middle the radius is 17.5; half way out it is 8.75 radially, less along
    # the slanted side's normal
    C = np.array([[100.0, 0, 0], [100.0, 8.75, 0], [100.0, 30.0, 0], [-1.0, 0, 0]])
    d = _depth_inside({"cone": [0, 0, 0, 200, 0, 0, 30, 5]}, C)
    assert d[0] == pytest.approx(17.5 * 200 / np.hypot(200, 25)) and 0 < d[1] < 8.75 and d[2] < 0 and d[3] < 0
    mf = MeshFacts.__new__(MeshFacts)
    inside = mf._inside({"cone": [0, 0, 0, 200, 0, 0, 30, 5]}, np.array([[10, 25, 0], [190, 25, 0], [100, 0, 0.]]))
    assert inside.tolist() == [True, False, True]
    gmsh = pytest.importorskip("gmsh")
    from meshpipeline.engines.bodyfit.bodyfit_mesh import CONE_SLICES, region_fields
    gmsh.initialize()
    try:
        ids = region_fields(gmsh.model.mesh.field, spec, 128.0)
        assert len(ids) == CONE_SLICES and {gmsh.model.mesh.field.getType(i) for i in ids} == {"Cylinder"}
    finally:
        gmsh.finalize()


def test_a_cube_at_the_asked_size_is_not_coarser_than_asked(tmp_path, monkeypatch):
    """The cubes are fitted to the domain: a 4 mm level builds 4.003 mm cubes. Those hold the ask (18 Dec, a 4 mm
    cone said "38.78% coarser" when every one of them was a 4.003 mm cube); an 8 mm cell inside does not."""
    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engineer.routes.hexcore import _air_cells, region_built_words

    C = np.array([[1.0 + i, 5.0, 5.0] for i in range(8)] + [[50.0, 50.0, 50.0]]) * 1e-3
    h = np.array([4.003] * 8 + [9.0]) * 1e-3
    monkeypatch.setattr(CM, "read", lambda ws: object())
    monkeypatch.setattr(CM, "volumes_and_centres", lambda mesh: (h ** 3, C))
    plan = {"wall_m": 0.002, "body_min": [0, 0, 0], "body_max": [0.001, 0.001, 0.001],
            "regions": [{"cone": [0, 0.005, 0.005, 0.01, 0.005, 0.005, 0.004, 0.004], "m": 0.004, "id": "C2"}]}
    reg = _air_cells(tmp_path, plan)[2]["regions"][0]
    assert reg["built"]["count"] == 8 and reg["over_asked_pct"] == 0 and reg["held"], reg
    assert " 0% of its 8 cells coarser than asked" in region_built_words(reg)
    plan["regions"][0]["m"] = 0.0039          # 4.003 mm cubes are 2.6% past a 3.9 mm ask: coarser
    reg = _air_cells(tmp_path, plan)[2]["regions"][0]
    assert reg["over_asked_pct"] == 100.0 and not reg["held"]
