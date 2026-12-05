# Responsibility: Verify the hex core never ends a run where a sound mesh can be written (LAD-cfd-tmp60..63): the last
# rung's plan, order and mend-then-retry (tmp60), the floor contact mend (tmp61), pieces on the ground banded
# (tmp62), rooms behind narrow openings left out of an external mesh (tmp63).
# Boundaries: pure parts with the routes and stages handed in as fakes; no mesher, no native program.
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import enclosed_air as EA
from meshpipeline.engines.bodyfit import hexcore_block as HB
from meshpipeline.engines.bodyfit import last_rung as LR
from meshpipeline.engines.bodyfit import wall_spot_mend as WM
from meshpipeline.engines.bodyfit.hexcore_band import nest_loops


def _box_tris(lo, hi, n: int = 4, outward: bool = True) -> np.ndarray:
    """A closed box surface as (m, 3, 3) triangles, wound outward (or inward)."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    T = []
    for ax in range(3):
        u, v = [a for a in range(3) if a != ax]
        gu, gv = np.linspace(lo[u], hi[u], n + 1), np.linspace(lo[v], hi[v], n + 1)
        for side in (0, 1):
            for i in range(n):
                for j in range(n):
                    q = []
                    for di, dj in ((0, 0), (1, 0), (1, 1), (0, 1)):
                        p = np.zeros(3)
                        p[ax], p[u], p[v] = (lo, hi)[side][ax], gu[i + di], gv[j + dj]
                        q.append(p)
                    for t in ((q[0], q[1], q[2]), (q[0], q[2], q[3])):
                        t = np.array(t)
                        nrm = np.cross(t[1] - t[0], t[2] - t[0])
                        out = (nrm[ax] > 0) == (side == 1)
                        T.append(t if out == outward else t[[0, 2, 1]])
    return np.array(T)


# ------------------------------------------------------------------ LAD-cfd-tmp60: the last rung ------------------------
def test_reserve_is_planned_from_counts_only():
    assert LR.reserve_seconds(0) == LR.FIXED_S
    assert LR.reserve_seconds(400_000) > LR.reserve_seconds(100_000) > LR.FIXED_S


def test_last_rung_tries_t_then_t1_and_delivers_the_first_sound(tmp_path):
    calls = []

    def route(ws, name, spec, **kw):
        calls.append((name, kw.get("filler")))
        if name == "T":
            return {"route": "T", "why": "gmsh stopped: Exception: HXT 3D mesh failed"}
        return {"route": "T1", "mesh_ok": True, "fatal": [], "cells": 1000}
    rec: dict = {}
    got = LR.run(tmp_path, {}, rec, route_fn=route, bashrc="", deadline=0.0, threads=1, log_lines=[], why="x")
    assert [c[0] for c in calls] == ["T", "T1"]
    assert all(c[1] == "tets" for c in calls)
    assert got is not None and got["route"] == "T1"
    assert rec["last_rung"]["delivered"] is True


def test_last_rung_mends_where_the_fill_stopped_and_never_repeats_unchanged(tmp_path, monkeypatch):
    seen = []

    def mend(ws, spec, pts):
        seen.append(pts)
        return {"changed": len(seen) == 1, "spots": 1, "triangles_taken_out": 1}
    monkeypatch.setattr(WM, "mend", mend)
    n = {"T": 0}

    def route(ws, name, spec, **kw):
        n[name] = n.get(name, 0) + 1
        if name == "T" and n["T"] == 1:
            return {"route": "T", "why": "overlapping facets", "fill_points_mm": [[0.0, 0.0, 0.0]]}
        if name == "T":
            return {"route": "T", "mesh_ok": True, "fatal": [], "cells": 10}
        raise AssertionError("T1 is not needed")
    rec: dict = {}
    got = LR.run(tmp_path, {}, rec, route_fn=route, bashrc="", deadline=0.0, threads=1, log_lines=[])
    assert got is not None and n["T"] == 2 and len(seen) == 1
    assert "floor" in rec["last_rung"]["words"]

    # a mend that changes nothing: the same fill is not run again, the next rung is
    seen.clear()
    monkeypatch.setattr(WM, "mend", lambda ws, spec, pts: {"changed": False})
    order = []

    def route2(ws, name, spec, **kw):
        order.append(name)
        return {"route": name, "why": "stop", "fill_points_mm": [[1.0, 2.0, 3.0]]}
    assert LR.run(tmp_path, {}, {}, route_fn=route2, bashrc="", deadline=0.0, threads=1, log_lines=[]) is None
    assert order == ["T", "T1"]


def test_last_rung_never_delivers_broken_cells(tmp_path):
    def route(ws, name, spec, **kw):
        return {"route": name, "mesh_ok": False, "fatal": ["negative-volume cells"], "cells": 5}
    assert LR.run(tmp_path, {}, {}, route_fn=route, bashrc="", deadline=0.0, threads=1, log_lines=[]) is None


def test_last_rung_words_are_plain():
    said = LR.words("they did not finish in the run's time", {"triangles_taken_out": 2})
    for bad in ("gmsh", "HXT", "snappy", "OpenFOAM", "Netgen", "Exception", "tmp"):
        assert bad not in said
    assert "no wall layers" in said and "2 small wall faces" in said


# ------------------------------------------------------------------ LAD-cfd-tmp61: faces lying in the floor -------------
def _grounded_ws(tmp_path: Path, extra_floor_tri: bool) -> tuple[Path, dict]:
    """A box standing on the floor z=0, open along its contact (its bottom left out), optionally one more triangle lying
    in the floor beside it."""
    T = _box_tris([0, 0, 0], [10, 10, 10])
    bottom = np.all(np.abs(T[:, :, 2]) < 1e-12, axis=1)
    T = T[~bottom]
    if extra_floor_tri:
        T = np.vstack([T, np.array([[[0, 0, 0], [5, 0, 0], [0, -5, 0]]], float)])
    BM._write_stl(tmp_path / BM.SURFACE_STL, T)
    spec = {"ground": {"axis": 2, "side": "min", "at_m": 0.0, "name": "ground"}, "domain_min": [-0.1, -0.1, 0.0],
            "domain_max": [0.1, 0.1, 0.1]}
    return tmp_path, spec


def test_floor_contact_takes_out_wall_faces_lying_in_the_floor(tmp_path, monkeypatch):
    monkeypatch.setattr(BM, "floor_mm", lambda spec: (2, 0.0, 1))
    ws, spec = _grounded_ws(tmp_path, True)
    n0 = len(BM._read_wall(ws)[1])
    got = WM.floor_contact(ws, spec)
    assert got["changed"] is True and got["triangles_taken_out"] == 1
    assert len(BM._read_wall(ws)[1]) == n0 - 1


def test_floor_contact_leaves_a_clean_contact_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(BM, "floor_mm", lambda spec: (2, 0.0, 1))
    ws, spec = _grounded_ws(tmp_path, False)
    assert WM.floor_contact(ws, spec) == {}
    assert WM.floor_contact(ws, {**spec, "ground": None}) == {}


def test_floor_contact_never_touches_a_wrapped_wall(tmp_path, monkeypatch):
    monkeypatch.setattr(BM, "floor_mm", lambda spec: (2, 0.0, 1))
    ws, spec = _grounded_ws(tmp_path, True)
    assert WM.floor_contact(ws, {**spec, "wrapped": True}) == {}


# ------------------------------------------------------------------ LAD-cfd-tmp62: pieces on the ground ----------------
def test_pieces_on_the_ground_each_get_their_band():
    assert HB.FLOOR_BANDS is True

    def sq(x0, y0, s):
        return np.array([[x0, y0], [x0 + s, y0], [x0 + s, y0 + s], [x0, y0 + s]], float)
    # two join rims on the floor, each round its own piece's contact
    regions = nest_loops([sq(0, 0, 10), sq(3, 3, 4), sq(20, 0, 10), sq(23, 3, 4)])
    assert sorted(regions) == [(0, [1]), (2, [3])]


# ------------------------------------------------------------------ LAD-cfd-tmp64: a join point slid past the cap -----
def test_a_join_point_slid_past_the_cap_is_put_back_where_it_can_only_be_one_point():
    import pytest
    truth = np.array([[0.0, 0, 0], [1.0, 0, 0], [0.0, 1.0, 0]])
    moved = truth.copy()
    moved[0] += [0.3, 0, 0]          # past the 0.25 cap, but its own point is the only one near
    far: dict = {}
    idx, d = HB.pin_targets(moved, truth, 0.25, far)
    assert idx.tolist() == [0, 1, 2] and far["points"] == 1 and far["rule"] == HB.RULE_PIN_FAR
    # half way between two cube points: it could be either - not put back
    moved[0] = [0.45, 0.0, 0.0]
    with pytest.raises(ValueError, match="slid"):
        HB.pin_targets(moved, truth, 0.25)
    # within the cap: as before, nothing said
    far = {}
    HB.pin_targets(truth + [0.1, 0, 0], truth, 0.25, far)
    assert far == {}


# ------------------------------------------------------------------ LAD-cfd-tmp65: a wrapped wall's fill priced -------
def test_a_wrapped_walls_tetrahedra_are_priced_from_its_own_cells(monkeypatch):
    from meshpipeline.engines.bodyfit.wrapped_run import TETS_CELLS_PER_WALL_TRIANGLE
    monkeypatch.setattr(BM, "HEXCORE", [False])
    spec = {"estimated_cells": 18_500_000}
    assert BM.p_fill_cells(spec, 240_000) == 18_500_000                    # a CAD wall: the plan, as before
    assert BM.p_fill_cells({**spec, "wrapped": True}, 240_000) == TETS_CELLS_PER_WALL_TRIANGLE * 240_000
    assert BM.p_fill_cells({"estimated_cells": 1_000_000, "wrapped": True}, 240_000) == 1_000_000


# ------------------------------------------------------------------ LAD-cfd-tmp63: rooms behind narrow openings --------
def _hollow(open_: bool) -> np.ndarray:
    """A 40 mm box with a 30 mm room inside (5 mm walls) and, when `open_`, a 10 mm square duct through its top wall
    into the room (one closed surface); else the room is sealed."""
    outer = _box_tris([0, 0, 0], [40, 40, 40], n=8)
    inner = _box_tris([5, 5, 5], [35, 35, 35], n=6, outward=False)
    if not open_:
        return np.vstack([outer, inner])
    cen_o, cen_i = outer.mean(axis=1), inner.mean(axis=1)
    in_sq_o = (np.abs(cen_o[:, 0] - 20) < 5) & (np.abs(cen_o[:, 1] - 20) < 5)
    in_sq_i = (np.abs(cen_i[:, 0] - 20) < 5) & (np.abs(cen_i[:, 1] - 20) < 5)
    cut_o = (np.abs(cen_o[:, 2] - 40) < 1e-9) & in_sq_o
    cut_i = (np.abs(cen_i[:, 2] - 35) < 1e-9) & in_sq_i
    duct = []
    for x0, y0, x1, y1 in ((15, 15, 25, 15), (25, 15, 25, 25), (25, 25, 15, 25), (15, 25, 15, 15)):
        a, b, c, d = [x0, y0, 35], [x1, y1, 35], [x1, y1, 40], [x0, y0, 40]
        duct += [[a, b, c], [a, c, d]]
    return np.vstack([outer[~cut_o], inner[~cut_i], np.array(duct, float)])


def test_a_room_behind_a_narrow_opening_is_found():
    got = EA.rooms(_hollow(True), wall_mm=6.0)
    assert got["rooms"] == 1 and got["enclosed"] is not None and got["volume_mm3"] > 0


def test_a_wide_opening_and_a_sealed_void_are_not_rooms():
    assert EA.rooms(_hollow(True), wall_mm=2.0)["rooms"] == 0
    # a sealed void is out of the flow already (no mesh is built in it): not this rule's
    assert EA.rooms(_hollow(False), wall_mm=6.0)["rooms"] == 0


def test_a_thin_slot_with_no_room_is_kept():
    a = _box_tris([0, 0, 0], [40, 40, 10], n=8)
    b = _box_tris([0, 0, 12], [40, 40, 22], n=8)
    assert EA.rooms(np.vstack([a, b]), wall_mm=4.0)["rooms"] == 0


def test_rooms_words_are_plain():
    said = EA.words({"rooms": 1, "opening_mm": 8.0, "volume_mm3": 27000.0})
    assert said.startswith("1 space inside the body") and "8 mm" in said and "left out of the mesh" in said
    assert EA.words({"rooms": 0}) == ""
    json.dumps(said)


def test_on_a_wrapped_wall_the_opening_width_is_the_wraps_sealed_width():
    assert EA.sealed_width_mm(None) is None
    assert EA.sealed_width_mm({"sealed_gap_mm": 1.36}) == 1.36
    assert EA.sealed_width_mm({"gap": {"sealed_gap_mm": 0.9}, "sealed_gap_mm": 1.36}) == 0.9
    # the 10 mm duct: under a 12 mm sealed width the room is behind a closed opening; under 6 mm the flow gets in
    assert EA.rooms(_hollow(True), wall_mm=6.0, opening_mm=12.0)["rooms"] == 1
    assert EA.rooms(_hollow(True), wall_mm=6.0, opening_mm=6.0)["rooms"] == 0


def test_a_last_rung_with_no_layers_is_a_spare_kept_for_the_ladder(tmp_path):
    # LAD-cfd-tmp66: no wall layers (or under half the asked) is a spare with its own class, kept in its folder
    assert LR.is_spare(5, 0) and LR.is_spare(5, 2) and LR.is_spare(0, 0)
    assert not LR.is_spare(5, 3) and not LR.is_spare(4, 2)
    mesh = tmp_path / "constant" / "polyMesh"
    mesh.mkdir(parents=True)
    for name in ("points", "faces", "owner", "neighbour", "boundary"):
        (mesh / name).write_text(name)
    rec = {"pick": {"route": "T1"}}
    out = LR.keep_spare(tmp_path, rec, layers_asked=5, layers_built=0, words="plain tetrahedra, no wall layers.")
    assert out["spare"] is True and out["outcome_class"] == LR.SPARE_CLASS and out["outcome_class"] != "ok"
    assert out["route"] == "T1" and out["reason"] and out["rule"] == LR.RULE_SPARE
    kept = tmp_path / LR.SPARE_DIR / "constant" / "polyMesh"
    assert sorted(p.name for p in kept.iterdir()) == ["boundary", "faces", "neighbour", "owner", "points"]
    assert json.loads((tmp_path / LR.SPARE_DIR / LR.SPARE_FILE).read_text())["spare"] is True
    assert "spare" in out["words"] and "plain tetrahedra" in out["words"]


def test_a_last_rung_with_its_layers_is_a_normal_delivery(tmp_path):
    out = LR.keep_spare(tmp_path, {"pick": {"route": "T"}}, layers_asked=4, layers_built=3, words="x")
    assert out == {"rule": LR.RULE_SPARE, "spare": False}
    assert not (tmp_path / LR.SPARE_DIR).exists()


def test_a_spare_that_cannot_be_copied_stays_in_place_and_says_so(tmp_path):
    out = LR.keep_spare(tmp_path, {}, layers_asked=3, layers_built=0, words="")
    assert out["spare"] is True and out["dir"] is None and "constant/polyMesh" in out["kept_why"]
    assert out["reason"] == LR.SPARE_CLASS


def _row_of_cubes(pm: Path, n: int = 3) -> None:
    """n unit cubes in a row along x, written ascii: patch 'body' = the x=0 end, 'walls' = every other outside face."""
    def p(i, j, k):
        return i + (n + 1) * (j + 2 * k)
    pts = [(i, j, k) for k in (0, 1) for j in (0, 1) for i in range(n + 1)]

    def xf(a):
        return [p(a, 0, 0), p(a, 1, 0), p(a, 1, 1), p(a, 0, 1)]
    inner = [(xf(i + 1), i, i + 1) for i in range(n - 1)]
    body = [(xf(0)[::-1], 0)]
    walls = [(xf(n), n - 1)]
    for i in range(n):
        for b, sgn in ((0, -1), (1, 1)):
            f = [p(i, b, 0), p(i, b, 1), p(i + 1, b, 1), p(i + 1, b, 0)]
            walls.append((f if sgn > 0 else f[::-1], i))
            g = [p(i, 0, b), p(i + 1, 0, b), p(i + 1, 1, b), p(i, 1, b)]
            walls.append((g if sgn > 0 else g[::-1], i))
    faces = [f for f, _o, _n in inner] + [f for f, _o in body] + [f for f, _o in walls]
    owner = [o for _f, o, _n in inner] + [o for _f, o in body] + [o for _f, o in walls]
    pm.mkdir(parents=True)
    hdr = HB._HDR
    loc = 'location "constant/polyMesh"; '
    (pm / "points").write_text(hdr.format(cls="vectorField", extra=loc, obj="points") + f"{len(pts)}\n(\n"
                               + "\n".join(f"({x} {y} {z})" for x, y, z in pts) + "\n)\n")
    (pm / "faces").write_text(hdr.format(cls="faceList", extra=loc, obj="faces") + f"{len(faces)}\n(\n"
                              + "\n".join(f"4({' '.join(map(str, f))})" for f in faces) + "\n)\n")
    (pm / "owner").write_text(hdr.format(cls="labelList", extra=loc, obj="owner") + f"{len(owner)}\n(\n"
                              + "\n".join(map(str, owner)) + "\n)\n")
    (pm / "neighbour").write_text(hdr.format(cls="labelList", extra=loc, obj="neighbour") + f"{len(inner)}\n(\n"
                                  + "\n".join(str(nb) for _f, _o, nb in inner) + "\n)\n")
    HB.write_boundary(pm, [
        {"name": "body", "nFaces": 1, "startFace": len(inner), "body": " type wall; nFaces 0; startFace 0; "},
        {"name": "walls", "nFaces": len(walls), "startFace": len(inner) + 1,
         "body": " type patch; nFaces 0; startFace 0; "}])


def _outward(m, f: int, cell_centre) -> bool:
    v = m["points"][m["verts"][m["start"][f]:m["start"][f] + m["size"][f]]]
    nrm = np.cross(v[1] - v[0], v[2] - v[0])
    return float(np.dot(nrm, v.mean(axis=0) - cell_centre)) > 0


def test_the_cut_is_written_here_when_the_cutting_tool_stops(tmp_path):
    # LAD-cfd-tmp67: kept cubes, the cut faces on the body's patch pointing out of the kept cells, closed cells
    from meshpipeline.engines import cfd_cell_measures as CM
    for keep, centres in (([True, True, False], [(0.5, .5, .5), (1.5, .5, .5)]), ([False, False, True], [(2.5, .5, .5)])):
        pm = tmp_path / str(keep.index(True)) / "constant" / "polyMesh"
        _row_of_cubes(pm)
        m = CM.read(pm.parent.parent)
        out = HB.subset_cells(pm, m, np.array(keep), "body")
        assert out["cells"] == sum(keep) and out["cut_faces"] == 1
        m2 = CM.read(pm.parent.parent)
        assert m2["n_cells"] == sum(keep) and len(m2["neighbour"]) == sum(keep) - 1
        pat = {p["name"]: p for p in HB.read_boundary(pm)}
        assert pat["body"]["nFaces"] == 1 + int(keep[0]) and pat["walls"]["nFaces"] == 4 * sum(keep) + int(keep[-1])
        f = pat["body"]["startFace"] + pat["body"]["nFaces"] - 1     # the cut's face comes after the patch's own
        assert _outward(m2, f, np.array(centres[int(m2["owner"][f])]))
        # every cell closed: its faces' area vectors, turned outward, sum to zero
        tot = np.zeros((m2["n_cells"], 3))
        for g in range(len(m2["owner"])):
            v = m2["points"][m2["verts"][m2["start"][g]:m2["start"][g] + m2["size"][g]]]
            a = 0.5 * np.cross(v[2] - v[0], v[3] - v[1])
            tot[m2["owner"][g]] += a
            if g < len(m2["neighbour"]):
                tot[m2["neighbour"][g]] -= a
        assert np.abs(tot).max() < 1e-12
        assert len(m2["points"]) == 4 * (sum(keep) + 1)


def test_the_cube_cutting_is_planned_from_counts():
    # LAD-cfd-tmp68: no levels -> the coarse block only; a wall adds its shells; seconds at fixed rates; the stop is wide
    from meshpipeline.engines.bodyfit import hexcore as HX
    spec = {"domain_min": [0, 0, 0], "domain_max": [8.0, 4.0, 4.0]}
    core = {"cube_max_m": 1.0, "distance_levels": [(0.2, 2), (0.6, 1)], "between": 0}
    assert HX.estimate_cubes(spec, {**core, "distance_levels": []}, 1.0) == 128
    one = HX.estimate_cubes(spec, core, 1.0)
    two = HX.estimate_cubes(spec, core, 2.0)
    assert 128 < one < two
    v2, v1 = HX.shell_volume(1.0, 0.2, 128), HX.shell_volume(1.0, 0.6, 128)
    assert one == round(v2 / 0.25 ** 3 + (v1 - v2) / 0.5 ** 3 + (128 - v1))
    assert HX.estimate_cubes(spec, {**core, "between": 3}, 1.0) > one          # the octree's buffer cubes
    p = HX.castellate_plan(1_000_000, 500_000)
    assert p["planned_s"] == round(HX.CAST_FIXED_S + HX.CAST_S_PER_MCUBE + 0.5 * HX.CAST_S_PER_MTRI, 1)
    assert p["cap_s"] == max(HX.CAST_CAP_FLOOR_S, HX.CAST_CAP_FACTOR * p["planned_s"])
    assert HX.castellate_plan(1000, 1000)["cap_s"] == HX.CAST_CAP_FLOOR_S


def _write_binary_stl(path: Path, tris_mm: np.ndarray) -> None:
    dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec = np.zeros(len(tris_mm), dt)
    rec["v"] = tris_mm
    with path.open("wb") as fh:
        fh.write(b"\0" * 80 + np.uint32(len(tris_mm)).tobytes() + rec.tobytes())


def test_the_cube_cutting_past_its_planned_stop_gives_way_to_tetrahedra(tmp_path, monkeypatch):
    import subprocess

    import pytest
    _write_binary_stl(tmp_path / "bodyfit_surface.stl", _box_tris([-50, -50, -50], [50, 50, 50]))
    spec = {"wall_m": 0.01, "far_m": 0.16, "domain_min": [-1.0, -1.0, -1.0], "domain_max": [1.0, 1.0, 1.0],
            "layers": 0, "wall_name": "body", "flow_axis": 0, "flow_sign": 1}

    def slow(*_a, **_k):
        raise subprocess.TimeoutExpired("castellation", 5)
    monkeypatch.setattr(HB, "_castellate", slow)
    monkeypatch.setattr(HB, "_write_case", lambda *a, **k: None)     # the case files are not this test
    from meshpipeline.engines.bodyfit import hexcore as HX
    # OFF by default (5 Dec: no time limit ends a step that is still making progress): the timeout goes up as before
    assert HX.CAST_CAP_ON is False
    with pytest.raises(subprocess.TimeoutExpired):
        HB.build_core(tmp_path, spec, foam=lambda *a, **k: 0, bashrc="", deadline=time_now() + 1e6)
    monkeypatch.setattr(HX, "CAST_CAP_ON", True)
    rec = HB.build_core(tmp_path, spec, foam=lambda *a, **k: 0, bashrc="", deadline=time_now() + 1e6)
    assert rec["ok"] is False and rec["cast_stopped_by_plan"] and rec["cast_plan"]["cubes_planned"] > 0
    assert "plain tetrahedra" in rec["words"] and "planned" in rec["words"]
    # the run's own end is not the plan's stop: as before, it goes up to the caller
    with pytest.raises(subprocess.TimeoutExpired):
        HB.build_core(tmp_path, spec, foam=lambda *a, **k: 0, bashrc="", deadline=time_now() + 10)


def time_now() -> float:
    import time
    return time.monotonic()


def test_a_fill_step_runs_with_no_clock_and_is_stopped_only_when_stuck(tmp_path):
    # LAD-cfd-tmp69: a step that keeps printing runs past its window; a silent one is stopped with the watch's sentence
    from meshpipeline.engines.bodyfit import fill_watch as FW
    log = tmp_path / "log.step"
    busy = FW.run(["bash", "-c", "for i in 1 2 3 4 5 6; do echo step $i; sleep 1; done"], "fill", log=log,
                  window_s=3.0, poll_s=0.5)
    assert busy.returncode == 0 and "step 6" in log.read_text()
    import pytest
    with pytest.raises(FW.WatchStopped) as got:
        FW.run(["bash", "-c", "echo start; sleep 60"], "fill", log=tmp_path / "log.quiet", window_s=2.0, poll_s=0.5)
    assert got.value.stalled and got.value.watch.fired and str(got.value)
    assert FW.kind_of_stage("P") == "plan" and FW.kind_of_stage("B") == "layers" and FW.kind_of_stage("surface") is None
    assert FW.kind_of_command("mpirun -np 4 snappyHexMesh -parallel") == "fill"


def test_no_route_is_skipped_or_cut_short_for_time():
    # LAD-cfd-tmp69: the last rung's reserve is recorded only; no "too little time left" skip
    from meshpipeline.engines.bodyfit import runner as RN
    assert LR.RESERVE_OFF is True and RN.B_MIN_SECONDS == 0


def test_each_watched_step_notes_its_longest_quiet(tmp_path):
    from meshpipeline.engines.bodyfit import fill_watch as FW
    FW.run(["bash", "-c", "echo a; sleep 2; echo b"], "fill", log=tmp_path / "log.q", window_s=30.0, poll_s=0.5)
    rows = [json.loads(x) for x in (tmp_path / FW.QUIET_FILE).read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["kind"] == "fill" and 0.5 <= rows[0]["longest_quiet_s"] <= 3.5


def test_no_run_ends_without_a_reason():
    # LAD-cfd-tmp70 + tmp74: each way's own why, in plain words, the reason first; never empty
    from meshpipeline.engines.bodyfit import runner as RN
    rec = {"routes": [{"route": "A", "why": "stopped: no progress"}, {"route": "P"}, {"route": "B", "fatal": ["x"]}]}
    said = RN.no_mesh_why(rec)
    assert said.startswith("Every way was tried") and "stopped: no progress" in said
    assert "stopped without saying why" in said and "broken cells" in said
    assert RN.no_mesh_why({}) == "The run stopped before any way of meshing was started."


def test_the_incomplete_mesh_message_carries_the_builders_why(tmp_path):
    from meshpipeline.engines.bodyfit import deliverable as DL
    assert DL.delivery_problem(tmp_path).startswith("No mesh was made: The mesh builder was stopped before")
    (tmp_path / "bodyfit_report.json").write_text(json.dumps({"routes": [{"route": "P", "why": "stalled"}]}))
    assert DL.delivery_problem(tmp_path) == ("No mesh was made: Every way was tried and none gave sound cells; first, "
                                             "our own wall layers (stalled).")


#: what a user sentence must never carry (LAD-cfd-tmp74)
_RAW = re.compile(r"\b(gmsh|HXT|TetGen|Netgen|CGAL|snappy\w*|OpenFOAM|cfMesh|checkMesh|blockMesh|subsetMesh|"
                  r"foamToVTK|gmshToFoam|BOPAlgo\w*|VTK|mmgs?)\b|Exception|Error:|Traceback|polyMesh|(?<![\w.])-\d",
                  re.I)
_SAMPLES = [
    {"routes": [{"route": "A", "why": "gmsh stopped: Exception: HXT 3D mesh failed"},
                {"route": "P", "why": "stopped at its time limit (242 s)"},
                {"route": "P1", "why": "gmsh stopped: Exception: "},
                {"route": "B", "why": "not started: about 300 s expected, -45 s left"}]},
    {"routes": [{"route": "A", "why": "not run on a body on the ground (gmsh's layers cannot end on the floor)"},
                {"route": "P", "why": "skipped: gmsh's HXT filler could not fill the bare wall (fill probe)"},
                {"route": "T", "why": "gmsh stopped: RuntimeError: PLC Error: A segment and a facet intersect at (1,2,3)"},
                {"route": "T1", "why": "exit -11"}, {"route": "iP", "why": "BOPAlgo_AlertBuilderFailed"},
                {"route": "B", "why": "snappyHexMesh stopped (exit 1); constant/polyMesh is incomplete"}]},
    {"surface": {"ok": False, "why": "gmsh stopped: Exception: Invalid boundary mesh (overlapping facets)"}},
    {"surface": {"why": "a triangle file"}, "wrap_not_run": "a body standing on the ground is not wrapped yet",
     "not_closed": {"loose_faces": 0, "open_edges": 0}},
    {"fill_probe": {"ok": None, "why": "stopped at its time limit (300 s)"}},
    {"wrap": {"refused": "the wrap stage stopped: ValueError: negative -3 sizes"}},
    {},
]


def test_every_no_mesh_sentence_is_in_the_users_words(tmp_path):
    # LAD-cfd-tmp74: every builder of a no-mesh sentence - no tool name, no raw error, no folder name, no negative
    # number; the reason leads (never the mesh folder line)
    from meshpipeline.engines.bodyfit import deliverable as DL
    from meshpipeline.engines.bodyfit import runner as RN
    said = [DL.no_mesh_why(r) for r in _SAMPLES]
    for i, r in enumerate(_SAMPLES):
        w = tmp_path / f"w{i}"
        w.mkdir()
        (w / "bodyfit_report.json").write_text(json.dumps(r))
        said += [DL.why_no_mesh(w), DL.delivery_problem(w)]
    said.append(DL.delivery_problem(tmp_path / "nothing"))
    aside = tmp_path / "aside"
    aside.mkdir()
    (aside / "bodyfit_outcome.json").write_text(json.dumps({"stepped_aside": "two_spaces", "words": (
        "Inlet does not reach outlet: the inside of your part is 2 separate spaces.")}))
    said.append(DL.delivery_problem(aside))
    assert "stepped aside for this part: Inlet does not reach outlet" in said[-1]
    oom = tmp_path / "oom"
    oom.mkdir()
    out = RN._out_of_memory(oom, HB.OutOfMemoryStop("route P", 12.9, 14.0), None)
    said.append(out["bodyfit"]["no_mesh_why"])
    said.append(DL.delivery_problem(oom))
    for x in said:
        assert x and not _RAW.search(x), x
        assert not x.startswith("[")
    assert DL.no_mesh_why(_SAMPLES[3]).startswith("The file's own surface could not be used and it was not wrapped")
    assert "quick fill test" in DL.no_mesh_why(_SAMPLES[4])


# ------------------------------------------------- LAD-cfd-tmp72: out of memory ends the run, the plan kept ----
def _oom():
    from meshpipeline.sandbox.safe_exec import MemoryExpired
    return MemoryExpired(["x"], 0.0, used_gib=12.9, limit_gib=14.0)


def test_a_route_out_of_memory_ends_the_run_with_the_plan_kept(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import plan as PL
    from meshpipeline.engines.bodyfit import runner as RN
    PL.write_spec(tmp_path, {"layers": 10, "wall_m": 0.02})
    plan_before = (tmp_path / PL.SPEC_FILE).read_text()

    def once(ws, **kw):
        PL.write_spec(ws, {"layers": 10, "wall_m": 0.05})           # a pass that changed the plan on file
        (ws / "constant" / "polyMesh").mkdir(parents=True)            # a mesh another route built
        RN._route(ws, "P", {}, bashrc="", deadline=0.0, threads=1)
        raise AssertionError("the run went on past a memory stop")

    def stage(*a, **k):
        raise _oom()
    monkeypatch.setattr(RN, "_run_bodyfit_once", once)
    monkeypatch.setattr(RN, "_route_once", lambda *a, **k: stage())
    out = RN._run_bodyfit_local(tmp_path, timeout=60)
    assert out["out_of_memory"] is True and out["used_gib"] == 12.9 and out["rc"] != 0
    assert (tmp_path / PL.SPEC_FILE).read_text() == plan_before            # the plan as it came
    assert not (tmp_path / "constant" / "polyMesh").exists()               # no other mesh delivered
    said = json.loads((tmp_path / RN.REPORT_FILE).read_text())["no_mesh_why"]
    assert "ran out of memory" in said and "same plan runs again on a bigger machine" in said


def test_on_the_largest_machine_a_memory_stop_ends_that_route_only(tmp_path, monkeypatch):
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines.bodyfit import runner as RN
    MM.write(tmp_path, {"where": "gce", "machine": MM.CEILING.name})
    monkeypatch.setattr(RN, "_route_once", lambda *a, **k: (_ for _ in ()).throw(_oom()))
    got = RN._route(tmp_path, "P", {}, bashrc="", deadline=0.0, threads=1)
    assert got["stopped"] == "memory" and got["route"] == "P"
    # with a bigger machine left the same stop ends the run
    MM.write(tmp_path, {"where": "cloud_run", "machine": None})
    try:
        RN._route(tmp_path, "P", {}, bashrc="", deadline=0.0, threads=1)
    except HB.OutOfMemoryStop as stop:
        assert stop.step == "route P" and stop.used_gib == 12.9
    else:
        raise AssertionError("no stop")


def test_a_cube_core_out_of_memory_ends_the_run_not_plain_tetrahedra(tmp_path, monkeypatch):
    monkeypatch.setattr(HB.HX, "choose", lambda spec: (True, ""))
    monkeypatch.setattr(HB, "build_core", lambda *a, **k: (_ for _ in ()).throw(_oom()))
    try:
        HB.prepare(tmp_path, {}, {}, foam=None, bashrc="", deadline=0.0)
    except HB.OutOfMemoryStop as stop:
        assert stop.step == "the cube core"
    else:
        raise AssertionError("no stop")


# ------------------------------------------------- LAD-cfd-tmp75: a flat band cell is mended where it is ----
def test_a_flat_band_cell_is_found_where_it_is():
    from meshpipeline.engines.bodyfit import hexcore_band as HBD
    X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [10, 10, 0], [11, 10, 0], [10, 11, 0], [11, 11, 0]], float)

    class _Mesh:
        @staticmethod
        def getNodes():
            return np.arange(1, 9), X.ravel(), None

        @staticmethod
        def getElements(dim):
            # one sound tetrahedron and one with its four corners in one plane (no height)
            return [4], [np.array([1, 2])], [np.array([1, 2, 3, 4, 5, 6, 7, 8])]

    class _G:
        class model:
            mesh = _Mesh
    pts = HBD.flat_points(_G, 1.0)
    assert pts.shape == (1, 3) and np.allclose(pts[0], [10.5, 10.5, 0.0])


# ------------------------------------- LAD-cfd-tmp76: a folded or flat wall triangle is mended where it is ----
def _sliver_patch():
    # a, b, c (c on the segment ab), d above, e below: the triangle (b, a, c) has no area
    V = np.array([[0, 0, 0], [2, 0, 0], [1, 0, 0], [1, 1, 0], [1, -1, 0]], float)
    T = np.array([[0, 1, 3], [1, 0, 2], [2, 0, 4], [1, 2, 4]])
    return V, T


def test_a_flat_wall_triangle_is_found_by_the_wall_stages_definitions():
    from meshpipeline.engines.bodyfit import wall_spot_mend as WM
    V, T = _sliver_patch()
    assert WM.bad_triangles(V, T).tolist() == [1]
    assert np.allclose(BM.flat_spots(V, T), [[1.0, 0.0, 0.0]])
    # two triangles on one edge folded flat onto each other (normals opposite within a degree) are a pair
    Vf = np.array([[0, 0, 0], [1, 0, 0], [0.5, 1, 0], [0.5, 0.9, 0.001]], float)
    _e, a, b = WM.folded_pairs(Vf, np.array([[0, 1, 2], [1, 0, 3]]))
    assert len(a) == 1


def test_a_flat_wall_triangle_is_mended_where_it_is_and_nothing_moves(tmp_path):
    from meshpipeline.engines.bodyfit import wall_spot_mend as WM
    V, T = _sliver_patch()
    BM._write_stl(tmp_path / BM.SURFACE_STL, V[T])
    rec = WM.fold_mend(tmp_path, {"wall_m": 0.5})
    assert rec["changed"] and rec["mended"] == 1 and rec["left"] == 0 and rec["moved_max_mm"] == 0.0
    V2, T2 = BM._read_wall(tmp_path)
    assert len(T2) == 4 and not len(WM.bad_triangles(V2, T2))
    words = WM.fold_words(rec)
    assert "mended" in words and "(1, 0, 0) mm" in words and "no point of the wall moved" in words
    assert WM.fold_mend(tmp_path, {"wall_m": 0.5}) == {}          # a clean wall: nothing to do, nothing written


def test_the_fold_mend_runs_before_the_core_and_is_said_with_the_mesh(tmp_path):
    from meshpipeline.engines.bodyfit import runner as R
    V, T = _sliver_patch()
    BM._write_stl(tmp_path / BM.SURFACE_STL, V[T])
    record: dict = {}
    R._floor_mend(tmp_path, {"wall_m": 0.5}, record)
    assert record["fold_mend"]["changed"] and "mended" in record["floor_mend"]["words"]


def test_the_fold_finder_agrees_with_the_wall_stages_gate():
    # LAD-cfd-tmp76 and WALL-tmp37 count by the same definitions: one sliver and one flat fold, found once by each
    folds = pytest.importorskip("meshpipeline.cad.alpha_wrap.folds")
    from meshpipeline.engines.bodyfit import wall_spot_mend as WM
    V1, T1 = _sliver_patch()
    V2 = np.array([[0, 0, 0], [1, 0, 0], [0.5, 1, 0], [0.5, 0.9, 0.001]], float) + [10.0, 0.0, 0.0]
    T2 = np.array([[0, 1, 2], [1, 0, 3]]) + len(V1)
    V, T = np.vstack([V1, V2]), np.vstack([T1, T2])
    got = folds.census(V, T)
    assert got["flat_folds"] == len(WM.folded_pairs(V, T)[0]) == 1
    assert got["needles"] == int(WM._flat(V, T, WM.median_edge(V, T)).sum()) == 1
    assert WM.FOLD_DEG == folds.FOLD_DEG and WM.SLIVER_QUALITY == folds.NEEDLE_Q and WM.SLIVER_AREA_SHARE == folds.NEEDLE_AREA


def test_two_wall_triangles_lying_flat_on_each_other_are_found():
    # LAD-cfd-tmp79: "Two segments intersect at point" - a triangle lying in the ground plane across the floor's
    V = np.array(
        [
            [0, 0, 0],
            [2, 0, 0],
            [0, 2, 0],
            [2, 2, 0],  # two floor triangles (a square)
            [1, -1, 0],
            [1.2, 3, 0],
            [3, 1, 0],  # one lying across them in the same plane
            [0, 0, 1],
            [2, 0, 1],
        ],
        float,
    )  # a wall triangle standing on the floor
    T = np.array([[0, 1, 2], [1, 3, 2], [4, 6, 5], [0, 1, 7], [1, 8, 7]])
    got = set(BM.flat_overlaps(V, T).tolist())
    assert got == {0, 1, 2}
    assert not len(BM.wall_crossings(V, T))  # the segment-through-a-facet test cannot see it
    # neighbours in one plane (a shared edge or corner, no overlap) are not counted
    assert not len(BM.flat_overlaps(V, T[[0, 1, 3, 4]]))
    # a corner of one inside the other
    V2 = np.array([[0, 0, 0], [4, 0, 0], [0, 4, 0], [1, 1, 0], [5, 1, 0], [1, 5, 0]], float)
    assert set(BM.flat_overlaps(V2, np.array([[0, 1, 2], [3, 4, 5]])).tolist()) == {0, 1}


def test_a_stopped_fill_is_always_placed_or_says_it_found_nothing():
    # LAD-cfd-tmp79: gmsh named no point ("A segment and a facet intersect at point") - the surface's crossings place it
    V = np.array([[0, 0, 0], [2, 0, 0], [0, 2, 0], [1, -1, 0], [1.2, 3, 0], [3, 1, 0]], float)
    T = np.array([[0, 1, 2], [3, 5, 4]])
    rec: dict = {}
    pts = BM.place_stop(rec, [], "none", V, T)
    assert pts and rec["fill_points_mm"] and rec["fill_place"]["found_by"] == "crossings"
    assert rec["stop_crossings"] == {"through": 0, "flat_on_each_other": 2}
    rec = {}
    assert BM.place_stop(rec, [], "none", V[:3], T[:1]) == [] and rec["fill_points_mm"] == []
    assert "no fold, sliver or crossing was found" in rec["fill_place"]["words"]
    rec = {}
    BM.place_stop(rec, [[1.0, 2.0, 3.0]], "gmsh's words")
    assert rec["fill_points_mm"] == [[1.0, 2.0, 3.0]] and rec["fill_place"]["found_by"] == "gmsh's words"
