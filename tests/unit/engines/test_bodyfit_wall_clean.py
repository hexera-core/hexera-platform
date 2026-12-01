# Responsibility: Verify the wall cleanup (engines/bodyfit/wall_clean.py): a narrow chamfer strip's needles collapsed so no wall pair stays past 70 degrees and the wall stays closed and uncrossed, a cap pair flipped to its other diagonal, a sharp pair flipped only where the wall barely moves, fixed nodes never moved, sharp corners kept, the same wall given twice cleaned the same.
# Boundaries: gmsh in process for one small synthetic body's 2D mesh; numpy otherwise; no mesher past the wall.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import wall_clean as WC
from meshpipeline.engines.bodyfit.bodyfit_mesh import fold_edges, wall_crossings


def _open_edges(T):
    e = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    _u, c = np.unique(e, axis=0, return_counts=True)
    return int((c != 2).sum())


def _chamfered_box(width: float):
    """A 100 mm box with one edge chamfered `width` mm, its wall meshed as the wall stage does (20 mm cells)."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        b = occ.addBox(0, 0, 0, 100, 100, 100)
        occ.synchronize()

        def mid(t):
            bb = gmsh.model.getBoundingBox(1, t)
            return 0.5 * (np.array(bb[:3]) + np.array(bb[3:]))
        e = [t for _, t in gmsh.model.getEntities(1) if np.allclose(mid(t)[:2], [100, 100])][0]
        occ.chamfer([b], [e], [gmsh.model.getEntities(2)[0][1]], [width])
        occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 20.0)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.1)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 24)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.model.mesh.generate(2)
        tags, xyz, _p = gmsh.model.mesh.getNodes()
        X = np.zeros((int(tags.max()) + 1, 3))
        X[tags.astype(np.int64)] = xyz.reshape(-1, 3)
        T = np.vstack([np.asarray(gmsh.model.mesh.getElementsByType(2, s)[1], np.int64).reshape(-1, 3)
                       for _, s in gmsh.model.getEntities(2)])
    finally:
        gmsh.finalize()
    return X, T


def test_a_narrow_chamfer_strip_is_collapsed_and_its_wall_pairs_come_square():
    X, T = _chamfered_box(0.5)
    assert (WC.pair_angles(X, T) > 70).sum() > 0                     # the strip's thin triangles, one across
    rec: dict = {}
    T2 = WC.clean(X, T, 20.0, rec=rec)
    # the wall's shape moved by no more than the chamfer's leg (0.5 mm) - well under a tenth of the cell
    assert rec["wall_thin_collapsed"] > 0 and 0 < rec["wall_clean_off_max"] <= 0.5 + 1e-6
    assert (WC.pair_angles(X, T2) > 70).sum() == 0
    assert _open_edges(T2) == 0 and not len(wall_crossings(X, T2)) and not len(fold_edges(X, T2))
    # the same wall cleaned again: the same triangles (repeatable)
    assert np.array_equal(WC.clean(X, T, 20.0), T2)


def test_a_strip_whose_collapse_would_move_the_wall_past_a_tenth_of_the_cell_is_left_alone():
    X, T = _chamfered_box(8.0)                                        # 8 mm chamfer: 5.7 mm deep, the cell 20 mm
    rec: dict = {}
    WC.collapse_thin(X, T, 20.0, rec=rec)
    assert rec["wall_thin_collapsed"] == 0


def test_a_flat_cap_pair_is_flipped_to_its_other_diagonal():
    # a square split along a nearly degenerate diagonal: (0,0)-(1,0)-(0.5,0.02) is a cap
    X = np.array([[0, 0, 0], [1, 0, 0], [0.5, 0.02, 0], [0.5, -1, 0]], float)
    T = np.array([[0, 1, 2], [1, 0, 3]])
    rec: dict = {}
    T2 = WC.flip_pairs(X, T, 1.0, rec)
    assert rec["wall_edges_flipped"] == 1
    assert sorted(map(tuple, np.sort(T2, axis=1).tolist())) == [(0, 2, 3), (1, 2, 3)]
    # the flipped pair faces as the old one did
    n = np.cross(X[T2[:, 1]] - X[T2[:, 0]], X[T2[:, 2]] - X[T2[:, 0]])
    assert (n[:, 2] > 0).all()


def test_a_sharp_pair_flips_only_when_the_wall_barely_moves():
    X = np.array([[0, 0, 0], [1, 0, 0], [0.5, 0.02, 0], [0.5, -1, 0.5]], float)    # planes 26 degrees apart
    T = np.array([[0, 1, 2], [1, 0, 3]])
    rec: dict = {}
    # the new diagonal passes 0.01 from the old: past a tenth of a 0.05 cell, within a tenth of a 1.0 cell
    assert np.array_equal(WC.flip_pairs(X, T, 0.05, rec), T) and rec["wall_edges_flipped"] == 0
    assert not np.array_equal(WC.flip_pairs(X, T, 1.0, rec), T) and rec["wall_edges_flipped"] == 1


def test_fixed_nodes_never_move():
    X, T = _chamfered_box(0.5)
    # every node fixed: nothing can collapse
    rec: dict = {}
    T2 = WC.collapse_thin(X, T, 20.0, fixed=np.ones(len(X), bool), rec=rec)
    assert rec["wall_thin_collapsed"] == 0 and np.array_equal(T2, T)


def _stage(ws, width: float | None):
    """The wall stage (bodyfit_mesh surface) on a 0.1 m box, one edge chamfered by width mm (None: a plain box)."""
    import json

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        b = occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)
        occ.synchronize()
        if width:
            def mid(t):
                bb = gmsh.model.getBoundingBox(1, t)
                return 0.5 * (np.array(bb[:3]) + np.array(bb[3:]))
            e = [t for _, t in gmsh.model.getEntities(1) if np.allclose(mid(t)[:2], [0.1, 0.1])][0]
            occ.chamfer([b], [e], [gmsh.model.getEntities(2)[0][1]], [width / 1000.0])
            occ.synchronize()
        gmsh.write(str(ws / "body.brep"))
    finally:
        gmsh.finalize()
    (ws / "bodyfit_cad.json").write_text(json.dumps({"file": "body.brep", "to_metres": 1.0}))
    (ws / "bodyfit_spec.json").write_text(json.dumps({"wall_m": 0.02, "min_m": 0.0001, "curvature_points": 24,
                                                       "layers": 5, "estimated_cells": 100_000, "budget": 4_000_000,
                                                       "wall_area_m2": 0.06, "flow_axis": 0}))
    assert BM.main([str(ws), "surface", "2"]) == 0
    rec = json.loads((ws / "bodyfit_surface.json").read_text())
    return rec, BM._read_wall(ws)


def test_the_wall_stage_writes_the_mended_wall(tmp_path):
    rec, (V, T) = _stage(tmp_path, 0.5)
    c = rec["wall_clean"]
    assert c["wall_thin_collapsed"] > 0 and "undone" not in c
    assert c["wall_pairs_past_70"][0] > 0 and c["wall_pairs_past_70"][1] == 0
    assert rec["triangles"] == len(T) < rec["triangles_meshed"]
    assert (WC.pair_angles(V, T) > 70).sum() == 0 and _open_edges(T) == 0


def test_a_wall_with_nothing_to_mend_is_written_as_gmsh_meshed_it(tmp_path):
    rec, (_V, T) = _stage(tmp_path, None)
    assert "wall_clean" not in rec and rec["triangles"] == len(T)


def test_a_mended_wall_that_crosses_itself_is_mended_again_round_the_crossing_or_kept_as_meshed(monkeypatch):
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    X, T = _chamfered_box(0.5)
    spec = {"wall_m": 0.02}
    calls = []

    def crossing_once(X_, T_, rec=None):
        calls.append(1)
        return np.array([0]) if len(calls) == 1 else np.zeros(0, np.int64)
    monkeypatch.setattr(BM, "wall_crossings", crossing_once)
    rec: dict = {}
    Tc = BM._clean_wall(X, T, spec, rec)
    assert Tc is not None and rec["wall_clean"]["tries"] == 2 and rec["wall_clean"]["frozen_nodes"] == 3
    # always crossing: after WALL_CLEAN_TRIES the wall is kept as meshed, and the record says so
    monkeypatch.setattr(BM, "wall_crossings", lambda X_, T_, rec=None: np.array([0]))
    rec = {}
    assert BM._clean_wall(X, T, spec, rec) is None
    assert rec["wall_clean"]["tries"] == BM.WALL_CLEAN_TRIES and "kept as meshed" in rec["wall_clean"]["undone"]
