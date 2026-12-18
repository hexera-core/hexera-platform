# Responsibility: The hex core route answers every engineer command with a row (carried out, or the nearest real option said), sizes along chosen edges as a band, and meshes chosen faces as one (gmsh compound) without calling the joined faces bare.
# Boundaries: pure plan mapping and the mark matching on small synthetic walls; one gmsh compound on a box.
# Collaborates with: meshpipeline.engineer.routes.hexcore, meshpipeline.engines.bodyfit.mark_sizing, meshpipeline.engines.bodyfit.bodyfit_mesh.
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.engineer.routes import hexcore as HC
from meshpipeline.engines.bodyfit import mark_sizing as MKS

SCENE = {"parts": [{"id": "P1"}],
         "faces": [{"id": "F1", "parts": ["P1"]}, {"id": "F2", "parts": ["P1"]}, {"id": "F3", "parts": ["P1"]}],
         "edges": [{"id": "E1", "faces": ["F1", "F2"]}, {"id": "E2", "faces": ["F2", "F3"]}]}
PLAN = {"wall_m": 0.006, "far_m": 0.2, "min_m": 1e-4, "layers": 0, "first_m": 0.0, "layer_growth": 1.2,
        "estimated_cells": 1000}


def test_every_command_gets_a_row_and_the_nearest_real_option_is_said():
    controls = [{"id": "C1", "op": "optimise", "method": "relocate"},
                {"id": "C2", "op": "optimise", "method": "straight_midsides"},
                {"id": "C3", "op": "mesh_faces_as_one", "faces": ["F1", "F2"]},
                {"id": "C4", "op": "something_new"},
                {"id": "C5", "op": "engine", "name": "bodyfit"}]
    applied: list = []
    plan = HC.plan_overrides(dict(PLAN), controls, SCENE, applied)
    rows = {r["id"]: r for r in applied}
    assert set(rows) == {"C1", "C2", "C3", "C4"}                      # the engine choice is not a mesh setting
    assert not rows["C1"]["done"] and "own shape mend runs on every build" in rows["C1"]["note"]
    assert rows["C2"]["done"] and "linear" in rows["C2"]["note"]
    assert rows["C3"]["done"] and plan["_as_one"] == [{"id": "C3", "faces": ["F1", "F2"]}]
    assert not rows["C4"]["done"] and "no setting for something new" in rows["C4"]["note"]


def test_a_size_on_an_edge_is_a_band_along_it_marked_on_the_faces_either_side(tmp_path):
    applied: list = []
    plan = HC.plan_overrides(dict(PLAN), [{"id": "C1", "op": "size", "where": ["E1", "F3"], "size_mm": 1.0}],
                             SCENE, applied)
    assert plan["_edge_sizes"] == [{"id": "C1", "edges": ["E1"], "mm": 1.0}]
    assert plan["_face_sizes"] == [{"id": "C1", "faces": ["F3"], "mm": 1.0}]
    assert applied[0]["done"] and "band of 1 mm cells along E1" in applied[0]["note"]
    # three unit squares side by side (mm); E1 the line between F1 and F2
    X = np.array([[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0], [20, 0, 0], [20, 10, 0], [30, 0, 0], [30, 10, 0]],
                 float)
    T = np.array([[0, 1, 2], [0, 2, 3], [1, 4, 5], [1, 5, 2], [4, 6, 7], [4, 7, 5]])
    F = np.array([1, 1, 2, 2, 3, 3])
    L = np.array([[10, 0, 0], [10, 10, 0]], float)
    np.savez(tmp_path / "scene.npz", X=X, T=T, F=F, L=L, Lc=np.array([1, 1]))
    HC._write_marks(plan, tmp_path / "scene.npz", SCENE)
    marks = {m.get("edge") or m["faces"][0]: m for m in plan["marks"]}
    band = marks["E1"]
    assert band["faces"] == ["F1", "F2"] and band["mm"] == 1.0
    line = np.asarray(band["line_m"]) * 1e3
    assert np.allclose(line[:, 0], 10) and len(line) >= 50                 # the edge's points, a fifth of 1 mm apart
    assert marks["F3"]["what"] == "size" and "line_m" not in marks["F3"]


def test_a_band_mark_is_held_along_the_edge_and_a_coarser_band_leaves_the_wall():
    X = np.array([[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0], [20, 0, 0], [20, 10, 0]], float)
    per = {1: np.array([[0, 1, 2], [0, 2, 3]]), 2: np.array([[1, 4, 5], [1, 5, 2]])}
    pts = (X[np.vstack(list(per.values()))].mean(axis=1) * 1e-3).tolist()
    line = [[0.010, 0.0, 0.0], [0.010, 0.005, 0.0], [0.010, 0.010, 0.0]]
    fine = MKS.match([{"id": "C1", "what": "size", "mm": 1.0, "pts_m": pts, "line_m": line}], per, X, 6.0)[0]
    assert fine["surfaces"] == [1, 2] and fine["kind"] == "finer"
    assert np.allclose(fine["pts_mm"][:, 0], 10.0)                         # held along the edge only
    coarse = MKS.match([{"id": "C2", "what": "size", "mm": 50.0, "pts_m": pts, "line_m": line}], per, X, 6.0)[0]
    assert coarse["kind"] == "kept"                                         # never coarsens the faces either side
    assert not MKS.Sizer([coarse], 0.3).active


