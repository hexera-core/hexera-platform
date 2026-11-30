# Responsibility: Verify the body-fitted wall surface's guards: a wall meshed again coarser in its small curved details when it would blow the plan's cells, and a wall no tetrahedral mesh can have (two faces folded flat on each other, or edges shared by more than two faces) refused in seconds with its reason.
# Boundaries: gmsh in process on synthetic bodies; no mesher past the surface stage.
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import plan as P

gmsh = pytest.importorskip("gmsh")


def _case(ws: Path, build, **spec) -> None:
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        build(gmsh.model.occ)
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "body.brep"))
    finally:
        gmsh.finalize()
    (ws / "bodyfit_cad.json").write_text(json.dumps({"file": "body.brep", "to_metres": 1.0}))
    base = {"wall_m": 0.02, "min_m": 0.0005, "curvature_points": 24, "layers": 5, "estimated_cells": 100_000,
            "budget": 4_000_000, "wall_area_m2": 0.06, "flow_axis": 0}
    (ws / "bodyfit_spec.json").write_text(json.dumps({**base, **spec}))


def test_the_measured_wall_adds_its_prisms_and_a_tetrahedron_per_extra_triangle():
    spec = {"wall_m": 0.01, "wall_area_m2": 0.433, "layers": 5, "estimated_cells": 1_000}
    planned = 0.433 / (P.TRI_AREA_PER_H2 * 0.01 ** 2)                         # 10,000 triangles
    assert BM.wall_cells(spec, round(planned)) == pytest.approx(1_000, abs=6)
    assert BM.wall_cells(spec, round(planned) + 100) == pytest.approx(1_000 + 600, abs=6)
    assert BM.wall_cells(spec, 10) == 1_000                                   # fewer than planned: the plan stands


def test_a_wall_over_the_plan_is_meshed_again_coarser_in_its_small_details(tmp_path):
    # a plate with many small round holes: the curvature asks tiny triangles round each one
    def build(occ):
        plate = occ.addBox(0, 0, 0, 0.3, 0.2, 0.01)
        holes = [occ.addCylinder(0.02 + 0.03 * i, 0.02 + 0.03 * j, -0.01, 0, 0, 0.03, 0.002)
                 for i in range(9) for j in range(6)]
        occ.cut([(3, plate)], [(3, h) for h in holes])
    _case(tmp_path, build, wall_m=0.02, min_m=0.0001, estimated_cells=1_000, budget=1_000, wall_area_m2=0.13)
    assert BM.main([str(tmp_path), "surface", "2"]) == 0
    rec = json.loads((tmp_path / "bodyfit_surface.json").read_text())
    steps = rec["wall_min_steps_mm"]
    assert rec["wall_refits"] >= 1 and steps[0][1] > steps[0][0]
    assert rec["triangles"] < steps[0][2]                                     # fewer triangles than the first wall
    assert "small curved details" in rec["wall_refit_words"]


def test_the_small_edge_is_a_low_percentile_of_the_wall_edges():
    X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0.01, 0, 0], [0, 0.01, 0]], float)
    T = np.array([[0, 1, 2]] * 18 + [[0, 3, 4]] * 2)                          # two tiny triangles in twenty
    assert BM.small_edge(X, T) < 0.02 and BM.small_edge(X, T[:18]) == pytest.approx(1.0)
    assert BM.small_edge(X, np.zeros((0, 3), np.int64)) == 0.0


def test_a_refit_starts_from_the_small_edges_when_the_size_floor_does_not_bind(tmp_path):
    # round holes r = 2 mm: their curvature asks ~0.5 mm triangles, far above the 0.01 mm floor, so a floor raised
    # from 0.01 mm (even MAX_COARSEN times) would not change the wall; the first refit must cut it
    def build(occ):
        plate = occ.addBox(0, 0, 0, 0.3, 0.2, 0.01)
        holes = [occ.addCylinder(0.02 + 0.03 * i, 0.02 + 0.03 * j, -0.01, 0, 0, 0.03, 0.002)
                 for i in range(9) for j in range(6)]
        occ.cut([(3, plate)], [(3, h) for h in holes])
    _case(tmp_path, build, wall_m=0.02, min_m=0.00001, estimated_cells=1_000, budget=1_000, wall_area_m2=0.13)
    assert BM.main([str(tmp_path), "surface", "2"]) == 0
    rec = json.loads((tmp_path / "bodyfit_surface.json").read_text())
    steps, small = rec["wall_min_steps_mm"], rec["wall_small_edges_mm"]
    assert steps[0][0] == pytest.approx(0.01) and small[0] > 10 * steps[0][0]
    assert steps[0][1] >= 2 * small[0]                                        # coarsened from the edges as meshed
    assert steps[1][2] < steps[0][2] / 2                                      # 580,950 -> 164,262 triangles (lab)


def test_a_wall_inside_the_plan_is_meshed_once(tmp_path):
    _case(tmp_path, lambda occ: occ.addBox(0, 0, 0, 0.1, 0.1, 0.1))
    assert BM.main([str(tmp_path), "surface", "2"]) == 0
    rec = json.loads((tmp_path / "bodyfit_surface.json").read_text())
    assert rec["wall_refits"] == 0 and rec["folded_edges"] == 0 and "wall_refit_words" not in rec


def test_pieces_touching_along_an_edge_step_aside_in_seconds(tmp_path):
    # two boxes sharing only one edge: that edge carries four wall triangles
    def build(occ):
        a = occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)
        b = occ.addBox(0.1, 0.1, 0, 0.1, 0.1, 0.1)
        occ.fuse([(3, a)], [(3, b)])
    _case(tmp_path, build)
    assert BM.main([str(tmp_path), "surface", "2"]) == BM.FOLDED
    rec = json.loads((tmp_path / "bodyfit_surface.json").read_text())
    assert rec["non_manifold_edges"] > 0 and "shared by more than two" in rec["why"] and rec["seconds"] < 60


def test_two_triangles_folded_flat_on_each_other_are_found():
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        tag = gmsh.model.addDiscreteEntity(2)
        X = np.array([[0, 0, 0], [1, 0, 0], [0.5, 1, 0], [0.5, 0.9, 0], [0.5, -1, 0]], float)
        gmsh.model.mesh.addNodes(2, tag, [1, 2, 3, 4, 5], X.ravel().tolist())
        # (1,2,3) and (2,1,4): one edge, the second lying back over the first; (2,1,5) opens flat (180 degrees)
        gmsh.model.mesh.addElementsByType(tag, 2, [], [1, 2, 3, 2, 1, 4])
        rec: dict = {}
        assert BM._folded(gmsh, rec, None) and rec["folded_edges"] == 1 and "lie flat on each other" in rec["why"]
        gmsh.model.mesh.clear()
        gmsh.model.mesh.addNodes(2, tag, [1, 2, 3, 4, 5], X.ravel().tolist())
        gmsh.model.mesh.addElementsByType(tag, 2, [], [1, 2, 3, 2, 1, 5])
        rec = {}
        assert not BM._folded(gmsh, rec, None) and rec["folded_edges"] == 0
    finally:
        gmsh.finalize()
