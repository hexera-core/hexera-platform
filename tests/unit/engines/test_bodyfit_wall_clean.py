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


def _chamfered_box(width: float, labels: bool = False, size=(100.0, 100.0, 100.0)):
    """A box (mm) with one edge chamfered `width` mm (0: none), its wall meshed as the wall stage does (20 mm cells);
    with `labels`, also each triangle's CAD face."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        b = occ.addBox(0, 0, 0, *size)
        occ.synchronize()

        def mid(t):
            bb = gmsh.model.getBoundingBox(1, t)
            return 0.5 * (np.array(bb[:3]) + np.array(bb[3:]))
        if width:
            e = [t for _, t in gmsh.model.getEntities(1) if np.allclose(mid(t)[:2], size[:2])][0]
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
        per = [np.asarray(gmsh.model.mesh.getElementsByType(2, s)[1], np.int64).reshape(-1, 3)
               for _, s in gmsh.model.getEntities(2)]
        lab = np.concatenate([np.full(len(t), s) for t, (_d, s) in zip(per, gmsh.model.getEntities(2), strict=True)])
        T = np.vstack(per)
    finally:
        gmsh.finalize()
    return (X, T, lab) if labels else (X, T)


def test_a_narrow_chamfer_strip_is_collapsed_and_its_wall_pairs_come_square():
    X, T = _chamfered_box(0.5)
    assert (WC.pair_angles(X, T) > 70).sum() > 0                     # the strip's thin triangles, one across
    rec: dict = {}
    T2, _lab = WC.clean(X, T, 20.0, rec=rec)
    # the wall's shape moved by no more than the chamfer's leg (0.5 mm) - well under a tenth of the cell
    assert rec["wall_thin_collapsed"] > 0 and 0 < rec["wall_clean_off_max"] <= 0.5 + 1e-6
    # all but the strip's two ends, where its short edge lies on the box's sharp end edge (kept a line), come square
    assert (WC.pair_angles(X, T) > 70).sum() == 8 and (WC.pair_angles(X, T2) > 70).sum() == 4
    assert _open_edges(T2) == 0 and not len(wall_crossings(X, T2)) and not len(fold_edges(X, T2))
    # the same wall cleaned again: the same triangles (repeatable)
    assert np.array_equal(WC.clean(X, T, 20.0)[0], T2)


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
    T2, _lab = WC.collapse_thin(X, T, 20.0, fixed=np.ones(len(X), bool), rec=rec)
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


def test_the_wall_stage_writes_the_mended_wall(tmp_path, monkeypatch):
    # the needles to mend come from the chamfer's 0.5 mm strip meshed at the 20 mm wall cell; PLAN-cfd-10's edge sizing
    # (the strip's edges are sharp) grades the cells down to it and leaves nothing to mend - so it is off here, where
    # the mending is what is tested (test_the_edge_sizing_leaves_the_chamfer_nothing_to_mend has it on)
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    monkeypatch.setattr(ES, "edge_fields", lambda *a, **k: ([], {"rule": ES.RULE}))
    rec, (V, T) = _stage(tmp_path, 0.5)
    c = rec["wall_clean"]
    assert c["wall_thin_collapsed"] > 0 and "undone" not in c
    # the delivered record's line (ENG-14): what was mended and the largest move, in mm and in wall cells
    assert c["triangles_removed"] == 2 * c["wall_thin_collapsed"] and c["wall_cell_mm"] == pytest.approx(20.0)
    assert 0 < c["moved_max_mm"] <= WC.MOVE_SHARE * 20.0 and c["moved_max_share_of_cell"] <= WC.MOVE_SHARE
    assert c["wall_pairs_past_70"][1] < c["wall_pairs_past_70"][0]
    assert rec["triangles"] == len(T) < rec["triangles_meshed"]
    assert (WC.pair_angles(V, T) > 70).sum() == c["wall_pairs_past_70"][1] and _open_edges(T) == 0


def test_the_edge_sizing_leaves_the_chamfer_nothing_to_mend(tmp_path):
    # PLAN-cfd-10: the chamfer strip's sharp edges get cells of a sixteenth of the wall cell, graded: no needle is left
    rec, (_V, T) = _stage(tmp_path, 0.5)
    assert rec["edges"]["sized_curves"] >= 2 and rec["triangles"] == len(T)
    assert "wall_clean" not in rec or not rec["wall_clean"].get("wall_thin_collapsed")


def test_a_wall_with_nothing_to_mend_is_written_as_gmsh_meshed_it(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    # the plain box at the plan's gentle band grading (0.15) has nothing to mend; at edge_sizing.EDGE_RATE (0.3) gmsh
    # leaves 4 edges the cleaner flips (nothing collapsed, no pair past 70) - so this test holds the gentle grading
    monkeypatch.setattr(ES, "EDGE_RATE", 0.15)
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


def test_a_sharp_feature_edge_is_never_collapsed(monkeypatch):
    # a 1 mm thick box: its four 1 mm corner edges are the short edges of thin side triangles - and sharp (90 deg)
    X, T = _chamfered_box(0.0, size=(100.0, 100.0, 1.0))
    corners = [i for i in np.unique(T) if all(abs(x) < 1e-9 or abs(x - lim) < 1e-9 for x, lim in
                                                zip(X[i], (100.0, 100.0, 1.0), strict=True))]
    assert len(corners) == 8
    monkeypatch.setattr(WC, "MOVE_SHARE", 10.0)              # no shape bound: the sharp-edge rule alone
    monkeypatch.setattr(WC, "THICK_SHARE", 1e9)
    T2, _lab = WC.clean(X, T, 20.0)
    assert set(corners) <= set(np.unique(T2).tolist())       # every corner kept: the edges stay lines
    monkeypatch.setattr(WC, "SHARP_DEG", 179.0)              # without it the corners would go
    T3, _lab = WC.clean(X, T, 20.0)
    assert not set(corners) <= set(np.unique(T3).tolist())


def test_a_thin_plate_keeps_its_edge_to_a_tenth_of_its_thickness():
    X, T = _chamfered_box(0.0, size=(100.0, 100.0, 0.2))     # a 0.2 mm plate meshed in 20 mm cells
    rec: dict = {}
    WC.clean(X, T, 20.0, rec=rec)
    assert rec["wall_clean_off_max"] <= WC.THICK_SHARE * 0.2 + 1e-9


def test_no_triangle_is_moved_across_a_patch_boundary():
    # every CAD face its own patch: the chamfer strip is bounded by patch boundaries, so nothing on it moves
    X, T, lab = _chamfered_box(0.5, labels=True)
    rec: dict = {}
    T2, lab2 = WC.clean(X, T, 20.0, rec=rec, labels=lab)
    assert rec["wall_thin_collapsed"] == 0 and len(lab2) == len(T2)

    def rims(TT, LL):
        out = set()
        for v in np.unique(LL).tolist():
            Tv = TT[LL == v]
            e = np.sort(np.vstack([Tv[:, [0, 1]], Tv[:, [1, 2]], Tv[:, [2, 0]]]), axis=1)
            u, c = np.unique(e, axis=0, return_counts=True)
            out |= {(v, int(a), int(b)) for a, b in u[c == 1].tolist()}
        return out
    assert rims(T2, lab2) == rims(T, lab)                    # every patch's rim edge for edge as meshed


def test_open_rims_never_move():
    X, T = _chamfered_box(0.5)
    keep = T[np.abs(X[T][:, :, 2] - 0.0).max(axis=1) > 1e-9]   # the box less its floor face: an open rim at z = 0
    fx = WC.structure_fixed(keep, len(X))
    used = np.unique(keep)
    rim = used[np.isclose(X[used, 2], 0.0)]
    assert len(rim) and fx[rim].all() and not fx[used[X[used, 2] > 50.0]].any()


def test_the_wall_stage_gives_the_same_wall_twice_to_the_byte(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _stage(a, 0.5)
    _stage(b, 0.5)
    assert (a / "bodyfit_surface.stl").read_bytes() == (b / "bodyfit_surface.stl").read_bytes()