def test_faces_meshed_as_one_are_a_gmsh_compound_and_never_bare():
    gmsh = pytest.importorskip("gmsh")
    from meshpipeline.engines.bodyfit.bodyfit_mesh import unmeshed_faces
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 1)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
        gmsh.model.mesh.generate(2)
        per = {}
        for _d, s in gmsh.model.getEntities(2):
            et, _t, en = gmsh.model.mesh.getElements(2, s)
            per[s] = np.vstack([e.reshape(-1, 3) for e in en]).astype(np.int64)
        X = MKS.nodes(gmsh)
        # the box's thin side x=0 (1) and its top z=1 (6) touch along an edge
        tops = [s for s in per if np.allclose(X[per[s]][:, :, 2], 1.0)]
        side = [s for s in per if np.allclose(X[per[s]][:, :, 0], 0.0)]
        group = [side[0], tops[0]]
        pts = (np.vstack([X[per[s]].mean(axis=1) for s in group]) * 1e-3).tolist()
        rec: dict = {}
        MKS.JOINED.clear()
        MKS.BEFORE.clear()
        done = MKS.compound(gmsh, {"marks": [{"id": "C3", "what": MKS.AS_ONE, "pts_m": pts}]}, per, 2.0, rec)
        assert done and sorted(done[0]["surfaces"]) == sorted(group)
        gmsh.model.mesh.clear()
        gmsh.model.mesh.generate(2)
        assert unmeshed_faces(gmsh) == []                                   # the joined face holds none of its own
        assert rec["as_one"][0]["id"] == "C3"
    finally:
        MKS.JOINED.clear()
        MKS.BEFORE.clear()
        gmsh.finalize()


def test_the_built_wall_says_when_the_faces_were_not_set_as_one(tmp_path):
    (tmp_path / "bodyfit_report.json").write_text(json.dumps({"surface": {"as_one": [], "marks_found": []}}))
    applied = [{"id": "C3", "op": "mesh_faces_as_one", "done": True, "note": "F1, F2 meshed as one"}]
    HC._built_marks(tmp_path, {"marks": [{"id": "C3", "what": "as_one"}]}, applied)
    assert not applied[0]["done"] and "did not set them as one" in applied[0]["note"]


def test_the_built_size_is_said_on_the_row_and_a_miss_says_why(tmp_path):
    rep = {"surface": {"marks_found": [{"id": "C1", "surfaces": [1]}, {"id": "C2", "surfaces": [1]}],
                       "marks": [{"id": "C1", "target_mm": 1.0, "built_mm": 0.56},
                                 {"id": "C2", "target_mm": 0.3, "built_mm": 0.31}]}}
    (tmp_path / "bodyfit_report.json").write_text(json.dumps(rep))
    applied = [{"id": "C1", "op": "size", "done": True, "note": "a band of 1 mm cells along E1"},
               {"id": "C2", "op": "size", "done": True, "note": "a band of 0.3 mm cells along E3"}]
    HC._built_marks(tmp_path, {"marks": [{"id": "C1", "what": "size"}, {"id": "C2", "what": "size"}],
                               "curvature_points": 48}, applied)
    assert "built 0.56 mm there, finer than asked" in applied[0]["note"] and "48 points per circle" in applied[0]["note"]
    assert applied[1]["note"].endswith("(built 0.31 mm)")


def test_a_size_finer_than_the_engines_floor_lowers_the_walls_smallest_cell():
    spec = {MKS.PLAN_KEY: [{"what": "size", "mm": 0.3}, {"what": MKS.AS_ONE}, {"what": "size", "mm": 2.0}]}
    assert MKS.finest_mm(spec, 0.375) == 0.3
    assert MKS.finest_mm({}, 0.375) == 0.375


def test_a_band_is_measured_along_its_edge_not_over_the_whole_faces():
    # a strip of fine triangles (0.5 mm) along x=10 inside coarse ones (5 mm) on one face
    xs = np.concatenate([np.arange(0, 9.5, 5.0), np.arange(9.5, 10.6, 0.5), np.arange(15, 31, 5.0)])
    X = np.array([[x, y, 0.0] for y in (0.0, 0.5) for x in xs])
    n = len(xs)
    T = np.array([t for i in range(n - 1) for t in ([i, i + 1, n + i], [i + 1, n + i + 1, n + i])])
    line = np.array([[10.0, y, 0.0] for y in np.linspace(0, 0.5, 6)])
    m = {"id": "C1", "what": "size", "surfaces": [1], "target_mm": 0.5, "before_mm": 1.0, "kind": "finer",
         "line_m": (line * 1e-3).tolist(), "pts_mm": line}
    got = MKS.built([m], {1: T}, X)[0]["built_mm"]
    assert got <= 0.71                                                     # the strip's edges, not the 5 mm ones


def test_faces_asked_as_one_without_a_wall_report_are_never_said_as_done(tmp_path):
    applied = [{"id": "C3", "op": "mesh_faces_as_one", "done": True, "note": "F1, F2 asked to mesh as one"}]
    HC._built_marks(tmp_path, {"marks": [{"id": "C3", "what": "as_one"}]}, applied)
    assert not applied[0]["done"] and "not known" in applied[0]["note"]


def test_faces_as_one_with_fewer_than_two_on_the_part_are_not_applied():
    applied: list = []
    plan = HC.plan_overrides(dict(PLAN), [{"id": "C3", "op": "mesh_faces_as_one", "faces": ["F1", "F99"]}],
                             SCENE, applied)
    assert not applied[0]["done"] and applied[0]["note"].startswith("not applied") and not plan.get("_as_one")
