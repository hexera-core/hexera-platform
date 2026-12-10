"""VER-mark7..mark12: a size on a picked face on the body-fitted engine (mark_sizing), and the asks met on the built
flow mesh at a mark (mark_rework): the cells at the mark only, kept only when better and still valid, one row per mark."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.application import mark_results as MRS
from meshpipeline.contracts import user_notes as UN
from meshpipeline.engines import mark_rework as MRW
from meshpipeline.engines.bodyfit import mark_sizing as MKS


def _grid(x0):
    xs, ys = np.linspace(x0, x0 + 10, 11), np.linspace(0, 10, 11)
    P = np.array([[x, y, 0.0] for y in ys for x in xs])
    T = []
    for j in range(10):
        for i in range(10):
            a = j * 11 + i
            T += [[a, a + 1, a + 12], [a, a + 12, a + 11]]
    return P, np.array(T)


def _dense(x0):
    g = np.mgrid[x0:x0 + 10:0.1, 0:10:0.1].reshape(2, -1).T
    return np.c_[g, np.zeros(len(g))] / 1000.0


def _two_faces():
    P1, T1 = _grid(0)
    P2, T2 = _grid(10)
    X = np.vstack([np.zeros((1, 3)), P1, P2])
    return X, {1: T1 + 1, 2: T2 + 1 + len(P1)}


def test_the_picked_face_is_found_by_where_it_lies_and_its_neighbour_is_not():
    X, per = _two_faces()
    got = MKS.match([{"id": "r1", "what": "finer", "factor": 0.5, "pts_m": _dense(0).tolist()}], per, X, 1.0)
    assert got[0]["surfaces"] == [1]
    assert got[0]["before_mm"] > 0 and got[0]["target_mm"] == 0.5 * got[0]["before_mm"]
    assert got[0]["kind"] == "finer"


def test_finer_grows_back_and_coarser_grows_from_the_rim():
    X, per = _two_faces()
    got = MKS.match([{"id": "a", "what": "finer", "factor": 0.5, "pts_m": _dense(0).tolist()},
                     {"id": "b", "what": "coarser", "factor": 2.0, "pts_m": _dense(10.05).tolist()}], per, X, 1.0)
    s = MKS.Sizer(got, 0.3)
    t_fine = got[0]["target_mm"]
    assert abs(s(2, 1, 5, 5, 0, 1.0) - t_fine) < 1e-9            # on the finer face: the target
    assert s(2, 3, 40, 5, 0, 1.0) == 1.0                         # far away: the engine's own size
    assert s(2, 3, 25, 5, 0, 1.0) == 1.0                         # a face beside the coarser one: untouched
    inside = s(2, 2, 15, 5, 0, 1.0)
    assert inside > 1.0 and inside <= got[1]["target_mm"] + 1e-9    # inside the coarser face: coarser
    assert s(2, 2, 10.0, 5, 0, 1.0) < 1.0                        # the shared edge: the finer side wins, graded


def test_no_place_on_the_wall_sizes_nothing():
    X, per = _two_faces()
    got = MKS.match([{"id": "x", "what": "finer", "factor": 0.5, "pts_m": (_dense(0) + 1.0).tolist()}], per, X, 1.0)
    assert got[0]["surfaces"] == [] and not MKS.Sizer(got, 0.3).active


def _box(case: Path, n=4):
    from tests.unit.engines.test_cfd_requirements import _box_mesh
    _box_mesh(case, n=n)
    internal, outer = 3 * n * n * (n - 1), 6 * n * n
    (case / "constant" / "polyMesh" / "boundary").write_text(
        "FoamFile\n{ version 2.0; format ascii; class polyBoundaryMesh; object boundary; }\n"
        f"1\n(\n    walls\n    {{\n        type wall;\n        nFaces {outer};\n        startFace {internal};\n    }}\n)\n")


def _note(kind, centre, radius, **ask):
    return UN.make("words", source=UN.SOURCE_CONSOLE, change_of="p",
                   mark={"ordinal": 1, "center_m": centre, "radius_m": radius, "ask": {"kind": kind, **ask}})


def test_the_asks_are_kept_for_the_step_after_the_mesher(tmp_path):
    got = MRW.write_asks(tmp_path, [_note("quality", [0, 0, 0], 0.5, metric="skewness"),
                                    UN.make("no mark", source=UN.SOURCE_CHAT)])
    assert len(got) == 1 and MRW.read_asks(tmp_path)[0]["ask"]["metric"] == "skewness"
    assert MRW.write_asks(tmp_path, []) == [] and not (tmp_path / MRW.FILE).exists()


def test_the_cells_at_a_mark_are_its_ring(tmp_path):
    _box(tmp_path)
    from meshpipeline.engines import cfd_cell_measures as CM
    m = CM.read(tmp_path)
    vol, cc = CM.volumes_and_centres(m)
    sel = MRW.region(tmp_path, {"center_m": [0.5, 0.5, 0.5], "radius_m": 0.8}, m, cc, np.cbrt(np.abs(vol)))
    assert sel.sum() == 1 and sel[0]


def test_a_look_within_every_limit_changes_nothing_and_says_the_numbers(tmp_path):
    _box(tmp_path)
    MRW.write_asks(tmp_path, [_note("look", [1.5, 1.5, 1.5], 1.2)])
    rows = MRW.rework(tmp_path, bashrc=str(tmp_path / "no-openfoam-here"))
    assert rows[0]["status"] == "done" and "within every limit" in rows[0]["said"]   # measuring needs no OpenFOAM
    assert rows[0]["measured"]
    assert MRW.rework(tmp_path, bashrc=str(tmp_path / "x")) == rows      # once: a second call reads the record


def test_a_quality_ask_with_no_openfoam_is_not_done_but_measured(tmp_path):
    _box(tmp_path)
    MRW.write_asks(tmp_path, [_note("quality", [1.5, 1.5, 1.5], 1.2, metric="skewness")])
    rows = MRW.rework(tmp_path, bashrc=str(tmp_path / "no-openfoam-here"))
    assert rows[0]["status"] == "not_done" and "kept as it was" in rows[0]["said"]
    assert rows[0]["measured"] and rows[0]["measured"][0]["before"] == rows[0]["measured"][0]["after"]


def test_one_marks_failure_leaves_the_others_running(tmp_path, monkeypatch):
    _box(tmp_path)
    MRW.write_asks(tmp_path, [_note("quality", [1.5, 1.5, 1.5], 1.2, metric="skewness"),
                              {**_note("look", [1.5, 1.5, 1.5], 1.2)}])
    real = tmp_path / "bashrc"
    real.write_text("")

    def boom(*_a, **_k):
        raise RuntimeError("stub")
    monkeypatch.setattr(MRW, "_improve", boom)
    rows = MRW.rework(tmp_path, bashrc=str(real))
    assert [r["status"] for r in rows] == ["not_done", "done"]
    assert all(r["said"] for r in rows) and "RuntimeError" not in rows[0]["said"]
    assert rows[0]["error"] == "RuntimeError"


def test_only_points_inside_the_mark_may_move_and_written_points_read_back_exactly(tmp_path):
    _box(tmp_path)
    from meshpipeline.engines import cfd_cell_measures as CM
    m = CM.read(tmp_path)
    _vol, cc = CM.volumes_and_centres(m)
    sel = np.all((cc > 1.0) & (cc < 3.0), axis=1)            # the middle 2 x 2 x 2 cells
    held = MRW.held_points(m, sel)
    free = np.flatnonzero(~held)
    assert len(free) == 1 and np.allclose(m["points"][free[0]], [2, 2, 2])
    pts = np.asarray(m["points"], float) + 1e-3 / 3
    MRW._write_points(tmp_path, pts)
    assert np.array_equal(CM.read(tmp_path)["points"], pts)


def test_the_smoothing_runs_on_a_small_mesh_of_the_mark_and_its_ring(tmp_path):
    _box(tmp_path / "whole", n=5)
    from meshpipeline.engines import cfd_cell_measures as CM
    m = CM.read(tmp_path / "whole")
    vol, cc = CM.volumes_and_centres(m)
    sel = np.all(np.abs(cc - 2.5) < 0.6, axis=1)                 # the centre cell
    ring = MRW._ring(m, sel)
    assert sel.sum() == 1 and ring.sum() == 26                     # every cell touching it, corners included
    keep = sel | ring
    pmap, held = MRW._submesh(m, keep, ring[keep], tmp_path / "sub")
    s = CM.read(tmp_path / "sub")
    assert s["n_cells"] == 27 and len(pmap) == len(s["points"]) == 64
    v2, _c2 = CM.volumes_and_centres(s)
    assert np.all(v2 > 0) and np.isclose(v2.sum(), vol[keep].sum())   # every cell the right way out
    assert np.array_equal(s["points"], m["points"][pmap]) and held.sum() == 26
    nei = s["neighbour"]
    assert np.all(s["owner"][: len(nei)] < nei)                    # upper-triangular, as OpenFOAM reads it


def test_the_smoothing_betters_a_bent_spot_and_moves_only_its_free_points(tmp_path):
    _box(tmp_path, n=4)
    from meshpipeline.engines import cfd_cell_measures as CM
    m = CM.read(tmp_path)
    P = np.asarray(m["points"], float).copy()
    mid = int(np.flatnonzero(np.all(np.isclose(P, [2, 2, 2]), axis=1))[0])
    P[mid] = [2.6, 2.45, 2.3]                                     # one inner point pulled off: skewed cells round it
    m = {**m, "points": P}
    _v, cc = CM.volumes_and_centres(m)
    sel = np.all((cc > 1.0) & (cc < 3.0), axis=1)
    held = MRW.held_points(m, sel)
    before = MRW._stats(CM._measure(m), sel)
    got = MRW.smooth(m, sel, ~held, "skewness")
    assert got is not None and np.array_equal(got[held], P[held])  # every held point exactly where it was
    after = MRW._stats(CM._measure({**m, "points": got}), sel)
    assert after["skewness"]["worst"] < 0.5 * before["skewness"]["worst"]
    assert MRW.smooth(m, sel, ~held, "skewness") is not None and np.array_equal(
        MRW.smooth(m, sel, ~held, "skewness"), got)               # the same mesh gives the same points
    assert MRW.smooth({**m, "points": got}, sel, np.zeros(len(P), bool), "skewness") is None   # nothing free


def test_limits_and_better_are_judged_both_ways():
    st = {"skewness": {"worst": 5.0, "p95": 1.0}, "determinant": {"worst": 0.0001, "p95": 0.5}}
    assert set(MRW._past(st)) == {"skewness", "determinant"}
    assert MRW._better({"skewness": {"worst": 5.0, "p95": 1.0}}, {"skewness": {"worst": 3.0, "p95": 1.0}}, "skewness")
    assert not MRW._better({"skewness": {"worst": 3.0, "p95": 1.0}}, {"skewness": {"worst": 3.5, "p95": 0.5}},
                           "skewness")
    assert MRW._better({"determinant": {"worst": 0.1, "p95": 0.5}}, {"determinant": {"worst": 0.2, "p95": 0.5}},
                       "determinant")


def test_the_result_has_one_row_per_mark_of_this_change(tmp_path):
    old = UN.make("finer", source=UN.SOURCE_CONSOLE, change_of="first",
                  mark={"ordinal": 1, "center_m": [0, 0, 0], "radius_m": 0.1, "ask": {"kind": "finer"}})
    now = [UN.make("coarser here", source=UN.SOURCE_CONSOLE, change_of="second", faces=[{"id": "Face_2",
                                                                                         "label": "Face 2"}],
                   mark={"ordinal": 1, "center_m": [0, 0, 0], "radius_m": 0.1, "ask": {"kind": "coarser"}}),
           UN.make("fix the skewness here", source=UN.SOURCE_CONSOLE, change_of="second",
                   mark={"ordinal": 2, "center_m": [1, 0, 0], "radius_m": 0.1,
                         "ask": {"kind": "quality", "metric": "skewness"}})]
    (tmp_path / MRW.RESULTS).write_text(json.dumps([
        {"ordinal": 2, "kind": "quality", "status": "done", "said": "skewness at the mark: worst 5 -> 3",
         "measured": [{"what": "worst skewness", "before": 5, "after": 3, "unit": ""}]}]))
    rows = MRS.rows({"user_notes": UN.clean([old, *now]), "openfoam_workspace": str(tmp_path)},
                    remarks=["You asked for coarser elements at Face 2: the last mesh had about 2 mm there; this one "
                             "has about 4 mm."])
    assert [r["ordinal"] for r in rows] == [1, 2]
    assert rows[0]["status"] == "done" and "coarser elements at Face 2" in rows[0]["said"]
    assert rows[1]["status"] == "done" and rows[1]["measured"][0]["after"] == 3
    assert rows[1]["asked"]["metric"] == "skewness"


def test_a_spot_is_found_on_a_wall_face_wider_than_the_picked_one():
    # the internal route's wall: ONE gmsh face over both CAD faces - the picked face covers half of it, and its points
    # are sparse (2 mm apart on a 1 mm wall mesh): the spot is still found, and only the triangles in its ball are sized
    P1, T1 = _grid(0)
    P2, T2 = _grid(10)
    X = np.vstack([np.zeros((1, 3)), P1, P2])
    per = {7: np.vstack([T1 + 1, T2 + 1 + len(P1)])}
    g = np.mgrid[0:10.01:2.0, 0:10.01:2.0].reshape(2, -1).T
    sparse = np.c_[g, np.zeros(len(g))] / 1000.0
    mark = {"id": "s", "what": "finer", "factor": 0.5, "pts_m": sparse.tolist(), "spot_m": [0.005, 0.005, 0.0, 0.003]}
    assert MKS.match([{**mark, "spot_m": None}], per, X, 1.0)[0]["surfaces"] == []     # as a face: not found
    got = MKS.match([mark], per, X, 1.0)[0]
    assert got["surfaces"] == [7] and got["kind"] == "finer"
    assert np.all(np.linalg.norm(got["pts_mm"] - [5, 5, 0], axis=1) <= 3.0 + 1.5)        # the ball (and its cells)
    s = MKS.Sizer([got], 0.3)
    assert s(2, 7, 5, 5, 0, 1.0) < 0.6 and s(2, 7, 15, 5, 0, 1.0) == 1.0                  # finer there, not on the rest


def test_the_internal_wall_stages_record_gives_the_cells_a_spot_had(tmp_path):
    (tmp_path / "bodyfit_isurface.json").write_text(json.dumps(
        {"marks_found": [{"id": "r1", "surfaces": [3], "before_mm": 32.0, "target_mm": 16.0}]}))
    got = MRW._stage_before(tmp_path, "r1")
    assert got["before_mm"] == 32.0 and got["target_mm"] == 16.0
    assert MRW._stage_before(tmp_path, "r2") == {}


def test_a_coarser_spot_at_a_rim_is_coarser_and_the_far_wall_stays():
    # the bent pipe's inlet, 10 Dec: a coarser spot centred on the pipe's rim came back FINER - the wall's triangles
    # were held to the rim curve's old sizes. The curves in the ball are made coarser with it
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addCylinder(0, 0, 0, 400, 0, 0, 230)
        gmsh.model.occ.synchronize()
        side = [s for _d, s in gmsh.model.getEntities(2) if gmsh.model.getType(2, s) == "Cylinder"]
        gmsh.option.setNumber("Mesh.MeshSizeMax", 35)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 40)
        gmsh.model.mesh.generate(2)
        per, X = MKS.triangles_of(gmsh, side), MKS.nodes(gmsh)
        cen = X[per[side[0]]].mean(axis=1)
        spec = {"marks": [{"id": "r1", "what": "coarser", "factor": 2.0, "pts_m": (cen[::3] / 1000.0).tolist(),
                           "spot_m": [0.0, -0.23, 0.0, 0.158]}]}
        MKS.ACTIVE[0] = None
        assert MKS.apply(gmsh, spec, per, 35.0, {}, surfaces=set(side))
        gmsh.model.mesh.clear()
        gmsh.model.mesh.generate(2)
        X2, T2 = MKS.nodes(gmsh), MKS.triangles_of(gmsh, side)[side[0]]
    finally:
        MKS.ACTIVE[0] = None
        gmsh.finalize()

    def zone(P, T, lo, hi):
        d = np.linalg.norm(P[T].mean(axis=1) - [0, -230, 0], axis=1)
        e = np.linalg.norm(P[T[:, 0]] - P[T[:, 1]], axis=1)
        return float(np.median(e[(d >= lo) & (d < hi)]))
    T1 = per[side[0]]
    assert zone(X2, T2, 0, 50) > 1.4 * zone(X, T1, 0, 50)                         # coarser at the spot
    assert zone(X2, T2, 250, 1e9) < 1.1 * zone(X, T1, 250, 1e9)                   # the far wall as it was
