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


def test_a_refit_starts_from_the_small_edges_when_the_size_floor_does_not_bind(tmp_path, monkeypatch):
    # round holes r = 2 mm: their curvature asks ~0.5 mm triangles, far above the 0.01 mm floor, so a floor raised
    # from 0.01 mm (even MAX_COARSEN times) would not change the wall; the first refit must cut it. (PLAN-cfd-901's
    # curve floor, a sixteenth of the 20 mm wall cell, would bind here first: set aside, the refit is what is tested)
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    monkeypatch.setattr(ES, "CURVE_FLOOR_DIV", 1e9)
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


def _plate_with_holes(occ):
    plate = occ.addBox(0, 0, 0, 0.3, 0.2, 0.01)
    holes = [occ.addCylinder(0.02 + 0.03 * i, 0.02 + 0.03 * j, -0.01, 0, 0, 0.03, 0.002)
             for i in range(9) for j in range(6)]
    occ.cut([(3, plate)], [(3, h) for h in holes])


def test_a_refit_that_makes_the_wall_cross_itself_is_undone(tmp_path, monkeypatch):
    _case(tmp_path, _plate_with_holes, wall_m=0.02, min_m=0.00001, estimated_cells=1_000, budget=1_000,
          wall_area_m2=0.13)
    calls: list[int] = []

    def fake(X, T, rec=None):
        # the first wall crosses nothing, the first refit's wall crosses itself, the wall handed on nothing
        calls.append(len(T))
        return np.arange(3) if len(calls) == 2 else np.zeros(0, np.int64)
    monkeypatch.setattr(BM, "wall_crossings", fake)
    assert BM.main([str(tmp_path), "surface", "2"]) == 0
    rec = json.loads((tmp_path / "bodyfit_surface.json").read_text())
    first = rec["wall_min_steps_mm"][0]
    assert rec["wall_refit_undone"]["crossing_triangles"] == 3 and rec["wall_refit_undone"]["before"] == 0
    assert rec["wall_refits"] == 0 and rec["triangles"] == first[2]          # the first wall, meshed again


def _grid(n, to3):
    """An n x n grid of the unit square, two triangles a cell, mapped to 3D by to3(u, v)."""
    u, v = np.meshgrid(np.linspace(0, 1, n + 1), np.linspace(0, 1, n + 1), indexing="ij")
    X = np.stack(to3(u.ravel(), v.ravel()), axis=1)
    i = (np.arange(n)[:, None] * (n + 1) + np.arange(n)[None, :]).ravel()
    T = np.vstack([np.stack([i, i + n + 1, i + 1], 1), np.stack([i + 1, i + n + 1, i + n + 2], 1)])
    return X, T


def test_the_grid_crossing_search_finds_what_the_locator_search_finds():
    from meshpipeline.engines.bodyfit import prism_layers as PL
    Xa, Ta = _grid(12, lambda u, v: (u, v, 0.0 * u))                                 # a flat sheet
    Xb, Tb = _grid(7, lambda u, v: (0.2 + 0.5 * u, 0.1 + 0.8 * v, 0.3 * u - 0.15))   # a sheet through it, leaning
    X, T = np.vstack([Xa, Xb]), np.vstack([Ta, Tb + len(Xa)])
    want = PL.crossing_triangles(X, T)
    got = BM.wall_crossings(X, T)
    assert len(want) > 0 and np.array_equal(np.sort(got), np.sort(want))
    assert len(BM.wall_crossings(Xa, Ta)) == 0                                        # one sheet crosses nothing


def _fold_at_a_corner():
    """A flat fan of six triangles round corner 0, and one more triangle on corner 0 whose far edge goes through the
    fan - a fold of the wall at one corner, touching nothing else."""
    ring = [(np.cos(a), np.sin(a), 0.0) for a in np.linspace(0, 2 * np.pi, 7)[:-1]]
    X = np.array([(0.0, 0.0, 0.0), *ring, (0.3, 0.2, -0.5), (0.3, 0.2, 0.5)])
    T = np.array([[0, 1 + i, 1 + (i + 1) % 6] for i in range(6)] + [[0, 7, 8]])
    return X, T


def test_a_fold_round_one_corner_is_a_crossing(monkeypatch):
    # LAD-cfd-tmp8: three triangles of a wrapped wall folded round one corner passed every wrap check and stopped
    # the fill on every route ("Two facets intersect"); the far edge of the odd triangle goes through the fan
    X, T = _fold_at_a_corner()
    got = BM.wall_crossings(X, T)
    from meshpipeline.engines.bodyfit import prism_layers as PL
    assert 6 in got and len(got) == 2 and np.array_equal(np.sort(got), np.sort(PL.crossing_triangles(X, T)))
    monkeypatch.setattr(BM, "WALL_SHARED_CORNER", False)
    assert len(BM.wall_crossings(X, T)) == 0                                          # the test as it was
    # the fan alone, and the fan with a triangle on its corner that leans away, cross nothing
    monkeypatch.setattr(BM, "WALL_SHARED_CORNER", True)
    assert len(BM.wall_crossings(X, T[:6])) == 0
    X2 = X.copy()
    X2[7:] = [(0.3, 0.2, 0.2), (0.3, 0.4, 0.6)]
    assert len(BM.wall_crossings(X2, T)) == 0


def test_a_closed_wall_does_not_cross_itself(tmp_path):
    _case(tmp_path, lambda occ: occ.addSphere(0, 0, 0, 0.05))
    assert BM.main([str(tmp_path), "surface", "2"]) == 0
    rec = json.loads((tmp_path / "bodyfit_surface.json").read_text())
    assert rec["crossing_triangles"] == 0


