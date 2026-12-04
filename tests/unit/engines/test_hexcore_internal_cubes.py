"""INT-tmp22 (cubes inside the wide passages of an internal flow) and INT-tmp23 (a passage has room for cubes only when
it holds the stack and the band on both walls and 4 cubes across): the pure rules, the cut on synthetic octrees, the
core's dictionaries, the internal run's wiring (faked stages) and - where gmsh and OCP are installed - route iP closing
its fill on a synthetic cube core inside a straight 60 mm pipe."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import hexcore as HX
from meshpipeline.engines.bodyfit import hexcore_block as HB


# ------------------------------------------------------------------------------------------------- the pure rules
def test_the_room_a_passage_needs_is_both_stacks_both_bands_and_four_cubes():
    # stack 1 mm, wall cell 2 mm: 2 x (1 + 1.5 x 2) + 4 x 2 = 16 mm
    assert HX.room_needed(0.001, 0.002) == pytest.approx(0.016)
    assert HX.passage_room(0.016, 0.001, 0.002) and HX.passage_room(0.03, 0.001, 0.002)
    assert not HX.passage_room(0.0159, 0.001, 0.002)
    # the middle cubes of a passage just wide enough sit half a cube off its middle
    assert HX.room_seed_distance(0.001, 0.002) == pytest.approx(0.008 - 0.001)


def test_the_narrow_words_say_the_width_and_what_cubes_need():
    one = HX.narrow_words([12.0], 16.0)
    assert one.startswith("No cubes here: passage 12 mm is too narrow") and "cubes need 16 mm" in one
    rng = HX.narrow_words([6.0, 14.0], 16.0)
    assert "6-14 mm across" in rng and "4 cubes across" in rng
    assert HX.narrow_words([], 16.0) == ""
    none = HX.narrow_words([10.0], 16.0, none_wide=True)
    assert none.startswith("No cubes in this mesh: the widest passage is 10 mm")
    for w in (one, rng, none):
        assert not any(t in w.lower() for t in ("gmsh", "snappy", "openfoam", "int-tmp"))


def test_the_switch_is_off_unless_the_plan_turns_it_on():
    assert HX.INTERNAL_CUBES is False
    assert not HX.internal_cubes_on({})
    assert HX.internal_cubes_on({"internal_cubes": True})
    assert not HX.internal_cubes_on({"internal_cubes": False})


def test_cubes_inside_are_chosen_only_with_layers_and_a_passage_with_room():
    spec = {"wall_m": 0.002, "layers": 3, "first_m": 0.0003, "layer_growth": 1.2}
    assert HX.choose_inside(spec, 0.06) == (True, "")
    assert HX.choose_inside(spec, None) == (True, "")
    use, words = HX.choose_inside(spec, 0.010)
    assert not use and "widest passage is 10 mm" in words
    use, words = HX.choose_inside({**spec, "layers": 0}, 0.06)
    assert not use and "no wall layers" in words


def test_the_box_round_the_fluid_is_whole_coarsest_cubes_with_one_of_margin():
    lo, hi, n = HX.inside_box([0.0, -0.03, -0.03], [0.2, 0.03, 0.03], 0.008)
    assert lo == pytest.approx([-0.008, -0.038, -0.038])
    for a, b, k in zip(lo, hi, n, strict=True):
        assert (b - a) == pytest.approx(k * 0.008)
    assert hi[0] >= 0.2 + 0.008 - 1e-12 and hi[1] >= 0.03 + 0.008 - 1e-12


def test_the_point_inside_is_moved_off_a_cube_face_only():
    assert HX.inside_point([0.004, 0.0013, 0.0], [0.0, 0.0, 0.0], 0.002) == pytest.approx([0.00402, 0.0013, 0.00002])
    assert HX.inside_point([0.0013, 0.0017, 0.0033], [0.0, 0.0, 0.0], 0.002) == [0.0013, 0.0017, 0.0033]


def test_the_core_dictionaries_inside_a_fluid():
    tris = np.array([[[0, -0.03, -0.03], [0.2, 0.03, -0.03], [0.2, -0.03, 0.03]]], float)
    spec = HB.inside_spec({"wall_m": 0.002, "max_m": 0.0075, "far_m": 0.0075, "layers": 3, "first_m": 3e-4,
                           "layer_growth": 1.2, "size_growth": 1.2, "interior_point": [0.1, 0.0, 0.0],
                           "ground": {"axis": 2}}, tris)
    assert spec["growth_rate"] == pytest.approx(0.2) and "ground" not in spec
    core = HX.plan_core(spec)
    assert core["levels"] == 1 and core["cube_max_m"] == pytest.approx(0.004)
    assert core["block_counts"] == [52, 17, 17]
    core.update(inside=True, point=spec["interior_point"])
    bm = HB.block_mesh_dict(spec, core)
    assert bm.count(HX.BOX_PATCH) == 1 and "far" not in bm and bm.count("(0 4 7 3)") == 1
    sd = HB.castellate_dict(spec, core)
    loc = [float(v) for v in sd.split("locationInMesh (")[1].split(")")[0].split()]
    assert loc == pytest.approx([0.1, 0.0, 0.0], abs=1e-4)


# ------------------------------------------------------------------------------------------- synthetic octrees
def _grid(nx: int, ny: int, nz: int, h: float = 1.0) -> dict:
    """An nx x ny x nz grid of cubes of edge h as a polyMesh dict (cfd_cell_measures.read's keys); boundary faces
    last."""
    def pid(i, j, k):
        return i + (nx + 1) * (j + (ny + 1) * k)

    def cid(i, j, k):
        return i + nx * (j + ny * k)
    P = np.array([(i, j, k) for k in range(nz + 1) for j in range(ny + 1) for i in range(nx + 1)], float) * h
    n = (nx, ny, nz)
    internal, boundary = [], []
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                c = cid(i, j, k)
                for ax in range(3):
                    for side in (0, 1):
                        o = [i, j, k]
                        o[ax] += side
                        u, w = [a for a in range(3) if a != ax]
                        q = []
                        for du, dw in ((0, 0), (1, 0), (1, 1), (0, 1)):
                            x = list(o)
                            x[u] += du
                            x[w] += dw
                            q.append(pid(*x))
                        nb = [i, j, k]
                        nb[ax] += 1 if side else -1
                        if 0 <= nb[ax] < n[ax]:
                            if side:
                                internal.append((q, c, cid(*nb)))
                        else:
                            boundary.append((q, c))
    faces = [f for f, _o, _n in internal] + [f for f, _o in boundary]
    own = np.array([o for _f, o, _n in internal] + [o for _f, o in boundary])
    nei = np.array([nb for _f, _o, nb in internal])
    return {"points": P, "verts": np.array(faces).ravel(), "start": np.arange(len(faces)) * 4,
            "size": np.full(len(faces), 4), "owner": own, "neighbour": nei, "n_cells": nx * ny * nz,
            "n_internal": len(internal), "n_boundary": len(boundary)}


def _channel(nx=24, ny=14, nz=14, wide=12.0, narrow=6.0, h=1.0, ends=False):
    """A square duct along x in a grid of cubes of edge h: `wide` cubes across for x < nx/2, `narrow` after; each
    cube's distance from the duct's wall (negative outside it); `ends`: the duct closed at both ends of the grid."""
    m = _grid(nx, ny, nz, h)
    centre, edge = HB.cell_boxes(m)
    c = centre / h
    W = np.where(c[:, 0] < nx / 2, wide, narrow)
    off = (ny - W) / 2.0
    y, z = c[:, 1] - off, c[:, 2] - off
    walls = [y, W - y, z, W - z] + ([c[:, 0], nx - c[:, 0]] if ends else [])
    return m, centre, edge, np.minimum.reduce(walls) * h


def test_islands_of_cubes_in_two_chambers_are_both_kept_inside():
    n = 12
    m = _grid(n, 5, 5)
    centre, _e = HB.cell_boxes(m)
    removed = np.ones(m["n_cells"], bool)
    # two blocks of 3 x 3 x 3 kept cubes, apart along x
    for x0 in (1, 7):
        blk = (centre[:, 0] > x0) & (centre[:, 0] < x0 + 3) & (centre[:, 1] > 1) & (centre[:, 1] < 4) \
              & (centre[:, 2] > 1) & (centre[:, 2] < 4)
        removed[blk] = False
    body = np.where(removed)[0]
    out1, rec1 = HB.cut_and_repair(m, removed, body)
    assert int((~out1).sum()) == 27 and rec1["islands_kept"] == 1
    out2, rec2 = HB.cut_and_repair(m, removed, body, min_island=27)
    assert int((~out2).sum()) == 54 and rec2["islands_kept"] == 2
    out3, _rec3 = HB.cut_and_repair(m, removed, body, min_island=28)
    assert int((~out3).sum()) == 0


def test_the_room_rule_keeps_cubes_in_the_wide_passage_and_drops_the_narrow_ones():
    m, centre, edge, dist = _channel()
    stack, wall = 0.0, 1.0
    removed = HX.cut_cells(dist, edge, stack, wall) | (dist < 0)
    # the cut alone keeps cubes in both: the narrow duct (6 across) has its middle two
    narrow_part = centre[:, 0] > 12
    assert (~removed & narrow_part).any() and (~removed & ~narrow_part).any()
    out, rec = HB.room_filter(m, centre, edge, dist, removed, stack, wall)
    assert rec["room_need_m"] == pytest.approx(7.0) and rec["room_seeds"] > 0
    assert not (~out & narrow_part & (centre[:, 0] > 14)).any()
    # the wide duct keeps every cube the cut kept, but near its end
    wide_core = ~removed & (centre[:, 0] < 10)
    assert (~out[wide_core]).all()
    assert rec["narrow_passages"] and rec["narrow_passages"][0]["width_m"] == pytest.approx(6.0, abs=1.01)


def _patches(m, box_faces: int = 0):
    ni, nb = m["n_internal"], m["n_boundary"]
    return [{"name": HX.BODY_PATCH, "startFace": ni, "nFaces": nb - box_faces},
            {"name": HX.BOX_PATCH, "startFace": ni + nb - box_faces, "nFaces": box_faces}]


def _core(stack=0.0):
    return {"stack_m": stack, "fine_classes": {}, "_tri_class": np.zeros(0, int)}


def test_the_internal_cut_keeps_the_wide_duct_and_says_the_narrow_one():
    # 1 mm cubes: a 12 mm duct then a 6 mm one, closed at both ends (the cubes outside it are cut: negative distance)
    m, centre, edge, dist = _channel(h=0.001, ends=True)
    removed, rec, why, _w = HB.cut_core(m, centre, edge, dist, {"wall_m": 0.001}, _core(), _patches(m),
                                        np.zeros((0, 3, 3)), internal=True, widths=np.array([0.012, 0.012, 0.006]))
    assert why == "", why
    assert rec["room_rule"] == HX.RULE_ROOM and rec["room_need_m"] == pytest.approx(0.007)
    assert rec["room_words"].startswith("No cubes here: passage 6 mm is too narrow")
    kept = ~removed
    assert kept.any() and not (kept & (centre[:, 0] > 0.0145)).any()
    assert rec["islands_kept"] == 1


def test_a_castellation_that_reached_the_box_is_a_leak_and_refused():
    m, centre, edge, dist = _channel(h=0.001, ends=True)
    _r, _rec, why, words = HB.cut_core(m, centre, edge, dist, {"wall_m": 0.001}, _core(), _patches(m, box_faces=4),
                                       np.zeros((0, 3, 3)), internal=True)
    assert why.startswith("the cubes leaked out of the fluid") and "passages" in words


def test_no_passage_with_room_gives_no_cubes_and_says_the_widest():
    m, centre, edge, dist = _channel(wide=6.0, narrow=6.0, h=0.001, ends=True)
    _r, _rec, why, words = HB.cut_core(m, centre, edge, dist, {"wall_m": 0.001}, _core(), _patches(m),
                                       np.zeros((0, 3, 3)), internal=True, widths=np.array([0.006]))
    assert why == HB.WHY_NO_ROOM and "the widest passage is 6 mm" in words


def test_the_narrow_range_reads_the_plans_passage_widths(tmp_path):
    from meshpipeline.engines.bodyfit import internal_plan as IP
    P = np.zeros((4, 3))
    IP.write_sizes(tmp_path / IP.SIZE_FILE, P, np.full(4, 0.002), np.array([0.003, 0.004, 0.03, 0.03]))
    w = HB.passage_widths(tmp_path, {"size_file": IP.SIZE_FILE})
    assert w == pytest.approx([0.006, 0.008, 0.06, 0.06])
    assert HB.narrow_range(w, 0.016) == pytest.approx([6.1, 8.0], abs=0.11)
    assert HB.narrow_range(w, 0.005) == []
    assert HB.passage_widths(tmp_path, {"size_file": "none.txt"}) is None


# ------------------------------------------------------------------------------------------- the band's pieces
def test_the_join_splits_into_one_surface_per_group_of_cubes():
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    T = np.array([[0, 1, 2], [1, 3, 2], [4, 5, 6], [7, 8, 9], [8, 9, 4]])
    parts = IM.join_components(T)
    assert sorted(len(p) for p in parts) == [2, 3]
    assert IM.join_components(np.zeros((0, 3))) == []


def test_the_band_grades_from_the_cubes_edge_at_the_join():
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    cb = IM.join_size_law(lambda *a: 10.0, np.array([[0.0, 0.0, 0.0]]), 2.0, 0.2, 10.0)
    assert cb(3, 1, 0.0, 0.0, 0.0, 5.0) == pytest.approx(2.0)
    assert cb(3, 1, 10.0, 0.0, 0.0, 5.0) == pytest.approx(4.0)
    assert cb(3, 1, 100.0, 0.0, 0.0, 5.0) == pytest.approx(10.0)


def test_the_fill_sentence_inside_speaks_of_passages():
    f = {"inside": True, "why": HX.WHY_CUBES, "cells": 250_000,
         "cell_types": {"hexahedra": 50_000, "prisms": 150_000, "tetrahedra": 50_000},
         "room_words": "No cubes here: passage 12 mm is too narrow (cubes need 16 mm: ...); tetrahedra fill it"}
    s = HX.filler_words(f)
    assert s.startswith("Cubes fill the middle of the wide passages (20% of the cells)") and "passage 12 mm" in s
    s = HX.filler_words({"inside": True, "why": HX.WHY_RULE, "words": HX.narrow_words([10.0], 16.0, none_wide=True)})
    assert s.startswith("No cubes in this mesh: the widest passage is 10 mm")
    s = HX.filler_words({"inside": True, "why": HX.WHY_STOP, "words": "the cubes leaked"})
    assert "passages" in s and "no cubes" in s
    # external flow's words are unchanged
    assert HX.filler_words({"why": HX.WHY_CUBES}).startswith("The air away from the body")


# ------------------------------------------------------------------------------------------- the run's wiring
def _case(tmp_path, monkeypatch, recs, *, cubes=True, core_ok=True):
    from meshpipeline.engines import passage as PA
    from meshpipeline.engines.bodyfit import internal_run as IR
    from meshpipeline.engines.bodyfit import runner as R
    staged: list[str] = []

    def stage(ws, name, **kw):
        staged.append(name)
        return 0, {"seconds": 1.0}
    monkeypatch.setattr(IR, "_stage", stage)
    monkeypatch.setattr(IR, "fill_probe", lambda ws, **kw: {"ok": True, "hxt": True, "seconds": 1.0})
    prepared: list[dict] = []

    def prepare(ws, spec, record, **kw):
        prepared.append(kw)
        record["hexcore"] = {"ok": core_ok, "inside": True, "cubes": 50, "join_cubes": 8,
                             "room_words": "No cubes here: passage 12 mm is too narrow (x); tetrahedra fill it"}
        if core_ok:
            spec[HX.SPEC_KEY] = record["hexcore"]
    monkeypatch.setattr(HB, "prepare", prepare)
    started: list[str] = []

    def once(ws, name, spec_, *, filler="", **kw):
        started.append(f"{name}:{filler or '-'}")
        r = recs[f"{name}:{filler or '-'}"]
        if "mesh_ok" in r:
            (ws / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
            (ws / "constant" / "polyMesh" / "owner").write_text(name)
        return {**r, "route": name}
    monkeypatch.setattr(IR, "_route_once", once)
    monkeypatch.setattr(R, "_census", lambda *a, **kw: {})
    monkeypatch.setattr(R, "export_volume_vtk", lambda *a, **kw: None)
    monkeypatch.setattr(PA, "passage_of_polymesh", lambda *a, **kw: {})
    from meshpipeline.engines import cfd_cell_measures as CM
    monkeypatch.setattr(CM, "kind_volume_shares", lambda ws: {"hexahedra": 51.0, "polyhedra": 10.0, "prisms": 20.0,
                                                               "tetrahedra": 19.0})
    spec = {"wall_name": "wall", "layers": 3, "first_m": 3e-4, "layer_growth": 1.2, "wall_m": 0.004,
            "interior_point": [0, 0, 0], "internal_cubes": cubes}
    return IR, spec, staged, started, prepared


def _ok(**kw):
    return {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 0, "faces": 1000,
            "layer_area_full_pct": 99.0, **kw}


def test_switched_on_route_ip_fills_with_the_cubes_and_the_result_says_their_share(tmp_path, monkeypatch):
    q = {"cells": 100, "hexahedra": 40, "prisms": 30, "tetrahedra": 20, "polyhedra": 10}
    IR, spec, staged, started, prepared = _case(tmp_path, monkeypatch, {
        "iP:cubes": _ok(quality=q, cells=100, cell_types={"hexahedra": 40, "prisms": 30, "tetrahedra": 20,
                                                          "polyhedra": 10})})
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert staged[:2] == ["isurface", "icore"] and prepared and prepared[0]["internal"] is True
    assert started == ["iP:cubes"]
    share = out["quality"]["cube_share"]
    # the 8 join cubes (seven-face cells, among the 10 polyhedra) count as cubes, by count and by volume
    assert share["count_pct"] == pytest.approx(48.0) and share["volume_pct"] == pytest.approx(59.0)
    assert share["hexahedra_pct"] == pytest.approx(40.0)
    assert share["join_cubes"] == 8 and share["filler"] == HX.CUBES
    sentence = out["bodyfit"]["filler"]["sentence"]
    assert sentence.startswith("Cubes fill the middle of the wide passages (48% of the cells, 59% of the volume)")
    assert "passage 12 mm" in sentence
    assert out["quality"]["bodyfit"]["filler"]["sentence"] == sentence


def test_a_cube_build_that_stops_gives_the_same_route_with_tetrahedra(tmp_path, monkeypatch):
    IR, spec, _staged, started, _p = _case(tmp_path, monkeypatch, {
        "iP:cubes": {"why": "hex core: stitchMesh rc 1"}, "iP:tets": _ok()})
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert started == ["iP:cubes", "iP:tets"]
    assert out["bodyfit"]["pick"]["route"] == "iP"
    assert out["quality"]["cube_share"]["filler"] == HX.TETS
    assert "could not be built this time" in out["bodyfit"]["filler"]["sentence"]


def test_switched_off_nothing_changes(tmp_path, monkeypatch):
    IR, spec, staged, started, prepared = _case(tmp_path, monkeypatch, {"iP:-": _ok()}, cubes=False)
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert "icore" not in staged and not prepared and started == ["iP:-"]
    assert "cube_share" not in out["quality"] and "filler" not in out["bodyfit"]


def test_a_core_that_was_not_built_leaves_the_plain_fill(tmp_path, monkeypatch):
    IR, spec, _staged, started, _p = _case(tmp_path, monkeypatch, {"iP:-": _ok()}, core_ok=False)
    out = IR.run(tmp_path, spec, timeout=3600, bashrc="")
    assert started == ["iP:-"] and out["quality"]["cube_share"]["filler"] == HX.TETS


# ------------------------------------------------------------------------------------------- gmsh: a real band
def _synthetic_join(ws, r_mm: float, length_mm: float, cube_mm: float, cut_mm: float):
    """The join a castellated core would have inside a straight pipe along z (radius r, mm): cubes of edge cube_mm on a
    grid, kept where their centre is inside the bore and at least cut_mm + half their diagonal from the closed wall;
    their outer faces split into triangles, written as HX.JOIN_FILE (mm)."""
    n = int(math.ceil(2 * r_mm / cube_mm)) + 2
    nz = int(math.ceil(length_mm / cube_mm)) + 2
    lo = np.array([-r_mm - cube_mm, -r_mm - cube_mm, -cube_mm])
    m = _grid(n, n, nz, cube_mm)
    m["points"] = m["points"] + lo
    centre, edge = HB.cell_boxes(m)
    rr = np.hypot(centre[:, 0], centre[:, 1])
    d = np.minimum.reduce([r_mm - rr, centre[:, 2], length_mm - centre[:, 2]])
    keep = d >= cut_mm + HX.HALF_DIAGONAL * edge
    f, kept_cell = HB.interface(m["owner"], m["neighbour"], ~keep)
    tris = []
    for fi, c in zip(f, kept_cell, strict=True):
        v = m["verts"][m["start"][fi]:m["start"][fi] + 4]
        q = m["points"][v]
        nrm = np.cross(q[1] - q[0], q[2] - q[0])
        if np.dot(nrm, q.mean(axis=0) - centre[c]) < 0:
            v = v[::-1]
        tris += list(HB.split_face(v, m["points"]))
    T = np.array(tris)
    used, inv = np.unique(T.ravel(), return_inverse=True)
    np.savez(ws / HX.JOIN_FILE, points=m["points"][used], tris=inv.reshape(-1, 3), cube_min_mm=cube_mm,
             band_max_mm=cube_mm)
    return int(keep.sum()), len(T)


def test_route_ip_closes_its_fill_on_cubes_inside_a_straight_60_mm_pipe(tmp_path):
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    pytest.importorskip("pyvista")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    from meshpipeline.engines.bodyfit import internal_plan as IP
    from meshpipeline.engines.bodyfit import plan as P
    r, R, L = 0.03, 0.033, 0.06
    ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    part = BRepAlgoAPI_Cut(BRepPrimAPI_MakeCylinder(ax, R, L).Shape(), BRepPrimAPI_MakeCylinder(ax, r, L).Shape()).Shape()
    BRepTools.Write_s(part, str(tmp_path / "part.brep"))

    def port(name, role, z, nz):
        t = np.linspace(0, 2 * math.pi, 64, endpoint=False)
        return {"name": name, "role": role, "centroid": [0, 0, z], "normal": [0, 0, nz], "area": math.pi * r * r,
                "rim": np.c_[r * np.cos(t), r * np.sin(t), np.full(64, z)].tolist()}
    rec = FS.build({"cad": str(tmp_path / "part.brep"), "scale": 1.0, "parallel": False,
                    "ports": [port("in", "inlet", 0.0, -1), port("out", "outlet", L, 1)]}, tmp_path)
    assert rec["ok"], rec
    (tmp_path / FS.RECORD_FILE).write_text(json.dumps(rec))
    t = np.linspace(0, 2 * math.pi, 40, endpoint=False)
    z = np.linspace(0, L, 12)
    pts = np.array([[r * math.cos(a), r * math.sin(a), zz] for zz in z for a in t])
    IP.write_sizes(tmp_path / IP.SIZE_FILE, pts, np.full(len(pts), 0.006), np.full(len(pts), r))
    spec = {"flow": "internal", "wall_name": "wall", "size_file": IP.SIZE_FILE, "min_m": 0.002, "max_m": 0.012,
            "wall_m": 0.006, "layers": 2, "first_m": 0.0006, "layer_growth": 1.2, "interior_point": [0, 0, L / 2],
            "core_optimisers": [], "gate_passes": 0, "size_growth": 1.2}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    assert IM.main([str(tmp_path), "isurface", "1"]) == 0, (tmp_path / "bodyfit_isurface.json").read_text()
    assert IM.main([str(tmp_path), "icore", "1"]) == 0, (tmp_path / "bodyfit_icore.json").read_text()
    # the closed wall for the core: the bore and both caps, closed (every edge on two triangles)
    tri = HB.read_binary_stl(tmp_path / BM.SURFACE_STL)
    assert len(tri) > 100 and np.ptp(tri[:, :, 2]) == pytest.approx(L * 1000, rel=1e-3)
    stack = P.stack_height(0.0006, 1.2, 2) * 1000
    cubes, jt = _synthetic_join(tmp_path, r * 1000, L * 1000, 6.0, stack + (HX.BAND_FIRST_CELLS - HX.FACE_MARGIN) * 6)
    assert cubes >= 8 and jt > 0
    assert IM.main([str(tmp_path), "iP", "1", "hexcore"]) == 0, (tmp_path / "bodyfit_iP.json").read_text()
    rp = json.loads((tmp_path / "bodyfit_iP.json").read_text())
    assert rp["filler"] == "cubes" and rp["join_triangles"] == jt and rp["band_flat_tets"] == 0
    assert rp["join_points_matched"] > 0
    assert rp["stitch_boundary_faces_off_every_patch"] == 0 and rp["stitch_faces_shared_by_3_or_more"] == 0
    bnd = HB.read_boundary(tmp_path / "constant" / "polyMesh")
    by = {p["name"]: p["nFaces"] for p in bnd}
    # the band's side of the join holds every join triangle, ready to be stitched to the cubes face to face
    assert by[HX.JOIN_BAND] == jt and by["wall"] > 0 and by["in"] > 0 and by["out"] > 0