def test_a_wall_that_crosses_itself_steps_aside_with_where():
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        tag = gmsh.model.addDiscreteEntity(2)
        X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0.2, 0.2, -0.5], [0.3, 0.2, 0.5], [0.2, 0.3, 0.5]], float)
        gmsh.model.mesh.addNodes(2, tag, [1, 2, 3, 4, 5, 6], X.ravel().tolist())
        # (1,2,3) lies flat; (4,5,6) stands through it, no corner shared
        gmsh.model.mesh.addElementsByType(tag, 2, [], [1, 2, 3, 4, 5, 6])
        rec: dict = {}
        assert BM._crosses(gmsh, rec, None) and rec["crossing_triangles"] == 2
        assert "crosses itself" in rec["why"] and len(rec["crossing_at_mm"]) == 2
    finally:
        gmsh.finalize()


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


def test_a_void_sealed_inside_the_part_is_left_out_of_the_wall_and_said(tmp_path):
    # LAD-cfd-28 in the air: a block with a closed void inside (and a ball inside the void): the void's faces and the
    # ball are taken off the wall (no flow reaches them; HXT cannot fill round two regions the one wall bounds)
    def build(occ):
        block = occ.addBox(0, 0, 0, 0.3, 0.2, 0.15)
        void = occ.addBox(0.05, 0.05, 0.05, 0.2, 0.1, 0.05)
        occ.cut([(3, block)], [(3, void)])
        occ.addSphere(0.15, 0.1, 0.075, 0.01)
    _case(tmp_path, build, wall_m=0.02, min_m=0.002, wall_area_m2=0.3)
    assert BM.main([str(tmp_path), "surface", "2"]) == 0
    rec = json.loads((tmp_path / "bodyfit_surface.json").read_text())
    pk = rec["closed_pockets"]
    assert pk["rule"] == BM.RULE_POCKET and len(pk["pockets"]) == 1 and pk["faces_left_out"] == 7
    assert pk["pockets"][0]["volume_mm3"] == pytest.approx(0.2 * 0.1 * 0.05 * 1e9, rel=1e-6)
    assert pk["pockets"][0]["at_mm"] == pytest.approx([150.0, 100.0, 75.0], abs=1e-3)
    assert pk["words"].startswith("a pocket of air inside the part is closed off from the flow and was left out: "
                                  "1,000,000 mm3 at (150.0, 100.0, 75.0)")
    raw = (tmp_path / "bodyfit_surface.stl").read_bytes()
    n = int(np.frombuffer(raw[80:84], dtype="<u4")[0])
    tri = np.frombuffer(raw[84:84 + 50 * n], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))["v"]
    c = tri.astype(float).mean(axis=1)
    assert n == rec["triangles"] and ((c[:, 0] < 1e-3) | (c[:, 0] > 300 - 1e-3) | (c[:, 1] < 1e-3) | (c[:, 1] > 200 - 1e-3)
                                      | (c[:, 2] < 1e-3) | (c[:, 2] > 150 - 1e-3)).all()   # the block's outside only


def test_a_part_without_voids_keeps_its_whole_wall(tmp_path):
    _case(tmp_path, lambda occ: occ.addBox(0, 0, 0, 0.3, 0.2, 0.15), wall_m=0.02, min_m=0.002, wall_area_m2=0.27)
    assert BM.main([str(tmp_path), "surface", "2"]) == 0
    assert "closed_pockets" not in json.loads((tmp_path / "bodyfit_surface.json").read_text())


def test_faces_lying_on_each_other_are_a_fold_whichever_way_they_face():
    # LAD-cfd-19's wall guard: two triangles on one edge, the second lying on the first (both corners on the same side
    # of the edge, in its plane). _orient turns each CAD face out of the body on its own, so the two can face the same
    # way (the rocket 00043928: 111 such edges a normals test read as none) or opposite ways - a fold either way
    X = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.3, 1.0, 0.0], [0.6, 0.4, 0.0], [0.5, -1.0, 0.0],
                  [0.5, 1.0, 0.02]])
    same_way = np.array([[0, 1, 2], [0, 1, 3]])          # the edge run the same way round: both face +z
    assert np.cross(X[1] - X[0], X[2] - X[0])[2] > 0 and np.cross(X[1] - X[0], X[3] - X[0])[2] > 0
    assert len(BM.fold_edges(X, same_way)) == 1
    assert len(BM.fold_edges(X, np.array([[0, 1, 2], [1, 0, 3]]))) == 1     # facing opposite ways
    assert BM.fold_edges(X, np.array([[0, 1, 2], [1, 0, 4]])).shape == (0, 3)   # a flat sheet across the edge
    # a sharp real edge (a thin trailing edge, about 1 degree) is not a fold
    assert BM.fold_edges(X, np.array([[0, 1, 2], [1, 0, 5]])).shape == (0, 3)


def test_the_wall_stage_starts_gmsh_on_the_determinism_thread_count(tmp_path, monkeypatch):
    # the runner hands the stage its cores ("8"), but the WALL's gmsh runs on determinism.GMSH_THREADS whatever the
    # cores - with gmsh's other loops on every core a wall re-mesh failed in one run and meshed in the next (internal
    # path, 147264); only the volume stages take the cores (determinism.fill_threads)
    from meshpipeline.engines import determinism as det
    _case(tmp_path, lambda occ: occ.addBox(0, 0, 0, 0.1, 0.1, 0.1))
    seen: list = []
    real = gmsh.option.setNumber

    def spy(name, value):
        if name == "General.NumThreads":
            seen.append(value)
        return real(name, value)
    monkeypatch.setattr(gmsh.option, "setNumber", spy)
    monkeypatch.setattr(BM, "THREADS", [0])
    assert BM.main([str(tmp_path), "surface", "8"]) == 0
    assert seen and all(int(v) == int(det.GMSH_THREADS) for v in seen)
